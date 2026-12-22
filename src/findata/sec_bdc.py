"""SEC EDGAR XBRL + cached 10-Q/10-K extractor for BDCs and credit issuers."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

import requests

from findata.holdings import CellValue
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_sec_ticker_map

DEFAULT_SEC_CACHE_DB = "~/.local/state/findata/sec_cache.sqlite3"
SEC_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc}/{doc}"

_CACHE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sec_filing_cache (
    cik TEXT NOT NULL,
    accession TEXT NOT NULL,
    filing_date TEXT NOT NULL,
    form TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    PRIMARY KEY (cik, accession)
);
"""

_SENT = r"(?:(?!\.\s).)"
_NA_FV_RE = re.compile(
    rf"non-?accrual{_SENT}{{0,180}}?"
    r"(?:comprised|represented|were|was|totaled|accounted for)"
    rf"{_SENT}{{0,80}}?(\d{{1,2}}(?:\.\d+)?)\s*%{_SENT}{{0,80}}?fair\s+value",
    re.IGNORECASE,
)
_NA_FV_ALT_RE = re.compile(
    rf"(\d{{1,2}}(?:\.\d+)?)\s*%{_SENT}{{0,70}}?"
    rf"(?:total|portfolio|investments){_SENT}{{0,50}}?"
    rf"fair\s+value{_SENT}{{0,80}}?non-?accrual",
    re.IGNORECASE,
)
_NA_COST_RE = re.compile(
    rf"non-?accrual{_SENT}{{0,240}}?(\d{{1,2}}(?:\.\d+)?)\s*%{_SENT}{{0,30}}?"
    r"(?:amortized\s+cost|at\s+cost|of\s+(?:the\s+|our\s+)?(?:total\s+)?cost)",
    re.IGNORECASE,
)
_FIRST_LIEN_PCT_RE = re.compile(
    rf"(\d{{2}}(?:\.\d+)?)\s*%\s+(?:of{_SENT}{{0,60}}?)?first[\s-]lien",
    re.IGNORECASE,
)
_FIRST_LIEN_ALT_RE = re.compile(
    rf"first[\s-]lien{_SENT}{{0,100}}?(?:represented|comprised|accounted for|was|were)"
    rf"{_SENT}{{0,50}}?(\d{{2}}(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_PORTFOLIO_COS_RE = re.compile(
    r"(\d{2,3})\s+portfolio\s+companies",
    re.IGNORECASE,
)


class SecFilingCache:
    """SQLite cache storing parsed 10-Q/10-K metrics per ``(cik, accession)``."""

    def __init__(self, path: Path) -> None:
        """Open or initialize the SEC filing parse cache."""
        self.path = path.expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.executescript(_CACHE_SCHEMA_SQL)
        self._conn.commit()
        os.chmod(self.path, 0o600)

    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()

    def __enter__(self) -> SecFilingCache:
        """Return cache for context-manager usage."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close cache on context-manager exit."""
        self.close()

    def get(self, cik: str, accession: str) -> dict[str, Any] | None:
        """Return cached parsed metrics for ``(cik, accession)``, or ``None``."""
        cur = self._conn.execute(
            "SELECT metrics_json FROM sec_filing_cache WHERE cik = ? AND accession = ?",
            (cik, accession),
        )
        row = cur.fetchone()
        if not row:
            return None
        return dict(json.loads(str(row[0])))

    def put(
        self,
        cik: str,
        accession: str,
        filing_date: str,
        form: str,
        metrics: Mapping[str, Any],
    ) -> None:
        """Persist parsed metrics for ``(cik, accession)``."""
        self._conn.execute(
            "INSERT OR REPLACE INTO sec_filing_cache "
            "(cik, accession, filing_date, form, metrics_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (cik, accession, filing_date, form, json.dumps(dict(metrics))),
        )
        self._conn.commit()


def _duration_days(item: Mapping[str, Any]) -> int | None:
    start = str(item.get("start") or "")
    end = str(item.get("end") or "")
    if len(start) < 10 or len(end) < 10:
        return None
    try:
        return (date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])).days
    except ValueError:
        return None


