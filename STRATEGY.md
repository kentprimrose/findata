# Portfolio Strategy & Two-Stage Candidate Screening (`STRATEGY.md`)

This document describes how `findata` operationalizes the **Tier 1** (`BDC Buzz`, `Systematic Income`) and **Tier 2** (`The Money Printer`) investment-committee rubrics across both **current holdings** and **prospective candidates** in the `Portfolio Tracker` Google Sheet.

---

## 1. Architecture Overview

`findata` runs two complementary workflows backed by a shared local SQLite time-series store (`~/.local/state/findata/history.sqlite3`) and quarterly SEC filing cache (`~/.local/state/findata/sec_cache.sqlite3`):

```
                       ┌────────────────────────────────────┐
                       │    Tier 2 Macro Liquidity Gate     │
                       │  (Economic Data: Single-B, OAS,    │
                       │   WALCL/RRP/TGA, MOVE, VIX, RSI)   │
                       └─────────────────┬──────────────────┘
                                         │
          ┌──────────────────────────────┴──────────────────────────────┐
          ▼                                                             ▼
┌──────────────────────────┐                                ┌───────────────────────────┐
│   Holdings Workflow      │                                │   Candidate Screener      │
│ ./scripts/load-holdings  │                                │ ./scripts/screen-candidates│
│                          │                                │                           │
│ • Accounts & Combined    │                                │ Stage 1 (Fast, All 55):   │
│ • Per-Account tabs       │                                │  • Universe tab (editable)│
│ • Per-Holding tabs       │                                │  • Schwab quotes & RSI(14)│
│ • Full SEC + agy AI      │                                │  • 5Y Z-Scores & NAV TR   │
│ • BDC Overrides & Terms  │                                │  • Intra-sleeve DSSP/YSSP │
└──────────────────────────┘                                │  • XBRL & YTW/YTC/SOFR    │
                                                            │  → Ranked Candidates tab  │
                                                            │  → Sector avgs to Econ    │
                                                            │                           │
                                                            │ Stage 2 (--deep-top N):   │
                                                            │  • Cached agy AI (BDCs)   │
                                                            │  • SEC N-CSR/NPORT (CEFs) │
                                                            │  • Triggered + Review=Yes │
                                                            └─────────────┬─────────────┘
                                                                          ▼
                                                            ┌───────────────────────────┐
                                                            │  Investment Committee     │
                                                            │  Deep-Dive Underwriting   │
                                                            │  (Buy / Swap / Pass Memo) │
                                                            └───────────────────────────┘
```

---

## 2. Macro Regime Gate (Tier 2 — The Money Printer & BDC Buzz §3)

Before acting on any buy signal, review the **`Economic Data`** tab to set position sizing and margin-of-safety hurdles:

| Indicator | Source | Tactical Interpretation |
|---|---|---|
| **ICE BofA Single-B Effective Yield** | FRED `BAMLH0A2HYBEY` | **7.0%–9.0%** = Stress / Opportunity band (deploy tranches into Tier 1/2); **6.0%–6.5%** = Rich (be selective, trim overbought). |
| **Average BDC 14-Day RSI** | Universe BDC Screen | **< 40** = Sector oversold deployment trigger (**< 36** = extreme conviction). |
| **Average BDC Discount / Premium** | Universe BDC Screen | Sector-wide valuation anchor vs. individual candidate discounts. |
| **VIX & CNN Fear & Greed Proxy** | FRED `VIXCLS` + Derived Proxy | **VIX > 22–25** and **Fear & Greed < 25** reinforce tranche buying; high greed favors patience. |
| **Liquidity Plumbing** | FRED (`WALCL`, `WRESBAL`, `RRPONTSYD`, `WTREGEN`), US Treasury Fiscal Data | Rising reserves / high T-bill issuance share = expanding liquidity; draining reserves / heavy coupon issuance = tighter margin of safety. |
| **HY OAS & MOVE Index** | FRED `BAMLH0A0HYM2`, Yahoo `^MOVE` | Widening OAS + elevated MOVE signals credit/rate stress; favor higher first-lien & stronger asset coverage. |
| **Overnight SOFR & 5Y Treasury** | NY Fed SOFR, FRED `DGS5` | Anchors fixed-to-floating preferred reset yields (`Terms` tab). |

