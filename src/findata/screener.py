"""Two-stage Tier 1 & Tier 2 candidate screener across the Universe."""

from __future__ import annotations

import argparse
import os
import statistics
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from findata.fixed_income import (
    TERMS_TAB_NAME,
    SecurityTerm,
    compute_fixed_income_metrics,
    fetch_nyfed_sofr,
    issuer_tickers_from_terms,
    merge_missing_default_terms,
    parse_terms_rows,
)
from findata.fred import (
    DEFAULT_FRED_KEY_PATH,
    fetch_fred_macro_metrics,
    fetch_treasury_bill_coupon_mix,
    load_fred_api_key,
)
from findata.history import (
    DEFAULT_HISTORY_DB,
    HistoryStore,
    compute_history_metrics,
    infer_dividend_fallback,
)
from findata.holding_tabs import (
    ECONOMIC_TAB_NAME,
    build_candidate_detail_rows,
    build_economic_data_rows,
    quarterly_div_per_share,
)
from findata.holdings import CellValue, extract_account_names, sanitize_sheet_title
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_navs_with_sources
from findata.schwab import (
    SchwabConfig,
    SchwabError,
    fetch_accounts_with_positions,
    fetch_daily_closes,
    fetch_quote_snapshot,
    load_schwab_config,
)
from findata.sec_ai import fetch_ai_bdc_metrics
from findata.sec_bdc import (
    BDC_OVERRIDES_TAB_NAME,
    DEFAULT_SEC_CACHE_DB,
    derive_bdc_tier_and_target,
    derive_ex_pik_coverage,
    fetch_sec_credit_metrics,
)
from findata.sec_cef import fetch_sec_cef_metrics
from findata.sheets import SheetsClient, SheetsError
from findata.technicals import (
    compute_rsi_14,
    compute_sentiment_proxy,
    fetch_move_index,
)
from findata.universe import (
    DEFAULT_UNIVERSE,
    UNIVERSE_TAB_NAME,
    UniverseEntry,
    active_entries,
    default_universe_rows,
    parse_universe_rows,
    sleeves_by_symbol,
    types_by_symbol,
    universe_descriptions,
)

DEFAULT_SCHWAB_CONFIG = "~/.config/findata/schwab.json"
DEFAULT_GOOGLE_KEY = "~/.config/findata/google-sa.json"
DEFAULT_SPREADSHEET_ID = "1TvE3avcU2xP2OprBNfiaE6HTCnNNEQGRrw8Ec1xQFjU"

CANDIDATES_TAB_NAME = "Candidates"
CANDIDATES_HEADERS: list[str] = [
    "Rank",
    "Signal",
    "Score",
    "Symbol",
    "Held",
    "Type",
    "Sleeve",
    "Price",
    "Yield",
    "NAV / Par",
    "Prem / Disc",
    "Z 1Y",
    "Z 5Y",
    "RSI(14)",
    "Key Metric 1",
    "Key Metric 2",
    "Key Metric 3",
    "Stage 2 Notes",
    "Rationale",
]

_SIGNAL_PRIORITY: dict[str, int] = {
    "BUY TRIGGER": 0,
    "WATCH": 1,
    "SWAP / TRIM": 2,
    "HOLD": 3,
    "PASS": 4,
    "AVOID": 5,
}


@dataclass(frozen=True, slots=True)
class CandidateResult:
    """Scored candidate row ready for ranking and Google Sheets output."""

    symbol: str
    held: bool
    sec_type: str
    sleeve: str
    signal: str
    score: int
    price: float | None
    div_yield: float | None
    nav_or_par: float | None
    prem_disc: float | None
    z_1y: float | None
    z_5y: float | None
    rsi_14: float | None
    key_metric_1: str
    key_metric_2: str
    key_metric_3: str
    stage2_notes: str
    rationale: str


def _num(
    metrics: Mapping[str, tuple[CellValue, str]],
    name: str,
) -> float | None:
    raw = metrics.get(name, (None, ""))[0]
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


def _text(
    metrics: Mapping[str, tuple[CellValue, str]],
    name: str,
) -> str:
    raw = metrics.get(name, (None, ""))[0]
    return str(raw).strip() if raw is not None else ""


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "NA"
    return f"{val * 100:.1f}%"


def _fmt_x(val: float | None) -> str:
    if val is None:
        return "NA"
    return f"{val:.2f}x"


def _score_bdc_coverage_and_leverage(
    metrics: Mapping[str, tuple[CellValue, str]],
    reasons: list[str],
) -> tuple[int, bool]:
    delta = 0
    avoid = False
    cov = _num(metrics, "Normalized Core NII Coverage")
    if cov is not None:
        if cov >= 1.10:
            delta += 15
            reasons.append(f"Strong NII cov {cov * 100:.0f}%")
        elif cov >= 1.05:
            delta += 10
            reasons.append(f"Solid NII cov {cov * 100:.0f}%")
        elif cov < 1.00:
            delta -= 20
            avoid = True
            reasons.append(f"Sub-100% NII cov ({cov * 100:.0f}%)")

    lev = _num(metrics, "Net Debt / Equity")
    if lev is not None:
        if lev <= 1.25:
            delta += 10
        elif lev <= 1.35:
            delta += 5
        elif lev > 1.45:
            delta -= 15
            reasons.append(f"High leverage {lev:.2f}x")
    return delta, avoid


def _score_bdc_pik_roe_credit(
    metrics: Mapping[str, tuple[CellValue, str]],
    reasons: list[str],
) -> tuple[int, bool]:
    delta = 0
    avoid = False
    pik = _num(metrics, "PIK % of Total Investment Income")
    if pik is not None:
        if pik < 0.05:
            delta += 8
        elif pik > 0.12:
            delta -= 18
            avoid = True
            reasons.append(f"High PIK {pik * 100:.1f}%")
        elif pik > 0.09:
            delta -= 12
            reasons.append(f"Elevated PIK {pik * 100:.1f}%")

    roe = _num(metrics, "Multi-Year ROE")
    if roe is not None:
        if roe >= 0.09:
            delta += 10
            reasons.append(f"ROE {roe * 100:.1f}%")
        elif roe < 0.04:
            delta -= 15
            reasons.append(f"Weak ROE {roe * 100:.1f}%")

    na_fv = _num(metrics, "Non-Accruals (% Fair Value)")
    if na_fv is not None and na_fv > 0.025:
        delta -= 18
        avoid = True
        reasons.append(f"High non-accruals {na_fv * 100:.1f}% FV")
    return delta, avoid


