#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# Defaults
VERBOSE=true
DEEP_TOP="10"
DRY_RUN=false
SKIP_LOAD=false
SKIP_SCREEN=false
SKIP_ADVISE=false

# Accumulators for each stage
LOAD_ARGS=()
SCREEN_ARGS=()
ADVISE_ARGS=()

usage() {
    cat <<'EOF'
Usage: ./scripts/do-all.sh [OPTIONS]

Run the full Portfolio Tracker pipeline in order:
  1. load-holdings.sh            (update holdings, Accounts/Combined, Economic Data)
  2. screen-candidates.sh        (screen Universe -> Candidates, Stage 2 deep top N)
  3. run-investment-committee.sh (frozen packet, IC review, PDF + Google Drive upload)

Defaults:
  --verbose       enabled (disable with --quiet / -q)
  --deep-top 10   Stage 2 deep SEC/AI extraction on top 10 unheld candidates
  PDF + Drive     enabled (disable upload with --skip-upload)

Shared options:
  --schwab-config PATH    Path to Schwab config JSON (load, screen)
  --google-key PATH       Path to Google service account key JSON (load, screen, advise)
  --fred-key PATH         Path to FRED API key file (load, screen)
  --history-db PATH       Path to SQLite history DB (load, screen)
  --sec-cache PATH        Path to SQLite SEC cache (load, screen)
  --spreadsheet-id ID     Target Google Spreadsheet ID (load, screen, advise)
  --skip-ai               Skip agy AI extraction (load, screen)
  --dry-run               Dry run load & screen without writing Sheets (skips advise)
  -v, --verbose           Verbose progress output (default: on)
  -q, --quiet             Disable verbose progress output

Holdings options (load-holdings.sh):
  --history-years N       Years of TRADE history to fetch for cost basis
  --skip-history          Skip Schwab transaction history fetch
  --unmask-accounts       Write full account numbers instead of masking to last 4 digits

Screener options (screen-candidates.sh):
  --deep-top N            Stage 2 deep extraction on top N unheld triggers (default: 10)

Investment Committee options (run-investment-committee.sh):
  --symbols SYMS          Comma-separated tickers (default: held + --top-triggers)
  --top-triggers N        Top sleeve-diversified unheld BUY TRIGGERs to include
  --model MODEL           agy model ID
  --effort LEVEL          agy reasoning effort (low, medium, high, xhigh)
  --timeout SECONDS       Timeout in seconds for the agy committee run
  --reports-dir DIR       Local archive directory for reports
  --skill-dir DIR         Path to investment-committee skill directory
  --drive-folder-id ID    Target Google Drive folder ID
  --drive-oauth PATH      Path to Google Drive OAuth JSON
  --skip-sheet-update     Skip writing Target Percent / account allocations to Combined
  --skip-upload           Generate local Markdown & PDF without uploading to Google Drive

Stage control options:
  --skip-load             Skip step 1 (load-holdings.sh)
  --skip-screen           Skip step 2 (screen-candidates.sh)
  --skip-advise           Skip step 3 (run-investment-committee.sh)
  -h, --help              Show this help message and exit
EOF
}

