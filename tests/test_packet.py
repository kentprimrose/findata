"""Tests for read-only Portfolio Tracker packet export and source trust tagging."""

from __future__ import annotations

from findata.packet import build_packet_markdown, classify_source_trust


def test_classify_source_trust_maps_primary_override_ai_and_proxy() -> None:
    """Trust tags distinguish T1, T1-Manual, T2, T3, and NA accurately."""
    assert classify_source_trust("SEC XBRL (2026-09-30)") == "T1"
    assert classify_source_trust("SQLite History (3Y Ann.)") == "T1"
    assert classify_source_trust("BDC Overrides") == "T1-Manual"
    assert classify_source_trust("SEC 10-Q/8-K (2026-11-05, agy AI cached)") == "T2"
    assert classify_source_trust("Derived Proxy (VIX/OAS/MOVE/SPY RSI)") == "T3"
    assert classify_source_trust("Derived (BDC Buzz Rubric)") == "T3"
    assert classify_source_trust("NA") == "NA"


def test_build_packet_markdown_includes_sha_dry_powder_peers_and_trust() -> None:
    """Packet renders deterministic sha256, SGOV dry powder, sleeve peers, and tags."""
    tab_data = {
        "Economic Data": [
            ["Rubric", "Metric", "Value", "Source"],
            [
                "Tier 1 — BDC Buzz",
                "ICE BofA Single-B Effective Yield",
                "0.0888",
                "FRED",
            ],
            ["Tier 1 — BDC Buzz", "CNN Fear & Greed", "67.7 (Greed)", "Derived Proxy"],
        ],
        "Combined": [
            [
                "Account Name",
                "Account Num",
                "Symbol",
                "Type",
                "Quantity",
                "Price",
                "Market\nValue",
                "Cost\nBasis",
                "Portfolio\nPercent",
                "Target\nPercent",
            ],
            [
                "Roth IRA Kent",
                "****1234",
                "BXSL",
                "BDC",
                "100",
                "$22.00",
                "$2,200.00",
                "$2,500.00",
                "22.0%",
                "30.0%",
            ],
            [
                "Roth IRA Kent",
                "****1234",
                "SGOV",
                "ETF",
                "78",
                "$100.00",
                "$7,800.00",
                "$7,800.00",
                "78.0%",
                "",
            ],
        ],
        "Candidates": [
            [
                "Rank",
                "Signal",
                "Score",
                "Symbol",
                "Held",
                "Sleeve",
                "Prem / Disc",
                "Z 1Y",
                "RSI(14)",
                "Key Metric 1",
                "Stage 2 Notes",
            ],
            [
                "1",
                "BUY TRIGGER",
                "100",
                "BXSL",
                "Yes",
                "BDC",
                "-0.13",
                "-1.67",
                "38.7",
                "NII Cov: 115%",
                "1L 75%",
            ],
            [
                "2",
                "BUY TRIGGER",
                "100",
                "TSLX",
                "No",
                "BDC",
                "-0.03",
                "-1.83",
                "43.1",
                "NII Cov: 107%",
                "Tier 1 | NA 1.1% FV",
            ],
        ],
        "BXSL": [
            ["Rubric", "Metric", "Value", "Source"],
            ["Tier 1 — BDC Buzz", "First-Lien %", "0.98", "SEC 10-Q/8-K (agy AI)"],
            ["Tier 1 — BDC Buzz", "UTI / Spillover per Share", "NA", "NA"],
        ],
    }

    md1, sha1 = build_packet_markdown(
        ["BXSL"], tab_data=tab_data, generated_at="2026-12-22T15:00:00Z"
    )
    md2, sha2 = build_packet_markdown(
        ["BXSL"], tab_data=tab_data, generated_at="2026-12-22T15:00:00Z"
    )
    assert sha1 == sha2
    assert f"`{sha1}`" in md1
    assert "**SGOV Dry Powder:** $7,800.00 (78.0%, 78 shs @ $100.00)" in md1
    assert "### Account Allocation" in md1
    assert "| Roth IRA Kent | $10,000.00 | 100.0% |" in md1
    assert "+8.0%" in md1
    assert "| 2 | BUY TRIGGER | 100 | TSLX | No | BDC |" in md1
    assert (
        "| Tier 1 — BDC Buzz | First-Lien % | 0.98 | SEC 10-Q/8-K (agy AI) | T2 |"
        in md1
    )
    assert (
        "| Tier 1 — BDC Buzz | CNN Fear & Greed | 67.7 (Greed) | Derived Proxy | T3 |"
        in md1
    )


def test_select_sleeve_diversified_triggers_picks_each_sleeve_first() -> None:
    """Sleeve-diversified selection picks top unheld trigger per sleeve first."""
    from findata.packet import select_sleeve_diversified_triggers

    rows = [
        ["Rank", "Signal", "Score", "Symbol", "Held", "Sleeve"],
        ["1", "BUY TRIGGER", "100", "MSDL", "No", "BDC"],
        ["2", "BUY TRIGGER", "100", "TSLX", "No", "BDC"],
        ["3", "BUY TRIGGER", "98", "OBDC", "No", "BDC"],
        ["4", "BUY TRIGGER", "95", "EFC-C", "No", "Fixed Income: mREIT Pref"],
        ["5", "BUY TRIGGER", "94", "UTG", "No", "CEF: Utilities / Infra"],
        ["6", "BUY TRIGGER", "90", "GBAB", "No", "CEF: Taxable Muni"],
        ["7", "BUY TRIGGER", "100", "BXSL", "Yes", "BDC"],
    ]
    assert select_sleeve_diversified_triggers(rows, 4) == [
        "MSDL",
        "EFC-C",
        "UTG",
        "GBAB",
    ]
    assert select_sleeve_diversified_triggers(rows, 6) == [
        "MSDL",
        "EFC-C",
        "UTG",
        "GBAB",
        "TSLX",
        "OBDC",
    ]
