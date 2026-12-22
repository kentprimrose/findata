"""Pure transformations from Schwab account payloads to spreadsheet rows."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

ACCOUNTS_HEADERS: list[str] = [
    "Account",
    "Account Type",
    "Name",
    "Cash Balance",
]

SUMMARY_TAB_NAME = "Summary"
CASH_SYMBOL = "CASH"
RECOMMENDED_ACCOUNT_LABEL = "Recommended"
DRY_POWDER_SYMBOLS: frozenset[str] = frozenset(
    {"SGOV", "JAAA", "USFR", "TFLO", "BIL", "SHV", "VBIL", "BOXX"}
)

SUMMARY_HEADERS: list[str] = [
    "Metric",
    "Value",
    "Notes",
]

COMBINED_HEADERS: list[str] = [
    "Account Name",
    "Account Num",
    "Symbol",
    "Type",
    "Quantity",
    "Price",
    "Market\nValue",
    "Cost\nBasis",
    "Dividend\nPeriod",
    "Ex-Dividend\nDate",
    "Dividend\nDate",
    "Dividend\n%",
    "NAV",
    "Premium/\nDiscount",
    "Portfolio\nPercent",
    "Target\nPercent",
    "Buy\n/Sell",
]

_MATURITY_RE = re.compile(r"\b20\d{2}\b")
_PREFERRED_SYM_RE = re.compile(r"^[A-Z]+-[A-Z]$")
_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")


def format_security_type(symbol: str, sec_type: str) -> str:
    """Append `` (rsv)`` to dry-powder reserve securities (e.g. ``ETF (rsv)``).

    Args:
        symbol: Ticker symbol.
        sec_type: Base security-type label (e.g. ``ETF``, ``ETF (Staging)``).

    Returns:
        Formatted security-type label with `` (rsv)`` for dry-powder symbols.
    """
    cleaned = sec_type.strip()
    if symbol.strip().upper() not in DRY_POWDER_SYMBOLS:
        return cleaned
    base = _TRAILING_PAREN_RE.sub("", cleaned).strip() or "ETF"
    return f"{base} (rsv)"


def classify_security_type(
    symbol: str,
    asset_type: str,
    description: str = "",
    nav_type: str = "",
) -> str:
    """Return a brief security-type label for the ``Type`` column.

    Dry-powder reserve securities (e.g. ``SGOV``, ``JAAA``) receive a
    `` (rsv)`` suffix such as ``ETF (rsv)``.

    Args:
        symbol: Ticker symbol.
        asset_type: Schwab position ``assetType``.
        description: Security description from Schwab reference metadata.
        nav_type: Optional ``CEF`` or ``BDC`` classification from NAV lookup.

    Returns:
        Brief label such as ``BDC``, ``CEF``, ``ETF``, ``ETF (rsv)``, ``PFD``,
        ``Note``, ``MF``, ``REIT``, or ``Stock``.
    """
    if nav_type:
        return format_security_type(symbol, nav_type)
    sym = symbol.strip().upper()
    desc = description.upper()
    base = ""
    if "%" in desc and _MATURITY_RE.search(desc):
        base = "Note"
    elif _PREFERRED_SYM_RE.match(sym) or any(
        tok in desc for tok in ("PFD", "PRF", "PREF")
    ):
        base = "PFD"
    elif "BDC" in desc:
        base = "BDC"
    elif "REIT" in desc:
        base = "REIT"
    elif asset_type == "COLLECTIVE_INVESTMENT":
        base = "CEF" if "TRUST" in desc else "ETF"
    elif asset_type == "MUTUAL_FUND":
        base = "MF"
    elif asset_type == "OPTION":
        base = "Opt"
    elif asset_type == "EQUITY":
        base = "Stock"
    return (
        format_security_type(symbol, base) if base or sym in DRY_POWDER_SYMBOLS else ""
    )


DIVIDEND_FREQ_LABELS: dict[int, str] = {
    1: "Annual",
    2: "Semi-Annual",
    4: "Quarterly",
    12: "Monthly",
}

type CellValue = str | int | float


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    """Tabular representation of all Schwab accounts and positions."""

    combined_rows: list[list[CellValue]]
    account_rows: list[list[CellValue]]
    account_count: int
    position_count: int
    account_tabs: dict[str, list[list[CellValue]]] = field(default_factory=dict)


_INVALID_SHEET_TITLE_RE = re.compile(r"[\\/?*\[\]:]")


def sanitize_sheet_title(name: str) -> str:
    """Return a valid Google Sheets tab title (max 100 chars, no reserved chars).

    Args:
        name: Desired tab title.

    Returns:
        Sanitized tab title.
    """
    cleaned = " ".join(_INVALID_SHEET_TITLE_RE.sub(" ", name).split())
    return (cleaned or "Account")[:100]


def build_summary_rows(
    combined_tab: str = "Combined",
    *,
    accounts_tab: str = "Accounts",
) -> list[list[CellValue]]:
    """Build live-formula rows for the ``Summary`` portfolio overview tab.

    All metrics reference the ``Combined`` and ``Accounts`` tabs via Google
    Sheets formulas so values stay automatically in sync with live prices,
    dividend yields, and account cash balances.

    Args:
        combined_tab: Name of the combined holdings tab.
        accounts_tab: Name of the accounts tab holding per-account cash balances.

    Returns:
        Header row followed by portfolio summary metric rows.
    """
    c_ref = f"'{combined_tab}'" if " " in combined_tab else combined_tab
    a_ref = f"'{accounts_tab}'" if " " in accounts_tab else accounts_tab
    mv_col = f"{c_ref}!$G$2:$G"
    div_col = f"{c_ref}!$L$2:$L"
    cash_col = f"{a_ref}!$D$2:$D"
    return [
        list(SUMMARY_HEADERS),
        [
            "Total Portfolio Value",
            f"=SUM({mv_col})",
            f"Total Market Value across all holdings and cash in {combined_tab}",
        ],
        [
            "Projected Annual Income",
            (
                f"=SUM(ARRAYFORMULA(IF(ISNUMBER({mv_col})*ISNUMBER({div_col}),"
                f"{mv_col}*{div_col},0)))"
            ),
            f"Sum of Market Value x Dividend % across all holdings in {combined_tab}",
        ],
        [
            "Current Effective Rate-of-Return",
            "=IF(B2>0,B3/B2,0)",
            "Projected Annual Income / Total Portfolio Value",
        ],
        [
            "Combined Cash Balance",
            f"=SUM({cash_col})",
            f"Total uninvested cash across all accounts ({accounts_tab})",
        ],
    ]


def build_buy_sell_formula(row_idx: int) -> str:
    """Return an account-specific Buy/Sell share-delta formula for Combined/Account.

    For securities held across multiple accounts (e.g. ``SGOV``), allocates the
    portfolio-wide share delta proportionally to each account's current share of
    the symbol's total market value. For single-account holdings and unheld
    recommended buys (symbol total market value == 0), the weight is ``1``.
    """
    sym_mv = f"SUMIF(Combined!$C$2:$C,C{row_idx},Combined!$G$2:$G)"
    sym_cnt = f"MAX(1,COUNTIF(Combined!$C$2:$C,C{row_idx}))"
    return (
        f"=IF(AND(ISNUMBER(P{row_idx}),ISNUMBER(O{row_idx}),"
        f"ISNUMBER(F{row_idx}),F{row_idx}>0),"
        f"ROUND((((P{row_idx}-O{row_idx})*SUM(Combined!$G$2:$G))/F{row_idx})"
        f'*IF({sym_mv}>0,G{row_idx}/{sym_mv},1/{sym_cnt}),0),"")'
    )


def _fill_combined_formulas(
    rows: list[list[CellValue]],
    *,
    symbol_tab_ids: Mapping[str, int] | None = None,
    is_account_tab: bool = False,
) -> None:
    """Populate row-relative formulas and symbol tab links for Combined-format rows."""
    tab_ids = symbol_tab_ids or {}
    for idx, row in enumerate(rows, start=2):
        raw_sym = str(row[2]).strip()
        sym_upper = raw_sym.upper()
        is_cash = sym_upper == CASH_SYMBOL
        acct_num = str(row[1]).strip()
        is_legacy_recommended = (
            str(row[0]).strip() == RECOMMENDED_ACCOUNT_LABEL and not acct_num
        )
        if not is_cash and sym_upper in tab_ids:
            gid = tab_ids[sym_upper]
            row[2] = f'=HYPERLINK("#gid={gid}","{raw_sym}")'
        if not is_legacy_recommended and acct_num:
            row[0] = (
                f'=IFERROR(INDEX(Accounts!$C$2:$C,MATCH(B{idx},Accounts!$A$2:$A,0)),"")'
            )
        if is_cash:
            row[4] = (
                f"=IFERROR(INDEX(Accounts!$D$2:$D,MATCH(B{idx},Accounts!$A$2:$A,0)),0)"
            )
            row[5] = 1
            row[6] = f'=IF(AND(ISNUMBER(E{idx}),ISNUMBER(F{idx})),E{idx}*F{idx},"")'
            row[13] = ""
            row[14] = (
                f"=IFERROR(SUMIF(Combined!$C$2:$C,C{idx},Combined!$G$2:$G)"
                "/SUM(Combined!$G$2:$G),0)"
            )
            row[15] = ""
            row[16] = ""
            continue
        row[5] = f'=IFERROR(GOOGLEFINANCE(C{idx},"price"),"")'
        row[6] = f'=IF(AND(ISNUMBER(E{idx}),ISNUMBER(F{idx})),E{idx}*F{idx},"")'
        row[13] = (
            f"=IF(AND(ISNUMBER(F{idx}),ISNUMBER(M{idx}),M{idx}>0),"
            f'(F{idx}-M{idx})/M{idx},"")'
        )
        row[14] = (
            f"=IFERROR(SUMIF(Combined!$C$2:$C,C{idx},Combined!$G$2:$G)"
            "/SUM(Combined!$G$2:$G),0)"
        )
        if is_account_tab:
            lookup = f"INDEX(Combined!$P$2:$P,MATCH(C{idx},Combined!$C$2:$C,0))"
            row[15] = f'=IFERROR(IF({lookup}="","",{lookup}),"")'
        row[16] = build_buy_sell_formula(idx)


def _unique_tab_title(base: str, used: set[str]) -> str:
    candidate = sanitize_sheet_title(base)
    if candidate not in used:
        used.add(candidate)
        return candidate
    suffix = 2
    while True:
        trimmed = candidate[: 100 - len(f" ({suffix})")]
        numbered = f"{trimmed} ({suffix})"
        if numbered not in used:
            used.add(numbered)
            return numbered
        suffix += 1


def mask_account_number(account_number: str) -> str:
    """Mask an account number to its last four characters.

    Args:
        account_number: Raw brokerage account number.

    Returns:
        Masked identifier such as ``****1234``.
    """
    cleaned = account_number.strip()
    if len(cleaned) <= 4:
        return "****"
    return f"****{cleaned[-4:]}"


def extract_account_names(rows: Sequence[Sequence[str]]) -> dict[str, str]:
    """Read existing ``Account -> Name`` mappings from the Accounts tab.

    Args:
        rows: Raw rows returned from the ``Accounts`` tab (including header row).

    Returns:
        Mapping of account identifier to non-empty user-assigned name.
    """
    if not rows:
        return {}
    header = [cell.strip() for cell in rows[0]]
    try:
        acct_idx = header.index("Account")
        name_idx = header.index("Name")
    except ValueError:
        return {}

    names: dict[str, str] = {}
    for row in rows[1:]:
        if acct_idx >= len(row) or name_idx >= len(row):
            continue
        account = row[acct_idx].strip()
        name = row[name_idx].strip()
        if account and name:
            names[account] = name
    return names


def _parse_sheet_number(raw: str) -> float | None:
    cleaned = raw.strip().replace(",", "").replace("$", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _normalize_header(cells: Sequence[str]) -> list[str]:
    return [" ".join(cell.split()) for cell in cells]


def extract_existing_positions(
    rows: Sequence[Sequence[str]],
) -> dict[tuple[str, str], tuple[float, float | None]]:
    """Read existing ``(Account Num, Symbol) -> (Quantity, Cost Basis)``.

    Falls back to the ``Account`` column when reading a legacy sheet without
    ``Account Num``. Rows with a valid quantity are retained even when
    ``Cost Basis`` is blank so unchanged quantities do not trigger recalc.

    Args:
        rows: Raw rows returned from the ``Combined`` tab (including header row).

    Returns:
        Mapping of ``(account_key, symbol)`` to ``(quantity, cost_basis_or_none)``.
    """
    if not rows:
        return {}
    header = _normalize_header(rows[0])
    acct_col = "Account Num" if "Account Num" in header else "Account"
    try:
        acct_idx = header.index(acct_col)
        sym_idx = header.index("Symbol")
        qty_idx = header.index("Quantity")
        basis_idx = header.index("Cost Basis")
    except ValueError:
        return {}

    positions: dict[tuple[str, str], tuple[float, float | None]] = {}
    for row in rows[1:]:
        if max(acct_idx, sym_idx, qty_idx) >= len(row):
            continue
        account = row[acct_idx].strip()
        symbol = row[sym_idx].strip()
        if not account or symbol.upper() == CASH_SYMBOL:
            continue
        qty = _parse_sheet_number(row[qty_idx])
        raw_basis = row[basis_idx] if basis_idx < len(row) else ""
        basis = _parse_sheet_number(raw_basis)
        if symbol and qty is not None and qty > 0:
            positions[(account, symbol)] = (qty, basis)
    return positions


def extract_existing_navs(
    rows: Sequence[Sequence[str]],
) -> dict[tuple[str, str], float]:
    """Read existing ``(Account Num, Symbol) -> NAV`` values from Combined.

    Args:
        rows: Raw rows returned from the ``Combined`` tab (including header row).

    Returns:
        Mapping of ``(account_num, symbol)`` to numeric NAV values.
    """
    if not rows:
        return {}
    header = _normalize_header(rows[0])
    if "NAV" not in header or "Symbol" not in header:
        return {}
    acct_col = "Account Num" if "Account Num" in header else "Account"
    if acct_col not in header:
        return {}
    acct_idx = header.index(acct_col)
    sym_idx = header.index("Symbol")
    nav_idx = header.index("NAV")

    navs: dict[tuple[str, str], float] = {}
    for row in rows[1:]:
        if max(acct_idx, sym_idx, nav_idx) >= len(row):
            continue
        account = row[acct_idx].strip()
        symbol = row[sym_idx].strip()
        nav = _parse_sheet_number(row[nav_idx])
        if account and symbol and nav is not None:
            navs[(account, symbol)] = nav
    return navs


def _parse_sheet_percent(raw: str) -> float | None:
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        return None
    is_pct = cleaned.endswith("%")
    num_str = cleaned[:-1].strip() if is_pct else cleaned
    try:
        val = float(num_str)
    except ValueError:
        return None
    return round(val / 100.0, 6) if is_pct else round(val, 6)


def extract_existing_target_percents(
    rows: Sequence[Sequence[str]],
) -> dict[str, float]:
    """Read existing ``Symbol -> Target Percent`` decimals from Combined.

    Args:
        rows: Raw rows returned from the ``Combined`` tab (including header row).

    Returns:
        Mapping of uppercase symbol to target portfolio percentage as a decimal
        (e.g. ``0.05`` for ``5%``).
    """
    if not rows:
        return {}
    header = _normalize_header(rows[0])
    if "Symbol" not in header or "Target Percent" not in header:
        return {}
    sym_idx = header.index("Symbol")
    target_idx = header.index("Target Percent")

    targets: dict[str, float] = {}
    for row in rows[1:]:
        if max(sym_idx, target_idx) >= len(row):
            continue
        sym = row[sym_idx].strip().upper()
        if not sym or sym == CASH_SYMBOL:
            continue
        pct = _parse_sheet_percent(row[target_idx])
        if pct is not None and sym not in targets:
            targets[sym] = pct
    return targets


def resolve_account_label(
    account_ref: str,
    account_names: Mapping[str, str],
    valid_labels: Collection[str],
) -> str | None:
    """Resolve an account name or masked account number to its ``Account Num`` label.

    Rejects empty strings and the legacy ``Recommended`` placeholder label.

    Args:
        account_ref: Account name (e.g. ``Roth IRA Kent``) or masked label.
        account_names: Mapping of ``Account Num`` label to display name.
        valid_labels: Known valid ``Account Num`` labels from the ``Accounts`` tab.

    Returns:
        Matched ``Account Num`` label, or ``None`` if no valid account matches.
    """
    cleaned = account_ref.strip()
    if not cleaned or cleaned.lower() == RECOMMENDED_ACCOUNT_LABEL.lower():
        return None
    if cleaned in valid_labels:
        return cleaned
    cleaned_lower = cleaned.lower()
    for label, name in account_names.items():
        if label.strip().lower() == cleaned_lower and label in valid_labels:
            return label
        if name.strip().lower() == cleaned_lower and label in valid_labels:
            return label
    return None


def normalize_recommended_accounts(
    symbol: str,
    accounts: str | Sequence[str] | None,
    *,
    account_names: Mapping[str, str],
    valid_labels: Sequence[str],
) -> list[str]:
    """Resolve and enforce single- vs multi-account rules for a recommended symbol.

    Dry-powder reserve securities (``DRY_POWDER_SYMBOLS``) may be allocated to
    multiple accounts; all other securities are constrained to a single account.

    Args:
        symbol: Ticker symbol.
        accounts: Requested account name/label or sequence of them.
        account_names: Mapping of ``Account Num`` label to display name.
        valid_labels: Ordered sequence of valid ``Account Num`` labels.

    Returns:
        Deduplicated list of resolved ``Account Num`` labels (empty only if no
        valid accounts exist).
    """
    raw_items: list[str]
    if accounts is None:
        raw_items = []
    elif isinstance(accounts, str):
        raw_items = [accounts]
    else:
        raw_items = list(accounts)

    resolved: list[str] = []
    valid_set = set(valid_labels)
    for item in raw_items:
        label = resolve_account_label(item, account_names, valid_set)
        if label and label not in resolved:
            resolved.append(label)

    if not resolved and valid_labels:
        resolved = [valid_labels[0]]

    if symbol.strip().upper() not in DRY_POWDER_SYMBOLS:
        return resolved[:1]
    return resolved


def _resolve_row_account(
    row: Sequence[str],
    num_idx: int,
    name_idx: int,
    name_to_label: Mapping[str, str],
) -> str | None:
    acct_num = row[num_idx].strip() if 0 <= num_idx < len(row) else ""
    acct_name = row[name_idx].strip() if 0 <= name_idx < len(row) else ""
    if acct_num and acct_num.lower() != RECOMMENDED_ACCOUNT_LABEL.lower():
        return acct_num
    if acct_name and acct_name.lower() != RECOMMENDED_ACCOUNT_LABEL.lower():
        return name_to_label.get(acct_name.lower(), acct_name)
    return None


def extract_existing_recommended_accounts(
    rows: Sequence[Sequence[str]],
    *,
    account_names: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Read existing ``Symbol -> [Account Num]`` allocations for unheld rows.

    Identifies unheld recommended rows by ``Quantity == 0`` (ignoring ``CASH``
    and the legacy ``Recommended`` placeholder). Non-dry-powder symbols are
    constrained to a single account label.

    Args:
        rows: Raw rows returned from the ``Combined`` tab (including header row).
        account_names: Optional mapping of ``Account Num`` label to display name
            used to resolve rows that only carry an ``Account Name``.

    Returns:
        Mapping of uppercase symbol to deduplicated list of account identifiers.
    """
    if not rows:
        return {}
    header = _normalize_header(rows[0])
    if "Symbol" not in header or "Quantity" not in header:
        return {}
    sym_idx = header.index("Symbol")
    qty_idx = header.index("Quantity")
    num_idx = header.index("Account Num") if "Account Num" in header else -1
    name_idx = header.index("Account Name") if "Account Name" in header else -1
    if num_idx < 0 and name_idx < 0:
        return {}

    name_to_label = {
        name.strip().lower(): label.strip()
        for label, name in (account_names or {}).items()
        if name.strip() and label.strip()
    }
    allocated: dict[str, list[str]] = {}
    for row in rows[1:]:
        sym = row[sym_idx].strip().upper() if sym_idx < len(row) else ""
        qty = _parse_sheet_number(row[qty_idx]) if qty_idx < len(row) else None
        if not sym or sym == CASH_SYMBOL or qty is None or qty != 0:
            continue
        resolved = _resolve_row_account(row, num_idx, name_idx, name_to_label)
        if not resolved:
            continue
        bucket = allocated.setdefault(sym, [])
        if resolved not in bucket and (sym in DRY_POWDER_SYMBOLS or not bucket):
            bucket.append(resolved)
    return allocated


