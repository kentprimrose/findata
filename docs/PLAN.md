# findata — local financial research and investment committee

## Purpose and boundaries

Run an income-focused research service on the Linux home server. One read-only Model Context Protocol (MCP) server supplies financial evidence and the latest accepted Schwab holdings to authorized home-network clients. Scheduled jobs use the same evidence and the existing `investment-committee` skill to produce private reports, recommendations and performance reviews.

**Advisory only.** Never place, modify or cancel orders, transfer money, recommend brokerage margin or change holdings outside the manual Schwab sync. This specification does not authorize live account connections, publication, deployment or spending. The pilot has **$0 incremental AI budget**.

## Architecture

```text
Mac → LAN SSH → manual Linux updater → Schwab read API
                         ↓
                private Google Sheets
                Holdings + Snapshot ──────→ validated portfolio generation
                Dividends & Valuation ←─┐               │
                                        │               │
Market, filings, news, macro → collectors → market generation
                                              ↓         ↓
                                    pinned snapshot manifest
                                               │
                              shared read-only query and packet layer
                                 ├─ stdio MCP → authorized LAN clients
                                 └─ scheduler → calculations + Ollama
                                                → approved cloud reviewers
                                                → validation + vote comparison
                                                → private SQLite report history
                                                → Markdown/JSON, Google Docs, email
```

### Host, development and access

- Develop on the Mac. Push reviewed changes to Git, pull the tested revision on Linux, install from the frozen `uv` lockfile and smoke-test before activation. Run native Python with `systemd` services and timers, not Docker. Preserve the pinned Python version; test MCP SDK and OAuth dependencies before adoption. Isolate a compatible worker environment if necessary.
- Linux host: `192.168.50.130`, MSI PRO Z790-P WIFI, RTX 4070 with 12 GB VRAM, 32 GB RAM, dual NVMe SSDs and a 2 TB HDD. Ollama uses port 11434 and the dedicated 916 GB NVMe at `/mnt/space`. Benchmark local models on this hardware. Confirm the Linux distribution/version and service account environment before deployment.
- Start MCP per session over local stdio or stdio through restricted SSH from authorized Mac, Linux and other LAN clients. Use fixed server commands, trusted keys, restricted identities and LAN-only firewall rules for IPv4 and IPv6. No public listener, internet forwarding or off-LAN access. Ollama is not the MCP endpoint. Google Docs provides off-site report access.
- Preserve the existing `findata` CLI and its tests. The current `src/findata/schwab.py` is a **spreadsheet adapter**, not a broker client. Add a separate broker module. Retain the existing Schwab Income Portfolio Tracker for watchlists and curated research, not as a substitute for broker holdings. Preserve its range ownership, identity, input-change and readback protections. Retirement of that tracker is a future decision.

### Configuration and secrets

Use validated TOML. Keep shared configuration in Git, private overrides outside the checkout and secrets in a Linux secret store. Private overrides take precedence over defaults but cannot bypass safety rules. Reject invalid settings at startup. Record a sanitized configuration version with each run.

| Location | Contents |
|---|---|
| `config/models.toml` | Reviewer roles, model IDs, effort, preferred routes, approved alternatives, timeouts and quorum |
| `config/schedule.toml` | Central-time schedule, market calendar, deadlines, event severity and monitoring policy |
| `config/investment-policy.toml`, `config/scoring.toml` | Income policy supplement, lifecycle, asset-class rules, evidence gates, voting and sizing |
| `config/data-sources.toml`, `config/benchmarks.toml` | Providers, field coverage, rights, freshness, benchmarks and evaluation horizons |
| `~/.config/findata/accounts.toml`, `notifications.toml` | Private account mappings, spreadsheet and folder IDs, owner email and delivery settings |
| `~/.config/findata/personal-policy.toml`, `providers.toml` | Personal targets, approved limits, enabled routes, budgets and secret references only |

Use dedicated service identities, minimal inherited environments, private state directories (0700), files and journals (0600), encrypted backups and tested restoration. Keep credentials, financial data, reports and transcripts out of Git. Redact logs, errors, callback URLs and notifications. Only the relevant worker can retrieve each secret. Test unattended access after reboot without a logged-in desktop.

