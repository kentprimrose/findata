"""Tests for Schwab payload transformation and cost basis calculation."""

from __future__ import annotations

from findata.holdings import (
    ACCOUNTS_HEADERS,
    COMBINED_HEADERS,
    build_snapshot,
    classify_security_type,
    compute_cost_basis,
    extract_account_names,
    extract_existing_navs,
    extract_existing_positions,
    extract_existing_target_percents,
    mask_account_number,
    positions_needing_cost_basis,
)


def test_mask_account_number() -> None:
    """Account numbers are masked to their last four characters."""
    assert mask_account_number("12345678") == "****5678"
    assert mask_account_number("1234") == "****"
    assert mask_account_number("") == "****"


def test_extract_account_names_reads_existing_names() -> None:
    """Existing Account -> Name mappings are preserved from prior sheet values."""
    rows = [
        ["Account", "Account Type", "Name"],
        ["****2222", "CASH", "Joint Brokerage"],
        ["****8888", "MARGIN", ""],
    ]
    assert extract_account_names(rows) == {"****2222": "Joint Brokerage"}


def test_compute_cost_basis_average_cost() -> None:
    """Buys add cost plus fees; sells reduce remaining basis proportionally."""
    txs = [
        {
            "activityId": "1",
            "transferItems": [
                {
                    "instrument": {"symbol": "VTI", "assetType": "EQUITY"},
                    "amount": 10,
                    "cost": -1000.0,
                },
                {
                    "instrument": {"assetType": "CURRENCY"},
                    "feeType": "COMMISSION",
                    "cost": -5.0,
                },
            ],
        },
        {
            "activityId": "2",
            "transferItems": [
                {
                    "instrument": {"symbol": "VTI", "assetType": "EQUITY"},
                    "amount": 10,
                    "cost": -2000.0,
                },
            ],
        },
        {
            "activityId": "3",
            "transferItems": [
                {
                    "instrument": {"symbol": "VTI", "assetType": "EQUITY"},
                    "amount": -5,
                    "cost": 1200.0,
                },
            ],
        },
    ]
    # Total bought: 20 shares for $3005.00; sold 5 (25%) -> remaining $2253.75
    assert compute_cost_basis(txs) == {"VTI": 2253.75}


