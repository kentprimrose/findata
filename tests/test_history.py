"""Tests for local SQLite history storage, parsing, and discount Z-scores."""

from __future__ import annotations

from pathlib import Path

from findata.history import (
    HistoryStore,
    compute_discount_zscore,
    compute_nav_total_return,
    compute_peer_spreads,
    extract_sec_nav_history,
    infer_dividend_fallback,
    to_yahoo_symbol,
)


def test_to_yahoo_symbol_maps_preferred_shares() -> None:
    """Preferred symbols ROOT-X are converted to Yahoo ROOT-PX format."""
    assert to_yahoo_symbol("RITM-D") == "RITM-PD"
    assert to_yahoo_symbol("EFC-B") == "EFC-PB"
    assert to_yahoo_symbol("BBN") == "BBN"


def test_history_store_upserts_and_queries(tmp_path: Path) -> None:
    """Store writes and deduplicates prices, NAVs, and dividends idempotently."""
    db_path = tmp_path / "history.sqlite3"
    with HistoryStore(db_path) as store:
        store.upsert_prices(
            "BBN", [("2026-01-01", 14.0), ("2026-01-02", 14.5)], "yahoo"
        )
        store.upsert_prices("BBN", [("2026-01-02", 14.6)], "yahoo")
        store.upsert_navs(
            "BBN", [("2026-01-01", 15.5), ("2026-01-02", 15.6)], "yahoo_cef"
        )
        store.upsert_dividends("BBN", [("2026-01-15", 0.098)], "yahoo")

        assert store.get_prices("BBN") == [("2026-01-01", 14.0), ("2026-01-02", 14.6)]
        assert store.get_navs("BBN") == [("2026-01-01", 15.5), ("2026-01-02", 15.6)]
        assert store.get_dividends("BBN") == [("2026-01-15", 0.098)]
        assert store.table_counts() == {
            "daily_prices": 2,
            "daily_navs": 2,
            "dividends": 1,
        }


def test_extract_sec_nav_history_dedupes_by_latest_filing() -> None:
    """Most recently filed entry wins when two filings report the same end date."""
    facts = {
        "facts": {
            "us-gaap": {
                "NetAssetValuePerShare": {
                    "units": {
                        "USD/shares": [
                            {"end": "2026-06-30", "filed": "2026-08-05", "val": 10.5},
                            {"end": "2026-09-30", "filed": "2026-10-30", "val": 10.8},
                            {"end": "2026-09-30", "filed": "2026-11-05", "val": 10.92},
                        ]
                    }
                }
            }
        }
    }
    assert extract_sec_nav_history(facts) == [
        ("2026-06-30", 10.5),
        ("2026-09-30", 10.92),
    ]


def test_compute_discount_zscore_detects_wide_discount() -> None:
    """A sharp drop relative to steady NAV produces a negative Z-score."""
    prices = [(f"2026-01-{i:02d}", 9.5) for i in range(1, 20)] + [("2026-01-20", 8.0)]
    navs = [("2026-01-01", 10.0)]
    z = compute_discount_zscore(prices, navs, lookback_days=365)
    assert z is not None
    assert z < -2.0


def test_compute_nav_total_return_and_peer_spreads() -> None:
    """Computes 1Y NAV total return with dividends and peer DSSP/YSSP."""
    navs = [("2025-10-01", 10.0), ("2026-10-01", 10.5)]
    divs = [("2026-01-15", 0.5), ("2026-07-15", 0.5)]
    assert compute_nav_total_return(navs, divs, years=1) == 0.15
    assert compute_nav_total_return(navs, divs, years=3) is None

    dssp, yssp = compute_peer_spreads(
        {"BBDC": -0.25, "BXSL": -0.10, "OTF": -0.40},
        {"BBDC": 0.12, "BXSL": 0.10, "OTF": 0.16},
        {"BBDC": "BDC", "BXSL": "BDC", "OTF": "BDC", "BBN": "CEF"},
    )
    assert dssp == {"BBDC": 0.0, "BXSL": 0.15, "OTF": -0.15}
    assert yssp == {"BBDC": 0.0, "BXSL": -0.02, "OTF": 0.04}


def test_infer_dividend_fallback_quarterly() -> None:
    """Infers quarterly dividend frequency, annualized amount, and ex-date."""
    divs = [
        ("2026-03-31", 0.42),
        ("2026-06-30", 0.42),
        ("2026-09-30", 0.42),
        ("2026-12-15", 0.42),
    ]
    inferred = infer_dividend_fallback(divs, as_of_date="2026-12-21")
    assert inferred["divFreq"] == 4
    assert inferred["divAmount"] == 1.68
    assert inferred["divExDate"] == "2026-12-15T00:00:00Z"