def _score_bdc_quality(
    metrics: Mapping[str, tuple[CellValue, str]],
    reasons: list[str],
) -> tuple[int, bool]:
    d1, a1 = _score_bdc_coverage_and_leverage(metrics, reasons)
    d2, a2 = _score_bdc_pik_roe_credit(metrics, reasons)
    return d1 + d2, a1 or a2


def _score_rsi_band(
    rsi: float | None,
    reasons: list[str],
    *,
    deep_bonus: int = 18,
    oversold_bonus: int = 12,
    overbought_penalty: int = 15,
) -> tuple[int, bool]:
    if rsi is None:
        return 0, False
    if rsi < 36.0:
        reasons.append(f"Deeply oversold RSI {rsi:.1f}")
        return deep_bonus, True
    if rsi < 40.0:
        reasons.append(f"Oversold RSI {rsi:.1f}")
        return oversold_bonus, True
    if rsi >= 65.0:
        reasons.append(f"Overbought RSI {rsi:.1f}")
        return -overbought_penalty, False
    return 0, False


def _score_z1y_band(
    z_1y: float | None,
    reasons: list[str],
    *,
    wide_bonus: int = 15,
    mid_bonus: int = 8,
    rich_penalty: int = 12,
) -> tuple[int, bool]:
    if z_1y is None:
        return 0, False
    if z_1y <= -1.5:
        reasons.append(f"Wide discount Z1Y {z_1y:.2f}")
        return wide_bonus, True
    if z_1y <= -1.0:
        reasons.append(f"Discount Z1Y {z_1y:.2f}")
        return mid_bonus, False
    if z_1y >= 1.0:
        reasons.append(f"Rich Z1Y +{z_1y:.2f}")
        return -rich_penalty, False
    return 0, False


def _score_bdc_entry(
    rsi: float | None,
    z_1y: float | None,
    prem_disc: float | None,
    single_b_yield: float | None,
    reasons: list[str],
) -> tuple[int, bool]:
    d_rsi, o_rsi = _score_rsi_band(rsi, reasons)
    d_z, o_z = _score_z1y_band(z_1y, reasons)
    delta = d_rsi + d_z
    oversold = o_rsi or o_z

    if prem_disc is not None:
        if prem_disc <= -0.15:
            delta += 10
            oversold = True
            reasons.append(f"{prem_disc * 100:.0f}% disc to NAV")
        elif prem_disc <= -0.08:
            delta += 6
        elif prem_disc >= 0.15:
            delta -= 8

    if single_b_yield is not None and single_b_yield >= 0.07 and oversold:
        delta += 5
    return delta, oversold


def score_bdc_candidate(
    entry: UniverseEntry,
    *,
    held: bool,
    price: float | None,
    div_yield: float | None,
    nav: float | None,
    rsi: float | None,
    metrics: Mapping[str, tuple[CellValue, str]],
    single_b_yield: float | None = None,
    stage2_notes: str = "",
) -> CandidateResult:
    """Score a BDC against Tier 1 BDC Buzz quality & technical entry rules."""
    prem_disc = (price - nav) / nav if (price and nav and nav > 0) else None
    z_1y = _num(metrics, "Discount Z-Score (1Y)")
    z_5y = _num(metrics, "Discount Z-Score (5Y)")
    reasons: list[str] = []

    q_delta, avoid = _score_bdc_quality(metrics, reasons)
    e_delta, oversold = _score_bdc_entry(rsi, z_1y, prem_disc, single_b_yield, reasons)
    score = max(0, min(100, 50 + q_delta + e_delta))

    if avoid:
        signal = "AVOID"
    elif held and (
        (z_1y is not None and z_1y >= 1.0) or (rsi is not None and rsi >= 65)
    ):
        signal = "SWAP / TRIM"
    elif score >= 70 and oversold:
        signal = "BUY TRIGGER"
    elif score >= 58:
        signal = "WATCH"
    else:
        signal = "HOLD" if held else "PASS"

    cov = _num(metrics, "Normalized Core NII Coverage")
    lev = _num(metrics, "Net Debt / Equity")
    pik = _num(metrics, "PIK % of Total Investment Income")
    return CandidateResult(
        symbol=entry.symbol,
        held=held,
        sec_type=entry.sec_type,
        sleeve=entry.sleeve,
        signal=signal,
        score=score,
        price=price,
        div_yield=div_yield,
        nav_or_par=nav,
        prem_disc=prem_disc,
        z_1y=z_1y,
        z_5y=z_5y,
        rsi_14=rsi,
        key_metric_1=f"NII Cov: {_fmt_pct(cov)}",
        key_metric_2=f"Net D/E: {_fmt_x(lev)}",
        key_metric_3=f"PIK: {_fmt_pct(pik)}",
        stage2_notes=stage2_notes,
        rationale="; ".join(reasons) if reasons else "Neutral / within range",
    )


def _score_cef_peer_and_tr(
    dssp: float | None,
    yssp: float | None,
    tr_3y: float | None,
    reasons: list[str],
) -> tuple[int, bool]:
    delta = 0
    dislocated = False
    if dssp is not None and dssp <= -0.03:
        delta += 12
        dislocated = True
        reasons.append(f"Cheap vs sleeve DSSP {dssp * 100:.1f}%")
    elif dssp is not None and dssp >= 0.03:
        delta -= 10
        reasons.append(f"Rich vs sleeve DSSP +{dssp * 100:.1f}%")
    if yssp is not None and yssp >= 0.005:
        delta += 6
    if tr_3y is not None and tr_3y >= 0.07:
        delta += 12
        reasons.append(f"3Y NAV TR {tr_3y * 100:.1f}%")
    elif tr_3y is not None and tr_3y < 0.02:
        delta -= 12
        reasons.append(f"Weak 3Y NAV TR {tr_3y * 100:.1f}%")
    return delta, dislocated


