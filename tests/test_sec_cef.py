"""Tests for sponsor-agnostic SEC CEF extractors (NPORT-P, N-CEN, N-CSR)."""

from __future__ import annotations

from findata.sec_cef import (
    parse_ncen_fees,
    parse_ncsr_distributions,
    parse_nport_leverage,
)


def test_parse_nport_leverage() -> None:
    """Computes leverage % from NPORT-P totAssets and netAssets XML."""
    xml = (
        '<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">'
        "<formData><genInfo><repPdDate>2026-09-30</repPdDate></genInfo>"
        "<fundInfo><totAssets>1500000000</totAssets>"
        "<netAssets>960000000</netAssets></fundInfo></formData>"
        "</edgarSubmission>"
    )
    assert parse_nport_leverage(xml) == {
        "leverage_pct": 0.36,
        "rep_date": "2026-09-30",
    }


def test_parse_ncen_fees() -> None:
    """Extracts management fee decimal from N-CEN XML."""
    xml = (
        '<edgarSubmission xmlns="http://www.sec.gov/edgar/ncen">'
        "<formData><managementFee>0.82000000</managementFee></formData>"
        "</edgarSubmission>"
    )
    assert parse_ncen_fees(xml) == {"management_fee_pct": 0.0082}


def test_parse_ncsr_distributions() -> None:
    """Extracts distribution coverage, ROC %, and UNII ratio from N-CSR HTML."""
    html = """
    <table>
      <tr><th></th><th>Six Months Ended 06/30/26</th><th>Year Ended 12/31/25</th></tr>
      <tr><td>Net investment income</td><td>$32,000,000</td><td>$60,000,000</td></tr>
      <tr><td>DISTRIBUTIONS TO SHAREHOLDERS</td><td></td><td></td></tr>
      <tr><td>From net investment income</td>
          <td>(36,000,000)</td><td>(61,000,000)</td></tr>
      <tr><td>Return of capital</td><td>(4,000,000)</td><td>(9,000,000)</td></tr>
      <tr><td>Decrease in net assets resulting from distributions to shareholders</td>
          <td>(40,000,000)</td><td>(70,000,000)</td></tr>
    </table>
    """
    out = parse_ncsr_distributions(html)
    assert out["distribution_coverage"] == 0.8
    assert out["roc_pct"] == 0.1
    assert out["unii_to_annual_dist"] == -0.05


def test_parse_ncsr_distributions_treats_em_dash_as_zero() -> None:
    """An em-dash in the current-period ROC cell resolves to 0.0, not prior year."""
    html = """
    <table>
      <tr><th></th><th>Six Months Ended 06/30/26</th><th>Year Ended 12/31/25</th></tr>
      <tr><td>Net investment income</td><td>$32,000,000</td><td>$60,000,000</td></tr>
      <tr><td>DISTRIBUTIONS TO SHAREHOLDERS</td><td></td><td></td></tr>
      <tr><td>From net investment income</td>
          <td>(36,000,000)</td><td>(61,000,000)</td></tr>
      <tr><td>Return of capital</td><td>—</td><td>(9,500,000)</td></tr>
      <tr><td>Decrease in net assets resulting from distributions to shareholders</td>
          <td>(36,000,000)</td><td>(70,500,000)</td></tr>
    </table>
    """
    out = parse_ncsr_distributions(html)
    assert out["roc_pct"] == 0.0
