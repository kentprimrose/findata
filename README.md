# findata

Python CLI and script suite that fetches Charles Schwab accounts/positions/price history, macro and credit data (FRED, NY Fed SOFR, US Treasury Fiscal Data, Yahoo `^MOVE`), NAVs (Yahoo `X<SYM>X` and SEC EDGAR), and SEC filings (XBRL, `NPORT-P`/`N-CEN`/`N-CSR`, plus cached `agy` AI extraction) to maintain the **`Portfolio Tracker`** Google Sheet and drive Tier 1 & Tier 2 investment-committee analysis.

See [STRATEGY.md](STRATEGY.md) for the two-stage screening, macro liquidity gate, and underwriting workflow.

---

## Requirements

- The exact Python version recorded in `.python-version`
- [uv](https://docs.astral.sh/uv/)
- Optional: [direnv](https://direnv.net/)
- For PDF report generation (`run-investment-committee.sh`): `pandoc`, Google Chrome / Chromium, and `agy` CLI
- Local credentials (stored outside the repo with `0600` permissions in `~/.config/findata/`):
  - `google-sa.json` — GCP service account key for Google Sheets
  - `google-oauth-client.json` & `google-drive-oauth.json` — OAuth 2.0 credentials for Google Drive REST API PDF uploads (created via `findata auth-drive`)
  - `schwab.json` & `schwab-tokens.json` — Charles Schwab Trader & Market Data OAuth config/tokens
  - `fred.key` — FRED API key

---

## Scripts

All wrapper scripts live in `./scripts/` and invoke the installed `findata` CLI (falling back to `uv run`). Every script supports `--help`.

### 1. `./scripts/load-holdings.sh` (`findata`)
Refreshes `Portfolio Tracker` with the latest Schwab positions, incremental trade-history cost basis (only recalculated when quantity changes or cost basis is blank), live `=GOOGLEFINANCE` formulas, `Portfolio Percent` / `Target Percent`, per-account tabs, `Economic Data`, `Terms`, `BDC Overrides`, and per-holding Tier 1 & Tier 2 research tabs (including cached quarterly `agy` AI extraction for BDC 10-Q/10-K/8-K filings). Preserves existing sheet formatting and user edits.

```bash
./scripts/load-holdings.sh
./scripts/load-holdings.sh --verbose
./scripts/load-holdings.sh --skip-ai --verbose
./scripts/load-holdings.sh --dry-run
```

Key flags:
- `-v, --verbose` — Stream step-by-step progress to stdout (off by default).
- `--skip-ai` — Skip cached `agy` AI extraction of BDC filings.
- `--skip-history` — Skip Schwab transaction history fetch for cost basis.
- `--dry-run` — Fetch and summarize without writing to Google Sheets.

### 2. `./scripts/backfill-history.sh` (`findata-backfill`)
Backfills 5 years of historical prices, dividends, Yahoo `X<SYM>X` CEF NAVs, and SEC EDGAR BDC NAVs into the local SQLite database (`~/.local/state/findata/history.sqlite3`) used for `Discount Z-Score (1Y/5Y)`, `Valn-Adj NAV TR`, `Multi-Year ROE`, and intra-sleeve `DSSP`/`YSSP`. Run once initially and whenever new symbols are added to `Universe`.

```bash
./scripts/backfill-history.sh --verbose
./scripts/backfill-history.sh --universe-only --verbose
./scripts/backfill-history.sh --holdings-only --range 5y
```

Key flags:
- `-v, --verbose` — Report per-symbol backfill progress (off by default).
- `--holdings-only` / `--universe-only` — Limit backfill scope (defaults to both).
- `--range 5y` — Yahoo Finance lookback window (default: `5y`).

### 3. `./scripts/screen-candidates.sh` (`findata screen` / `findata-screen`)
Runs the two-stage candidate screener across the editable `Universe` tab: scores all active BDCs, CEFs (by peer sleeve), and preferreds/baby bonds; updates `Candidates` (with clickable symbol links to every detail tab) and `Economic Data` (`Average BDC 14-Day RSI`, `Average BDC Discount / Premium`); creates/updates detail tabs for unheld candidates without altering held position tabs; and optionally runs Stage 2 deep SEC/AI extraction on the top unheld triggers plus any ticker marked `Review = Yes`.

```bash
# Stage 1 + Stage 2 deep extraction on top 12 unheld triggers (default, cached):
./scripts/screen-candidates.sh --verbose

# Fast Stage 1 quantitative screen only (zero AI calls):
./scripts/screen-candidates.sh --deep-top 0 --verbose
```

Key flags:
- `-v, --verbose` — Report step-by-step screening progress (off by default).
- `--deep-top N` — Run cached Stage 2 SEC/AI extraction on top `N` unheld `BUY TRIGGER`/`WATCH` candidates (default: `12`).
- `--skip-ai` — Skip `agy` AI extraction even when `--deep-top > 0`.
- `--dry-run` — Score and summarize without writing to Google Sheets.

### 4. `./scripts/export-packet.sh` (`findata packet` / `findata-packet`)
Exports an immutable, `sha256`-hashed Markdown packet from `Portfolio Tracker` via a single read-only Google Sheets `values:batchGet` call (`Economic Data`, `Combined` + `SGOV` dry powder, `Candidates` + top-3 same-sleeve peers, `Terms`, `BDC Overrides`, and target `<SYMBOL>` detail tabs with `T1`/`T1-Manual`/`T2`/`T3` trust tags). Used by the `investment-committee` skill for solo and multi-model `consultation` debates.

```bash
./scripts/export-packet.sh --symbols BXSL,TSLX,PDI --out /tmp/packet.md
./scripts/export-packet.sh --all-held --out /tmp/held-packet.md
./scripts/export-packet.sh --top-triggers 5 --out /tmp/triggers-packet.md
```

Key flags:
- `--symbols SYMS` — Comma-separated tickers to include.
- `--all-held` — Include all currently held non-`SGOV` positions from `Combined`.
- `--top-triggers N` — Include top `N` unheld `BUY TRIGGER` symbols from `Candidates`.
- `--out PATH` — Output Markdown path (prints to stdout if omitted).

### 5. `./scripts/run-investment-committee.sh` (`findata advise` / `findata-advise`)
End-to-end automated Investment Committee runner:
1. Runs `./scripts/load-holdings.sh` to refresh `Portfolio Tracker`,
2. Exports a frozen `sha256`-hashed packet (default: all held non-dry-powder symbols + top 10 sleeve-diversified unheld `BUY TRIGGER`s),
3. Invokes `agy` with the `investment-committee` skill,
4. Writes recommended integer `Target %` values back to `Portfolio Tracker` (`Combined` col P — automatically calculating `Buy\n/Sell` share deltas and syncing across all Account tabs; disable with `--skip-sheet-update`),
5. Renders a styled, chronologically sortable PDF with a Table of Contents (`YYYY-MM-DD_HHMMSS_Investment-Committee-Advice.pdf`, archived locally under `~/.local/state/findata/reports/`),
6. Uploads the PDF directly via the **Google Drive REST API v3** into the `Investment Committee Advice` folder (`1O6vqoHkUhHUG57EEjL5WkxR7yF1UluX2`).

```bash
# Quiet mode (default — prints only final publication summary):
./scripts/run-investment-committee.sh

# Verbose progress across load-holdings, packet export, agy, PDF, and Drive upload:
./scripts/run-investment-committee.sh --verbose

# Targeted run without re-running load-holdings or uploading:
./scripts/run-investment-committee.sh --skip-load --symbols BXSL,TSLX --skip-upload --verbose
```

Key flags:
- `-v, --verbose` — Stream step-by-step progress including `load-holdings.sh --verbose` (off by default).
- `--symbols SYMS` — Explicit comma-separated tickers (defaults to all held non-`SGOV` positions + `--top-triggers`).
- `--top-triggers N` — Sleeve-diversified unheld `BUY TRIGGER` candidates to include when `--symbols` is omitted (default: `10`).
- `--skip-load` — Skip running `./scripts/load-holdings.sh` before analysis.
- `--model MODEL` / `--effort {low,medium,high,xhigh}` — Override `agy` model and reasoning effort (defaults: `gemini-4-neon-high` and `high`).
- `--timeout SECONDS` — Timeout for the `agy` run (default: `600`).
- `--drive-folder-id ID` — Target Google Drive folder ID (default: `1O6vqoHkUhHUG57EEjL5WkxR7yF1UluX2`).
- `--skip-upload` — Archive Markdown and PDF locally without uploading to Google Drive.

### One-Time Google Drive API Authorization (`findata auth-drive`)
Authorizes user OAuth 2.0 credentials for Google Drive REST API uploads into personal "My Drive" folders and saves an auto-refreshing token to `~/.config/findata/google-drive-oauth.json` (`0600`):

```bash
uv run findata auth-drive
```

---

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