def extract_existing_symbol_types(rows: Sequence[Sequence[str]]) -> dict[str, str]:
    """Read existing ``Symbol -> Type`` labels from Combined.

    Args:
        rows: Raw rows returned from the ``Combined`` tab (including header row).

    Returns:
        Mapping of uppercase symbol to non-empty ``Type`` label.
    """
    if not rows:
        return {}
    header = _normalize_header(rows[0])
    if "Symbol" not in header or "Type" not in header:
        return {}
    sym_idx = header.index("Symbol")
    type_idx = header.index("Type")
    out: dict[str, str] = {}
    for row in rows[1:]:
        if max(sym_idx, type_idx) >= len(row):
            continue
        sym = row[sym_idx].strip().upper()
        sec_type = row[type_idx].strip()
        if sym and sec_type and sym not in out:
            out[sym] = sec_type
    return out


def _format_date(raw: Any) -> str:
    if not isinstance(raw, str) or len(raw) < 10:
        return ""
    return raw[:10]


def _dividend_fields(
    fundamental: Mapping[str, Any],
) -> tuple[str, str, str, float | str]:
    raw_freq = fundamental.get("divFreq")
    freq_label = (
        DIVIDEND_FREQ_LABELS.get(int(raw_freq), "")
        if isinstance(raw_freq, (int, float))
        and not isinstance(raw_freq, bool)
        and int(raw_freq) > 0
        else ""
    )
    ex_date = _format_date(
        fundamental.get("nextDivExDate") or fundamental.get("divExDate")
    )
    pay_date = _format_date(
        fundamental.get("nextDivPayDate") or fundamental.get("divPayDate")
    )
    raw_yield = fundamental.get("divYield")
    div_pct: float | str = (
        round(float(raw_yield) / 100.0, 6)
        if isinstance(raw_yield, (int, float))
        and not isinstance(raw_yield, bool)
        and float(raw_yield) > 0
        else ""
    )
    return freq_label, ex_date, pay_date, div_pct


