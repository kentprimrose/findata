"""Read-only Portfolio Tracker packet exporter for investment-committee reviews."""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from findata.fixed_income import TERMS_TAB_NAME
from findata.holding_tabs import ECONOMIC_TAB_NAME
from findata.holdings import (
    CASH_SYMBOL,
    DRY_POWDER_SYMBOLS,
    RECOMMENDED_ACCOUNT_LABEL,
    _normalize_header,
    _parse_sheet_number,
    _parse_sheet_percent,
)
from findata.screener import (
    CANDIDATES_TAB_NAME,
    DEFAULT_GOOGLE_KEY,
    DEFAULT_SPREADSHEET_ID,
)
from findata.sec_bdc import BDC_OVERRIDES_TAB_NAME
from findata.sheets import SheetsClient, SheetsError
from findata.universe import UNIVERSE_TAB_NAME

COMBINED_TAB = "Combined"

_T3_PATTERNS: tuple[str, ...] = (
    "derived proxy",
    "derived (bdc buzz",
    "heuristic",
)
_T1_PATTERNS: tuple[str, ...] = (
    "sec xbrl",
    "sec 10-q",
    "sec 10-k",
    "sec nport",
    "sec n-cen",
    "sec n-csr",
    "sec edgar",
    "fred",
    "ny fed",
    "us treasury",
    "schwab",
    "yahoo",
    "google finance",
    "sqlite",
    "formula",
    "calculated",
    "terms",
    "accounts",
    "universe",
    "screener",
)


def classify_source_trust(source: str) -> str:
    """Map a Portfolio Tracker ``Source`` label to a rubric trust tag."""
    low = source.strip().lower()
    if not low or low == "na":
        return "NA"
    if "bdc overrides" in low or "manual override" in low:
        return "T1-Manual"
    if "agy ai" in low:
        return "T2"
    if any(pat in low for pat in _T3_PATTERNS) or low.startswith("derived"):
        return "T3"
    if any(pat in low for pat in _T1_PATTERNS):
        return "T1"
    return "T1"


def _col_index(header: Sequence[str], name: str) -> int | None:
    try:
        return list(header).index(name)
    except ValueError:
        return None


