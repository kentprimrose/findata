"""FRED API client for Tier 1 and Tier 2 macro and credit series."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
DEFAULT_FRED_KEY_PATH = "~/.config/findata/fred.key"

# metric_name -> (series_id, scale_to_decimal)
FRED_SERIES: dict[str, tuple[str, bool]] = {
    "ICE BofA Single-B Effective Yield": ("BAMLH0A2HYBEY", True),
    "VIX": ("VIXCLS", False),
    "Fed Balance Sheet (WALCL)": ("WALCL", False),
    "Bank Reserve Balances (WRESBAL)": ("WRESBAL", False),
    "Reverse Repo Balance (RRPONTSYD)": ("RRPONTSYD", False),
    "Treasury General Account (WTREGEN)": ("WTREGEN", False),
    "HY Credit Spread (OAS)": ("BAMLH0A0HYM2", True),
}


def load_fred_api_key(path: Path) -> str | None:
    """Load a FRED API key from a local file, returning ``None`` if absent.

    Args:
        path: Path to a text file containing the FRED API key.

    Returns:
        Stripped API key string, or ``None`` if the file does not exist or is empty.
    """
    expanded = path.expanduser()
    if not expanded.is_file():
        return None
    key = expanded.read_text(encoding="utf-8").strip()
    return key or None


def fetch_fred_observation(
    series_id: str,
    api_key: str,
    session: requests.Session | None = None,
) -> tuple[float, str] | None:
    """Fetch the most recent numeric observation for a FRED series.

    Args:
        series_id: FRED series identifier (e.g. ``WALCL``).
        api_key: Valid FRED API key.
        session: Optional requests session for HTTP calls.

    Returns:
        Tuple of ``(value, observation_date)`` or ``None`` on failure/no data.
    """
    client = session or requests.Session()
    try:
        resp = client.get(
            FRED_OBSERVATIONS_URL,
            params={
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": 5,
            },
            timeout=15,
        )
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    payload: Any = resp.json()
    observations = (
        payload.get("observations") or [] if isinstance(payload, dict) else []
    )
    for obs in observations:
        raw_val = obs.get("value")
        obs_date = str(obs.get("date") or "")
        if raw_val in (None, "", "."):
            continue
        try:
            return float(raw_val), obs_date
        except TypeError, ValueError:
            continue
    return None


def derive_liquidity_regime(
    hy_oas_decimal: float | None,
    vix: float | None,
) -> str:
    """Classify the macro liquidity regime from HY OAS and VIX levels.

    Args:
        hy_oas_decimal: High-yield OAS as a decimal (e.g. ``0.0365`` for 3.65%).
        vix: Latest VIX index level.

    Returns:
        Brief regime label, or ``"NA"`` when inputs are missing.
    """
    if hy_oas_decimal is None and vix is None:
        return "NA"
    if (hy_oas_decimal is not None and hy_oas_decimal >= 0.05) or (
        vix is not None and vix >= 25.0
    ):
        return "Contracting / Stress"
    if (hy_oas_decimal is not None and hy_oas_decimal >= 0.04) or (
        vix is not None and vix >= 20.0
    ):
        return "Cautious / Widening"
    return "Neutral / Stable"


def fetch_fred_macro_metrics(
    api_key: str,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, tuple[float | str, str]]:
    """Fetch all configured FRED macro metrics for Tier 1 and Tier 2 tabs.

    Args:
        api_key: Valid FRED API key.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving status messages.

    Returns:
        Mapping of rubric metric name to ``(value, source_label)``.
    """
    client = session or requests.Session()
    metrics: dict[str, tuple[float | str, str]] = {}
    raw_hy_oas: float | None = None
    raw_vix: float | None = None

    for metric_name, (series_id, as_decimal) in FRED_SERIES.items():
        obs = fetch_fred_observation(series_id, api_key, session=client)
        if obs is None:
            continue
        val, obs_date = obs
        stored = round(val / 100.0, 6) if as_decimal else round(val, 4)
        source = f"FRED {series_id} ({obs_date})"
        metrics[metric_name] = (stored, source)
        if series_id == "BAMLH0A0HYM2":
            raw_hy_oas = stored
        elif series_id == "VIXCLS":
            raw_vix = stored
        if on_progress:
            on_progress(f"  {metric_name}: {stored} [{source}]")

    regime = derive_liquidity_regime(raw_hy_oas, raw_vix)
    if regime != "NA":
        metrics["Macro Liquidity Regime"] = (regime, "Derived (FRED HY OAS / VIX)")
    return metrics
