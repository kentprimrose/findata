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