def _is_valid_xbrl_item(item: Mapping[str, Any], quarterly_only: bool) -> bool:
    if item.get("form") not in ("10-Q", "10-K"):
        return False
    val = item.get("val")
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    if not item.get("end"):
        return False
    if quarterly_only:
        days = _duration_days(item)
        return days is not None and 70 <= days <= 110
    return True


def _latest_xbrl_fact(
    us_gaap: Mapping[str, Any],
    tags: tuple[str, ...],
    unit_key: str,
    *,
    quarterly_only: bool = False,
) -> tuple[float, str] | None:
    best: tuple[str, str, float] | None = None
    for tag in tags:
        entry = us_gaap.get(tag)
        if not isinstance(entry, dict):
            continue
        for item in (entry.get("units") or {}).get(unit_key) or []:
            if not _is_valid_xbrl_item(item, quarterly_only):
                continue
            cand = (str(item["end"]), str(item.get("filed") or ""), float(item["val"]))
            if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                best = cand
    return (best[2], best[0]) if best is not None else None


def _extract_pik(
    us_gaap: Mapping[str, Any],
    period_end: str,
) -> float | None:
    combined = _latest_xbrl_fact(
        us_gaap,
        ("InterestAndDividendIncomeOperatingPaidInKind",),
        "USD",
        quarterly_only=True,
    )
    if combined is not None and combined[1] == period_end:
        return combined[0]

    total = 0.0
    found = False
    for tag in (
        "InterestIncomeOperatingPaidInKind",
        "DividendIncomeOperatingPaidInKind",
        "PaidInKindInterest",
    ):
        fact = _latest_xbrl_fact(us_gaap, (tag,), "USD", quarterly_only=True)
        if fact is not None and fact[1] == period_end:
            total += fact[0]
            found = True
    return total if found else None


def extract_issuer_asset_coverage(facts: Mapping[str, Any]) -> tuple[float, str] | None:
    """Compute or extract SEC XBRL issuer asset coverage ratio.

    Args:
        facts: Parsed SEC EDGAR ``companyfacts`` JSON payload.

    Returns:
        Tuple of ``(asset_coverage_ratio, period_end)`` (e.g. ``1.82`` = 182%)
        or ``None``.
    """
    us_gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    direct = _latest_xbrl_fact(
        us_gaap,
        ("InvestmentCompanySeniorSecurityIndebtednessAssetCoverageRatio",),
        "pure",
    )
    if direct is not None and direct[0] > 0:
        return round(direct[0], 2), direct[1]

    assets = _latest_xbrl_fact(us_gaap, ("Assets",), "USD")
    liab = _latest_xbrl_fact(us_gaap, ("Liabilities",), "USD")
    debt = _latest_xbrl_fact(
        us_gaap, ("DebtInstrumentCarryingAmount", "LongTermDebt"), "USD"
    )
    if assets and liab and debt and debt[0] > 0:
        other_liab = max(liab[0] - debt[0], 0.0)
        ratio = (assets[0] - other_liab) / debt[0]
        if ratio > 0:
            return round(ratio, 2), assets[1]
    return None


