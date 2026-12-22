"""Tests for Investment Committee PDF report pipeline and Google Drive API upload."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import requests

from findata.advise import (
    _build_advise_parser,
    build_committee_prompt,
    build_report_filename,
    extract_recommended_accounts_from_report,
    extract_symbol_types_from_report,
    extract_target_percents_from_report,
    format_agy_stream_event,
    render_markdown_to_pdf,
)
from findata.drive import (
    DriveUploadError,
    build_multipart_pdf_body,
    upload_pdf_to_drive,
)


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any, text: str = "") -> None:
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.text = text

    def json(self) -> Any:
        return self._payload


class _FakeSession:
    def __init__(self, resp: _FakeResponse) -> None:
        self._resp = resp
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append((url, kwargs))
        return self._resp


def test_advise_parser_defaults_and_overrides() -> None:
    """Verbose defaults off; model/effort default to gemini-4-neon-high / high."""
    parser = _build_advise_parser()
    defaults = parser.parse_args([])
    assert defaults.verbose is False
    assert defaults.model == "gemini-4-neon-high"
    assert defaults.effort == "high"
    assert defaults.top_triggers == 10
    assert parser.parse_args(["--verbose"]).verbose is True
    assert parser.parse_args(["-v"]).verbose is True
    overridden = parser.parse_args(
        ["--model", "claude-opus-5-5-high", "--effort", "medium"]
    )
    assert overridden.model == "claude-opus-5-5-high"
    assert overridden.effort == "medium"


def test_format_agy_stream_event_emits_compact_milestones_and_skips_deltas() -> None:
    """Streams init/tool/done/result milestones while suppressing token deltas."""
    assert (
        format_agy_stream_event({"event": "init", "conversation_id": "fa52b9ca-1234"})
        == "  [agy] session started (fa52b9ca)"
    )
    assert (
        format_agy_stream_event(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "search_web",
                    "tool_info": {"parameters": {"query": "secret"}},
                },
            }
        )
        == "  [agy] step 2: search_web..."
    )
    assert (
        format_agy_stream_event(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "search_web",
                    "duration_seconds": 1.44,
                },
            }
        )
        == "  [agy] step 2: search_web done (1.4s)"
    )
    # Streaming text_delta on ACTIVE agent_response must be suppressed.
    assert (
        format_agy_stream_event(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "# Draft report...",
                },
            }
        )
        is None
    )
    assert (
        format_agy_stream_event(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "duration_seconds": 42.3,
                    "num_turns": 2,
                    "usage": {"input_tokens": 12000, "output_tokens": 3450},
                },
            }
        )
        == "  [agy] finished: SUCCESS in 42.3s (2 turn(s), 12,000 in / 3,450 out tok)"
    )


def test_extract_target_percents_from_report_parses_markdown_tables() -> None:
    """Extracts integer Target % decimals while skipping Total rows and formatting."""
    md = """
## Portfolio & Candidate Action Summary Table

| Ticker | Held | Portfolio % | Target % | Buy / Sell (Shs) |
| :--- | :---: | ---: | ---: | ---: |
| **ADAMG** | Yes | 3.7% | 6% | +93 |
| **EFC-B** | Yes | 3.1% | 3% | -3 |
| **SGOV** | Yes | 58.4% | 72% | +124 |
| **Total** | — | **100.0%** | **100%** | — |