def _score_cef_relative_value(
    z_5y: float | None,
    dssp: float | None,
    yssp: float | None,
    tr_3y: float | None,
    reasons: list[str],
) -> tuple[int, bool]:
    delta, dislocated = _score_cef_peer_and_tr(dssp, yssp, tr_3y, reasons)
    if z_5y is not None and z_5y <= -1.5:
        delta += 12
        dislocated = True
        reasons.append(f"Wide Z5Y {z_5y:.2f}")
    elif z_5y is not None and z_5y >= 1.0:
        delta -= 10
    return delta, dislocated


def score_cef_candidate(
    entry: UniverseEntry,
    *,
    held: bool,
    price: float | None,
    div_yield: float | None,
    nav: float | None,
    rsi: float | None,
    metrics: Mapping[str, tuple[CellValue, str]],
    stage2_notes: str = "",
) -> CandidateResult:
    """Score a CEF against Tier 1 Systematic Income relative-value rules."""
    prem_disc = (price - nav) / nav if (price and nav and nav > 0) else None
    z_1y = _num(metrics, "Discount Z-Score (1Y)")
    z_5y = _num(metrics, "Discount Z-Score (5Y)")
    dssp = _num(metrics, "DSSP (Discount Spread vs Peers)")
    yssp = _num(metrics, "YSSP (Yield Spread vs Peers)")
    tr_3y = _num(metrics, "Valn-Adj NAV TR (3Y)")

    reasons: list[str] = []
    d_z1, o_z1 = _score_z1y_band(
        z_1y, reasons, wide_bonus=20, mid_bonus=12, rich_penalty=15
    )
    d_rv, o_rv = _score_cef_relative_value(z_5y, dssp, yssp, tr_3y, reasons)
    d_rsi, _ = _score_rsi_band(
        rsi, reasons, deep_bonus=10, oversold_bonus=10, overbought_penalty=12
    )
    score = max(0, min(100, 50 + d_z1 + d_rv + d_rsi))
    dislocated = o_z1 or o_rv

    rich_swap = (
        (z_1y is not None and z_1y >= 1.0)
        or (dssp is not None and dssp >= 0.04)
        or (rsi is not None and rsi >= 65.0)
    )
    if held and rich_swap:
        signal = "SWAP / TRIM"
    elif score >= 70 and dislocated:
        signal = "BUY TRIGGER"
    elif score >= 58:
        signal = "WATCH"
    else:
        signal = "HOLD" if held else "PASS"

    return CandidateResult(
        symbol=entry.symbol,
        held=held,
        sec_type=entry.sec_type,
        sleeve=entry.sleeve,
        signal=signal,
        score=score,
        price=price,
        div_yield=div_yield,
        nav_or_par=nav,
        prem_disc=prem_disc,
        z_1y=z_1y,
        z_5y=z_5y,
        rsi_14=rsi,
        key_metric_1=f"DSSP: {_fmt_pct(dssp)}",
        key_metric_2=f"3Y NAV TR: {_fmt_pct(tr_3y)}",
        key_metric_3=f"YSSP: {_fmt_pct(yssp)}",
        stage2_notes=stage2_notes,
        rationale="; ".join(reasons) if reasons else "Neutral vs sleeve peers",
    )


def _score_fi_yield_and_call(
    price: float | None,
    par: float,
    ytw: float | None,
    ytc: float | None,
    call_warn: str,
    reasons: list[str],
) -> tuple[int, bool]:
    delta = 0
    avoid = False
    if ytw is not None:
        if ytw >= 0.09:
            delta += 20
            reasons.append(f"High YTW {ytw * 100:.2f}%")
        elif ytw >= 0.08:
            delta += 14
            reasons.append(f"Attractive YTW {ytw * 100:.2f}%")
        elif ytw >= 0.07:
            delta += 8
        elif ytw < 0.055:
            delta -= 15
            reasons.append(f"Low YTW {ytw * 100:.2f}%")

    if (ytc is not None and ytc < 0) or call_warn.upper().startswith("HIGH"):
        delta -= 25
        avoid = True
        reasons.append("Negative YTC / high call risk above par")
    elif price is not None and price < par:
        delta += 8
        reasons.append(f"Below par (${price:.2f})")
    elif price is not None and price > par * 1.03:
        delta -= 10
        reasons.append(f"Above par (${price:.2f})")
    return delta, avoid


def _score_fi_credit(asset_cov: float | None, reasons: list[str]) -> int:
    if asset_cov is None:
        return 0
    if asset_cov >= 1.8:
        reasons.append(f"Asset cov {asset_cov:.2f}x")
        return 12
    if asset_cov >= 1.5:
        return 6
    if asset_cov < 1.3:
        reasons.append(f"Thin asset cov {asset_cov:.2f}x")
        return -15
    return 0


