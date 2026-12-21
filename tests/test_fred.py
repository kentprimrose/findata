"""Tests for FRED key loading and macro regime classification."""

from __future__ import annotations

from pathlib import Path

from findata.fred import derive_liquidity_regime, load_fred_api_key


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