def _cell(row: Sequence[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    if not rows:
        return ["*(none)*"]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        safe = [str(c).replace("\n", " ").replace("|", "/") for c in row]
        lines.append("| " + " | ".join(safe) + " |")
    return lines


def _format_macro_section(econ_rows: Sequence[Sequence[str]]) -> list[str]:
    lines = ["## Economic Data (Macro Regime Gate)"]
    if len(econ_rows) < 2:
        lines.append("*(Economic Data tab empty)*")
        return lines
    table_rows: list[list[str]] = []
    for row in econ_rows[1:]:
        rubric = _cell(row, 0)
        metric = _cell(row, 1)
        val = _cell(row, 2)
        src = _cell(row, 3)
        trust = "NA" if val == "NA" else classify_source_trust(src)
        table_rows.append([rubric, metric, val, src, trust])
    lines.extend(
        _md_table(["Rubric", "Metric", "Value", "Source", "Trust"], table_rows)
    )
    return lines


def _format_account_allocation(
    acct_totals: Mapping[str, float],
    total_mv: float,
) -> list[str]:
    if not acct_totals:
        return []
    alloc_rows = [
        [
            acct_name,
            f"${val:,.2f}",
            f"{(val / total_mv) * 100:.1f}%" if total_mv > 0 else "NA",
        ]
        for acct_name, val in sorted(acct_totals.items())
    ]
    alloc_rows.append(
        [
            "**Total**",
            f"**${total_mv:,.2f}**",
            "**100.0%**" if total_mv > 0 else "NA",
        ]
    )
    return [
        "",
        "### Account Allocation",
        *_md_table(["Account", "Market Value", "% of Portfolio"], alloc_rows),
    ]


def _format_portfolio_section(
    combined_rows: Sequence[Sequence[str]],
    target_syms: set[str],
) -> list[str]:
    lines = ["## Portfolio Context & Dry Powder"]
    if len(combined_rows) < 2:
        lines.append("*(Combined tab empty)*")
        return lines
    hdr = _normalize_header(combined_rows[0])
    i_acct = _col_index(hdr, "Account Name")
    i_sym = _col_index(hdr, "Symbol")
    i_type = _col_index(hdr, "Type")
    i_qty = _col_index(hdr, "Quantity")
    i_px = _col_index(hdr, "Price")
    i_mv = _col_index(hdr, "Market Value")
    i_cb = _col_index(hdr, "Cost Basis")
    i_pp = _col_index(hdr, "Portfolio Percent")
    i_bs = _col_index(hdr, "Buy /Sell") or _col_index(hdr, "Buy / Sell")
    i_tp = _col_index(hdr, "Target Percent")

    total_mv = sgov_mv = sgov_qty = cash_mv = 0.0
    sgov_px = sgov_pct = ""
    other_dp: dict[str, tuple[float, float, str]] = {}
    acct_totals: dict[str, float] = {}
    held_rows: list[list[str]] = []

    for row in combined_rows[1:]:
        sym = _cell(row, i_sym).upper()
        acct = _cell(row, i_acct)
        qty_val = _parse_sheet_number(_cell(row, i_qty)) or 0.0
        mv = _parse_sheet_number(_cell(row, i_mv)) or 0.0
        total_mv += mv
        if acct and acct != RECOMMENDED_ACCOUNT_LABEL:
            acct_totals[acct] = acct_totals.get(acct, 0.0) + mv
        if sym == CASH_SYMBOL:
            cash_mv += mv
            continue
        if sym == "SGOV":
            sgov_mv += mv
            sgov_qty += qty_val
            sgov_px = sgov_px or _cell(row, i_px)
            sgov_pct = sgov_pct or _cell(row, i_pp)
        elif sym in DRY_POWDER_SYMBOLS:
            prev_mv, prev_qty, prev_px = other_dp.get(sym, (0.0, 0.0, ""))
            other_dp[sym] = (
                prev_mv + mv,
                prev_qty + qty_val,
                prev_px or _cell(row, i_px),
            )
        if sym in target_syms and qty_val > 0 and acct != RECOMMENDED_ACCOUNT_LABEL:
            pp_val = _parse_sheet_percent(_cell(row, i_pp))
            tp_val = _parse_sheet_percent(_cell(row, i_tp))
            gap = (
                f"{(tp_val - pp_val) * 100:+.1f}%"
                if (pp_val is not None and tp_val is not None)
                else "Target unset"
            )
            held_rows.append(
                [
                    acct,
                    sym,
                    _cell(row, i_type),
                    _cell(row, i_qty),
                    _cell(row, i_px),
                    _cell(row, i_mv),
                    _cell(row, i_cb),
                    _cell(row, i_pp),
                    _cell(row, i_tp) or "Unset",
                    _cell(row, i_bs),
                    gap,
                ]
            )

    sgov_extra = (
        f", {sgov_qty:,.0f} shs @ {sgov_px}" if (sgov_qty > 0 and sgov_px) else ""
    )
    extra_dp_lines = [
        f"  \n- **{dp_sym} Dry Powder:** ${dp_mv:,.2f} "
        f"({(dp_mv / total_mv) * 100:.1f}%, {dp_qty:,.0f} shs @ {dp_px})"
        if total_mv > 0 and dp_px
        else f"  \n- **{dp_sym} Dry Powder:** ${dp_mv:,.2f}"
        for dp_sym, (dp_mv, dp_qty, dp_px) in sorted(other_dp.items())
    ]
    cash_line = (
        f"  \n- **Uninvested Cash:** ${cash_mv:,.2f} "
        f"({(cash_mv / total_mv) * 100:.1f}%)"
        if cash_mv > 0 and total_mv > 0
        else ""
    )
    total_dp = sgov_mv + cash_mv + sum(v[0] for v in other_dp.values())
    total_dp_line = (
        f"  \n- **Total Dry Powder (incl. Cash):** ${total_dp:,.2f} "
        f"({(total_dp / total_mv) * 100:.1f}%)"
        if (other_dp or cash_mv > 0) and total_mv > 0
        else ""
    )
    lines.append(
        f"- **Total Portfolio Market Value:** ${total_mv:,.2f}  \n"
        f"- **SGOV Dry Powder:** ${sgov_mv:,.2f} ({sgov_pct or 'NA'}{sgov_extra})"
        f"{''.join(extra_dp_lines)}{cash_line}{total_dp_line}"
    )
    lines.extend(_format_account_allocation(acct_totals, total_mv))
    lines.append("")
    lines.append("### Target Positions in Combined")
    lines.extend(
        _md_table(
            [
                "Account",
                "Symbol",
                "Type",
                "Qty",
                "Price",
                "Market Value",
                "Cost Basis",
                "Portfolio %",
                "Target %",
                "Buy / Sell",
                "Gap",
            ],
            held_rows,
        )
    )
    return lines


def _format_candidates_section(
    cand_rows: Sequence[Sequence[str]],
    target_syms: set[str],
) -> list[str]:
    lines = ["## Candidates & Top-3 Same-Sleeve Unheld Peers"]
    if len(cand_rows) < 2:
        lines.append("*(Candidates tab empty)*")
        return lines
    hdr = _normalize_header(cand_rows[0])
    i_rank = _col_index(hdr, "Rank")
    i_sig = _col_index(hdr, "Signal")
    i_score = _col_index(hdr, "Score")
    i_sym = _col_index(hdr, "Symbol")
    i_held = _col_index(hdr, "Held")
    i_sleeve = _col_index(hdr, "Sleeve")
    i_disc = _col_index(hdr, "Prem / Disc")
    i_z1 = _col_index(hdr, "Z 1Y")
    i_rsi = _col_index(hdr, "RSI(14)")
    i_k1 = _col_index(hdr, "Key Metric 1")
    i_s2 = _col_index(hdr, "Stage 2 Notes")

    target_sleeves = {
        _cell(row, i_sleeve)
        for row in cand_rows[1:]
        if _cell(row, i_sym).upper() in target_syms and _cell(row, i_sleeve)
    }

    selected: list[list[str]] = []
    peer_counts: dict[str, int] = {}
    for row in cand_rows[1:]:
        sym = _cell(row, i_sym).upper()
        sleeve = _cell(row, i_sleeve)
        held = _cell(row, i_held)
        is_target = sym in target_syms
        is_peer = (
            not is_target
            and held.lower() == "no"
            and sleeve in target_sleeves
            and peer_counts.get(sleeve, 0) < 3
        )
        if not (is_target or is_peer):
            continue
        if is_peer:
            peer_counts[sleeve] = peer_counts.get(sleeve, 0) + 1
        selected.append(
            [
                _cell(row, i_rank),
                _cell(row, i_sig),
                _cell(row, i_score),
                sym,
                held,
                sleeve,
                _cell(row, i_disc),
                _cell(row, i_z1),
                _cell(row, i_rsi),
                _cell(row, i_k1),
                _cell(row, i_s2),
            ]
        )

    lines.extend(
        _md_table(
            [
                "Rank",
                "Signal",
                "Score",
                "Symbol",
                "Held",
                "Sleeve",
                "Prem/Disc",
                "Z 1Y",
                "RSI",
                "Key Metric 1",
                "Stage 2 Notes",
            ],
            selected,
        )
    )
    return lines


def _filter_rows_by_symbol(
    rows: Sequence[Sequence[str]],
    target_syms: set[str],
) -> tuple[list[str], list[list[str]]]:
    if len(rows) < 2:
        return [], []
    headers = [c.strip() for c in rows[0]]
    matched = [
        [c.strip() for c in row]
        for row in rows[1:]
        if row and row[0].strip().upper() in target_syms
    ]
    return headers, matched


def build_packet_markdown(
    symbols: Sequence[str],
    *,
    tab_data: Mapping[str, Sequence[Sequence[str]]],
    generated_at: str | None = None,
) -> tuple[str, str]:
    """Render an immutable, sha256-hashed Markdown packet from sheet tab data.

    Args:
        symbols: Target ticker symbols to include in detail.
        tab_data: Mapping of tab title to raw string rows from ``batchGet``.
        generated_at: Optional ISO-8601 UTC timestamp string.

    Returns:
        Tuple of ``(full_markdown_with_sha_header, sha256_hex)``.
    """
    ordered_syms = sorted({s.strip().upper() for s in symbols if s.strip()})
    target_set = set(ordered_syms)
    ts = generated_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    body_lines: list[str] = []
    body_lines.extend(_format_macro_section(tab_data.get(ECONOMIC_TAB_NAME, [])))
    body_lines.append("")
    body_lines.extend(
        _format_portfolio_section(tab_data.get(COMBINED_TAB, []), target_set)
    )
    body_lines.append("")
    body_lines.extend(
        _format_candidates_section(tab_data.get(CANDIDATES_TAB_NAME, []), target_set)
    )

    terms_hdr, terms_matched = _filter_rows_by_symbol(
        tab_data.get(TERMS_TAB_NAME, []), target_set
    )
    if terms_matched:
        body_lines.extend(
            ["", "## Fixed-Income Terms", *_md_table(terms_hdr, terms_matched)]
        )

    ovr_hdr, ovr_matched = _filter_rows_by_symbol(
        tab_data.get(BDC_OVERRIDES_TAB_NAME, []), target_set
    )
    if ovr_matched:
        body_lines.extend(["", "## BDC Overrides", *_md_table(ovr_hdr, ovr_matched)])

    for sym in ordered_syms:
        rows = tab_data.get(sym, [])
        body_lines.extend(["", f"## Detail Tab: {sym}"])
        if len(rows) < 2:
            body_lines.append("*(No detail tab found in Portfolio Tracker)*")
            continue
        detail_rows = [
            [
                _cell(r, 0),
                _cell(r, 1),
                _cell(r, 2),
                _cell(r, 3),
                "NA" if _cell(r, 2) == "NA" else classify_source_trust(_cell(r, 3)),
            ]
            for r in rows[1:]
        ]
        body_lines.extend(
            _md_table(["Rubric", "Metric", "Value", "Source", "Trust"], detail_rows)
        )

    body = "\n".join(body_lines).strip() + "\n"
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    header = (
        "# Investment Committee Packet (Sheet-Backed)\n\n"
        f"- **Generated (UTC):** {ts}\n"
        f"- **Symbols:** {', '.join(ordered_syms)}\n"
        f"- **Packet SHA-256 (prefix):** `{digest}`\n\n"
    )
    return header + body, digest


def _held_symbols_from_sheet(sheets: SheetsClient) -> set[str]:
    combined = sheets.read_tab_values(COMBINED_TAB)
    if len(combined) < 2:
        return set()
    hdr = _normalize_header(combined[0])
    i_acct = _col_index(hdr, "Account Name")
    i_sym = _col_index(hdr, "Symbol")
    i_qty = _col_index(hdr, "Quantity")
    out: set[str] = set()
    for row in combined[1:]:
        sym = _cell(row, i_sym).upper()
        acct = _cell(row, i_acct)
        qty = _parse_sheet_number(_cell(row, i_qty))
        if (
            not sym
            or sym == CASH_SYMBOL
            or sym in DRY_POWDER_SYMBOLS
            or acct == RECOMMENDED_ACCOUNT_LABEL
            or (qty is not None and qty <= 0)
        ):
            continue
        out.add(sym)
    return out


def _ranked_unheld_triggers(
    cand_rows: Sequence[Sequence[str]],
) -> list[tuple[str, str]]:
    hdr = _normalize_header(cand_rows[0])
    i_sig = _col_index(hdr, "Signal")
    i_sym = _col_index(hdr, "Symbol")
    i_held = _col_index(hdr, "Held")
    i_sleeve = _col_index(hdr, "Sleeve")
    ranked: list[tuple[str, str]] = []
    seen: set[str] = set()
    for row in cand_rows[1:]:
        if _cell(row, i_sig) != "BUY TRIGGER" or _cell(row, i_held).lower() != "no":
            continue
        sym = _cell(row, i_sym).upper()
        if sym and sym not in seen:
            seen.add(sym)
            ranked.append((sym, _cell(row, i_sleeve) or "Other"))
    return ranked


def select_sleeve_diversified_triggers(
    cand_rows: Sequence[Sequence[str]],
    limit: int,
) -> list[str]:
    """Select up to ``limit`` unheld ``BUY TRIGGER`` symbols, diversified by Sleeve.

    Picks the highest-ranked unheld ``BUY TRIGGER`` from each distinct ``Sleeve``
    first, then fills remaining slots up to ``limit`` in rank order.
    """
    if len(cand_rows) < 2 or limit <= 0:
        return []
    ranked = _ranked_unheld_triggers(cand_rows)
    picked: list[str] = []
    seen_sleeves: set[str] = set()
    for sym, sleeve in ranked:
        if len(picked) >= limit:
            break
        if sleeve not in seen_sleeves:
            picked.append(sym)
            seen_sleeves.add(sleeve)
    picked_set = set(picked)
    for sym, _ in ranked:
        if len(picked) >= limit:
            break
        if sym not in picked_set:
            picked.append(sym)
            picked_set.add(sym)
    return picked


def _top_trigger_symbols_from_sheet(sheets: SheetsClient, limit: int) -> set[str]:
    cands = sheets.read_tab_values(CANDIDATES_TAB_NAME)
    return set(select_sleeve_diversified_triggers(cands, limit))


def _resolve_target_symbols(
    args: argparse.Namespace,
    sheets: SheetsClient,
) -> list[str]:
    syms: set[str] = {
        tok.strip().upper() for tok in args.symbols.split(",") if tok.strip()
    }
    if args.all_held:
        syms.update(_held_symbols_from_sheet(sheets))
    if args.top_triggers > 0:
        syms.update(_top_trigger_symbols_from_sheet(sheets, args.top_triggers))
    return sorted(syms)


def _build_packet_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="findata packet",
        description="Export a frozen Markdown packet from Portfolio Tracker.",
    )
    parser.add_argument(
        "--symbols",
        default="",
        help="Comma-separated ticker symbols (e.g. BXSL,TSLX,PDI).",
    )
    parser.add_argument(
        "--all-held",
        action="store_true",
        help="Include all currently held non-SGOV symbols from Combined.",
    )
    parser.add_argument(
        "--top-triggers",
        type=int,
        default=0,
        help="Include top N unheld BUY TRIGGER symbols from Candidates.",
    )
    parser.add_argument(
        "--out",
        default="",
        help="Output Markdown file path (prints to stdout if omitted).",
    )
    parser.add_argument(
        "--google-key",
        default=os.environ.get("FINDATA_GOOGLE_KEY", DEFAULT_GOOGLE_KEY),
        help=f"Path to Google SA key JSON (default: {DEFAULT_GOOGLE_KEY}).",
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.environ.get("FINDATA_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        help="Target Google Spreadsheet ID.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``findata packet`` / ``findata-packet``."""
    args = _build_packet_parser().parse_args(argv)
    try:
        sheets = SheetsClient.from_service_account(
            spreadsheet_id=args.spreadsheet_id,
            key_path=Path(args.google_key),
        )
        symbols = _resolve_target_symbols(args, sheets)
        if not symbols:
            print(
                "error: specify --symbols, --all-held, or --top-triggers N.",
                file=sys.stderr,
            )
            return 2
        existing = sheets.get_tab_ids()
        shared = [
            t
            for t in (
                ECONOMIC_TAB_NAME,
                COMBINED_TAB,
                CANDIDATES_TAB_NAME,
                TERMS_TAB_NAME,
                BDC_OVERRIDES_TAB_NAME,
                UNIVERSE_TAB_NAME,
            )
            if t in existing
        ]
        detail = [s for s in symbols if s in existing]
        tab_data = sheets.batch_read_tab_values([*shared, *detail])
    except SheetsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    markdown, digest = build_packet_markdown(symbols, tab_data=tab_data)
    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(markdown, encoding="utf-8")
        print(f"Wrote packet ({len(symbols)} symbols, sha256={digest}) to {out_path}")
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