def extract_bdc_xbrl_metrics(
    facts: Mapping[str, Any],
    *,
    regular_div_per_share: float | None = None,
) -> dict[str, tuple[CellValue, str]]:
    """Extract quarterly BDC metrics from SEC EDGAR ``companyfacts`` XBRL.

    Args:
        facts: Parsed SEC EDGAR ``companyfacts`` JSON payload.
        regular_div_per_share: Optional quarterly base dividend per share.

    Returns:
        Mapping of rubric metric name to ``(value, source_label)``.
    """
    us_gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    metrics: dict[str, tuple[CellValue, str]] = {}

    nii = _latest_xbrl_fact(
        us_gaap,
        (
            "NetInvestmentIncome",
            "InvestmentIncomeNet",
            "InvestmentIncomeOperatingAfterExpenseAndTax",
        ),
        "USD",
        quarterly_only=True,
    )
    shares = _latest_xbrl_fact(
        us_gaap,
        ("WeightedAverageNumberOfSharesOutstandingBasic",),
        "shares",
        quarterly_only=True,
    ) or _latest_xbrl_fact(
        us_gaap,
        ("WeightedAverageNumberOfSharesOutstandingBasic",),
        "shares",
    )
    gross_inc = _latest_xbrl_fact(
        us_gaap,
        ("GrossInvestmentIncomeOperating", "InvestmentIncomeOperating"),
        "USD",
        quarterly_only=True,
    )

    if nii and shares and shares[0] > 0:
        nii_ps = round(nii[0] / shares[0], 4)
        src = f"SEC XBRL GAAP NII ({nii[1]})"
        metrics["Normalized Core NII / Share"] = (nii_ps, src)
        if regular_div_per_share and regular_div_per_share > 0:
            metrics["Normalized Core NII Coverage"] = (
                round(nii_ps / regular_div_per_share, 4),
                src,
            )

        pik = _extract_pik(us_gaap, nii[1])
        if pik is not None and gross_inc and gross_inc[0] > 0:
            metrics["PIK % of Total Investment Income"] = (
                round(pik / gross_inc[0], 4),
                f"SEC XBRL ({nii[1]})",
            )
        if pik is not None and regular_div_per_share and regular_div_per_share > 0:
            ex_pik_ps = (nii[0] - pik) / shares[0]
            metrics["Ex-PIK Cash NII Coverage"] = (
                round(ex_pik_ps / regular_div_per_share, 4),
                f"SEC XBRL ({nii[1]})",
            )

    mgmt_waived = _latest_xbrl_fact(
        us_gaap, ("InvestmentCompanyManagementFeeWaived",), "USD", quarterly_only=True
    )
    inc_waived = _latest_xbrl_fact(
        us_gaap, ("InvestmentCompanyIncentiveFeeWaived",), "USD", quarterly_only=True
    )
    if mgmt_waived is not None or inc_waived is not None:
        total_waived = (mgmt_waived[0] if mgmt_waived else 0.0) + (
            inc_waived[0] if inc_waived else 0.0
        )
        end_dt = (mgmt_waived or inc_waived or (0.0, ""))[1]
        label = "$0 (None)" if total_waived == 0 else f"${total_waived:,.0f}"
        metrics["Fee Waivers / Hurdle Offset"] = (label, f"SEC XBRL ({end_dt})")

    equity = _latest_xbrl_fact(us_gaap, ("StockholdersEquity",), "USD")
    debt = _latest_xbrl_fact(
        us_gaap, ("LongTermDebt", "DebtInstrumentCarryingAmount"), "USD"
    )
    cash = _latest_xbrl_fact(
        us_gaap, ("CashAndCashEquivalentsAtCarryingValue", "Cash"), "USD"
    )
    if equity and equity[0] > 0 and debt:
        cash_val = cash[0] if cash and cash[1] == debt[1] else 0.0
        net_lev = round(max(debt[0] - cash_val, 0.0) / equity[0], 2)
        metrics["Net Debt / Equity"] = (net_lev, f"SEC XBRL ({debt[1]})")

    asset_cov = extract_issuer_asset_coverage(facts)
    if asset_cov is not None:
        metrics["Issuer Asset Coverage"] = (asset_cov[0], f"SEC XBRL ({asset_cov[1]})")
    return metrics


def _strip_html(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"&(?:nbsp|#160|#8220|#8221|#8217|amp);", " ", text)
    return re.sub(r"\s+", " ", text)


def _match_pct(
    text: str,
    patterns: tuple[re.Pattern[str], ...],
    low: float,
    high: float,
    *,
    reject_yield: bool = False,
) -> float | None:
    for pat in patterns:
        match = pat.search(text)
        if not match:
            continue
        if reject_yield and "yield" in match.group(0).lower():
            continue
        pct = float(match.group(1))
        if low <= pct <= high:
            return round(pct / 100.0, 4)
    return None


