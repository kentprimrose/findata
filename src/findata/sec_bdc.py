"""SEC EDGAR XBRL + cached 10-Q/10-K extractor for BDCs and credit issuers."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import requests

from findata.holdings import CellValue
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_sec_ticker_map

DEFAULT_SEC_CACHE_DB = "~/.local/state/findata/sec_cache.sqlite3"
SEC_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc}/{doc}"
BDC_PARSE_CACHE_VERSION = "v2"
BDC_OVERRIDES_TAB_NAME = "BDC Overrides"
BDC_OVERRIDES_HEADERS: list[str] = ["Symbol", "Metric", "Value", "Notes"]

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
    rf"first[\s-]lien{_SENT}{{0,100}}?"
    r"(?:represented|comprised|accounted for|was|were|\()"
    rf"{_SENT}{{0,30}}?(\d{{2}}(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_PORTFOLIO_COS_RE = re.compile(
    r"(\d{2,3})\s+(?:portfolio\s+companies|issuers)",
    re.IGNORECASE,
)
_SPILLOVER_RE = re.compile(
    r"(?:spillover|undistributed\s+taxable\s+(?:income|earnings))"
    rf"{_SENT}{{0,80}}?\$\s*(\d+(?:\.\d+)?)\s*per\s+share",
    re.IGNORECASE,
)
_PCT_TOKEN_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")

_DEBT_TAGS: tuple[str, ...] = (
    "LongTermDebt",
    "DebtInstrumentCarryingAmount",
    "LinesOfCreditCurrent",
    "LineOfCredit",
    "SeniorLongTermNotes",
    "SecuredDebt",
    "NotesPayable",
    "LongTermDebtFairValue",
    "SecuritiesSoldUnderAgreementsToRepurchase",
)


class _HtmlTableParser(HTMLParser):
    """Lightweight stdlib HTML table extractor."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._cur_table: list[list[str]] | None = None
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag == "table":
            self._cur_table = []
        elif tag == "tr" and self._cur_table is not None:
            self._cur_row = []
        elif tag in ("td", "th") and self._cur_row is not None:
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cur_cell is not None:
            if self._cur_row is not None:
                self._cur_row.append(" ".join("".join(self._cur_cell).split()))
            self._cur_cell = None
        elif tag == "tr" and self._cur_row is not None:
            if self._cur_table is not None and any(self._cur_row):
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif tag == "table" and self._cur_table is not None:
            if self._cur_table:
                self.tables.append(self._cur_table)
            self._cur_table = None

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)


class SecFilingCache:
    """SQLite cache storing parsed filing metrics per ``(cik, accession)``."""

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


def _is_valid_xbrl_item(
    item: Mapping[str, Any],
    *,
    min_days: int | None,
    max_days: int | None,
) -> bool:
    if item.get("form") not in ("10-Q", "10-K"):
        return False
    val = item.get("val")
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    if not item.get("end"):
        return False
    if min_days is not None and max_days is not None:
        days = _duration_days(item)
        return days is not None and min_days <= days <= max_days
    return True


def _latest_xbrl_fact(
    us_gaap: Mapping[str, Any],
    tags: tuple[str, ...],
    unit_key: str,
    *,
    quarterly_only: bool = False,
    min_days: int | None = None,
    max_days: int | None = None,
) -> tuple[float, str] | None:
    if quarterly_only:
        min_days, max_days = 70, 110
    best: tuple[str, str, float] | None = None
    for tag in tags:
        entry = us_gaap.get(tag)
        if not isinstance(entry, dict):
            continue
        for item in (entry.get("units") or {}).get(unit_key) or []:
            if not _is_valid_xbrl_item(item, min_days=min_days, max_days=max_days):
                continue
            cand = (str(item["end"]), str(item.get("filed") or ""), float(item["val"]))
            if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                best = cand
    return (best[2], best[0]) if best is not None else None


