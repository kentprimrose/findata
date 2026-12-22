"""Tests for type-scoped per-holding research tabs and Economic Data tab."""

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
            "Overnight SOFR": (0.0418, "NY Fed SOFR (2026-12-18)"),
            "MOVE Index": (86.93, "Yahoo ^MOVE"),
        }
    )
    assert rows[0] == HOLDING_TAB_HEADERS
    by_metric = {(r[0], r[1]): r[2] for r in rows[1:]}
    assert by_metric[("Tier 1 — BDC Buzz", "VIX")] == 17.39
    assert by_metric[("Tier 1 — Systematic Income", "Overnight SOFR")] == 0.0418
    assert by_metric[("Tier 2 — The Money Printer", "HY Credit Spread (OAS)")] == 0.0365
    assert by_metric[("Tier 2 — The Money Printer", "MOVE Index")] == 86.93
    assert by_metric[("Tier 2 — The Money Printer", "SLR / Basel III Regime")] == "NA"


def test_build_holding_tabs_scopes_rows_by_security_type() -> None:
    """BDC tabs omit preferred/CEF rows; Note tabs omit BDC/CEF rows."""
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
                    },
                    {
                        "instrument": {"symbol": "ADAMG", "assetType": "EQUITY"},
                        "longQuantity": 50,
                        "shortQuantity": 0,
                    },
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
        descriptions={
            "BBDC": "BARINGS BDC INC",
            "ADAMG": "ADAMAS TRUST INC 9.125% 04/01/2030 PFD Callable",
        },
        nav_types={"BBDC": "BDC"},
        rsi_by_symbol={"BBDC": 38.4, "ADAMG": 35.27},
        symbol_metrics={
            "BBDC": {
                "Discount Z-Score (1Y)": (-1.65, "SQLite History"),
                "Normalized Core NII Coverage": (
                    1.03,
                    "SEC XBRL GAAP NII (2026-09-30)",
                ),
            },
            "ADAMG": {
                "Yield-to-Worst (YTW)": (0.118, "Derived (Terms + Price)"),
                "Call Warning": ("Protected (101d)", "Derived (Terms + Price)"),
            },
        },
    )

    assert set(tabs) == {"ADAMG", "BBDC"}
    bbdc = {(r[0], r[1]): r[2] for r in tabs["BBDC"][1:]}
    assert bbdc[("Tier 1 — BDC Buzz", "14-Day RSI")] == 38.4
    assert bbdc[("Tier 1 — BDC Buzz", "Normalized Core NII Coverage")] == 1.03
    assert bbdc[("Tier 1 — Systematic Income", "Discount Z-Score (1Y)")] == -1.65
    assert ("Tier 1 — Systematic Income", "Call Date") not in bbdc
    assert ("Tier 1 — Systematic Income", "UNII / Annual Distribution") not in bbdc

    adamg = {(r[0], r[1]): r[2] for r in tabs["ADAMG"][1:]}
    assert adamg[("Technicals", "14-Day RSI")] == 35.27
    assert adamg[("Tier 1 — Systematic Income", "Yield-to-Worst (YTW)")] == 0.118
    assert ("Tier 1 — BDC Buzz", "Non-Accruals (% Fair Value)") not in adamg
    assert ("Overview", "NAV") not in adamg
