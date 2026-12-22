"""Tests for FRED key loading and macro regime classification."""

from __future__ import annotations

from pathlib import Path

from findata.fred import (
    derive_liquidity_regime,
    load_fred_api_key,
    summarize_treasury_mix,
)


def test_load_fred_api_key(tmp_path: Path) -> None:
    """Loads trimmed key from disk and returns None when missing."""
    assert load_fred_api_key(tmp_path / "missing.key") is None
    key_file = tmp_path / "fred.key"
    key_file.write_text("  abc123\n", encoding="utf-8")
    assert load_fred_api_key(key_file) == "abc123"


def test_derive_liquidity_regime() -> None:
    """Macro liquidity regime reflects HY OAS and VIX stress thresholds."""
    assert derive_liquidity_regime(None, None) == "NA"
    assert derive_liquidity_regime(0.036, 17.0) == "Neutral / Stable"
    assert derive_liquidity_regime(0.042, 18.0) == "Cautious / Widening"
    assert derive_liquidity_regime(0.055, 19.0) == "Contracting / Stress"
    assert derive_liquidity_regime(0.030, 26.5) == "Contracting / Stress"


def test_summarize_treasury_mix() -> None:
    """Computes Bill vs Note/Bond share and tracks latest issue date."""
    auctions = [
        {"issue_date": "2026-10-22", "security_type": "Bill", "offering_amt": "750"},
        {"issue_date": "2026-10-23", "security_type": "Note", "offering_amt": "150"},
        {"issue_date": "2026-10-30", "security_type": "Bond", "offering_amt": "100"},
    ]
    assert summarize_treasury_mix(auctions) == (
        "75.0% Bills / 25.0% Coupons",
        "US Treasury Fiscal Data (2026-10-30)",
    )