## Portfolio lifecycle

### Manual Schwab synchronization

1. The owner initiates `portfolio refresh` over LAN SSH from the Mac for initial setup and after manual portfolio changes. Never schedule it. The owner already has an approved Schwab application. Verify enabled products, account access, callback requirements, token behavior, entitlements, rates and permitted storage against current registered-app documentation.
2. Keep broker credentials on Linux. Reuse valid authorization; refresh under a lock and atomically persist rotation. When required, reauthorize interactively in the Mac browser using the registered callback over a protected local connection, one-use state and PKCE if supported. Verify the callback without opening a public listener. Never automate login or capture passwords/MFA. Support disconnect and credential purge. Do not hardcode an estimated consent lifetime.
3. Separate OAuth operations from an explicit GET-only allowlist of required Schwab resource endpoints. Reject order and transfer routes regardless of method. Never expose a generic proxy. Retrieve all accessible accounts, check completeness and reconcile totals. Handle cash sweeps, currencies, shorts, multipliers, corporate actions, unknown symbols and unexpected omissions. Never infer a sale from a missing row. Quarantine discrepancies for owner review.
4. Publish to a **new private Google Sheets spreadsheet**, separate from the tracker. Update `Holdings` and `Snapshot` together, removing obsolete rows. Verify the result by reading it back. Keep the last accepted generation on cancellation, failed sync or failed validation; reconcile an uncertain write before retrying. Only the manual writer can change these tabs.
5. Record one position per account and security: account alias and type, stable instrument ID, ticker, name, asset class, quantity, average and total cost basis, dividend reinvestment status if available and snapshot date. Record cash once per account. Include schema version, snapshot ID, broker observation time, publication time, row count and checksum in `Snapshot`. Exclude actual account numbers, broker hashes, individual tax lots, order and transaction history from this spreadsheet.

### Daily holdings import and research updates

- Read and validate the last verified publication with a read-only identity. Use unchanged holdings **indefinitely** without expiration, reminders or age-based restrictions. Show the broker as-of date separately from current research and valuation timestamps. No scheduled Schwab requests; expired consent alone has no effect on daily runs.
- If the sheet is unreadable, inconsistent, unexpectedly edited or incomplete, retain the last good snapshot for dated reference, flag the issue and suppress portfolio actions. Continue independent market and news coverage. Flag possible reinvestment or corporate-action discrepancies without silently changing quantities. Revaluations are estimates, not live broker balances.
- A separate daily publisher can write only the protected spreadsheet’s `Dividends & Valuation` tab. Link by stable security ID. Refresh prices, NAV, discount/premium, dividend frequency, amount per share, yield, ex-date and payment date. Record currency, period, source, status, dates and holdings snapshot ID. Separate regular from special and announced from estimated distributions. Mark gaps rather than passing off old data as current.
- Calculate discount as `100 × (NAV − price) / NAV` for positive, date-comparable NAV; negative means premium. Show both dates. Recalculate position values and weights locally. Exclude research cells from the holdings checksum. Verify the snapshot ID before and after updates; reject mismatches and retry against the new snapshot.
- Report every account, the combined portfolio and exactly two consolidated groups: **Taxed** (savings and traditional IRA) and **Non-Taxed** (Roth IRA and HSA; currently no Schwab HSA). These are reporting labels. Flag unmapped accounts but include them in the overall total. Aggregate positions without duplicating cash or income and recompute ratios from underlying values.

## Evidence platform and MCP

### Acquisition and coverage

Use free permitted sources first. Retain Stock Analysis where its subscription permits the intended use; link manually where necessary. Avoid reliance on other subscriptions that may be discontinued. Measure gaps and their impact before proposing paid supplements. Obtain approval before any new spending.

Maintain a field dictionary specifying asset class, unit, source authority, date conventions, derivation, verification, freshness and separate permissions for acquisition, storage, retention, calculation, model transfer and delivery. Deny uncertain uses. Backfill the maximum permitted history and document actual coverage. Do not assume public access authorizes storage or model use.

