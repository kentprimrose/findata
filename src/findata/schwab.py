"""Schwab OAuth token handling and account positions client."""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

SCHWAB_TOKEN_URL = "https://api.schwabapi.com/v1/oauth/token"
SCHWAB_ACCOUNTS_URL = "https://api.schwabapi.com/trader/v1/accounts"
SCHWAB_ACCOUNT_NUMBERS_URL = (
    "https://api.schwabapi.com/trader/v1/accounts/accountNumbers"
)
SCHWAB_QUOTES_URL = "https://api.schwabapi.com/marketdata/v1/quotes"
SCHWAB_PRICE_HISTORY_URL = "https://api.schwabapi.com/marketdata/v1/pricehistory"
TOKEN_REFRESH_MARGIN_SECONDS = 120
MAX_TRANSACTION_WINDOW_DAYS = 364


class SchwabError(RuntimeError):
    """Raised when Schwab configuration, authentication, or requests fail."""


@dataclass(frozen=True, slots=True)
class SchwabConfig:
    """Static Schwab OAuth app configuration loaded from JSON."""

    app_key: str
    app_secret: str
    callback_url: str
    token_path: Path


def load_schwab_config(path: Path) -> SchwabConfig:
    """Load and validate Schwab app configuration from a JSON file.

    Args:
        path: Path to the Schwab configuration JSON file.

    Returns:
        Validated Schwab configuration.

    Raises:
        SchwabError: If the file is missing, invalid JSON, or missing fields.
    """
    expanded = path.expanduser()
    if not expanded.is_file():
        raise SchwabError(f"Schwab config not found: {expanded}")
    try:
        raw = json.loads(expanded.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SchwabError(f"Invalid JSON in Schwab config {expanded}: {exc}") from exc

    required = ("app_key", "app_secret", "callback_url", "token_path")
    missing = [
        key for key in required if not isinstance(raw.get(key), str) or not raw[key]
    ]
    if missing:
        raise SchwabError(
            f"Schwab config missing required fields: {', '.join(missing)}"
        )

    return SchwabConfig(
        app_key=raw["app_key"],
        app_secret=raw["app_secret"],
        callback_url=raw["callback_url"],
        token_path=Path(raw["token_path"]).expanduser(),
    )


def _read_tokens(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SchwabError(
            f"Schwab token file not found: {path}. Run the OAuth login flow first."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SchwabError(f"Invalid JSON in Schwab token file {path}: {exc}") from exc
    if not isinstance(data, dict) or not data.get("access_token"):
        raise SchwabError(f"Schwab token file {path} is missing access_token.")
    return data


def _write_tokens_atomic(path: Path, tokens: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".schwab-tokens-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(tokens, handle, indent=2)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _token_needs_refresh(tokens: dict[str, Any], now: float) -> bool:
    obtained_at = float(tokens.get("obtained_at", 0))
    expires_in = float(tokens.get("expires_in", 1800))
    return (now - obtained_at) >= (expires_in - TOKEN_REFRESH_MARGIN_SECONDS)


def refresh_access_token(
    config: SchwabConfig,
    refresh_token: str,
    session: requests.Session | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Exchange a Schwab refresh token for a fresh access token.

    Args:
        config: Schwab OAuth app configuration.
        refresh_token: Current OAuth refresh token.
        session: Optional requests session for HTTP calls.
        now: Optional epoch timestamp for deterministic testing.

    Returns:
        Updated token payload including ``obtained_at``.

    Raises:
        SchwabError: If the refresh request fails.
    """
    creds = f"{config.app_key}:{config.app_secret}".encode()
    basic = base64.b64encode(creds).decode("ascii")
    client = session or requests.Session()
    resp = client.post(
        SCHWAB_TOKEN_URL,
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        timeout=30,
    )
    if not resp.ok:
        raise SchwabError(
            f"Schwab token refresh failed (HTTP {resp.status_code}). "
            "If your 7-day refresh token expired, re-run the OAuth login flow."
        )
    refreshed = resp.json()
    if not isinstance(refreshed, dict) or not refreshed.get("access_token"):
        raise SchwabError("Schwab token refresh returned an unexpected response.")
    refreshed.setdefault("refresh_token", refresh_token)
    refreshed["obtained_at"] = int(time.time() if now is None else now)
    return refreshed


def get_valid_access_token(
    config: SchwabConfig,
    session: requests.Session | None = None,
    now: float | None = None,
) -> str:
    """Return a valid access token, refreshing and saving it if needed.

    Args:
        config: Schwab OAuth app configuration.
        session: Optional requests session for HTTP calls.
        now: Optional epoch timestamp for deterministic testing.

    Returns:
        Valid Schwab OAuth bearer access token.

    Raises:
        SchwabError: If tokens are missing or refresh fails.
    """
    tokens = _read_tokens(config.token_path)
    current_time = time.time() if now is None else now
    if _token_needs_refresh(tokens, current_time):
        refresh_token = tokens.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise SchwabError(
                "Schwab access token expired and no refresh_token is stored."
            )
        tokens = refresh_access_token(
            config, refresh_token, session=session, now=current_time
        )
        _write_tokens_atomic(config.token_path, tokens)
    return str(tokens["access_token"])


def fetch_accounts_with_positions(
    config: SchwabConfig,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Fetch all linked Schwab accounts including current positions and balances.

    Args:
        config: Schwab OAuth app configuration.
        session: Optional requests session for HTTP calls.

    Returns:
        List of account payloads from the Schwab Trader API.

    Raises:
        SchwabError: If authentication or the API request fails.
    """
    client = session or requests.Session()
    access_token = get_valid_access_token(config, session=client)
    resp = client.get(
        SCHWAB_ACCOUNTS_URL,
        params={"fields": "positions"},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if not resp.ok:
        raise SchwabError(f"Schwab accounts request failed (HTTP {resp.status_code}).")
    data = resp.json()
    if not isinstance(data, list):
        raise SchwabError("Schwab accounts response was not a list.")
    return data


def fetch_account_hashes(
    config: SchwabConfig,
    session: requests.Session | None = None,
) -> dict[str, str]:
    """Fetch mapping of raw Schwab account numbers to API hash values.

    Args:
        config: Schwab OAuth app configuration.
        session: Optional requests session for HTTP calls.

    Returns:
        Dictionary mapping ``accountNumber`` to ``hashValue``.

    Raises:
        SchwabError: If authentication or the API request fails.
    """
    client = session or requests.Session()
    access_token = get_valid_access_token(config, session=client)
    resp = client.get(
        SCHWAB_ACCOUNT_NUMBERS_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if not resp.ok:
        raise SchwabError(
            f"Schwab accountNumbers request failed (HTTP {resp.status_code})."
        )
    data = resp.json()
    if not isinstance(data, list):
        raise SchwabError("Schwab accountNumbers response was not a list.")
    return {
        str(entry["accountNumber"]): str(entry["hashValue"])
        for entry in data
        if entry.get("accountNumber") and entry.get("hashValue")
    }


def _fetch_transactions_window(
    client: requests.Session,
    access_token: str,
    account_hash: str,
    start: datetime,
    end: datetime,
    tx_type: str,
    max_attempts: int = 3,
    on_progress: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    params = {
        "startDate": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "endDate": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "types": tx_type,
    }
    headers = {"Authorization": f"Bearer {access_token}"}
    url = f"{SCHWAB_ACCOUNTS_URL}/{account_hash}/transactions"

    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.get(url, params=params, headers=headers, timeout=30)
        except requests.RequestException as exc:
            if attempt == max_attempts:
                raise SchwabError(
                    f"Schwab transactions request failed after {max_attempts} "
                    f"attempts: {exc}"
                ) from exc
            if on_progress:
                on_progress(
                    f"  attempt {attempt}/{max_attempts} failed "
                    f"({type(exc).__name__}), retrying in {attempt}s..."
                )
            time.sleep(attempt)
            continue

        if resp.ok:
            data = resp.json()
            if not isinstance(data, list):
                raise SchwabError("Schwab transactions response was not a list.")
            return data

        if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_attempts:
            if on_progress:
                on_progress(
                    f"  attempt {attempt}/{max_attempts} got HTTP {resp.status_code}, "
                    f"retrying in {attempt}s..."
                )
            time.sleep(attempt)
            continue
        raise SchwabError(
            f"Schwab transactions request failed (HTTP {resp.status_code})."
        )
    raise SchwabError("Schwab transactions request failed unexpectedly.")


def _dedupe_and_sort_transactions(
    transactions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for tx in transactions:
        activity_id = str(tx.get("activityId") or "")
        if activity_id and activity_id in seen:
            continue
        if activity_id:
            seen.add(activity_id)
        unique.append(tx)
    unique.sort(key=lambda tx: str(tx.get("time") or tx.get("tradeDate") or ""))
    return unique


def fetch_trade_history(
    config: SchwabConfig,
    account_hashes: Mapping[str, str],
    *,
    years: int = 5,
    session: requests.Session | None = None,
    now: datetime | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch chronological TRADE transactions for each linked account.

    Args:
        config: Schwab OAuth app configuration.
        account_hashes: Mapping of ``accountNumber`` to ``hashValue``.
        years: Number of trailing ~1-year windows to fetch.
        session: Optional requests session for HTTP calls.
        now: Optional UTC datetime for deterministic testing.
        on_progress: Optional callback receiving human-readable status messages.

    Returns:
        Dictionary mapping ``accountNumber`` to deduplicated, sorted trade rows.
    """
    client = session or requests.Session()
    access_token = get_valid_access_token(config, session=client)
    anchor = now or datetime.now(UTC)
    history: dict[str, list[dict[str, Any]]] = {}

    for acct_num, acct_hash in account_hashes.items():
        masked = f"****{acct_num[-4:]}" if len(acct_num) > 4 else "****"
        collected: list[dict[str, Any]] = []
        for offset in range(max(years, 1)):
            end_dt = anchor - timedelta(days=MAX_TRANSACTION_WINDOW_DAYS * offset)
            start_dt = end_dt - timedelta(days=MAX_TRANSACTION_WINDOW_DAYS)
            if on_progress:
                on_progress(
                    f"Fetching TRADE history for {masked} "
                    f"({start_dt.date()} to {end_dt.date()})..."
                )
            t0 = time.monotonic()
            window_txs = _fetch_transactions_window(
                client,
                access_token,
                acct_hash,
                start_dt,
                end_dt,
                "TRADE",
                on_progress=on_progress,
            )
            collected.extend(window_txs)
            if on_progress:
                elapsed = time.monotonic() - t0
                on_progress(
                    f"  got {len(window_txs)} trades for {masked} ({elapsed:.2f}s)"
                )
        history[acct_num] = _dedupe_and_sort_transactions(collected)
    return history


_PREFERRED_DASH_RE = re.compile(r"^([A-Z]+)-([A-Z])$")


def to_schwab_quote_symbol(symbol: str) -> str:
    """Convert a Schwab position symbol to its Market Data quote symbol.

    Schwab's Positions API reports preferred shares as ``ROOT-X`` while the
    Market Data API expects ``ROOT/PRX``.

    Args:
        symbol: Position symbol from Schwab's accounts endpoint.

    Returns:
        Symbol formatted for ``/marketdata/v1/quotes``.
    """
    cleaned = symbol.strip().upper()
    match = _PREFERRED_DASH_RE.match(cleaned)
    if match:
        return f"{match.group(1)}/PR{match.group(2)}"
    return cleaned


def fetch_quote_snapshot(
    config: SchwabConfig,
    symbols: Collection[str],
    session: requests.Session | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, float]]:
    """Fetch Schwab fundamentals, reference descriptions, and last prices.

    Args:
        config: Schwab OAuth app configuration.
        symbols: Iterable of ticker symbols to query.
        session: Optional requests session for HTTP calls.

    Returns:
        Tuple of ``(fundamentals, descriptions, prices)`` keyed by original
        input symbols.

    Raises:
        SchwabError: If authentication or the Market Data request fails.
    """
    unique = sorted({s.strip() for s in symbols if s.strip()})
    if not unique:
        return {}, {}, {}
    quote_to_orig: dict[str, list[str]] = {}
    for orig in unique:
        quote_to_orig.setdefault(to_schwab_quote_symbol(orig), []).append(orig)
    client = session or requests.Session()
    access_token = get_valid_access_token(config, session=client)
    resp = client.get(
        SCHWAB_QUOTES_URL,
        params={
            "symbols": ",".join(sorted(quote_to_orig)),
            "fields": "quote,fundamental,reference",
        },
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if not resp.ok:
        raise SchwabError(
            f"Schwab market data request failed (HTTP {resp.status_code})."
        )
    data = resp.json()
    if not isinstance(data, dict):
        raise SchwabError("Schwab market data response was not an object.")
    fundamentals: dict[str, dict[str, Any]] = {}
    descriptions: dict[str, str] = {}
    prices: dict[str, float] = {}
    for quote_sym, entry in data.items():
        if quote_sym == "errors" or not isinstance(entry, dict):
            continue
        fund = dict(entry.get("fundamental") or {})
        desc = (entry.get("reference") or {}).get("description")
        quote = entry.get("quote") or {}
        raw_px = quote.get("lastPrice") or quote.get("closePrice") or quote.get("mark")
        px = (
            round(float(raw_px), 4)
            if isinstance(raw_px, (int, float))
            and not isinstance(raw_px, bool)
            and raw_px > 0
            else None
        )
        for orig_sym in quote_to_orig.get(quote_sym, [quote_sym]):
            fundamentals[orig_sym] = fund
            if isinstance(desc, str) and desc:
                descriptions[orig_sym] = desc
            if px is not None:
                prices[orig_sym] = px
    return fundamentals, descriptions, prices


def fetch_quote_metadata(
    config: SchwabConfig,
    symbols: Collection[str],
    session: requests.Session | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Fetch Schwab fundamental metrics and reference descriptions."""
    fundamentals, descriptions, _ = fetch_quote_snapshot(
        config, symbols, session=session
    )
    return fundamentals, descriptions


def fetch_daily_closes(
    config: SchwabConfig,
    symbol: str,
    *,
    months: int = 3,
    session: requests.Session | None = None,
) -> list[float]:
    """Fetch chronological daily closing prices for a symbol from Schwab.

    Args:
        config: Schwab OAuth app configuration.
        symbol: Position symbol (preferreds ``ROOT-X`` are mapped to ``ROOT/PRX``).
        months: Trailing number of months to request.
        session: Optional requests session for HTTP calls.

    Returns:
        List of closing prices (empty list if unavailable or request fails).
    """
    client = session or requests.Session()
    access_token = get_valid_access_token(config, session=client)
    quote_sym = to_schwab_quote_symbol(symbol)
    try:
        resp = client.get(
            SCHWAB_PRICE_HISTORY_URL,
            params={
                "symbol": quote_sym,
                "periodType": "month",
                "period": months,
                "frequencyType": "daily",
                "frequency": 1,
            },
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
    except requests.RequestException:
        return []
    if not resp.ok:
        return []
    candles = resp.json().get("candles") or []
    return [
        float(c["close"])
        for c in candles
        if isinstance(c, dict)
        and isinstance(c.get("close"), (int, float))
        and not isinstance(c.get("close"), bool)
    ]


def fetch_fundamentals(
    config: SchwabConfig,
    symbols: Collection[str],
    session: requests.Session | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch Schwab quote and fundamental metadata for the given symbols.

    Args:
        config: Schwab OAuth app configuration.
        symbols: Iterable of ticker symbols to query.
        session: Optional requests session for HTTP calls.

    Returns:
        Mapping of symbol to its ``fundamental`` dictionary (empty if missing).

    Raises:
        SchwabError: If authentication or the Market Data request fails.
    """
    unique = sorted({s.strip() for s in symbols if s.strip()})
    if not unique:
        return {}
    client = session or requests.Session()
    access_token = get_valid_access_token(config, session=client)
    resp = client.get(
        SCHWAB_QUOTES_URL,
        params={"symbols": ",".join(unique), "fields": "quote,fundamental"},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if not resp.ok:
        raise SchwabError(
            f"Schwab market data request failed (HTTP {resp.status_code})."
        )
    data = resp.json()
    if not isinstance(data, dict):
        raise SchwabError("Schwab market data response was not an object.")
    return {
        sym: dict(entry.get("fundamental") or {})
        for sym, entry in data.items()
        if isinstance(entry, dict)
    }