### 2. `Combined` (`Target Percent` & `Buy / Sell (Shs)`)
| Symbol | Current % | Target % (0 dec) | Buy / Sell (Shs) | Rationale |
| :--- | ---: | ---: | ---: | :--- |
| `ADAMG` | 3.7% | 6% | +93 | Strong Add |
| `OTF` | 5.4% | 0% | -567 | Exit |
"""
    targets = extract_target_percents_from_report(md)
    assert targets == {"ADAMG": 0.06, "EFC-B": 0.03, "SGOV": 0.72, "OTF": 0.0}
    typed_md = (
        "| Ticker | Held | Type | Target % |\n"
        "| --- | --- | --- | --- |\n"
        "| **TSLX** | No | BDC | 5% |\n"
        "| **PDI** | No | CEF | 0% |\n"
    )
    assert extract_symbol_types_from_report(typed_md) == {"TSLX": "BDC", "PDI": "CEF"}
    acct_md = (
        "| Symbol | Account | Current % | Target % (0 dec) |\n"
        "| --- | --- | --- | --- |\n"
        "| `TSLX` | Roth IRA Kent, Trad IRA | 0.0% | 5% |\n"
        "| `JAAA` | Roth IRA Kent, Trad IRA | 0.0% | 10% |\n"
        "| `OLD` | Recommended | 0.0% | 0% |\n"
    )
    assert extract_recommended_accounts_from_report(acct_md) == {
        "TSLX": ["Roth IRA Kent"],
        "JAAA": ["Roth IRA Kent", "Trad IRA"],
    }


def test_build_report_filename_is_chronologically_sortable() -> None:
    """Filename starts with YYYY-MM-DD_HHMMSS for lexicographic sorting in Drive."""
    t1 = datetime(2026, 12, 22, 9, 5, 3, tzinfo=UTC)
    t2 = datetime(2026, 12, 22, 14, 30, 0, tzinfo=UTC)
    n1 = build_report_filename(t1)
    n2 = build_report_filename(t2)
    assert n1 == "2026-12-22_090503_Investment-Committee-Advice.pdf"
    assert n2 == "2026-12-22_143000_Investment-Committee-Advice.pdf"
    assert n1 < n2


def test_build_committee_prompt_references_skill_and_frozen_packet(
    tmp_path: Path,
) -> None:
    """Prompt explicitly instructs agy to read SKILL.md, references, and packet."""
    packet = tmp_path / "packet.md"
    skill_dir = tmp_path / "investment-committee"
    prompt = build_committee_prompt(
        packet, skill_dir, report_timestamp="2026-12-22 10:15 CST"
    )
    assert str(skill_dir / "SKILL.md") in prompt
    assert str(skill_dir / "references" / "portfolio-tracker.md") in prompt
    assert str(packet) in prompt
    assert "packet_sha256" in prompt
    assert "[WRITE-BACK PROPOSALS]" in prompt
    assert "Account Allocation" in prompt
    assert "table of contents" in prompt.lower()
    assert "Buy / Sell (Shs)" in prompt
    assert "0 decimal places" in prompt


def test_render_markdown_to_pdf_creates_valid_pdf_with_toc(tmp_path: Path) -> None:
    """Markdown table + headings render to a valid %PDF- file containing a TOC."""
    pdf_path = tmp_path / "2026-12-22_101500_Investment-Committee-Advice.pdf"
    md = (
        "# Investment Committee Advice — 2026-12-22\n\n"
        "## Executive Summary\n\n"
        "| Symbol | Score | Verdict |\n"
        "| --- | --- | --- |\n"
        "| BXSL | 86/100 | ADD |\n\n"
        "### BXSL — ADD (86/100)\n\n"
        "Strong first-lien BDC.\n"
    )
    out = render_markdown_to_pdf(md, pdf_path)
    assert out == pdf_path
    assert pdf_path.is_file()
    raw = pdf_path.read_bytes()
    assert raw.startswith(b"%PDF-")
    assert len(raw) > 1000


def test_build_multipart_pdf_body_includes_metadata_and_pdf_bytes() -> None:
    """Multipart upload payload encodes JSON metadata + parent folder + PDF bytes."""
    body, content_type = build_multipart_pdf_body(
        "2026-12-22_101500_Investment-Committee-Advice.pdf",
        "folder123",
        b"%PDF-1.4 payload",
    )
    assert content_type.startswith("multipart/related; boundary=")
    assert b'"name": "2026-12-22_101500_Investment-Committee-Advice.pdf"' in body
    assert b'"parents": ["folder123"]' in body
    assert b"%PDF-1.4 payload" in body


def test_upload_pdf_to_drive_posts_multipart_via_api(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Drive REST API upload posts multipart PDF with Bearer token and returns link."""
    src_pdf = tmp_path / "2026-12-22_101500_Investment-Committee-Advice.pdf"
    src_pdf.write_bytes(b"%PDF-1.4 sample")
    monkeypatch.setattr(
        "findata.drive.resolve_drive_token",
        lambda **_: ("fake-token", "oauth"),
    )
    fake_session = _FakeSession(
        _FakeResponse(
            200,
            {
                "id": "file-abc",
                "name": src_pdf.name,
                "webViewLink": "https://drive.google.com/file/d/file-abc/view",
            },
        )
    )
    file_id, web_link = upload_pdf_to_drive(
        src_pdf,
        folder_id="1O6vqoHkUhHUG57EEjL5WkxR7yF1UluX2",
        session=cast(requests.Session, fake_session),
    )
    assert file_id == "file-abc"
    assert web_link == "https://drive.google.com/file/d/file-abc/view"
    url, kwargs = fake_session.calls[0]
    assert "uploadType=multipart" in url
    assert kwargs["headers"]["Authorization"] == "Bearer fake-token"
    assert b"%PDF-1.4 sample" in kwargs["data"]


