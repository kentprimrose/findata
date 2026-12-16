"""Read the Schwab tracker as a conservative collection universe."""

import datetime as dt
import hashlib
import json


def tracker_snapshot(holdings_tickers, holdings_dates, securities):  # noqa: C901
    """Combine existing holdings and security rows without inferring sales."""
    if not holdings_tickers or holdings_tickers[0][:1] != ["Ticker"]:
        raise ValueError("Unexpected Holdings Data ticker header")
    if not holdings_dates or holdings_dates[0][:1] != ["Holdings observation date"]:
        raise ValueError("Unexpected Holdings Data observation date header")
    expected = [
        "Ticker",
        "Asset class",
        "Security",
        "Snapshot price",
        "Google Finance symbol",
    ]
    if not securities or securities[0][:5] != expected:
        raise ValueError("Unexpected Security Data headers")
    held = {}
    for idx, values in enumerate(holdings_tickers[1:], 1):
        ticker = str(values[0]).strip().upper() if values else ""
        if not ticker or ticker == "CUR:USD":
            continue
        date_row = holdings_dates[idx] if idx < len(holdings_dates) else []
        date = str(date_row[0]).strip() if date_row else ""
        dt.date.fromisoformat(date)
        held.setdefault(ticker, []).append(date)
    if not held:
        raise ValueError("Tracker has no dated holdings; refusing empty input")
    rows = []
    seen = set()
    for raw in securities[1:]:
        row = (raw + [""] * 19)[:19]
        ticker = str(row[0]).strip().upper()
        if not ticker or ticker == "CUR:USD":
            continue
        if ticker in seen:
            raise ValueError(f"Duplicate Security Data ticker: {ticker}")
        seen.add(ticker)
        asset = str(row[1]).strip()
        symbol = str(row[4]).strip().upper()
        exchange, _, quote_ticker = symbol.partition(":")
        if quote_ticker != ticker or exchange not in {"NYSE", "NASDAQ", "NYSEARCA"}:
            exchange = ""
        if asset.upper().endswith("ETF"):
            asset = "ETF"
        elif asset.upper() == "GROWTH EQUITY":
            asset = "EQUITY"
        # Tickers are retained verbatim, especially for preferred series.
        rows.append(
            dict(
                ticker=ticker,
                status="HOLDING" if ticker in held else "WATCH",
                exchange=exchange,
                asset=asset,
                identifier="",
                key=ticker,
                asof=min(held[ticker]) if ticker in held else "",
                active=True,
            )
        )
    missing = set(held) - seen
    if missing:
        raise ValueError(
            "Held tickers missing from Security Data: " + ", ".join(sorted(missing))
        )
    serialized = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode()).hexdigest()
    return {"state": "READY", "revision": digest[:16]}, rows, digest


def read_tracker(sheet):
    """Read the bounded tracker columns needed for the universe."""
    return tracker_snapshot(
        sheet.values("'Holdings Data'!B1:B500"),
        sheet.values("'Holdings Data'!R1:R500"),
        sheet.values("'Security Data'!A1:S500"),
    )


def reject_unconfirmed_changes(rows, old_rows):
    """Stop if an earlier active or holding classification disappears."""
    current = {row["key"]: row for row in rows}
    for previous in old_rows:
        if previous["active"] and previous["key"] not in current:
            raise ValueError(
                "A previously active ticker disappeared; verify before proceeding"
            )
        if (
            previous["active"]
            and previous["status"] == "HOLDING"
            and current[previous["key"]]["status"] != "HOLDING"
        ):
            raise ValueError(
                "A previous holding disappeared; verify the exit before proceeding"
            )