def _extract_pik_for_window(
    us_gaap: Mapping[str, Any],
    period_end: str,
    min_days: int,
    max_days: int,
) -> float | None:
    combined = _latest_xbrl_fact(
        us_gaap,
        ("InterestAndDividendIncomeOperatingPaidInKind",),
        "USD",
        min_days=min_days,
        max_days=max_days,
    )
    if combined is not None and combined[1] == period_end:
        return combined[0]

    total = 0.0
    found = False
    for tag in (
        "InterestIncomeOperatingPaidInKind",
        "DividendIncomeOperatingPaidInKind",
    ):
        fact = _latest_xbrl_fact(
            us_gaap, (tag,), "USD", min_days=min_days, max_days=max_days
        )
        if fact is not None and fact[1] == period_end:
            total += fact[0]
            found = True
    if found:
        return total

    fallback = _latest_xbrl_fact(
        us_gaap, ("PaidInKindInterest",), "USD", min_days=min_days, max_days=max_days
    )
    if fallback is not None and fallback[1] == period_end:
        return fallback[0]
    return None


def _extract_fee_waivers(us_gaap: Mapping[str, Any]) -> tuple[str, str] | None:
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
        return label, f"SEC XBRL ({end_dt})"

    gross_exp = _latest_xbrl_fact(
        us_gaap, ("InvestmentIncomeInvestmentExpense",), "USD", quarterly_only=True
    )
    net_exp = _latest_xbrl_fact(
        us_gaap,
        ("InvestmentCompanyExpenseAfterReductionOfFeeWaiverAndReimbursement",),
        "USD",
        quarterly_only=True,
    )
    if gross_exp and net_exp and gross_exp[1] == net_exp[1]:
        diff = max(gross_exp[0] - net_exp[0], 0.0)
        label = "$0 (None)" if diff < 1.0 else f"${diff:,.0f}"
        return label, f"SEC XBRL ({gross_exp[1]})"
    return None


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
    debt = _latest_xbrl_fact(us_gaap, _DEBT_TAGS, "USD")
    if assets and liab and debt and debt[0] > 0:
        other_liab = max(liab[0] - debt[0], 0.0)
        ratio = (assets[0] - other_liab) / debt[0]
        if ratio > 0:
            return round(ratio, 2), assets[1]
    return None


def _populate_pik_metrics(
    us_gaap: Mapping[str, Any],
    nii_val: float,
    nii_end: str,
    shares_val: float,
    gross_inc: tuple[float, str] | None,
    regular_div_per_share: float | None,
    metrics: dict[str, tuple[CellValue, str]],
) -> None:
    # Prefer quarterly PIK; fall back to matching YTD window if BDC reports YTD-only.
    q_pik = _extract_pik_for_window(us_gaap, nii_end, 70, 110)
    if q_pik is not None:
        if gross_inc and gross_inc[0] > 0:
            metrics["PIK % of Total Investment Income"] = (
                round(q_pik / gross_inc[0], 4),
                f"SEC XBRL ({nii_end})",
            )
        if regular_div_per_share and regular_div_per_share > 0:
            ex_pik_ps = (nii_val - q_pik) / shares_val
            metrics["Ex-PIK Cash NII Coverage"] = (
                round(ex_pik_ps / regular_div_per_share, 4),
                f"SEC XBRL ({nii_end})",
            )
        return

    ytd_pik = _extract_pik_for_window(us_gaap, nii_end, 170, 375)
    ytd_gross = _latest_xbrl_fact(
        us_gaap,
        ("GrossInvestmentIncomeOperating", "InvestmentIncomeOperating"),
        "USD",
        min_days=170,
        max_days=375,
    )
    if (
        ytd_pik is not None
        and ytd_gross
        and ytd_gross[0] > 0
        and ytd_gross[1] == nii_end
    ):
        pik_pct = round(ytd_pik / ytd_gross[0], 4)
        metrics["PIK % of Total Investment Income"] = (
            pik_pct,
            f"SEC XBRL YTD ({nii_end})",
        )
        if regular_div_per_share and regular_div_per_share > 0 and gross_inc:
            est_q_pik = gross_inc[0] * pik_pct
            ex_pik_ps = (nii_val - est_q_pik) / shares_val
            metrics["Ex-PIK Cash NII Coverage"] = (
                round(ex_pik_ps / regular_div_per_share, 4),
                f"SEC XBRL YTD PIK ({nii_end})",
            )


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
        _populate_pik_metrics(
            us_gaap,
            nii[0],
            nii[1],
            shares[0],
            gross_inc,
            regular_div_per_share,
            metrics,
        )

    waiver = _extract_fee_waivers(us_gaap)
    if waiver is not None:
        metrics["Fee Waivers / Hurdle Offset"] = waiver

    equity = _latest_xbrl_fact(us_gaap, ("StockholdersEquity",), "USD")
    debt = _latest_xbrl_fact(us_gaap, _DEBT_TAGS, "USD")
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


