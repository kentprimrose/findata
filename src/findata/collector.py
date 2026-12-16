"""Collect a conservative briefing handoff in Google Sheets."""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from findata.sources import collect_sec_facts, collect_sofr

SHEETS = "https://sheets.googleapis.com/v4/spreadsheets/"
HEADERS = [
    "Ticker",
    "Status",
    "Exchange",
    "Asset class",
    "Series or identifier",
    "As of",
    "Active",
]
METRICS = [
    "close",
    "previous_close",
    "change",
    "volume",
    "52_week_high",
    "52_week_low",
    "market_cap",
    "regular_payout",
    "distribution_frequency",
    "next_ex_date",
    "next_payment_date",
    "nav",
    "expense_ratio",
    "leverage",
    "earnings",
    "cash_flow",
    "total_assets",
    "total_liabilities",
    "stockholders_equity",
    "coverage",
    "coupon",
    "call_terms",
    "maturity",
    "latest_sec_filing",
    "stock_analysis_link",
]


_last_sec_request = 0.0


def request(url, *, token=None, body=None, user_agent="findata/0.1"):
    """Request a JSON resource."""
    global _last_sec_request
    if urllib.parse.urlparse(url).hostname in ("www.sec.gov", "data.sec.gov"):
        time.sleep(max(0, 0.12 - (time.monotonic() - _last_sec_request)))
        _last_sec_request = time.monotonic()
    headers = {"User-Agent": user_agent}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    with urllib.request.urlopen(
        urllib.request.Request(url, data=data, headers=headers), timeout=30
    ) as response:
        return json.load(response)


class Sheets:
    """Small Sheets REST client using an externally supplied access token."""

    def __init__(self, spreadsheet, token):
        """Initialize the spreadsheet client."""
        self.base = SHEETS + urllib.parse.quote(spreadsheet, safe="")
        self.token = token

    def get(self, suffix=""):
        """Read spreadsheet metadata or values."""
        return request(self.base + suffix, token=self.token)

    def values(self, name):
        """Read a range."""
        return self.get("/values/" + urllib.parse.quote(name, safe="")).get(
            "values", []
        )

    def formula_values(self, name):
        """Read formulas as entered, including formulas displaying an empty string."""
        return self.get(
            "/values/"
            + urllib.parse.quote(name, safe="")
            + "?valueRenderOption=FORMULA"
        ).get("values", [])

    def post(self, suffix, body):
        """Submit a Sheets API batch request."""
        return request(self.base + suffix, token=self.token, body=body)


def parse_tracking(values):
    """Validate the Tracking control block and active universe."""
    control = {
        str(row[0]).strip().lower(): str(row[1]).strip()
        for row in values[:4]
        if len(row) >= 2
    }
    if control.get("state", "").upper() not in ("READY", "PARTIAL") or not control.get(
        "revision"
    ):
        raise ValueError("Tracking state must be READY or PARTIAL with a revision")
    if len(values) < 6 or values[5][:7] != HEADERS:
        raise ValueError(
            "Tracking headers must be in row 6 and match the documented layout"
        )
    rows = []
    seen = set()
    for raw in values[6:]:
        if not any(raw):
            continue
        row = (raw + [""] * 7)[:7]
        ticker, status, exchange, asset, identifier, asof, active = [
            str(x).strip() for x in row
        ]
        if (
            active.upper() not in ("TRUE", "FALSE")
            or status.upper() not in ("HOLDING", "WATCH")
            or not ticker
        ):
            raise ValueError(f"Invalid tracking row: {row!r}")
        dt.date.fromisoformat(asof)
        key = (identifier or f"{exchange}:{ticker}").upper()
        if key in seen:
            raise ValueError(f"Duplicate instrument identity: {key}")
        seen.add(key)
        rows.append(
            dict(
                ticker=ticker,
                status=status.upper(),
                exchange=exchange,
                asset=asset,
                identifier=identifier,
                asof=asof,
                active=active.upper() == "TRUE",
                key=key,
            )
        )
    count = len([row for row in rows if row["active"]])
    if not count or int(control.get("expected active count", "-1")) != count:
        raise ValueError("Tracking active count is empty or inconsistent")
    normalized = json.dumps([control, rows], sort_keys=True, separators=(",", ":"))
    return control, rows, hashlib.sha256(normalized.encode()).hexdigest()


