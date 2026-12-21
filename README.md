# findata

findata

Phase-one synthetic MCP prototype and environment status: [docs/PHASE1.md](docs/PHASE1.md).



## Requirements

- The exact Python version recorded in `.python-version`
- [uv](https://docs.astral.sh/uv/)
- Optional: [direnv](https://direnv.net/)


## Development

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run ty check
```

Apply automatic formatting and safe lint fixes:

```bash
uv run ruff format .
uv run ruff check --fix .
```


## CI

Install exactly the dependencies recorded in `uv.lock`:

```bash
uv sync --all-groups --frozen
```

## Portfolio briefing collector

The collector defaults to the existing **Schwab Income Portfolio Tracker**.
It reads tickers and observation dates from `Holdings Data`, and security
classes and quote symbols from `Security Data`. Cash is excluded. Tickers in
Security Data without a current holdings row are treated as watchlist items.
The source dates are observations, not proof that the broker reconciliation is
complete. A previously accepted holding that disappears or becomes watch-only
causes the run to stop for review rather than inferring a sale.

The collector reserves columns R–Y of `Guide` for run status and the instrument
index, and columns R–Y of each existing instrument research tab for collected
metrics. It checks the research-tab identity and refuses to write to a reserved
range containing unrelated values **or formulas**. It does not create tabs.
Securities without matching research tabs appear as gaps on `Guide`. Do not put
manual content in these reserved ranges. Existing research, portfolio data,
formulas, and account rows outside those ranges are not changed.

Each run is marked `PARTIAL`: many planned fields are not yet collected. SEC
company facts cover net income (`earnings`), operating cash flow (`cash_flow`),
total assets, total liabilities and stockholders' equity. Values are
issuer-level USD figures with reporting period, filing date and source link;
only exact SEC ticker-and-exchange matches for common equity and BDCs are used.
Facts are marked stale after 180 days for quarterly filings or 460 days for
annual filings. Duration facts may be quarterly or year-to-date. Overnight
SOFR is a reference rate, not necessarily a security's contractual benchmark.
Google Finance values can be delayed or unavailable; its `price` is not a
guaranteed completed-session close. Stock Analysis links are unverified and
for manual research. Preferred issues are not mapped to common shares.

### Run

Enable the Google Sheets API in your Google Cloud project, install the Google
Cloud CLI, and configure Application Default Credentials for a user or service
account with editor access to the tracker. The token must have the Sheets
read/write scope. Alternatively provide a short-lived OAuth access token in
`GOOGLE_ACCESS_TOKEN`; never put it in the repository or on a command line.
The SEC requires a descriptive user agent identifying you and your contact.

```bash
uv sync --all-groups --locked
export FINDATA_SEC_USER_AGENT='Your Name you@example.com'
./scripts/run-briefing.sh --dry-run
```

Remove `--dry-run` to publish. The launcher uses the project's `.venv`, defaults
to `~/.local/state/findata/state.sqlite3`, and can be run from any directory.
Set `FINDATA_STATE` to change the state path or `FINDATA_SPREADSHEET_ID` to
select a different compatible tracker. Schedule the command with your server's
scheduler after testing it manually; provide those environment variables and
make `gcloud` available on the scheduler's `PATH`. Keep the state file private
and back it up. Concurrent runs using the same state file are serialized.

The `findata` command provides the same collector directly; see
`uv run findata --help`. The old dedicated `Tracking`/`Index` handoff is still
available with `--tracking-mode tracking --spreadsheet YOUR_SPREADSHEET_ID`.

The Guide status is `IN_PROGRESS` while publishing and `PARTIAL` when done;
the briefing should skip an in-progress run and compare each research tab's
run ID to the Guide. An SEC company-facts failure or changed tracker input
aborts publication. A failed write can leave the Guide in progress until a
successful retry. This is not a complete financial feed: dividends, fund NAV,
preferred terms, event history, and unattended recovery remain incomplete.
Validate against a copy of the tracker before scheduling unattended runs.