def test_build_snapshot_uses_account_names_cost_basis_and_formula() -> None:
    """Combined rows use account names, cost basis, and GOOGLEFINANCE price."""
    accounts = [
        {
            "securitiesAccount": {
                "accountNumber": "99998888",
                "type": "MARGIN",
                "positions": [
                    {
                        "instrument": {
                            "symbol": "VTI",
                            "description": "Vanguard Total Stock",
                            "assetType": "COLLECTIVE_INVESTMENT",
                            "cusip": "922908769",
                        },
                        "longQuantity": 10,
                        "shortQuantity": 0,
                        "averagePrice": 180.0,
                        "marketValue": 2000.0,
                        "longOpenProfitLoss": 200.0,
                        "currentDayProfitLoss": 10.0,
                        "currentDayProfitLossPercentage": 0.5,
                    }
                ],
            }
        },
        {
            "securitiesAccount": {
                "accountNumber": "11112222",
                "type": "CASH",
                "positions": [],
            }
        },
    ]

    snapshot = build_snapshot(
        accounts,
        account_names={"****8888": "Taxable Margin"},
        cost_basis_by_account={"99998888": {"VTI": 1800.25}},
        fundamentals={
            "VTI": {
                "divFreq": 4,
                "nextDivExDate": "2026-12-20T00:00:00Z",
                "nextDivPayDate": "2026-12-28T00:00:00Z",
                "divYield": 1.35,
            }
        },
        existing_navs={("****8888", "VTI"): 195.0},
        existing_targets={"VTI": 0.12},
        symbol_tab_ids={"VTI": 424242},
    )

    assert snapshot.account_count == 2
    assert snapshot.position_count == 1
    assert list(snapshot.account_tabs) == ["Taxable Margin"]
    assert snapshot.account_rows == [
        ACCOUNTS_HEADERS,
        ["****2222", "CASH", ""],
        ["****8888", "MARGIN", "Taxable Margin"],
    ]
    assert snapshot.combined_rows[0] == COMBINED_HEADERS
    assert snapshot.combined_rows[1] == [
        '=IFERROR(INDEX(Accounts!$C$2:$C,MATCH(B2,Accounts!$A$2:$A,0)),"")',
        "****8888",
        '=HYPERLINK("#gid=424242","VTI")',
        "ETF",
        10.0,
        '=IFERROR(GOOGLEFINANCE(C2,"price"),"")',
        '=IF(AND(ISNUMBER(E2),ISNUMBER(F2)),E2*F2,"")',
        1800.25,
        "Quarterly",
        "2026-12-20",
        "2026-12-28",
        0.0135,
        195.0,
        '=IF(AND(ISNUMBER(F2),ISNUMBER(M2),M2>0),(F2-M2)/M2,"")',
        "=IFERROR(SUMIF(Combined!$C$2:$C,C2,Combined!$G$2:$G)/SUM(Combined!$G$2:$G),0)",
        0.12,
        "=IF(AND(ISNUMBER(P2),ISNUMBER(O2),ISNUMBER(F2),F2>0),"
        'ROUND(((P2-O2)*SUM(Combined!$G$2:$G))/F2,0),"")',
    ]
    acct_row = snapshot.account_tabs["Taxable Margin"][1]
    assert acct_row[2] == '=HYPERLINK("#gid=424242","VTI")'
    assert acct_row[14] == (
        "=IFERROR(SUMIF(Combined!$C$2:$C,C2,Combined!$G$2:$G)/SUM(Combined!$G$2:$G),0)"
    )
    assert "Combined!$P$2:$P" in str(acct_row[15])
    assert acct_row[16] == (
        "=IF(AND(ISNUMBER(P2),ISNUMBER(O2),ISNUMBER(F2),F2>0),"
        'ROUND(((P2-O2)*SUM(Combined!$G$2:$G))/F2,0),"")'
    )


def test_extract_existing_target_percents_parses_pct_and_decimal() -> None:
    """Preserves user-entered Target Percent values from Combined."""
    rows = [
        ["Account Name", "Symbol", "Target\nPercent"],
        ["Roth IRA", "BXSL", "8.5%"],
        ["Roth IRA", "SGOV", "0.25"],
        ["Roth IRA", "ANT", ""],
    ]
    assert extract_existing_target_percents(rows) == {"BXSL": 0.085, "SGOV": 0.25}


def test_classify_security_type() -> None:
    """Brief security-type labels distinguish CEF, BDC, ETF, Note, PFD, and Stock."""
    assert (
        classify_security_type("BBN", "COLLECTIVE_INVESTMENT", nav_type="CEF") == "CEF"
    )
    assert classify_security_type("BBDC", "EQUITY", nav_type="BDC") == "BDC"
    assert (
        classify_security_type("SGOV", "COLLECTIVE_INVESTMENT", "ISHR 0-3 MN") == "ETF"
    )
    assert classify_security_type("EFC-B", "EQUITY", "") == "PFD"
    assert (
        classify_security_type("OXSQH", "EQUITY", "Oxford Square 7.75% 07/31/2030 PFD")
        == "Note"
    )
    assert classify_security_type("ANT", "EQUITY", "ANTHROPIC PBC A") == "Stock"


def test_build_snapshot_includes_account_num_and_blank_cost_basis() -> None:
    """Positions without cost basis keep blank Cost Basis and Account Num in col B."""
    accounts = [
        {
            "securitiesAccount": {
                "accountNumber": "11112222",
                "type": "CASH",
                "positions": [
                    {
                        "instrument": {"symbol": "SPY", "assetType": "EQUITY"},
                        "longQuantity": 1,
                        "shortQuantity": 0,
                    }
                ],
            }
        }
    ]
    snapshot = build_snapshot(accounts)
    assert str(snapshot.combined_rows[1][0]).startswith("=IFERROR(INDEX(Accounts!")
    assert snapshot.combined_rows[1][1] == "****2222"
    assert snapshot.combined_rows[1][7] == ""