def extract_bdc_filing_text_metrics(html: str) -> dict[str, float]:
    """Extract high-precision non-accrual, first-lien, and granularity metrics.

    Explicitly ignores yield/interest-rate sentences and returns only values
    that pass sanity bounds so uncertain fields remain ``NA``.

    Args:
        html: Raw HTML string of a BDC's latest 10-Q or 10-K filing.

    Returns:
        Dictionary of extracted decimal metrics.
    """
    text = _strip_html(html)
    out: dict[str, float] = {}

    na_fv = _match_pct(text, (_NA_FV_RE, _NA_FV_ALT_RE), 0.0, 25.0, reject_yield=True)
    if na_fv is not None:
        out["Non-Accruals (% Fair Value)"] = na_fv

    na_cost = _match_pct(text, (_NA_COST_RE,), 0.0, 35.0, reject_yield=True)
    if na_cost is not None:
        out["Non-Accruals (% Cost)"] = na_cost

    first_lien = _match_pct(text, (_FIRST_LIEN_PCT_RE, _FIRST_LIEN_ALT_RE), 30.0, 100.0)
    if first_lien is not None:
        out["First-Lien %"] = first_lien

    cos_match = _PORTFOLIO_COS_RE.search(text)
    if cos_match and 20 <= int(cos_match.group(1)) <= 1000:
        out["Average Position Size %"] = round(1.0 / int(cos_match.group(1)), 4)

    return out


def derive_bdc_tier_and_target(
    *,
    coverage: float | None,
    non_accruals_fv: float | None,
    pik_pct: float | None,
    roe: float | None,
    net_leverage: float | None,
    nav: float | None,
    single_b_yield: float | None,
) -> dict[str, tuple[CellValue, str]]:
    """Derive preliminary BDC Tier (1–4) and ST Target Price from rubric rules.

    Args:
        coverage: Quarterly NII / regular dividend coverage ratio.
        non_accruals_fv: Non-accruals as a decimal of portfolio fair value.
        pik_pct: PIK income as a decimal of total investment income.
        roe: Annualized multi-year ROE decimal.
        net_leverage: Net debt-to-equity ratio.
        nav: Latest NAV per share.
        single_b_yield: Latest ICE BofA Single-B effective yield (decimal).

    Returns:
        Dictionary containing ``BDC Tier (1–4)`` and ``Short-Term Target Price``
        when enough inputs exist.
    """
    if coverage is None and non_accruals_fv is None and roe is None:
        return {}

    red_flag = (
        (coverage is not None and coverage < 0.95)
        or (non_accruals_fv is not None and non_accruals_fv > 0.025)
        or (pik_pct is not None and pik_pct > 0.10)
    )
    tier1 = (
        not red_flag
        and (coverage is not None and coverage >= 1.05)
        and (non_accruals_fv is None or non_accruals_fv < 0.015)
        and (roe is None or roe >= 0.08)
    )
    tier2 = (
        not red_flag
        and (coverage is None or coverage >= 0.98)
        and (net_leverage is None or net_leverage <= 1.35)
    )

    if tier1:
        tier_label, base_mult = "Tier 1", 1.00
    elif tier2:
        tier_label, base_mult = "Tier 2", 0.90
    else:
        tier_label, base_mult = "Tier 3/4", 0.75

    out: dict[str, tuple[CellValue, str]] = {
        "BDC Tier (1–4)": (tier_label, "Derived (BDC Buzz Rubric)")
    }
    if nav is not None and nav > 0:
        stress_adj = (
            -0.05 if (single_b_yield is not None and single_b_yield >= 0.08) else 0.0
        )
        target = round(nav * (base_mult + stress_adj), 2)
        out["Short-Term Target Price"] = (target, "Derived (BDC Buzz Heuristic)")
    return out


