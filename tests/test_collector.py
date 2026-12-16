"""Tests of the tracking handoff and source safety."""

import pytest

from findata.collector import HEADERS, parse_tracking, payload, tab_title


def tracking():
    """Return a valid handoff."""
    return [
        ["Revision", "r1"],
        ["Prepared time", "2026-12-12T12:00:00Z"],
        ["State", "READY"],
        ["Expected active count", "1"],
        [],
        HEADERS,
        ["O", "HOLDING", "NYSE", "COMMON", "", "2026-12-12", "TRUE"],
    ]


def test_tracking_rejects_incomplete_and_duplicate_lists():
    """Unfinished edits and duplicate instruments do not become accepted inputs."""
    data = tracking()
    data[2][1] = "UPDATING"
    with pytest.raises(ValueError):
        parse_tracking(data)
    data = tracking()
    data.append(data[-1])
    with pytest.raises(ValueError):
        parse_tracking(data)


def test_revision_is_part_of_snapshot():
    """Changes to handoff controls invalidate the publication snapshot."""
    data = tracking()
    before = parse_tracking(data)[2]
    data[0][1] = "r2"
    assert before != parse_tracking(data)[2]


def test_ambiguous_preferred_gets_no_guessed_quote_or_link():
    """Do not substitute a common share for a preferred issue."""
    data = tracking()
    data[6] = [
        "ABC/PR/A",
        "WATCH",
        "NYSE",
        "Preferred",
        "series A",
        "2026-12-12",
        "TRUE",
    ]
    row = parse_tracking(data)[1][0]
    metrics = {item[0]: item for item in payload(row, "run", None, "now")[8:]}
    assert metrics["close"][4] == "Unavailable"
    assert metrics["stock_analysis_link"][4] == "Unavailable"
    assert tab_title(row) != tab_title({**row, "key": "SERIES B"})


def test_common_stock_has_formula_and_manual_link():
    """A supported symbol gets a formula and a clearly unverified research link."""
    row = parse_tracking(tracking())[1][0]
    metrics = {item[0]: item for item in payload(row, "run", None, "now")[8:]}
    assert 'GOOGLEFINANCE("NYSE:O","price")' in metrics["close"][1]
    assert metrics["stock_analysis_link"][1] == "https://stockanalysis.com/stocks/o/"
    assert metrics["stock_analysis_link"][4] == "Unverified link"


def test_sec_facts_choose_latest_period_and_amendment():
    """Use latest reporting end, shortest comparable period, then latest filing."""
    import datetime as dt

    from findata.sources import select_fact

    entries = [
        {
            "form": "10-Q",
            "start": "2026-01-01",
            "end": "2026-06-30",
            "filed": "2026-08-01",
            "val": 60,
            "accn": "1",
        },
        {
            "form": "10-Q",
            "start": "2026-04-01",
            "end": "2026-06-30",
            "filed": "2026-08-01",
            "val": 30,
            "accn": "2",
        },
        {
            "form": "10-Q/A",
            "start": "2026-04-01",
            "end": "2026-06-30",
            "filed": "2026-08-15",
            "val": 31,
            "accn": "3",
        },
        {
            "form": "8-K",
            "start": "2026-07-01",
            "end": "2026-09-30",
            "filed": "2026-10-01",
            "val": 999,
        },
    ]
    document = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": entries}}}}}
    result = select_fact(document, "NetIncomeLoss", "duration", dt.date(2026, 12, 13))
    assert result["value"] == 31
    assert result["asof"] == "2026-06-30"
    assert "2026-04-01 to 2026-06-30" in result["notes"]
    assert result["status"] == "Reported; issuer match"


def test_sec_facts_do_not_guess_exchange_or_preferred():
    """Security matches must have an eligible class and exact exchange."""
    from findata.sources import SEC_COMPANIES, collect_sec_facts

    data = tracking()
    row = parse_tracking(data)[1][0]
    calls = []

    def fetch(url, **kwargs):
        calls.append(url)
        assert url == SEC_COMPANIES
        return {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [[1, "Issuer", "O", "Nasdaq"]],
        }

    assert (
        collect_sec_facts(
            [row, {**row, "asset": "Preferred"}], "Test test@example.com", fetch
        )
        == {}
    )
    assert len(calls) == 1


