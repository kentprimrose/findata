#!/usr/bin/env bash
# Run the collector from any working directory, including from a scheduler.
set -euo pipefail

if [[ "${1:-}" == "--help" ]]; then
  cat <<'HELP'
Usage: scripts/run-briefing.sh [collector options]

Required environment variables:
  FINDATA_SEC_USER_AGENT  SEC identification, e.g. 'Name you@example.com'

Optional environment variables:
  FINDATA_SPREADSHEET_ID  Override the Schwab tracker spreadsheet ID
  FINDATA_STATE           SQLite path (default: ~/.local/state/findata/state.sqlite3)
  GOOGLE_ACCESS_TOKEN      Short-lived Sheets OAuth token; otherwise use gcloud ADC

Pass --dry-run to check collection without publishing to Sheets. Other arguments
are passed to the collector. Run uv sync --all-groups --locked first.
HELP
  exit 0
fi

spreadsheet_id="${FINDATA_SPREADSHEET_ID:-1R9opx1eSEqw-bSp_WYAMXFCpE6_1azRcCoE6sqpJN1M}"
: "${FINDATA_SEC_USER_AGENT:?Set FINDATA_SEC_USER_AGENT to your name and email}"

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
python="$project_dir/.venv/bin/python"
if [[ ! -x "$python" ]]; then
  printf 'Project Python not found at %s; run uv sync --all-groups --locked first.\n' "$python" >&2
  exit 1
fi

state_path="${FINDATA_STATE:-${HOME:?HOME must be set}/.local/state/findata/state.sqlite3}"
umask 077
mkdir -p -- "$(dirname -- "$state_path")"
cd -- "$project_dir"
exec "$python" -m findata.collector \
  --spreadsheet "$spreadsheet_id" \
  --state "$state_path" \
  --sec-user-agent "$FINDATA_SEC_USER_AGENT" \
  "$@"
