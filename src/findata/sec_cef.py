"""Sponsor-agnostic SEC EDGAR CEF extractor (NPORT-P, N-CEN, N-CSR/N-CSRS)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

import requests

from findata.holdings import CellValue
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_sec_ticker_map
from findata.sec_bdc import (
    DEFAULT_SEC_CACHE_DB,
    SEC_ARCHIVE_URL,
    SEC_SUBMISSIONS_URL,
    SecFilingCache,
    _HtmlTableParser,
)

CEF_CACHE_VERSION = "cef-v2"
_NUM_RE = re.compile(r"\(?\s*\$?\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*\)?")


def parse_nport_leverage(xml_text: str) -> dict[str, Any]:
    """Extract total assets, net assets, and leverage % from SEC NPORT-P XML.

    Args:
        xml_text: Raw XML contents of an ``NPORT-P`` filing.

    Returns:
        Dictionary containing ``leverage_pct`` and ``rep_date`` when available.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}

    def _float_tag(tag: str) -> float | None:
        el = root.find(f".//{{*}}{tag}")
        raw = (el.text or "").strip() if el is not None else ""
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    tot_assets = _float_tag("totAssets")
    net_assets = _float_tag("netAssets")
    rep_el = root.find(".//{*}repPdDate")
    rep_date = (rep_el.text or "").strip() if rep_el is not None else ""
    if tot_assets and tot_assets > 0 and net_assets is not None and net_assets >= 0:
        leverage = round(max(tot_assets - net_assets, 0.0) / tot_assets, 4)
        return {"leverage_pct": leverage, "rep_date": rep_date}
    return {}


