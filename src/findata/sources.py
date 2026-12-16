"""Structured public data sources used by the portfolio collector."""

import datetime as dt
import urllib.error

SEC_COMPANIES = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SOFR_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json"

# Exact concepts only: never substitute a related, but different, accounting measure.
CONCEPTS = {
    "earnings": ("NetIncomeLoss", "duration"),
    "cash_flow": ("NetCashProvidedByUsedInOperatingActivities", "duration"),
    "total_assets": ("Assets", "instant"),
    "total_liabilities": ("Liabilities", "instant"),
    "stockholders_equity": ("StockholdersEquity", "instant"),
}
ELIGIBLE_ASSETS = {"COMMON", "COMMON STOCK", "EQUITY", "BDC"}
EXCHANGES = {"NYSE": "NYSE", "NASDAQ": "NASDAQ"}


def issuer_map(document):
    """Build an exchange-qualified map and discard ambiguous matches."""
    fields = document["fields"]
    indexes = [fields.index(key) for key in ("cik", "ticker", "exchange")]
    matches = {}
    for entry in document["data"]:
        cik, ticker, exchange = (entry[i] for i in indexes)
        key = (str(ticker).upper(), str(exchange).upper())
        matches.setdefault(key, set()).add(int(cik))
    return {key: next(iter(ciks)) for key, ciks in matches.items() if len(ciks) == 1}


def select_fact(document, concept, period_type, today):
    """Select a recent USD fact by reporting end, period length, then filing date."""
    entries = (
        document.get("facts", {})
        .get("us-gaap", {})
        .get(concept, {})
        .get("units", {})
        .get("USD", [])
    )
    candidates = []
    for fact in entries:
        try:
            if fact["form"] not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
                continue
            end = dt.date.fromisoformat(fact["end"])
            filed = dt.date.fromisoformat(fact["filed"])
            if end > today or filed > today or filed < end:
                continue
            start = dt.date.fromisoformat(fact["start"]) if "start" in fact else None
            days = (end - start).days + 1 if start else 0
            if period_type == "duration" and not 45 <= days <= 400:
                continue
            if period_type == "instant" and start:
                continue
            if isinstance(fact["val"], bool) or not isinstance(
                fact["val"], (int, float)
            ):
                continue
            candidates.append((end, -days, filed, fact.get("accn", ""), fact))
        except KeyError, ValueError, TypeError:
            continue
    if not candidates:
        return None
    _, _, _, _, fact = max(candidates, key=lambda item: item[:4])
    age = (today - dt.date.fromisoformat(fact["end"])).days
    return {
        "value": fact["val"],
        "unit": "USD",
        "asof": fact["end"],
        "status": "Stale"
        if age > (460 if fact["form"].startswith("10-K") else 180)
        else "Reported; issuer match",
        "accession": fact.get("accn", ""),
        "notes": f"us-gaap:{concept}; {fact.get('start', 'instant')} to {fact['end']}; "
        f"{fact['form']} filed {fact['filed']}; issuer-level",
    }


def collect_sec_facts(rows, user_agent, fetch, today=None):
    """Fetch issuer-level SEC facts, failing closed on transient source errors."""
    today = today or dt.datetime.now(dt.UTC).date()
    mapping = issuer_map(fetch(SEC_COMPANIES, user_agent=user_agent))
    results = {}
    cache = {}
    for row in rows:
        exchange = EXCHANGES.get(row["exchange"].upper())
        key = (row["ticker"].upper(), exchange)
        if row["asset"].upper() not in ELIGIBLE_ASSETS or key not in mapping:
            continue
        cik = mapping[key]
        if cik not in cache:
            try:
                cache[cik] = fetch(SEC_FACTS.format(cik=cik), user_agent=user_agent)
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
                cache[cik] = {}
        facts = {}
        for metric, (concept, period) in CONCEPTS.items():
            item = select_fact(cache[cik], concept, period, today)
            if item:
                accession = item.pop("accession").replace("-", "")
                item["source"] = (
                    f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/"
                    if accession
                    else SEC_FACTS.format(cik=cik)
                )
                facts[metric] = item
        results[row["key"]] = facts
    return results


def collect_sofr(fetch):
    """Fetch the latest published overnight SOFR with its effective date."""
    item = fetch(SOFR_URL)["refRates"][0]
    date = dt.date.fromisoformat(item["effectiveDate"])
    value = item["percentRate"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Invalid SOFR rate")
    return {"value": value, "asof": date.isoformat(), "source": SOFR_URL}
