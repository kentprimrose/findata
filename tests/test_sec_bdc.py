"""Tests for SEC EDGAR BDC XBRL extraction, 10-Q text parsing, and tiering."""

from __future__ import annotations

from pathlib import Path

from findata.sec_bdc import (
    SecFilingCache,
    derive_bdc_tier_and_target,
    extract_bdc_filing_text_metrics,
    extract_bdc_xbrl_metrics,
    parse_bdc_overrides_rows,
)


def test_sec_filing_cache_round_trip(tmp_path: Path) -> None:
    """Filing cache persists parsed JSON metrics keyed by (cik, accession)."""
    with SecFilingCache(tmp_path / "sec.sqlite3") as cache:
        assert cache.get("0001379785", "0001-26-0001") is None
        cache.put(
            "0001379785",
            "0001-26-0001",
            "2026-11-05",
            "10-Q",
            {"Non-Accruals (% Fair Value)": 0.007},
        )
        assert cache.get("0001379785", "0001-26-0001") == {
            "Non-Accruals (% Fair Value)": 0.007
        }


def test_extract_bdc_xbrl_metrics_computes_coverage_pik_and_leverage() -> None:
    """XBRL facts produce NII/sh, coverage, PIK %, ex-PIK coverage, and leverage."""
    facts = {
        "facts": {
            "us-gaap": {
                "NetInvestmentIncome": {
                    "units": {
                        "USD": [
                            {
                                "start": "2026-07-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 28_000_000,
                            }
                        ]
                    }
                },
                "GrossInvestmentIncomeOperating": {
                    "units": {
                        "USD": [
                            {
                                "start": "2026-07-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 64_000_000,
                            }
                        ]
                    }
                },
                "InterestAndDividendIncomeOperatingPaidInKind": {
                    "units": {
                        "USD": [
                            {
                                "start": "2026-07-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 3_200_000,
                            }
                        ]
                    }
                },
                "WeightedAverageNumberOfSharesOutstandingBasic": {
                    "units": {
                        "shares": [
                            {
                                "start": "2026-07-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 100_000_000,
                            }
                        ]
                    }
                },
                "StockholdersEquity": {
                    "units": {
                        "USD": [
                            {
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 1_000_000_000,
                            }
                        ]
                    }
                },
                "LongTermDebt": {
                    "units": {
                        "USD": [
                            {
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 1_200_000_000,
                            }
                        ]
                    }
                },
                "CashAndCashEquivalentsAtCarryingValue": {
                    "units": {
                        "USD": [
                            {
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 50_000_000,
                            }
                        ]
                    }
                },
                "InvestmentCompanySeniorSecurityIndebtednessAssetCoverageRatio": {
                    "units": {
                        "pure": [
                            {
                                "end": "2026-09-30",
                                "filed": "2026-11-05",
                                "form": "10-Q",
                                "val": 1.85,
                            }
                        ]
                    }
                },
            }
        }
    }
    m = extract_bdc_xbrl_metrics(facts, regular_div_per_share=0.25)
    assert m["Normalized Core NII / Share"][0] == 0.28
    assert m["Normalized Core NII Coverage"][0] == 1.12
    assert m["PIK % of Total Investment Income"][0] == 0.05
    assert m["Ex-PIK Cash NII Coverage"][0] == 0.992
    assert m["Net Debt / Equity"][0] == 1.15
    assert m["Issuer Asset Coverage"][0] == 1.85


def test_extract_bdc_filing_text_metrics_ignores_yield_sentences() -> None:
    """Extracts non-accruals/first-lien/granularity while rejecting yields."""
    html = (
        "<p>Our non-accruals as of September 30, 2026 comprised 0.7% of the total "
        "fair value of our portfolio and 1.4% at amortized cost. "
        "Approximately 88.5% of our portfolio was invested in first-lien senior "
        "secured debt across 125 portfolio companies. We have generated "
        "undistributed taxable earnings spillover of $0.35 per share.</p>"
        "<p>Weighted average yield on non-accrual status at cost was 9.40%.</p>"
    )
    out = extract_bdc_filing_text_metrics(html)
    assert out["Non-Accruals (% Fair Value)"] == 0.007
    assert out["Non-Accruals (% Cost)"] == 0.014
    assert out["First-Lien %"] == 0.885
    assert out["Average Position Size %"] == 0.008
    assert out["UTI / Spillover per Share"] == 0.35


def test_derive_bdc_tier_and_target() -> None:
    """Tier 1/2/3 classification and Single-B stress adjustment work as specified."""
    t1 = derive_bdc_tier_and_target(
        coverage=1.12,
        non_accruals_fv=0.007,
        pik_pct=0.04,
        roe=0.10,
        net_leverage=1.10,
        nav=20.0,
        single_b_yield=0.0888,
    )
    assert t1["BDC Tier (1–4)"][0] == "Tier 1"
    assert t1["Short-Term Target Price"][0] == 19.0  # 20 * (1.00 - 0.05 stress)

    t3 = derive_bdc_tier_and_target(
        coverage=0.90,
        non_accruals_fv=0.03,
        pik_pct=0.12,
        roe=0.03,
        net_leverage=1.40,
        nav=10.0,
        single_b_yield=0.065,
    )
    assert t3["BDC Tier (1–4)"][0] == "Tier 3/4"
    assert t3["Short-Term Target Price"][0] == 7.5


def test_parse_bdc_overrides_rows_converts_pct_currency_and_text() -> None:
    """Manual BDC Overrides parse percentages, dollars, and text cleanly."""
    rows = [
        ["Symbol", "Metric", "Value", "Notes"],
        ["BBDC", "UTI / Spillover per Share", "$0.48", "Q3 earnings call"],
        ["BXSL", "PIK % of Total Investment Income", "4.5%", ""],
        ["FDUS", "Watchlist Trend (Ratings 3–5)", "Stable (3.2% vs 3.1%)", "10-Q p.55"],
    ]
    parsed = parse_bdc_overrides_rows(rows)
    assert parsed["BBDC"]["UTI / Spillover per Share"] == (
        0.48,
        "BDC Overrides (Q3 earnings call)",
    )
    assert parsed["BXSL"]["PIK % of Total Investment Income"] == (
        0.045,
        "BDC Overrides (Manual)",
    )
    assert parsed["FDUS"]["Watchlist Trend (Ratings 3–5)"] == (
        "Stable (3.2% vs 3.1%)",
        "BDC Overrides (10-Q p.55)",
    )


def test_derive_ex_pik_coverage_computes_fallback_without_overwriting() -> None:
    """Derives Ex-PIK coverage from GAAP NII coverage and PIK % when missing."""
    from findata.sec_bdc import derive_ex_pik_coverage

    tslx: dict[str, tuple[str | int | float, str]] = {
        "Normalized Core NII Coverage": (1.0688, "SEC XBRL GAAP NII (2026-09-30)"),
        "PIK % of Total Investment Income": (0.064, "SEC 10-Q/8-K (agy AI cached)"),
    }
    assert derive_ex_pik_coverage(tslx) is True
    assert tslx["Ex-PIK Cash NII Coverage"] == (
        1.0004,
        "Derived (SEC 10-Q/8-K (agy AI cached))",
    )
    # Does not overwrite an already-populated numeric Ex-PIK value.
    assert derive_ex_pik_coverage(tslx) is False
