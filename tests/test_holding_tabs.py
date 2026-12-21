"""Tests for per-holding Tier 1 and Tier 2 rubric tab builders."""

from __future__ import annotations

from findata.holding_tabs import HOLDING_TAB_HEADERS, build_holding_tabs


def test_build_holding_tabs_populates_known_values_and_na() -> None:
    """Known metrics are populated and unavailable rubric fields default to NA."""
    accounts = [
        {
            "securitiesAccount": {
                "accountNumber": "99998888",
                "type": "MARGIN",
                "positions": [
                    {
                        "instrument": {"symbol": "BBDC", "assetType": "EQUITY"},
                        "longQuantity": 100,
                        "shortQuantity": 0,
                    }
                ],
            }
        }
    ]
    tabs = build_holding_tabs(
        accounts,
        account_names={"****8888": "Roth IRA Kent"},
        existing_positions={("****8888", "BBDC"): (100.0, 900.0)},
        fundamentals={
            "BBDC": {
                "divFreq": 4,
                "divAmount": 1.04,
                "divYield": 12.92,
                "nextDivExDate": "2026-12-02T00:00:00Z",
                "nextDivPayDate": "2026-12-09T00:00:00Z",
            }
        },
        fetched_navs={"BBDC": 10.92},
        descriptions={"BBDC": "BARINGS BDC INC"},
        nav_types={"BBDC": "BDC"},
    )

    assert list(tabs) == ["BBDC"]
    rows = tabs["BBDC"]
    assert rows[0] == HOLDING_TAB_HEADERS
    by_metric = {(r[0], r[1]): r[2] for r in rows[1:]}
    assert by_metric[("Overview", "Symbol")] == "BBDC"
    assert by_metric[("Overview", "Type")] == "BDC"
    assert by_metric[("Overview", "Total Quantity")] == 100.0
    assert by_metric[("Overview", "Total Cost Basis")] == 900.0
    assert by_metric[("Overview", "NAV")] == 10.92
    assert by_metric[("Overview", "Dividend Period")] == "Quarterly"
    assert by_metric[("Overview", "Ex-Dividend Date")] == "2026-12-02"
    assert by_metric[("Tier 1 — BDC Buzz", "Regular Dividend / Share")] == 0.26
    assert by_metric[("Tier 1 — BDC Buzz", "Ex-PIK Cash NII Coverage")] == "NA"
    assert by_metric[("Tier 1 — Systematic Income", "Discount Z-Score (1Y)")] == "NA"
    assert by_metric[("Tier 2 — The Money Printer", "HY Credit Spread (OAS)")] == "NA"
