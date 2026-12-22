"""Tests for fixed-income Terms parsing and YTC/YTW/Stripped Yield math."""

from __future__ import annotations

from datetime import date

from findata.fixed_income import (
    DEFAULT_SECURITY_TERMS,
    compute_fixed_income_metrics,
    compute_yield_to_date,
    default_terms_rows,
    parse_terms_rows,
)


def test_default_terms_round_trip() -> None:
    """Default Terms tab rows parse back into equivalent SecurityTerm objects."""
    raw_rows = [[str(c) for c in row] for row in default_terms_rows()]
    parsed = parse_terms_rows(raw_rows)
    assert set(parsed) == set(DEFAULT_SECURITY_TERMS)
    assert {"ADAMG", "AOMN", "EFC-B", "OXSQH", "RITM-D", "EFC-C", "RITM-A"} <= set(
        parsed
    )
    assert parsed["ADAMG"].coupon_pct == 9.125
    assert parsed["EFC-B"].reset_benchmark == "5Y UST"
    assert parsed["EFC-B"].reset_spread_pct == 4.99


def test_compute_yield_to_date_at_par_equals_coupon() -> None:
    """A security priced at par yields its coupon rate."""
    ytm = compute_yield_to_date(
        price=25.0,
        annual_coupon=2.0,
        redemption_price=25.0,
        years_to_event=4.0,
        freq=4,
    )
    assert ytm is not None
    assert abs(ytm - 0.08) < 0.001


def test_compute_fixed_income_metrics_note_and_preferred() -> None:
    """Computes YTC, YTW, stripped yield, and call warnings accurately."""
    adamg = compute_fixed_income_metrics(
        DEFAULT_SECURITY_TERMS["ADAMG"],
        price=23.0,
        as_of=date(2026, 12, 21),
    )
    assert adamg["Par / Liquidation Value"][0] == 25.0
    assert adamg["Call Date"][0] == "2027-04-01"
    assert "Protected" in str(adamg["Call Warning"][0])
    assert float(adamg["Yield-to-Worst (YTW)"][0]) > 0.09

    aomn = compute_fixed_income_metrics(
        DEFAULT_SECURITY_TERMS["AOMN"],
        price=25.20,
        as_of=date(2026, 12, 21),
    )
    assert aomn["Call Warning"][0] == "CALLABLE NOW (At/Above Par)"

    efcb = compute_fixed_income_metrics(
        DEFAULT_SECURITY_TERMS["EFC-B"],
        price=24.50,
        ust5y_decimal=0.042,
        as_of=date(2026, 12, 21),
    )
    assert "5Y UST + 4.99%" in str(efcb["Reset Spread / Date (SOFR)"][0])
    assert "Near Call" in str(efcb["Call Warning"][0])