def parse_ncen_fees(xml_text: str) -> dict[str, Any]:
    """Extract management fee % and termination info from SEC N-CEN XML.

    Args:
        xml_text: Raw XML contents of an ``N-CEN`` filing.

    Returns:
        Dictionary containing ``management_fee_pct`` when available.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    fee_el = root.find(".//{*}managementFee")
    out: dict[str, Any] = {}
    raw_fee = (fee_el.text or "").strip() if fee_el is not None else ""
    if raw_fee:
        try:
            fee_val = float(raw_fee)
            if 0.0 < fee_val < 20.0:
                out["management_fee_pct"] = round(fee_val / 100.0, 4)
        except ValueError:
            pass
    return out


def _first_signed_number(cells: list[str]) -> float | None:
    for cell in cells:
        cleaned = cell.strip()
        if not cleaned or cleaned in ("$", "%"):
            continue
        if cleaned in ("—", "-", "–"):
            return 0.0
        m = _NUM_RE.search(cleaned)
        if m:
            val = float(m.group(1).replace(",", ""))
            if "(" in cleaned and ")" in cleaned:
                val = -val
            return val
    return None


def _parse_statement_of_changes_table(tbl: list[list[str]]) -> dict[str, Any]:
    nii: float | None = None
    dist_nii: float | None = None
    roc: float | None = None
    total_dist: float | None = None
    in_dist = False
    is_six_months = any("six months" in " ".join(r).lower() for r in tbl[:4])

    for row in tbl:
        if not row:
            continue
        label = row[0].strip().lower()
        rest = row[1:]
        if "distributions to shareholders" in label and not _first_signed_number(rest):
            in_dist = True
            continue
        if label.startswith("net investment income") and nii is None:
            nii = _first_signed_number(rest)
        elif in_dist and label.startswith("from net investment income"):
            dist_nii = _first_signed_number(rest)
        elif in_dist and "return of capital" in label:
            val = _first_signed_number(rest)
            roc = 0.0 if val is None else abs(val)
        elif "decrease in net assets resulting from distributions" in label or (
            in_dist and label.startswith("total distributions")
        ):
            total_dist = _first_signed_number(rest)

    if nii is None or total_dist is None or abs(total_dist) <= 0:
        return {}
    abs_total = abs(total_dist)
    out: dict[str, Any] = {
        "distribution_coverage": round(nii / abs_total, 4),
        "roc_pct": round((roc or 0.0) / abs_total, 4),
    }
    ann_factor = 2.0 if is_six_months else 1.0
    if dist_nii is not None:
        # Net undistributed NII flow over the reporting period relative to annual dist.
        out["unii_to_annual_dist"] = round(
            (nii - abs(dist_nii)) / (abs_total * ann_factor), 4
        )
    return out


def parse_ncsr_distributions(html: str) -> dict[str, Any]:
    """Parse NII coverage, ROC %, and UNII flow from SEC N-CSR/N-CSRS HTML.

    Args:
        html: Raw HTML string of a CEF's latest ``N-CSR`` or ``N-CSRS`` filing.

    Returns:
        Dictionary with ``distribution_coverage``, ``roc_pct``, and optionally
        ``unii_to_annual_dist``.
    """
    parser = _HtmlTableParser()
    parser.feed(html)
    for tbl in parser.tables:
        if len(tbl) > 70:
            continue
        flat = " ".join(" ".join(r) for r in tbl).lower()
        if "net investment income" in flat and "distributions" in flat:
            parsed = _parse_statement_of_changes_table(tbl)
            if parsed:
                return parsed
    return {}


def _latest_filing_by_forms(
    recent: Mapping[str, Any],
    forms: tuple[str, ...],
) -> tuple[str, str, str, str] | None:
    for i, form in enumerate(recent.get("form") or []):
        if form in forms:
            acc = str(recent["accessionNumber"][i])
            doc = str(recent["primaryDocument"][i])
            fdate = str(recent["filingDate"][i])
            return str(form), acc, doc, fdate
    return None


def _fetch_cached_sec_doc(
    cik: str,
    filing: tuple[str, str, str, str],
    cache: SecFilingCache,
    parse_fn: Callable[[str], dict[str, Any]],
    *,
    strip_xsl_prefix: bool,
    headers: Mapping[str, str],
    client: requests.Session,
    on_progress: Callable[[str], None] | None,
) -> tuple[dict[str, Any], str]:
    form, acc, doc, fdate = filing
    cache_key = f"{CEF_CACHE_VERSION}:{form}:{acc}"
    cached = cache.get(cik, cache_key)
    if cached is not None:
        return cached, f"SEC {form} ({fdate}, cached)"

    doc_name = doc.split("/")[-1] if strip_xsl_prefix else doc
    if on_progress:
        on_progress(f"  Downloading {form} ({fdate}) for CEF CIK {cik}...")
    url = SEC_ARCHIVE_URL.format(
        cik_int=int(cik), acc=acc.replace("-", ""), doc=doc_name
    )
    try:
        resp = client.get(url, headers=headers, timeout=30)
    except requests.RequestException:
        return {}, ""
    if not resp.ok:
        return {}, ""
    parsed = parse_fn(resp.text)
    cache.put(cik, cache_key, fdate, form, parsed)
    return parsed, f"SEC {form} ({fdate})"


def _build_cef_metric_dict(
    nport: Mapping[str, Any],
    nport_src: str,
    ncen: Mapping[str, Any],
    ncen_src: str,
    ncsr: Mapping[str, Any],
    ncsr_src: str,
    *,
    current_yield: float | None,
    current_discount: float | None,
) -> dict[str, tuple[CellValue, str]]:
    out: dict[str, tuple[CellValue, str]] = {}
    if "leverage_pct" in nport:
        out["Leverage %"] = (float(nport["leverage_pct"]), nport_src)

    mgmt_fee = ncen.get("management_fee_pct")
    if isinstance(mgmt_fee, (int, float)):
        out["Management Fee %"] = (float(mgmt_fee), ncen_src)
        if current_discount is not None and current_discount < 0:
            drag = round(float(mgmt_fee) / abs(current_discount), 4)
            out["Post-Discount Fee Drag"] = (drag, "Derived (Fee / Discount)")
        out["Term-Fund Pull-to-Par Uplift"] = (
            "0.00% (Perpetual)",
            ncen_src or "Derived",
        )

    cov = ncsr.get("distribution_coverage")
    if isinstance(cov, (int, float)):
        out["Distribution Coverage"] = (float(cov), ncsr_src)
        if current_yield is not None and current_yield > 0:
            out["Covered Yield"] = (
                round(current_yield * float(cov), 4),
                "Derived (Yield × Coverage)",
            )
    if "roc_pct" in ncsr:
        out["ROC %"] = (float(ncsr["roc_pct"]), ncsr_src)
    if "unii_to_annual_dist" in ncsr:
        out["UNII / Annual Distribution"] = (
            float(ncsr["unii_to_annual_dist"]),
            ncsr_src,
        )
    return out


def fetch_sec_cef_metrics(
    cef_symbols: Collection[str],
    *,
    current_yields: Mapping[str, float] | None = None,
    current_discounts: Mapping[str, float] | None = None,
    cache_path: Path = Path(DEFAULT_SEC_CACHE_DB),
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, dict[str, tuple[CellValue, str]]]:
    """Fetch sponsor-agnostic SEC NPORT-P, N-CEN, and N-CSR metrics for CEFs.

    Args:
        cef_symbols: Collection of uppercase CEF ticker symbols.
        current_yields: Optional mapping of symbol to current dividend yield decimal.
        current_discounts: Optional mapping of symbol to ``(P - NAV) / NAV``.
        cache_path: Path to SQLite cache for parsed SEC filings.
        sec_user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving progress messages.

    Returns:
        Nested mapping ``symbol -> {metric_name: (value, source_label)}``.
    """
    unique = sorted({s.strip().upper() for s in cef_symbols if s.strip()})
    if not unique:
        return {}
    client = session or requests.Session()
    ticker_map = fetch_sec_ticker_map(sec_user_agent, session=client)
    headers = {"User-Agent": sec_user_agent}
    yields_map = current_yields or {}
    discounts_map = current_discounts or {}
    results: dict[str, dict[str, tuple[CellValue, str]]] = {}

    with SecFilingCache(cache_path) as cache:
        for sym in unique:
            cik = ticker_map.get(sym)
            if not cik:
                continue
            if on_progress:
                on_progress(f"  Fetching SEC NPORT-P / N-CEN / N-CSR for CEF {sym}...")
            try:
                sub = client.get(
                    SEC_SUBMISSIONS_URL.format(cik=cik), headers=headers, timeout=20
                )
            except requests.RequestException:
                continue
            if not sub.ok:
                continue
            recent = (sub.json().get("filings") or {}).get("recent") or {}

            nport_f = _latest_filing_by_forms(recent, ("NPORT-P", "N-PORT"))
            ncen_f = _latest_filing_by_forms(recent, ("N-CEN",))
            ncsr_f = _latest_filing_by_forms(recent, ("N-CSRS", "N-CSR"))

            nport, nport_src = (
                _fetch_cached_sec_doc(
                    cik,
                    nport_f,
                    cache,
                    parse_nport_leverage,
                    strip_xsl_prefix=True,
                    headers=headers,
                    client=client,
                    on_progress=on_progress,
                )
                if nport_f
                else ({}, "")
            )
            ncen, ncen_src = (
                _fetch_cached_sec_doc(
                    cik,
                    ncen_f,
                    cache,
                    parse_ncen_fees,
                    strip_xsl_prefix=True,
                    headers=headers,
                    client=client,
                    on_progress=on_progress,
                )
                if ncen_f
                else ({}, "")
            )
            ncsr, ncsr_src = (
                _fetch_cached_sec_doc(
                    cik,
                    ncsr_f,
                    cache,
                    parse_ncsr_distributions,
                    strip_xsl_prefix=False,
                    headers=headers,
                    client=client,
                    on_progress=on_progress,
                )
                if ncsr_f
                else ({}, "")
            )
            results[sym] = _build_cef_metric_dict(
                nport,
                nport_src,
                ncen,
                ncen_src,
                ncsr,
                ncsr_src,
                current_yield=yields_map.get(sym),
                current_discount=discounts_map.get(sym),
            )
    return results
