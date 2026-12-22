#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
VENV_BIN="${REPO_ROOT}/.venv/bin/findata"

if [[ -x "${VENV_BIN}" ]]; then
    exec "${VENV_BIN}" screen "$@"
fi

exec uv run --project "${REPO_ROOT}" findata screen "$@"
