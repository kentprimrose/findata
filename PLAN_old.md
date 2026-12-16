# findata — scheduled financial data collection for Google Sheets

## Workflow

A scheduled ChatGPT task maintains the list of holdings and watchlist items in Google Sheets. A Python job on the always-on home server periodically reads the list and publishes each instrument's financial data to **its own ticker tab** in the same spreadsheet. ChatGPT reads those tabs for portfolio updates and investment research.

```text
ChatGPT → Tracking → Home server → Financial data providers
                          ↓
                  Google spreadsheet
                  ├── Index          Run status and tab links
                  ├── DEMO           Holding
                  └── SAMPLE-PR-A    Watchlist item
```

Use a dedicated private spreadsheet with two shared tabs, `Tracking` and `Index`, plus one tab per instrument. This keeps the collector's access separate from account balances, cost basis and portfolio strategy. All communication from the home server is outbound. No public endpoint or MCP server is required.

## Spreadsheet contract

### Tracking — written by ChatGPT, read by findata

ChatGPT consolidates verified holdings across accounts and adds research candidates. A security held in multiple accounts appears once. The collector takes the entire active universe from this tab so adding an ordinary ticker requires no deployment.

| Ticker | Status | Exchange | Asset class | Series or identifier | As of | Active |
|---|---|---|---|---|---|---|
| DEMO | HOLDING | NYSE | BDC | | 2026-12-11 | TRUE |
| SAMPLE/PR/A | WATCH | NYSE | Preferred | Series A | 2026-12-11 | TRUE |

The rows above are fictional. Require ticker, status, as-of date and active flag. Use exchange, asset class and series or a stable identifier when needed to disambiguate. Validate status and active flag in Sheets and in Python.

- ChatGPT updates rows by instrument identity. A purchase changes `WATCH` to `HOLDING`. A confirmed exit changes it to `WATCH` if still of interest, otherwise set `Active` to false. Holdings take precedence over watchlist duplicates.
- If broker retrieval is incomplete, preserve prior classifications and their observation dates. Flag the list as partial. Never infer a sale from an omission. Keep quantities, balances and account identifiers out of this sheet.
- Reserve a small control range above the table for list revision, prepared time, state (`UPDATING`, `READY`, `PARTIAL`) and expected active count. ChatGPT marks the list ready only after reading back its edits. A partial list must retain the prior active universe plus verified additions.
- The collector rejects unfinished, unexpectedly empty or inconsistent lists. For a late handoff, refresh the last accepted list from the local cache and flag its age. If no prior list exists, report the failure and wait for valid input.

### Index — written by findata, read by ChatGPT

Show the run ID, input revision, start and completion times, last successful publication, status, expected and returned counts by classification, and gap count. Below the summary, list each instrument's stable ID, original ticker, classification and date, active flag, numeric sheet ID, tab link, last published run ID and coverage status. Keep financial values on the ticker tabs.

The daily portfolio task reads the index first. It follows the links for active holdings, checks that each tab's instrument and run IDs match the index, and reports stale or missing data. Research can also read watchlist tabs.

### Ticker tabs — one per instrument, maintained by findata

- Create a tab from a common layout on first successful identification. Use the ticker as the title when possible. Normalize punctuation for display, for example `SAMPLE/PR/A` becomes `SAMPLE-PR-A`. Resolve collisions with exchange, series or a short stable suffix. Preserve the original ticker in the header.
- Find existing tabs by stable instrument ID and numeric sheet ID. A move from watchlist to holding updates the header in place. A verified symbol change for the same instrument can rename the tab. A reused symbol belonging to a different instrument gets a separate tab.
- Mark explicitly deactivated tabs inactive, retain their last observations and stop fetching. Reuse the same tab on reactivation. Never delete a tab because a row disappeared. Flag missing or conflicting mappings for review before writing.

Use a consistent vertical layout. Put identity, classification, run ID, last refresh time and coverage in the header. Below it, group fields by section with one row per metric. Use stable metric keys so ChatGPT can select fields even when sections differ by asset class.

| Metric key | Value | Unit | As of | Status | Source | Checked at | Notes |
|---|---:|---|---|---|---|---|---|
| close | 24.75 | USD | 2026-12-10 | Verified | Quote link | 2026-12-11 07:02 CT | Regular session |
| next_ex_date | | Date | | Unavailable | Issuer link | 2026-12-11 07:03 CT | Awaiting declaration |

These examples are fictional. Add a dated event table below the metrics for multiple distributions, calls and resets. Update events by stable event ID to preserve prior records and avoid duplicate announcements on retries.

| Tab section | Fields to collect or calculate |
|---|---|
| Identity | Input ticker, resolved instrument ID, vendor symbol, holding/watch status, issuer or fund name, class, exchange, currency, sector |
| Market | Latest completed session close and date, previous close, change, volume, 52-week range, market cap or fund assets, quote type |
| Income | Regular dividend or coupon per unit, frequency, supplemental and special amounts separately, declaration, ex, record and payment dates, annualized regular payout, yield, calculation method |
| Equities and BDCs | Reporting period, earnings, cash flow, leverage, NAV/share, net investment income, payout coverage, PIK income and nonaccruals where applicable |
| Funds | NAV and date, premium/discount, expense ratio, leverage, distribution coverage, UNII, return of capital, duration and credit mix where published |
| Preferreds and bonds | Par, coupon type and effective period, reset index and spread, next reset, call terms, redemption status, maturity, seniority, credit rating, yields to call, maturity and worst when supported |
| Evidence and quality | Observation dates and source links by group, last check, missing or stale fields, conflicts, estimates, next action and run ID |