def test_sec_source_failure_propagates():
    """A transient SEC outage must not replace published facts with blanks."""
    from findata.sources import collect_sec_facts

    def fetch(url, **kwargs):
        raise OSError("SEC unavailable")

    with pytest.raises(OSError, match="SEC unavailable"):
        collect_sec_facts(
            [parse_tracking(tracking())[1][0]], "Test test@example.com", fetch
        )


def test_sofr_is_dated_and_validated():
    """A reference rate retains its published effective date and source."""
    from findata.sources import collect_sofr

    rate = collect_sofr(
        lambda url: {"refRates": [{"effectiveDate": "2026-12-11", "percentRate": 4.25}]}
    )
    assert rate["value"] == 4.25
    assert rate["asof"] == "2026-12-11"
    assert "newyorkfed.org" in rate["source"]


def test_matched_sec_fact_reaches_ticker_payload():
    """An exact issuer match publishes the reported number and source metadata."""
    import datetime as dt

    from findata.sources import SEC_COMPANIES, collect_sec_facts

    row = parse_tracking(tracking())[1][0]

    def fetch(url, **kwargs):
        if url == SEC_COMPANIES:
            return {
                "fields": ["cik", "ticker", "exchange"],
                "data": [[123, "O", "NYSE"]],
            }
        return {
            "facts": {
                "us-gaap": {
                    "Assets": {
                        "units": {
                            "USD": [
                                {
                                    "form": "10-Q",
                                    "end": "2026-09-30",
                                    "filed": "2026-11-01",
                                    "val": 123456,
                                    "accn": "0000000123-26-000001",
                                }
                            ]
                        }
                    }
                }
            }
        }

    facts = collect_sec_facts(
        [row], "Test test@example.com", fetch, dt.date(2026, 12, 13)
    )
    metrics = {
        item[0]: item
        for item in payload(row, "run", None, "now", facts[row["key"]])[8:]
    }
    assert metrics["total_assets"][1:5] == [
        123456,
        "USD",
        "2026-09-30",
        "Reported; issuer match",
    ]
    assert "000000012326000001" in metrics["total_assets"][5]
    assert metrics["earnings"][4] == "Unavailable"


def test_schwab_tracker_holds_watchlist_and_cash():
    """Consolidate accounts, retain observation dates, and exclude cash."""
    from findata.tracker import tracker_snapshot

    tickers = [["Ticker"], ["BXSL"], ["BXSL"], ["CUR:USD"]]
    dates = [
        ["Holdings observation date"],
        ["2026-12-11"],
        ["2026-12-10"],
        ["2026-12-11"],
    ]
    sec = [
        [
            "Ticker",
            "Asset class",
            "Security",
            "Snapshot price",
            "Google Finance symbol",
        ],
        ["BXSL", "BDC", "Blackstone", "25", "NYSE:BXSL"],
        ["SGOV", "Treasury ETF", "Treasury fund", "100", "NYSEARCA:SGOV"],
        ["CUR:USD", "Cash"],
    ]
    control, rows, digest = tracker_snapshot(tickers, dates, sec)
    assert [(r["ticker"], r["status"], r["asof"]) for r in rows] == [
        ("BXSL", "HOLDING", "2026-12-10"),
        ("SGOV", "WATCH", ""),
    ]
    assert rows[1]["asset"] == "ETF"
    assert control["revision"] == digest[:16]


def test_schwab_tracker_rejects_unconfirmed_exit():
    """A missing or downgraded holding cannot silently become a sale."""
    from findata.tracker import reject_unconfirmed_changes

    holding = {"key": "BXSL", "active": True, "status": "HOLDING"}
    with pytest.raises(ValueError, match="holding disappeared"):
        reject_unconfirmed_changes([{**holding, "status": "WATCH"}], [holding])
    with pytest.raises(ValueError, match="ticker disappeared"):
        reject_unconfirmed_changes([], [holding])


def test_schwab_output_ownership_protects_existing_cells():
    """Empty areas and our own matching markers are the only writable areas."""
    from findata.schwab import ensure_owned_or_empty

    ensure_owned_or_empty([], "findata instrument", "BXSL")
    ensure_owned_or_empty(
        [["findata instrument", "BXSL"]], "findata instrument", "BXSL"
    )
    with pytest.raises(ValueError, match="occupied"):
        ensure_owned_or_empty([['=IF(A1,"","")']], "findata instrument", "BXSL")
    with pytest.raises(ValueError, match="different instrument"):
        ensure_owned_or_empty(
            [["findata instrument", "BCSF"]], "findata instrument", "BXSL"
        )
