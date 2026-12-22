"""End-to-end Investment Committee CLI runner: refresh -> agy -> PDF -> Drive."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from findata.drive import (
    DEFAULT_ADVICE_FOLDER_ID,
    DEFAULT_DRIVE_OAUTH_PATH,
    DriveUploadError,
    upload_pdf_to_drive,
)
from findata.fixed_income import TERMS_TAB_NAME
from findata.holding_tabs import ECONOMIC_TAB_NAME, build_candidate_detail_rows
from findata.holdings import CASH_SYMBOL, DRY_POWDER_SYMBOLS, format_security_type
from findata.packet import (
    COMBINED_TAB,
    _held_symbols_from_sheet,
    _top_trigger_symbols_from_sheet,
    build_packet_markdown,
)
from findata.schwab import (
    SchwabError,
    fetch_daily_closes,
    fetch_quote_snapshot,
    load_schwab_config,
)
from findata.screener import (
    CANDIDATES_TAB_NAME,
    DEFAULT_GOOGLE_KEY,
    DEFAULT_SCHWAB_CONFIG,
    DEFAULT_SPREADSHEET_ID,
    _account_tabs_from_sheet,
)
from findata.sec_ai import resolve_agy_bin
from findata.sec_bdc import BDC_OVERRIDES_TAB_NAME
from findata.sheets import SheetsClient, SheetsError
from findata.technicals import compute_rsi_14
from findata.universe import UNIVERSE_TAB_NAME

DEFAULT_REPORTS_DIR = "~/.local/state/findata/reports"
DEFAULT_SKILL_DIR = "~/.gemini/antigravity-cli/skills/investment-committee"
DEFAULT_AGY_MODEL = "gemini-4-neon-high"
DEFAULT_AGY_EFFORT = "high"
DEFAULT_TOP_TRIGGERS = 10
DEFAULT_CHROME_PATHS: tuple[str, ...] = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)

_PDF_CSS = """
@page { size: letter; margin: 0.6in 0.65in; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, sans-serif;
  font-size: 9.5pt;
  line-height: 1.42;
  color: #1a1f24;
}
h1 {
  font-size: 16pt;
  color: #0f2942;
  border-bottom: 2px solid #0f2942;
  padding-bottom: 4px;
}
h2 {
  font-size: 12.5pt;
  color: #163b5c;
  border-bottom: 1px solid #d0d7de;
  padding-bottom: 2px;
  margin-top: 16px;
  page-break-after: avoid;
}
h3 { font-size: 10.5pt; color: #1f4e79; margin-top: 12px; page-break-after: avoid; }
table {
  border-collapse: collapse;
  width: 100%;
  margin: 8px 0 12px;
  font-size: 8.5pt;
  page-break-inside: auto;
}
thead { display: table-header-group; }
tr { page-break-inside: avoid; }
th {
  background-color: #eef3f8;
  color: #0f2942;
  text-align: left;
  font-weight: 600;
  border: 1px solid #c5cfd9;
  padding: 4px 6px;
}
td { border: 1px solid #d8dee4; padding: 4px 6px; vertical-align: top; }
tr:nth-child(even) td { background-color: #fafbfc; }
code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 8.5pt;
  background: #f3f5f7;
  padding: 1px 3px;
  border-radius: 3px;
}
blockquote {
  border-left: 3px solid #1f4e79;
  margin: 8px 0;
  padding: 2px 10px;
  color: #3b4652;
  background: #f8fafc;
}
#title-block-header { display: none; }
#TOC {
  background: #f8fafc;
  border: 1px solid #d0d7de;
  border-radius: 4px;
  padding: 10px 14px;
  margin: 10px 0 18px;
  page-break-inside: avoid;
}
#TOC ul { margin: 4px 0; padding-left: 18px; }
#TOC li { margin: 2px 0; font-size: 9pt; }
#TOC a { color: #0f2942; text-decoration: none; }
#TOC > ul { padding-left: 14px; }
#toc-title {
  font-size: 11pt;
  font-weight: 600;
  color: #0f2942;
  margin: 0 0 6px;
}
"""


class AdviseError(RuntimeError):
    """Raised when an Investment Committee report pipeline step fails."""


_SYMBOL_TOKEN_RE = re.compile(r"^[A-Z0-9]{1,6}(?:-[A-Z])?$")
_PCT_VALUE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _clean_md_cell(raw: str) -> str:
    return raw.strip().strip("*` ").strip()


def _parse_table_targets(table_lines: Sequence[str]) -> dict[str, float]:
    if len(table_lines) < 3:
        return {}
    header = [
        _clean_md_cell(c).lower() for c in table_lines[0].strip().strip("|").split("|")
    ]
    sym_idx = next((i for i, h in enumerate(header) if h in ("ticker", "symbol")), None)
    target_idx = next(
        (i for i, h in enumerate(header) if "target %" in h or "target percent" in h),
        None,
    )
    if sym_idx is None or target_idx is None:
        return {}

    parsed: dict[str, float] = {}
    for line in table_lines[2:]:
        cells = [_clean_md_cell(c) for c in line.strip().strip("|").split("|")]
        if max(sym_idx, target_idx) >= len(cells):
            continue
        sym = cells[sym_idx].upper()
        if not _SYMBOL_TOKEN_RE.match(sym) or sym == "TOTAL":
            continue
        match = _PCT_VALUE_RE.search(cells[target_idx])
        if match:
            parsed[sym] = round(float(match.group(1))) / 100.0
    return parsed


def extract_target_percents_from_report(markdown_text: str) -> dict[str, float]:
    """Extract rounded integer ``Target %`` decimals per symbol from IC Markdown.

    Reads Markdown tables containing both ``Ticker``/``Symbol`` and ``Target %``
    columns. Later tables (such as ``[WRITE-BACK PROPOSALS]`` -> ``Combined``)
    take precedence over earlier summary tables if both specify the same symbol.

    Args:
        markdown_text: Rendered Investment Committee Markdown report.

    Returns:
        Mapping of uppercase ticker to decimal target weight (e.g. ``0.06``).
    """
    targets: dict[str, float] = {}
    current_table: list[str] = []
    for line in markdown_text.splitlines():
        if line.strip().startswith("|") and "|" in line.strip()[1:]:
            current_table.append(line)
        else:
            if current_table:
                targets.update(_parse_table_targets(current_table))
                current_table = []
    if current_table:
        targets.update(_parse_table_targets(current_table))
    return targets


def _parse_table_types(table_lines: Sequence[str]) -> dict[str, str]:
    if len(table_lines) < 3:
        return {}
    header = [
        _clean_md_cell(c).lower() for c in table_lines[0].strip().strip("|").split("|")
    ]
    sym_idx = next((i for i, h in enumerate(header) if h in ("ticker", "symbol")), None)
    type_idx = next((i for i, h in enumerate(header) if h == "type"), None)
    if sym_idx is None or type_idx is None:
        return {}
    parsed: dict[str, str] = {}
    for line in table_lines[2:]:
        cells = [_clean_md_cell(c) for c in line.strip().strip("|").split("|")]
        if max(sym_idx, type_idx) >= len(cells):
            continue
        sym = cells[sym_idx].upper()
        sec_type = cells[type_idx]
        if _SYMBOL_TOKEN_RE.match(sym) and sym != "TOTAL" and sec_type:
            parsed[sym] = sec_type
    return parsed


def _split_account_cell(raw: str) -> list[str]:
    invalid = {"", "recommended", "tbd", "n/a", "na", "-", "—", "none"}
    parts = [p.strip() for p in re.split(r"[,;/]", raw)]
    return [p for p in parts if p and p.lower() not in invalid]


def _parse_table_accounts(table_lines: Sequence[str]) -> dict[str, list[str]]:
    if len(table_lines) < 3:
        return {}
    header = [
        _clean_md_cell(c).lower() for c in table_lines[0].strip().strip("|").split("|")
    ]
    sym_idx = next((i for i, h in enumerate(header) if h in ("ticker", "symbol")), None)
    acct_idx = next(
        (i for i, h in enumerate(header) if h in ("account", "account name")),
        None,
    )
    if sym_idx is None or acct_idx is None:
        return {}
    parsed: dict[str, list[str]] = {}
    for line in table_lines[2:]:
        cells = [_clean_md_cell(c) for c in line.strip().strip("|").split("|")]
        if max(sym_idx, acct_idx) >= len(cells):
            continue
        sym = cells[sym_idx].upper()
        if not _SYMBOL_TOKEN_RE.match(sym) or sym == "TOTAL":
            continue
        accounts = _split_account_cell(cells[acct_idx])
        if not accounts:
            continue
        if sym in DRY_POWDER_SYMBOLS:
            bucket = parsed.setdefault(sym, [])
            for acct in accounts:
                if acct not in bucket:
                    bucket.append(acct)
        else:
            parsed[sym] = accounts[:1]
    return parsed


def extract_recommended_accounts_from_report(
    markdown_text: str,
) -> dict[str, list[str]]:
    """Extract ``Symbol -> [Account Name]`` allocations from IC Markdown tables.

    Later tables (such as ``[WRITE-BACK PROPOSALS]`` -> ``Combined``) take
    precedence over earlier summary tables if both specify the same symbol.
    Dry-powder securities (``DRY_POWDER_SYMBOLS``) may map to multiple accounts;
    all other securities are constrained to a single account.

    Args:
        markdown_text: Rendered Investment Committee Markdown report.

    Returns:
        Mapping of uppercase ticker to list of actual account names.
    """
    accounts: dict[str, list[str]] = {}
    current_table: list[str] = []
    for line in markdown_text.splitlines():
        if line.strip().startswith("|") and "|" in line.strip()[1:]:
            current_table.append(line)
        else:
            if current_table:
                accounts.update(_parse_table_accounts(current_table))
                current_table = []
    if current_table:
        accounts.update(_parse_table_accounts(current_table))
    return accounts


def extract_symbol_types_from_report(markdown_text: str) -> dict[str, str]:
    """Extract ``Symbol -> Type`` labels from IC Markdown summary tables."""
    types: dict[str, str] = {}
    current_table: list[str] = []
    for line in markdown_text.splitlines():
        if line.strip().startswith("|") and "|" in line.strip()[1:]:
            current_table.append(line)
        else:
            if current_table:
                types.update(_parse_table_types(current_table))
                current_table = []
    if current_table:
        types.update(_parse_table_types(current_table))
    return types


def build_report_filename(timestamp: datetime | None = None) -> str:
    """Return a chronologically sortable PDF filename with local timestamp."""
    now = timestamp or datetime.now().astimezone()
    stamp = now.strftime("%Y-%m-%d_%H%M%S")
    return f"{stamp}_Investment-Committee-Advice.pdf"


def resolve_chrome_bin(explicit: str | None = None) -> str | None:
    """Locate Google Chrome or Chromium for headless PDF rendering."""
    if explicit:
        return explicit if Path(explicit).is_file() else shutil.which(explicit)
    for candidate in DEFAULT_CHROME_PATHS:
        if Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def render_markdown_to_pdf(
    markdown_text: str,
    pdf_path: Path,
    *,
    title: str = "Investment Committee Advice",
    chrome_bin: str | None = None,
) -> Path:
    """Render Markdown into a cleanly styled PDF via ``pandoc`` + headless Chrome.

    Args:
        markdown_text: Source Markdown document.
        pdf_path: Destination ``.pdf`` file path.
        title: Document title metadata.
        chrome_bin: Optional explicit path to Chrome/Chromium binary.

    Returns:
        Path to the written PDF file.

    Raises:
        AdviseError: If ``pandoc``, Chrome, or PDF conversion fails.
    """
    pandoc_bin = shutil.which("pandoc")
    if not pandoc_bin:
        raise AdviseError("pandoc not found on PATH; cannot convert Markdown to PDF.")
    browser = resolve_chrome_bin(chrome_bin)
    if not browser:
        raise AdviseError("Google Chrome / Chromium not found for PDF rendering.")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        css_path = tmp / "style.css"
        html_path = tmp / "report.html"
        css_path.write_text(_PDF_CSS, encoding="utf-8")

        pandoc_proc = subprocess.run(
            [
                pandoc_bin,
                "--from=gfm",
                "--to=html5",
                "--standalone",
                "--embed-resources",
                "--toc",
                "--toc-depth=3",
                "--css",
                str(css_path),
                "--metadata",
                f"title={title}",
                "--metadata",
                "toc-title=Table of Contents",
                "-o",
                str(html_path),
            ],
            input=markdown_text,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if pandoc_proc.returncode != 0 or not html_path.is_file():
            raise AdviseError(
                f"pandoc failed (exit {pandoc_proc.returncode}): "
                f"{pandoc_proc.stderr.strip()}"
            )

        chrome_proc = subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--print-to-pdf={pdf_path}",
                html_path.as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if chrome_proc.returncode != 0 or not pdf_path.is_file():
            raise AdviseError(
                f"Chrome PDF rendering failed (exit {chrome_proc.returncode}): "
                f"{chrome_proc.stderr.strip()}"
            )
        if not pdf_path.read_bytes().startswith(b"%PDF-"):
            raise AdviseError(f"Output file is not a valid PDF: {pdf_path}")
    return pdf_path


def build_committee_prompt(
    packet_path: Path,
    skill_dir: Path,
    *,
    report_timestamp: str,
) -> str:
    """Build the self-contained prompt instructing ``agy`` to run the IC skill."""
    skill_md = skill_dir.expanduser() / "SKILL.md"
    tracker_md = skill_dir.expanduser() / "references" / "portfolio-tracker.md"
    refs_dir = skill_dir.expanduser() / "references"
    return (
        "Run the `investment-committee` skill in solo sheet-backed mode and "
        "produce a publication-ready Markdown advisory report.\n\n"
        f"Report Timestamp: {report_timestamp}\n"
        "Required files to read first (strictly read-only; do NOT edit any files "
        "or Google Sheets):\n"
        f"- Skill instructions: {skill_md}\n"
        f"- Portfolio Tracker reference: {tracker_md}\n"
        f"- Advisor rubrics directory: {refs_dir} (load rubric-bdc-buzz.md, "
        "rubric-systematic-income.md, rubric-money-printer.md, and any other "
        "applicable rubric)\n"
        f"- Frozen Portfolio Tracker Packet: {packet_path}\n\n"
        "Instructions:\n"
        "1. Score strictly from the frozen packet first; cite the exact "
        "`packet_sha256` and source-trust tags (`T1`, `T1-Manual`, `T2`, `T3`). "
        "Reserve web search strictly for material `NA` gaps (such as `SLR / "
        "Basel III Regime`) or breaking post-filing catalysts, citing dated URLs.\n"
        "2. Output pure, cleanly formatted Markdown starting with an `# Investment "
        f"Committee Advice — {report_timestamp}` title, containing:\n"
        "   - **Executive Summary & Macro Regime Gate** (`Economic Data`, "
        "macro-driven **Strategic Dry Powder Target %** set FIRST from market "
        "conditions per `portfolio-tracker.md` — NOT as a passive residual — "
        "explicitly separating Strategic Dry Powder vs. any Temporary Staging "
        "Reserve pending Stage 2 unlocks/limit fills, dry-powder vehicle split "
        "across `SGOV` / `JAAA` / cash, and a compact **Account Allocation** "
        "Markdown table with columns `Account | Market Value | % of Portfolio` "
        "— do not inline account totals as a comma-separated bullet)\n"
        "   - **Portfolio & Candidate Action Summary Table** covering EVERY "
        "current holding (including `SGOV` / dry-powder ETFs) and EVERY "
        "recommended unheld security, with columns `Ticker | Account | Held | "
        "Type | Score | Verdict | Portfolio % | Target % | Buy / Sell (Shs) | Key "
        "Action / Limit Entry / Stop`. Every `Account` entry MUST be an exact "
        "actual account name from the packet (never `Recommended` or blank). "
        "Dry Powder (`SGOV`, `JAAA`, `USFR`, `TFLO`, `BIL`, `SHV`, `VBIL`, "
        "`BOXX`) may be held in multiple accounts; all other securities MUST be "
        "held in a single account. `Target %` MUST be rounded to 0 decimal "
        "places (integer %, e.g. `5%`, `0%`, `25%`) representing steady-state "
        "target weight (respecting single-security caps in `portfolio-tracker.md` "
        "— do NOT ratchet an existing holding's `Target %` upward merely "
        "because prior trades filled or `SGOV` is large; actively allocate the "
        "Target Invested Budget across qualifying holdings AND verified unheld "
        "`BUY TRIGGER` candidates across sleeves; explicitly justify any change "
        "from a prior `Target %`), and total `Target %` across all current "
        "holdings + recommended buys + dry-powder reserve (`SGOV`, `JAAA`, etc.) "
        "MUST sum to `100%`. Compute "
        "`Buy / Sell (Shs)` as `round(((Target % - Portfolio %) * Total "
        "Portfolio MV) / Price)` (`+N` buy / `-N` sell / `0` hold).\n"
        "   - **Full 6-Block Scorecards** per §5 of SKILL.md for every symbol "
        "in the packet, each under its own `### <SYMBOL> — <VERDICT> (<Score>/100)` "
        "heading so every ticker appears cleanly in the PDF table of contents "
        "(`[VERDICT]`, `[CLASSIFICATION & SCORECARD]`, "
        "`[CROSS-NEWSLETTER ALIGNMENT]`, `[TACTICAL EXECUTION & INVALIDATION]`, "
        "`[PORTFOLIO FIT & SWAP CHECK]`, `[RISK FLAGS & VERIFICATION GAPS]`)\n"
        "   - **`[WRITE-BACK PROPOSALS]`** (`BDC Overrides` with dated Notes, "
        "`Combined` table with `Symbol | Account | Current % | Target % (0 dec) "
        "| Buy / Sell (Shs) | Rationale`, and `Universe` `Review = Yes` "
        "promotions)\n"
        "3. Do not include tool-call narration or meta commentary—return only the "
        "final Markdown report."
    )


def _format_step_update(su: Mapping[str, Any]) -> str | None:
    step_idx = su.get("step_index")
    step_type = str(su.get("step_type") or "")
    state = str(su.get("state") or "")
    dur = su.get("duration_seconds")
    dur_str = f"{float(dur):.1f}s" if isinstance(dur, (int, float)) else ""

    if step_type == "tool":
        tool = str(su.get("tool_name") or "tool")
        if state == "ACTIVE":
            return f"  [agy] step {step_idx}: {tool}..."
        if state == "DONE":
            suffix = f" ({dur_str})" if dur_str else ""
            return f"  [agy] step {step_idx}: {tool} done{suffix}"
        return None

    if step_type == "agent_response" and state == "DONE":
        raw_usage = su.get("usage")
        usage = raw_usage if isinstance(raw_usage, Mapping) else {}
        out_tok = usage.get("output_tokens")
        tok_str = f"{out_tok:,} out tok" if isinstance(out_tok, int) else ""
        parts = [p for p in (dur_str, tok_str) if p]
        suffix = f" ({', '.join(parts)})" if parts else ""
        return f"  [agy] step {step_idx}: response complete{suffix}"
    return None


def _format_result_event(res: Mapping[str, Any]) -> str:
    status = str(res.get("status") or "DONE")
    dur = res.get("duration_seconds")
    turns = res.get("num_turns")
    raw_usage = res.get("usage")
    usage = raw_usage if isinstance(raw_usage, Mapping) else {}
    in_tok = usage.get("input_tokens")
    out_tok = usage.get("output_tokens")
    dur_s = f"{float(dur):.1f}s" if isinstance(dur, (int, float)) else "?"
    details: list[str] = []
    if isinstance(turns, int):
        details.append(f"{turns} turn(s)")
    if isinstance(in_tok, int) and isinstance(out_tok, int):
        details.append(f"{in_tok:,} in / {out_tok:,} out tok")
    extra = f" ({', '.join(details)})" if details else ""
    return f"  [agy] finished: {status} in {dur_s}{extra}"


def format_agy_stream_event(event: Mapping[str, Any]) -> str | None:
    """Format a single ``agy --output-format stream-json`` event as a 1-line milestone.

    Returns ``None`` for noisy intermediate token deltas and non-actionable events.
    Never echoes raw tool parameters, file contents, or report text.
    """
    kind = str(event.get("event") or "")
    if kind == "init":
        conv_id = str(event.get("conversation_id") or "")
        return f"  [agy] session started ({conv_id[:8] if conv_id else 'unknown'})"
    if kind == "step_update" and isinstance(event.get("step_update"), Mapping):
        return _format_step_update(event["step_update"])
    if kind == "result" and isinstance(event.get("result"), Mapping):
        return _format_result_event(event["result"])
    return None


def _extract_event_text(event: Mapping[str, Any]) -> tuple[str | None, str]:
    if event.get("event") == "result" and isinstance(event.get("result"), Mapping):
        resp = event["result"].get("response")
        if isinstance(resp, str) and resp.strip():
            return resp.strip(), ""
    if event.get("event") == "step_update" and isinstance(
        event.get("step_update"), Mapping
    ):
        su = event["step_update"]
        if su.get("step_type") == "agent_response" and isinstance(
            su.get("text_delta"), str
        ):
            return None, su["text_delta"]
    return None, ""


def _parse_stream_line(
    line: str,
    on_progress: Callable[[str], None] | None,
) -> tuple[str | None, str]:
    """Parse one NDJSON line; return ``(final_response_or_none, delta_chunk)``."""
    stripped = line.strip()
    if not stripped:
        return None, ""
    try:
        event = json.loads(stripped)
    except json.JSONDecodeError:
        return None, ""
    if not isinstance(event, dict):
        return None, ""
    if on_progress is not None:
        milestone = format_agy_stream_event(event)
        if milestone:
            on_progress(milestone)
    return _extract_event_text(event)


def run_agy_committee(
    prompt: str,
    *,
    agy_bin: str,
    model: str | None = DEFAULT_AGY_MODEL,
    effort: str = DEFAULT_AGY_EFFORT,
    timeout_seconds: int = 600,
    on_progress: Callable[[str], None] | None = None,
) -> str:
    """Invoke ``agy`` in print ``stream-json`` mode and return the Markdown response.

    When ``on_progress`` is provided (``--verbose``), streams compact 1-line
    milestones as NDJSON events arrive; when ``None`` (quiet default), suppresses
    streaming progress and returns only the final ``result.response``.
    """
    cmd = [
        agy_bin,
        "-p",
        prompt,
        "--effort",
        effort,
        "--output-format",
        "stream-json",
        "--print-timeout",
        f"{timeout_seconds}s",
    ]
    if model:
        cmd.extend(["--model", model])

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        raise AdviseError(f"Failed to execute agy: {exc}") from exc

    final_response: str | None = None
    delta_chunks: list[str] = []
    assert proc.stdout is not None
    assert proc.stderr is not None
    try:
        for line in proc.stdout:
            resp, delta = _parse_stream_line(line, on_progress)
            if resp is not None:
                final_response = resp
            if delta:
                delta_chunks.append(delta)
        proc.wait(timeout=timeout_seconds + 30)
        stderr_text = proc.stderr.read().strip()
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.wait()
        raise AdviseError(f"agy timed out after {timeout_seconds}s.") from exc
    finally:
        proc.stdout.close()
        proc.stderr.close()

    if proc.returncode != 0:
        raise AdviseError(
            f"agy exited with code {proc.returncode}: {stderr_text[:300]}"
        )
    if final_response:
        return final_response
    fallback = "".join(delta_chunks).strip()
    if fallback:
        return fallback
    raise AdviseError("agy stream-json output did not contain a non-empty response.")


def _run_load_holdings(
    repo_root: Path,
    *,
    verbose: bool,
    log: Callable[[str], None],
) -> None:
    script = repo_root / "scripts" / "load-holdings.sh"
    if not script.is_file():
        raise AdviseError(f"load-holdings script not found: {script}")
    cmd = [str(script)]
    if verbose:
        cmd.append("--verbose")
    log(f"Running {script} to refresh Portfolio Tracker...")
    proc = subprocess.run(cmd, capture_output=not verbose, text=True, check=False)
    if proc.returncode != 0:
        detail = ((proc.stderr or proc.stdout or "").strip())[:300]
        suffix = f": {detail}" if detail else ""
        raise AdviseError(
            f"load-holdings.sh failed with exit code {proc.returncode}{suffix}"
        )


def _export_frozen_packet(
    args: argparse.Namespace,
    reports_dir: Path,
    stamp: str,
    log: Callable[[str], None],
) -> tuple[Path, list[str], str]:
    sheets = SheetsClient.from_service_account(
        spreadsheet_id=args.spreadsheet_id,
        key_path=Path(args.google_key),
    )
    if args.symbols:
        symbols = sorted(
            {tok.strip().upper() for tok in args.symbols.split(",") if tok.strip()}
        )
    else:
        syms = _held_symbols_from_sheet(sheets)
        if args.top_triggers > 0:
            syms.update(_top_trigger_symbols_from_sheet(sheets, args.top_triggers))
        symbols = sorted(syms)
    if not symbols:
        raise AdviseError("No target symbols found in Portfolio Tracker.")

    existing = sheets.get_tab_ids()
    shared = [
        t
        for t in (
            ECONOMIC_TAB_NAME,
            COMBINED_TAB,
            CANDIDATES_TAB_NAME,
            TERMS_TAB_NAME,
            BDC_OVERRIDES_TAB_NAME,
            UNIVERSE_TAB_NAME,
        )
        if t in existing
    ]
    detail = [s for s in symbols if s in existing]
    log(f"Exporting frozen packet for {len(symbols)} symbols via batchGet...")
    tab_data = sheets.batch_read_tab_values([*shared, *detail])
    markdown, digest = build_packet_markdown(symbols, tab_data=tab_data)
    packet_path = reports_dir / f"{stamp}_packet.md"
    packet_path.write_text(markdown, encoding="utf-8")
    log(f"Frozen packet saved: {packet_path} (sha256={digest})")
    return packet_path, symbols, digest


def _fetch_basic_detail_data(
    symbols: Sequence[str],
    schwab_config_path: Path,
    log: Callable[[str], None],
) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, float]]:
    fundamentals: dict[str, dict[str, Any]] = {}
    descriptions: dict[str, str] = {}
    rsi_by_sym: dict[str, float] = {}
    expanded = schwab_config_path.expanduser()
    if not expanded.is_file():
        return fundamentals, descriptions, rsi_by_sym
    try:
        cfg = load_schwab_config(expanded)
        fundamentals, descriptions, _ = fetch_quote_snapshot(cfg, set(symbols))
        for sym in symbols:
            rsi = compute_rsi_14(fetch_daily_closes(cfg, sym, months=3))
            if rsi is not None:
                rsi_by_sym[sym] = rsi
    except SchwabError as exc:
        log(f"Warning: Schwab lookup skipped for new detail tabs: {exc}")
    return fundamentals, descriptions, rsi_by_sym


def ensure_recommended_detail_tabs(
    sheets: SheetsClient,
    recommended_targets: Mapping[str, float],
    symbol_types: Mapping[str, str],
    *,
    schwab_config_path: Path = Path(DEFAULT_SCHWAB_CONFIG),
    log: Callable[[str], None] = lambda _: None,
) -> dict[str, int]:
    """Ensure every recommended symbol (Target % > 0) has a formatted detail tab.

    Creates and populates detail tabs for newly recommended securities not yet
    in Portfolio Tracker (e.g. dry-powder ETFs like ``JAAA`` or ad-hoc adds),
    applies standard 4-column formatting, and re-sorts tabs alphabetically.

    Args:
        sheets: Authenticated Google Sheets client.
        recommended_targets: Mapping of uppercase ticker to decimal target weight.
        symbol_types: Optional mapping of uppercase ticker to ``Type`` label.
        schwab_config_path: Path to Schwab config JSON for quote/dividend/RSI lookup.
        log: Progress logger callback.

    Returns:
        Updated mapping of tab title to ``sheetId`` for clickable symbol links.
    """
    existing = sheets.get_tab_ids()
    existing_upper = {k.upper() for k in existing}
    missing = sorted(
        sym.upper()
        for sym, pct in recommended_targets.items()
        if pct > 0 and sym.upper() != CASH_SYMBOL and sym.upper() not in existing_upper
    )
    if not missing:
        return existing

    log(f"Creating detail tab(s) for recommended securities: {', '.join(missing)}...")
    sheets.ensure_tabs(missing)
    sheets.format_detail_tabs(missing)

    fundamentals, descriptions, rsi_by_sym = _fetch_basic_detail_data(
        missing, schwab_config_path, log
    )
    types_upper = {k.upper(): v for k, v in symbol_types.items()}
    tab_rows = {
        sym: build_candidate_detail_rows(
            sym,
            sec_type=format_security_type(
                sym,
                types_upper.get(sym)
                or ("ETF" if sym in DRY_POWDER_SYMBOLS else "Stock"),
            ),
            sleeve="Dry Powder" if sym in DRY_POWDER_SYMBOLS else "Recommended",
            desc=descriptions.get(sym, ""),
            fundamental=fundamentals.get(sym, {}),
            nav_val=None,
            nav_type="",
            rsi_val=rsi_by_sym.get(sym),
            sym_metrics={},
        )
        for sym in missing
    }
    sheets.batch_replace_tab_values(tab_rows, value_input_option="USER_ENTERED")
    updated_ids = sheets.get_tab_ids()
    acct_tabs = _account_tabs_from_sheet(sheets, updated_ids)
    sheets.organize_tabs(account_tabs=acct_tabs)
    return updated_ids


def _build_advise_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="findata advise",
        description=(
            "Refresh holdings via load-holdings.sh, run agy with the "
            "investment-committee skill, render a timestamped PDF, and upload "
            "it to Google Drive."
        ),
    )
    parser.add_argument(
        "--symbols",
        default="",
        help=(
            "Optional comma-separated tickers (defaults to all held non-SGOV "
            "positions plus --top-triggers unheld BUY TRIGGERs)."
        ),
    )
    parser.add_argument(
        "--top-triggers",
        type=int,
        default=DEFAULT_TOP_TRIGGERS,
        help=(
            "Number of top sleeve-diversified unheld BUY TRIGGER candidates "
            f"to include when --symbols is omitted (default: {DEFAULT_TOP_TRIGGERS})."
        ),
    )
    parser.add_argument(
        "--skip-load",
        action="store_true",
        help="Skip running ./scripts/load-holdings.sh before analysis.",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("FINDATA_AGY_MODEL", DEFAULT_AGY_MODEL),
        help=f"agy model ID (default: {DEFAULT_AGY_MODEL}).",
    )
    parser.add_argument(
        "--effort",
        default=os.environ.get("FINDATA_AGY_EFFORT", DEFAULT_AGY_EFFORT),
        choices=("low", "medium", "high", "xhigh"),
        help=f"agy reasoning effort level (default: {DEFAULT_AGY_EFFORT}).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Timeout in seconds for the agy committee run (default: 600).",
    )
    parser.add_argument(
        "--reports-dir",
        default=os.environ.get("FINDATA_REPORTS_DIR", DEFAULT_REPORTS_DIR),
        help=f"Local archive directory for reports (default: {DEFAULT_REPORTS_DIR}).",
    )
    parser.add_argument(
        "--skill-dir",
        default=os.environ.get("FINDATA_IC_SKILL_DIR", DEFAULT_SKILL_DIR),
        help=f"Path to investment-committee skill dir (default: {DEFAULT_SKILL_DIR}).",
    )
    parser.add_argument(
        "--drive-folder-id",
        default=os.environ.get("FINDATA_DRIVE_FOLDER_ID", DEFAULT_ADVICE_FOLDER_ID),
        help=f"Target Google Drive folder ID (default: {DEFAULT_ADVICE_FOLDER_ID}).",
    )
    parser.add_argument(
        "--drive-oauth",
        default=os.environ.get("FINDATA_DRIVE_OAUTH", DEFAULT_DRIVE_OAUTH_PATH),
        help=(
            "Path to Google Drive OAuth JSON for Drive REST API uploads "
            f"(default: {DEFAULT_DRIVE_OAUTH_PATH})."
        ),
    )
    parser.add_argument(
        "--google-key",
        default=os.environ.get("FINDATA_GOOGLE_KEY", DEFAULT_GOOGLE_KEY),
        help=f"Path to Google SA key JSON (default: {DEFAULT_GOOGLE_KEY}).",
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.environ.get("FINDATA_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        help="Target Portfolio Tracker Google Spreadsheet ID.",
    )
    parser.add_argument(
        "--skip-sheet-update",
        action="store_true",
        help="Skip writing recommended Target Percent values to Portfolio Tracker.",
    )
    parser.add_argument(
        "--skip-upload",
        action="store_true",
        help="Generate local Markdown and PDF without uploading to Google Drive.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Report step-by-step progress to stdout.",
    )
    return parser


def run_advise(args: argparse.Namespace) -> int:
    """Execute refresh -> frozen packet -> agy IC analysis -> PDF -> Drive upload."""
    log = (lambda msg: print(msg, flush=True)) if args.verbose else (lambda _: None)
    repo_root = Path(__file__).resolve().parents[2]
    reports_dir = Path(args.reports_dir).expanduser()
    reports_dir.mkdir(parents=True, exist_ok=True)

    agy_bin = resolve_agy_bin()
    if not agy_bin:
        raise AdviseError("agy CLI binary not found on PATH.")

    if not args.skip_load:
        _run_load_holdings(repo_root, verbose=args.verbose, log=log)

    now = datetime.now().astimezone()
    stamp = now.strftime("%Y-%m-%d_%H%M%S")
    human_ts = now.strftime("%Y-%m-%d %H:%M %Z")

    packet_path, symbols, digest = _export_frozen_packet(args, reports_dir, stamp, log)
    prompt = build_committee_prompt(
        packet_path, Path(args.skill_dir), report_timestamp=human_ts
    )

    log(
        f"Running agy ({args.model or 'default model'}, effort={args.effort}) "
        f"with investment-committee skill on {len(symbols)} symbols: "
        f"{', '.join(symbols)}..."
    )
    advice_md = run_agy_committee(
        prompt,
        agy_bin=agy_bin,
        model=args.model or None,
        effort=args.effort,
        timeout_seconds=args.timeout,
        on_progress=log if args.verbose else None,
    )

    md_path = reports_dir / f"{stamp}_Investment-Committee-Advice.md"
    md_path.write_text(advice_md + "\n", encoding="utf-8")
    log(f"Saved Markdown advice ({len(advice_md):,} chars) to {md_path}")
    pdf_name = build_report_filename(now)
    pdf_path = reports_dir / pdf_name
    log(f"Rendering styled PDF to {pdf_path}...")
    render_markdown_to_pdf(
        advice_md,
        pdf_path,
        title=f"Investment Committee Advice — {human_ts}",
    )
    log(f"Rendered PDF ({pdf_path.stat().st_size:,} bytes): {pdf_path}")

    updated_targets = 0
    if not args.skip_sheet_update:
        recommended_targets = extract_target_percents_from_report(advice_md)
        if recommended_targets:
            symbol_types = extract_symbol_types_from_report(advice_md)
            recommended_accounts = extract_recommended_accounts_from_report(advice_md)
            log(
                f"Writing {len(recommended_targets)} recommended Target % value(s) "
                "to Portfolio Tracker Combined tab..."
            )
            sheets = SheetsClient.from_service_account(
                spreadsheet_id=args.spreadsheet_id,
                key_path=Path(args.google_key),
            )
            tab_ids = ensure_recommended_detail_tabs(
                sheets,
                recommended_targets,
                symbol_types,
                schwab_config_path=Path(
                    os.environ.get("FINDATA_SCHWAB_CONFIG", DEFAULT_SCHWAB_CONFIG)
                ),
                log=log,
            )
            updated_targets = sheets.update_target_percents(
                recommended_targets,
                symbol_types=symbol_types,
                symbol_tab_ids=tab_ids,
                recommended_accounts=recommended_accounts,
            )
            log(
                f"Updated {updated_targets} Target Percent row(s) in Combined "
                "(Buy/Sell and Account tabs recalculated automatically)."
            )

    if args.skip_upload:
        print(
            f"Generated Investment Committee PDF (sha256={digest}, "
            f"{len(symbols)} symbols, {updated_targets} Target % rows updated): "
            f"{pdf_path}"
        )
        return 0

    file_id, web_link = upload_pdf_to_drive(
        pdf_path,
        folder_id=args.drive_folder_id,
        oauth_path=Path(args.drive_oauth),
        google_key=Path(args.google_key),
        on_progress=log if args.verbose else None,
    )
    print(
        f"Published {pdf_name} (packet sha256={digest}, {len(symbols)} symbols, "
        f"{updated_targets} Target % rows updated) to Google Drive via API "
        f"(id={file_id}, link={web_link}; local copy: {pdf_path})."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``findata advise`` / ``findata-advise``."""
    args = _build_advise_parser().parse_args(argv)
    try:
        return run_advise(args)
    except (AdviseError, DriveUploadError, SheetsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
