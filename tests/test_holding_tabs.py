"""Tests for per-holding research tabs and the shared Economic Data tab."""

from __future__ import annotations

from findata.holding_tabs import (
    HOLDING_TAB_HEADERS,
    build_economic_data_rows,
    build_holding_tabs,
)


def test_build_economic_data_rows_populates_known_and_na() -> None:
    """Economic Data tab holds macro/market metrics with NA defaults."""
    rows = build_economic_data_rows(
        {
            "HY Credit Spread (OAS)": (0.0365, "FRED BAMLH0A0HYM2 (2026-12-18)"),
            "VIX": (17.39, "FRED VIXCLS (2026-12-18)"),
            "MOVE Index": (86.93, "Yahoo ^MOVE"),
        }
    )
    assert rows[0] == HOLDING_TAB_HEADERS
    by_metric = {(r[0], r[1]): r[2] for r in rows[1:]}
    assert by_metric[("Tier 1 — BDC Buzz", "VIX")] == 17.39
    assert by_metric[("Tier 1 — BDC Buzz", "CNN Fear & Greed")] == "NA"
    assert by_metric[("Tier 2 — The Money Printer", "HY Credit Spread (OAS)")] == 0.0365
    assert by_metric[("Tier 2 — The Money Printer", "MOVE Index")] == 86.93
    assert by_metric[("Tier 2 — The Money Printer", "SLR / Basel III Regime")] == "NA"


def test_build_holding_tabs_ticker_only_and_rsi() -> None:
    """Ticker tabs contain ticker-specific metrics only and populate RSI(14)."""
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
        rsi_by_symbol={"BBDC": 38.4},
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
    assert by_metric[("Tier 1 — BDC Buzz", "14-Day RSI")] == 38.4
    assert by_metric[("Tier 1 — BDC Buzz", "Ex-PIK Cash NII Coverage")] == "NA"
    assert by_metric[("Tier 1 — Systematic Income", "Discount Z-Score (1Y)")] == "NA"
    assert ("Tier 1 — BDC Buzz", "VIX") not in by_metric
    assert ("Tier 2 — The Money Printer", "HY Credit Spread (OAS)") not in by_metric