| Domain | Required coverage and checks |
|---|---|
| Portfolio and income | Allocation, concentration, projected income, yield on cost, distributions, growth, cuts, calendars and corporate actions including splits, mergers, calls, tenders and rights offerings |
| Market and technical | Independent scheduled source not dependent on Schwab login. Prices, adjusted and unadjusted OHLCV, volume, averages, RSI, trend, momentum, support, resistance and volatility. Verify session, delay, adjustments and symbol coverage. Never use mutable Sheets formulas as confirmed closes. |
| BDCs and CEFs | NAV, coverage, NII, PIK, waivers, non-accruals, leverage, UNII, ROC, fees, discount history, Z-scores and NAV total return. Require aligned series, sufficient calendar history and corporate-action treatment. |
| Preferreds and baby bonds | Prospectus and amendments, coupon, reset benchmark, spread, floors, call terms, maturity, yield to call and yield to worst. Overnight SOFR alone is not a contractual rate. |
| REITs and equities | FFO, AFFO, debt maturities, payout ratios, earnings, cash flow, valuation and dividend sustainability. GAAP net income is not recurring cash NII or AFFO. |
| Economic conditions | Inflation, jobs, GDP, rates, Fed liquidity, Treasury issuance, credit spreads, volatility and upcoming releases. Prefer permitted original Fed, NY Fed, Treasury, BLS and BEA sources. Check expected publication dates and revisions; never silently forward-fill missing signals. |
| News, insiders and options | Dated SEC filings, issuer releases, earnings, industry news, ownership changes, insider purchases/sales, open interest, IV, skew and unusual activity when evidenced. Form 4 code P alone does not establish an open-market purchase; chains alone do not prove institutional sweeps. |

- Reuse the existing SEC and SOFR adapters where valid. Respect SEC fair access, declared user agent and shared throttling. Treat the current 180/460-day quarterly/annual freshness limits as ceilings, invalidating earlier when appropriate. FRED terms restrict archiving and certain AI-related uses. Do not ingest FRED into this historical pipeline without appropriate permission. Verify upstream ICE, index, news, newsletter and sponsor rights separately.
- Prioritize holdings, then watchlist, comparable securities and proactive income opportunities. Select peers by asset type, credit and relevant terms. Screen candidates before expensive reviews. Keep opportunities separate from holdings and never edit watchlists automatically.
- For gaps, have Ollama extract candidates from permitted primary sources with page/table, passage, units and period. Independently check the source and recompute derived values where possible. Use approved cloud verification only where permitted. Model agreement alone is insufficient. Escalate unresolved or contradictory cases for manual review; exclude them from scoring until resolved. Record reviewer, source, dates and expiry for overrides. Recheck amendments.

### Storage and consistency

Use separate SQLite stores for market evidence, private portfolio generations and private reporting history. Migrate schemas explicitly. Resolve issuer versus security identity, vendor aliases over time, exchange, currency, instrument series and applicable terms. Never map a preferred or bond to its issuer’s common stock.

Store decimal-safe observations with value, unit, period, publication/first-known time, retrieval time, revision, parser/formula version, evidence ID, source, rights, status and gap reason. Preserve revisions and select only information known at the analysis cutoff. Separate successful collection from completeness of coverage.

Stage remote fetches outside database write locks. Validate and commit immutable market and portfolio generations independently, then atomically publish one private manifest referencing both. Do not assume cross-file WAL transactions are crash-atomic. Publish a separate market-only pointer without portfolio metadata. Pin each query sequence and briefing to a manifest; reject mixed generations. Retain in-use versions and clean up abandoned generations safely.

### Read-only MCP contract

Use one server implementation with a market-only default and a separately authorized owner profile fixed by trusted launch configuration and OS permissions, never by a model argument. Market-only views must not reveal portfolio membership via filters or metadata. Owner access can return approved holding details. Enforce read-only storage access. No broker credentials, arbitrary SQL, external fetches, shell, file, write, refresh or trading tools. Keep stdout protocol-only.