def _position_qty(position: dict[str, Any]) -> float:
    long_qty = float(position.get("longQuantity") or 0)
    short_qty = float(position.get("shortQuantity") or 0)
    return round(long_qty - short_qty, 6)


def positions_needing_cost_basis(
    accounts: Sequence[dict[str, Any]],
    existing_positions: Mapping[tuple[str, str], tuple[float, float | None]],
    *,
    mask_accounts: bool = True,
    account_names: Mapping[str, str] | None = None,
    tolerance: float = 1e-6,
) -> dict[str, set[str]]:
    """Identify open positions whose quantity differs from the spreadsheet.

    Args:
        accounts: Account objects returned by ``fetch_accounts_with_positions``.
        existing_positions: Prior ``(account_display, symbol) -> (qty, cost_basis)``.
        mask_accounts: When true, mask account numbers to their last 4 characters.
        account_names: Optional mapping of account label to user-defined Name.
        tolerance: Quantity difference threshold treated as unchanged.

    Returns:
        Mapping of raw ``accountNumber`` to the set of symbols requiring
        cost-basis recalculation.
    """
    names = account_names or {}
    needed: dict[str, set[str]] = {}
    for entry in accounts:
        sa = entry.get("securitiesAccount") or {}
        raw_number = str(sa.get("accountNumber") or "")
        label = mask_account_number(raw_number) if mask_accounts else raw_number
        display_name = names.get(label, "") or label
        for pos in sa.get("positions") or []:
            symbol = str((pos.get("instrument") or {}).get("symbol") or "")
            qty = _position_qty(pos)
            if not symbol or qty == 0:
                continue
            existing = existing_positions.get((label, symbol))
            if existing is None:
                existing = existing_positions.get((display_name, symbol))
            if (
                existing is None
                or existing[1] is None
                or abs(existing[0] - qty) > tolerance
            ):
                needed.setdefault(raw_number, set()).add(symbol)
    return needed


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number(value: Any) -> float | str:
    if not _is_number(value):
        return ""
    return round(float(value), 6)


