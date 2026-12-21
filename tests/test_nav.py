"""Tests for CEF/BDC NAV eligibility and extraction helpers."""

from __future__ import annotations

from findata.nav import extract_latest_sec_nav, is_nav_eligible


def test_is_nav_eligible_filters_preferreds_and_notes() -> None:
    """Preferreds, baby bonds, and callable notes are excluded from NAV lookup."""
    assert is_nav_eligible("BBN", "BlackRock Taxable Municipal Bond Trust") is True
    assert is_nav_eligible("BBDC", "BARINGS BDC INC") is True
    assert is_nav_eligible("EFC-B", "ELLINGTON FIN PFD B") is False
    assert (
        is_nav_eligible(
            "OXSQH",
            "Oxford Square Capita 7.75% 07/31/2030 PFD Callable",
        )
        is False
    )
    assert (
        is_nav_eligible(
            "ADAMG",
            "ADAMAS TRUST INC 9.125% 04/01/2030 PFD Callable",
        )
        is False
    )


def test_extract_latest_sec_nav_picks_most_recent_period() -> None:
    """Latest NetAssetValuePerShare entry is chosen by (end, filed)."""
    facts = {
        "facts": {
            "us-gaap": {
                "NetAssetValuePerShare": {
                    "units": {
                        "USD/shares": [
                            {"val": 10.5, "end": "2026-06-30", "filed": "2026-08-05"},
                            {"val": 10.92, "end": "2026-09-30", "filed": "2026-11-05"},
                            {"val": 10.8, "end": "2026-09-30", "filed": "2026-10-30"},
                        ]
                    }
                }
            }
        }
    }
    assert extract_latest_sec_nav(facts) == 10.92


def test_extract_latest_sec_nav_missing_returns_none() -> None:
    """Missing NetAssetValuePerShare returns None."""
    assert extract_latest_sec_nav({"facts": {"us-gaap": {}}}) is None