| Proposed tools | Result |
|---|---|
| `get_data_health`, `list_snapshots` | Run status, source availability, snapshot IDs and freshness |
| `resolve_instrument`, `list_universe` | Canonical identity, aliases, applicability and ambiguity |
| `get_observations`, `get_history` | Dated values, derivations and evidence, including unavailable fields |
| `get_events_and_news`, `get_macro_conditions` | Dated developments, economic releases, revisions, links and coverage limits |
| `get_portfolio_summary`, `get_positions` | Owner-only account, group and consolidated views |
| `get_coverage_gaps`, `build_committee_packet` | Versioned rubric evidence, missing inputs and fixed packet hash |

Bound and paginate queries. Return as-of time, source, evidence ID, units where applicable, status and freshness. Interactive and scheduled analysis share this query layer; models receive frozen packets, not unrestricted tools.

## Investment policy

Keep the shared `investment-committee` skill unchanged. Implement a versioned project supplement in `findata` with explicit precedence over conflicting score and execution rules. Pin the skill, applicable references, supplement, evidence, calculations and model versions for every full review.

- **Objective:** Maximize sustainable income while preserving capital and seeking capital appreciation that supports income growth in line with inflation. Target **8–10% annual yield** on the entire portfolio, including cash and dry powder, not on each security. No current dollar income target. Explain shortfalls rather than relaxing underwriting.
- **Yield:** Use forward sustainable recurring income divided by current portfolio market value as the primary measure. Also show invested-only yield excluding reserve assets and their income. Report current yield, yield on cost, trailing, forward and sustainable yields where supported. Separate specials and estimates. Do not infer actual receipts from holdings alone.
- **Lifecycle:** Start in Accumulation. Collect distributions as cash for manual reinvestment; no current withdrawals. Only the owner can move to Transition (prepare reserves and reduce income volatility) or Retirement (fund spending and preserve purchasing power), after reviewing income, spending, reserves and risk settings.
- **Purchasing power:** Compare recurring income growth over matching periods with CPI-U, PCE inflation and a configurable personal target. Separate organic growth from contributions, withdrawals and reinvestment where evidence permits.
- **Preferred universe:** Generally prioritize BDCs, CEFs, preferreds, baby bonds, equity REITs, mortgage REITs, dividend-paying equities, dividend growth stocks, covered-call ETFs, other income ETFs, CLO equity/debt funds, MLPs, corporate bonds, municipal bonds, Treasuries, money market funds and international income securities, in that order. Consider other investments when warranted. Treat Treasuries and money market funds primarily as dry powder.
- **Funding:** Propose dynamic reserves based on valuation, credit conditions and opportunities. Explain the reserve range and income effect; numerical bounds remain configurable. Verify available cash or identified sale proceeds. Exclude margin buying power. Assess leverage within investments separately.
- **Concentration:** First measure actual exposure by security, issuer across instruments, industry, asset class and contribution to income. Have each committee member propose limits and scope; present differences and activate only owner-approved limits. Recommend reductions to restore compliance. Exceptions require unanimous support, with the affected limit, proposed exposure and justification disclosed. Voting thresholds are not concentration limits.
- **Ownership:** Fundamentals govern purchases and exits. Price declines with intact income and credit can warrant accumulation. Check for permanent impairment, NAV erosion and distribution risk. Technical signals prompt review, not automatic exits. Treat conflicting Single-B bands (7.5–9% versus 7–9%) and closing windows (last 30 versus 5 minutes) as context, not binding triggers. State what would invalidate the fundamental thesis.
- **Replacements:** Compare both legs with holding the original security. Consider sustainable income, risk, diversification, tax effects, costs and capital preservation. Require meaningful net benefit. Identify unknown costs and taxes rather than assuming zero.

### Scoring and recommendation safeguards

Define asset-specific weights, mandatory inputs, supplementary inputs, vetoes, peer sets and continuous scoring boundaries. Prioritize distribution sustainability and capital preservation. Separate fundamental quality from valuation and action eligibility. Validate each class against hand-scored cases before activation; do not reuse uncalibrated 100-point thresholds on changed scales.

