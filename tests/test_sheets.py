"""Tests for Google Sheets tab management and value replacement."""

from __future__ import annotations

from typing import Any, cast

import requests

from findata.sheets import SheetsClient, compute_tab_order, link_symbol_column


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload

    def json(self) -> Any:
        return self._payload


class _FakeSession:
    def __init__(
        self,
        get_responses: list[_FakeResponse],
        post_responses: list[_FakeResponse],
        put_responses: list[_FakeResponse] | None = None,
    ) -> None:
        self._gets = list(get_responses)
        self._posts = list(post_responses)
        self._puts = list(put_responses or [])
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("GET", url, kwargs))
        return self._gets.pop(0)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("POST", url, kwargs))
        return self._posts.pop(0)

    def put(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("PUT", url, kwargs))
        return self._puts.pop(0)


def test_ensure_tabs_renames_holdings_and_reorders() -> None:
    """Holdings is renamed to Combined and Accounts is moved to index 0."""
    session = _FakeSession(
        get_responses=[
            _FakeResponse(
                200,
                {
                    "sheets": [
                        {"properties": {"sheetId": 10, "title": "Holdings"}},
                        {"properties": {"sheetId": 20, "title": "Accounts"}},
                    ]
                },
            ),
        ],
        post_responses=[_FakeResponse(200, {})],
    )
    client = SheetsClient("sheet-id", "token", session=cast(requests.Session, session))
    client.ensure_tabs(
        ("Accounts", "Combined"),
        renames={"Holdings": "Combined"},
        reorder=True,
    )

    method, url, kwargs = session.calls[-1]
    assert method == "POST"
    assert url.endswith(":batchUpdate")
    assert kwargs["json"]["requests"] == [
        {
            "updateSheetProperties": {
                "properties": {"sheetId": 10, "title": "Combined"},
                "fields": "title",
            }
        },
        {
            "updateSheetProperties": {
                "properties": {"sheetId": 20, "index": 0},
                "fields": "index",
            }
        },
        {
            "updateSheetProperties": {
                "properties": {"sheetId": 10, "index": 1},
                "fields": "index",
            }
        },
    ]


def test_replace_tab_values_supports_user_entered_formulas() -> None:
    """Tab contents are cleared before writing with the requested input option."""
    session = _FakeSession(
        get_responses=[],
        post_responses=[_FakeResponse(200, {"clearedRange": "Combined"})],
        put_responses=[_FakeResponse(200, {"updatedCells": 2})],
    )
    client = SheetsClient("sheet-id", "token", session=cast(requests.Session, session))
    updated = client.replace_tab_values(
        "Combined",
        [["Symbol", "Price"], ["SPY", '=GOOGLEFINANCE(A2,"price")']],
        value_input_option="USER_ENTERED",
    )

    assert updated == 2
    assert session.calls[0][0] == "POST"
    assert session.calls[0][1].endswith(":clear")
    assert session.calls[1][0] == "PUT"
    assert session.calls[1][2]["params"] == {"valueInputOption": "USER_ENTERED"}


def test_hide_column_sets_hidden_by_user() -> None:
    """hide_column hides only the requested zero-based column."""
    session = _FakeSession(
        get_responses=[
            _FakeResponse(
                200,
                {"sheets": [{"properties": {"sheetId": 10, "title": "Combined"}}]},
            )
        ],
        post_responses=[_FakeResponse(200, {})],
    )
    client = SheetsClient("sheet-id", "token", session=cast(requests.Session, session))
    client.hide_column("Combined", 1)

    method, url, kwargs = session.calls[-1]
    assert method == "POST"
    assert url.endswith(":batchUpdate")
    assert kwargs["json"]["requests"] == [
        {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": 10,
                    "dimension": "COLUMNS",
                    "startIndex": 1,
                    "endIndex": 2,
                },
                "properties": {"hiddenByUser": True},
                "fields": "hiddenByUser",
            }
        }
    ]


def test_compute_tab_order_places_config_tabs_and_sorts_detail_tabs() -> None:
    """Prefix -> Account tabs -> Economic/Universe/Terms/BDC Overrides -> A-Z detail."""
    existing = [
        "XFLT",
        "Accounts",
        "Terms",
        "ADAMG",
        "Candidates",
        "Trad IRA Lisa",
        "BDC Overrides",
        "Combined",
        "Roth IRA Kent",
        "Universe",
        "Economic Data",
        "BBN",
    ]
    ordered = compute_tab_order(
        existing,
        account_tabs=["Roth IRA Kent", "Trad IRA Lisa"],
    )
    assert ordered == [
        "Candidates",
        "Combined",
        "Roth IRA Kent",
        "Trad IRA Lisa",
        "Economic Data",
        "Universe",
        "Terms",
        "BDC Overrides",
        "ADAMG",
        "BBN",
        "XFLT",
        "Accounts",
    ]


def test_link_symbol_column_wraps_matching_symbols_in_hyperlinks() -> None:
    """Data-row symbols with detail tabs become HYPERLINK formulas; header stays."""
    rows = [
        ["Symbol", "Par", "Coupon %"],
        ["ADAMG", "25.0", "9.125"],
        ["UNKNOWN", "25.0", "7.0"],
    ]
    linked = link_symbol_column(rows, {"ADAMG": 1121578016})
    assert linked[0] == ["Symbol", "Par", "Coupon %"]
    assert linked[1][0] == '=HYPERLINK("#gid=1121578016","ADAMG")'
    assert linked[1][1:] == ["25.0", "9.125"]
    assert linked[2][0] == "UNKNOWN"


def test_ensure_account_tabs_from_template_duplicates_missing_only() -> None:
    """Missing account tabs are duplicated from Combined; existing ones stay."""
    session = _FakeSession(
        get_responses=[
            _FakeResponse(
                200,
                {
                    "sheets": [
                        {"properties": {"sheetId": 1, "title": "Accounts"}},
                        {"properties": {"sheetId": 2, "title": "Combined"}},
                        {"properties": {"sheetId": 3, "title": "Roth IRA Kent"}},
                    ]
                },
            )
        ],
        post_responses=[_FakeResponse(200, {})],
    )
    client = SheetsClient("sheet-id", "token", session=cast(requests.Session, session))
    created = client.ensure_account_tabs_from_template(
        "Combined",
        ["Roth IRA Kent", "Savings Joint"],
        start_index=2,
    )

    assert created == ["Savings Joint"]
    method, url, kwargs = session.calls[-1]
    assert method == "POST"
    assert url.endswith(":batchUpdate")
    assert kwargs["json"]["requests"] == [
        {
            "duplicateSheet": {
                "sourceSheetId": 2,
                "insertSheetIndex": 3,
                "newSheetName": "Savings Joint",
            }
        }
    ]
