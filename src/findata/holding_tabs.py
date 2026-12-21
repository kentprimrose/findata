"""Per-holding research tab builders and shared Economic Data tab."""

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

_TIER1_BDC_BUZZ_METRICS: tuple[str, ...] = (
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

_TIER1_SYSTEMATIC_INCOME_METRICS: tuple[str, ...] = (
    "Valn-Adj NAV TR (1Y)",
    "Valn-Adj NAV TR (3Y)",
    "Valn-Adj NAV TR (5Y)",
    "Discount Z-Score (1Y)",
    "Discount Z-Score (5Y)",
    "DSSP (Discount Spread vs Peers)",
    "YSSP (Yield Spread vs Peers)",
    "Covered Yield",
    "Distribution Coverage",
    "UNII / Annual Distribution",
    "ROC %",
    "Leverage %",
    "Management Fee %",
    "Post-Discount Fee Drag",
    "Term-Fund Pull-to-Par Uplift",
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
    ("Tier 1 — BDC Buzz", "VIX"),
    ("Tier 1 — BDC Buzz", "CNN Fear & Greed"),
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


def _regular_div_per_share(fundamental: Mapping[str, Any]) -> float | str:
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
    return "NA"


def _overview_rows(
    sym: str,
    rec: Mapping[str, Any],
    fundamental: Mapping[str, Any],
    desc: str,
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
    sec_type = classify_security_type(sym, rec["asset_type"], desc, nav_type) or "NA"
    cost_basis: CellValue = (
        round(rec["cost_basis_sum"], 2) if rec["has_all_basis"] else "NA"
    )
    nav_cell: CellValue = nav_val if nav_val is not None else "NA"
    nav_source = (
        "Yahoo X<SYM>X"
        if nav_type == "CEF"
        else ("SEC EDGAR" if nav_type == "BDC" else "NA")
    )

    return [
        ["Overview", "Symbol", sym, "Schwab"],
        ["Overview", "Type", sec_type, "Derived"],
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
        ["Overview", "NAV", nav_cell, nav_source if nav_cell != "NA" else "NA"],
        [
            "Overview",
            "Premium/Discount",
            '=IF(AND(ISNUMBER(C6),ISNUMBER(C14),C14>0),(C6-C14)/C14,"NA")',
            "Formula",
        ],
    ]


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
) -> dict[str, list[list[CellValue]]]:
    """Build one ticker-specific research tab per currently held symbol.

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

    tabs: dict[str, list[list[CellValue]]] = {}
    for sym in sorted(agg):
        rec = agg[sym]
        fund = fund_lookup.get(sym, {})
        desc = desc_lookup.get(sym) or rec["description"]
        rows: list[list[CellValue]] = [list(HOLDING_TAB_HEADERS)]
        rows.extend(
            _overview_rows(
                sym,
                rec,
                fund,
                desc,
                type_lookup.get(sym, ""),
                nav_lookup.get(sym),
            )
        )

        reg_div = _regular_div_per_share(fund)
        rows.append(
            [
                "Tier 1 — BDC Buzz",
                "Regular Dividend / Share",
                reg_div,
                "Schwab" if reg_div != "NA" else "NA",
            ]
        )
        for metric in _TIER1_BDC_BUZZ_METRICS:
            if metric == "14-Day RSI" and sym in rsi_lookup:
                rows.append(
                    [
                        "Tier 1 — BDC Buzz",
                        metric,
                        rsi_lookup[sym],
                        "Schwab Price History",
                    ]
                )
            else:
                rows.append(["Tier 1 — BDC Buzz", metric, "NA", "NA"])
        for metric in _TIER1_SYSTEMATIC_INCOME_METRICS:
            rows.append(["Tier 1 — Systematic Income", metric, "NA", "NA"])

        tabs[sym] = rows
    return tabs