---

## 3. Investable Universe (`Universe` & `Terms` Tabs)

The **`Universe`** tab in `Portfolio Tracker` is auto-seeded on first run and **user-editable** thereafter:

| Column | Purpose |
|---|---|
| `Symbol` | Uppercase ticker (Schwab preferred convention: `RITM-D`, `EFC-B`, `NLY-F`). |
| `Type` | `BDC`, `CEF`, `Preferred`, or `Note`. |
| `Sleeve` | Peer comparison group (e.g., `BDC`, `CEF: Taxable Muni`, `CEF: Multi-Sector`, `CEF: Senior Loan / CLO`, `CEF: Preferred`, `CEF: Utilities / Infra`, `Fixed Income: Note`, `Fixed Income: mREIT Pref`). |
| `Active` | `Yes` / `No` — set `No` to exclude a ticker from screening without deleting it. |
| `Review` | `Yes` / `No` — set `Yes` to force **Stage 2 deep extraction** on that ticker during `screen-candidates.sh`. |
| `Notes` | Free-text notes preserved across runs. |

### Default Seeded Coverage (55 Securities)
- **24 Listed BDCs:** All 8 current holdings plus 16 liquid Tier 1/2 peers (`ARCC`, `MAIN`, `HTGC`, `TSLX`, `CSWC`, `OBDC`, `GBDC`, `MSDL`, `TRIN`, `GAIN`, `GLAD`, `MFIC`, `OCSL`, `GSBD`, `NMFC`, `PFLT`).
- **18 CEFs across 5 Peer Sleeves** (at least 3 per sleeve so intra-sector **`DSSP`** and **`YSSP`** spreads are always valid):
  - *Taxable Muni:* `BBN`, `GBAB`, `NBB`
  - *Multi-Sector:* `FSCO`, `PDI`, `PDO`, `PTY`
  - *Senior Loan / CLO:* `BGT`, `EIC`, `JFR`, `XFLT`
  - *Preferred:* `FFC`, `JPC`, `LDP`, `PFO`
  - *Utilities / Infra:* `DNP`, `UTF`, `UTG`
- **13 Preferreds & Baby Bonds:** All 5 current holdings plus 8 live candidates (`AGNCN`, `EFC-C`, `GAINZ`, `NLY-F`, `NLY-G`, `RITM-A`, `RITM-B`, `RWAYL`), with contract terms automatically appended to the **`Terms`** tab without overwriting user edits.

---

## 4. Two-Stage Screening & Underwriting Process

### Stage 1: Fast Quantitative Screen (Zero AI Cost)
Runs across every active ticker in **`Universe`** (including current holdings, marked `Held = Yes` / `No`) and writes the ranked **`Candidates`** tab:

1. **BDCs (`BDC Buzz` Rubric):**
   - *Quality score:* SEC XBRL **Normalized Core NII Coverage** (`>= 105%` / `>= 110%` rewarded; `< 100%` triggers `AVOID`), **Net Debt/Equity** (`<= 1.35x`), **PIK % of Total Investment Income** (`< 5%` rewarded; `> 12%` triggers `AVOID`), and **3Y Annualized NAV ROE** from SQLite history.
   - *Entry triggers:* **14-Day RSI < 40** (`< 36` high conviction), **1Y Discount Z-Score <= -1.5**, and **Discount to NAV <= -15%**, with a macro stress bonus when Single-B Effective Yield >= 7.0%.
2. **CEFs (`Systematic Income` Rubric):**
   - *Relative value:* **1Y & 5Y Discount Z-Scores** (`<= -1.5` strong dislocation), intra-sleeve **DSSP** (`<= -3%` cheaper than sleeve median) and **YSSP** (`>= +0.5%`), **3Y Valuation-Adjusted NAV Total Return**, and **14-Day RSI**.
3. **Preferreds & Baby Bonds (`Systematic Income` Rubric):**
   - *Call-adjusted yield & credit:* **Yield-to-Worst (`YTW`)** (`>= 8.0%` attractive; `>= 9.0%` strong), **Yield-to-Call (`YTC`)** and **Call Warning** (negative YTC above par triggers `AVOID`), price vs. par, SEC **Issuer Asset Coverage**, and SOFR / 5Y UST reset spreads.

