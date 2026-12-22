"""Per-holding research tab builders (type-scoped) and Economic Data tab."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from findata.holdings import (
    CellValue,
    classify_security_type,
    mask_account_number,
)

HOLDING_TAB_HEADERS: list[str] = ["Rubric", "Metric", "Value", "Source"]
ECONOMIC_TAB_NAME = "Economic Data"

DIVIDEND_FREQ_LABELS: dict[int, str] = {
    1: "Annual",
    2: "Semi-Annual",
    4: "Quarterly",
    12: "Monthly",
}

_BDC_BUZZ_METRICS: tuple[str, ...] = (
    "BDC Tier (1–4)",
    "Normalized Core NII / Share",
    "Normalized Core NII Coverage",
    "PIK % of Total Investment Income",
    "Ex-PIK Cash NII Coverage",
    "UTI / Spillover per Share",
    "Fee Waivers / Hurdle Offset",
    "Non-Accruals (% Fair Value)",
    "Non-Accruals (% Cost)",
    "Watchlist Trend (Ratings 3–5)",
    "First-Lien %",
    "Average Position Size %",
    "Net Debt / Equity",
    "Multi-Year ROE",
    "Short-Term Target Price",
    "14-Day RSI",
)

_VALUATION_METRICS: tuple[str, ...] = (
    "Valn-Adj NAV TR (1Y)",
    "Valn-Adj NAV TR (3Y)",
    "Valn-Adj NAV TR (5Y)",
    "Discount Z-Score (1Y)",
    "Discount Z-Score (5Y)",
    "DSSP (Discount Spread vs Peers)",
    "YSSP (Yield Spread vs Peers)",
)

_CEF_METRICS: tuple[str, ...] = (
    *_VALUATION_METRICS,
    "Covered Yield",
    "Distribution Coverage",
    "UNII / Annual Distribution",
    "ROC %",
    "Leverage %",
    "Management Fee %",
    "Post-Discount Fee Drag",
    "Term-Fund Pull-to-Par Uplift",
)

_FIXED_INCOME_METRICS: tuple[str, ...] = (
    "Par / Liquidation Value",
    "Call Date",
    "Call Price",
    "Call Warning",
    "Yield-to-Worst (YTW)",
    "Yield-to-Call (YTC)",
    "Stripped Yield",
    "Reset Spread / Date (SOFR)",
    "Cumulative Dividend",
    "Issuer Asset Coverage",
)

_ECONOMIC_METRICS: tuple[tuple[str, str], ...] = (
    ("Tier 1 — BDC Buzz", "ICE BofA Single-B Effective Yield"),
    ("Tier 1 — BDC Buzz", "Average BDC 14-Day RSI"),
    ("Tier 1 — BDC Buzz", "Average BDC Discount / Premium"),
    ("Tier 1 — BDC Buzz", "VIX"),
    ("Tier 1 — BDC Buzz", "CNN Fear & Greed"),
    ("Tier 1 — Systematic Income", "Overnight SOFR"),
    ("Tier 1 — Systematic Income", "5-Year Treasury Yield (DGS5)"),
    ("Tier 2 — The Money Printer", "Fed Balance Sheet (WALCL)"),
    ("Tier 2 — The Money Printer", "Bank Reserve Balances (WRESBAL)"),
    ("Tier 2 — The Money Printer", "Reverse Repo Balance (RRPONTSYD)"),
    ("Tier 2 — The Money Printer", "Treasury General Account (WTREGEN)"),
    ("Tier 2 — The Money Printer", "T-Bill vs Coupon Issuance Mix"),
    ("Tier 2 — The Money Printer", "HY Credit Spread (OAS)"),
    ("Tier 2 — The Money Printer", "MOVE Index"),
    ("Tier 2 — The Money Printer", "SLR / Basel III Regime"),
    ("Tier 2 — The Money Printer", "Macro Liquidity Regime"),
)


def _fmt_date(raw: Any) -> str:
    if isinstance(raw, str) and len(raw) >= 10:
        return raw[:10]
    return "NA"


def _aggregate_positions(
    accounts: Sequence[dict[str, Any]],
    *,
    mask_accounts: bool,
    account_names: Mapping[str, str],
    cost_basis_by_account: Mapping[str, Mapping[str, float]],
    existing_positions: Mapping[tuple[str, str], tuple[float, float | None]],
) -> dict[str, dict[str, Any]]:
    agg: dict[str, dict[str, Any]] = {}
    for entry in accounts:
        sa = entry.get("securitiesAccount") or {}
        raw_number = str(sa.get("accountNumber") or "")
        label = mask_account_number(raw_number) if mask_accounts else raw_number
        acct_display = account_names.get(label, "") or label
        acct_basis = cost_basis_by_account.get(raw_number, {})

        for pos in sa.get("positions") or []:
            inst = pos.get("instrument") or {}
            sym = str(inst.get("symbol") or "").strip().upper()
            if not sym:
                continue
            long_qty = float(pos.get("longQuantity") or 0)
            short_qty = float(pos.get("shortQuantity") or 0)
            qty = round(long_qty - short_qty, 6)
            if qty == 0:
                continue

            rec = agg.setdefault(
                sym,
                {
                    "asset_type": str(inst.get("assetType") or ""),
                    "description": str(inst.get("description") or ""),
                    "qty": 0.0,
                    "cost_basis_sum": 0.0,
                    "has_all_basis": True,
                    "accounts": [],
                },
            )
            rec["qty"] = round(rec["qty"] + qty, 6)
            if acct_display not in rec["accounts"]:
                rec["accounts"].append(acct_display)

            if sym in acct_basis:
                rec["cost_basis_sum"] += acct_basis[sym]
            elif (label, sym) in existing_positions and (
                existing_positions[(label, sym)][1] is not None
            ):
                prior = existing_positions[(label, sym)][1]
                assert prior is not None
                rec["cost_basis_sum"] += prior
            else:
                rec["has_all_basis"] = False
    return agg


def regular_div_per_share(fundamental: Mapping[str, Any]) -> float | None:
    """Compute per-period cash dividend from Schwab ``divAmount`` and ``divFreq``."""
    raw_amt = fundamental.get("divAmount")
    raw_freq = fundamental.get("divFreq")
    if (
        isinstance(raw_amt, (int, float))
        and not isinstance(raw_amt, bool)
        and isinstance(raw_freq, (int, float))
        and not isinstance(raw_freq, bool)
        and raw_amt > 0
        and raw_freq > 0
    ):
        return round(float(raw_amt) / float(raw_freq), 4)
    return None


def quarterly_div_per_share(fundamental: Mapping[str, Any]) -> float | None:
    """Compute quarterly cash dividend (annual ``divAmount / 4``) for NII coverage.

    Normalizes monthly-paying BDCs (e.g. ``MAIN``, ``GAIN``, ``GLAD``, ``PFLT``,
    ``TRIN``) to a 3-month dividend matching quarterly SEC XBRL NII.
    """
    raw_amt = fundamental.get("divAmount")
    if (
        isinstance(raw_amt, (int, float))
        and not isinstance(raw_amt, bool)
        and raw_amt > 0
    ):
        return round(float(raw_amt) / 4.0, 4)
    return None


def _overview_rows(
    sym: str,
    rec: Mapping[str, Any],
    fundamental: Mapping[str, Any],
    desc: str,
    sec_type: str,
    nav_type: str,
    nav_val: float | None,
) -> list[list[CellValue]]:
    raw_freq = fundamental.get("divFreq")
    div_period = (
        DIVIDEND_FREQ_LABELS.get(int(raw_freq), "NA")
        if isinstance(raw_freq, (int, float))
        and not isinstance(raw_freq, bool)
        and int(raw_freq) > 0
        else "NA"
    )
    raw_yield = fundamental.get("divYield")
    div_yield: CellValue = (
        round(float(raw_yield) / 100.0, 6)
        if isinstance(raw_yield, (int, float))
        and not isinstance(raw_yield, bool)
        and float(raw_yield) > 0
        else "NA"
    )
    cost_basis: CellValue = (
        round(rec["cost_basis_sum"], 2) if rec["has_all_basis"] else "NA"
    )
    nav_cell: CellValue = nav_val if nav_val is not None else "NA"
    nav_source = (
        "Yahoo X<SYM>X"
        if nav_type == "CEF"
        else ("SEC EDGAR" if nav_type == "BDC" else "NA")
    )

    rows: list[list[CellValue]] = [
        ["Overview", "Symbol", sym, "Schwab"],
        ["Overview", "Type", sec_type or "NA", "Derived"],
        ["Overview", "Description", desc or "NA", "Schwab" if desc else "NA"],
        ["Overview", "Total Quantity", rec["qty"], "Schwab"],
        [
            "Overview",
            "Price",
            '=IFERROR(GOOGLEFINANCE(C2,"price"),"NA")',
            "Google Finance",
        ],
        [
            "Overview",
            "Total Market Value",
            '=IF(AND(ISNUMBER(C5),ISNUMBER(C6)),C5*C6,"NA")',
            "Formula",
        ],
        [
            "Overview",
            "Total Cost Basis",
            cost_basis,
            "Schwab Trade History" if cost_basis != "NA" else "NA",
        ],
        [
            "Overview",
            "Accounts Holding",
            ", ".join(sorted(rec["accounts"])),
            "Accounts tab",
        ],
        [
            "Overview",
            "Dividend Period",
            div_period,
            "Schwab" if div_period != "NA" else "NA",
        ],
        [
            "Overview",
            "Ex-Dividend Date",
            _fmt_date(fundamental.get("nextDivExDate") or fundamental.get("divExDate")),
            "Schwab"
            if (fundamental.get("nextDivExDate") or fundamental.get("divExDate"))
            else "NA",
        ],
        [
            "Overview",
            "Dividend Date",
            _fmt_date(
                fundamental.get("nextDivPayDate") or fundamental.get("divPayDate")
            ),
            "Schwab"
            if (fundamental.get("nextDivPayDate") or fundamental.get("divPayDate"))
            else "NA",
        ],
        [
            "Overview",
            "Dividend Yield",
            div_yield,
            "Schwab" if div_yield != "NA" else "NA",
        ],
    ]
    if sec_type in ("BDC", "CEF"):
        rows.append(
            ["Overview", "NAV", nav_cell, nav_source if nav_cell != "NA" else "NA"]
        )
        rows.append(
            [
                "Overview",
                "Premium/Discount",
                '=IF(AND(ISNUMBER(C6),ISNUMBER(C14),C14>0),(C6-C14)/C14,"NA")',
                "Formula",
            ]
        )
    return rows


def _metric_row(
    rubric: str,
    metric: str,
    sym_metrics: Mapping[str, tuple[CellValue, str]],
    rsi_val: float | None,
) -> list[CellValue]:
    if metric == "14-Day RSI" and rsi_val is not None:
        return [rubric, metric, rsi_val, "Schwab Price History"]
    if metric in sym_metrics:
        val, src = sym_metrics[metric]
        return [rubric, metric, val, src]
    return [rubric, metric, "NA", "NA"]


def _rubric_rows_for_type(
    sec_type: str,
    fund: Mapping[str, Any],
    sym_metrics: Mapping[str, tuple[CellValue, str]],
    rsi_val: float | None,
) -> list[list[CellValue]]:
    rows: list[list[CellValue]] = []
    if sec_type == "BDC":
        reg_div = regular_div_per_share(fund)
        rows.append(
            [
                "Tier 1 — BDC Buzz",
                "Regular Dividend / Share",
                reg_div if reg_div is not None else "NA",
                "Schwab" if reg_div is not None else "NA",
            ]
        )
        for metric in _BDC_BUZZ_METRICS:
            rows.append(_metric_row("Tier 1 — BDC Buzz", metric, sym_metrics, rsi_val))
        for metric in (*_VALUATION_METRICS, "Issuer Asset Coverage"):
            rows.append(
                _metric_row("Tier 1 — Systematic Income", metric, sym_metrics, rsi_val)
            )
        return rows

    if sec_type == "CEF":
        rows.append(_metric_row("Technicals", "14-Day RSI", sym_metrics, rsi_val))
        for metric in _CEF_METRICS:
            rows.append(
                _metric_row("Tier 1 — Systematic Income", metric, sym_metrics, rsi_val)
            )
        return rows

    if sec_type in ("PFD", "Preferred", "Note"):
        rows.append(_metric_row("Technicals", "14-Day RSI", sym_metrics, rsi_val))
        for metric in _FIXED_INCOME_METRICS:
            rows.append(
                _metric_row("Tier 1 — Systematic Income", metric, sym_metrics, rsi_val)
            )
        return rows

    rows.append(_metric_row("Technicals", "14-Day RSI", sym_metrics, rsi_val))
    return rows


def build_candidate_detail_rows(
    sym: str,
    *,
    sec_type: str,
    sleeve: str,
    desc: str,
    fundamental: Mapping[str, Any],
    nav_val: float | None,
    nav_type: str,
    rsi_val: float | None,
    sym_metrics: Mapping[str, tuple[CellValue, str]],
    signal: str = "",
    score: int | None = None,
) -> list[list[CellValue]]:
    """Build a type-scoped detail tab for an unheld candidate symbol.

    Uses the same ``Rubric | Metric | Value | Source`` layout as holding tabs
    without position-specific rows (Quantity, Cost Basis, Accounts).
    """
    raw_freq = fundamental.get("divFreq")
    div_period = (
        DIVIDEND_FREQ_LABELS.get(int(raw_freq), "NA")
        if isinstance(raw_freq, (int, float))
        and not isinstance(raw_freq, bool)
        and int(raw_freq) > 0
        else "NA"
    )
    raw_yield = fundamental.get("divYield")
    div_yield: CellValue = (
        round(float(raw_yield) / 100.0, 6)
        if isinstance(raw_yield, (int, float))
        and not isinstance(raw_yield, bool)
        and float(raw_yield) > 0
        else "NA"
    )
    nav_cell: CellValue = nav_val if nav_val is not None else "NA"
    nav_source = (
        "Yahoo X<SYM>X"
        if nav_type == "CEF"
        else ("SEC EDGAR" if nav_type == "BDC" else "NA")
    )

    rows: list[list[CellValue]] = [
        list(HOLDING_TAB_HEADERS),
        ["Overview", "Symbol", sym, "Universe"],
        ["Overview", "Type", sec_type or "NA", "Universe"],
        ["Overview", "Sleeve", sleeve or "NA", "Universe"],
        ["Overview", "Description", desc or "NA", "Schwab" if desc else "NA"],
        ["Overview", "Held", "No", "Schwab"],
        ["Overview", "Screen Signal", signal or "NA", "Screener"],
        [
            "Overview",
            "Screen Score",
            score if score is not None else "NA",
            "Screener",
        ],
        [
            "Overview",
            "Price",
            '=IFERROR(GOOGLEFINANCE(C2,"price"),"NA")',
            "Google Finance",
        ],
        [
            "Overview",
            "Dividend Period",
            div_period,
            "Schwab" if div_period != "NA" else "NA",
        ],
        [
            "Overview",
            "Ex-Dividend Date",
            _fmt_date(fundamental.get("nextDivExDate") or fundamental.get("divExDate")),
            "Schwab"
            if (fundamental.get("nextDivExDate") or fundamental.get("divExDate"))
            else "NA",
        ],
        [
            "Overview",
            "Dividend Date",
            _fmt_date(
                fundamental.get("nextDivPayDate") or fundamental.get("divPayDate")
            ),
            "Schwab"
            if (fundamental.get("nextDivPayDate") or fundamental.get("divPayDate"))
            else "NA",
        ],
        [
            "Overview",
            "Dividend Yield",
            div_yield,
            "Schwab" if div_yield != "NA" else "NA",
        ],
    ]
    if sec_type in ("BDC", "CEF"):
        rows.append(
            ["Overview", "NAV", nav_cell, nav_source if nav_cell != "NA" else "NA"]
        )
        rows.append(
            [
                "Overview",
                "Premium/Discount",
                '=IF(AND(ISNUMBER(C9),ISNUMBER(C14),C14>0),(C9-C14)/C14,"NA")',
                "Formula",
            ]
        )
    rows.extend(_rubric_rows_for_type(sec_type, fundamental, sym_metrics, rsi_val))
    return rows


def build_economic_data_rows(
    macro_metrics: Mapping[str, tuple[CellValue, str]] | None = None,
) -> list[list[CellValue]]:
    """Build rows for the shared ``Economic Data`` tab.

    Args:
        macro_metrics: Optional mapping of metric name to ``(value, source)``.

    Returns:
        Headered rows containing all non-ticker-specific macro and market data.
    """
    lookup = macro_metrics or {}
    rows: list[list[CellValue]] = [list(HOLDING_TAB_HEADERS)]
    for rubric, metric in _ECONOMIC_METRICS:
        if metric in lookup:
            val, src = lookup[metric]
            rows.append([rubric, metric, val, src])
        else:
            rows.append([rubric, metric, "NA", "NA"])
    return rows


def build_holding_tabs(
    accounts: Sequence[dict[str, Any]],
    *,
    mask_accounts: bool = True,
    account_names: Mapping[str, str] | None = None,
    cost_basis_by_account: Mapping[str, Mapping[str, float]] | None = None,
    existing_positions: Mapping[tuple[str, str], tuple[float, float | None]]
    | None = None,
    fundamentals: Mapping[str, Mapping[str, Any]] | None = None,
    fetched_navs: Mapping[str, float] | None = None,
    descriptions: Mapping[str, str] | None = None,
    nav_types: Mapping[str, str] | None = None,
    rsi_by_symbol: Mapping[str, float] | None = None,
    symbol_metrics: Mapping[str, Mapping[str, tuple[CellValue, str]]] | None = None,
) -> dict[str, list[list[CellValue]]]:
    """Build one type-scoped research tab per currently held symbol.

    Args:
        accounts: Account objects returned by ``fetch_accounts_with_positions``.
        mask_accounts: When true, mask account numbers to their last 4 characters.
        account_names: Optional mapping of account label to user-defined Name.
        cost_basis_by_account: Optional mapping of raw account number to
            ``{symbol: total_cost_basis}``.
        existing_positions: Optional prior ``(account_num, symbol) -> (qty, basis)``.
        fundamentals: Optional mapping of symbol to Schwab fundamental dict.
        fetched_navs: Optional mapping of uppercase symbol to fetched NAV.
        descriptions: Optional mapping of symbol to Schwab reference description.
        nav_types: Optional mapping of uppercase symbol to ``CEF`` or ``BDC``.
        rsi_by_symbol: Optional mapping of uppercase symbol to 14-day RSI.
        symbol_metrics: Optional per-symbol dictionary of ``metric -> (val, src)``
            merged from SQLite history, fixed-income terms, and SEC filings.

    Returns:
        Sorted mapping of ``symbol -> rows`` for every currently held symbol.
    """
    agg = _aggregate_positions(
        accounts,
        mask_accounts=mask_accounts,
        account_names=account_names or {},
        cost_basis_by_account=cost_basis_by_account or {},
        existing_positions=existing_positions or {},
    )
    fund_lookup = fundamentals or {}
    nav_lookup = fetched_navs or {}
    desc_lookup = descriptions or {}
    type_lookup = nav_types or {}
    rsi_lookup = rsi_by_symbol or {}
    extra_lookup = symbol_metrics or {}

    tabs: dict[str, list[list[CellValue]]] = {}
    for sym in sorted(agg):
        rec = agg[sym]
        fund = fund_lookup.get(sym, {})
        desc = desc_lookup.get(sym) or rec["description"]
        nav_type = type_lookup.get(sym, "")
        sec_type = classify_security_type(sym, rec["asset_type"], desc, nav_type)

        rows: list[list[CellValue]] = [list(HOLDING_TAB_HEADERS)]
        rows.extend(
            _overview_rows(
                sym,
                rec,
                fund,
                desc,
                sec_type,
                nav_type,
                nav_lookup.get(sym),
            )
        )
        rows.extend(
            _rubric_rows_for_type(
                sec_type,
                fund,
                extra_lookup.get(sym, {}),
                rsi_lookup.get(sym),
            )
        )
        tabs[sym] = rows
    return tabs