def _fetch_cached_filing_metrics(
    cik: str,
    cache: SecFilingCache,
    user_agent: str,
    client: requests.Session,
    on_progress: Callable[[str], None] | None,
) -> tuple[dict[str, float], str]:
    headers = {"User-Agent": user_agent}
    try:
        sub_resp = client.get(
            SEC_SUBMISSIONS_URL.format(cik=cik), headers=headers, timeout=20
        )
    except requests.RequestException:
        return {}, ""
    if not sub_resp.ok:
        return {}, ""
    recent = (sub_resp.json().get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    for i, form in enumerate(forms):
        if form not in ("10-Q", "10-K"):
            continue
        acc = str(recent["accessionNumber"][i])
        doc = str(recent["primaryDocument"][i])
        fdate = str(recent["filingDate"][i])
        cached = cache.get(cik, acc)
        if cached is not None:
            return {
                k: float(v) for k, v in cached.items()
            }, f"SEC {form} ({fdate}, cached)"
        if on_progress:
            on_progress(f"  Downloading {form} ({fdate}) for CIK {cik}...")
        url = SEC_ARCHIVE_URL.format(
            cik_int=int(cik), acc=acc.replace("-", ""), doc=doc
        )
        try:
            doc_resp = client.get(url, headers=headers, timeout=30)
        except requests.RequestException:
            return {}, ""
        if not doc_resp.ok:
            return {}, ""
        parsed = extract_bdc_filing_text_metrics(doc_resp.text)
        cache.put(cik, acc, fdate, str(form), parsed)
        return parsed, f"SEC {form} ({fdate})"
    return {}, ""


def _fetch_company_facts(
    cik: str,
    headers: Mapping[str, str],
    client: requests.Session,
) -> dict[str, Any] | None:
    try:
        fr = client.get(
            SEC_COMPANY_FACTS_URL.format(cik=cik), headers=headers, timeout=20
        )
    except requests.RequestException:
        return None
    if not fr.ok:
        return None
    facts = fr.json()
    return facts if isinstance(facts, dict) else None


def fetch_sec_credit_metrics(
    bdc_symbols: Mapping[str, float | None],
    issuer_tickers: Mapping[str, str],
    *,
    cache_path: Path = Path(DEFAULT_SEC_CACHE_DB),
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, dict[str, tuple[CellValue, str]]]:
    """Fetch SEC XBRL + cached 10-Q metrics for BDCs and fixed-income issuers.

    Args:
        bdc_symbols: Mapping of uppercase BDC symbol to quarterly regular dividend.
        issuer_tickers: Mapping of preferred/note symbol to parent issuer ticker.
        cache_path: Path to SQLite cache for parsed 10-Q/10-K HTML metrics.
        sec_user_agent: Descriptive User-Agent header required by SEC EDGAR.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving progress messages.

    Returns:
        Nested mapping ``symbol -> {metric_name: (value, source_label)}``.
    """
    client = session or requests.Session()
    ticker_map = fetch_sec_ticker_map(sec_user_agent, session=client)
    headers = {"User-Agent": sec_user_agent}
    results: dict[str, dict[str, tuple[CellValue, str]]] = {}

    with SecFilingCache(cache_path) as cache:
        for sym, reg_div in sorted(bdc_symbols.items()):
            cik = ticker_map.get(sym)
            if not cik:
                continue
            if on_progress:
                on_progress(f"  Fetching SEC XBRL & 10-Q metrics for BDC {sym}...")
            facts = _fetch_company_facts(cik, headers, client)
            if facts is None:
                continue
            sym_metrics = extract_bdc_xbrl_metrics(facts, regular_div_per_share=reg_div)
            text_vals, text_src = _fetch_cached_filing_metrics(
                cik, cache, sec_user_agent, client, on_progress
            )
            for k, v in text_vals.items():
                sym_metrics[k] = (v, text_src)
            results[sym] = sym_metrics

    for sym, parent_ticker in sorted(issuer_tickers.items()):
        cik = ticker_map.get(parent_ticker.upper())
        facts = _fetch_company_facts(cik, headers, client) if cik else None
        cov = extract_issuer_asset_coverage(facts) if facts is not None else None
        if cov is not None:
            results.setdefault(sym, {})["Issuer Asset Coverage"] = (
                cov[0],
                f"SEC XBRL {parent_ticker} ({cov[1]})",
            )
    return results
