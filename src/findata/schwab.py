"""Publish collection results into the existing Schwab research tabs."""

import datetime as dt
import json
import re
import sqlite3
import uuid

from findata.collector import METRICS, payload, request, sec_filings
from findata.sources import collect_sec_facts, collect_sofr
from findata.tracker import read_tracker, reject_unconfirmed_changes

GUIDE = "'Guide'!R1:Y500"
MARKER = "findata collector v1"


def ensure_owned_or_empty(values, marker, identity=None):
    """Reject occupied regions unless they are ours and match the instrument."""
    if not any(any(str(cell) for cell in row) for row in values):
        return
    if not values or not values[0] or values[0][0] != marker:
        raise ValueError("Collector output region is occupied by unrelated data")
    if identity and (len(values[0]) < 2 or values[0][1] != identity):
        raise ValueError("Existing collector data has a different instrument identity")


def ticker_tab(row):
    """Map a ticker to the existing tracker naming convention."""
    return re.sub(r"[^A-Z0-9_-]", "-", row["ticker"])


def research_tabs(sheet, titles, rows):
    """Verify destination headers and that reserved cells are safe to write."""
    available = {}
    for row in rows:
        title = ticker_tab(row)
        if title not in titles:
            continue
        header = sheet.values(f"'{title}'!A1:B2")
        if (
            len(header) < 2
            or header[0][:2] != ["Criterion", "Evidence / current reading"]
            or len(header[1]) < 2
            or header[1][0] != "Security"
            or not re.match(
                r"^" + re.escape(row["ticker"]) + r"(?:\s|$)", str(header[1][1]), re.I
            )
        ):
            raise ValueError(f"Research tab identity mismatch: {title}")
        region = sheet.formula_values(f"'{title}'!R1:Y{8 + len(METRICS)}")
        ensure_owned_or_empty(region, "findata instrument", row["key"])
        available[row["key"]] = title
    return available


def publish_values(sheet, blocks):
    """Write literal cells and generated Google Finance formulas separately."""
    formulas = []
    for block in blocks:
        for offset, row in enumerate(block["values"]):
            if (
                offset >= 8
                and len(row) > 1
                and str(row[1]).startswith("=IFERROR(GOOGLEFINANCE(")
            ):
                formulas.append(
                    {
                        "range": block["range"].split("!")[0] + f"!S{offset + 1}",
                        "values": [[row[1]]],
                    }
                )
                row[1] = ""
    sheet.post("/values:batchUpdate", {"valueInputOption": "RAW", "data": blocks})
    if formulas:
        sheet.post(
            "/values:batchUpdate",
            {"valueInputOption": "USER_ENTERED", "data": formulas},
        )


def run_schwab(sheet, spreadsheet, state, user_agent, dry_run):  # noqa: C901
    """Collect and publish into verified unused areas of existing tabs."""
    meta = sheet.get("?fields=sheets.properties")
    titles = {s["properties"]["title"] for s in meta["sheets"]}
    if not {"Guide", "Holdings Data", "Security Data"}.issubset(titles):
        raise ValueError(
            "Schwab tracker requires Guide, Holdings Data and Security Data"
        )
    control, rows, digest = read_tracker(sheet)
    guide = sheet.formula_values(GUIDE)
    ensure_owned_or_empty(guide, MARKER)
    available = research_tabs(sheet, titles, rows)
    with sqlite3.connect(state) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS accepted "
            "(spreadsheet TEXT PRIMARY KEY, rows TEXT NOT NULL)"
        )
        db.execute("BEGIN IMMEDIATE")
        old = db.execute(
            "SELECT rows FROM accepted WHERE spreadsheet=?", (spreadsheet,)
        ).fetchone()
        if old:
            reject_unconfirmed_changes(rows, json.loads(old[0]))
        filings = sec_filings(rows, user_agent)
        facts = collect_sec_facts(rows, user_agent, request)
        try:
            sofr = collect_sofr(request)
        except OSError, ValueError, KeyError, IndexError, TypeError:
            sofr = None
        if read_tracker(sheet)[2] != digest:
            raise ValueError("Tracker changed during collection; publication aborted")
        missing = [row["ticker"] for row in rows if row["key"] not in available]
        if dry_run:
            print(
                json.dumps(
                    {
                        "revision": control["revision"],
                        "instruments": len(rows),
                        "existing_research_tabs": len(available),
                        "missing_tabs": missing,
                        "instruments_with_facts": sum(bool(v) for v in facts.values()),
                        "sofr_available": bool(sofr),
                        "status": "PARTIAL",
                    }
                )
            )
            return 0
        ensure_owned_or_empty(sheet.formula_values(GUIDE), MARKER)
        research_tabs(sheet, titles, rows)
        run_id = str(uuid.uuid4())
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        summary = [
            [MARKER, "IN_PROGRESS"],
            ["Run ID", run_id],
            ["Input revision", control["revision"]],
            ["Started UTC", now],
            [
                "Overnight SOFR",
                sofr["value"] if sofr else "",
                "%",
                sofr["asof"] if sofr else "",
                sofr["source"] if sofr else "Unavailable",
            ],
            ["Ticker", "Classification", "Observed", "Research tab", "Coverage"],
        ]
        summary.extend(
            [
                [
                    r["ticker"],
                    r["status"],
                    r["asof"],
                    available.get(r["key"], "No research tab"),
                    "PARTIAL",
                ]
                for r in rows
            ]
        )
        summary.extend([[""] * 8 for _ in range(500 - len(summary))])
        sheet.post(
            "/values:batchUpdate",
            {"valueInputOption": "RAW", "data": [{"range": GUIDE, "values": summary}]},
        )
        blocks = []
        for row in rows:
            if row["key"] not in available:
                continue
            values = payload(
                row, run_id, filings.get(row["key"]), now, facts.get(row["key"])
            )
            values[0][0] = "findata instrument"
            blocks.append(
                {
                    "range": f"'{available[row['key']]}'!R1:Y{8 + len(METRICS)}",
                    "values": values,
                }
            )
        if blocks:
            publish_values(sheet, blocks)
        if read_tracker(sheet)[2] != digest:
            raise ValueError(
                "Tracker changed during publication; Guide remains IN_PROGRESS"
            )
        for row in rows:
            if row["key"] not in available:
                continue
            header = sheet.values(f"'{available[row['key']]}'!R1:S4")
            if (
                len(header) < 4
                or header[0][:2] != ["findata instrument", row["key"]]
                or header[3][:2] != ["Run ID", run_id]
            ):
                raise ValueError(
                    "Research tab read-back failed; Guide remains IN_PROGRESS"
                )
        sheet.post(
            "/values:batchUpdate",
            {
                "valueInputOption": "RAW",
                "data": [{"range": "'Guide'!S1", "values": [["PARTIAL"]]}],
            },
        )
        db.execute(
            "INSERT OR REPLACE INTO accepted VALUES (?, ?)",
            (spreadsheet, json.dumps(rows)),
        )
        print(
            f"Published {len(blocks)} research tabs, run {run_id}; "
            f"{len(missing)} have no research tab; coverage PARTIAL"
        )
    return 0