require_value() {
    local opt="$1"
    if [[ $# -lt 2 || -z "$2" ]]; then
        echo "error: ${opt} requires a value" >&2
        exit 2
    fi
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            usage
            exit 0
            ;;
        -v|--verbose)
            VERBOSE=true
            shift
            ;;
        -q|--quiet)
            VERBOSE=false
            shift
            ;;
        --schwab-config)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            SCREEN_ARGS+=("$1" "$2")
            shift 2
            ;;
        --schwab-config=*)
            LOAD_ARGS+=("--schwab-config" "${1#*=}")
            SCREEN_ARGS+=("--schwab-config" "${1#*=}")
            shift
            ;;
        --google-key)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            SCREEN_ARGS+=("$1" "$2")
            ADVISE_ARGS+=("$1" "$2")
            shift 2
            ;;
        --google-key=*)
            LOAD_ARGS+=("--google-key" "${1#*=}")
            SCREEN_ARGS+=("--google-key" "${1#*=}")
            ADVISE_ARGS+=("--google-key" "${1#*=}")
            shift
            ;;
        --fred-key)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            SCREEN_ARGS+=("$1" "$2")
            shift 2
            ;;
        --fred-key=*)
            LOAD_ARGS+=("--fred-key" "${1#*=}")
            SCREEN_ARGS+=("--fred-key" "${1#*=}")
            shift
            ;;
        --history-db)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            SCREEN_ARGS+=("$1" "$2")
            shift 2
            ;;
        --history-db=*)
            LOAD_ARGS+=("--history-db" "${1#*=}")
            SCREEN_ARGS+=("--history-db" "${1#*=}")
            shift
            ;;
        --sec-cache)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            SCREEN_ARGS+=("$1" "$2")
            shift 2
            ;;
        --sec-cache=*)
            LOAD_ARGS+=("--sec-cache" "${1#*=}")
            SCREEN_ARGS+=("--sec-cache" "${1#*=}")
            shift
            ;;
        --spreadsheet-id)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            SCREEN_ARGS+=("$1" "$2")
            ADVISE_ARGS+=("$1" "$2")
            shift 2
            ;;
        --spreadsheet-id=*)
            LOAD_ARGS+=("--spreadsheet-id" "${1#*=}")
            SCREEN_ARGS+=("--spreadsheet-id" "${1#*=}")
            ADVISE_ARGS+=("--spreadsheet-id" "${1#*=}")
            shift
            ;;
        --skip-ai)
            LOAD_ARGS+=("$1")
            SCREEN_ARGS+=("$1")
            shift
            ;;
        --dry-run)
            DRY_RUN=true
            LOAD_ARGS+=("$1")
            SCREEN_ARGS+=("$1")
            shift
            ;;
        --history-years)
            require_value "$@"
            LOAD_ARGS+=("$1" "$2")
            shift 2
            ;;
        --history-years=*)
            LOAD_ARGS+=("--history-years" "${1#*=}")
            shift
            ;;
        --skip-history|--unmask-accounts)
            LOAD_ARGS+=("$1")
            shift
            ;;
        --deep-top)
            require_value "$@"
            DEEP_TOP="$2"
            shift 2
            ;;
        --deep-top=*)
            DEEP_TOP="${1#*=}"
            shift
            ;;
        --symbols|--top-triggers|--model|--effort|--timeout|--reports-dir|--skill-dir|--drive-folder-id|--drive-oauth)
            require_value "$@"
            ADVISE_ARGS+=("$1" "$2")
            shift 2
            ;;
        --symbols=*|--top-triggers=*|--model=*|--effort=*|--timeout=*|--reports-dir=*|--skill-dir=*|--drive-folder-id=*|--drive-oauth=*)
            opt="${1%%=*}"
            val="${1#*=}"
            ADVISE_ARGS+=("${opt}" "${val}")
            shift
            ;;
        --skip-sheet-update|--skip-upload)
            ADVISE_ARGS+=("$1")
            shift
            ;;
        --skip-load)
            SKIP_LOAD=true
            shift
            ;;
        --skip-screen)
            SKIP_SCREEN=true
            shift
            ;;
        --skip-advise)
            SKIP_ADVISE=true
            shift
            ;;
        *)
            echo "error: unknown option: $1" >&2
            echo "Run with --help for usage." >&2
            exit 2
            ;;
    esac
done

if [[ "${VERBOSE}" == true ]]; then
    LOAD_ARGS+=("--verbose")
    SCREEN_ARGS+=("--verbose")
    ADVISE_ARGS+=("--verbose")
fi

SCREEN_ARGS+=("--deep-top" "${DEEP_TOP}")
ADVISE_ARGS+=("--skip-load")

if [[ "${SKIP_LOAD}" == false ]]; then
    echo "==> [1/3] Running load-holdings.sh..."
    "${SCRIPT_DIR}/load-holdings.sh" ${LOAD_ARGS[@]+"${LOAD_ARGS[@]}"}
else
    echo "==> [1/3] Skipping load-holdings.sh (--skip-load)."
fi

if [[ "${SKIP_SCREEN}" == false ]]; then
    echo "==> [2/3] Running screen-candidates.sh..."
    "${SCRIPT_DIR}/screen-candidates.sh" ${SCREEN_ARGS[@]+"${SCREEN_ARGS[@]}"}
else
    echo "==> [2/3] Skipping screen-candidates.sh (--skip-screen)."
fi

if [[ "${DRY_RUN}" == true ]]; then
    echo "==> [3/3] Skipping run-investment-committee.sh (--dry-run)."
elif [[ "${SKIP_ADVISE}" == false ]]; then
    echo "==> [3/3] Running run-investment-committee.sh..."
    "${SCRIPT_DIR}/run-investment-committee.sh" ${ADVISE_ARGS[@]+"${ADVISE_ARGS[@]}"}
else
    echo "==> [3/3] Skipping run-investment-committee.sh (--skip-advise)."
fi
