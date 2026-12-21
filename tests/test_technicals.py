"""Tests for RSI(14) calculation."""

from __future__ import annotations

from findata.technicals import compute_rsi_14


def test_compute_rsi_14_requires_enough_history() -> None:
    """Returns None when fewer than 15 closes are provided."""
    assert compute_rsi_14([10.0] * 14) is None


def test_compute_rsi_14_all_gains_returns_100() -> None:
    """Monotonically rising closes yield RSI(14) = 100."""
    assert compute_rsi_14([float(i) for i in range(1, 20)]) == 100.0


def test_compute_rsi_14_mixed_series_in_range() -> None:
    """Mixed close series produces a valid RSI(14) strictly inside (0, 100)."""
    closes = [100.0 + (i % 3) - 1.0 + i * 0.1 for i in range(30)]
    rsi = compute_rsi_14(closes)
    assert rsi is not None
    assert 0.0 < rsi < 100.0