def test_upload_pdf_to_drive_raises_helpful_error_when_missing_creds(
    tmp_path: Path,
) -> None:
    """Missing OAuth & SA files raise DriveUploadError pointing to auth-drive."""
    src_pdf = tmp_path / "sample.pdf"
    src_pdf.write_bytes(b"%PDF-1.4 sample")
    try:
        upload_pdf_to_drive(
            src_pdf,
            folder_id="1O6vqoHkUhHUG57EEjL5WkxR7yF1UluX2",
            oauth_path=tmp_path / "missing-oauth.json",
            google_key=None,
        )
    except DriveUploadError as exc:
        assert "findata auth-drive" in str(exc)
    else:
        raise AssertionError("Expected DriveUploadError")


def test_ensure_recommended_detail_tabs_creates_missing_tab(tmp_path: Path) -> None:
    """Missing detail tabs for Target % > 0 recommendations are created & formatted."""
    from findata.advise import ensure_recommended_detail_tabs

    class _FakeSheets:
        def __init__(self) -> None:
            self.tabs: dict[str, int] = {"Combined": 1, "TSLX": 2}
            self.ensured: list[str] = []
            self.formatted: list[str] = []
            self.written: dict[str, Any] = {}
            self.organized = False

        def get_tab_ids(self) -> dict[str, int]:
            return dict(self.tabs)

        def ensure_tabs(self, titles: Any) -> None:
            for t in titles:
                self.ensured.append(t)
                self.tabs[t] = 100 + len(self.tabs)

        def format_detail_tabs(self, titles: Any) -> None:
            self.formatted.extend(titles)

        def batch_replace_tab_values(self, tab_rows: Any, **_: Any) -> int:
            self.written.update(tab_rows)
            return len(tab_rows)

        def read_tab_values(self, title: str) -> list[list[str]]:
            return []

        def organize_tabs(self, **_: Any) -> None:
            self.organized = True

    fake = _FakeSheets()
    tab_ids = ensure_recommended_detail_tabs(
        cast(Any, fake),
        {"TSLX": 0.04, "JAAA": 0.33, "PDI": 0.0},
        {"JAAA": "ETF", "TSLX": "BDC"},
        schwab_config_path=tmp_path / "no-schwab.json",
    )
    assert fake.ensured == ["JAAA"]
    assert fake.formatted == ["JAAA"]
    assert "JAAA" in fake.written
    assert ["Overview", "Sleeve", "Dry Powder", "Universe"] in fake.written["JAAA"]
    assert fake.organized is True
    assert "JAAA" in tab_ids
