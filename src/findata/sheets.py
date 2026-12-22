"""Google Sheets API client authenticated via a service account JSON key."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"

PREFIX_TABS_ORDER: tuple[str, ...] = ("Summary", "Combined", "Candidates")
CONFIG_TABS_ORDER: tuple[str, ...] = (
    "Economic Data",
    "Universe",
    "Terms",
    "BDC Overrides",
)
SUFFIX_TABS_ORDER: tuple[str, ...] = ("Accounts",)


def compute_tab_order(
    existing_titles: Sequence[str],
    *,
    prefix_tabs: Sequence[str] = PREFIX_TABS_ORDER,
    account_tabs: Sequence[str] = (),
    config_tabs: Sequence[str] = CONFIG_TABS_ORDER,
    suffix_tabs: Sequence[str] = SUFFIX_TABS_ORDER,
) -> list[str]:
    """Compute canonical workbook tab order.

    Order: ``prefix_tabs`` -> ``account_tabs`` -> ``config_tabs`` ->
    all remaining detail tabs sorted alphabetically (case-insensitive) ->
    ``suffix_tabs``.

    Args:
        existing_titles: Current tab titles present in the spreadsheet.
        prefix_tabs: Leading fixed tabs (e.g. Candidates, Combined).
        account_tabs: Per-account portfolio tabs in desired order.
        config_tabs: Shared macro/config tabs placed right after account tabs.
        suffix_tabs: Trailing tabs placed at the very end (e.g. Accounts).

    Returns:
        Full ordered list containing every title in ``existing_titles`` once.
    """
    existing_set = set(existing_titles)
    ordered: list[str] = []
    seen: set[str] = set()
    for group in (prefix_tabs, account_tabs, config_tabs):
        for title in group:
            if title in existing_set and title not in seen:
                ordered.append(title)
                seen.add(title)
    suffix_set = set(suffix_tabs)
    remaining = sorted(
        (t for t in existing_titles if t not in seen and t not in suffix_set),
        key=lambda t: t.upper(),
    )
    ordered.extend(remaining)
    for title in suffix_tabs:
        if title in existing_set and title not in seen:
            ordered.append(title)
            seen.add(title)
    return ordered


def link_symbol_column(
    rows: Sequence[Sequence[str | int | float]],
    tab_ids: Mapping[str, int],
    *,
    col_idx: int = 0,
) -> list[list[str | int | float]]:
    """Convert symbol cells in ``col_idx`` into ``=HYPERLINK`` formulas to detail tabs.

    Args:
        rows: Full table rows including header row at index 0.
        tab_ids: Mapping of tab title (uppercase symbol) to Google Sheet ``sheetId``.
        col_idx: Zero-based column index containing ticker symbols.

    Returns:
        Copy of rows with matching data-row symbol cells wrapped in ``=HYPERLINK``.
    """
    if not rows:
        return []
    upper_ids = {k.upper(): v for k, v in tab_ids.items()}
    out: list[list[str | int | float]] = [list(rows[0])]
    for row in rows[1:]:
        new_row = list(row)
        if col_idx < len(new_row):
            raw = str(new_row[col_idx]).strip()
            sym = raw.upper()
            if sym and sym in upper_ids:
                new_row[col_idx] = f'=HYPERLINK("#gid={upper_ids[sym]}","{raw}")'
        out.append(new_row)
    return out


class SheetsError(RuntimeError):
    """Raised when Google Sheets authentication or API calls fail."""


class SheetsClient:
    """Minimal Google Sheets API v4 client for updating spreadsheet tabs."""

    def __init__(
        self,
        spreadsheet_id: str,
        access_token: str,
        session: requests.Session | None = None,
    ) -> None:
        """Initialize a client for a single spreadsheet.

        Args:
            spreadsheet_id: Google Spreadsheet ID.
            access_token: Valid OAuth bearer token with Sheets scope.
            session: Optional requests session for HTTP calls.
        """
        self.spreadsheet_id = spreadsheet_id
        self._base_url = f"{SHEETS_API_BASE}/{spreadsheet_id}"
        self._headers = {"Authorization": f"Bearer {access_token}"}
        self._session = session or requests.Session()

    @classmethod
    def from_service_account(
        cls,
        spreadsheet_id: str,
        key_path: Path,
        session: requests.Session | None = None,
    ) -> SheetsClient:
        """Create an authenticated client from a service account JSON key.

        Args:
            spreadsheet_id: Google Spreadsheet ID.
            key_path: Path to the Google service account JSON key file.
            session: Optional requests session for HTTP calls.

        Returns:
            Authenticated ``SheetsClient``.

        Raises:
            SheetsError: If the key file does not exist or cannot authenticate.
        """
        expanded = key_path.expanduser()
        if not expanded.is_file():
            raise SheetsError(f"Google service account key not found: {expanded}")
        try:
            creds = service_account.Credentials.from_service_account_file(
                str(expanded),
                scopes=[SHEETS_SCOPE],
            )
            creds.refresh(Request())
        except Exception as exc:
            raise SheetsError(f"Failed to authenticate with Google: {exc}") from exc
        if not creds.token:
            raise SheetsError("Google authentication did not return an access token.")
        return cls(spreadsheet_id, str(creds.token), session=session)

    def _get_metadata(self) -> dict[str, Any]:
        resp = self._session.get(
            self._base_url,
            headers=self._headers,
            params={
                "fields": (
                    "spreadsheetId,"
                    "sheets(properties(sheetId,title,gridProperties(columnCount)))"
                )
            },
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to read spreadsheet metadata (HTTP {resp.status_code})."
            )
        return dict(resp.json())

    def format_detail_tabs(self, titles: Sequence[str]) -> None:
        """Apply standard 4-column detail-tab layout to newly created tabs.

        Deletes columns E–Z, freezes row 1, adds a top-row filter across A–D,
        and centers the Value (C) and Source (D) columns in a single batch call.

        Args:
            titles: Tab titles to format.
        """
        if not titles:
            return
        meta = self._get_metadata()
        info_by_title = {
            str(s["properties"]["title"]): (
                int(s["properties"]["sheetId"]),
                int(s["properties"].get("gridProperties", {}).get("columnCount", 26)),
            )
            for s in meta.get("sheets", [])
        }
        reqs: list[dict[str, Any]] = []
        for title in titles:
            info = info_by_title.get(title)
            if info is None:
                continue
            sid, col_count = info
            if col_count > 4:
                reqs.append(
                    {
                        "deleteDimension": {
                            "range": {
                                "sheetId": sid,
                                "dimension": "COLUMNS",
                                "startIndex": 4,
                                "endIndex": col_count,
                            }
                        }
                    }
                )
            reqs.extend(
                [
                    {
                        "updateSheetProperties": {
                            "properties": {
                                "sheetId": sid,
                                "gridProperties": {"frozenRowCount": 1},
                            },
                            "fields": "gridProperties.frozenRowCount",
                        }
                    },
                    {
                        "setBasicFilter": {
                            "filter": {
                                "range": {
                                    "sheetId": sid,
                                    "startRowIndex": 0,
                                    "startColumnIndex": 0,
                                    "endColumnIndex": 4,
                                }
                            }
                        }
                    },
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": sid,
                                "startRowIndex": 0,
                                "startColumnIndex": 2,
                                "endColumnIndex": 4,
                            },
                            "cell": {
                                "userEnteredFormat": {"horizontalAlignment": "CENTER"}
                            },
                            "fields": "userEnteredFormat.horizontalAlignment",
                        }
                    },
                ]
            )
        if not reqs:
            return
        resp = self._write_with_retry(
            "POST",
            f"{self._base_url}:batchUpdate",
            json_body={"requests": reqs},
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to format detail tabs (HTTP {resp.status_code})."
            )

    def batch_replace_tab_values(
        self,
        tab_rows: Mapping[str, Sequence[Sequence[str | int | float]]],
        *,
        value_input_option: str = "USER_ENTERED",
    ) -> int:
        """Clear and replace values across multiple tabs in two batch API calls.

        Args:
            tab_rows: Mapping of ``tab_title -> rows``.
            value_input_option: Google Sheets input option (``RAW`` or
                ``USER_ENTERED``).

        Returns:
            Total cells updated across all tabs.

        Raises:
            SheetsError: If batch clear or batch update fails.
        """
        if not tab_rows:
            return 0
        ranges = [f"'{title}'" for title in tab_rows]
        clear_resp = self._write_with_retry(
            "POST",
            f"{self._base_url}/values:batchClear",
            json_body={"ranges": ranges},
        )
        if not clear_resp.ok:
            raise SheetsError(
                f"Failed to batch-clear tabs (HTTP {clear_resp.status_code})."
            )
        data = [
            {"range": f"'{title}'!A1", "values": [list(r) for r in rows]}
            for title, rows in tab_rows.items()
        ]
        write_resp = self._write_with_retry(
            "POST",
            f"{self._base_url}/values:batchUpdate",
            json_body={"valueInputOption": value_input_option, "data": data},
        )
        if not write_resp.ok:
            raise SheetsError(
                f"Failed to batch-write tabs (HTTP {write_resp.status_code})."
            )
        return int(write_resp.json().get("totalUpdatedCells", 0))

    def _tab_is_empty(self, title: str) -> bool:
        encoded = quote(f"'{title}'!A1:Z20", safe="")
        resp = self._session.get(
            f"{self._base_url}/values/{encoded}",
            headers=self._headers,
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to inspect tab '{title}' (HTTP {resp.status_code})."
            )
        return not resp.json().get("values")

    def read_tab_values(
        self,
        title: str,
        *,
        value_render_option: str | None = None,
    ) -> list[list[str]]:
        """Read all values currently stored in a tab.

        Args:
            title: Target tab title.
            value_render_option: Optional Sheets API ``valueRenderOption``
                (e.g. ``"FORMULA"`` or ``"UNFORMATTED_VALUE"``).

        Returns:
            List of string rows (empty list if the tab has no values).

        Raises:
            SheetsError: If the read request fails.
        """
        encoded = quote(f"'{title}'!A1:Z1000", safe="")
        params = (
            {"valueRenderOption": value_render_option} if value_render_option else None
        )
        resp = self._session.get(
            f"{self._base_url}/values/{encoded}",
            headers=self._headers,
            params=params,
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to read tab '{title}' (HTTP {resp.status_code})."
            )
        rows = resp.json().get("values") or []
        return [[str(cell) for cell in row] for row in rows]

    def batch_read_tab_values(
        self,
        titles: Sequence[str],
        *,
        cell_range: str = "A1:Z1000",
    ) -> dict[str, list[list[str]]]:
        """Read multiple tabs in a single ``values:batchGet`` API call.

        Args:
            titles: Tab titles to fetch.
            cell_range: A1 range applied to each tab.

        Returns:
            Mapping of ``tab_title -> rows`` (missing/empty tabs map to ``[]``).

        Raises:
            SheetsError: If the batchGet request fails.
        """
        if not titles:
            return {}
        params = [("ranges", f"'{t}'!{cell_range}") for t in titles]
        resp = self._session.get(
            f"{self._base_url}/values:batchGet",
            headers=self._headers,
            params=params,
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(f"Failed to batch-read tabs (HTTP {resp.status_code}).")
        value_ranges = resp.json().get("valueRanges") or []
        out: dict[str, list[list[str]]] = {}
        for title, vr in zip(titles, value_ranges, strict=False):
            raw_rows = vr.get("values") or []
            out[title] = [[str(cell) for cell in row] for row in raw_rows]
        return out

    def _build_tab_requests(
        self,
        existing: dict[str, int],
        titles: Sequence[str],
        renames: Mapping[str, str],
        reorder: bool,
    ) -> list[dict[str, Any]]:
        requests_payload: list[dict[str, Any]] = []
        for old_title, new_title in renames.items():
            if old_title in existing and new_title not in existing:
                sheet_id = existing.pop(old_title)
                existing[new_title] = sheet_id
                requests_payload.append(
                    {
                        "updateSheetProperties": {
                            "properties": {"sheetId": sheet_id, "title": new_title},
                            "fields": "title",
                        }
                    }
                )

        primary = titles[0]
        if (
            primary not in existing
            and "Sheet1" in existing
            and self._tab_is_empty("Sheet1")
        ):
            sheet_id = existing.pop("Sheet1")
            existing[primary] = sheet_id
            requests_payload.append(
                {
                    "updateSheetProperties": {
                        "properties": {"sheetId": sheet_id, "title": primary},
                        "fields": "title",
                    }
                }
            )

        for title in titles:
            if title not in existing:
                requests_payload.append({"addSheet": {"properties": {"title": title}}})

        if reorder:
            for idx, title in enumerate(titles):
                if title in existing:
                    requests_payload.append(
                        {
                            "updateSheetProperties": {
                                "properties": {
                                    "sheetId": existing[title],
                                    "index": idx,
                                },
                                "fields": "index",
                            }
                        }
                    )
        return requests_payload

    def ensure_tabs(
        self,
        titles: Sequence[str],
        *,
        renames: Mapping[str, str] | None = None,
        reorder: bool = False,
    ) -> None:
        """Ensure tabs exist, optionally renaming and ordering them.

        Args:
            titles: Ordered tab titles that must exist.
            renames: Optional ``{old_title: new_title}`` renames to apply first.
            reorder: When true, reorder existing tabs to match ``titles`` order.

        Raises:
            SheetsError: If metadata retrieval or batch update fails.
        """
        if not titles:
            return
        meta = self._get_metadata()
        existing = {
            str(sheet["properties"]["title"]): int(sheet["properties"]["sheetId"])
            for sheet in meta.get("sheets", [])
        }
        requests_payload = self._build_tab_requests(
            existing, titles, renames or {}, reorder
        )
        if not requests_payload:
            return
        resp = self._session.post(
            f"{self._base_url}:batchUpdate",
            headers=self._headers,
            json={"requests": requests_payload},
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to create/rename tabs (HTTP {resp.status_code})."
            )

    def ensure_account_tabs_from_template(
        self,
        template_title: str,
        titles: Sequence[str],
        *,
        start_index: int = 2,
    ) -> list[str]:
        """Create missing tabs by duplicating ``template_title`` to copy formatting.

        Existing tabs with the same title are left untouched so their custom
        formatting is preserved.

        Args:
            template_title: Name of the template tab (e.g. ``Combined``).
            titles: Ordered account tab titles to ensure exist.
            start_index: Zero-based tab index where new tabs start.

        Returns:
            List of newly created tab titles.

        Raises:
            SheetsError: If the template tab is missing or duplication fails.
        """
        if not titles:
            return []
        meta = self._get_metadata()
        existing = {
            str(sheet["properties"]["title"]): int(sheet["properties"]["sheetId"])
            for sheet in meta.get("sheets", [])
        }
        template_id = existing.get(template_title)
        if template_id is None:
            raise SheetsError(f"Template tab '{template_title}' not found.")

        requests_payload: list[dict[str, Any]] = []
        created: list[str] = []
        for offset, title in enumerate(titles):
            if title in existing:
                continue
            requests_payload.append(
                {
                    "duplicateSheet": {
                        "sourceSheetId": template_id,
                        "insertSheetIndex": start_index + offset,
                        "newSheetName": title,
                    }
                }
            )
            created.append(title)

        if not requests_payload:
            return []
        resp = self._session.post(
            f"{self._base_url}:batchUpdate",
            headers=self._headers,
            json={"requests": requests_payload},
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to duplicate template tab '{template_title}' "
                f"(HTTP {resp.status_code})."
            )
        return created

    def get_tab_ids(self) -> dict[str, int]:
        """Return a mapping of ``tab_title -> sheetId`` for all tabs."""
        meta = self._get_metadata()
        return {
            str(sheet["properties"]["title"]): int(sheet["properties"]["sheetId"])
            for sheet in meta.get("sheets", [])
        }

    def organize_tabs(
        self,
        *,
        account_tabs: Sequence[str] = (),
        prefix_tabs: Sequence[str] = PREFIX_TABS_ORDER,
        config_tabs: Sequence[str] = CONFIG_TABS_ORDER,
        suffix_tabs: Sequence[str] = SUFFIX_TABS_ORDER,
    ) -> list[str]:
        """Reorder workbook tabs into canonical layout with A–Z detail tabs.

        Args:
            account_tabs: Ordered per-account portfolio tab titles.
            prefix_tabs: Leading fixed tabs.
            config_tabs: Shared config/data tabs placed right after account tabs.
            suffix_tabs: Trailing tabs placed at the very end.

        Returns:
            Final ordered list of tab titles.

        Raises:
            SheetsError: If the batch reorder request fails.
        """
        meta = self._get_metadata()
        sheets = meta.get("sheets", [])
        current_titles = [str(s["properties"]["title"]) for s in sheets]
        id_by_title = {
            str(s["properties"]["title"]): int(s["properties"]["sheetId"])
            for s in sheets
        }
        desired = compute_tab_order(
            current_titles,
            prefix_tabs=prefix_tabs,
            account_tabs=account_tabs,
            config_tabs=config_tabs,
            suffix_tabs=suffix_tabs,
        )
        if desired == current_titles:
            return desired

        reqs = [
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": id_by_title[title], "index": idx},
                    "fields": "index",
                }
            }
            for idx, title in enumerate(desired)
        ]
        resp = self._write_with_retry(
            "POST",
            f"{self._base_url}:batchUpdate",
            json_body={"requests": reqs},
        )
        if not resp.ok:
            raise SheetsError(f"Failed to reorder tabs (HTTP {resp.status_code}).")
        return desired

    def link_tab_symbols(
        self,
        title: str,
        tab_ids: Mapping[str, int],
        *,
        col_idx: int = 0,
    ) -> int:
        """Rewrite only the symbol column of ``title`` with ``=HYPERLINK`` formulas.

        Leaves header row and all other columns completely untouched.

        Args:
            title: Target tab title (e.g. ``Terms``, ``Universe``, ``BDC Overrides``).
            tab_ids: Mapping of tab title to ``sheetId``.
            col_idx: Zero-based symbol column index (default ``0`` = column A).

        Returns:
            Number of symbol cells written.
        """
        if title not in tab_ids:
            return 0
        rows = self.read_tab_values(title)
        if len(rows) < 2:
            return 0
        linked = link_symbol_column(rows, tab_ids, col_idx=col_idx)
        col_letter = chr(ord("A") + col_idx)
        col_values = [
            [row[col_idx] if col_idx < len(row) else ""] for row in linked[1:]
        ]
        cell_range = quote(
            f"'{title}'!{col_letter}2:{col_letter}{len(linked)}", safe=""
        )
        resp = self._write_with_retry(
            "PUT",
            f"{self._base_url}/values/{cell_range}",
            params={"valueInputOption": "USER_ENTERED"},
            json_body={"majorDimension": "ROWS", "values": col_values},
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to link symbols on '{title}' (HTTP {resp.status_code})."
            )
        return int(resp.json().get("updatedCells", 0))

    def _build_recommended_row(
        self,
        row_idx: int,
        symbol: str,
        target_pct: float,
        *,
        account_label: str,
        sec_type: str = "",
        tab_id: int | None = None,
    ) -> list[str | int | float]:
        from findata.holdings import (
            RECOMMENDED_ACCOUNT_LABEL,
            build_buy_sell_formula,
            format_security_type,
        )

        sym_cell: str = (
            f'=HYPERLINK("#gid={tab_id}","{symbol}")' if tab_id is not None else symbol
        )
        acct_name_cell = (
            f'=IFERROR(INDEX(Accounts!$C$2:$C,MATCH(B{row_idx},Accounts!$A$2:$A,0)),"")'
            if account_label
            else RECOMMENDED_ACCOUNT_LABEL
        )
        return [
            acct_name_cell,
            account_label,
            sym_cell,
            format_security_type(symbol, sec_type),
            0,
            f'=IFERROR(GOOGLEFINANCE(C{row_idx},"price"),"")',
            f"=IF(AND(ISNUMBER(E{row_idx}),ISNUMBER(F{row_idx})),"
            f'E{row_idx}*F{row_idx},"")',
            "",
            "",
            "",
            "",
            "",
            "",
            f"=IF(AND(ISNUMBER(F{row_idx}),ISNUMBER(M{row_idx}),M{row_idx}>0),"
            f'(F{row_idx}-M{row_idx})/M{row_idx},"")',
            f"=IFERROR(SUMIF(Combined!$C$2:$C,C{row_idx},Combined!$G$2:$G)"
            "/SUM(Combined!$G$2:$G),0)",
            round(target_pct, 2),
            build_buy_sell_formula(row_idx),
        ]

    def _write_target_column_only(
        self,
        combined_tab: str,
        rows: Sequence[Sequence[str]],
        sym_idx: int,
        target_idx: int,
        upper_targets: Mapping[str, float],
    ) -> int:
        col_letter = chr(ord("A") + target_idx)
        col_values: list[list[float | str]] = []
        matched = 0
        for row in rows[1:]:
            sym = row[sym_idx].strip().upper() if sym_idx < len(row) else ""
            if sym in upper_targets:
                col_values.append([upper_targets[sym]])
                matched += 1
            else:
                existing = row[target_idx].strip() if target_idx < len(row) else ""
                col_values.append([existing])
        if matched == 0:
            return 0
        cell_range = quote(
            f"'{combined_tab}'!{col_letter}2:{col_letter}{len(rows)}", safe=""
        )
        resp = self._write_with_retry(
            "PUT",
            f"{self._base_url}/values/{cell_range}",
            params={"valueInputOption": "USER_ENTERED"},
            json_body={"majorDimension": "ROWS", "values": col_values},
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to update Target Percent on '{combined_tab}' "
                f"(HTTP {resp.status_code})."
            )
        return matched

    def _load_account_directory(
        self,
        accounts_tab: str = "Accounts",
    ) -> tuple[dict[str, str], list[str]]:
        acct_rows = self.read_tab_values(accounts_tab)
        if not acct_rows:
            return {}, []
        header = [c.strip() for c in acct_rows[0]]
        if "Account" not in header:
            return {}, []
        acct_idx = header.index("Account")
        name_idx = header.index("Name") if "Name" in header else -1
        names: dict[str, str] = {}
        labels: list[str] = []
        for row in acct_rows[1:]:
            label = row[acct_idx].strip() if acct_idx < len(row) else ""
            if not label:
                continue
            if label not in labels:
                labels.append(label)
            if 0 <= name_idx < len(row) and row[name_idx].strip():
                names[label] = row[name_idx].strip()
        return names, sorted(labels)

    def _scan_combined_rows(
        self,
        rows: Sequence[Sequence[str]],
        acct_name_idx: int,
        acct_num_idx: int,
        sym_idx: int,
        qty_idx: int,
    ) -> tuple[set[str], dict[str, list[tuple[int, str, bool]]]]:
        from findata.holdings import (
            CASH_SYMBOL,
            RECOMMENDED_ACCOUNT_LABEL,
            _parse_sheet_number,
        )

        held_syms: set[str] = set()
        existing_rec_rows: dict[str, list[tuple[int, str, bool]]] = {}
        for i, row in enumerate(rows[1:], start=1):
            acct_name = row[acct_name_idx].strip() if acct_name_idx < len(row) else ""
            acct_num = row[acct_num_idx].strip() if 0 <= acct_num_idx < len(row) else ""
            sym = row[sym_idx].strip().upper() if sym_idx < len(row) else ""
            qty = _parse_sheet_number(row[qty_idx]) if 0 <= qty_idx < len(row) else None
            if not sym or sym == CASH_SYMBOL:
                continue
            is_legacy = acct_name == RECOMMENDED_ACCOUNT_LABEL
            if is_legacy or (qty is not None and qty == 0):
                existing_rec_rows.setdefault(sym, []).append((i, acct_num, is_legacy))
            else:
                held_syms.add(sym)
        return held_syms, existing_rec_rows

    def _classify_combined_recommendations(
        self,
        rows: Sequence[Sequence[str]],
        acct_name_idx: int,
        acct_num_idx: int,
        sym_idx: int,
        qty_idx: int,
        upper_targets: Mapping[str, float],
        *,
        requested_accounts: Mapping[str, list[str]],
        account_names: Mapping[str, str],
        valid_labels: Sequence[str],
    ) -> tuple[set[int], list[tuple[str, str]]]:
        from findata.holdings import normalize_recommended_accounts

        held_syms, existing_rec_rows = self._scan_combined_rows(
            rows, acct_name_idx, acct_num_idx, sym_idx, qty_idx
        )
        active_unheld = sorted(
            sym
            for sym, pct in upper_targets.items()
            if pct > 0 and sym not in held_syms and sym != "SGOV"
        )
        active_set = set(active_unheld)
        rec_indices_to_drop = {
            idx
            for sym, row_infos in existing_rec_rows.items()
            if sym not in active_set
            for idx, _, _ in row_infos
        }
        new_rec_entries: list[tuple[str, str]] = []
        for sym in active_unheld:
            row_infos = existing_rec_rows.get(sym, [])
            existing_labels = [
                lbl for _, lbl, is_leg in row_infos if not is_leg and lbl
            ]
            has_legacy = any(is_leg or not lbl for _, lbl, is_leg in row_infos)
            source_accts = requested_accounts.get(sym) or existing_labels or None
            desired_labels = normalize_recommended_accounts(
                sym,
                source_accts,
                account_names=account_names,
                valid_labels=valid_labels,
            )
            if not has_legacy and existing_labels == desired_labels and row_infos:
                continue
            rec_indices_to_drop.update(idx for idx, _, _ in row_infos)
            new_rec_entries.extend((sym, lbl) for lbl in (desired_labels or [""]))
        return rec_indices_to_drop, new_rec_entries

    def _resolve_account_directory(
        self,
        rows: Sequence[Sequence[str]],
        acct_num_idx: int,
        account_names: Mapping[str, str] | None,
        valid_account_labels: Sequence[str] | None,
    ) -> tuple[dict[str, str], list[str]]:
        if account_names is not None and valid_account_labels is not None:
            return dict(account_names), list(valid_account_labels)
        resolved_names, resolved_labels = self._load_account_directory()
        if not resolved_labels and acct_num_idx >= 0:
            resolved_labels = sorted(
                {
                    row[acct_num_idx].strip()
                    for row in rows[1:]
                    if acct_num_idx < len(row) and row[acct_num_idx].strip()
                }
            )
        return resolved_names, resolved_labels

    def update_target_percents(
        self,
        targets_by_symbol: Mapping[str, float],
        *,
        combined_tab: str = "Combined",
        symbol_types: Mapping[str, str] | None = None,
        symbol_tab_ids: Mapping[str, int] | None = None,
        recommended_accounts: Mapping[str, str | Sequence[str]] | None = None,
        account_names: Mapping[str, str] | None = None,
        valid_account_labels: Sequence[str] | None = None,
    ) -> int:
        """Update ``Target Percent`` cells and sync unheld recommended buys on Combined.

        Updates ``Target Percent`` for held positions, removes stale
        zero-quantity recommended rows whose target is now ``0%`` or absent, and
        syncs unheld recommended rows (``Quantity = 0``, actual ``Account Name``
        / ``Account Num``, live ``Price`` / ``Portfolio %`` / ``Buy / Sell``
        formulas) for unheld symbols with ``Target % > 0``.

        Args:
            targets_by_symbol: Mapping of uppercase ticker to decimal target
                weight (e.g. ``{"BXSL": 0.04, "SGOV": 0.72, "TSLX": 0.05}``).
            combined_tab: Name of the combined holdings tab.
            symbol_types: Optional mapping of uppercase symbol to ``Type`` label.
            symbol_tab_ids: Optional mapping of uppercase symbol to detail tab
                ``sheetId`` for clickable ``=HYPERLINK`` cells.
            recommended_accounts: Optional mapping of uppercase symbol to
                target account name/label (or sequence of them for dry-powder
                symbols).
            account_names: Optional ``Account Num -> Name`` mapping. Loaded from
                the ``Accounts`` tab when omitted and needed.
            valid_account_labels: Optional ordered list of valid ``Account Num``
                labels.

        Returns:
            Number of rows updated or added with recommended target weights.
        """
        from findata.holdings import CASH_SYMBOL

        if not targets_by_symbol:
            return 0
        rows = self.read_tab_values(combined_tab)
        if len(rows) < 2:
            return 0
        norm_hdr = [" ".join(c.split()) for c in rows[0]]
        if "Symbol" not in norm_hdr or "Target Percent" not in norm_hdr:
            return 0
        acct_name_idx = (
            norm_hdr.index("Account Name") if "Account Name" in norm_hdr else 0
        )
        acct_num_idx = (
            norm_hdr.index("Account Num") if "Account Num" in norm_hdr else -1
        )
        sym_idx = norm_hdr.index("Symbol")
        qty_idx = norm_hdr.index("Quantity") if "Quantity" in norm_hdr else -1
        target_idx = norm_hdr.index("Target Percent")

        upper_targets = {
            k.upper(): round(v, 2)
            for k, v in targets_by_symbol.items()
            if k.upper() != CASH_SYMBOL
        }
        req_accounts = {
            sym.upper(): [val] if isinstance(val, str) else list(val)
            for sym, val in (recommended_accounts or {}).items()
        }
        resolved_names, resolved_labels = self._resolve_account_directory(
            rows, acct_num_idx, account_names, valid_account_labels
        )
        rec_indices_to_drop, new_rec_entries = self._classify_combined_recommendations(
            rows,
            acct_name_idx,
            acct_num_idx,
            sym_idx,
            qty_idx,
            upper_targets,
            requested_accounts=req_accounts,
            account_names=resolved_names,
            valid_labels=resolved_labels,
        )
        if not rec_indices_to_drop and not new_rec_entries:
            return self._write_target_column_only(
                combined_tab, rows, sym_idx, target_idx, upper_targets
            )

        # Structural change: preserve held formulas while syncing recommendations.
        types_upper = {k.upper(): v for k, v in (symbol_types or {}).items()}
        tab_ids_upper = {k.upper(): v for k, v in (symbol_tab_ids or {}).items()}
        formula_rows = self.read_tab_values(combined_tab, value_render_option="FORMULA")
        width = max(len(rows[0]), target_idx + 1)
        out_rows: list[list[str | int | float]] = [list(formula_rows[0])]
        matched = 0
        for i, disp_row in enumerate(rows[1:], start=1):
            if i in rec_indices_to_drop:
                continue
            f_row: list[str | int | float] = list(
                formula_rows[i] if i < len(formula_rows) else disp_row
            )
            while len(f_row) < width:
                f_row.append("")
            sym = disp_row[sym_idx].strip().upper() if sym_idx < len(disp_row) else ""
            if sym in upper_targets:
                f_row[target_idx] = upper_targets[sym]
                matched += 1
            out_rows.append(f_row)

        for sym, acct_label in new_rec_entries:
            out_rows.append(
                self._build_recommended_row(
                    len(out_rows) + 1,
                    sym,
                    upper_targets[sym],
                    account_label=acct_label,
                    sec_type=types_upper.get(sym, ""),
                    tab_id=tab_ids_upper.get(sym),
                )
            )
            matched += 1

        self.replace_tab_values(
            combined_tab, out_rows, value_input_option="USER_ENTERED"
        )
        self.format_allocation_columns(combined_tab, 14)
        return matched

    def format_allocation_columns(
        self,
        title: str,
        portfolio_pct_col: int = 14,
    ) -> None:
        """Format Portfolio Percent (0.0%), Target Percent (0%), and Buy/Sell (+#/-#).

        Touches only ``userEnteredFormat.numberFormat`` on rows 2+ for the three
        allocation columns so headers, colors, borders, and A–N stay intact.

        Args:
            title: Target tab title.
            portfolio_pct_col: Zero-based column index of ``Portfolio Percent``.
        """
        sheet_id = self.get_tab_ids().get(title)
        if sheet_id is None:
            return
        specs = (
            (portfolio_pct_col, "PERCENT", "0.0%"),
            (portfolio_pct_col + 1, "PERCENT", "0%"),
            (portfolio_pct_col + 2, "NUMBER", "+#,##0;-#,##0;0"),
        )
        requests_payload = [
            {
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 1,
                        "startColumnIndex": col_idx,
                        "endColumnIndex": col_idx + 1,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "numberFormat": {"type": fmt_type, "pattern": pattern}
                        }
                    },
                    "fields": "userEnteredFormat.numberFormat",
                }
            }
            for col_idx, fmt_type, pattern in specs
        ]
        resp = self._write_with_retry(
            "POST",
            f"{self._base_url}:batchUpdate",
            json_body={"requests": requests_payload},
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to format allocation columns on '{title}' "
                f"(HTTP {resp.status_code})."
            )

    def format_currency_column(self, title: str, col_idx: int) -> None:
        """Apply ``$#,##0.00`` currency format to rows 2+ of a single column.

        Args:
            title: Target tab title.
            col_idx: Zero-based column index to format.
        """
        sheet_id = self.get_tab_ids().get(title)
        if sheet_id is None:
            return
        resp = self._write_with_retry(
            "POST",
            f"{self._base_url}:batchUpdate",
            json_body={
                "requests": [
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": sheet_id,
                                "startRowIndex": 1,
                                "startColumnIndex": col_idx,
                                "endColumnIndex": col_idx + 1,
                            },
                            "cell": {
                                "userEnteredFormat": {
                                    "numberFormat": {
                                        "type": "CURRENCY",
                                        "pattern": "$#,##0.00",
                                    }
                                }
                            },
                            "fields": "userEnteredFormat.numberFormat",
                        }
                    }
                ]
            },
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to format currency column on '{title}' "
                f"(HTTP {resp.status_code})."
            )

    def _build_summary_format_requests(
        self,
        sheet_id: int,
        col_count: int,
        row_count: int,
        *,
        full_layout: bool,
    ) -> list[dict[str, Any]]:
        currency_fmt = {"numberFormat": {"type": "CURRENCY", "pattern": "$#,##0.00"}}
        reqs: list[dict[str, Any]] = [
            {
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 1,
                        "endRowIndex": 3,
                        "startColumnIndex": 1,
                        "endColumnIndex": 2,
                    },
                    "cell": {"userEnteredFormat": currency_fmt},
                    "fields": "userEnteredFormat.numberFormat",
                }
            },
            {
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 3,
                        "endRowIndex": 4,
                        "startColumnIndex": 1,
                        "endColumnIndex": 2,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "numberFormat": {"type": "PERCENT", "pattern": "0.00%"}
                        }
                    },
                    "fields": "userEnteredFormat.numberFormat",
                }
            },
        ]
        if row_count >= 5:
            reqs.append(
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": 4,
                            "endRowIndex": 5,
                            "startColumnIndex": 1,
                            "endColumnIndex": 2,
                        },
                        "cell": {"userEnteredFormat": currency_fmt},
                        "fields": "userEnteredFormat.numberFormat",
                    }
                }
            )
        if not full_layout:
            return reqs
        if col_count > 3:
            reqs.append(
                {
                    "deleteDimension": {
                        "range": {
                            "sheetId": sheet_id,
                            "dimension": "COLUMNS",
                            "startIndex": 3,
                            "endIndex": col_count,
                        }
                    }
                }
            )
        reqs.extend(
            [
                {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": sheet_id,
                            "gridProperties": {"frozenRowCount": 1},
                        },
                        "fields": "gridProperties.frozenRowCount",
                    }
                },
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": 0,
                            "endRowIndex": 1,
                            "startColumnIndex": 0,
                            "endColumnIndex": 3,
                        },
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"bold": True},
                                "backgroundColor": {
                                    "red": 0.933,
                                    "green": 0.953,
                                    "blue": 0.973,
                                },
                            }
                        },
                        "fields": (
                            "userEnteredFormat.textFormat.bold,"
                            "userEnteredFormat.backgroundColor"
                        ),
                    }
                },
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": 0,
                            "startColumnIndex": 1,
                            "endColumnIndex": 2,
                        },
                        "cell": {"userEnteredFormat": {"horizontalAlignment": "RIGHT"}},
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                },
                *[
                    {
                        "updateDimensionProperties": {
                            "range": {
                                "sheetId": sheet_id,
                                "dimension": "COLUMNS",
                                "startIndex": col_idx,
                                "endIndex": col_idx + 1,
                            },
                            "properties": {"pixelSize": width},
                            "fields": "pixelSize",
                        }
                    }
                    for col_idx, width in ((0, 260), (1, 150), (2, 460))
                ],
            ]
        )
        return reqs

    def update_summary_tab(
        self,
        title: str,
        rows: Sequence[Sequence[str | int | float]],
        *,
        format_sheet: bool = False,
    ) -> int:
        """Write core portfolio summary metrics to rows ``1..N`` without clearing below.

        Always ensures currency/percent number formats on ``B2:B4``. When
        ``format_sheet`` is true (typically when the tab is newly created), also
        applies initial layout formatting (freeze row 1, bold header, delete
        extra columns D–Z, and column widths).

        Args:
            title: Target summary tab title.
            rows: Header row plus core metric rows (3 columns: Metric, Value, Notes).
            format_sheet: Whether to apply initial sheet-wide layout formatting.

        Returns:
            Number of cells updated as reported by the Sheets API.

        Raises:
            SheetsError: If writing or formatting fails.
        """
        if not rows:
            return 0
        cell_range = quote(f"'{title}'!A1:C{len(rows)}", safe="")
        write_resp = self._write_with_retry(
            "PUT",
            f"{self._base_url}/values/{cell_range}",
            params={"valueInputOption": "USER_ENTERED"},
            json_body={"majorDimension": "ROWS", "values": [list(r) for r in rows]},
        )
        if not write_resp.ok:
            raise SheetsError(
                f"Failed to write summary tab '{title}' "
                f"(HTTP {write_resp.status_code})."
            )
        updated = int(write_resp.json().get("updatedCells", 0))

        meta = self._get_metadata()
        sheet_info = next(
            (
                (
                    int(s["properties"]["sheetId"]),
                    int(
                        s["properties"].get("gridProperties", {}).get("columnCount", 26)
                    ),
                )
                for s in meta.get("sheets", [])
                if str(s["properties"]["title"]) == title
            ),
            None,
        )
        if sheet_info is not None:
            sid, col_count = sheet_info
            reqs = self._build_summary_format_requests(
                sid, col_count, len(rows), full_layout=format_sheet
            )
            fmt_resp = self._write_with_retry(
                "POST",
                f"{self._base_url}:batchUpdate",
                json_body={"requests": reqs},
            )
            if not fmt_resp.ok:
                raise SheetsError(
                    f"Failed to format summary tab '{title}' "
                    f"(HTTP {fmt_resp.status_code})."
                )
        return updated

    def hide_column(self, title: str, column_index: int) -> None:
        """Hide a single zero-indexed column without altering cell formatting.

        Args:
            title: Target tab title.
            column_index: Zero-based column index (e.g. ``1`` for column B).

        Raises:
            SheetsError: If metadata lookup or update fails.
        """
        meta = self._get_metadata()
        sheet_id: int | None = None
        for sheet in meta.get("sheets", []):
            props = sheet.get("properties", {})
            if str(props.get("title")) == title:
                sheet_id = int(props["sheetId"])
                break
        if sheet_id is None:
            raise SheetsError(f"Tab '{title}' not found.")

        resp = self._session.post(
            f"{self._base_url}:batchUpdate",
            headers=self._headers,
            json={
                "requests": [
                    {
                        "updateDimensionProperties": {
                            "range": {
                                "sheetId": sheet_id,
                                "dimension": "COLUMNS",
                                "startIndex": column_index,
                                "endIndex": column_index + 1,
                            },
                            "properties": {"hiddenByUser": True},
                            "fields": "hiddenByUser",
                        }
                    }
                ]
            },
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to hide column {column_index} on '{title}' "
                f"(HTTP {resp.status_code})."
            )

    def _write_with_retry(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        max_attempts: int = 5,
    ) -> requests.Response:
        for attempt in range(1, max_attempts + 1):
            if method == "POST":
                resp = self._session.post(
                    url,
                    headers=self._headers,
                    params=params,
                    json=json_body,
                    timeout=30,
                )
            else:
                resp = self._session.put(
                    url,
                    headers=self._headers,
                    params=params,
                    json=json_body,
                    timeout=30,
                )
            if resp.ok:
                return resp
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_attempts:
                time.sleep(min(2**attempt, 16))
                continue
            return resp
        return resp  # pragma: no cover

    def replace_tab_values(
        self,
        title: str,
        rows: Sequence[Sequence[str | int | float]],
        *,
        value_input_option: str = "RAW",
    ) -> int:
        """Clear a tab and write fresh rows.

        Args:
            title: Target tab title.
            rows: Two-dimensional row values including header row.
            value_input_option: Google Sheets input option (``RAW`` or
                ``USER_ENTERED``).

        Returns:
            Number of cells updated as reported by the Sheets API.

        Raises:
            SheetsError: If clearing or writing fails.
        """
        clear_range = quote(f"'{title}'", safe="")
        clear_resp = self._write_with_retry(
            "POST",
            f"{self._base_url}/values/{clear_range}:clear",
        )
        if not clear_resp.ok:
            raise SheetsError(
                f"Failed to clear tab '{title}' (HTTP {clear_resp.status_code})."
            )

        write_range = quote(f"'{title}'!A1", safe="")
        write_resp = self._write_with_retry(
            "PUT",
            f"{self._base_url}/values/{write_range}",
            params={"valueInputOption": value_input_option},
            json_body={"majorDimension": "ROWS", "values": [list(r) for r in rows]},
        )
        if not write_resp.ok:
            raise SheetsError(
                f"Failed to write tab '{title}' (HTTP {write_resp.status_code})."
            )
        return int(write_resp.json().get("updatedCells", 0))