def _fee_total(items: Sequence[dict[str, Any]]) -> float:
    total = 0.0
    for item in items:
        if item.get("feeType") and _is_number(item.get("cost")):
            total += abs(float(item["cost"]))
    return total


def _apply_trade_item(
    ledger: dict[str, list[float]],
    symbol: str,
    qty_delta: float,
    raw_cost: float,
    fee_share: float,
) -> None:
    held, basis = ledger.get(symbol, [0.0, 0.0])
    if qty_delta > 0:
        ledger[symbol] = [held + qty_delta, basis + abs(raw_cost) + fee_share]
        return
    if qty_delta < 0:
        sold = abs(qty_delta)
        if held > 0:
            ratio = min(sold, held) / held
            basis = max(0.0, basis * (1.0 - ratio))
        ledger[symbol] = [max(0.0, held - sold), basis]


def compute_cost_basis(
    transactions: Sequence[dict[str, Any]],
    *,
    symbols: Collection[str] | None = None,
) -> dict[str, float]:
    """Calculate total remaining cost basis per symbol from TRADE history.

    Uses the average-cost method: buys add ``abs(cost)`` plus fees, and sells
    reduce remaining cost basis proportionally to shares sold.

    Args:
        transactions: Chronologically sorted Schwab ``TRADE`` transactions.
        symbols: Optional allowlist of symbols to calculate.

    Returns:
        Mapping of symbol to computed total remaining cost basis (rounded to cents).
    """
    allowed = set(symbols) if symbols is not None else None
    ledger: dict[str, list[float]] = {}
    for tx in transactions:
        items = tx.get("transferItems") or []
        security_items = [
            item
            for item in items
            if (item.get("instrument") or {}).get("assetType") != "CURRENCY"
            and (item.get("instrument") or {}).get("symbol")
            and _is_number(item.get("amount"))
        ]
        if not security_items:
            continue
        fee_share = _fee_total(items) / len(security_items)
        for item in security_items:
            symbol = str(item["instrument"]["symbol"])
            if allowed is not None and symbol not in allowed:
                continue
            qty_delta = float(item["amount"])
            raw_cost = float(item.get("cost") or 0.0)
            _apply_trade_item(ledger, symbol, qty_delta, raw_cost, fee_share)

    return {
        symbol: round(basis, 2)
        for symbol, (held, basis) in ledger.items()
        if held > 0 and basis > 0
    }


