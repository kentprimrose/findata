"""Tests for Universe config, sleeve peer spreads, and candidate screening."""

from __future__ import annotations

from findata.fixed_income import (
    DEFAULT_SECURITY_TERMS,
    TERMS_HEADERS,
    merge_missing_default_terms,
)
from findata.history import compute_peer_spreads
from findata.holding_tabs import build_candidate_detail_rows, quarterly_div_per_share
from findata.screener import (
    build_candidates_rows,
    compute_bdc_sector_averages,
    format_stage2_notes,
    score_bdc_candidate,
    score_cef_candidate,
    score_fixed_income_candidate,
    select_deep_dive_targets,
)
from findata.universe import (
    DEFAULT_UNIVERSE,
    UniverseEntry,
    active_entries,
    default_universe_rows,
    parse_universe_rows,
)


def test_universe_defaults_round_trip() -> None:
    """Default Universe rows round-trip cleanly through parser."""
    rows = default_universe_rows()
    str_rows = [[str(c) for c in r] for r in rows]
    parsed = parse_universe_rows(str_rows)
    assert len(parsed) == len(DEFAULT_UNIVERSE)
    assert len(active_entries(parsed)) == len(DEFAULT_UNIVERSE)
    syms = {e.symbol for e in parsed}
    assert {"ARCC", "MAIN", "BBN", "NBB", "GBAB", "RITM-A", "EFC-C", "GAINZ"} <= syms


def test_merge_missing_default_terms_preserves_existing_edits() -> None:
    """Appends missing candidate Terms without altering user-edited rows."""
    custom_row = [
        "EFC-B",
        "25.0",
        "6.25",
        "4",
        "2027-01-30",
        "25.0",
        "",
        "5Y UST",
        "4.99",
        "2027-01-30",
        "Yes (Custom Note)",
        "EFC",
    ]
    merged, added = merge_missing_default_terms(
        [TERMS_HEADERS, custom_row],
        symbols_to_seed=["EFC-B", "EFC-C", "RITM-A"],
    )
    assert added == 2
    assert merged[1] == custom_row
    added_syms = {str(r[0]) for r in merged[2:]}
    assert added_syms == {"EFC-C", "RITM-A"}


def test_sleeve_aware_peer_spreads_isolate_cef_sleeves() -> None:
    """CEFs compute DSSP/YSSP against their own sleeve median, not other sleeves."""
    discounts = {"BBN": -0.10, "NBB": -0.06, "GBAB": -0.04, "PDI": 0.12, "PDO": 0.08}
    yields = {"BBN": 0.08, "NBB": 0.07, "GBAB": 0.06, "PDI": 0.14, "PDO": 0.13}
    types = {s: "CEF" for s in discounts}
    sleeves = {
        "BBN": "CEF: Taxable Muni",
        "NBB": "CEF: Taxable Muni",
        "GBAB": "CEF: Taxable Muni",
        "PDI": "CEF: Multi-Sector",
        "PDO": "CEF: Multi-Sector",
    }
    dssp, yssp = compute_peer_spreads(discounts, yields, types, sleeves_by_sym=sleeves)
    assert dssp["BBN"] == -0.04  # -0.10 vs median(-0.10, -0.06, -0.04) = -0.06
    assert yssp["BBN"] == 0.01  # 0.08 vs median(0.08, 0.07, 0.06) = 0.07
    assert dssp["PDI"] == 0.02  # +0.12 vs median(0.12, 0.08) = 0.10


def test_score_bdc_triggers_buy_and_avoid_and_swap() -> None:
    """BDC scoring flags oversold Tier 1 buys, weak AVOIDs, and rich SWAPs."""
    entry = UniverseEntry("ARCC", "BDC", "BDC")
    buy = score_bdc_candidate(
        entry,
        held=False,
        price=17.50,
        div_yield=0.109,
        nav=20.00,
        rsi=33.5,
        metrics={
            "Normalized Core NII Coverage": (1.14, "SEC"),
            "Net Debt / Equity": (1.10, "SEC"),
            "PIK % of Total Investment Income": (0.03, "SEC"),
            "Multi-Year ROE": (0.11, "SQLite"),
            "Discount Z-Score (1Y)": (-1.75, "SQLite"),
        },
        single_b_yield=0.082,
    )
    assert buy.signal == "BUY TRIGGER"
    assert buy.score >= 85

    avoid = score_bdc_candidate(
        entry,
        held=False,
        price=14.00,
        div_yield=0.15,
        nav=18.00,
        rsi=34.0,
        metrics={
            "Normalized Core NII Coverage": (0.91, "SEC"),
            "PIK % of Total Investment Income": (0.14, "SEC"),
        },
    )
    assert avoid.signal == "AVOID"

    swap = score_bdc_candidate(
        entry,
        held=True,
        price=22.50,
        div_yield=0.085,
        nav=20.00,
        rsi=68.5,
        metrics={
            "Normalized Core NII Coverage": (1.10, "SEC"),
            "Discount Z-Score (1Y)": (1.40, "SQLite"),
        },
    )
    assert swap.signal == "SWAP / TRIM"


