"""Command-line interface for loading Schwab holdings into Google Sheets."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from findata.fred import (
    DEFAULT_FRED_KEY_PATH,
    fetch_fred_macro_metrics,
    load_fred_api_key,
)
from findata.holding_tabs import (
    ECONOMIC_TAB_NAME,
    build_economic_data_rows,
    build_holding_tabs,
)
from findata.holdings import (
    CellValue,
    build_snapshot,
    compute_cost_basis,
    extract_account_names,
    extract_existing_navs,
    extract_existing_positions,
    positions_needing_cost_basis,
)
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_navs_with_sources
from findata.schwab import (
    SchwabConfig,
    SchwabError,
    fetch_account_hashes,
    fetch_accounts_with_positions,
    fetch_daily_closes,
    fetch_quote_metadata,
    fetch_trade_history,
    load_schwab_config,
)
from findata.sheets import SheetsClient, SheetsError
from findata.technicals import compute_rsi_14, fetch_move_index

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


def _make_logger(verbose: bool):
    def log(message: str) -> None:
        if verbose:
            print(message, flush=True)

    return log


def _collect_macro_metrics(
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

    log("Fetching MOVE index from Yahoo Finance...")
    move_val = fetch_move_index()
    if move_val is not None:
        metrics["MOVE Index"] = (move_val, "Yahoo ^MOVE")
        log(f"  MOVE Index: {move_val} [Yahoo ^MOVE]")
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
    total_positions = sum(
        len((entry.get("securitiesAccount") or {}).get("positions") or [])
        for entry in accounts
    )
    log(f"Fetched {len(accounts)} accounts and {total_positions} positions.")
    mask_accounts = not args.unmask_accounts

    log(f"Connecting to Google Sheets ({args.spreadsheet_id})...")
    sheets = SheetsClient.from_service_account(
        spreadsheet_id=args.spreadsheet_id,
        key_path=Path(args.google_key),
    )
    if not args.dry_run:
        log(f"Ensuring tabs ({ACCOUNTS_TAB}, {COMBINED_TAB})...")
        sheets.ensure_tabs(
            (ACCOUNTS_TAB, COMBINED_TAB),
            renames={LEGACY_HOLDINGS_TAB: COMBINED_TAB},
            reorder=True,
        )

    log(f"Reading existing {ACCOUNTS_TAB} and {COMBINED_TAB} tabs...")
    account_names = extract_account_names(sheets.read_tab_values(ACCOUNTS_TAB))
    existing_combined_rows = sheets.read_tab_values(COMBINED_TAB)
    existing_positions = extract_existing_positions(existing_combined_rows)
    existing_navs = extract_existing_navs(existing_combined_rows)
    log(
        f"Found {len(account_names)} named accounts, "
        f"{len(existing_positions)} existing positions with cost basis, and "
        f"{len(existing_navs)} existing NAV values."
    )
    symbols = {
        str((pos.get("instrument") or {}).get("symbol") or "")
        for entry in accounts
        for pos in (entry.get("securitiesAccount") or {}).get("positions") or []
    }
    log(f"Fetching Schwab dividend/fundamental data for {len(symbols)} symbols...")
    fundamentals, descriptions = fetch_quote_metadata(config, symbols)
    sec_user_agent = os.environ.get("FINDATA_SEC_USER_AGENT", DEFAULT_SEC_USER_AGENT)
    log("Fetching NAVs for CEFs (Yahoo X<SYM>X) and BDCs (SEC EDGAR)...")
    fetched_navs, nav_types = fetch_navs_with_sources(
        symbols,
        descriptions,
        sec_user_agent=sec_user_agent,
        on_progress=log if args.verbose else None,
    )
    log(f"Fetched {len(fetched_navs)} NAV values.")
    needed_by_account = positions_needing_cost_basis(
        accounts,
        existing_positions,
        mask_accounts=mask_accounts,
        account_names=account_names,
    )
    recalc_positions = sum(len(syms) for syms in needed_by_account.values())

    cost_basis_by_account: dict[str, dict[str, float]] = {}
    trade_count = 0
    recalculated = 0
    if args.skip_history:
        log("Skipping trade history fetch (--skip-history).")
    elif not needed_by_account:
        log("All open positions match spreadsheet; skipping trade history fetch.")
    else:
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
            years=args.history_years,
            on_progress=log if args.verbose else None,
        )
        trade_count = sum(len(txs) for txs in trade_history.values())
        log(f"Computing cost basis from {trade_count} trade transactions...")
        cost_basis_by_account = {
            acct_num: compute_cost_basis(txs, symbols=needed_by_account[acct_num])
            for acct_num, txs in trade_history.items()
        }
        recalculated = recalc_positions

    log("Building snapshot rows...")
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
    )

    if args.dry_run:
        print(
            f"Dry run complete: {snapshot.account_count} accounts, "
            f"{snapshot.position_count} positions, "
            f"{recalc_positions} needing cost basis recalculation "
            f"({len(needed_by_account)} accounts, {trade_count} trades fetched)."
        )
        return 0

    log(f"Writing {ACCOUNTS_TAB} tab ({len(snapshot.account_rows)} rows)...")
    accounts_cells = sheets.replace_tab_values(
        ACCOUNTS_TAB,
        snapshot.account_rows,
        value_input_option="RAW",
    )
    log(f"Writing {COMBINED_TAB} tab ({len(snapshot.combined_rows)} rows)...")
    combined_cells = sheets.replace_tab_values(
        COMBINED_TAB,
        snapshot.combined_rows,
        value_input_option="USER_ENTERED",
    )
    log(f"Hiding Account Num column (B) on {COMBINED_TAB}...")
    sheets.hide_column(COMBINED_TAB, 1)

    tab_titles = list(snapshot.account_tabs)
    created_tabs = sheets.ensure_account_tabs_from_template(
        COMBINED_TAB,
        tab_titles,
        start_index=2,
    )
    if created_tabs:
        log(f"Created {len(created_tabs)} account tabs: {', '.join(created_tabs)}")
    for tab_title, tab_rows in snapshot.account_tabs.items():
        log(f"Writing {tab_title} tab ({len(tab_rows)} rows)...")
        sheets.replace_tab_values(
            tab_title,
            tab_rows,
            value_input_option="USER_ENTERED",
        )

    macro_metrics = _collect_macro_metrics(Path(args.fred_key), args.verbose, log)
    rsi_by_symbol = _collect_rsi(config, symbols, log)

    economic_rows = build_economic_data_rows(macro_metrics)
    log(f"Ensuring {ECONOMIC_TAB_NAME} tab...")
    sheets.ensure_tabs([ECONOMIC_TAB_NAME])
    log(f"Writing {ECONOMIC_TAB_NAME} tab ({len(economic_rows)} rows)...")
    sheets.replace_tab_values(
        ECONOMIC_TAB_NAME,
        economic_rows,
        value_input_option="USER_ENTERED",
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
    )
    log(f"Ensuring {len(holding_tabs)} per-holding rubric tabs...")
    sheets.ensure_tabs(list(holding_tabs))
    for sym, tab_rows in holding_tabs.items():
        log(f"Writing holding tab {sym} ({len(tab_rows)} rows)...")
        sheets.replace_tab_values(sym, tab_rows, value_input_option="USER_ENTERED")

    print(
        f"Loaded {snapshot.account_count} accounts ({accounts_cells} cells), "
        f"{snapshot.position_count} positions ({combined_cells} cells; "
        f"{recalculated} cost basis recalculated), "
        f"{len(snapshot.account_tabs)} account tabs, and "
        f"{len(holding_tabs)} holding tabs into {args.spreadsheet_id}."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``findata`` CLI command.

    Args:
        argv: Optional sequence of command-line arguments.

    Returns:
        Process exit code.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (SchwabError, SheetsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