def score_fixed_income_candidate(
    entry: UniverseEntry,
    *,
    held: bool,
    price: float | None,
    div_yield: float | None,
    term: SecurityTerm | None,
    rsi: float | None,
    metrics: Mapping[str, tuple[CellValue, str]],
) -> CandidateResult:
    """Score a preferred share or baby bond against Systematic Income YTW rules."""
    par = term.par if term else 25.0
    prem_disc = (price - par) / par if (price and par > 0) else None
    ytw = _num(metrics, "Yield-to-Worst (YTW)")
    ytc = _num(metrics, "Yield-to-Call (YTC)")
    asset_cov = _num(metrics, "Issuer Asset Coverage")
    call_warn = _text(metrics, "Call Warning")
    reset_info = _text(metrics, "Reset Spread / Date (SOFR)")

    reasons: list[str] = []
    d_yc, avoid = _score_fi_yield_and_call(price, par, ytw, ytc, call_warn, reasons)
    d_cred = _score_fi_credit(asset_cov, reasons)
    d_rsi, _ = _score_rsi_band(
        rsi, reasons, deep_bonus=10, oversold_bonus=10, overbought_penalty=10
    )
    score = max(0, min(100, 50 + d_yc + d_cred + d_rsi))

    above_par_swap = (price is not None and price > par * 1.03) or (
        rsi is not None and rsi >= 65
    )
    if avoid:
        signal = "AVOID"
    elif held and above_par_swap:
        signal = "SWAP / TRIM"
    elif score >= 70 and ytw is not None and ytw >= 0.08:
        signal = "BUY TRIGGER"
    elif score >= 58:
        signal = "WATCH"
    else:
        signal = "HOLD" if held else "PASS"

    ytc_label = f"YTC: {_fmt_pct(ytc)}" if ytc is not None else (call_warn[:24] or "NA")
    return CandidateResult(
        symbol=entry.symbol,
        held=held,
        sec_type=entry.sec_type,
        sleeve=entry.sleeve,
        signal=signal,
        score=score,
        price=price,
        div_yield=div_yield,
        nav_or_par=par,
        prem_disc=prem_disc,
        z_1y=None,
        z_5y=None,
        rsi_14=rsi,
        key_metric_1=f"YTW: {_fmt_pct(ytw)}",
        key_metric_2=ytc_label,
        key_metric_3=f"Asset Cov: {_fmt_x(asset_cov)}",
        stage2_notes=reset_info if reset_info and reset_info != "Fixed" else "",
        rationale="; ".join(reasons) if reasons else "Fairly valued near par",
    )


def compute_bdc_sector_averages(
    bdc_symbols: Sequence[str],
    rsi_by_symbol: Mapping[str, float],
    prices: Mapping[str, float],
    navs: Mapping[str, float],
    *,
    source_label: str = "Universe BDC Screen",
) -> dict[str, tuple[CellValue, str]]:
    """Compute sector-wide Average BDC 14-Day RSI and Average Discount/Premium."""
    out: dict[str, tuple[CellValue, str]] = {}
    rsi_vals = [rsi_by_symbol[s] for s in bdc_symbols if s in rsi_by_symbol]
    if rsi_vals:
        avg_rsi = round(statistics.fmean(rsi_vals), 2)
        out["Average BDC 14-Day RSI"] = (
            avg_rsi,
            f"{source_label} (n={len(rsi_vals)})",
        )
    discs = [
        (prices[s] - navs[s]) / navs[s]
        for s in bdc_symbols
        if s in prices and s in navs and navs[s] > 0
    ]
    if discs:
        avg_disc = round(statistics.fmean(discs), 4)
        out["Average BDC Discount / Premium"] = (
            avg_disc,
            f"{source_label} (n={len(discs)})",
        )
    return out


def select_deep_dive_targets(
    results: Sequence[CandidateResult],
    entries_by_sym: Mapping[str, UniverseEntry],
    deep_top: int,
) -> tuple[list[str], list[str]]:
    """Select BDC and CEF symbols for Stage 2 deep SEC/AI extraction.

    Includes any active entry marked ``Review=Yes`` plus up to ``deep_top``
    top-ranked unheld ``BUY TRIGGER`` or ``WATCH`` candidates.
    """
    selected: list[str] = []
    seen: set[str] = set()
    for sym, entry in entries_by_sym.items():
        if entry.review and entry.sec_type in ("BDC", "CEF"):
            selected.append(sym)
            seen.add(sym)

    ranked = sorted(
        results,
        key=lambda r: (_SIGNAL_PRIORITY.get(r.signal, 9), -r.score, r.symbol),
    )
    added_top = 0
    for item in ranked:
        if added_top >= deep_top:
            break
        if item.symbol in seen or item.held:
            continue
        if item.sec_type not in ("BDC", "CEF"):
            continue
        if item.signal not in ("BUY TRIGGER", "WATCH"):
            continue
        selected.append(item.symbol)
        seen.add(item.symbol)
        added_top += 1

    bdcs = [s for s in selected if entries_by_sym[s].sec_type == "BDC"]
    cefs = [s for s in selected if entries_by_sym[s].sec_type == "CEF"]
    return bdcs, cefs


def _format_bdc_stage2(metrics: Mapping[str, tuple[CellValue, str]]) -> str:
    parts: list[str] = []
    tier = _text(metrics, "BDC Tier (1–4)")
    na_fv = _num(metrics, "Non-Accruals (% Fair Value)")
    fl = _num(metrics, "First-Lien %")
    wl = _text(metrics, "Watchlist Trend (Ratings 3–5)")
    target = _num(metrics, "Short-Term Target Price")
    if tier:
        parts.append(tier)
    if na_fv is not None:
        parts.append(f"NA {na_fv * 100:.1f}% FV")
    if fl is not None:
        parts.append(f"1L {fl * 100:.0f}%")
    if target is not None:
        parts.append(f"ST Target ${target:.2f}")
    if wl:
        parts.append(f"WL: {wl[:36]}")
    return " | ".join(parts)


def _format_cef_stage2(metrics: Mapping[str, tuple[CellValue, str]]) -> str:
    parts: list[str] = []
    cov = _num(metrics, "Distribution Coverage")
    roc = _num(metrics, "ROC %")
    drag = _num(metrics, "Post-Discount Fee Drag")
    if cov is not None:
        parts.append(f"Dist Cov {cov * 100:.0f}%")
    if roc is not None:
        parts.append(f"ROC {roc * 100:.0f}%")
    if drag is not None:
        parts.append(f"Fee Drag {drag * 100:.1f}%")
    return " | ".join(parts)


def format_stage2_notes(
    sec_type: str,
    metrics: Mapping[str, tuple[CellValue, str]],
) -> str:
    """Format Stage 2 deep-dive metrics into a concise summary string."""
    if sec_type == "BDC":
        return _format_bdc_stage2(metrics)
    if sec_type == "CEF":
        return _format_cef_stage2(metrics)
    return ""