def _position_row(
    account_label: str,
    account_display: str,
    position: dict[str, Any],
    cost_basis_map: Mapping[str, float],
    existing_positions: Mapping[tuple[str, str], tuple[float, float | None]],
    fundamentals: Mapping[str, Mapping[str, Any]],
    existing_navs: Mapping[tuple[str, str], float],
    fetched_navs: Mapping[str, float],
    descriptions: Mapping[str, str],
    nav_types: Mapping[str, str],
    existing_targets: Mapping[str, float],
) -> list[CellValue]:
    instrument = position.get("instrument") or {}
    symbol = str(instrument.get("symbol") or "")
    asset_type = str(instrument.get("assetType") or "")
    qty = _position_qty(position)
    if symbol in cost_basis_map:
        cost_basis: float | str = cost_basis_map[symbol]
    elif (account_label, symbol) in existing_positions:
        prior = existing_positions[(account_label, symbol)][1]
        cost_basis = prior if prior is not None else ""
    elif (account_display, symbol) in existing_positions:
        prior = existing_positions[(account_display, symbol)][1]
        cost_basis = prior if prior is not None else ""
    else:
        cost_basis = ""

    div_period, ex_date, pay_date, div_pct = _dividend_fields(
        fundamentals.get(symbol, {})
    )
    sym_upper = symbol.upper()
    if sym_upper in fetched_navs:
        nav: float | str = fetched_navs[sym_upper]
    else:
        nav = existing_navs.get((account_label, symbol), "")

    sec_desc = descriptions.get(symbol) or str(instrument.get("description") or "")
    sec_type = classify_security_type(
        symbol,
        asset_type,
        description=sec_desc,
        nav_type=nav_types.get(sym_upper, ""),
    )
    target_pct: float | str = existing_targets.get(sym_upper, "")

    return [
        "",  # Filled with =INDEX/MATCH lookup into Accounts once row index is known.
        account_label,
        symbol,
        sec_type,
        qty,
        "",  # Filled with =GOOGLEFINANCE formula once row index is known.
        "",  # Filled with =Quantity*Price formula once row index is known.
        cost_basis,
        div_period,
        ex_date,
        pay_date,
        div_pct,
        nav,
        "",  # Filled with =(Price-NAV)/NAV formula once row index is known.
        "",  # Filled with portfolio Market Value % formula once row index is known.
        target_pct,
        "",  # Filled with recommended Buy/Sell share delta formula once known.
    ]