### Action Signals in `Candidates`
Rows are sorted by signal priority, then descending score (`0–100`):
- **`BUY TRIGGER`**: Score `>= 70` with active dislocation/entry trigger and no `AVOID` red flags.
- **`WATCH`**: Score `58–69` (or strong quality awaiting a better entry price/RSI).
- **`SWAP / TRIM`**: Currently held security trading rich (`Z 1Y >= +1.0`, `RSI >= 65`, `DSSP >= +4%`, or preferred > 103% of par) — compare against unheld `BUY TRIGGER` peers in the same `Sleeve` for relative-value rotation.
- **`HOLD` / `PASS`**: Fairly valued.
- **`AVOID`**: Hard rubric disqualifier (sub-100% NII coverage, >12% PIK, >2.5% FV non-accruals, or negative YTC above par).

### Stage 2: Deep Extraction on Shortlisted Candidates (`--deep-top N`)
To avoid slow/noisy AI parsing across 55 securities, deep filing extraction runs **only** on:
1. Up to `N` top-ranked unheld `BUY TRIGGER` / `WATCH` candidates (`--deep-top 5`), and
2. Any ticker manually marked **`Review = Yes`** in the `Universe` tab.

For shortlisted **BDCs**, Stage 2 runs cached `agy` AI extraction (`ai-v3` in `sec_cache.sqlite3`) on the latest `10-Q` + `10-K` + `8-K` to verify **Non-Accruals (% FV & Cost)**, **First-Lien %**, **Watchlist Trend (Ratings 3–5)**, **Fee Waivers**, and **UTI / Spillover**, then derives **BDC Tier (1–4)** and **Short-Term Target Price**.
For shortlisted **CEFs**, Stage 2 parses official SEC `NPORT-P`, `N-CEN`, and `N-CSR`/`N-CSRS` filings to populate **Distribution Coverage**, **ROC %**, and **Post-Discount Fee Drag**.

All Stage 2 outputs are cached by SEC filing accession number in SQLite—re-running never re-invokes AI until a new quarterly filing is published.

---

## 5. Operating Cadence & CLI Commands

### One-Time Setup (and Whenever You Add New Symbols to `Universe`)
Backfills 5 years of Yahoo prices/dividends, Yahoo `X<SYM>X` CEF NAVs, and SEC EDGAR BDC NAVs into `~/.local/state/findata/history.sqlite3`:
```bash
./scripts/backfill-history.sh --verbose
```
Optional scope flags: `--holdings-only`, `--universe-only`, `--range 5y`.

### Daily / Weekly Portfolio Refresh
Updates `Accounts`, `Combined`, per-account tabs, `Economic Data`, and all per-holding research tabs (appending today's prices/NAVs to SQLite):
```bash
./scripts/load-holdings.sh --verbose
```

### Candidate Screening & Rotation Scan
Runs Stage 1 across the entire `Universe`, refreshes `Candidates` and `Economic Data` (including `Average BDC 14-Day RSI` and `Average BDC Discount / Premium`):
```bash
# Fast Stage 1 screen only (~30s, zero AI calls):
./scripts/screen-candidates.sh --verbose

# Stage 1 + Stage 2 deep SEC/AI extraction on top 5 unheld triggers (plus Review=Yes):
./scripts/screen-candidates.sh --verbose --deep-top 5

# Equivalent direct CLI invocation:
findata screen --verbose --deep-top 5
```

### Investment-Committee Decision Workflow
1. Check **`Economic Data`** to confirm macro regime & sizing posture.
2. Scan **`Candidates`** for unheld **`BUY TRIGGER`** entries and held **`SWAP / TRIM`** candidates in the same sleeve.
3. For any candidate you want to underwrite further, mark **`Review = Yes`** in **`Universe`**, re-run `./scripts/screen-candidates.sh --verbose --deep-top 5`, and pass the ticker + `Economic Data` into the `investment-committee` skill for a formal multi-model Buy / Swap / Pass memo.
4. Execute staggered limit orders in tranches per `BDC Buzz` §3 execution rules (first 30 minutes or last 5 minutes of regular trading hours; mind ex-dividend dates and tax-loss seasonality).