def build_candidates_rows(
    results: Sequence[CandidateResult],
    *,
    symbol_tab_ids: Mapping[str, int] | None = None,
) -> list[list[CellValue]]:
    """Sort scored candidates by signal priority & score and render sheet rows."""
    tab_ids = symbol_tab_ids or {}
    ranked = sorted(
        results,
        key=lambda r: (_SIGNAL_PRIORITY.get(r.signal, 9), -r.score, r.symbol),
    )
    rows: list[list[CellValue]] = [list(CANDIDATES_HEADERS)]
    for rank, item in enumerate(ranked, start=1):
        sym_cell: CellValue = (
            f'=HYPERLINK("#gid={tab_ids[item.symbol]}","{item.symbol}")'
            if item.symbol in tab_ids
            else item.symbol
        )
        rows.append(
            [
                rank,
                item.signal,
                item.score,
                sym_cell,
                "Yes" if item.held else "No",
                item.sec_type,
                item.sleeve,
                "" if item.price is None else round(item.price, 2),
                "" if item.div_yield is None else round(item.div_yield, 4),
                "" if item.nav_or_par is None else round(item.nav_or_par, 2),
                "" if item.prem_disc is None else round(item.prem_disc, 4),
                "" if item.z_1y is None else round(item.z_1y, 2),
                "" if item.z_5y is None else round(item.z_5y, 2),
                "" if item.rsi_14 is None else round(item.rsi_14, 2),
                item.key_metric_1,
                item.key_metric_2,
                item.key_metric_3,
                item.stage2_notes,
                item.rationale,
            ]
        )
    return rows


def load_or_seed_universe(
    sheets: SheetsClient,
    log: Callable[[str], None],
) -> list[UniverseEntry]:
    """Load the ``Universe`` tab from Google Sheets, seeding defaults if empty."""
    sheets.ensure_tabs([UNIVERSE_TAB_NAME])
    rows = sheets.read_tab_values(UNIVERSE_TAB_NAME)
    if len(rows) < 2:
        seed = default_universe_rows()
        log(f"Seeding {UNIVERSE_TAB_NAME} tab with {len(seed) - 1} securities...")
        sheets.replace_tab_values(UNIVERSE_TAB_NAME, seed, value_input_option="RAW")
        return list(DEFAULT_UNIVERSE)
    parsed = parse_universe_rows(rows)
    log(f"Loaded {len(parsed)} securities from {UNIVERSE_TAB_NAME} tab.")
    return parsed


def load_and_sync_terms(
    sheets: SheetsClient,
    universe_symbols: Sequence[str],
    log: Callable[[str], None],
) -> dict[str, SecurityTerm]:
    """Load ``Terms`` tab and append missing default terms for candidate symbols."""
    sheets.ensure_tabs([TERMS_TAB_NAME])
    rows = sheets.read_tab_values(TERMS_TAB_NAME)
    merged, added = merge_missing_default_terms(rows, symbols_to_seed=universe_symbols)
    if added > 0:
        log(f"Appended {added} candidate fixed-income term(s) to {TERMS_TAB_NAME} tab.")
        sheets.replace_tab_values(TERMS_TAB_NAME, merged, value_input_option="RAW")
        return parse_terms_rows([[str(c) for c in r] for r in merged])
    parsed = parse_terms_rows(rows)
    log(f"Loaded {len(parsed)} security terms from {TERMS_TAB_NAME} tab.")
    return parsed


def _collect_macro_for_screen(
    config: SchwabConfig,
    fred_key_path: Path,
    verbose: bool,
    log: Callable[[str], None],
) -> dict[str, tuple[CellValue, str]]:
    metrics: dict[str, tuple[CellValue, str]] = {}
    fred_key = load_fred_api_key(fred_key_path)
    if fred_key:
        log("Fetching FRED macro & credit metrics...")
        metrics.update(
            fetch_fred_macro_metrics(fred_key, on_progress=log if verbose else None)
        )
    sofr = fetch_nyfed_sofr()
    if sofr is not None:
        metrics["Overnight SOFR"] = (sofr[0], f"NY Fed SOFR ({sofr[1]})")
    move_val = fetch_move_index()
    if move_val is not None:
        metrics["MOVE Index"] = (move_val, "Yahoo ^MOVE")
    tmix = fetch_treasury_bill_coupon_mix()
    if tmix is not None:
        metrics["T-Bill vs Coupon Issuance Mix"] = tmix
    spy_rsi = compute_rsi_14(fetch_daily_closes(config, "SPY", months=3))
    proxy = compute_sentiment_proxy(
        vix=_num(metrics, "VIX"),
        hy_oas_decimal=_num(metrics, "HY Credit Spread (OAS)"),
        move=move_val,
        spy_rsi=spy_rsi,
    )
    if proxy is not None:
        metrics["CNN Fear & Greed"] = (
            f"{proxy[0]} ({proxy[1]})",
            "Derived Proxy (VIX/OAS/MOVE/SPY RSI)",
        )
    return metrics