def _account_cash_balance(sa: Mapping[str, Any]) -> float:
    """Return uninvested cash + money market sweep balance from Schwab account data."""
    cb = sa.get("currentBalances") or {}
    if not isinstance(cb, Mapping):
        return 0.0
    raw_cash = cb.get("cashBalance") or 0.0
    raw_mmf = cb.get("moneyMarketFund") or 0.0
    try:
        return round(float(raw_cash) + float(raw_mmf), 2)
    except TypeError, ValueError:
        return 0.0


def _cash_row(account_label: str) -> list[CellValue]:
    return [
        "",  # Filled with =INDEX/MATCH lookup into Accounts.
        account_label,
        CASH_SYMBOL,
        "Cash",
        0.0,  # Filled with live =INDEX/MATCH into Accounts Cash Balance.
        1,
        "",  # Filled with =E*F formula.
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",  # Filled with Portfolio Percent formula.
        "",
        "",
    ]


def _recommended_row(
    symbol: str,
    target_pct: float,
    *,
    account_label: str,
    fundamentals: Mapping[str, Mapping[str, Any]],
    fetched_navs: Mapping[str, float],
    descriptions: Mapping[str, str],
    nav_types: Mapping[str, str],
    existing_symbol_types: Mapping[str, str],
) -> list[CellValue]:
    sym_upper = symbol.upper()
    div_period, ex_date, pay_date, div_pct = _dividend_fields(
        fundamentals.get(sym_upper, {})
    )
    nav: float | str = fetched_navs.get(sym_upper, "")
    sec_type = format_security_type(
        sym_upper,
        existing_symbol_types.get(sym_upper)
        or classify_security_type(
            sym_upper,
            "",
            description=descriptions.get(sym_upper, ""),
            nav_type=nav_types.get(sym_upper, ""),
        ),
    )
    return [
        "" if account_label else RECOMMENDED_ACCOUNT_LABEL,
        account_label,
        sym_upper,
        sec_type,
        0,
        "",  # Filled with =GOOGLEFINANCE formula.
        "",  # Filled with =Quantity*Price formula.
        "",
        div_period,
        ex_date,
        pay_date,
        div_pct,
        nav,
        "",  # Filled with Premium/Discount formula.
        "",  # Filled with Portfolio Percent formula.
        round(target_pct, 2),
        "",  # Filled with Buy/Sell formula.
    ]


