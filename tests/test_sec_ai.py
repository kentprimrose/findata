"""Tests for agy AI SEC 10-Q/8-K excerpting and quote-verified validation."""

from __future__ import annotations

from findata.sec_ai import (
    extract_relevant_excerpts,
    quote_appears_in_source,
    validate_ai_extraction,
)


def test_quote_appears_in_source_normalizes_punctuation_and_case() -> None:
    """Verbatim check matches across whitespace/case/punctuation differences."""
    src = "As of September 30, 2026, non-accruals represented 0.7% of fair value."
    assert quote_appears_in_source("non-accruals represented 0.7% of fair value", src)
    assert not quote_appears_in_source(
        "non-accruals represented 9.9% of fair value", src
    )
    assert not quote_appears_in_source("short", src)


def test_extract_relevant_excerpts_includes_8k_notes_mda_and_10k_fallback() -> None:
    """Bundles 8-K, Notes waivers, late-MD&A ratings (ignoring cross-refs), and 10-K."""
    soi_padding = "SOI noise non-accrual first-lien " * 250
    notes = (
        "Notes to Consolidated Financial Statements Note 1 Organization "
        + ("Note 2 Significant Accounting Policies summary text. " * 15)
        + "Note 3 Related Party Transactions: "
        "Management fee waivers were $105 thousand for Q3 2026. "
    )
    mda_body = (
        "Item 2. Management's Discussion and Analysi s of Financial Condition "
        "Our non-accrual investments were 1.2% of fair value. "
        + ("filler narrative " * 300)
        + "Our internal investment rating system uses a five-level numeric scale: "
        "Ratings 3-5 represented 4.8% vs 5.1% prior quarter. "
        "For details see Item 2. Management's Discussion and Analysis."
    )
    tenk_text = (
        ("Annual boilerplate " * 300)
        + "The Company generated undistributed ordinary taxable income "
        "of $0.92 per share."
    )
    excerpts = extract_relevant_excerpts(
        "Q3 2026 highlights: spillover of $0.45 per share.",
        "Table of Contents Item 2. Management's Discussion and Analysis "
        + soi_padding
        + notes
        + mda_body,
        tenk_text,
    )
    assert "8-K EARNINGS RELEASE" in excerpts
    assert "spillover of $0.45 per share" in excerpts
    assert "10-Q / 10-K MD&A EXCERPTS" in excerpts
    assert "1.2% of fair value" in excerpts
    assert "INTERNAL RISK RATINGS / WATCHLIST" in excerpts
    assert "Ratings 3-5 represented 4.8% vs 5.1%" in excerpts
    assert "NOTES & MD&A: FEE WAIVERS" in excerpts
    assert "$105 thousand" in excerpts
    assert "PRIOR 10-K TAX / SPILLOVER NOTE" in excerpts
    assert "$0.92 per share" in excerpts
    assert "SOI noise" not in excerpts


def test_validate_ai_extraction_accepts_verified_and_drops_hallucinations() -> None:
    """Verified quotes pass bounds; unverified or out-of-range values are dropped."""
    source = (
        "Non-accrual loans represented 0.9% of total portfolio at fair value and "
        "1.6% at amortized cost. First-lien senior secured debt was 91.5% across "
        "140 portfolio companies. PIK interest was 4.8% of total investment income. "
        "Undistributed taxable spillover was $0.42 per share. Ratings 3-5 remained "
        "stable at 5.2% vs 5.1% in Q2. Regular dividend payable 2026-12-30."
    )
    payload = {
        "non_accruals_fv_pct": 0.9,
        "non_accruals_fv_quote": "0.9% of total portfolio at fair value",
        "non_accruals_cost_pct": 1.6,
        "non_accruals_cost_quote": "1.6% at amortized cost",
        "first_lien_pct": 91.5,
        "first_lien_quote": "First-lien senior secured debt was 91.5%",
        "portfolio_company_count": 140,
        "portfolio_company_quote": "across 140 portfolio companies",
        "pik_pct_of_income": 4.8,
        "pik_quote": "PIK interest was 4.8% of total investment income",
        "fee_waivers_text": "$5M waived",
        "fee_waivers_quote": "invented quote not present in filing",
        "uti_spillover_per_share": 0.42,
        "uti_spillover_quote": "Undistributed taxable spillover was $0.42 per share",
        "watchlist_trend": "Stable (5.2% vs 5.1%)",
        "watchlist_quote": "Ratings 3-5 remained stable at 5.2% vs 5.1%",
        "dividend_pay_date": "2026-12-30",
        "dividend_pay_date_quote": "Regular dividend payable 2026-12-30",
    }

    verified = validate_ai_extraction(payload, source)
    assert verified["Non-Accruals (% Fair Value)"] == 0.009
    assert verified["Non-Accruals (% Cost)"] == 0.016
    assert verified["First-Lien %"] == 0.915
    assert verified["Average Position Size %"] == round(1.0 / 140, 4)
    assert verified["PIK % of Total Investment Income"] == 0.048
    assert verified["UTI / Spillover per Share"] == 0.42
    assert verified["Watchlist Trend (Ratings 3–5)"] == "Stable (5.2% vs 5.1%)"
    assert verified["Dividend Date"] == "2026-12-30"
    assert "Fee Waivers / Hurdle Offset" not in verified
