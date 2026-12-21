"""NAV retrieval for CEFs (Yahoo X<SYM>X) and BDCs (SEC EDGAR)."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from typing import Any

import requests

YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
DEFAULT_SEC_USER_AGENT = "findata-portfolio-tracker/0.1 (local-research)"

_INELIGIBLE_DESC_RE = re.compile(
    r"(%|\bPFD\b|\bPRF\b|\bPREF\b|\bNOTE\b|\bNT\b|\bCALLABLE\b|\bSER\b|\bSERIES\b)",
    re.IGNORECASE,
)


def is_nav_eligible(symbol: str, description: str = "") -> bool:
    """Return False for preferreds, baby bonds, and callable notes.

    Args:
        symbol: Ticker symbol.
        description: Security description from Schwab reference metadata.

    Returns:
        True when the security may have a valid fund/BDC NAV.
    """
    cleaned = symbol.strip().upper()
    if not cleaned or "-" in cleaned or "/" in cleaned:
        return False
    return not _INELIGIBLE_DESC_RE.search(description)


def fetch_yahoo_cef_nav(
    symbol: str,
    session: requests.Session | None = None,
) -> float | None:
    """Fetch daily CEF NAV from Yahoo Finance using the ``X<SYMBOL>X`` ticker.

    Args:
        symbol: Base CEF ticker (e.g. ``BBN``).
        session: Optional requests session for HTTP calls.

    Returns:
        Daily NAV value when available, otherwise ``None``.
    """
    client = session or requests.Session()
    nav_symbol = f"X{symbol.strip().upper()}X"
    try:
        resp = client.get(
            YAHOO_CHART_URL.format(symbol=nav_symbol),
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
        return round(float(price), 4)
    return None


def fetch_sec_ticker_map(
    user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
) -> dict[str, str]:
    """Fetch mapping of ticker symbols to zero-padded 10-digit SEC CIK strings.

    Args:
        user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.

    Returns:
        Mapping of uppercase ticker to 10-digit CIK string.
    """
    client = session or requests.Session()
    try:
        resp = client.get(
            SEC_TICKERS_URL,
            headers={"User-Agent": user_agent},
            timeout=20,
        )
    except requests.RequestException:
        return {}
    if not resp.ok:
        return {}
    raw = resp.json()
    if not isinstance(raw, dict):
        return {}
    return {
        str(entry["ticker"]).upper(): str(entry["cik_str"]).zfill(10)
        for entry in raw.values()
        if isinstance(entry, dict) and entry.get("ticker") and entry.get("cik_str")
    }


def extract_latest_sec_nav(facts: Mapping[str, Any]) -> float | None:
    """Extract the most recent ``us-gaap:NetAssetValuePerShare`` value.

    Args:
        facts: Parsed JSON payload from the SEC EDGAR company facts API.

    Returns:
        Latest positive NAV per share rounded to 4 decimals, or ``None``.
    """
    us_gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    nav_entry = us_gaap.get("NetAssetValuePerShare") or {}
    units = (nav_entry.get("units") or {}).get("USD/shares") or []
    valid = [
        item
        for item in units
        if isinstance(item.get("val"), (int, float))
        and not isinstance(item.get("val"), bool)
        and float(item["val"]) > 0
    ]
    if not valid:
        return None
    latest = max(
        valid,
        key=lambda item: (str(item.get("end") or ""), str(item.get("filed") or "")),
    )
    return round(float(latest["val"]), 4)


def fetch_sec_bdc_nav(
    cik: str,
    user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
) -> float | None:
    """Fetch the latest reported BDC NAV per share from SEC EDGAR.

    Args:
        cik: Zero-padded 10-digit SEC CIK string.
        user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.

    Returns:
        Latest NAV per share when reported, otherwise ``None``.
    """
    client = session or requests.Session()
    try:
        resp = client.get(
            SEC_COMPANY_FACTS_URL.format(cik=cik),
            headers={"User-Agent": user_agent},
            timeout=20,
        )
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    data = resp.json()
    if not isinstance(data, dict):
        return None
    return extract_latest_sec_nav(data)


def fetch_navs_with_sources(
    symbols: Collection[str],
    descriptions: Mapping[str, str] | None = None,
    *,
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[dict[str, float], dict[str, str]]:
    """Fetch NAVs and source security types (``CEF`` or ``BDC``).

    Args:
        symbols: Iterable of ticker symbols to look up.
        descriptions: Optional mapping of symbol to security description.
        sec_user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving status messages.

    Returns:
        Tuple of ``(navs_by_symbol, types_by_symbol)``.
    """
    client = session or requests.Session()
    desc_map = descriptions or {}
    eligible = sorted(
        {
            s.strip().upper()
            for s in symbols
            if is_nav_eligible(s, desc_map.get(s.strip().upper(), ""))
        }
    )
    if not eligible:
        return {}, {}

    navs: dict[str, float] = {}
    nav_types: dict[str, str] = {}
    remaining: list[str] = []
    for sym in eligible:
        cef_nav = fetch_yahoo_cef_nav(sym, session=client)
        if cef_nav is not None:
            navs[sym] = cef_nav
            nav_types[sym] = "CEF"
            if on_progress:
                on_progress(f"  NAV {sym}: {cef_nav} (Yahoo X{sym}X)")
        else:
            remaining.append(sym)

    if remaining:
        ticker_map = fetch_sec_ticker_map(sec_user_agent, session=client)
        for sym in remaining:
            cik = ticker_map.get(sym)
            if not cik:
                continue
            bdc_nav = fetch_sec_bdc_nav(cik, sec_user_agent, session=client)
            if bdc_nav is not None:
                navs[sym] = bdc_nav
                nav_types[sym] = "BDC"
                if on_progress:
                    on_progress(f"  NAV {sym}: {bdc_nav} (SEC EDGAR)")
    return navs, nav_types


def fetch_navs(
    symbols: Collection[str],
    descriptions: Mapping[str, str] | None = None,
    *,
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, float]:
    """Fetch NAVs for CEFs (Yahoo ``X<SYM>X``) and BDCs (SEC EDGAR).

    Args:
        symbols: Iterable of ticker symbols to look up.
        descriptions: Optional mapping of symbol to security description.
        sec_user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving status messages.

    Returns:
        Mapping of symbol to fetched NAV value.
    """
    navs, _ = fetch_navs_with_sources(
        symbols,
        descriptions,
        sec_user_agent=sec_user_agent,
        session=session,
        on_progress=on_progress,
    )
    return navs