def _append_recommended_rows(
    combined_data: list[list[CellValue]],
    target_lookup: Mapping[str, float],
    held_symbols: set[str],
    *,
    recommended_accounts: Mapping[str, str | Sequence[str]],
    account_names: Mapping[str, str],
    valid_account_labels: Sequence[str],
    fundamentals: Mapping[str, Mapping[str, Any]],
    fetched_navs: Mapping[str, float],
    descriptions: Mapping[str, str],
    nav_types: Mapping[str, str],
    existing_symbol_types: Mapping[str, str],
) -> None:
    for sym in sorted(target_lookup):
        sym_upper = sym.upper()
        if (
            sym_upper in held_symbols
            or sym_upper in ("SGOV", CASH_SYMBOL)
            or target_lookup[sym] <= 0
        ):
            continue
        labels = normalize_recommended_accounts(
            sym_upper,
            recommended_accounts.get(sym_upper),
            account_names=account_names,
            valid_labels=valid_account_labels,
        ) or [""]
        for label in labels:
            combined_data.append(
                _recommended_row(
                    sym_upper,
                    target_lookup[sym],
                    account_label=label,
                    fundamentals=fundamentals,
                    fetched_navs=fetched_navs,
                    descriptions=descriptions,
                    nav_types=nav_types,
                    existing_symbol_types=existing_symbol_types,
                )
            )


def _build_account_tabs(
    account_data: Sequence[Sequence[CellValue]],
    combined_data: Sequence[Sequence[CellValue]],
    cash_rows_by_account: Mapping[str, list[CellValue]],
    symbol_tab_ids: Mapping[str, int] | None,
) -> dict[str, list[list[CellValue]]]:
    by_account_label: dict[str, list[list[CellValue]]] = {}
    for row in combined_data:
        by_account_label.setdefault(str(row[1]), []).append(list(row))

    used_titles: set[str] = {"Summary", "Candidates", "Accounts", "Combined"}
    account_tabs: dict[str, list[list[CellValue]]] = {}
    for acct_row in account_data:
        label = str(acct_row[0])
        acct_name = str(acct_row[2])
        tab_rows = [list(r) for r in by_account_label.get(label, [])]
        if not tab_rows:
            continue
        if label in cash_rows_by_account:
            tab_rows.append(list(cash_rows_by_account[label]))
        tab_title = _unique_tab_title(acct_name or label, used_titles)
        _fill_combined_formulas(
            tab_rows, symbol_tab_ids=symbol_tab_ids, is_account_tab=True
        )
        account_tabs[tab_title] = [list(COMBINED_HEADERS), *tab_rows]
    return account_tabs