def sec_filings(rows, user_agent):
    """Find recent filings; an issuer match is not security identification."""
    matches = {}
    try:
        companies = request(
            "https://www.sec.gov/files/company_tickers.json", user_agent=user_agent
        )
        ticker_map = {item["ticker"].upper(): item for item in companies.values()}
        for row in rows:
            item = ticker_map.get(row["ticker"].upper())
            if not item:
                continue
            cik = int(item["cik_str"])
            try:
                submissions = request(
                    f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
                    user_agent=user_agent,
                )
                recent = submissions["filings"]["recent"]
                if recent["accessionNumber"]:
                    accession = recent["accessionNumber"][0].replace("-", "")
                    doc = urllib.parse.quote(recent["primaryDocument"][0])
                    matches[row["key"]] = {
                        "value": recent["form"][0],
                        "date": recent["filingDate"][0],
                        "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{doc}",
                        "issuer": item["title"],
                    }
            except OSError, ValueError, KeyError, IndexError:
                continue
    except OSError, ValueError, KeyError:
        pass
    return matches


def tab_title(row):
    """Make a deterministic title without conflating symbols or share classes."""
    prefix = re.sub(r"[^A-Za-z0-9_-]", "-", row["ticker"])[:70] or "instrument"
    return f"{prefix}-{hashlib.sha256(row['key'].encode()).hexdigest()[:8]}"


def payload(row, run_id, filing, now, facts=None):
    """Create metric rows, recording gaps instead of invented financial facts."""
    facts = facts or {}
    rows = [
        ["Instrument ID", row["key"]],
        ["Ticker", row["ticker"]],
        ["Classification", row["status"]],
        ["Run ID", run_id],
        ["Refreshed UTC", now],
        ["Coverage", "PARTIAL"],
        [],
        [
            "Metric key",
            "Value",
            "Unit",
            "As of",
            "Status",
            "Source",
            "Checked at",
            "Notes",
        ],
    ]
    attrs = {
        "close": "price",
        "previous_close": "closeyest",
        "change": "change",
        "volume": "volume",
        "52_week_high": "high52",
        "52_week_low": "low52",
        "market_cap": "marketcap",
    }
    safe = (
        re.fullmatch(r"[A-Za-z0-9.\-]+", row["ticker"])
        and row["exchange"].upper() in ("NYSE", "NASDAQ", "NYSEARCA")
        and row["asset"].upper()
        in ("COMMON", "COMMON STOCK", "EQUITY", "ETF", "BDC", "CEF")
    )
    for metric in METRICS:
        if metric in attrs and safe:
            symbol = f"{row['exchange'].upper()}:{row['ticker'].upper()}"
            rows.append(
                [
                    metric,
                    f'=IFERROR(GOOGLEFINANCE("{symbol}","{attrs[metric]}"),"Unavailable")',
                    "",
                    "",
                    "Live formula; verify timestamp",
                    "Google Finance",
                    now,
                    "May be delayed; price is not necessarily a session close",
                ]
            )
        elif metric in facts:
            fact = facts[metric]
            rows.append(
                [
                    metric,
                    fact["value"],
                    fact["unit"],
                    fact["asof"],
                    fact["status"],
                    fact["source"],
                    now,
                    fact["notes"],
                ]
            )
        elif metric == "stock_analysis_link" and safe:
            section = "etf" if row["asset"].upper() == "ETF" else "stocks"
            url = f"https://stockanalysis.com/{section}/{row['ticker'].lower()}/"
            rows.append(
                [
                    metric,
                    url,
                    "",
                    "",
                    "Unverified link",
                    "Stock Analysis",
                    now,
                    "For manual research; confirm the instrument",
                ]
            )
        elif metric == "latest_sec_filing" and filing:
            rows.append(
                [
                    metric,
                    filing["value"],
                    "",
                    filing["date"],
                    "Issuer match",
                    filing["url"],
                    now,
                    "Issuer filing; verify identity and relevance",
                ]
            )
        else:
            rows.append(
                [
                    metric,
                    "",
                    "",
                    "",
                    "Unavailable",
                    "",
                    now,
                    "Source or verified identity not available",
                ]
            )
    return rows