def _build_screen_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="findata screen",
        description=(
            "Screen the Universe against Tier 1 & Tier 2 rubrics and write "
            "the ranked Candidates tab."
        ),
    )
    parser.add_argument(
        "--schwab-config",
        default=os.environ.get("FINDATA_SCHWAB_CONFIG", DEFAULT_SCHWAB_CONFIG),
        help=f"Path to Schwab config JSON (default: {DEFAULT_SCHWAB_CONFIG}).",
    )
    parser.add_argument(
        "--google-key",
        default=os.environ.get("FINDATA_GOOGLE_KEY", DEFAULT_GOOGLE_KEY),
        help=f"Path to Google SA key JSON (default: {DEFAULT_GOOGLE_KEY}).",
    )
    parser.add_argument(
        "--fred-key",
        default=os.environ.get("FINDATA_FRED_KEY", DEFAULT_FRED_KEY_PATH),
        help=f"Path to FRED API key file (default: {DEFAULT_FRED_KEY_PATH}).",
    )
    parser.add_argument(
        "--history-db",
        default=os.environ.get("FINDATA_HISTORY_DB", DEFAULT_HISTORY_DB),
        help=f"Path to SQLite history DB (default: {DEFAULT_HISTORY_DB}).",
    )
    parser.add_argument(
        "--sec-cache",
        default=os.environ.get("FINDATA_SEC_CACHE", DEFAULT_SEC_CACHE_DB),
        help=f"Path to SQLite SEC cache (default: {DEFAULT_SEC_CACHE_DB}).",
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.environ.get("FINDATA_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        help="Target Google Spreadsheet ID.",
    )
    parser.add_argument(
        "--deep-top",
        type=int,
        default=12,
        help=(
            "Run Stage 2 deep SEC/AI extraction on the top N unheld "
            "BUY TRIGGER / WATCH candidates (default: 12)."
        ),
    )
    parser.add_argument(
        "--skip-ai",
        action="store_true",
        help="Skip agy AI extraction even when --deep-top > 0.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute candidate rankings and print summary without writing Sheets.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Report step-by-step screening progress.",
    )
    return parser


def _score_all_entries(
    entries: Sequence[UniverseEntry],
    *,
    held_symbols: set[str],
    prices: Mapping[str, float],
    current_yields: Mapping[str, float],
    navs: Mapping[str, float],
    rsi_by_symbol: Mapping[str, float],
    terms: Mapping[str, SecurityTerm],
    symbol_metrics: Mapping[str, Mapping[str, tuple[CellValue, str]]],
    single_b_yield: float | None,
) -> list[CandidateResult]:
    results: list[CandidateResult] = []
    for entry in entries:
        sym = entry.symbol
        sm = symbol_metrics.get(sym, {})
        is_held = sym in held_symbols
        s2_notes = format_stage2_notes(entry.sec_type, sm)
        if entry.sec_type == "BDC":
            results.append(
                score_bdc_candidate(
                    entry,
                    held=is_held,
                    price=prices.get(sym),
                    div_yield=current_yields.get(sym),
                    nav=navs.get(sym),
                    rsi=rsi_by_symbol.get(sym),
                    metrics=sm,
                    single_b_yield=single_b_yield,
                    stage2_notes=s2_notes,
                )
            )
        elif entry.sec_type == "CEF":
            results.append(
                score_cef_candidate(
                    entry,
                    held=is_held,
                    price=prices.get(sym),
                    div_yield=current_yields.get(sym),
                    nav=navs.get(sym),
                    rsi=rsi_by_symbol.get(sym),
                    metrics=sm,
                    stage2_notes=s2_notes,
                )
            )
        else:
            results.append(
                score_fixed_income_candidate(
                    entry,
                    held=is_held,
                    price=prices.get(sym),
                    div_yield=current_yields.get(sym),
                    term=terms.get(sym),
                    rsi=rsi_by_symbol.get(sym),
                    metrics=sm,
                )
            )
    return results


def _run_stage2_extraction(
    bdc_targets: list[str],
    cef_targets: list[str],
    *,
    symbol_metrics: dict[str, dict[str, tuple[CellValue, str]]],
    navs: Mapping[str, float],
    prices: Mapping[str, float],
    current_yields: Mapping[str, float],
    single_b_yield: float | None,
    sec_cache_path: Path,
    sec_user_agent: str,
    skip_ai: bool,
    verbose: bool,
    log: Callable[[str], None],
) -> None:
    if bdc_targets and not skip_ai:
        log(f"Stage 2: running cached agy AI extraction for {len(bdc_targets)} BDCs...")
        ai_metrics = fetch_ai_bdc_metrics(
            bdc_targets,
            cache_path=sec_cache_path,
            sec_user_agent=sec_user_agent,
            on_progress=log if verbose else None,
        )
        for sym, mdict in ai_metrics.items():
            target = symbol_metrics.setdefault(sym, {})
            for k, v in mdict.items():
                if k != "Dividend Date" and k not in target:
                    target[k] = v

    for sym in bdc_targets:
        sm = symbol_metrics.setdefault(sym, {})
        derive_ex_pik_coverage(sm)
        sm.update(
            derive_bdc_tier_and_target(
                coverage=_num(sm, "Normalized Core NII Coverage"),
                non_accruals_fv=_num(sm, "Non-Accruals (% Fair Value)"),
                pik_pct=_num(sm, "PIK % of Total Investment Income"),
                roe=_num(sm, "Multi-Year ROE"),
                net_leverage=_num(sm, "Net Debt / Equity"),
                nav=navs.get(sym),
                single_b_yield=single_b_yield,
            )
        )

    if cef_targets:
        log(f"Stage 2: fetching SEC CEF filings for {len(cef_targets)} CEFs...")
        cur_discs = {
            sym: (prices[sym] - navs[sym]) / navs[sym]
            for sym in cef_targets
            if sym in prices and sym in navs and navs[sym] > 0
        }
        cef_metrics = fetch_sec_cef_metrics(
            cef_targets,
            current_yields=current_yields,
            current_discounts=cur_discs,
            cache_path=sec_cache_path,
            sec_user_agent=sec_user_agent,
            on_progress=log if verbose else None,
        )
        for sym, mdict in cef_metrics.items():
            symbol_metrics.setdefault(sym, {}).update(mdict)


def _fetch_universe_rsi(
    config: SchwabConfig,
    symbols: Sequence[str],
    log: Callable[[str], None],
) -> dict[str, float]:
    log(f"Fetching 14-Day RSI from Schwab for {len(symbols)} symbols...")
    out: dict[str, float] = {}
    for sym in symbols:
        rsi = compute_rsi_14(fetch_daily_closes(config, sym, months=3))
        if rsi is not None:
            out[sym] = rsi
    return out


def _apply_fixed_income_screen_metrics(
    entries: Sequence[UniverseEntry],
    terms: Mapping[str, SecurityTerm],
    prices: Mapping[str, float],
    fundamentals: Mapping[str, Mapping[str, Any]],
    macro_metrics: Mapping[str, tuple[CellValue, str]],
    symbol_metrics: dict[str, dict[str, tuple[CellValue, str]]],
) -> None:
    sofr_val = _num(macro_metrics, "Overnight SOFR")
    ust5y_val = _num(macro_metrics, "5-Year Treasury Yield (DGS5)")
    for entry in entries:
        term = terms.get(entry.symbol)
        if not term:
            continue
        raw_div = (fundamentals.get(entry.symbol) or {}).get("divAmount")
        div_ovr = (
            float(raw_div)
            if isinstance(raw_div, (int, float))
            and not isinstance(raw_div, bool)
            and raw_div > 0
            else None
        )
        fi_m = compute_fixed_income_metrics(
            term,
            prices.get(entry.symbol),
            annual_div_override=div_ovr,
            sofr_decimal=sofr_val,
            ust5y_decimal=ust5y_val,
        )
        symbol_metrics.setdefault(entry.symbol, {}).update(fi_m)


def _collect_stage1_metrics(
    *,
    entries: Sequence[UniverseEntry],
    prices: Mapping[str, float],
    fundamentals: dict[str, dict[str, Any]],
    navs: Mapping[str, float],
    terms: Mapping[str, SecurityTerm],
    macro_metrics: Mapping[str, tuple[CellValue, str]],
    history_db_path: Path,
    sec_cache_path: Path,
    sec_user_agent: str,
    verbose: bool,
    log: Callable[[str], None],
) -> tuple[dict[str, dict[str, tuple[CellValue, str]]], dict[str, float]]:
    symbols = [e.symbol for e in entries]
    with HistoryStore(history_db_path) as store:
        for sym in symbols:
            fund = fundamentals.setdefault(sym, {})
            if not fund.get("divFreq"):
                for k, v in infer_dividend_fallback(store.get_dividends(sym)).items():
                    if not fund.get(k):
                        fund[k] = v

        current_yields = {
            sym: round(float(fund["divYield"]) / 100.0, 6)
            for sym, fund in fundamentals.items()
            if isinstance(fund.get("divYield"), (int, float))
            and not isinstance(fund.get("divYield"), bool)
            and float(fund["divYield"]) > 0
        }
        log(f"Computing 5Y history & sleeve peer spreads from {history_db_path}...")
        hist_metrics = compute_history_metrics(
            store,
            symbols,
            types_by_symbol(entries),
            sleeves_by_sym=sleeves_by_symbol(entries),
            current_prices=prices,
            current_navs=navs,
            current_yields=current_yields,
        )

    symbol_metrics: dict[str, dict[str, tuple[CellValue, str]]] = {
        sym: dict(mdict) for sym, mdict in hist_metrics.items()
    }
    _apply_fixed_income_screen_metrics(
        entries, terms, prices, fundamentals, macro_metrics, symbol_metrics
    )

    bdc_divs = {
        e.symbol: quarterly_div_per_share(fundamentals.get(e.symbol, {}))
        for e in entries
        if e.sec_type == "BDC"
    }
    parent_issuers = {
        sym: parent
        for sym, parent in issuer_tickers_from_terms(terms).items()
        if sym in set(symbols)
    }
    log(
        f"Fetching SEC XBRL credit metrics ({len(bdc_divs)} BDCs, "
        f"{len(parent_issuers)} preferred/note issuers)..."
    )
    sec_metrics = fetch_sec_credit_metrics(
        bdc_divs,
        parent_issuers,
        cache_path=sec_cache_path,
        sec_user_agent=sec_user_agent,
        on_progress=log if verbose else None,
    )
    for sym, mdict in sec_metrics.items():
        symbol_metrics.setdefault(sym, {}).update(mdict)
    return symbol_metrics, current_yields


def _account_tabs_from_sheet(
    sheets: SheetsClient,
    existing_tab_ids: Mapping[str, int],
) -> list[str]:
    if "Accounts" not in existing_tab_ids:
        return []
    acct_rows = sheets.read_tab_values("Accounts")
    names = extract_account_names(acct_rows)
    titles: list[str] = []
    for row in acct_rows[1:]:
        if not row:
            continue
        acct_label = row[0].strip()
        cand = sanitize_sheet_title(names.get(acct_label, "") or acct_label)
        if cand in existing_tab_ids and cand not in titles:
            titles.append(cand)
    return titles


def run_screen(args: argparse.Namespace) -> int:
    """Execute the two-stage candidate screening workflow."""
    log = (lambda msg: print(msg, flush=True)) if args.verbose else (lambda _: None)

    config = load_schwab_config(Path(args.schwab_config))
    log("Fetching current Schwab positions to flag held securities...")
    accounts = fetch_accounts_with_positions(config)
    held_symbols = {
        str((pos.get("instrument") or {}).get("symbol") or "").strip().upper()
        for entry in accounts
        for pos in (entry.get("securitiesAccount") or {}).get("positions") or []
        if (pos.get("instrument") or {}).get("symbol")
    }

    sheets = SheetsClient.from_service_account(
        spreadsheet_id=args.spreadsheet_id,
        key_path=Path(args.google_key),
    )
    entries = active_entries(load_or_seed_universe(sheets, log))
    symbols = [e.symbol for e in entries]
    terms = load_and_sync_terms(sheets, symbols, log)

    log(f"Fetching Schwab quotes & fundamentals for {len(symbols)} universe symbols...")
    fundamentals, descriptions, prices = fetch_quote_snapshot(config, symbols)
    for sym, desc in universe_descriptions(entries).items():
        descriptions.setdefault(sym, desc)

    sec_ua = os.environ.get("FINDATA_SEC_USER_AGENT", DEFAULT_SEC_USER_AGENT)
    log("Fetching NAVs for Universe CEFs (Yahoo X<SYM>X) and BDCs (SEC EDGAR)...")
    navs, nav_types = fetch_navs_with_sources(
        symbols,
        descriptions,
        sec_user_agent=sec_ua,
        on_progress=log if args.verbose else None,
    )
    macro_metrics = _collect_macro_for_screen(
        config, Path(args.fred_key), args.verbose, log
    )
    rsi_by_symbol = _fetch_universe_rsi(config, symbols, log)

    symbol_metrics, current_yields = _collect_stage1_metrics(
        entries=entries,
        prices=prices,
        fundamentals=fundamentals,
        navs=navs,
        terms=terms,
        macro_metrics=macro_metrics,
        history_db_path=Path(args.history_db),
        sec_cache_path=Path(args.sec_cache),
        sec_user_agent=sec_ua,
        verbose=args.verbose,
        log=log,
    )

    bdc_symbols = [e.symbol for e in entries if e.sec_type == "BDC"]
    for sym in bdc_symbols:
        derive_ex_pik_coverage(symbol_metrics.setdefault(sym, {}))
    macro_metrics.update(
        compute_bdc_sector_averages(bdc_symbols, rsi_by_symbol, prices, navs)
    )
    single_b = _num(macro_metrics, "ICE BofA Single-B Effective Yield")

    results = _score_all_entries(
        entries,
        held_symbols=held_symbols,
        prices=prices,
        current_yields=current_yields,
        navs=navs,
        rsi_by_symbol=rsi_by_symbol,
        terms=terms,
        symbol_metrics=symbol_metrics,
        single_b_yield=single_b,
    )

    entries_by_sym = {e.symbol: e for e in entries}
    deep_bdcs, deep_cefs = select_deep_dive_targets(
        results, entries_by_sym, max(args.deep_top, 0)
    )
    if deep_bdcs or deep_cefs:
        _run_stage2_extraction(
            deep_bdcs,
            deep_cefs,
            symbol_metrics=symbol_metrics,
            navs=navs,
            prices=prices,
            current_yields=current_yields,
            single_b_yield=single_b,
            sec_cache_path=Path(args.sec_cache),
            sec_user_agent=sec_ua,
            skip_ai=args.skip_ai,
            verbose=args.verbose,
            log=log,
        )
        results = _score_all_entries(
            entries,
            held_symbols=held_symbols,
            prices=prices,
            current_yields=current_yields,
            navs=navs,
            rsi_by_symbol=rsi_by_symbol,
            terms=terms,
            symbol_metrics=symbol_metrics,
            single_b_yield=single_b,
        )

    buy_count = sum(1 for r in results if r.signal == "BUY TRIGGER" and not r.held)
    swap_count = sum(1 for r in results if r.signal == "SWAP / TRIM")

    if args.dry_run:
        print(
            f"Dry run screen complete: {len(results)} securities scored "
            f"({buy_count} unheld BUY TRIGGERs, {swap_count} SWAP/TRIM flags)."
        )
        return 0

    existing_tab_ids = sheets.get_tab_ids()
    sheets.ensure_tabs([CANDIDATES_TAB_NAME])
    sheets.ensure_tabs([ECONOMIC_TAB_NAME, *sorted(symbols)])
    tab_ids = sheets.get_tab_ids()
    newly_created = [s for s in sorted(symbols) if s not in existing_tab_ids]
    if newly_created:
        log(f"Formatting {len(newly_created)} newly created candidate detail tabs...")
        sheets.format_detail_tabs(newly_created)

    results_by_sym = {r.symbol: r for r in results}
    unheld_detail_tabs = {
        e.symbol: build_candidate_detail_rows(
            e.symbol,
            sec_type=e.sec_type,
            sleeve=e.sleeve,
            desc=descriptions.get(e.symbol, ""),
            fundamental=fundamentals.get(e.symbol, {}),
            nav_val=navs.get(e.symbol),
            nav_type=nav_types.get(e.symbol, ""),
            rsi_val=rsi_by_symbol.get(e.symbol),
            sym_metrics=symbol_metrics.get(e.symbol, {}),
            signal=results_by_sym[e.symbol].signal,
            score=results_by_sym[e.symbol].score,
        )
        for e in entries
        if e.symbol not in held_symbols
    }
    if unheld_detail_tabs:
        log(f"Batch-writing {len(unheld_detail_tabs)} unheld candidate detail tabs...")
        sheets.batch_replace_tab_values(
            unheld_detail_tabs, value_input_option="USER_ENTERED"
        )

    candidate_rows = build_candidates_rows(results, symbol_tab_ids=tab_ids)
    log(f"Writing {CANDIDATES_TAB_NAME} tab ({len(candidate_rows)} rows)...")
    cand_cells = sheets.replace_tab_values(
        CANDIDATES_TAB_NAME, candidate_rows, value_input_option="USER_ENTERED"
    )
    econ_rows = build_economic_data_rows(macro_metrics)
    log(f"Updating {ECONOMIC_TAB_NAME} tab ({len(econ_rows)} rows)...")
    sheets.replace_tab_values(
        ECONOMIC_TAB_NAME, econ_rows, value_input_option="USER_ENTERED"
    )

    for cfg_tab in (UNIVERSE_TAB_NAME, TERMS_TAB_NAME, BDC_OVERRIDES_TAB_NAME):
        sheets.link_tab_symbols(cfg_tab, tab_ids)
    acct_tabs = _account_tabs_from_sheet(sheets, tab_ids)
    log("Organizing workbook tab order (config tabs + A–Z detail tabs)...")
    sheets.organize_tabs(account_tabs=acct_tabs)

    print(
        f"Screened {len(results)} Universe securities ({cand_cells} cells written to "
        f"{CANDIDATES_TAB_NAME}; {len(unheld_detail_tabs)} unheld detail tabs updated; "
        f"{buy_count} unheld BUY TRIGGERs, {swap_count} SWAP/TRIM flags, "
        f"{len(deep_bdcs) + len(deep_cefs)} Stage 2 deep-dives) and updated "
        f"{ECONOMIC_TAB_NAME}."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``findata screen`` / ``findata-screen``."""
    args = _build_screen_parser().parse_args(argv)
    try:
        return run_screen(args)
    except (SchwabError, SheetsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
