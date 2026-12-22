"""Tests for RSI(14) calculation."""

from __future__ import annotations

from findata.technicals import compute_rsi_14, compute_sentiment_proxy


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


def test_compute_sentiment_proxy_scales_and_labels() -> None:
    """Proxy maps stress to Extreme Fear and calm/momentum to Extreme Greed."""
    assert compute_sentiment_proxy() is None
    fear = compute_sentiment_proxy(
        vix=38.0, hy_oas_decimal=0.068, move=135.0, spy_rsi=22.0
    )
    assert fear is not None
    assert fear[0] < 25
    assert fear[1] == "Extreme Fear"

    greed = compute_sentiment_proxy(
        vix=12.0, hy_oas_decimal=0.028, move=65.0, spy_rsi=76.0
    )
    assert greed is not None
    assert greed[0] > 75
    assert greed[1] == "Extreme Greed"
