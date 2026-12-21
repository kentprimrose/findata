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
            params={"fields": "spreadsheetId,sheets(properties(sheetId,title))"},
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to read spreadsheet metadata (HTTP {resp.status_code})."
            )
        return dict(resp.json())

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

    def read_tab_values(self, title: str) -> list[list[str]]:
        """Read all values currently stored in a tab.

        Args:
            title: Target tab title.

        Returns:
            List of string rows (empty list if the tab has no values).

        Raises:
            SheetsError: If the read request fails.
        """
        encoded = quote(f"'{title}'!A1:Z1000", safe="")
        resp = self._session.get(
            f"{self._base_url}/values/{encoded}",
            headers=self._headers,
            timeout=30,
        )
        if not resp.ok:
            raise SheetsError(
                f"Failed to read tab '{title}' (HTTP {resp.status_code})."
            )
        rows = resp.json().get("values") or []
        return [[str(cell) for cell in row] for row in rows]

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