Missing mandatory evidence blocks BUY, ADD and the purchase leg of REPLACE. Missing supplementary evidence reduces confidence. Keep unsupported scores null and report completeness separately. Never infer a sale from missing data. Verify BDC ex-PIK coverage, waivers, leverage and non-accruals, and applicable preferred/bond call terms. Unsupported assets receive factual assessments until their policy is validated.

Preserve the five skill headings: `[VERDICT]`, `[CLASSIFICATION & SCORECARD]`, `[CROSS-NEWSLETTER ALIGNMENT]`, `[TACTICAL EXECUTION & INVALIDATION]`, `[RISK FLAGS & VERIFICATION GAPS]`. Retain the base verdict where supported and explain policy overrides. Describe framework alignment, not presumed newsletter opinions. Label incomplete assessments explicitly.

Use **BUY, ADD, HOLD, WATCH, TRIM, SELL, REPLACE, AVOID, REVIEW REQUIRED**. For actionable proposals show account placement, funding, price limits, share quantities, dollar amounts, current and proposed weights, expected annual income change, risks and assumptions. Validate sizing, units, arithmetic, evidence and eligibility independently. Omit unsupported numbers and flag review needs.

## AI processing and committee protocol

- **Capability-first hybrid:** Local Ollama handles preparation, extraction, classification and preliminary analysis. Python computes verified metrics, totals and voting. Cloud reviewers perform in-depth reasoning and allocation analysis. Treat news and filings as untrusted inputs; isolate model calls from shell, delivery, broker and unrestricted tools. Web searches require explicit authorization. Reject unverified links and remote embeds.
- **Approved committee inputs:** tickers, names, permitted research and market data, membership, account aliases and types, weights, dividend income percentages, per-share cost basis, exact quantities, dollar values and cash balances. Minimize each packet. Never transmit actual account numbers, hashes, credentials, tokens or raw broker responses. Verify provider retention and downstream routes before use. Local CLI execution alone does not imply local inference.
- **Initial roster:** Claude Opus 5.5, GPT-6.3-Astra and Gemini 4 Neon, each at high effort. Prefer supported noninteractive native Claude Code, Codex and Agy CLIs respectively. Verify scheduler identity, authentication, automation terms, actual model/effort, output formats and tool restrictions. Do not depend on interactive Herdr sessions. Configure direct APIs, OpenCode and OpenRouter as alternatives separately from model identity. Change supported models, subscriptions and routes without code edits. Never silently reroute.
- **Round 1:** Blind independent scoring from the same frozen evidence and policy. **Round 2:** Anonymized challenge of differences of at least 3 pillar points or 10 total points, with evidence-backed revisions. **Round 3:** Independent final recommendations after challenges. Code compares votes, timing, allocations and dissent. A narrator can summarize but not override votes.
- **Voting:** Ordinary actions require a strict majority. Full exits, including complete replacements, and significant changes require unanimity. Significant means an absolute consolidated portfolio weight change of at least **2 percentage points** or a change of at least **25% of an existing position**, measured at the same prices before rounding. Only the weight test applies to new positions. Keep both thresholds configurable. Report all proposals, votes, reasons, dissent and uncertainty, including unendorsed proposals.
- **Failure:** Retry the same model and effort only via an approved route within budget and deadline. Never count the same model twice. If necessary, continue with two distinct reviewers completing all rounds on identical evidence; repeat affected exchanges. A 2–0 vote qualifies for any action but prominently flag **Reduced committee — additional personal review required**. A split is unresolved. With fewer than two, publish only a factual digest and gaps.
- **Pilot spending:** Enforce **$0 incremental AI spend** across all jobs, including verification, narration, retries and failover. Use local inference and confirmed included subscription capacity only. Disable metered or uncertain-cost routes before dispatch. Never assume CLI subscriptions cover APIs. If insufficient, notify the owner with the affected task, cause, no-cost fallback, estimated incremental cost and proposed cap. Require explicit approval before spending.
- **Benchmark costs:** Record tokens, time, effective route and quota usage without logging sensitive prompts. A full batch uses approximately three calls per reviewer before narration or retries. Measure representative daily, event and weekly runs. Project typical and high-volume monthly costs, identify unavailable measurements and set an ongoing budget only after review.