def test_extract_existing_navs_parses_numeric_navs() -> None:
    """Existing NAV values are preserved by (Account Num, Symbol)."""
    rows = [
        ["Account", "Account Num", "Symbol", "NAV"],
        ["Taxable", "****8888", "BBN", "$17.25"],
        ["Taxable", "****8888", "VTI", ""],
    ]
    assert extract_existing_navs(rows) == {("****8888", "BBN"): 17.25}


def test_extract_existing_positions_retains_blank_cost_basis() -> None:
    """Existing (Account Num, Symbol) retains rows with valid qty and blank basis."""
    rows = [
        ["Account", "Symbol", "Quantity", "Cost\nBasis", "Account Num"],
        ["Taxable", "VTI", "10", "$1,800.25", "****8888"],
        ["Taxable", "SPY", "5", "", "****8888"],
    ]
    assert extract_existing_positions(rows) == {
        ("****8888", "VTI"): (10.0, 1800.25),
        ("****8888", "SPY"): (5.0, None),
    }


def test_positions_needing_cost_basis_only_flags_changed_or_missing() -> None:
    """Only open positions with missing or changed quantity require recalc."""
    accounts = [
        {
            "securitiesAccount": {
                "accountNumber": "99998888",
                "type": "MARGIN",
                "positions": [
                    {
                        "instrument": {"symbol": "VTI"},
                        "longQuantity": 10,
                        "shortQuantity": 0,
                    },
                    {
                        "instrument": {"symbol": "SPY"},
                        "longQuantity": 7,
                        "shortQuantity": 0,
                    },
                    {
                        "instrument": {"symbol": "QQQ"},
                        "longQuantity": 2,
                        "shortQuantity": 0,
                    },
                ],
            }
        }
    ]
    existing: dict[tuple[str, str], tuple[float, float | None]] = {
        ("****8888", "VTI"): (10.0, None),
        ("****8888", "SPY"): (5.0, 2000.00),
    }
    needed = positions_needing_cost_basis(
        accounts,
        existing,
        account_names={"****8888": "Taxable"},
    )
    assert needed == {"99998888": {"VTI", "SPY", "QQQ"}}


def test_build_snapshot_reuses_existing_cost_basis_for_unchanged() -> None:
    """Unchanged positions keep their prior spreadsheet Cost Basis."""
    accounts = [
        {
            "securitiesAccount": {
                "accountNumber": "99998888",
                "type": "MARGIN",
                "positions": [
                    {
                        "instrument": {"symbol": "VTI", "assetType": "EQUITY"},
                        "longQuantity": 10,
                        "shortQuantity": 0,
                    },
                    {
                        "instrument": {"symbol": "SPY", "assetType": "EQUITY"},
                        "longQuantity": 7,
                        "shortQuantity": 0,
                    },
                ],
            }
        }
    ]
    snapshot = build_snapshot(
        accounts,
        account_names={"****8888": "Taxable"},
        cost_basis_by_account={"99998888": {"SPY": 3500.0}},
        existing_positions={("****8888", "VTI"): (10.0, 1800.25)},
    )
    by_symbol = {row[2]: row[7] for row in snapshot.combined_rows[1:]}
    assert by_symbol == {"VTI": 1800.25, "SPY": 3500.0}
    assert list(snapshot.account_tabs) == ["Taxable"]
    tab_rows = snapshot.account_tabs["Taxable"]
    assert tab_rows[0] == COMBINED_HEADERS
    assert len(tab_rows) == 3
    assert tab_rows[1][0] == (
        '=IFERROR(INDEX(Accounts!$C$2:$C,MATCH(B2,Accounts!$A$2:$A,0)),"")'
    )
    assert tab_rows[2][0] == (
        '=IFERROR(INDEX(Accounts!$C$2:$C,MATCH(B3,Accounts!$A$2:$A,0)),"")'
    )
