"""Tests for Schwab configuration and token refresh handling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
import requests

from findata.schwab import (
    SchwabConfig,
    SchwabError,
    get_valid_access_token,
    load_schwab_config,
    to_schwab_quote_symbol,
)


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload

    def json(self) -> Any:
        return self._payload


class _FakeSession:
    def __init__(self, post_response: _FakeResponse) -> None:
        self.post_response = post_response
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append((url, kwargs))
        return self.post_response


def test_load_schwab_config_missing_file(tmp_path: Path) -> None:
    """Missing config raises SchwabError."""
    with pytest.raises(SchwabError, match="not found"):
        load_schwab_config(tmp_path / "missing.json")


def test_load_schwab_config_valid(tmp_path: Path) -> None:
    """Valid config JSON loads into SchwabConfig."""
    cfg_path = tmp_path / "schwab.json"
    cfg_path.write_text(
        json.dumps(
            {
                "app_key": "key",
                "app_secret": "secret",
                "callback_url": "https://127.0.0.1:8182",
                "token_path": str(tmp_path / "tokens.json"),
            }
        ),
        encoding="utf-8",
    )
    cfg = load_schwab_config(cfg_path)
    assert cfg.app_key == "key"
    assert cfg.callback_url == "https://127.0.0.1:8182"


def test_get_valid_access_token_reuses_fresh_token(tmp_path: Path) -> None:
    """Fresh access token is returned without refreshing."""
    tok_path = tmp_path / "tokens.json"
    tok_path.write_text(
        json.dumps(
            {
                "access_token": "fresh",
                "refresh_token": "ref",
                "expires_in": 1800,
                "obtained_at": 1000,
            }
        ),
        encoding="utf-8",
    )
    cfg = SchwabConfig("k", "s", "https://127.0.0.1:8182", tok_path)
    session = _FakeSession(_FakeResponse(500, {}))
    token = get_valid_access_token(
        cfg, session=cast(requests.Session, session), now=1500
    )
    assert token == "fresh"
    assert session.calls == []


def test_get_valid_access_token_refreshes_expired_token(tmp_path: Path) -> None:
    """Expired access token triggers refresh and persists the new token."""
    tok_path = tmp_path / "tokens.json"
    tok_path.write_text(
        json.dumps(
            {
                "access_token": "old",
                "refresh_token": "old-ref",
                "expires_in": 1800,
                "obtained_at": 1000,
            }
        ),
        encoding="utf-8",
    )
    cfg = SchwabConfig("k", "s", "https://127.0.0.1:8182", tok_path)
    session = _FakeSession(
        _FakeResponse(200, {"access_token": "new", "expires_in": 1800})
    )
    token = get_valid_access_token(
        cfg, session=cast(requests.Session, session), now=2700
    )
    assert token == "new"
    saved = json.loads(tok_path.read_text(encoding="utf-8"))
    assert saved["access_token"] == "new"
    assert saved["refresh_token"] == "old-ref"
    assert saved["obtained_at"] == 2700


def test_to_schwab_quote_symbol_maps_preferred_shares() -> None:
    """Preferred symbols ROOT-X are translated to Schwab Market Data ROOT/PRX."""
    assert to_schwab_quote_symbol("RITM-D") == "RITM/PRD"
    assert to_schwab_quote_symbol("EFC-B") == "EFC/PRB"
    assert to_schwab_quote_symbol("BBN") == "BBN"