## Schedule and incident handling

Use `systemd` one-shot jobs and persistent timers in **America/Chicago**. Use exchange calendars, DST, holidays and early closes; never assume a bar is final solely from the clock. These are configurable Central Time targets. Collect daily evidence independently of the trading calendar; skip market-session jobs on nontrading days.

| When | Job |
|---|---|
| Daily 5:30 AM | Import holdings, refresh financial data, economic indicators and overnight news; update dividend and valuation fields |
| Trading days 6:30 AM | Start daily portfolio analysis with Ollama and one configured cloud model |
| Trading days 7:00 AM | Publish and email the morning briefing, explicitly distinguished from a committee vote |
| Trading days 3:30 PM | Collect verified closing prices and update valuations |
| Trading days 4:00 PM | Run deterministic and Ollama checks for significant moves, threshold breaches and material events |
| Trading days 5:00 PM | Publish and email the post-market report |
| Daily 8:00 PM | Scan late filings, announcements and economic news |
| Saturday 6:00 AM | Begin full committee review of the portfolio, allocations and opportunities |
| Saturday 9:00 AM | Publish and email the weekly committee report |
| Sunday 6:00 PM | Review the upcoming economic calendar, earnings and dividend events |
| On demand | Full portfolio or individual security review at user-selected depth |

Classify events **upon detection**, not only at the afternoon check. These scans are not continuous monitoring. Deduplicate related events, retain the highest severity and run targeted committee reviews for affected holdings.

| Severity | Examples | Response |
|---|---|---|
| Critical | Dividend suspension, default, bankruptcy | Send an immediate factual alert without waiting for model output; start committee review and follow up |
| High | Dividend cut, material credit deterioration, redemption | Same-day targeted committee review; alert if completion is blocked |
| Moderate | Earnings release, notable NAV movement | Include in the next scheduled analysis; escalate if evidence warrants |
| Informational | Routine dividend declaration | Include in the daily briefing |

Also assess distribution increases, portfolio changes, unusual price moves and macro shocks by impact. Enforce locks, bounded retries, deadlines and missed-run checks. Use durable event and delivery IDs. On failure or missed deadlines, publish clearly labeled available facts and gaps, not stale results presented as new or a fictitious committee vote. Keep critical alerts independent of long-running reviews.

## Reports, delivery and historical evaluation

- Maintain a private Google Drive `Investment Research` folder with individual historical Google Docs under `Daily Briefings`, `Weekly Committee Reports`, `Material Events` and `Research Opportunities`. Update a separate `Current Portfolio Dashboard` linking to validated reports. Failed refreshes leave the last good dashboard visibly dated.
- Lead with decisions, income effects, risks and gaps. Follow with account and consolidated analysis, concentrations, dated holdings and price evidence, dividend calendar, NAV discounts, macro context, linked news, opportunities, full available scorecards, individual reasoning and dissent. Separate fact from inference. Mark incomplete reviews.
- A dedicated publisher emails the owner a concise summary and access-controlled link. Keep aliases, balances, quantities and secrets out of email. No public sharing. Use an idempotent outbox keyed by report type, session/event and destination. Reconcile uncertain deliveries before retrying.
- Keep private SQLite as authoritative reporting history plus local Markdown and versioned JSON exports. Store immutable original packets where permitted, source references, votes, policy and model versions, recommendations, corrections, delivery receipts and outcome observations with stable IDs. Retain reports, exports and performance records indefinitely where permitted. Enforce source-specific limits and separate retention for credentials, logs and raw responses.
- Freeze each recommendation and its assumptions. Evaluate at **7, 30, 90 and 180 days; 1, 3 and 5 years**. Use consistent market dates, currency, corporate-action adjustments and distribution conventions. Note incomplete periods, missing prices and unfilled limits. Longer horizons matter more for income investing.
- **Emphasize income sustainability, income growth and capital appreciation.** Report dividend changes and cuts, recurring income gained or lost, price changes, total return, impairment, reversals and replacement versus retention. Separate price appreciation from distributions. Evaluate each model, dissent and committee outcome on comparable samples. Label hypothetical results separately from confirmed trades and actual receipts. Do not automatically change policy based on results.
- Include all applicable benchmarks: S&P 500 total return, SCHD, BIZD, PFFA, PFF, VNQ, CEFS or a suitable CEF benchmark, high-yield corporate bonds, short-term Treasury bills, CPI-U, PCE, the original holding and a frozen do-nothing portfolio. Compare like periods and relevant asset classes, document proxy limitations and distinguish inflation comparisons from investable returns. Flag unavailable or restricted data rather than inventing a proxy return.