def _extract_first_lien_from_tables(tables: list[list[list[str]]]) -> float | None:
    for tbl in tables:
        if len(tbl) > 35:
            continue
        flat = " ".join(" ".join(r) for r in tbl).lower()
        if "first lien" not in flat and "first-lien" not in flat:
            continue
        if "spread" in flat or "maturity" in flat:
            continue
        for row in tbl:
            label = row[0].lower() if row else ""
            if "first lien" not in label and "first-lien" not in label:
                continue
            for cell in row[1:]:
                m = _PCT_TOKEN_RE.search(cell)
                if m:
                    pct = float(m.group(1))
                    if 35.0 <= pct <= 100.0:
                        return round(pct / 100.0, 4)
    return None


def _extract_watchlist_from_tables(tables: list[list[list[str]]]) -> str | None:
    for tbl in tables:
        if not (4 <= len(tbl) <= 18):
            continue
        flat = " ".join(" ".join(r) for r in tbl).lower()
        if not any(
            k in flat for k in ("risk rating", "internal rating", "investment rating")
        ):
            continue
        rating_pcts: dict[int, list[float]] = {}
        for row in tbl:
            if not row:
                continue
            head = row[0].strip()
            m_rat = re.match(
                r"^(?:rating\s*|grade\s*|category\s*)?([345])\b", head, re.I
            )
            if not m_rat:
                continue
            pcts = [
                float(pm.group(1))
                for cell in row[1:]
                for pm in _PCT_TOKEN_RE.finditer(cell)
                if 0.0 <= float(pm.group(1)) <= 100.0
            ]
            if pcts:
                rating_pcts[int(m_rat.group(1))] = pcts
        if rating_pcts:
            cur_sum = sum(vals[0] for vals in rating_pcts.values())
            if all(len(vals) >= 2 for vals in rating_pcts.values()):
                prior_sum = sum(vals[1] for vals in rating_pcts.values())
                diff = round(cur_sum - prior_sum, 1)
                trend = (
                    "Rising" if diff > 0.5 else ("Falling" if diff < -0.5 else "Stable")
                )
                return f"{trend} ({cur_sum:.1f}% vs {prior_sum:.1f}%)"
            return f"Ratings 3-5: {cur_sum:.1f}%"
    return None


def extract_bdc_filing_text_metrics(html: str) -> dict[str, CellValue]:
    """Extract high-precision non-accrual, first-lien, UTI, and watchlist metrics.

    Args:
        html: Raw HTML string of a BDC's latest 10-Q or 10-K filing.

    Returns:
        Dictionary of extracted metrics (omitting uncertain values).
    """
    text = _strip_html(html)
    parser = _HtmlTableParser()
    parser.feed(html)
    out: dict[str, CellValue] = {}

    na_fv = _match_pct(text, (_NA_FV_RE, _NA_FV_ALT_RE), 0.0, 25.0, reject_yield=True)
    if na_fv is not None:
        out["Non-Accruals (% Fair Value)"] = na_fv

    na_cost = _match_pct(text, (_NA_COST_RE,), 0.0, 35.0, reject_yield=True)
    if na_cost is not None:
        out["Non-Accruals (% Cost)"] = na_cost

    first_lien = _extract_first_lien_from_tables(parser.tables) or _match_pct(
        text, (_FIRST_LIEN_PCT_RE, _FIRST_LIEN_ALT_RE), 35.0, 100.0
    )
    if first_lien is not None:
        out["First-Lien %"] = first_lien

    cos_match = _PORTFOLIO_COS_RE.search(text)
    if cos_match and 20 <= int(cos_match.group(1)) <= 1000:
        out["Average Position Size %"] = round(1.0 / int(cos_match.group(1)), 4)

    uti_match = _SPILLOVER_RE.search(text)
    if uti_match:
        uti = float(uti_match.group(1))
        if 0.0 < uti <= 20.0:
            out["UTI / Spillover per Share"] = round(uti, 4)

    watchlist = _extract_watchlist_from_tables(parser.tables)
    if watchlist is not None:
        out["Watchlist Trend (Ratings 3–5)"] = watchlist

    return out