Maintain a field dictionary in the repository defining units, applicability by asset class, preferred source, fallback, calculation and freshness rules. Use typed numeric and date cells. Distinguish unavailable, stale, estimated and inapplicable values. Only record zero when supported by evidence. Preserve the last verified value and date separately when it is no longer current.

## Collection and publication

1. **Read and validate.** Read spreadsheet metadata, Tracking, Index and relevant ticker headers in bounded batches. Verify IDs and headers and capture the input revision and a hash of normalized rows. Resolve exchange and series aliases before querying providers. Flag unresolved identifiers in Index without publishing guessed data. Never substitute common stock for a preferred series.
2. **Fetch.** Batch requests by provider and prioritize holdings when time is limited. Give watchlist items the same field coverage. Check quotes each session, events each run and fundamentals when new reports appear. Reuse dated facts that remain current. Retry transient errors with bounded backoff and use a credible alternate when available.
3. **Verify and derive.** Validate units, currency, corporate actions and dates. Use a market calendar for weekends, holidays and early closes. Separate special payouts from regular income. Label annualized variable distributions as estimates. Stop using expired coupons. Require applicable terms and an executable quote for yield to worst. Label comparisons with older reported NAV explicitly.
4. **Publish safely.** Stage results locally and recheck the input revision and hash before writing. Mark Index in progress. Use bounded [Sheets batchUpdate](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/batchUpdate) requests to update each ticker's header, metrics, events and matching index entry together. Preserve manual notes and formatting. Read back IDs, classifications and key values. Publish the final summary only after accounting for every active instrument. Consumers skip in-progress runs.
5. **Handle failures.** Publish partial coverage with field-level warnings. If an instrument cannot refresh, retain its prior tab and publication time, and flag it in Index. After an interrupted write, reconcile sheet IDs and run IDs before resuming unfinished tabs. Log failures locally even when Sheets is unavailable. The daily task should flag a missed publication deadline or unfinished run.

## Sources to evaluate

- Pilot a licensed market data API such as [Massive](https://massive.com/docs/rest/stocks/aggregates/daily-ticker-summary) for prices. Compare coverage of preferreds, baby bonds and thinly traded issues before committing to a provider. Check storage rights, quotas and cost.
- Verify payouts, NAV and fund metrics with issuer releases, sponsor reports and exchange notices. A distribution calendar alone cannot confirm a payout amount.
- Use [SEC EDGAR submissions and XBRL](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) for filings and standardized financial statements. Check prospectuses, amendments and issuer notices for contractual terms and resets. Flag facts requiring manual review rather than filling gaps with guesses.

## Home server and schedule

Package the collector as a Python command that runs once and exits. Support dry runs and single-ticker retries. Use the server's native scheduler, such as a systemd timer or cron on Linux. Make the time zone explicit and check for missed runs after startup.

- Run under a dedicated local user. Grant a Google service account editor access only to the collection spreadsheet. Protect Tracking from collector edits because [Sheets scopes apply to the entire file](https://developers.google.com/workspace/sheets/api/scopes). Keep credentials and provider keys outside the repository in files readable only by the job user.
- Use local SQLite for the last accepted list, instrument aliases, sheet mappings, dated observations and publication checkpoints. Back it up regularly. Keep rotating logs and avoid recording secrets.
- Use a local process lock to prevent overlapping runs. After a network outage or reboot, retry pending work against the latest input revision. Discard superseded writes and never overwrite a newer published observation with an older cached one.

| Proposed time in America/Chicago | Work |
|---|---|
| 06:30 daily | ChatGPT updates holdings and watchlist using the latest verified sources and available research. |
| 07:00 daily | Collector refreshes active instruments and targets publication by 07:20. |
| 07:30 daily | Existing portfolio refresh checks the output against actual holdings. Watchlist rows never contribute to portfolio totals. Flag newly discovered holdings for the next list revision. |
| 10:00 daily | Collector picks up list changes and retries gaps before recovery. |
| 17:30 trading days | Refresh closing data and newly published announcements. |

Make the schedule configurable. A delayed upstream task must not stop collection for known instruments. Keep broker reconciliation, investment judgments and portfolio workbook maintenance with the existing ChatGPT workflow.

## Implementation milestones

1. **Prove the handoff.** In a test spreadsheet, have ChatGPT publish a small list. Run the collector on the home server with fixtures. Verify one tab per instrument, working index links and correct downstream reads. Test name collisions, symbol changes, reclassification, deactivation, reactivation and an interrupted list edit.
2. **Deliver the first live run.** Implement identity resolution, quotes, regular and special distributions, dates, NAV, source links and freshness flags. Compare a BDC, CEF, ETF, preferred, baby bond and common stock with primary sources.
3. **Expand financial coverage.** Implement the remaining class-specific fields and calculations. Document unsupported fields and provider limitations. Test expired rates, missing NAV, ambiguous symbols, conflicting sources and market holidays.
4. **Validate unattended operation.** Run alongside the existing workflow for five trading days and a weekend. Simulate a reboot and a network interruption midway through publication. Require full input accounting, dated evidence, no duplicate tabs or events on retry, preserved data and successful read-back. Check that watchlist instruments stay out of portfolio totals before switching the daily update to the ticker tabs.

The first release shows the latest metrics and dated events on each ticker tab. Full price histories and intraday streaming are outside the initial scope.