## Implementation sequence and acceptance criteria

1. **Environment and contracts.** Verify Linux version, service identity, frozen dependencies, LAN SSH, CLI capabilities, existing Schwab app, data rights and Google permissions. Define schemas, configuration and secret references. Pass a synthetic stdio smoke test without live credentials.
2. **Evidence store and digest.** Implement migrations, instrument mapping, source adapters, historical backfill, verification and snapshot publication. Produce a reproducible, sourced factual digest and coverage report. Test revisions, stale evidence, provider failures and crash recovery between store commits.
3. **Portfolio integration.** Test synthetic accounts first, then an authorized live pilot. Verify manual login and reauthorization, read allowlist, reconciliation, atomic Sheets updates, long-unchanged holdings, protected tabs, independent daily publishing and simultaneous refresh recovery.
4. **MCP and analytics.** Exercise every tool from Mac and Linux. Verify unauthorized and off-LAN access fails, read-only enforcement, privacy separation and manifest pinning during pagination. Validate individual, group and total calculations; test dry-powder exclusion, income, inflation and price/NAV dates.
5. **Policy and research.** Implement the project supplement, evidence gates, peer selection, discovery and lifecycle settings. Validate class-specific hand-scored examples. Use actual authorized exposures to solicit proposed concentration limits for owner approval. Test unanimous exceptions, boundary cases, no-margin funding and unsupported assets.
6. **Committee and budget.** Verify blind scoring, anonymized challenges, dissent, strict voting, reduced panels, route changes without code edits and accurate fallback labels. Test paid-route refusal and owner notification at $0. Benchmark included routes before proposing additional funds.
7. **Scheduling, reports and evaluation.** Deploy timers only after authorization. Exercise DST, holidays, missed jobs, all severity levels, duplicate events, failed delivery and late reports. Verify private Docs, email redaction, SQLite restore, reproducible exports and all evaluation horizons with a simulated clock.
8. **Shadow operation.** Run alongside the existing workflow for at least ten trading days and two weekends. Include real on-demand reauthorization, reboot recovery and a delivery failure drill. Require no unexplained account differences, privacy breaches, duplicate deliveries, incremental AI charges or unsupported actions before owner sign-off.

Throughout, run `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` and `uv run ty check`. Use synthetic fixtures, adversarial news, invented-number tests and privacy canaries across tools, prompts, logs, notifications and reports. Verify actual permissions and network boundaries, not just prompts.

## Design provenance and references

Native Claude Opus 5.5, GPT-6.3-Astra and Gemini 4 Neon independently planned at high effort and reviewed each other’s full reports. The owner’s subsequent decisions govern this specification, including manual Schwab refresh, authorized cloud inputs, collective voting and the tiered schedule.

- [Schwab Trader API – Individual](https://developer.schwab.com/products/trader-api--individual) and [secondary OAuth context](https://schwab-py.readthedocs.io/en/latest/auth.html)
- [MCP transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
- [SEC developer resources](https://www.sec.gov/about/developer-resources)
- [FRED legal terms](https://fred.stlouisfed.org/legal/terms/)
- [SQLite cross-database transaction limitations](https://www.sqlite.org/lang_attach.html)