def test_score_cef_and_fixed_income_and_stage2_selection() -> None:
    """CEF & Fixed-Income scoring + Stage 2 deep-dive target selection work cleanly."""
    cef_entry = UniverseEntry("NBB", "CEF", "CEF: Taxable Muni")
    cef_res = score_cef_candidate(
        cef_entry,
        held=False,
        price=15.0,
        div_yield=0.075,
        nav=17.0,
        rsi=37.0,
        metrics={
            "Discount Z-Score (1Y)": (-1.8, "SQLite"),
            "Discount Z-Score (5Y)": (-1.6, "SQLite"),
            "DSSP (Discount Spread vs Peers)": (-0.04, "SQLite"),
            "Valn-Adj NAV TR (3Y)": (0.08, "SQLite"),
        },
    )
    assert cef_res.signal == "BUY TRIGGER"

    fi_entry = UniverseEntry("EFC-C", "Preferred", "Fixed Income: mREIT Pref")
    fi_res = score_fixed_income_candidate(
        fi_entry,
        held=False,
        price=23.90,
        div_yield=0.0906,
        term=DEFAULT_SECURITY_TERMS["EFC-C"],
        rsi=38.0,
        metrics={
            "Yield-to-Worst (YTW)": (0.095, "Calc"),
            "Yield-to-Call (YTC)": (0.125, "Calc"),
            "Issuer Asset Coverage": (1.90, "SEC"),
            "Call Warning": ("Low (call 2028-04-30)", "Calc"),
        },
    )
    assert fi_res.signal == "BUY TRIGGER"

    review_bdc = UniverseEntry("TSLX", "BDC", "BDC", review=True)
    tslx_res = score_bdc_candidate(
        review_bdc,
        held=False,
        price=20.0,
        div_yield=0.09,
        nav=19.0,
        rsi=50.0,
        metrics={},
    )
    bdcs, cefs = select_deep_dive_targets(
        [cef_res, fi_res, tslx_res],
        {"NBB": cef_entry, "EFC-C": fi_entry, "TSLX": review_bdc},
        deep_top=1,
    )
    assert bdcs == ["TSLX"]
    assert cefs == ["NBB"]

    rows = build_candidates_rows(
        [tslx_res, cef_res, fi_res],
        symbol_tab_ids={"NBB": 101, "EFC-C": 202, "TSLX": 303},
    )
    assert rows[0][0] == "Rank"
    assert rows[1][1] == "BUY TRIGGER"
    sym_cells = {str(r[3]) for r in rows[1:]}
    assert '=HYPERLINK("#gid=101","NBB")' in sym_cells
    assert '=HYPERLINK("#gid=202","EFC-C")' in sym_cells
    assert '=HYPERLINK("#gid=303","TSLX")' in sym_cells

    detail = build_candidate_detail_rows(
        "EFC-C",
        sec_type="Preferred",
        sleeve="Fixed Income: mREIT Pref",
        desc="Ellington Ser C",
        fundamental={"divFreq": 4, "divYield": 9.06},
        nav_val=None,
        nav_type="",
        rsi_val=42.1,
        sym_metrics={"Yield-to-Worst (YTW)": (0.091, "Calc")},
        signal="BUY TRIGGER",
        score=90,
    )
    assert detail[0] == ["Rubric", "Metric", "Value", "Source"]
    assert ["Overview", "Symbol", "EFC-C", "Universe"] in detail
    assert [
        "Tier 1 — Systematic Income",
        "Yield-to-Worst (YTW)",
        0.091,
        "Calc",
    ] in detail

    avgs = compute_bdc_sector_averages(
        ["ARCC", "TSLX"],
        {"ARCC": 35.0, "TSLX": 45.0},
        {"ARCC": 18.0, "TSLX": 19.0},
        {"ARCC": 20.0, "TSLX": 20.0},
    )
    assert avgs["Average BDC 14-Day RSI"][0] == 40.0
    assert avgs["Average BDC Discount / Premium"][0] == -0.075

    s2 = format_stage2_notes(
        "BDC",
        {
            "BDC Tier (1–4)": ("Tier 1", "Derived"),
            "Non-Accruals (% Fair Value)": (0.008, "SEC"),
            "First-Lien %": (0.91, "SEC"),
        },
    )
    assert "Tier 1" in s2 and "NA 0.8% FV" in s2 and "1L 91%" in s2
    # Monthly-paying BDC ($1.23 annual, divFreq=12) normalizes to $0.3075 quarterly.
    assert quarterly_div_per_share({"divAmount": 1.23, "divFreq": 12}) == 0.3075


def test_screen_parser_defaults_deep_top_to_12() -> None:
    """Screener CLI defaults --deep-top to 12."""
    from findata.screener import _build_screen_parser

    assert _build_screen_parser().parse_args([]).deep_top == 12
