"""AI-assisted SEC 10-Q and 8-K earnings release extractor via ``agy`` CLI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeGuard

import requests

from findata.holdings import CellValue
from findata.nav import DEFAULT_SEC_USER_AGENT, fetch_sec_ticker_map
from findata.sec_bdc import (
    DEFAULT_SEC_CACHE_DB,
    SEC_ARCHIVE_URL,
    SEC_SUBMISSIONS_URL,
    SecFilingCache,
    _strip_html,
)

AI_CACHE_VERSION = "ai-v2"
DEFAULT_AGY_BIN = "/Users/kent/.zsh/bin/agy"

_EXCERPT_KEYWORDS: tuple[str, ...] = (
    "non-accrual",
    "nonaccrual",
    "first lien",
    "first-lien",
    "paid-in-kind",
    "pik",
    "fee waiver",
    "waived",
    "incentive fee",
    "spillover",
    "undistributed",
    "excise tax",
    "risk rating",
    "internal rating",
    "investment rating",
    "performance rating",
    "credit quality",
    "grade 3",
    "category 3",
    "rating 3",
    "rating 4",
    "portfolio companies",
    "dividend payable",
    "distribution payable",
)

_EX99_NAME_RE = re.compile(
    r"(?:ex(?:hibit)?[-_]?99|99[-_.]?[12]|earnings|press|release|supplemental|presentation)",
    re.IGNORECASE,
)

_MDA_START_RE = re.compile(
    r"item\s+2\.?\s+management.{0,12}discussion\s+and\s+analysis",
    re.IGNORECASE,
)

_AI_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "non_accruals_fv_pct": {"type": ["number", "null"]},
        "non_accruals_fv_quote": {"type": ["string", "null"]},
        "non_accruals_cost_pct": {"type": ["number", "null"]},
        "non_accruals_cost_quote": {"type": ["string", "null"]},
        "first_lien_pct": {"type": ["number", "null"]},
        "first_lien_quote": {"type": ["string", "null"]},
        "portfolio_company_count": {"type": ["integer", "null"]},
        "portfolio_company_quote": {"type": ["string", "null"]},
        "pik_pct_of_income": {"type": ["number", "null"]},
        "pik_quote": {"type": ["string", "null"]},
        "fee_waivers_text": {"type": ["string", "null"]},
        "fee_waivers_quote": {"type": ["string", "null"]},
        "uti_spillover_per_share": {"type": ["number", "null"]},
        "uti_spillover_quote": {"type": ["string", "null"]},
        "watchlist_trend": {"type": ["string", "null"]},
        "watchlist_quote": {"type": ["string", "null"]},
        "dividend_pay_date": {"type": ["string", "null"]},
        "dividend_pay_date_quote": {"type": ["string", "null"]},
    },
    "required": [
        "non_accruals_fv_pct",
        "non_accruals_fv_quote",
        "non_accruals_cost_pct",
        "non_accruals_cost_quote",
        "first_lien_pct",
        "first_lien_quote",
        "portfolio_company_count",
        "portfolio_company_quote",
        "pik_pct_of_income",
        "pik_quote",
        "fee_waivers_text",
        "fee_waivers_quote",
        "uti_spillover_per_share",
        "uti_spillover_quote",
        "watchlist_trend",
        "watchlist_quote",
        "dividend_pay_date",
        "dividend_pay_date_quote",
    ],
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ALNUM_WS_RE = re.compile(r"[^a-z0-9]+")


def resolve_agy_bin(explicit: str | None = None) -> str | None:
    """Locate the ``agy`` CLI executable if installed."""
    if explicit:
        return explicit if Path(explicit).is_file() else shutil.which(explicit)
    found = shutil.which("agy")
    if found:
        return found
    if Path(DEFAULT_AGY_BIN).is_file():
        return DEFAULT_AGY_BIN
    return None


def _normalize_for_quote_check(text: str) -> str:
    return _ALNUM_WS_RE.sub(" ", text.lower()).strip()


def quote_appears_in_source(quote: str | None, source_text: str) -> bool:
    """Verify a model-cited quote appears verbatim (ignoring punctuation/case)."""
    if not isinstance(quote, str):
        return False
    norm_quote = _normalize_for_quote_check(quote)
    if len(norm_quote) < 8:
        return False
    return norm_quote in _normalize_for_quote_check(source_text)


def _slice_mda_section(text_10q: str) -> str:
    """Return the 10-Q starting at Item 2 (MD&A) to skip the SOI & TOC."""
    matches = list(_MDA_START_RE.finditer(text_10q))
    if not matches:
        return text_10q
    # The last occurrence skips the Table of Contents entry.
    pos = matches[-1].start()
    if pos > len(text_10q) * 0.9:
        return text_10q
    return text_10q[pos:]


def _keyword_windows(text: str, max_chars: int) -> str:
    lower = text.lower()
    spans: list[tuple[int, int]] = []
    for kw in _EXCERPT_KEYWORDS:
        start_pos = 0
        for _ in range(5):
            idx = lower.find(kw, start_pos)
            if idx == -1:
                break
            spans.append((max(0, idx - 400), min(len(text), idx + 900)))
            start_pos = idx + 900
    spans.sort()
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1] + 50:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    buf: list[str] = []
    used = 0
    for s, e in merged:
        chunk = text[s:e]
        if used + len(chunk) > max_chars:
            break
        buf.append(chunk)
        used += len(chunk)
    return "\n...\n".join(buf)


def extract_relevant_excerpts(
    text_8k: str,
    text_10q: str,
    *,
    max_8k_chars: int = 45000,
    max_10q_chars: int = 32000,
) -> str:
    """Build a bounded, high-signal excerpt bundle from 8-K exhibits and 10-Q MD&A.

    Args:
        text_8k: Plain text of the Item 2.02 8-K Exhibit 99.1/99.2 releases.
        text_10q: Plain text of the latest 10-Q/10-K filing.
        max_8k_chars: Maximum characters kept from the 8-K releases.
        max_10q_chars: Maximum characters kept from MD&A keyword windows.

    Returns:
        Combined excerpt text suitable for an extraction prompt.
    """
    parts: list[str] = []
    if text_8k:
        parts.append(
            "=== 8-K EARNINGS RELEASE & EXHIBITS ===\n" + text_8k[:max_8k_chars]
        )
    if text_10q:
        mda_text = _slice_mda_section(text_10q)
        windows = _keyword_windows(mda_text, max_10q_chars)
        if windows:
            parts.append("=== 10-Q / 10-K MD&A EXCERPTS ===\n" + windows)
    return "\n\n".join(parts)


def _is_num(val: Any) -> TypeGuard[int | float]:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def validate_ai_extraction(
    payload: Mapping[str, Any],
    source_text: str,
) -> dict[str, CellValue]:
    """Validate model output against verbatim source quotes and sanity bounds.

    Args:
        payload: Structured JSON dict returned by ``agy``.
        source_text: The exact excerpt text supplied to the model.

    Returns:
        Dictionary of verified rubric metric names to normalized values.
    """
    verified: dict[str, CellValue] = {}

    def _check_pct(
        val_key: str,
        quote_key: str,
        metric: str,
        low: float,
        high: float,
    ) -> None:
        val = payload.get(val_key)
        if not _is_num(val):
            return
        if not quote_appears_in_source(payload.get(quote_key), source_text):
            return
        num = float(val)
        if low <= num <= high:
            verified[metric] = round(num / 100.0, 4)

    _check_pct(
        "non_accruals_fv_pct",
        "non_accruals_fv_quote",
        "Non-Accruals (% Fair Value)",
        0.0,
        25.0,
    )
    _check_pct(
        "non_accruals_cost_pct",
        "non_accruals_cost_quote",
        "Non-Accruals (% Cost)",
        0.0,
        35.0,
    )
    _check_pct(
        "first_lien_pct",
        "first_lien_quote",
        "First-Lien %",
        30.0,
        100.0,
    )
    _check_pct(
        "pik_pct_of_income",
        "pik_quote",
        "PIK % of Total Investment Income",
        0.0,
        50.0,
    )

    cos = payload.get("portfolio_company_count")
    if (
        isinstance(cos, int)
        and not isinstance(cos, bool)
        and 15 <= cos <= 1000
        and quote_appears_in_source(payload.get("portfolio_company_quote"), source_text)
    ):
        verified["Average Position Size %"] = round(1.0 / cos, 4)

    uti = payload.get("uti_spillover_per_share")
    if (
        _is_num(uti)
        and 0.0 <= float(uti) <= 20.0
        and quote_appears_in_source(payload.get("uti_spillover_quote"), source_text)
    ):
        verified["UTI / Spillover per Share"] = round(float(uti), 4)

    waivers = payload.get("fee_waivers_text")
    if (
        isinstance(waivers, str)
        and waivers.strip()
        and len(waivers.strip()) <= 80
        and quote_appears_in_source(payload.get("fee_waivers_quote"), source_text)
    ):
        verified["Fee Waivers / Hurdle Offset"] = waivers.strip()

    watchlist = payload.get("watchlist_trend")
    if (
        isinstance(watchlist, str)
        and watchlist.strip()
        and len(watchlist.strip()) <= 80
        and quote_appears_in_source(payload.get("watchlist_quote"), source_text)
    ):
        verified["Watchlist Trend (Ratings 3–5)"] = watchlist.strip()

    pay_dt = payload.get("dividend_pay_date")
    if (
        isinstance(pay_dt, str)
        and _DATE_RE.match(pay_dt.strip())
        and quote_appears_in_source(payload.get("dividend_pay_date_quote"), source_text)
    ):
        verified["Dividend Date"] = pay_dt.strip()

    return verified


def _build_extraction_prompt(symbol: str, excerpts: str) -> str:
    return (
        f"You are extracting factual BDC metrics for ticker {symbol} strictly from "
        "the SEC filing excerpts below. Never guess, infer, or use outside knowledge. "
        "If a metric is not explicitly stated in the excerpts, return null for both "
        "the value and its quote.\n\n"
        "Field rules:\n"
        "- non_accruals_fv_pct: percentage of total portfolio at FAIR VALUE on "
        "non-accrual for the MOST RECENT quarter (e.g. 0.7 for 0.7%). Do NOT confuse "
        "with weighted average yield.\n"
        "- non_accruals_cost_pct: percentage of total portfolio at AMORTIZED COST on "
        "non-accrual for the MOST RECENT quarter.\n"
        "- first_lien_pct: percentage of portfolio at fair value in first-lien senior "
        "secured debt (e.g. 88.5 for 88.5%).\n"
        "- portfolio_company_count: total number of portfolio companies (integer).\n"
        "- pik_pct_of_income: PIK interest/dividend income as a percentage of total "
        "investment income for the most recent quarter (compute from stated dollars "
        "only if both PIK and total investment income are explicitly quoted).\n"
        "- fee_waivers_text: concise summary of management/incentive fee waivers for "
        'the most recent quarter (e.g. "$0 (None)" or "$1.2M waived").\n'
        "- uti_spillover_per_share: undistributed taxable income / spillover in USD "
        "per share (e.g. 0.35).\n"
        "- watchlist_trend: concise summary of internal risk ratings 3-5 (or lower "
        'ratings) vs prior quarter (e.g. "Stable (5.1% vs 5.0%)" or '
        '"Ratings 3-5: 4.2%").\n'
        "- dividend_pay_date: most recently declared regular quarterly dividend "
        "payment date in YYYY-MM-DD format.\n"
        "- Every *_quote MUST be a short verbatim substring copied directly from the "
        "excerpts below.\n\n"
        f"{excerpts}"
    )


def run_agy_extraction(
    symbol: str,
    excerpts: str,
    *,
    agy_bin: str,
    timeout_seconds: int = 90,
) -> dict[str, Any] | None:
    """Invoke ``agy`` in headless print mode with enforced JSON schema output."""
    prompt = _build_extraction_prompt(symbol, excerpts)
    cmd = [
        agy_bin,
        "-p",
        prompt,
        "--disable-slash-commands",
        "--effort",
        "low",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(_AI_SCHEMA),
        "--print-timeout",
        f"{timeout_seconds}s",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds + 15,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(envelope, dict):
        return None
    structured = envelope.get("structured_output")
    if isinstance(structured, dict):
        return structured
    raw_resp = envelope.get("response")
    if isinstance(raw_resp, str):
        try:
            parsed = json.loads(raw_resp)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def _find_latest_filings(
    recent: Mapping[str, Any],
) -> tuple[tuple[str, str, str, str] | None, tuple[str, str] | None]:
    f10q: tuple[str, str, str, str] | None = None
    f8k: tuple[str, str] | None = None
    forms = recent.get("form") or []
    items_list = recent.get("items") or []
    for i, form in enumerate(forms):
        if f10q is None and form in ("10-Q", "10-K"):
            f10q = (
                str(form),
                str(recent["accessionNumber"][i]),
                str(recent["primaryDocument"][i]),
                str(recent["filingDate"][i]),
            )
        if f8k is None and form == "8-K":
            items = str(items_list[i]) if i < len(items_list) else ""
            if "2.02" in items:
                f8k = (
                    str(recent["accessionNumber"][i]),
                    str(recent["filingDate"][i]),
                )
        if f10q is not None and f8k is not None:
            break
    return f10q, f8k


def _fetch_8k_exhibit_text(
    cik: str,
    acc: str,
    headers: Mapping[str, str],
    client: requests.Session,
) -> str:
    acc_nodash = acc.replace("-", "")
    idx_url = (
        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_nodash}/index.json"
    )
    try:
        idx_resp = client.get(idx_url, headers=headers, timeout=15)
    except requests.RequestException:
        return ""
    if not idx_resp.ok:
        return ""
    items = (idx_resp.json().get("directory") or {}).get("item") or []
    candidates: list[tuple[int, int, str]] = []
    for item in items:
        name = str(item.get("name") or "")
        low = name.lower()
        if not low.endswith((".htm", ".html")) or "index" in low:
            continue
        if re.match(r"^r\d+\.htm", low):
            continue
        size = int(item.get("size") or 0)
        priority = 1 if _EX99_NAME_RE.search(name) else 0
        candidates.append((priority, size, name))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    # Include up to 2 Exhibit 99.x HTML/text documents (e.g., 99.1 release + 99.2 supp).
    exhibit_texts: list[str] = []
    for _, _, doc_name in candidates[:2]:
        url = SEC_ARCHIVE_URL.format(cik_int=int(cik), acc=acc_nodash, doc=doc_name)
        try:
            resp = client.get(url, headers=headers, timeout=25)
        except requests.RequestException:
            continue
        if resp.ok:
            exhibit_texts.append(_strip_html(resp.text))
    return "\n\n".join(exhibit_texts)


def _fetch_10q_text(
    cik: str,
    f10q: tuple[str, str, str, str],
    headers: Mapping[str, str],
    client: requests.Session,
) -> str:
    _, acc, doc, _ = f10q
    url = SEC_ARCHIVE_URL.format(cik_int=int(cik), acc=acc.replace("-", ""), doc=doc)
    try:
        resp = client.get(url, headers=headers, timeout=30)
    except requests.RequestException:
        return ""
    return _strip_html(resp.text) if resp.ok else ""


def _fetch_recent_submissions(
    cik: str,
    headers: Mapping[str, str],
    client: requests.Session,
) -> Mapping[str, Any] | None:
    try:
        sub = client.get(
            SEC_SUBMISSIONS_URL.format(cik=cik), headers=headers, timeout=20
        )
    except requests.RequestException:
        return None
    if not sub.ok:
        return None
    recent = (sub.json().get("filings") or {}).get("recent")
    return recent if isinstance(recent, dict) else None


def _extract_single_bdc_ai(
    sym: str,
    cik: str,
    *,
    cache: SecFilingCache,
    agy_bin: str,
    headers: Mapping[str, str],
    client: requests.Session,
    on_progress: Callable[[str], None] | None,
) -> dict[str, tuple[CellValue, str]]:
    recent = _fetch_recent_submissions(cik, headers, client)
    if recent is None:
        return {}
    f10q, f8k = _find_latest_filings(recent)
    if f10q is None and f8k is None:
        return {}

    acc_10q = f10q[1] if f10q else "none"
    acc_8k = f8k[0] if f8k else "none"
    fdate = (f8k[1] if f8k else "") or (f10q[3] if f10q else "")
    cache_key = f"{AI_CACHE_VERSION}:{acc_10q}:{acc_8k}"
    cached = cache.get(cik, cache_key)
    if cached is not None:
        if on_progress:
            on_progress(f"  AI cache hit for {sym} ({len(cached)} metrics, {fdate})")
        return {
            k: (v, f"SEC 10-Q/8-K ({fdate}, agy AI cached)") for k, v in cached.items()
        }

    if on_progress:
        on_progress(f"  Running agy AI extraction on {sym} 10-Q + 8-K ({fdate})...")
    text_8k = _fetch_8k_exhibit_text(cik, acc_8k, headers, client) if f8k else ""
    text_10q = _fetch_10q_text(cik, f10q, headers, client) if f10q else ""
    excerpts = extract_relevant_excerpts(text_8k, text_10q)
    if not excerpts:
        return {}

    raw_ai = run_agy_extraction(sym, excerpts, agy_bin=agy_bin)
    if raw_ai is None:
        if on_progress:
            on_progress(f"  agy AI extraction returned no JSON for {sym}")
        return {}

    verified = validate_ai_extraction(raw_ai, excerpts)
    cache.put(cik, cache_key, fdate, "10-Q+8-K-AI", verified)
    if on_progress:
        on_progress(
            f"  Verified {len(verified)} AI metrics for {sym}: "
            f"{', '.join(sorted(verified))}"
        )
    return {k: (v, f"SEC 10-Q/8-K ({fdate}, agy AI)") for k, v in verified.items()}


def fetch_ai_bdc_metrics(
    bdc_symbols: list[str],
    *,
    cache_path: Path = Path(DEFAULT_SEC_CACHE_DB),
    sec_user_agent: str = DEFAULT_SEC_USER_AGENT,
    agy_bin: str | None = None,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, dict[str, tuple[CellValue, str]]]:
    """Run cached ``agy`` AI extraction on each BDC's latest 10-Q and 8-K release.

    Results are cached in SQLite keyed by ``(cik, 10q_acc, 8k_acc)`` so AI is
    only invoked once per quarterly filing per BDC.

    Args:
        bdc_symbols: List of uppercase BDC ticker symbols.
        cache_path: Path to SQLite SEC filing cache.
        sec_user_agent: Descriptive User-Agent header required by SEC EDGAR.
        agy_bin: Optional explicit path to the ``agy`` binary.
        session: Optional requests session for HTTP calls.
        on_progress: Optional callback receiving progress messages.

    Returns:
        Nested mapping ``symbol -> {metric_name: (value, source_label)}``.
    """
    resolved_agy = resolve_agy_bin(agy_bin)
    if not resolved_agy:
        if on_progress:
            on_progress("agy CLI not found; skipping AI 10-Q/8-K extraction.")
        return {}

    client = session or requests.Session()
    ticker_map = fetch_sec_ticker_map(sec_user_agent, session=client)
    headers = {"User-Agent": sec_user_agent}
    results: dict[str, dict[str, tuple[CellValue, str]]] = {}

    with SecFilingCache(cache_path) as cache:
        for sym in sorted({s.strip().upper() for s in bdc_symbols if s.strip()}):
            cik = ticker_map.get(sym)
            if not cik:
                continue
            extracted = _extract_single_bdc_ai(
                sym,
                cik,
                cache=cache,
                agy_bin=resolved_agy,
                headers=headers,
                client=client,
                on_progress=on_progress,
            )
            if extracted:
                results[sym] = extracted
    return results
