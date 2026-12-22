"""Fixed-income terms, NY Fed SOFR, and YTC/YTW/Stripped Yield math."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import requests

from findata.holdings import CellValue

NYFED_SOFR_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json"
TERMS_TAB_NAME = "Terms"

TERMS_HEADERS: list[str] = [
    "Symbol",
    "Par",
    "Coupon %",
    "Freq",
    "Call Date",
    "Call Price",
    "Maturity Date",
    "Reset Benchmark",
    "Reset Spread %",
    "Reset Date",
    "Cumulative",
    "Issuer Ticker",
]


@dataclass(frozen=True, slots=True)
class SecurityTerm:
    """Contract terms for a preferred share or exchange-traded baby bond."""

    symbol: str
    par: float
    coupon_pct: float
    freq: int
    call_date: str
    call_price: float
    maturity_date: str
    reset_benchmark: str
    reset_spread_pct: float | None
    reset_date: str
    cumulative: str
    issuer_ticker: str


DEFAULT_SECURITY_TERMS: dict[str, SecurityTerm] = {
    "ADAMG": SecurityTerm(
        symbol="ADAMG",
        par=25.0,
        coupon_pct=9.125,
        freq=4,
        call_date="2027-04-01",
        call_price=25.0,
        maturity_date="2030-04-01",
        reset_benchmark="Fixed",
        reset_spread_pct=None,
        reset_date="",
        cumulative="Debt (Senior Note)",
        issuer_ticker="ADAM",
    ),
    "AGNCN": SecurityTerm(
        symbol="AGNCN",
        par=25.0,
        coupon_pct=7.0,
        freq=4,
        call_date="2022-10-15",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="SOFR",
        reset_spread_pct=5.373,
        reset_date="2022-10-15",
        cumulative="Yes",
        issuer_ticker="AGNC",
    ),
    "AOMN": SecurityTerm(
        symbol="AOMN",
        par=25.0,
        coupon_pct=9.5,
        freq=4,
        call_date="2026-07-30",
        call_price=25.0,
        maturity_date="2029-07-30",
        reset_benchmark="Fixed",
        reset_spread_pct=None,
        reset_date="",
        cumulative="Debt (Senior Note)",
        issuer_ticker="AOMR",
    ),
    "EFC-B": SecurityTerm(
        symbol="EFC-B",
        par=25.0,
        coupon_pct=6.25,
        freq=4,
        call_date="2027-01-30",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="5Y UST",
        reset_spread_pct=4.99,
        reset_date="2027-01-30",
        cumulative="Yes",
        issuer_ticker="EFC",
    ),
    "EFC-C": SecurityTerm(
        symbol="EFC-C",
        par=25.0,
        coupon_pct=8.625,
        freq=4,
        call_date="2028-04-30",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="5Y UST",
        reset_spread_pct=5.13,
        reset_date="2028-04-30",
        cumulative="Yes",
        issuer_ticker="EFC",
    ),
    "GAINZ": SecurityTerm(
        symbol="GAINZ",
        par=25.0,
        coupon_pct=4.875,
        freq=4,
        call_date="2023-11-01",
        call_price=25.0,
        maturity_date="2028-11-01",
        reset_benchmark="Fixed",
        reset_spread_pct=None,
        reset_date="",
        cumulative="Debt (Senior Note)",
        issuer_ticker="GAIN",
    ),
    "NLY-F": SecurityTerm(
        symbol="NLY-F",
        par=25.0,
        coupon_pct=6.95,
        freq=4,
        call_date="2022-09-30",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="SOFR",
        reset_spread_pct=5.255,
        reset_date="2022-09-30",
        cumulative="Yes",
        issuer_ticker="NLY",
    ),
    "NLY-G": SecurityTerm(
        symbol="NLY-G",
        par=25.0,
        coupon_pct=6.5,
        freq=4,
        call_date="2023-03-31",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="SOFR",
        reset_spread_pct=4.434,
        reset_date="2023-03-31",
        cumulative="Yes",
        issuer_ticker="NLY",
    ),
    "OXSQH": SecurityTerm(
        symbol="OXSQH",
        par=25.0,
        coupon_pct=7.75,
        freq=4,
        call_date="2027-07-31",
        call_price=25.0,
        maturity_date="2030-07-31",
        reset_benchmark="Fixed",
        reset_spread_pct=None,
        reset_date="",
        cumulative="Debt (Senior Note)",
        issuer_ticker="OXSQ",
    ),
    "RITM-A": SecurityTerm(
        symbol="RITM-A",
        par=25.0,
        coupon_pct=7.5,
        freq=4,
        call_date="2024-08-15",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="SOFR",
        reset_spread_pct=6.064,
        reset_date="2024-08-15",
        cumulative="Yes",
        issuer_ticker="RITM",
    ),
    "RITM-B": SecurityTerm(
        symbol="RITM-B",
        par=25.0,
        coupon_pct=7.125,
        freq=4,
        call_date="2024-08-15",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="SOFR",
        reset_spread_pct=5.902,
        reset_date="2024-08-15",
        cumulative="Yes",
        issuer_ticker="RITM",
    ),
    "RITM-D": SecurityTerm(
        symbol="RITM-D",
        par=25.0,
        coupon_pct=7.0,
        freq=4,
        call_date="2031-11-15",
        call_price=25.0,
        maturity_date="",
        reset_benchmark="5Y UST",
        reset_spread_pct=6.223,
        reset_date="2031-11-15",
        cumulative="Yes",
        issuer_ticker="RITM",
    ),
    "RWAYL": SecurityTerm(
        symbol="RWAYL",
        par=25.0,
        coupon_pct=7.5,
        freq=4,
        call_date="2024-07-28",
        call_price=25.0,
        maturity_date="2027-07-28",
        reset_benchmark="Fixed",
        reset_spread_pct=None,
        reset_date="",
        cumulative="Debt (Senior Note)",
        issuer_ticker="RWAY",
    ),
}


def term_to_row(term: SecurityTerm) -> list[CellValue]:
    """Serialize a ``SecurityTerm`` into a ``Terms`` tab row."""
    return [
        term.symbol,
        term.par,
        term.coupon_pct,
        term.freq,
        term.call_date,
        term.call_price,
        term.maturity_date,
        term.reset_benchmark,
        "" if term.reset_spread_pct is None else term.reset_spread_pct,
        term.reset_date,
        term.cumulative,
        term.issuer_ticker,
    ]


def default_terms_rows() -> list[list[CellValue]]:
    """Build initial headered rows for the ``Terms`` tab."""
    rows: list[list[CellValue]] = [list(TERMS_HEADERS)]
    for sym in sorted(DEFAULT_SECURITY_TERMS):
        rows.append(term_to_row(DEFAULT_SECURITY_TERMS[sym]))
    return rows


def merge_missing_default_terms(
    existing_rows: Sequence[Sequence[str]],
    symbols_to_seed: Sequence[str] | None = None,
) -> tuple[list[list[CellValue]], int]:
    """Append missing default term rows without altering user-edited rows.

    Args:
        existing_rows: Current rows read from the ``Terms`` tab.
        symbols_to_seed: Optional subset of symbols to ensure are present.

    Returns:
        Tuple of ``(merged_rows, added_count)``.
    """
    if len(existing_rows) < 2:
        seed = default_terms_rows()
        return seed, len(seed) - 1

    existing = parse_terms_rows(existing_rows)
    candidates = (
        sorted(
            {s.upper() for s in symbols_to_seed if s.upper() in DEFAULT_SECURITY_TERMS}
        )
        if symbols_to_seed is not None
        else sorted(DEFAULT_SECURITY_TERMS)
    )
    merged: list[list[CellValue]] = [list(row) for row in existing_rows]
    added = 0
    for sym in candidates:
        if sym in existing:
            continue
        merged.append(term_to_row(DEFAULT_SECURITY_TERMS[sym]))
        added += 1
    return merged, added


def _parse_float(raw: str) -> float | None:
    cleaned = raw.strip().replace("$", "").replace(",", "").replace("%", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_terms_rows(rows: Sequence[Sequence[str]]) -> dict[str, SecurityTerm]:
    """Parse ``Terms`` tab rows into a ``symbol -> SecurityTerm`` mapping.

    Args:
        rows: Raw string rows from the ``Terms`` tab (including header row).

    Returns:
        Dictionary keyed by uppercase symbol.
    """
    if len(rows) < 2:
        return {}
    header = [" ".join(c.split()) for c in rows[0]]
    idx_map = {name: i for i, name in enumerate(header)}
    if "Symbol" not in idx_map:
        return {}

    def _cell(row: Sequence[str], col: str) -> str:
        idx = idx_map.get(col)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    parsed: dict[str, SecurityTerm] = {}
    for row in rows[1:]:
        sym = _cell(row, "Symbol").upper()
        if not sym:
            continue
        par = _parse_float(_cell(row, "Par")) or 25.0
        coupon = _parse_float(_cell(row, "Coupon %")) or 0.0
        freq = int(_parse_float(_cell(row, "Freq")) or 4)
        call_price = _parse_float(_cell(row, "Call Price")) or par
        parsed[sym] = SecurityTerm(
            symbol=sym,
            par=par,
            coupon_pct=coupon,
            freq=max(freq, 1),
            call_date=_cell(row, "Call Date"),
            call_price=call_price,
            maturity_date=_cell(row, "Maturity Date"),
            reset_benchmark=_cell(row, "Reset Benchmark") or "Fixed",
            reset_spread_pct=_parse_float(_cell(row, "Reset Spread %")),
            reset_date=_cell(row, "Reset Date"),
            cumulative=_cell(row, "Cumulative"),
            issuer_ticker=_cell(row, "Issuer Ticker").upper(),
        )
    return parsed


def fetch_nyfed_sofr(
    session: requests.Session | None = None,
) -> tuple[float, str] | None:
    """Fetch the latest Overnight SOFR rate from the NY Fed Markets API.

    Args:
        session: Optional requests session for HTTP calls.

    Returns:
        Tuple of ``(sofr_decimal, effective_date)`` or ``None`` on failure.
    """
    client = session or requests.Session()
    try:
        resp = client.get(NYFED_SOFR_URL, timeout=15)
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    rates: Any = resp.json().get("refRates") or []
    if not rates:
        return None
    rate = rates[0].get("percentRate")
    eff_date = str(rates[0].get("effectiveDate") or "")
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        return round(float(rate) / 100.0, 6), eff_date
    return None


def _parse_iso_date(raw: str) -> date | None:
    if len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def compute_yield_to_date(
    price: float,
    annual_coupon: float,
    redemption_price: float,
    years_to_event: float,
    freq: int = 4,
) -> float | None:
    """Solve periodic yield-to-call / yield-to-maturity via bisection.

    Args:
        price: Current market price per share/note.
        annual_coupon: Annual cash coupon in dollars (e.g. ``2.28125``).
        redemption_price: Par or call price paid at redemption.
        years_to_event: Time in years until call or maturity (> 0).
        freq: Coupon payments per year (default 4).

    Returns:
        Annualized nominal yield (decimal, rounded to 4 places), or ``None``.
    """
    if price <= 0 or redemption_price <= 0 or years_to_event <= 0 or freq <= 0:
        return None
    periods = years_to_event * freq
    pmt = annual_coupon / freq

    def _pv(annual_rate: float) -> float:
        r = annual_rate / freq
        if abs(r) < 1e-9:
            return pmt * periods + redemption_price
        disc = (1.0 + r) ** (-periods)
        return pmt * (1.0 - disc) / r + redemption_price * disc

    low, high = -0.95, 2.0
    if _pv(high) > price or _pv(low) < price:
        return None
    for _ in range(80):
        mid = (low + high) / 2.0
        if _pv(mid) > price:
            low = mid
        else:
            high = mid
    return round((low + high) / 2.0, 4)


def _call_warning(term: SecurityTerm, price: float | None, today: date) -> str | None:
    call_dt = _parse_iso_date(term.call_date)
    if call_dt is None:
        return None
    days_to_call = (call_dt - today).days
    above_call = price is not None and price >= term.call_price * 0.995
    if days_to_call <= 0:
        return "CALLABLE NOW (At/Above Par)" if above_call else "Callable (Below Par)"
    if days_to_call <= 90:
        return (
            f"IMMINENT ({days_to_call}d, Above Par)"
            if above_call
            else f"Near Call ({days_to_call}d, Below Par)"
        )
    return f"Protected ({days_to_call}d)"


def _worst_yield_candidates(
    term: SecurityTerm,
    price: float,
    annual_coupon: float,
    stripped_yield: float,
    *,
    sofr_decimal: float | None,
    ust5y_decimal: float | None,
    today: date,
) -> tuple[float | None, list[float]]:
    call_dt = _parse_iso_date(term.call_date)
    mat_dt = _parse_iso_date(term.maturity_date)
    ytc: float | None = None
    candidates: list[float] = []

    if call_dt is not None and call_dt > today:
        ytc = compute_yield_to_date(
            price,
            annual_coupon,
            term.call_price,
            (call_dt - today).days / 365.25,
            term.freq,
        )
        if ytc is not None:
            candidates.append(ytc)

    if mat_dt is not None and mat_dt > today:
        ytm = compute_yield_to_date(
            price,
            annual_coupon,
            term.par,
            (mat_dt - today).days / 365.25,
            term.freq,
        )
        if ytm is not None:
            candidates.append(ytm)
        return ytc, candidates

    bench = (
        sofr_decimal
        if term.reset_benchmark.upper() == "SOFR"
        else (ust5y_decimal if term.reset_benchmark.upper() == "5Y UST" else None)
    )
    if bench is not None and term.reset_spread_pct is not None:
        reset_coupon = term.par * (bench + term.reset_spread_pct / 100.0)
        candidates.append(round(reset_coupon / price, 4))
    candidates.append(stripped_yield)
    return ytc, candidates


def compute_fixed_income_metrics(
    term: SecurityTerm,
    price: float | None,
    *,
    annual_div_override: float | None = None,
    sofr_decimal: float | None = None,
    ust5y_decimal: float | None = None,
    as_of: date | None = None,
) -> dict[str, tuple[CellValue, str]]:
    """Compute Systematic Income fixed-income rubric metrics for a preferred/note.

    Args:
        term: Contract terms from the ``Terms`` tab.
        price: Latest market price per share/note.
        annual_div_override: Optional live annual dividend from Schwab (preferred
            when a fixed-to-reset preferred has already reset).
        sofr_decimal: Latest NY Fed SOFR rate (decimal).
        ust5y_decimal: Latest 5-Year Treasury yield (decimal).
        as_of: Optional evaluation date (defaults to UTC today).

    Returns:
        Mapping of rubric metric name to ``(value, source_label)``.
    """
    today = as_of or datetime.now(UTC).date()
    src = "Terms tab"
    metrics: dict[str, tuple[CellValue, str]] = {
        "Par / Liquidation Value": (term.par, src),
        "Call Price": (term.call_price, src),
    }
    if term.call_date:
        metrics["Call Date"] = (term.call_date, src)
    if term.cumulative:
        metrics["Cumulative Dividend"] = (term.cumulative, src)

    if term.reset_benchmark.lower() == "fixed" or term.reset_spread_pct is None:
        metrics["Reset Spread / Date (SOFR)"] = ("Fixed (No Reset)", src)
    else:
        date_part = f" ({term.reset_date})" if term.reset_date else ""
        metrics["Reset Spread / Date (SOFR)"] = (
            f"{term.reset_benchmark} + {term.reset_spread_pct}%{date_part}",
            src,
        )

    warning = _call_warning(term, price, today)
    if warning is not None:
        metrics["Call Warning"] = (warning, "Derived (Terms + Price)")

    if price is None or price <= 0:
        return metrics

    annual_coupon = (
        annual_div_override
        if annual_div_override and annual_div_override > 0
        else term.par * (term.coupon_pct / 100.0)
    )
    accrued = annual_coupon / (2.0 * term.freq)
    stripped_yield = round(annual_coupon / max(price - accrued, 0.01), 4)
    metrics["Stripped Yield"] = (stripped_yield, "Derived (Terms + Price)")

    ytc, candidates = _worst_yield_candidates(
        term,
        price,
        annual_coupon,
        stripped_yield,
        sofr_decimal=sofr_decimal,
        ust5y_decimal=ust5y_decimal,
        today=today,
    )
    if ytc is not None:
        metrics["Yield-to-Call (YTC)"] = (ytc, "Derived (Terms + Price)")
    if candidates:
        metrics["Yield-to-Worst (YTW)"] = (min(candidates), "Derived (Terms + Price)")
    return metrics


def issuer_tickers_from_terms(terms: Mapping[str, SecurityTerm]) -> dict[str, str]:
    """Return ``symbol -> issuer_ticker`` for terms that name a parent issuer."""
    return {
        sym: term.issuer_ticker for sym, term in terms.items() if term.issuer_ticker
    }
