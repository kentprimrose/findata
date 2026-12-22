"""Local SQLite time-series store and backfill for prices, NAVs, and dividends."""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import statistics
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from findata.nav import (
    DEFAULT_SEC_USER_AGENT,
    fetch_sec_ticker_map,
    is_nav_eligible,
)
from findata.schwab import (
    fetch_accounts_with_positions,
    fetch_quote_metadata,
    load_schwab_config,
)
from findata.sheets import SheetsClient, SheetsError
from findata.universe import (
    DEFAULT_UNIVERSE,
    UNIVERSE_TAB_NAME,
    active_entries,
    parse_universe_rows,
    universe_descriptions,
)

DEFAULT_HISTORY_DB = "~/.local/state/findata/history.sqlite3"
DEFAULT_SCHWAB_CONFIG = "~/.config/findata/schwab.json"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
SEC_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

_PREFERRED_DASH_RE = re.compile(r"^([A-Z]+)-([A-Z])$")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS daily_prices (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    close REAL NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS daily_navs (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    nav REAL NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS dividends (
    symbol TEXT NOT NULL,
    ex_date TEXT NOT NULL,
    amount REAL NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (symbol, ex_date)
);
"""


def to_yahoo_symbol(symbol: str) -> str:
    """Convert a Schwab position symbol to its Yahoo Finance ticker.

    Preferred shares ``ROOT-X`` use ``ROOT-PX`` on Yahoo Finance.

    Args:
        symbol: Position symbol from Schwab.

    Returns:
        Yahoo Finance ticker string.
    """
    cleaned = symbol.strip().upper()
    match = _PREFERRED_DASH_RE.match(cleaned)
    if match:
        return f"{match.group(1)}-P{match.group(2)}"
    return cleaned


class HistoryStore:
    """SQLite persistence layer for historical prices, NAVs, and dividends."""

    def __init__(self, path: Path) -> None:
        """Open (and initialize if missing) the SQLite history database.

        Args:
            path: Filesystem path to the SQLite database file.
        """
        self.path = path.expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()
        os.chmod(self.path, 0o600)

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def __enter__(self) -> HistoryStore:
        """Return the open store for use as a context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the store when exiting a context manager."""
        self.close()

    def upsert_prices(
        self,
        symbol: str,
        rows: Sequence[tuple[str, float]],
        source: str,
    ) -> int:
        """Insert or replace daily closing prices for ``symbol``.

        Args:
            symbol: Uppercase ticker symbol.
            rows: Sequence of ``(YYYY-MM-DD, close)`` pairs.
            source: Source tag (e.g. ``yahoo`` or ``schwab``).

        Returns:
            Number of rows written.
        """
        if not rows:
            return 0
        sym = symbol.strip().upper()
        self._conn.executemany(
            "INSERT OR REPLACE INTO daily_prices (symbol, date, close, source) "
            "VALUES (?, ?, ?, ?)",
            [(sym, d, float(c), source) for d, c in rows],
        )
        self._conn.commit()
        return len(rows)

    def upsert_navs(
        self,
        symbol: str,
        rows: Sequence[tuple[str, float]],
        source: str,
    ) -> int:
        """Insert or replace historical NAV points for ``symbol``.

        Args:
            symbol: Uppercase ticker symbol.
            rows: Sequence of ``(YYYY-MM-DD, nav)`` pairs.
            source: Source tag (e.g. ``yahoo_cef`` or ``sec_edgar``).

        Returns:
            Number of rows written.
        """
        if not rows:
            return 0
        sym = symbol.strip().upper()
        self._conn.executemany(
            "INSERT OR REPLACE INTO daily_navs (symbol, date, nav, source) "
            "VALUES (?, ?, ?, ?)",
            [(sym, d, float(n), source) for d, n in rows],
        )
        self._conn.commit()
        return len(rows)

    def upsert_dividends(
        self,
        symbol: str,
        rows: Sequence[tuple[str, float]],
        source: str,
    ) -> int:
        """Insert or replace historical ex-dividend distributions.

        Args:
            symbol: Uppercase ticker symbol.
            rows: Sequence of ``(YYYY-MM-DD, amount)`` pairs.
            source: Source tag (e.g. ``yahoo``).

        Returns:
            Number of rows written.
        """
        if not rows:
            return 0
        sym = symbol.strip().upper()
        self._conn.executemany(
            "INSERT OR REPLACE INTO dividends (symbol, ex_date, amount, source) "
            "VALUES (?, ?, ?, ?)",
            [(sym, d, float(a), source) for d, a in rows],
        )
        self._conn.commit()
        return len(rows)

    def get_prices(self, symbol: str) -> list[tuple[str, float]]:
        """Return chronologically ordered ``(date, close)`` rows for ``symbol``."""
        cur = self._conn.execute(
            "SELECT date, close FROM daily_prices WHERE symbol = ? ORDER BY date ASC",
            (symbol.strip().upper(),),
        )
        return [(str(d), float(c)) for d, c in cur.fetchall()]

    def get_navs(self, symbol: str) -> list[tuple[str, float]]:
        """Return chronologically ordered ``(date, nav)`` rows for ``symbol``."""
        cur = self._conn.execute(
            "SELECT date, nav FROM daily_navs WHERE symbol = ? ORDER BY date ASC",
            (symbol.strip().upper(),),
        )
        return [(str(d), float(n)) for d, n in cur.fetchall()]

    def get_dividends(self, symbol: str) -> list[tuple[str, float]]:
        """Return chronologically ordered ``(ex_date, amount)`` rows for ``symbol``."""
        cur = self._conn.execute(
            "SELECT ex_date, amount FROM dividends "
            "WHERE symbol = ? ORDER BY ex_date ASC",
            (symbol.strip().upper(),),
        )
        return [(str(d), float(a)) for d, a in cur.fetchall()]

    def table_counts(self) -> dict[str, int]:
        """Return row counts for each table in the history store."""
        counts: dict[str, int] = {}
        for table in ("daily_prices", "daily_navs", "dividends"):
            cur = self._conn.execute(f"SELECT COUNT(*) FROM {table}")
            counts[table] = int(cur.fetchone()[0])
        return counts


def _epoch_to_iso_date(ts: int | float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%d")


def fetch_yahoo_history(
    symbol: str,
    *,
    range_: str = "5y",
    include_dividends: bool = True,
    session: requests.Session | None = None,
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """Fetch daily closes (and optionally dividends) from Yahoo Finance.

    Args:
        symbol: Yahoo Finance ticker symbol (e.g. ``BBN``, ``XBBNX``, ``RITM-PD``).
        range_: Yahoo Finance range string (default ``5y``).
        include_dividends: When true, also parse ``events.dividends``.
        session: Optional requests session for HTTP calls.

    Returns:
        Tuple of ``(price_rows, dividend_rows)``.
    """
    client = session or requests.Session()
    params: dict[str, str] = {"range": range_, "interval": "1d"}
    if include_dividends:
        params["events"] = "div"
    try:
        resp = client.get(
            YAHOO_CHART_URL.format(symbol=symbol),
            params=params,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
    except requests.RequestException:
        return [], []
    if not resp.ok:
        return [], []

    results = resp.json().get("chart", {}).get("result") or []
    if not results:
        return [], []
    chart = results[0]
    timestamps = chart.get("timestamp") or []
    quote_block = (chart.get("indicators") or {}).get("quote") or [{}]
    closes = quote_block[0].get("close") or []

    prices: list[tuple[str, float]] = []
    for ts, close in zip(timestamps, closes, strict=False):
        if (
            isinstance(close, (int, float))
            and not isinstance(close, bool)
            and close > 0
        ):
            prices.append((_epoch_to_iso_date(ts), round(float(close), 4)))

    dividends: list[tuple[str, float]] = []
    if include_dividends:
        raw_divs = (chart.get("events") or {}).get("dividends") or {}
        for entry in raw_divs.values():
            amt = entry.get("amount")
            dt = entry.get("date")
            if (
                isinstance(amt, (int, float))
                and not isinstance(amt, bool)
                and amt > 0
                and isinstance(dt, (int, float))
            ):
                dividends.append((_epoch_to_iso_date(dt), round(float(amt), 6)))
        dividends.sort(key=lambda item: item[0])

    return prices, dividends


def extract_sec_nav_history(facts: Mapping[str, Any]) -> list[tuple[str, float]]:
    """Extract all historical ``NetAssetValuePerShare`` points from SEC EDGAR.

    When multiple filings report the same period ``end`` date, keeps the value
    from the most recently ``filed`` report.

    Args:
        facts: Parsed JSON payload from the SEC EDGAR company facts API.

    Returns:
        Chronologically sorted list of ``(end_date, nav)`` pairs.
    """
    us_gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    units = ((us_gaap.get("NetAssetValuePerShare") or {}).get("units") or {}).get(
        "USD/shares"
    ) or []

    by_end: dict[str, tuple[str, float]] = {}
    for item in units:
        end_date = str(item.get("end") or "")
        filed = str(item.get("filed") or "")
        val = item.get("val")
        if (
            not end_date
            or not isinstance(val, (int, float))
            and not isinstance(val, bool)
        ):
            continue
        if isinstance(val, bool) or float(val) <= 0:
            continue
        prior = by_end.get(end_date)
        if prior is None or filed >= prior[0]:
            by_end[end_date] = (filed, round(float(val), 4))

    return sorted((d, pair[1]) for d, pair in by_end.items())


def fetch_sec_nav_history(
    cik: str,
    user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
) -> list[tuple[str, float]]:
    """Fetch all historical BDC NAV entries for a CIK from SEC EDGAR."""
    client = session or requests.Session()
    try:
        resp = client.get(
            SEC_COMPANY_FACTS_URL.format(cik=cik),
            headers={"User-Agent": user_agent},
            timeout=20,
        )
    except requests.RequestException:
        return []
    if not resp.ok:
        return []
    data = resp.json()
    if not isinstance(data, dict):
        return []
    return extract_sec_nav_history(data)


def _align_discounts(
    prices: Sequence[tuple[str, float]],
    navs: Sequence[tuple[str, float]],
) -> list[tuple[str, float]]:
    if not prices or not navs:
        return []
    aligned: list[tuple[str, float]] = []
    nav_idx = 0
    current_nav: float | None = None
    for p_date, price in prices:
        while nav_idx < len(navs) and navs[nav_idx][0] <= p_date:
            current_nav = navs[nav_idx][1]
            nav_idx += 1
        if current_nav and current_nav > 0:
            aligned.append((p_date, (price - current_nav) / current_nav))
    return aligned


def compute_discount_zscore(
    prices: Sequence[tuple[str, float]],
    navs: Sequence[tuple[str, float]],
    lookback_days: int = 365,
) -> float | None:
    """Compute the trailing discount/premium Z-score from aligned history.

    Quarterly NAV observations (e.g., BDCs) are forward-filled across daily
    trading dates.

    Args:
        prices: Chronologically sorted ``(date, close)`` pairs.
        navs: Chronologically sorted ``(date, nav)`` pairs.
        lookback_days: Trailing calendar-day window (e.g. ``365`` or ``1825``).

    Returns:
        Z-score rounded to 2 decimals, or ``None`` if insufficient history.
    """
    aligned = _align_discounts(prices, navs)
    if len(aligned) < 10:
        return None
    latest_date = datetime.strptime(aligned[-1][0], "%Y-%m-%d").replace(tzinfo=UTC)
    cutoff = (latest_date - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    window = [disc for dt, disc in aligned if dt >= cutoff]
    if len(window) < 10:
        return None
    stdev = statistics.pstdev(window)
    if stdev == 0:
        return 0.0
    return round((window[-1] - statistics.fmean(window)) / stdev, 2)


def compute_nav_total_return(
    navs: Sequence[tuple[str, float]],
    dividends: Sequence[tuple[str, float]],
    years: int,
    *,
    annualize: bool = True,
) -> float | None:
    """Compute trailing NAV total return (price-independent) over ``years``.

    Requires NAV observations spanning at least 85% of the requested horizon.
    Returns an annualized decimal rate when ``annualize=True`` and ``years > 1``,
    otherwise a cumulative decimal return.

    Args:
        navs: Chronologically sorted ``(YYYY-MM-DD, nav)`` pairs.
        dividends: Chronologically sorted ``(YYYY-MM-DD, amount)`` pairs.
        years: Horizon in years (e.g. ``1``, ``3``, ``5``).
        annualize: Whether to annualize multi-year horizons.

    Returns:
        Decimal return rounded to 4 places, or ``None`` if history is too short.
    """
    if len(navs) < 2 or years <= 0:
        return None
    end_date_str, end_nav = navs[-1]
    if end_nav <= 0:
        return None
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d").replace(tzinfo=UTC)
    target_dt = end_dt - timedelta(days=365 * years)

    # Pick the observation closest to target_dt (preferring on/before target_dt).
    start_date_str, start_nav = min(
        navs[:-1],
        key=lambda item: abs(
            (
                datetime.strptime(item[0], "%Y-%m-%d").replace(tzinfo=UTC) - target_dt
            ).days
        ),
    )
    if start_nav <= 0:
        return None
    start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").replace(tzinfo=UTC)
    actual_days = (end_dt - start_dt).days
    if actual_days < int(365 * years * 0.85):
        return None

    div_sum = sum(
        amt for ex_dt, amt in dividends if start_date_str < ex_dt <= end_date_str
    )
    total_ret = (end_nav - start_nav + div_sum) / start_nav
    if total_ret <= -1.0:
        return None
    if annualize and years > 1:
        actual_years = actual_days / 365.25
        return round((1.0 + total_ret) ** (1.0 / actual_years) - 1.0, 4)
    return round(total_ret, 4)


def compute_multi_year_roe(
    navs: Sequence[tuple[str, float]],
    dividends: Sequence[tuple[str, float]],
    max_years: int = 3,
) -> tuple[float, str] | None:
    """Compute annualized NAV ROE (dividends + NAV change) up to ``max_years``.

    Falls back to the longest available horizon (>= 1 year) for newer issuers.

    Args:
        navs: Chronologically sorted ``(YYYY-MM-DD, nav)`` pairs.
        dividends: Chronologically sorted ``(YYYY-MM-DD, amount)`` pairs.
        max_years: Preferred lookback window in years.

    Returns:
        Tuple of ``(annualized_roe_decimal, window_label)`` or ``None``.
    """
    for yrs in range(max_years, 0, -1):
        val = compute_nav_total_return(navs, dividends, yrs, annualize=True)
        if val is not None:
            return val, f"{yrs}Y Ann."
    return None


def _median_spread(
    members: Sequence[str],
    values: Mapping[str, float],
) -> dict[str, float]:
    vals = [values[s] for s in members if s in values]
    if len(vals) < 2:
        return {}
    med = statistics.median(vals)
    return {s: round(values[s] - med, 4) for s in members if s in values}


def compute_peer_spreads(
    discounts_by_sym: Mapping[str, float],
    yields_by_sym: Mapping[str, float],
    types_by_sym: Mapping[str, str],
    sleeves_by_sym: Mapping[str, str] | None = None,
) -> tuple[dict[str, float], dict[str, float]]:
    """Compute DSSP (discount spread) and YSSP (yield spread) vs peer median.

    When ``sleeves_by_sym`` is supplied, CEFs are grouped by their sector sleeve
    (e.g. ``CEF: Taxable Muni``) so spreads reflect true intra-sector peers.

    Args:
        discounts_by_sym: Mapping of uppercase symbol to current ``(P - NAV) / NAV``.
        yields_by_sym: Mapping of uppercase symbol to current dividend yield decimal.
        types_by_sym: Mapping of uppercase symbol to security type (e.g. ``BDC``).
        sleeves_by_sym: Optional mapping of uppercase symbol to sector sleeve.

    Returns:
        Tuple of ``(dssp_by_symbol, yssp_by_symbol)``.
    """
    sleeves = sleeves_by_sym or {}
    groups: dict[str, list[str]] = {}
    for sym, sec_type in types_by_sym.items():
        if sec_type == "BDC":
            groups.setdefault("BDC", []).append(sym)
        elif sec_type == "CEF":
            groups.setdefault(sleeves.get(sym) or "CEF", []).append(sym)

    dssp: dict[str, float] = {}
    yssp: dict[str, float] = {}
    for members in groups.values():
        dssp.update(_median_spread(members, discounts_by_sym))
        yssp.update(_median_spread(members, yields_by_sym))
    return dssp, yssp


def _symbol_history_metrics(
    p_hist: Sequence[tuple[str, float]],
    n_hist: Sequence[tuple[str, float]],
    d_hist: Sequence[tuple[str, float]],
) -> dict[str, tuple[float, str]]:
    sym_metrics: dict[str, tuple[float, str]] = {}
    for yrs, label in (
        (1, "Valn-Adj NAV TR (1Y)"),
        (3, "Valn-Adj NAV TR (3Y)"),
        (5, "Valn-Adj NAV TR (5Y)"),
    ):
        tr = compute_nav_total_return(n_hist, d_hist, yrs, annualize=(yrs > 1))
        if tr is not None:
            sym_metrics[label] = (tr, "SQLite History")

    for days, label in (
        (365, "Discount Z-Score (1Y)"),
        (1825, "Discount Z-Score (5Y)"),
    ):
        z = compute_discount_zscore(p_hist, n_hist, lookback_days=days)
        if z is not None:
            sym_metrics[label] = (z, "SQLite History")

    roe = compute_multi_year_roe(n_hist, d_hist, max_years=3)
    if roe is not None:
        sym_metrics["Multi-Year ROE"] = (roe[0], f"SQLite History ({roe[1]})")
    return sym_metrics


def compute_history_metrics(
    store: HistoryStore,
    symbols: Collection[str],
    types_by_sym: Mapping[str, str],
    *,
    sleeves_by_sym: Mapping[str, str] | None = None,
    current_prices: Mapping[str, float] | None = None,
    current_navs: Mapping[str, float] | None = None,
    current_yields: Mapping[str, float] | None = None,
    as_of_date: str | None = None,
) -> dict[str, dict[str, tuple[float, str]]]:
    """Append latest prices/NAVs to SQLite and compute Tier 1 history metrics.

    Args:
        store: Open ``HistoryStore`` database.
        symbols: Uppercase ticker symbols in the current portfolio or universe.
        types_by_sym: Mapping of uppercase symbol to security type.
        sleeves_by_sym: Optional mapping of symbol to peer sleeve for DSSP/YSSP.
        current_prices: Optional latest market prices to append for today.
        current_navs: Optional latest NAVs to append for today.
        current_yields: Optional current dividend yields (decimal) for YSSP.
        as_of_date: Optional ``YYYY-MM-DD`` date for today's append.

    Returns:
        Nested mapping ``symbol -> {metric_name: (value, source_label)}``.
    """
    today = as_of_date or datetime.now(UTC).strftime("%Y-%m-%d")
    prices_now = current_prices or {}
    navs_now = current_navs or {}
    yields_now = current_yields or {}

    discounts_now: dict[str, float] = {}
    results: dict[str, dict[str, tuple[float, str]]] = {}

    for raw_sym in sorted({s.strip().upper() for s in symbols if s.strip()}):
        if raw_sym in prices_now and prices_now[raw_sym] > 0:
            store.upsert_prices(raw_sym, [(today, prices_now[raw_sym])], "schwab")
        if raw_sym in navs_now and navs_now[raw_sym] > 0:
            src = "yahoo_cef" if types_by_sym.get(raw_sym) == "CEF" else "sec_edgar"
            store.upsert_navs(raw_sym, [(today, navs_now[raw_sym])], src)

        p_hist = store.get_prices(raw_sym)
        n_hist = store.get_navs(raw_sym)
        if not n_hist:
            continue

        latest_p = prices_now.get(raw_sym) or (p_hist[-1][1] if p_hist else None)
        latest_n = navs_now.get(raw_sym) or n_hist[-1][1]
        if latest_p and latest_n and latest_n > 0:
            discounts_now[raw_sym] = (latest_p - latest_n) / latest_n

        sym_metrics = _symbol_history_metrics(
            p_hist, n_hist, store.get_dividends(raw_sym)
        )
        if sym_metrics:
            results[raw_sym] = sym_metrics

    dssp, yssp = compute_peer_spreads(
        discounts_now, yields_now, types_by_sym, sleeves_by_sym=sleeves_by_sym
    )
    sleeves_map = sleeves_by_sym or {}
    for sym, val in dssp.items():
        grp = sleeves_map.get(sym) or types_by_sym.get(sym, "")
        results.setdefault(sym, {})["DSSP (Discount Spread vs Peers)"] = (
            val,
            f"SQLite Peer Group ({grp})",
        )
    for sym, val in yssp.items():
        grp = sleeves_map.get(sym) or types_by_sym.get(sym, "")
        results.setdefault(sym, {})["YSSP (Yield Spread vs Peers)"] = (
            val,
            f"SQLite Peer Group ({grp})",
        )
    return results


def infer_dividend_fallback(
    dividends: Sequence[tuple[str, float]],
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Infer ``divFreq``, ``divAmount``, and ``divExDate`` from SQLite history.

    Used when Schwab's quote endpoint omits dividend frequency/dates (e.g. BCSF).

    Args:
        dividends: Chronologically sorted ``(ex_date, amount)`` pairs.
        as_of_date: Optional ``YYYY-MM-DD`` reference date (defaults to UTC today).

    Returns:
        Dictionary of inferred Schwab-compatible fundamental keys, or empty dict.
    """
    if not dividends:
        return {}
    ref_dt = (
        datetime.strptime(as_of_date, "%Y-%m-%d").replace(tzinfo=UTC)
        if as_of_date
        else datetime.now(UTC)
    )
    cutoff = (ref_dt - timedelta(days=380)).strftime("%Y-%m-%d")
    recent = [(d, amt) for d, amt in dividends if d >= cutoff and amt > 0]
    if not recent:
        return {}
    count = len(recent)
    if count >= 10:
        freq = 12
    elif count >= 3:
        freq = 4
    elif count == 2:
        freq = 2
    else:
        freq = 1
    latest_date, latest_amt = recent[-1]
    return {
        "divFreq": freq,
        "divAmount": round(latest_amt * freq, 4),
        "divExDate": f"{latest_date}T00:00:00Z",
    }


def _backfill_sec_navs(
    store: HistoryStore,
    symbols: Sequence[str],
    sec_user_agent: str,
    client: requests.Session,
    on_progress: Callable[[str], None] | None,
) -> int:
    if not symbols:
        return 0
    if on_progress:
        on_progress(f"Fetching SEC EDGAR ticker map for {len(symbols)} symbols...")
    ticker_map = fetch_sec_ticker_map(sec_user_agent, session=client)
    written = 0
    for sym in symbols:
        cik = ticker_map.get(sym)
        if not cik:
            continue
        sec_navs = fetch_sec_nav_history(cik, sec_user_agent, session=client)
        if sec_navs:
            written += store.upsert_navs(sym, sec_navs, "sec_edgar")
            if on_progress:
                on_progress(f"  {sym}: {len(sec_navs)} BDC NAVs (SEC CIK {cik})")
    return written


def backfill_history(
    store: HistoryStore,
    symbols: Collection[str],
    descriptions: Mapping[str, str] | None = None,
    *,
    range_: str = "5y",
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Backfill historical prices, dividends, and NAVs for the given symbols.

    Args:
        store: Open ``HistoryStore`` database.
        symbols: Iterable of portfolio ticker symbols.
        descriptions: Optional mapping of symbol to Schwab reference description.
        range_: Yahoo Finance history range (default ``5y``).
        sec_user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving progress messages.

    Returns:
        Summary counts dictionary (``prices``, ``navs``, ``dividends`` written).
    """
    client = session or requests.Session()
    desc_map = descriptions or {}
    unique = sorted({s.strip().upper() for s in symbols if s.strip()})
    totals = {"prices": 0, "navs": 0, "dividends": 0}
    needs_sec: list[str] = []

    for sym in unique:
        ysym = to_yahoo_symbol(sym)
        if on_progress:
            on_progress(f"Backfilling price & dividend history for {sym} ({ysym})...")
        prices, divs = fetch_yahoo_history(
            ysym, range_=range_, include_dividends=True, session=client
        )
        totals["prices"] += store.upsert_prices(sym, prices, "yahoo")
        totals["dividends"] += store.upsert_dividends(sym, divs, "yahoo")
        if on_progress:
            on_progress(f"  {sym}: {len(prices)} prices, {len(divs)} dividends")

        if not is_nav_eligible(sym, desc_map.get(sym, "")):
            continue
        nav_sym = f"X{sym}X"
        cef_navs, _ = fetch_yahoo_history(
            nav_sym, range_=range_, include_dividends=False, session=client
        )
        if cef_navs:
            totals["navs"] += store.upsert_navs(sym, cef_navs, "yahoo_cef")
            if on_progress:
                on_progress(f"  {sym}: {len(cef_navs)} CEF NAVs ({nav_sym})")
        else:
            needs_sec.append(sym)

    totals["navs"] += _backfill_sec_navs(
        store, needs_sec, sec_user_agent, client, on_progress
    )
    return totals


def _load_universe_for_backfill(
    google_key: Path,
    spreadsheet_id: str,
    log: Callable[[str], None],
) -> tuple[list[str], dict[str, str]]:
    entries = list(DEFAULT_UNIVERSE)
    if google_key.expanduser().is_file() and spreadsheet_id:
        try:
            sheets = SheetsClient.from_service_account(spreadsheet_id, google_key)
            rows = sheets.read_tab_values(UNIVERSE_TAB_NAME)
            parsed = parse_universe_rows(rows)
            if parsed:
                entries = parsed
                log(
                    f"Loaded {len(entries)} symbols from Google Sheets "
                    f"'{UNIVERSE_TAB_NAME}' tab."
                )
        except SheetsError:
            log(
                f"'{UNIVERSE_TAB_NAME}' tab not available yet; "
                f"using {len(entries)} built-in Universe defaults."
            )
    active = active_entries(entries)
    return [e.symbol for e in active], dict(universe_descriptions(active))


def _build_backfill_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="findata-backfill",
        description="Backfill historical prices, NAVs, and dividends into SQLite.",
    )
    parser.add_argument(
        "--schwab-config",
        default=os.environ.get("FINDATA_SCHWAB_CONFIG", DEFAULT_SCHWAB_CONFIG),
        help=f"Path to Schwab config JSON (default: {DEFAULT_SCHWAB_CONFIG}).",
    )
    parser.add_argument(
        "--google-key",
        default=os.environ.get(
            "FINDATA_GOOGLE_KEY", "~/.config/findata/google-sa.json"
        ),
        help="Path to Google service account key JSON (for Universe tab).",
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.environ.get(
            "FINDATA_SPREADSHEET_ID",
            "1TvE3avcU2xP2OprBNfiaE6HTCnNNEQGRrw8Ec1xQFjU",
        ),
        help="Target Google Spreadsheet ID (for Universe tab).",
    )
    parser.add_argument(
        "--history-db",
        default=os.environ.get("FINDATA_HISTORY_DB", DEFAULT_HISTORY_DB),
        help=f"Path to SQLite history database (default: {DEFAULT_HISTORY_DB}).",
    )
    parser.add_argument(
        "--range",
        dest="range_",
        default="5y",
        help="Yahoo Finance history range (default: 5y).",
    )
    parser.add_argument(
        "--holdings-only",
        action="store_true",
        help="Backfill only current Schwab holdings (skip Universe candidates).",
    )
    parser.add_argument(
        "--universe-only",
        action="store_true",
        help="Backfill only Universe candidates (skip Schwab positions lookup).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Report step-by-step backfill progress.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for backfilling the local SQLite history database."""
    args = _build_backfill_parser().parse_args(argv)

    def log(msg: str) -> None:
        if args.verbose:
            print(msg, flush=True)

    cfg = load_schwab_config(Path(args.schwab_config))
    symbol_set: set[str] = set()
    descriptions: dict[str, str] = {}

    if not args.universe_only:
        log("Fetching current Schwab holdings symbols...")
        accounts = fetch_accounts_with_positions(cfg)
        held = {
            str((pos.get("instrument") or {}).get("symbol") or "").strip().upper()
            for entry in accounts
            for pos in (entry.get("securitiesAccount") or {}).get("positions") or []
            if (pos.get("instrument") or {}).get("symbol")
        }
        symbol_set.update(held)
        log(f"Found {len(held)} held symbols.")

    if not args.holdings_only:
        uni_syms, uni_descs = _load_universe_for_backfill(
            Path(args.google_key), args.spreadsheet_id, log
        )
        symbol_set.update(uni_syms)
        descriptions.update(uni_descs)

    symbols = sorted(symbol_set)
    log(f"Total unique symbols to backfill ({len(symbols)}): {', '.join(symbols)}")
    _, schwab_descs = fetch_quote_metadata(cfg, symbols)
    descriptions.update(schwab_descs)
    sec_ua = os.environ.get("FINDATA_SEC_USER_AGENT", DEFAULT_SEC_USER_AGENT)

    with HistoryStore(Path(args.history_db)) as store:
        written = backfill_history(
            store,
            symbols,
            descriptions,
            range_=args.range_,
            sec_user_agent=sec_ua,
            on_progress=log if args.verbose else None,
        )
        counts = store.table_counts()

    print(
        f"Backfill complete into {Path(args.history_db).expanduser()}: "
        f"wrote {written['prices']} prices, {written['navs']} NAVs, "
        f"{written['dividends']} dividends "
        f"(db totals: {counts['daily_prices']} prices, "
        f"{counts['daily_navs']} NAVs, {counts['dividends']} dividends)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
