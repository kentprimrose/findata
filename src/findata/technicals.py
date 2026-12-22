"""Technical indicators and volatility index helpers."""

from __future__ import annotations

from collections.abc import Sequence

import requests

YAHOO_MOVE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/^MOVE"


def compute_rsi_14(closes: Sequence[float]) -> float | None:
    """Compute Wilder's 14-day Relative Strength Index (RSI).

    Args:
        closes: Chronologically ordered daily closing prices.

    Returns:
        Latest RSI(14) rounded to 2 decimal places, or ``None`` if fewer than
        15 closing prices are supplied.
    """
    period = 14
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for idx in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[idx]) / period
        avg_loss = (avg_loss * (period - 1) + losses[idx]) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def fetch_move_index(session: requests.Session | None = None) -> float | None:
    """Fetch the latest ICE BofA MOVE Index value from Yahoo Finance.

    Args:
        session: Optional requests session for HTTP calls.

    Returns:
        Latest MOVE index rounded to 2 decimal places, or ``None``.
    """
    client = session or requests.Session()
    try:
        resp = client.get(
            YAHOO_MOVE_URL,
            params={"range": "5d", "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    results = resp.json().get("chart", {}).get("result") or []
    if not results:
        return None
    price = (results[0].get("meta") or {}).get("regularMarketPrice")
    if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
        return round(float(price), 2)
    return None


def _clamp_0_100(value: float) -> float:
    return max(0.0, min(100.0, value))


def _sentiment_label(score: float) -> str:
    if score < 25:
        return "Extreme Fear"
    if score < 45:
        return "Fear"
    if score <= 55:
        return "Neutral"
    if score <= 75:
        return "Greed"
    return "Extreme Greed"


def compute_sentiment_proxy(
    *,
    vix: float | None = None,
    hy_oas_decimal: float | None = None,
    move: float | None = None,
    spy_rsi: float | None = None,
) -> tuple[float, str] | None:
    """Estimate a 0–100 Fear & Greed proxy scaled to match CNN's index.

    Component weights: VIX (30%), SPY 14-day RSI (30%), HY OAS (25%),
    and MOVE Index (15%). Missing components are omitted and remaining
    weights are renormalized.

    Args:
        vix: Latest VIX index level.
        hy_oas_decimal: High-yield OAS as a decimal (e.g. ``0.0365``).
        move: Latest ICE BofA MOVE Index level.
        spy_rsi: Latest SPY 14-day RSI.

    Returns:
        Tuple of ``(score_0_100, rating_label)`` or ``None`` if no inputs exist.
    """
    weighted_sum = 0.0
    total_weight = 0.0

    if vix is not None:
        # 10 -> 100 (greed), 40 -> 0 (fear)
        weighted_sum += 0.30 * _clamp_0_100((40.0 - vix) / 30.0 * 100.0)
        total_weight += 0.30
    if spy_rsi is not None:
        # 20 -> 0 (fear), 80 -> 100 (greed)
        weighted_sum += 0.30 * _clamp_0_100((spy_rsi - 20.0) / 60.0 * 100.0)
        total_weight += 0.30
    if hy_oas_decimal is not None:
        # 2.5% -> 100 (greed), 7.0% -> 0 (fear)
        weighted_sum += 0.25 * _clamp_0_100((0.07 - hy_oas_decimal) / 0.045 * 100.0)
        total_weight += 0.25
    if move is not None:
        # 60 -> 100 (greed), 140 -> 0 (fear)
        weighted_sum += 0.15 * _clamp_0_100((140.0 - move) / 80.0 * 100.0)
        total_weight += 0.15

    if total_weight == 0:
        return None
    score = round(weighted_sum / total_weight, 1)
    return score, _sentiment_label(score)
