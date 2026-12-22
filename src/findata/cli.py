"""Command-line interface for loading Schwab holdings into Google Sheets."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from findata.advise import main as advise_main
from findata.drive import run_auth_drive
from findata.fixed_income import (
    DEFAULT_SECURITY_TERMS,
    TERMS_TAB_NAME,
    SecurityTerm,
    compute_fixed_income_metrics,
    default_terms_rows,
    fetch_nyfed_sofr,
    issuer_tickers_from_terms,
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
    build_holding_tabs,
    quarterly_div_per_share,
)
from findata.holdings import (
    CASH_SYMBOL,
    DRY_POWDER_SYMBOLS,
    SUMMARY_TAB_NAME,
    CellValue,
    build_snapshot,
    build_summary_rows,
    classify_security_type,
    compute_cost_basis,
    extract_account_names,
    extract_existing_navs,
    extract_existing_positions,
    extract_existing_recommended_accounts,
    extract_existing_symbol_types,
    extract_existing_target_percents,
    format_security_type,
    positions_needing_cost_basis,
)
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_navs_with_sources
from findata.packet import main as packet_main
from findata.schwab import (
    SchwabConfig,
    SchwabError,
    fetch_account_hashes,
    fetch_accounts_with_positions,
    fetch_daily_closes,
    fetch_quote_snapshot,
    fetch_trade_history,
    load_schwab_config,
)
from findata.screener import (
    CANDIDATES_TAB_NAME,
    compute_bdc_sector_averages,
)
from findata.screener import main as screen_main
from findata.sec_ai import fetch_ai_bdc_metrics
from findata.sec_bdc import (
    BDC_OVERRIDES_HEADERS,
    BDC_OVERRIDES_TAB_NAME,
    DEFAULT_SEC_CACHE_DB,
    derive_bdc_tier_and_target,
    derive_ex_pik_coverage,
    fetch_sec_credit_metrics,
    parse_bdc_overrides_rows,
)
from findata.sec_cef import fetch_sec_cef_metrics
from findata.sheets import SheetsClient, SheetsError
from findata.technicals import (
    compute_rsi_14,
    compute_sentiment_proxy,
    fetch_move_index,
)
from findata.universe import UNIVERSE_TAB_NAME

DEFAULT_SCHWAB_CONFIG = "~/.config/findata/schwab.json"
DEFAULT_GOOGLE_KEY = "~/.config/findata/google-sa.json"
DEFAULT_SPREADSHEET_ID = "1TvE3avcU2xP2OprBNfiaE6HTCnNNEQGRrw8Ec1xQFjU"
DEFAULT_HISTORY_YEARS = 5
ACCOUNTS_TAB = "Accounts"
COMBINED_TAB = "Combined"
LEGACY_HOLDINGS_TAB = "Holdings"


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the ``findata`` CLI.

    Returns:
        Configured ``ArgumentParser``.
    """
    parser = argparse.ArgumentParser(
        prog="findata",
        description=(
            "Load the latest Schwab holdings for all accounts into Google Sheets."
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
        help=(
            f"Path to Google service account key JSON (default: {DEFAULT_GOOGLE_KEY})."
        ),
    )
    parser.add_argument(
        "--fred-key",
        default=os.environ.get("FINDATA_FRED_KEY", DEFAULT_FRED_KEY_PATH),
        help=f"Path to FRED API key file (default: {DEFAULT_FRED_KEY_PATH}).",
    )
    parser.add_argument(
        "--history-db",
        default=os.environ.get("FINDATA_HISTORY_DB", DEFAULT_HISTORY_DB),
        help=f"Path to SQLite history database (default: {DEFAULT_HISTORY_DB}).",
    )
    parser.add_argument(
        "--sec-cache",
        default=os.environ.get("FINDATA_SEC_CACHE", DEFAULT_SEC_CACHE_DB),
        help=f"Path to SQLite SEC filing cache (default: {DEFAULT_SEC_CACHE_DB}).",
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.environ.get("FINDATA_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        help="Target Google Spreadsheet ID.",
    )
    parser.add_argument(
        "--history-years",
        type=int,
        default=DEFAULT_HISTORY_YEARS,
        help=(
            "Years of TRADE history to fetch for cost basis "
            f"(default: {DEFAULT_HISTORY_YEARS})."
        ),
    )
    parser.add_argument(
        "--skip-history",
        action="store_true",
        help="Skip Schwab transaction history fetch (Cost Basis left blank).",
    )
    parser.add_argument(
        "--skip-ai",
        action="store_true",
        help="Skip cached agy AI extraction of BDC 10-Q and 8-K filings.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch holdings and report counts without writing to Google Sheets.",
    )
    parser.add_argument(
        "--unmask-accounts",
        action="store_true",
        help="Write full account numbers instead of masking to the last 4 digits.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Report step-by-step progress to stdout.",
    )
    return parser


def _make_logger(verbose: bool) -> Callable[[str], None]:
    def log(message: str) -> None:
        if verbose:
            print(message, flush=True)

    return log


def _float_metric(
    metrics: Mapping[str, tuple[CellValue, str]],
    name: str,
) -> float | None:
    raw = metrics.get(name, (None, ""))[0]
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


def _collect_macro_metrics(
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
            fetch_fred_macro_metrics(
                fred_key,
                on_progress=log if verbose else None,
            )
        )
    else:
        log(f"FRED key not found at {fred_key_path}; skipping FRED metrics.")

    log("Fetching Overnight SOFR from NY Fed...")
    sofr = fetch_nyfed_sofr()
    if sofr is not None:
        sofr_val, sofr_dt = sofr
        metrics["Overnight SOFR"] = (sofr_val, f"NY Fed SOFR ({sofr_dt})")
        log(f"  Overnight SOFR: {sofr_val} [NY Fed SOFR ({sofr_dt})]")

    log("Fetching MOVE index from Yahoo Finance...")
    move_val = fetch_move_index()
    if move_val is not None:
        metrics["MOVE Index"] = (move_val, "Yahoo ^MOVE")
        log(f"  MOVE Index: {move_val} [Yahoo ^MOVE]")

    log("Fetching T-Bill vs coupon issuance mix from US Treasury Fiscal Data...")
    treasury_mix = fetch_treasury_bill_coupon_mix()
    if treasury_mix is not None:
        mix_val, mix_src = treasury_mix
        metrics["T-Bill vs Coupon Issuance Mix"] = (mix_val, mix_src)
        log(f"  T-Bill vs Coupon Issuance Mix: {mix_val} [{mix_src}]")

    spy_rsi = compute_rsi_14(fetch_daily_closes(config, "SPY", months=3))
    vix_num = _float_metric(metrics, "VIX")
    oas_num = _float_metric(metrics, "HY Credit Spread (OAS)")
    proxy = compute_sentiment_proxy(
        vix=vix_num,
        hy_oas_decimal=oas_num,
        move=move_val,
        spy_rsi=spy_rsi,
    )
    if proxy is not None:
        score, label = proxy
        metrics["CNN Fear & Greed"] = (
            f"{score} ({label})",
            "Derived Proxy (VIX/OAS/MOVE/SPY RSI)",
        )
        log(f"  CNN Fear & Greed proxy: {score} ({label})")
    return metrics


def _collect_rsi(
    config: SchwabConfig,
    symbols: set[str],
    log: Callable[[str], None],
) -> dict[str, float]:
    log(f"Fetching 14-Day RSI from Schwab for {len(symbols)} symbols...")
    rsi_by_symbol: dict[str, float] = {}
    for sym in sorted(symbols):
        if not sym:
            continue
        rsi = compute_rsi_14(fetch_daily_closes(config, sym, months=3))
        if rsi is not None:
            rsi_by_symbol[sym.upper()] = rsi
            log(f"  RSI(14) {sym}: {rsi}")
    return rsi_by_symbol


def _load_or_seed_terms(
    sheets: SheetsClient,
    log: Callable[[str], None],
) -> dict[str, SecurityTerm]:
    sheets.ensure_tabs([TERMS_TAB_NAME])
    rows = sheets.read_tab_values(TERMS_TAB_NAME)
    if len(rows) < 2:
        seed = default_terms_rows()
        log(f"Seeding {TERMS_TAB_NAME} tab with {len(seed) - 1} security terms...")
        sheets.replace_tab_values(TERMS_TAB_NAME, seed, value_input_option="RAW")
        return dict(DEFAULT_SECURITY_TERMS)
    parsed = parse_terms_rows(rows)
    log(f"Loaded {len(parsed)} security terms from {TERMS_TAB_NAME} tab.")
    return parsed


def _load_or_init_bdc_overrides(
    sheets: SheetsClient,
    log: Callable[[str], None],
) -> dict[str, dict[str, tuple[CellValue, str]]]:
    sheets.ensure_tabs([BDC_OVERRIDES_TAB_NAME])
    rows = sheets.read_tab_values(BDC_OVERRIDES_TAB_NAME)
    if not rows:
        log(f"Initializing empty {BDC_OVERRIDES_TAB_NAME} tab...")
        sheets.replace_tab_values(
            BDC_OVERRIDES_TAB_NAME, [BDC_OVERRIDES_HEADERS], value_input_option="RAW"
        )
        return {}
    parsed = parse_bdc_overrides_rows(rows)
    count = sum(len(v) for v in parsed.values())
    log(f"Loaded {count} manual override(s) from {BDC_OVERRIDES_TAB_NAME} tab.")
    return parsed


def _build_types_by_symbol(
    accounts: Sequence[dict[str, Any]],
    descriptions: Mapping[str, str],
    nav_types: Mapping[str, str],
) -> dict[str, str]:
    types: dict[str, str] = {}
    for entry in accounts:
        for pos in (entry.get("securitiesAccount") or {}).get("positions") or []:
            inst = pos.get("instrument") or {}
            sym = str(inst.get("symbol") or "").strip().upper()
            if not sym or sym in types:
                continue
            asset_type = str(inst.get("assetType") or "")
            desc = descriptions.get(sym) or str(inst.get("description") or "")
            types[sym] = classify_security_type(
                sym, asset_type, desc, nav_types.get(sym, "")
            )
    return types


def _merge_ai_bdc_metrics(
    combined: dict[str, dict[str, tuple[CellValue, str]]],
    ai_metrics: Mapping[str, Mapping[str, tuple[CellValue, str]]],
    bdc_divs: Mapping[str, float | None],
    fundamentals: dict[str, dict[str, Any]],
) -> None:
    """Fill missing BDC metrics from AI extraction without overwriting XBRL."""
    for sym, mdict in ai_metrics.items():
        target = combined.setdefault(sym, {})
        for metric_name, val_src in mdict.items():
            if metric_name == "Dividend Date":
                fund = fundamentals.setdefault(sym, {})
                if not fund.get("nextDivPayDate") and not fund.get("divPayDate"):
                    fund["divPayDate"] = f"{val_src[0]}T00:00:00Z"
                continue
            if metric_name not in target:
                target[metric_name] = val_src

        if bdc_divs.get(sym):
            derive_ex_pik_coverage(target)


def _apply_fixed_income_terms(
    combined: dict[str, dict[str, tuple[CellValue, str]]],
    symbols: set[str],
    terms: Mapping[str, SecurityTerm],
    prices: Mapping[str, float],
    fundamentals: Mapping[str, Mapping[str, Any]],
    macro_metrics: Mapping[str, tuple[CellValue, str]],
) -> None:
    sofr_val = _float_metric(macro_metrics, "Overnight SOFR")
    ust5y_val = _float_metric(macro_metrics, "5-Year Treasury Yield (DGS5)")
    for sym, term in terms.items():
        if sym not in symbols:
            continue
        raw_div_amt = (fundamentals.get(sym) or {}).get("divAmount")
        div_override = (
            float(raw_div_amt)
            if isinstance(raw_div_amt, (int, float))
            and not isinstance(raw_div_amt, bool)
            and raw_div_amt > 0
            else None
        )
        fi_metrics = compute_fixed_income_metrics(
            term,
            prices.get(sym),
            annual_div_override=div_override,
            sofr_decimal=sofr_val,
            ust5y_decimal=ust5y_val,
        )
        combined.setdefault(sym, {}).update(fi_metrics)


def _collect_symbol_metrics(
    *,
    symbols: set[str],
    types_by_sym: Mapping[str, str],
    prices: Mapping[str, float],
    fundamentals: dict[str, dict[str, Any]],
    fetched_navs: Mapping[str, float],
    macro_metrics: Mapping[str, tuple[CellValue, str]],
    terms: Mapping[str, SecurityTerm],
    history_db_path: Path,
    sec_cache_path: Path,
    sec_user_agent: str,
    bdc_overrides: Mapping[str, Mapping[str, tuple[CellValue, str]]],
    skip_ai: bool,
    verbose: bool,
    log: Callable[[str], None],
) -> dict[str, dict[str, tuple[CellValue, str]]]:
    combined: dict[str, dict[str, tuple[CellValue, str]]] = {}

    # 1. SQLite history analytics + daily append
    current_yields = {
        sym: round(float(fund["divYield"]) / 100.0, 6)
        for sym, fund in fundamentals.items()
        if isinstance(fund.get("divYield"), (int, float))
        and not isinstance(fund.get("divYield"), bool)
        and float(fund["divYield"]) > 0
    }
    log(f"Computing history metrics from {history_db_path}...")
    with HistoryStore(history_db_path) as store:
        hist_metrics = compute_history_metrics(
            store,
            symbols,
            types_by_sym,
            current_prices=prices,
            current_navs=fetched_navs,
            current_yields=current_yields,
        )
    for sym, mdict in hist_metrics.items():
        combined.setdefault(sym, {}).update(mdict)

    # 2. Preferred / Note fixed-income yield & call warning math
    _apply_fixed_income_terms(
        combined, symbols, terms, prices, fundamentals, macro_metrics
    )

    # 3. SEC EDGAR XBRL + cached 10-Q extraction for BDCs & fixed-income issuers
    bdc_divs = {
        sym: quarterly_div_per_share(fundamentals.get(sym, {}))
        for sym, sec_type in types_by_sym.items()
        if sec_type == "BDC"
    }
    parent_issuers = {
        sym: parent
        for sym, parent in issuer_tickers_from_terms(terms).items()
        if sym in symbols
    }
    if bdc_divs or parent_issuers:
        log(
            f"Fetching SEC EDGAR credit metrics ({len(bdc_divs)} BDCs, "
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
            combined.setdefault(sym, {}).update(mdict)

    # 3b. Cached agy AI extraction for unstructured BDC 10-Q + 8-K disclosures
    if bdc_divs and not skip_ai:
        log(f"Running cached agy AI extraction for {len(bdc_divs)} BDCs...")
        ai_metrics = fetch_ai_bdc_metrics(
            list(bdc_divs),
            cache_path=sec_cache_path,
            sec_user_agent=sec_user_agent,
            on_progress=log if verbose else None,
        )
        _merge_ai_bdc_metrics(combined, ai_metrics, bdc_divs, fundamentals)

    # 4. Sponsor-agnostic SEC CEF metrics (NPORT-P, N-CEN, N-CSR/N-CSRS)
    cef_symbols = [sym for sym, stype in types_by_sym.items() if stype == "CEF"]
    if cef_symbols:
        current_discounts = {
            sym: (prices[sym] - fetched_navs[sym]) / fetched_navs[sym]
            for sym in cef_symbols
            if sym in prices and sym in fetched_navs and fetched_navs[sym] > 0
        }
        log(
            f"Fetching SEC NPORT-P/N-CEN/N-CSR metrics for {len(cef_symbols)} CEF(s)..."
        )
        cef_metrics = fetch_sec_cef_metrics(
            cef_symbols,
            current_yields=current_yields,
            current_discounts=current_discounts,
            cache_path=sec_cache_path,
            sec_user_agent=sec_user_agent,
            on_progress=log if verbose else None,
        )
        for sym, mdict in cef_metrics.items():
            combined.setdefault(sym, {}).update(mdict)

    # 4b. Apply manual BDC Overrides (highest priority, preserved across runs)
    for sym, mdict in bdc_overrides.items():
        combined.setdefault(sym, {}).update(mdict)

    # 5. Derive Ex-PIK coverage fallback & preliminary BDC Tier (1–4) / ST Target Price
    single_b = _float_metric(macro_metrics, "ICE BofA Single-B Effective Yield")
    for sym in bdc_divs:
        sm = combined.setdefault(sym, {})
        derive_ex_pik_coverage(sm)
        derived = derive_bdc_tier_and_target(
            coverage=_float_metric(sm, "Normalized Core NII Coverage"),
            non_accruals_fv=_float_metric(sm, "Non-Accruals (% Fair Value)"),
            pik_pct=_float_metric(sm, "PIK % of Total Investment Income"),
            roe=_float_metric(sm, "Multi-Year ROE"),
            net_leverage=_float_metric(sm, "Net Debt / Equity"),
            nav=fetched_navs.get(sym),
            single_b_yield=single_b,
        )
        sm.update(derived)

    return combined


def _fetch_incremental_cost_basis(
    config: SchwabConfig,
    needed_by_account: Mapping[str, set[str]],
    *,
    skip_history: bool,
    history_years: int,
    verbose: bool,
    log: Callable[[str], None],
) -> tuple[dict[str, dict[str, float]], int, int]:
    if skip_history:
        log("Skipping trade history fetch (--skip-history).")
        return {}, 0, 0
    if not needed_by_account:
        log("All open positions match spreadsheet; skipping trade history fetch.")
        return {}, 0, 0
    recalc_positions = sum(len(syms) for syms in needed_by_account.values())
    log(
        f"{recalc_positions} open positions across {len(needed_by_account)} "
        "accounts need cost basis recalculation."
    )
    log("Fetching Schwab account hashes...")
    account_hashes = {
        acct_num: acct_hash
        for acct_num, acct_hash in fetch_account_hashes(config).items()
        if acct_num in needed_by_account
    }
    trade_history = fetch_trade_history(
        config,
        account_hashes,
        years=history_years,
        on_progress=log if verbose else None,
    )
    trade_count = sum(len(txs) for txs in trade_history.values())
    log(f"Computing cost basis from {trade_count} trade transactions...")
    basis = {
        acct_num: compute_cost_basis(txs, symbols=needed_by_account[acct_num])
        for acct_num, txs in trade_history.items()
    }
    return basis, trade_count, recalc_positions


def _fill_missing_dividends_from_history(
    fundamentals: dict[str, dict[str, Any]],
    symbols: set[str],
    history_db_path: Path,
    log: Callable[[str], None],
) -> None:
    with HistoryStore(history_db_path) as store:
        for sym in sorted(symbols):
            fund = fundamentals.setdefault(sym, {})
            if fund.get("divFreq"):
                continue
            inferred = infer_dividend_fallback(store.get_dividends(sym))
            for k, v in inferred.items():
                if not fund.get(k):
                    fund[k] = v
            if inferred:
                log(
                    f"  Filled missing Schwab dividend schedule for {sym} "
                    "from SQLite history."
                )


def _write_non_universe_recommended_tabs(
    sheets: SheetsClient,
    recommended_symbols: set[str],
    *,
    existing_symbol_types: Mapping[str, str],
    descriptions: Mapping[str, str],
    fundamentals: Mapping[str, Mapping[str, Any]],
    fetched_navs: Mapping[str, float],
    nav_types: Mapping[str, str],
    rsi_by_symbol: Mapping[str, float],
    log: Callable[[str], None],
) -> None:
    if not recommended_symbols:
        return
    universe_rows = (
        sheets.read_tab_values(UNIVERSE_TAB_NAME)
        if UNIVERSE_TAB_NAME in sheets.get_tab_ids()
        else []
    )
    universe_syms = {
        r[0].strip().upper() for r in universe_rows[1:] if r and r[0].strip()
    }
    for sym in sorted(recommended_symbols - universe_syms):
        rec_rows = build_candidate_detail_rows(
            sym,
            sec_type=format_security_type(
                sym,
                existing_symbol_types.get(sym)
                or ("ETF" if sym in DRY_POWDER_SYMBOLS else "Stock"),
            ),
            sleeve="Dry Powder" if sym in DRY_POWDER_SYMBOLS else "Recommended",
            desc=descriptions.get(sym, ""),
            fundamental=fundamentals.get(sym, {}),
            nav_val=fetched_navs.get(sym),
            nav_type=nav_types.get(sym, ""),
            rsi_val=rsi_by_symbol.get(sym),
            sym_metrics={},
        )
        log(f"Writing recommended detail tab {sym} ({len(rec_rows)} rows)...")
        sheets.replace_tab_values(sym, rec_rows, value_input_option="USER_ENTERED")


def run(args: argparse.Namespace) -> int:
    """Execute the holdings load workflow.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Process exit code (0 on success).
    """
    log = _make_logger(args.verbose)
    log(f"Loading Schwab config from {args.schwab_config}...")
    config = load_schwab_config(Path(args.schwab_config))
    log("Fetching Schwab accounts and positions...")
    accounts = fetch_accounts_with_positions(config)
    if not accounts:
        raise SchwabError(
            "Schwab returned 0 accounts; aborting to avoid clearing the spreadsheet."
        )
    mask_accounts = not args.unmask_accounts

    log(f"Connecting to Google Sheets ({args.spreadsheet_id})...")
    sheets = SheetsClient.from_service_account(
        spreadsheet_id=args.spreadsheet_id,
        key_path=Path(args.google_key),
    )
    summary_created = False
    if not args.dry_run:
        summary_created = SUMMARY_TAB_NAME not in sheets.get_tab_ids()
        log(
            f"Ensuring tabs ({SUMMARY_TAB_NAME}, {COMBINED_TAB}, "
            f"{CANDIDATES_TAB_NAME}, {ACCOUNTS_TAB})..."
        )
        sheets.ensure_tabs(
            (SUMMARY_TAB_NAME, COMBINED_TAB, CANDIDATES_TAB_NAME),
            renames={LEGACY_HOLDINGS_TAB: COMBINED_TAB},
            reorder=True,
        )
        sheets.ensure_tabs([ACCOUNTS_TAB])

    log(f"Reading existing {ACCOUNTS_TAB} and {COMBINED_TAB} tabs...")
    account_names = extract_account_names(sheets.read_tab_values(ACCOUNTS_TAB))
    existing_combined_rows = sheets.read_tab_values(COMBINED_TAB)
    existing_positions = extract_existing_positions(existing_combined_rows)
    existing_navs = extract_existing_navs(existing_combined_rows)
    existing_targets = extract_existing_target_percents(existing_combined_rows)
    existing_symbol_types = extract_existing_symbol_types(existing_combined_rows)
    existing_recommended_accounts = extract_existing_recommended_accounts(
        existing_combined_rows, account_names=account_names
    )
    symbols = {
        str((pos.get("instrument") or {}).get("symbol") or "").strip().upper()
        for entry in accounts
        for pos in (entry.get("securitiesAccount") or {}).get("positions") or []
        if (pos.get("instrument") or {}).get("symbol")
    }
    recommended_symbols = {
        sym
        for sym, pct in existing_targets.items()
        if pct > 0 and sym not in symbols and sym not in ("SGOV", CASH_SYMBOL)
    }
    quote_symbols = symbols | recommended_symbols
    symbol_tab_ids: dict[str, int] = {}
    if not args.dry_run and quote_symbols:
        before_ids = sheets.get_tab_ids()
        sheets.ensure_tabs(sorted(quote_symbols))
        newly_created = [s for s in sorted(quote_symbols) if s not in before_ids]
        if newly_created:
            sheets.format_detail_tabs(newly_created)
        all_tab_ids = sheets.get_tab_ids()
        symbol_tab_ids = {s: all_tab_ids[s] for s in quote_symbols if s in all_tab_ids}
    log(f"Fetching Schwab quotes & fundamentals for {len(quote_symbols)} symbols...")
    fundamentals, descriptions, prices = fetch_quote_snapshot(config, quote_symbols)
    _fill_missing_dividends_from_history(
        fundamentals, quote_symbols, Path(args.history_db), log
    )
    sec_user_agent = os.environ.get("FINDATA_SEC_USER_AGENT", DEFAULT_SEC_USER_AGENT)
    log("Fetching NAVs for CEFs (Yahoo X<SYM>X) and BDCs (SEC EDGAR)...")
    fetched_navs, nav_types = fetch_navs_with_sources(
        quote_symbols,
        descriptions,
        sec_user_agent=sec_user_agent,
        on_progress=log if args.verbose else None,
    )

    needed_by_account = positions_needing_cost_basis(
        accounts,
        existing_positions,
        mask_accounts=mask_accounts,
        account_names=account_names,
    )
    cost_basis_by_account, trade_count, recalculated = _fetch_incremental_cost_basis(
        config,
        needed_by_account,
        skip_history=args.skip_history,
        history_years=args.history_years,
        verbose=args.verbose,
        log=log,
    )

    snapshot = build_snapshot(
        accounts,
        mask_accounts=mask_accounts,
        account_names=account_names,
        cost_basis_by_account=cost_basis_by_account,
        existing_positions=existing_positions,
        fundamentals=fundamentals,
        existing_navs=existing_navs,
        fetched_navs=fetched_navs,
        descriptions=descriptions,
        nav_types=nav_types,
        existing_targets=existing_targets,
        existing_symbol_types=existing_symbol_types,
        existing_recommended_accounts=existing_recommended_accounts,
        symbol_tab_ids=symbol_tab_ids,
    )

    if args.dry_run:
        recalc_needed = sum(len(s) for s in needed_by_account.values())
        print(
            f"Dry run complete: {snapshot.account_count} accounts, "
            f"{snapshot.position_count} positions, "
            f"{recalc_needed} needing cost basis recalculation "
            f"({len(needed_by_account)} accounts, {trade_count} trades fetched)."
        )
        return 0

    log(f"Writing {SUMMARY_TAB_NAME}, {ACCOUNTS_TAB}, and {COMBINED_TAB} tabs...")
    accounts_cells = sheets.replace_tab_values(
        ACCOUNTS_TAB, snapshot.account_rows, value_input_option="RAW"
    )
    sheets.format_currency_column(ACCOUNTS_TAB, 3)
    sheets.update_summary_tab(
        SUMMARY_TAB_NAME,
        build_summary_rows(COMBINED_TAB, accounts_tab=ACCOUNTS_TAB),
        format_sheet=summary_created,
    )
    combined_cells = sheets.replace_tab_values(
        COMBINED_TAB, snapshot.combined_rows, value_input_option="USER_ENTERED"
    )
    sheets.hide_column(COMBINED_TAB, 1)
    sheets.format_allocation_columns(COMBINED_TAB, 14)

    created_tabs = sheets.ensure_account_tabs_from_template(
        COMBINED_TAB, list(snapshot.account_tabs), start_index=3
    )
    if created_tabs:
        log(f"Created {len(created_tabs)} account tabs: {', '.join(created_tabs)}")
    for tab_title, tab_rows in snapshot.account_tabs.items():
        log(f"Writing {tab_title} tab ({len(tab_rows)} rows)...")
        sheets.replace_tab_values(
            tab_title, tab_rows, value_input_option="USER_ENTERED"
        )
        sheets.format_allocation_columns(tab_title, 14)

    macro_metrics = _collect_macro_metrics(
        config, Path(args.fred_key), args.verbose, log
    )
    rsi_by_symbol = _collect_rsi(config, quote_symbols, log)
    terms = _load_or_seed_terms(sheets, log)
    bdc_overrides = _load_or_init_bdc_overrides(sheets, log)
    types_by_sym = _build_types_by_symbol(accounts, descriptions, nav_types)
    held_bdcs = [sym for sym, st in types_by_sym.items() if st == "BDC"]
    macro_metrics.update(
        compute_bdc_sector_averages(
            held_bdcs,
            rsi_by_symbol,
            prices,
            fetched_navs,
            source_label="Held BDC Portfolio",
        )
    )
    symbol_metrics = _collect_symbol_metrics(
        symbols=symbols,
        types_by_sym=types_by_sym,
        prices=prices,
        fundamentals=fundamentals,
        fetched_navs=fetched_navs,
        macro_metrics=macro_metrics,
        terms=terms,
        history_db_path=Path(args.history_db),
        sec_cache_path=Path(args.sec_cache),
        sec_user_agent=sec_user_agent,
        bdc_overrides=bdc_overrides,
        skip_ai=args.skip_ai,
        verbose=args.verbose,
        log=log,
    )

    economic_rows = build_economic_data_rows(macro_metrics)
    sheets.ensure_tabs([ECONOMIC_TAB_NAME])
    log(f"Writing {ECONOMIC_TAB_NAME} tab ({len(economic_rows)} rows)...")
    sheets.replace_tab_values(
        ECONOMIC_TAB_NAME, economic_rows, value_input_option="USER_ENTERED"
    )

    holding_tabs = build_holding_tabs(
        accounts,
        mask_accounts=mask_accounts,
        account_names=account_names,
        cost_basis_by_account=cost_basis_by_account,
        existing_positions=existing_positions,
        fundamentals=fundamentals,
        fetched_navs=fetched_navs,
        descriptions=descriptions,
        nav_types=nav_types,
        rsi_by_symbol=rsi_by_symbol,
        symbol_metrics=symbol_metrics,
    )
    sheets.ensure_tabs(list(holding_tabs))
    for sym, tab_rows in holding_tabs.items():
        log(f"Writing holding tab {sym} ({len(tab_rows)} rows)...")
        sheets.replace_tab_values(sym, tab_rows, value_input_option="USER_ENTERED")

    _write_non_universe_recommended_tabs(
        sheets,
        recommended_symbols,
        existing_symbol_types=existing_symbol_types,
        descriptions=descriptions,
        fundamentals=fundamentals,
        fetched_navs=fetched_navs,
        nav_types=nav_types,
        rsi_by_symbol=rsi_by_symbol,
        log=log,
    )

    final_tab_ids = sheets.get_tab_ids()
    for cfg_tab in (UNIVERSE_TAB_NAME, TERMS_TAB_NAME, BDC_OVERRIDES_TAB_NAME):
        sheets.link_tab_symbols(cfg_tab, final_tab_ids)
    log("Organizing workbook tab order (config tabs + A–Z detail tabs)...")
    sheets.organize_tabs(account_tabs=list(snapshot.account_tabs))

    print(
        f"Loaded {snapshot.account_count} accounts ({accounts_cells} cells), "
        f"{snapshot.position_count} positions ({combined_cells} cells; "
        f"{recalculated} cost basis recalculated), {SUMMARY_TAB_NAME}, "
        f"{len(snapshot.account_tabs)} account tabs, "
        f"{ECONOMIC_TAB_NAME}, {TERMS_TAB_NAME}, and "
        f"{len(holding_tabs)} holding tabs into {args.spreadsheet_id}."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``findata`` CLI command.

    Dispatches ``findata screen ...`` to the two-stage candidate screener while
    preserving default holdings-loader invocation for ``findata [flags]``.

    Args:
        argv: Optional sequence of command-line arguments.

    Returns:
        Process exit code.
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "screen":
        return screen_main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "packet":
        return packet_main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "advise":
        return advise_main(raw_argv[1:])
    if raw_argv and raw_argv[0] == "auth-drive":
        return run_auth_drive(raw_argv[1:])
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    try:
        return run(args)
    except (SchwabError, SheetsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
