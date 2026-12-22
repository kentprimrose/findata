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
    """Summary -> Combined -> Candidates -> Accounts -> Config -> A-Z -> Accounts."""
    existing = [
        "XFLT",
        "Accounts",
        "Terms",
        "ADAMG",
        "Candidates",
        "Trad IRA Lisa",
        "BDC Overrides",
        "Combined",
        "Summary",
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
        "Summary",
        "Combined",
        "Candidates",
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


def test_update_summary_tab_writes_range_and_formats_new_sheet() -> None:
    """Summary writes A1:C4 without clearing rows 5+ and formats when new."""
    session = _FakeSession(
        get_responses=[
            _FakeResponse(
                200,
                {
                    "sheets": [
                        {
                            "properties": {
                                "sheetId": 99,
                                "title": "Summary",
                                "gridProperties": {"columnCount": 26},
                            }
                        }
                    ]
                },
            )
        ],
        post_responses=[_FakeResponse(200, {})],
        put_responses=[_FakeResponse(200, {"updatedCells": 12})],
    )
    client = SheetsClient("sheet-id", "token", session=cast(requests.Session, session))
    rows = [
        ["Metric", "Value", "Notes"],
        ["Total Portfolio Value", "=SUM(Combined!$G$2:$G)", "Total MV + Cash"],
        [
            "Projected Annual Income",
            "=SUMPRODUCT(Combined!$G$2:$G,Combined!$L$2:$L)",
            "",
        ],
        ["Current Effective Rate-of-Return", "=IF(B2>0,B3/B2,0)", "Yield"],
        ["Combined Cash Balance", "=SUM(Accounts!$D$2:$D)", "Cash"],
    ]
    updated = client.update_summary_tab("Summary", rows, format_sheet=True)
    assert updated == 12
    # Must use PUT to A1:C5 (no :clear call so user rows below stay intact).
    assert session.calls[0][0] == "PUT"
    assert "A1%3AC5" in session.calls[0][1]
    assert session.calls[0][2]["params"] == {"valueInputOption": "USER_ENTERED"}
    # batchUpdate includes number formats, column trim D-Z, freeze row 1, and widths.
    method, url, kwargs = session.calls[-1]
    assert method == "POST"
    assert url.endswith(":batchUpdate")
    req_keys = [next(iter(r)) for r in kwargs["json"]["requests"]]
    assert "deleteDimension" in req_keys
    assert "updateSheetProperties" in req_keys
    assert "repeatCell" in req_keys
    assert "updateDimensionProperties" in req_keys


def test_update_target_percents_appends_unheld_recommended_buys_and_prunes_stale() -> (
    None
):
    """Unheld Target % > 0 appends Recommended row; 0% Recommended row is pruned."""
    hdr = [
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
    disp_rows = [
        hdr,
        [
            "Roth IRA Kent",
            "****1820",
            "BXSL",
            "BDC",
            "100",
            "$22",
            "$2200",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "100%",
            "4%",
            "0",
        ],
        [
            "Recommended",
            "",
            "OLD",
            "BDC",
            "0",
            "$10",
            "$0",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "0%",
            "3%",
            "+10",
        ],
    ]
    formula_rows = [
        hdr,
        [
            "=INDEX(...)",
            "****1820",
            '=HYPERLINK("#gid=1","BXSL")',
            "BDC",
            "100",
            '=GOOGLEFINANCE(C2,"price")',
            "=E2*F2",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "=O2",
            "0.04",
            "=Q2",
        ],
        [
            "Recommended",
            "",
            "OLD",
            "BDC",
            "0",
            '=GOOGLEFINANCE(C3,"price")',
            "=E3*F3",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "=O3",
            "0.03",
            "=Q3",
        ],
    ]
    acct_rows = [
        ["Account", "Account Type", "Name", "Cash Balance"],
        ["****1820", "MARGIN", "Roth IRA Kent", "0"],
        ["****9999", "MARGIN", "Trad IRA", "0"],
    ]
    session = _FakeSession(
        get_responses=[
            _FakeResponse(200, {"values": disp_rows}),
            _FakeResponse(200, {"values": acct_rows}),
            _FakeResponse(200, {"values": formula_rows}),
            _FakeResponse(
                200,
                {"sheets": [{"properties": {"sheetId": 10, "title": "Combined"}}]},
            ),
        ],
        post_responses=[
            _FakeResponse(200, {"clearedRange": "Combined"}),
            _FakeResponse(200, {}),
        ],
        put_responses=[_FakeResponse(200, {"updatedCells": 68})],
    )
    client = SheetsClient("sheet-id", "token", session=cast(requests.Session, session))
    updated = client.update_target_percents(
        {"BXSL": 0.06, "TSLX": 0.05, "JAAA": 0.10, "OLD": 0.0},
        symbol_types={"TSLX": "BDC", "JAAA": "ETF"},
        symbol_tab_ids={"TSLX": 777, "JAAA": 888},
        recommended_accounts={
            "TSLX": ["Trad IRA", "Roth IRA Kent"],
            "JAAA": ["Roth IRA Kent", "Trad IRA"],
        },
    )
    assert updated == 4
    # Header + held BXSL + 2 JAAA Dry Powder rows + 1 TSLX row (OLD dropped).
    put_call = [c for c in session.calls if c[0] == "PUT"][0]
    written = put_call[2]["json"]["values"]
    assert len(written) == 5
    assert written[1][2] == '=HYPERLINK("#gid=1","BXSL")'
    assert written[1][15] == 0.06
    assert "INDEX(Accounts!$C$2:$C" in str(written[2][0])
    assert written[2][1] == "****1820"
    assert written[2][2] == '=HYPERLINK("#gid=888","JAAA")'
    assert written[2][15] == 0.10
    assert "INDEX(Accounts!$C$2:$C" in str(written[3][0])
    assert written[3][1] == "****9999"
    assert written[3][2] == '=HYPERLINK("#gid=888","JAAA")'
    assert written[3][15] == 0.10
    assert "INDEX(Accounts!$C$2:$C" in str(written[4][0])
    assert written[4][1] == "****9999"
    assert written[4][2] == '=HYPERLINK("#gid=777","TSLX")'
    assert written[4][3] == "BDC"
    assert written[4][4] == 0
    assert written[4][15] == 0.05
    assert "ROUND((((P5-O5)*SUM(Combined!$G$2:$G))/F5)" in str(written[4][16])