def _metric_float(
    metrics: Mapping[str, tuple[CellValue, str]],
    key: str,
) -> float | None:
    item = metrics.get(key)
    if not item:
        return None
    val = item[0]
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def derive_ex_pik_coverage(
    metrics: dict[str, tuple[CellValue, str]],
) -> bool:
    """Derive ``Ex-PIK Cash NII Coverage`` from GAAP NII coverage and PIK %.

    Uses the conservative approximation ``coverage * (1 - pik_pct)`` whenever
    ``Ex-PIK Cash NII Coverage`` is absent or ``"NA"`` while both
    ``Normalized Core NII Coverage`` and ``PIK % of Total Investment Income``
    are numeric.

    Args:
        metrics: Mutable per-symbol metric dict ``metric -> (value, source)``.

    Returns:
        ``True`` if ``Ex-PIK Cash NII Coverage`` was derived and inserted.
    """
    existing = _metric_float(metrics, "Ex-PIK Cash NII Coverage")
    if existing is not None:
        return False
    cov = _metric_float(metrics, "Normalized Core NII Coverage")
    pik_pct = _metric_float(metrics, "PIK % of Total Investment Income")
    if cov is None or pik_pct is None or cov <= 0 or pik_pct < 0:
        return False
    ex_pik_cov = round(cov * max(0.0, 1.0 - pik_pct), 4)
    src = metrics["PIK % of Total Investment Income"][1]
    metrics["Ex-PIK Cash NII Coverage"] = (ex_pik_cov, f"Derived ({src})")
    return True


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
) -> tuple[dict[str, CellValue], str]:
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
    for i, form in enumerate(recent.get("form") or []):
        if form not in ("10-Q", "10-K"):
            continue
        acc = str(recent["accessionNumber"][i])
        cache_key = f"{BDC_PARSE_CACHE_VERSION}:{acc}"
        doc = str(recent["primaryDocument"][i])
        fdate = str(recent["filingDate"][i])
        cached = cache.get(cik, cache_key)
        if cached is not None:
            return cached, f"SEC {form} ({fdate}, cached)"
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
        cache.put(cik, cache_key, fdate, str(form), parsed)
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


def parse_bdc_overrides_rows(
    rows: Sequence[Sequence[str]],
) -> dict[str, dict[str, tuple[CellValue, str]]]:
    """Parse manual entries from the ``BDC Overrides`` tab.

    Numeric strings (including ``$`` / ``%`` / ``,``) are converted to floats
    (with ``%`` values scaled to decimals so spreadsheet formatting matches).

    Args:
        rows: Raw rows read from the ``BDC Overrides`` tab.

    Returns:
        Nested mapping ``symbol -> {metric_name: (value, source_label)}``.
    """
    if len(rows) < 2:
        return {}
    header = [" ".join(c.split()) for c in rows[0]]
    idx = {name: i for i, name in enumerate(header)}
    if not {"Symbol", "Metric", "Value"}.issubset(idx):
        return {}

    def _cell(row: Sequence[str], col: str) -> str:
        pos = idx.get(col)
        if pos is None or pos >= len(row):
            return ""
        return row[pos].strip()

    overrides: dict[str, dict[str, tuple[CellValue, str]]] = {}
    for row in rows[1:]:
        sym = _cell(row, "Symbol").upper()
        metric = _cell(row, "Metric")
        raw_val = _cell(row, "Value")
        notes = _cell(row, "Notes")
        if not sym or not metric or not raw_val:
            continue
        parsed_val: CellValue = raw_val
        is_pct = raw_val.endswith("%")
        cleaned = raw_val.replace("$", "").replace(",", "").replace("%", "").strip()
        try:
            num = float(cleaned)
            parsed_val = round(num / 100.0, 6) if is_pct else num
        except ValueError:
            parsed_val = raw_val
        src = f"BDC Overrides ({notes})" if notes else "BDC Overrides (Manual)"
        overrides.setdefault(sym, {})[metric] = (parsed_val, src)
    return overrides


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
