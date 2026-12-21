# Phase 1: environment and contracts

## What works

- `config/phase1.toml` is an explicit, synthetic-only configuration. Validate it with `uv run findata-config-check config/phase1.toml`. Unknown settings, a nonzero incremental AI budget, broker access and remote MCP access are rejected. Model routes are descriptive only; no models are invoked. This is an initial schema, not the complete multi-file/private-override configuration specified in `docs/PLAN.md`.
- `uv run findata-mcp-prototype` starts an MCP **stdio** server with one read-only synthetic `get_data_health` tool. It has no real market, portfolio, filesystem, broker, Google or model integration. It is not a production or network service. The test suite uses an actual MCP client over a subprocess to initialize, list and call the tool.
- The existing collector remains the `findata` command. Phase one does not deploy or schedule anything.

## Dependency and environment spike

On this Mac (Darwin ARM64), Python 3.15.3 installed and imported MCP 2.3.0 and Authlib 1.9.11 in an isolated `uv` environment. MCP 2 uses `MCPServer`, not the MCP 1 `FastMCP` API. The project pins the MCP major version in `pyproject.toml` and locks resolved dependencies in `uv.lock`. Authlib was tested only as an import; it is not a project dependency or proof of Schwab OAuth compatibility.

The following require verification on the Linux server before deployment: distribution/version, Python and MCP dependency installation, `systemd` and secret access after reboot, restricted LAN SSH, installed native harnesses, unattended auth and model availability, Ollama connectivity, and the approved Schwab app's actual permissions and callback. Google access, provider retention and data rights are also unverified. No credentials or accounts were accessed during this spike.

## Initial source and field inventory

This is a decision aid, not a license determination or an assertion that a field is available. Source permissions must be confirmed separately for storage, derivation, model transfer and publication before use. Unknown rights default to denied.

| Field / need | Candidate source | Unit and as-of | Current status / validation |
|---|---|---|---|
| Portfolio quantity, cash, cost basis | Manually initiated Schwab read API, then private Sheets snapshot | Shares or currency; broker observation time | Planned; verify app access, account coverage, reconciliation and rights |
| Price and history | Independently authorized market provider | Currency per security; market session/time and adjustment basis | Existing Sheets formulas can change and are not verified closes; provider selection pending |
| SEC issuer facts | SEC company facts and filings | Issuer-level USD; reporting period and filing date | Existing collector covers a limited subset; not BDC cash NII or REIT AFFO |
| Overnight SOFR | NY Fed | Annualized rate; effective date | Existing collector; reference rate, not a security's contractual rate |
| Dividends, NAV, CEF/BDC credit, preferred terms | Issuer filings, sponsor notices or licensed provider | Per-share/currency/percentage; declaration or reporting date | Mostly missing; verify identity, coverage, source rights and field-specific calculations |
| Economic series and news | Original Fed, NY Fed, Treasury, BLS, BEA, SEC and issuer sources | Source-specific units, publication and observation dates | Planned; check source-specific calendars, revisions and reuse rights |
| FRED / ICE | FRED and upstream owners | Series-specific | Storage, AI use and redistribution restrictions require permission or an alternative source |
| Stock Analysis | User's existing subscription | Field-specific | Plan-specific automated access, retention and model-transfer rights unverified |

## Remaining phase-one work

The broader configuration hierarchy, private overrides, full financial field dictionary, source-rights and provider-route verification, remote Linux checks, and Google/Schwab integration contracts remain unfinished. The prototype does not enforce the later production architecture or $0 spending across future components. Obtain the owner's consent before live integration, remote changes, scheduling or spending.