def build_snapshot(
    accounts: list[dict[str, Any]],
    *,
    mask_accounts: bool = True,
    account_names: Mapping[str, str] | None = None,
    cost_basis_by_account: Mapping[str, Mapping[str, float]] | None = None,
    existing_positions: Mapping[tuple[str, str], tuple[float, float | None]]
    | None = None,
    fundamentals: Mapping[str, Mapping[str, Any]] | None = None,
    existing_navs: Mapping[tuple[str, str], float] | None = None,
    fetched_navs: Mapping[str, float] | None = None,
    descriptions: Mapping[str, str] | None = None,
    nav_types: Mapping[str, str] | None = None,
    existing_targets: Mapping[str, float] | None = None,
    existing_symbol_types: Mapping[str, str] | None = None,
    existing_recommended_accounts: Mapping[str, str | Sequence[str]] | None = None,
    symbol_tab_ids: Mapping[str, int] | None = None,
) -> PortfolioSnapshot:
    """Convert raw Schwab account payloads into Accounts and Combined tables.

    Args:
        accounts: Account objects returned by ``fetch_accounts_with_positions``.
        mask_accounts: When true, mask account numbers to their last 4 characters.
        account_names: Optional mapping of account label to user-defined Name.
        cost_basis_by_account: Optional mapping of raw account number to
            ``{symbol: total_cost_basis}``.
        existing_positions: Optional prior ``(account_num, symbol) -> (qty, basis)``
            used to preserve cost basis for unchanged open positions.
        fundamentals: Optional mapping of symbol to Schwab fundamental dict.
        existing_navs: Optional prior ``(account_num, symbol) -> nav`` values
            preserved when NAV is not supplied by an API.
        fetched_navs: Optional mapping of uppercase symbol to freshly fetched NAV.
        descriptions: Optional mapping of symbol to security description.
        nav_types: Optional mapping of uppercase symbol to ``CEF`` or ``BDC``.
        existing_targets: Optional prior ``symbol -> target_pct`` decimals
            preserved from ``Combined``.
        existing_symbol_types: Optional prior ``symbol -> Type`` labels used
            for unheld recommended rows.
        existing_recommended_accounts: Optional prior ``symbol -> account(s)``
            allocations for unheld recommended rows.
        symbol_tab_ids: Optional mapping of uppercase symbol to Google Sheet
            ``sheetId`` (gid) so symbols render as clickable links to their tabs.

    Returns:
        Portfolio snapshot containing headered Accounts and Combined rows.
    """
    names = account_names or {}
    basis_lookup = cost_basis_by_account or {}
    existing = existing_positions or {}
    fund_lookup = fundamentals or {}
    nav_lookup = existing_navs or {}
    fetched_nav_lookup = fetched_navs or {}
    desc_lookup = descriptions or {}
    nav_type_lookup = nav_types or {}
    target_lookup = existing_targets or {}
    type_lookup = existing_symbol_types or {}
    account_data: list[list[CellValue]] = []
    combined_data: list[list[CellValue]] = []
    cash_rows_by_account: dict[str, list[CellValue]] = {}
    held_symbols: set[str] = set()

    for entry in accounts:
        sa = entry.get("securitiesAccount") or {}
        raw_number = str(sa.get("accountNumber") or "")
        label = mask_account_number(raw_number) if mask_accounts else raw_number
        acct_type = str(sa.get("type") or "")
        acct_name = names.get(label, "")
        display_name = acct_name or label
        cash_balance = _account_cash_balance(sa)
        positions = sa.get("positions") or []
        acct_basis = basis_lookup.get(raw_number, {})

        account_data.append([label, acct_type, acct_name, cash_balance])
        if cash_balance > 0:
            cash_rows_by_account[label] = _cash_row(label)
        for pos in positions:
            sym_upper = (
                str((pos.get("instrument") or {}).get("symbol") or "").strip().upper()
            )
            if sym_upper:
                held_symbols.add(sym_upper)
            combined_data.append(
                _position_row(
                    label,
                    display_name,
                    pos,
                    acct_basis,
                    existing,
                    fund_lookup,
                    nav_lookup,
                    fetched_nav_lookup,
                    desc_lookup,
                    nav_type_lookup,
                    target_lookup,
                )
            )

    position_count = len(combined_data)
    account_data.sort(key=lambda row: str(row[0]))
    combined_data.sort(key=lambda row: (str(row[1]), str(row[2])))

    account_tabs = _build_account_tabs(
        account_data, combined_data, cash_rows_by_account, symbol_tab_ids
    )
    for acct_row in account_data:
        label = str(acct_row[0])
        if label in cash_rows_by_account:
            combined_data.append(list(cash_rows_by_account[label]))

    valid_account_labels = [str(row[0]) for row in account_data]
    rec_accounts_lookup = {
        k.upper(): v for k, v in (existing_recommended_accounts or {}).items()
    }
    _append_recommended_rows(
        combined_data,
        target_lookup,
        held_symbols,
        recommended_accounts=rec_accounts_lookup,
        account_names=names,
        valid_account_labels=valid_account_labels,
        fundamentals=fund_lookup,
        fetched_navs=fetched_nav_lookup,
        descriptions=desc_lookup,
        nav_types=nav_type_lookup,
        existing_symbol_types=type_lookup,
    )

    _fill_combined_formulas(
        combined_data, symbol_tab_ids=symbol_tab_ids, is_account_tab=False
    )

    return PortfolioSnapshot(
        combined_rows=[list(COMBINED_HEADERS), *combined_data],
        account_rows=[list(ACCOUNTS_HEADERS), *account_data],
        account_count=len(account_data),
        position_count=position_count,
        account_tabs=account_tabs,
    )