def main(argv=None):  # noqa: C901
    """Run one collection and publication cycle."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--spreadsheet",
        default="1R9opx1eSEqw-bSp_WYAMXFCpE6_1azRcCoE6sqpJN1M",
        help="Google spreadsheet ID",
    )
    parser.add_argument(
        "--tracking-mode",
        choices=("schwab", "tracking"),
        default="schwab",
        help="Input layout (default: schwab tracker)",
    )
    parser.add_argument("--state", default="findata.sqlite3", help="SQLite state path")
    parser.add_argument(
        "--sec-user-agent",
        required=True,
        help="SEC identification, e.g. 'Name email@example.com'",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        token = (
            os.environ.get("GOOGLE_ACCESS_TOKEN")
            or subprocess.check_output(
                ["gcloud", "auth", "application-default", "print-access-token"],
                text=True,
            ).strip()
        )
        sheet = Sheets(args.spreadsheet, token)
        if args.tracking_mode == "schwab":
            from findata.schwab import run_schwab

            return run_schwab(
                sheet, args.spreadsheet, args.state, args.sec_user_agent, args.dry_run
            )
        metadata = sheet.get("?fields=sheets.properties")
        titles = {
            s["properties"]["title"]: s["properties"]["sheetId"]
            for s in metadata["sheets"]
        }
        if "Tracking" not in titles or "Index" not in titles:
            raise ValueError("Spreadsheet must contain Tracking and Index tabs")
        tracking = sheet.values("'Tracking'!A1:G1000")
        control, rows, digest = parse_tracking(tracking)
        with sqlite3.connect(args.state) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS accepted "
                "(spreadsheet TEXT PRIMARY KEY, rows TEXT NOT NULL)"
            )
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT rows FROM accepted WHERE spreadsheet=?", (args.spreadsheet,)
            ).fetchone()
            if control["state"].upper() == "PARTIAL" and old:
                current = {r["key"] for r in rows if r["active"]}
                if any(
                    r["active"] and r["key"] not in current for r in json.loads(old[0])
                ):
                    raise ValueError(
                        "Partial tracking list omitted an accepted active instrument"
                    )
            if control["state"].upper() == "PARTIAL" and not old:
                raise ValueError(
                    "Cannot accept a partial list without a prior accepted list"
                )
            active = [r for r in rows if r["active"]]
            filings = sec_filings(active, args.sec_user_agent)
            facts = collect_sec_facts(active, args.sec_user_agent, request)
            try:
                sofr = collect_sofr(request)
            except OSError, ValueError, KeyError, IndexError, TypeError:
                sofr = None
            if parse_tracking(sheet.values("'Tracking'!A1:G1000"))[2] != digest:
                raise ValueError(
                    "Tracking changed during collection; publication aborted"
                )
            run_id = str(uuid.uuid4())
            now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
            if args.dry_run:
                print(
                    json.dumps(
                        {
                            "revision": control["revision"],
                            "instruments": len(active),
                            "sec_matches": len(filings),
                            "instruments_with_facts": sum(
                                bool(x) for x in facts.values()
                            ),
                            "sofr_available": sofr is not None,
                            "status": "PARTIAL",
                        }
                    )
                )
                return 0
            # Refuse to overwrite an unrelated tab.
            for row in active:
                title = tab_title(row)
                if title in titles:
                    header = sheet.values(f"'{title}'!A1:B1")
                    if not header or header[0][:2] != ["Instrument ID", row["key"]]:
                        raise ValueError(f"Tab identity conflict: {title}")
            missing = [r for r in active if tab_title(r) not in titles]
            if missing:
                sheet.post(
                    ":batchUpdate",
                    {
                        "requests": [
                            {"addSheet": {"properties": {"title": tab_title(r)}}}
                            for r in missing
                        ]
                    },
                )
            summary = [
                ["Status", "IN_PROGRESS"],
                ["Run ID", run_id],
                ["Input revision", control["revision"]],
                ["Started UTC", now],
                ["Expected active", len(active)],
            ]
            sheet.post(
                "/values:batchUpdate",
                {
                    "valueInputOption": "RAW",
                    "data": [{"range": "'Index'!A1:B5", "values": summary}],
                },
            )
            data: list[dict[str, Any]] = [
                {
                    "range": f"'{tab_title(r)}'!A1:H{8 + len(METRICS)}",
                    "values": payload(
                        r, run_id, filings.get(r["key"]), now, facts.get(r["key"])
                    ),
                }
                for r in active
            ]
            formulas = []
            for block in data:
                for offset, metric_row in enumerate(block["values"]):
                    if (
                        offset >= 8
                        and len(metric_row) > 1
                        and str(metric_row[1]).startswith("=IFERROR(GOOGLEFINANCE(")
                    ):
                        formulas.append(
                            {
                                "range": block["range"].split("!")[0]
                                + f"!B{offset + 1}",
                                "values": [[metric_row[1]]],
                            }
                        )
                        metric_row[1] = ""
            sheet.post("/values:batchUpdate", {"valueInputOption": "RAW", "data": data})
            if formulas:
                sheet.post(
                    "/values:batchUpdate",
                    {"valueInputOption": "USER_ENTERED", "data": formulas},
                )
            if parse_tracking(sheet.values("'Tracking'!A1:G1000"))[2] != digest:
                raise ValueError(
                    "Tracking changed during publication; Index remains IN_PROGRESS"
                )
            for row in active:
                header = sheet.values(f"'{tab_title(row)}'!A1:B4")
                if (
                    len(header) < 4
                    or header[0][:2] != ["Instrument ID", row["key"]]
                    or header[2][:2] != ["Classification", row["status"]]
                    or header[3][:2] != ["Run ID", run_id]
                ):
                    raise ValueError(
                        "Ticker read-back failed; Index remains IN_PROGRESS"
                    )
            index = [
                [
                    "Instrument ID",
                    "Ticker",
                    "Classification",
                    "As of",
                    "Tab",
                    "Run ID",
                    "Coverage",
                ]
            ] + [
                [
                    r["key"],
                    r["ticker"],
                    r["status"],
                    r["asof"],
                    tab_title(r),
                    run_id,
                    "PARTIAL",
                ]
                for r in active
            ]
            rate_rows = [
                ["Reference rate", "Value", "Unit", "As of", "Source", "Checked at"],
                [
                    "Overnight SOFR",
                    sofr["value"] if sofr else "",
                    "%",
                    sofr["asof"] if sofr else "",
                    sofr["source"] if sofr else "Unavailable",
                    now,
                ],
            ]
            sheet.post(
                "/values:batchUpdate",
                {
                    "valueInputOption": "RAW",
                    "data": [{"range": "'Index'!I1:N2", "values": rate_rows}],
                },
            )
            sheet.post("/values:batchClear", {"ranges": ["'Index'!A7:G1000"]})
            sheet.post(
                "/values:batchUpdate",
                {
                    "valueInputOption": "RAW",
                    "data": [
                        {"range": "'Index'!A7", "values": index},
                        {"range": "'Index'!A1:B1", "values": [["Status", "PARTIAL"]]},
                    ],
                },
            )
            db.execute(
                "INSERT OR REPLACE INTO accepted VALUES (?, ?)",
                (args.spreadsheet, json.dumps(rows)),
            )
            print(
                f"Published {len(active)} instruments, run {run_id}; coverage PARTIAL"
            )
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
        urllib.error.HTTPError,
    ) as exc:
        print(f"findata: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
