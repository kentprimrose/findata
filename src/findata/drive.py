"""Pure Google Drive REST API v3 uploader and OAuth 2.0 helper."""

from __future__ import annotations

import argparse
import http.server
import json
import os
import sys
import urllib.parse
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
DRIVE_UPLOAD_URL = (
    "https://www.googleapis.com/upload/drive/v3/files"
    "?uploadType=multipart&supportsAllDrives=true&fields=id,name,webViewLink"
)
DRIVE_FILE_GET_URL = "https://www.googleapis.com/drive/v3/files/{file_id}"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

DEFAULT_ADVICE_FOLDER_ID = "1O6vqoHkUhHUG57EEjL5WkxR7yF1UluX2"
DEFAULT_DRIVE_OAUTH_PATH = "~/.config/findata/google-drive-oauth.json"
DEFAULT_OAUTH_CLIENT_PATH = "~/.config/findata/google-oauth-client.json"


class DriveUploadError(RuntimeError):
    """Raised when Google Drive API authentication or upload fails."""


def _load_oauth_token(oauth_path: Path) -> str:
    data = json.loads(oauth_path.read_text(encoding="utf-8"))
    creds = Credentials.from_authorized_user_info(data, scopes=[DRIVE_SCOPE])
    creds.refresh(Request())
    if not creds.token:
        raise DriveUploadError(f"OAuth credentials in {oauth_path} returned no token.")
    return str(creds.token)


def _load_service_account_token(sa_path: Path) -> str:
    creds = service_account.Credentials.from_service_account_file(
        str(sa_path),
        scopes=[DRIVE_SCOPE],
    )
    creds.refresh(Request())
    if not creds.token:
        raise DriveUploadError(
            f"Service account key in {sa_path} returned no access token."
        )
    return str(creds.token)


def resolve_drive_token(
    *,
    oauth_path: Path = Path(DEFAULT_DRIVE_OAUTH_PATH),
    google_key: Path | None = None,
) -> tuple[str, str]:
    """Obtain a Google Drive API Bearer token via user OAuth or service account.

    Prefers user OAuth (``google-drive-oauth.json``), which works with personal
    My Drive folders using the user's storage quota. Falls back to the service
    account key (works with Google Workspace Shared Drives).

    Args:
        oauth_path: Path to saved OAuth authorized-user JSON.
        google_key: Optional path to service account JSON key.

    Returns:
        Tuple of ``(access_token, auth_mode)`` where ``auth_mode`` is ``"oauth"``
        or ``"service_account"``.

    Raises:
        DriveUploadError: If neither credential source is available or valid.
    """
    exp_oauth = oauth_path.expanduser()
    if exp_oauth.is_file():
        return _load_oauth_token(exp_oauth), "oauth"

    if google_key is not None and google_key.expanduser().is_file():
        return _load_service_account_token(google_key.expanduser()), "service_account"

    raise DriveUploadError(
        f"No Google Drive credentials found at {exp_oauth}. "
        "Run `findata auth-drive` to authorize Google Drive API access."
    )


def build_multipart_pdf_body(
    filename: str,
    folder_id: str,
    pdf_bytes: bytes,
    *,
    boundary: str = "findata_pdf_upload_boundary",
) -> tuple[bytes, str]:
    """Construct a Google Drive API ``uploadType=multipart`` payload for a PDF."""
    metadata = json.dumps(
        {
            "name": filename,
            "mimeType": "application/pdf",
            "parents": [folder_id],
        }
    ).encode()
    body = (
        (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        ).encode()
        + metadata
        + (f"\r\n--{boundary}\r\nContent-Type: application/pdf\r\n\r\n").encode()
        + pdf_bytes
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return body, f"multipart/related; boundary={boundary}"


def upload_pdf_to_drive(
    pdf_path: Path,
    *,
    folder_id: str = DEFAULT_ADVICE_FOLDER_ID,
    oauth_path: Path = Path(DEFAULT_DRIVE_OAUTH_PATH),
    google_key: Path | None = None,
    session: requests.Session | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[str, str]:
    """Upload a PDF to a Google Drive folder using the Google Drive REST API v3.

    Args:
        pdf_path: Path to the local PDF file to upload.
        folder_id: Target Google Drive folder ID.
        oauth_path: Path to user OAuth credentials JSON (preferred for My Drive).
        google_key: Optional service account key JSON (fallback for Shared Drives).
        session: Optional ``requests.Session`` for HTTP calls.
        on_progress: Optional progress callback.

    Returns:
        Tuple of ``(file_id, web_view_link)``.

    Raises:
        DriveUploadError: If authentication or the Drive API upload fails.
    """
    token, auth_mode = resolve_drive_token(oauth_path=oauth_path, google_key=google_key)
    if on_progress:
        on_progress(
            f"Uploading {pdf_path.name} to Google Drive folder {folder_id} "
            f"via Drive REST API ({auth_mode})..."
        )

    body, content_type = build_multipart_pdf_body(
        pdf_path.name, folder_id, pdf_path.read_bytes()
    )
    client = session or requests.Session()
    try:
        resp = client.post(
            DRIVE_UPLOAD_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": content_type,
            },
            data=body,
            timeout=60,
        )
    except requests.RequestException as exc:
        raise DriveUploadError(f"Drive API request failed: {exc}") from exc

    if not resp.ok:
        hint = ""
        if auth_mode == "service_account" and resp.status_code in (403, 404):
            hint = (
                " Personal 'My Drive' folders require user OAuth (service accounts "
                "have no personal Drive storage quota). Run `findata auth-drive` "
                "to save user OAuth credentials to "
                f"{oauth_path.expanduser()}."
            )
        raise DriveUploadError(
            f"Google Drive API upload failed (HTTP {resp.status_code}): "
            f"{resp.text[:250]}.{hint}"
        )

    payload: dict[str, Any] = resp.json()
    file_id = str(payload.get("id") or "")
    web_link = str(
        payload.get("webViewLink")
        or (f"https://drive.google.com/file/d/{file_id}/view" if file_id else "")
    )
    return file_id, web_link


def _load_oauth_client_config(client_path: Path) -> tuple[str, str, str]:
    expanded = client_path.expanduser()
    if not expanded.is_file():
        raise DriveUploadError(
            f"OAuth client JSON not found at {expanded}. Download a 'Desktop app' "
            "OAuth client ID JSON from Google Cloud Console (APIs & Services -> "
            f"Credentials) and save it to {expanded} (chmod 600)."
        )
    raw = json.loads(expanded.read_text(encoding="utf-8"))
    block = raw.get("installed") or raw.get("web") or raw
    client_id = str(block.get("client_id") or "")
    client_secret = str(block.get("client_secret") or "")
    token_uri = str(block.get("token_uri") or GOOGLE_TOKEN_URL)
    if not client_id or not client_secret:
        raise DriveUploadError(f"Missing client_id/client_secret in {expanded}.")
    return client_id, client_secret, token_uri


def _capture_oauth_code(auth_url: str, server: http.server.HTTPServer) -> str:
    captured: dict[str, str] = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in qs:
                captured["code"] = qs["code"][0]
            elif "error" in qs:
                captured["error"] = qs["error"][0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<h3>Google Drive authorization complete. You may close this tab.</h3>"
            )

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server.RequestHandlerClass = _Handler
    print(f"Open this URL to authorize Google Drive API access:\n{auth_url}\n")
    webbrowser.open(auth_url)
    server.handle_request()
    if "error" in captured:
        raise DriveUploadError(f"Google OAuth returned error: {captured['error']}")
    code = captured.get("code")
    if not code:
        raise DriveUploadError("No authorization code received on loopback callback.")
    return code


def run_auth_drive(argv: Sequence[str] | None = None) -> int:
    """Interactive one-time OAuth 2.0 setup for Google Drive API uploads."""
    parser = argparse.ArgumentParser(
        prog="findata auth-drive",
        description="Authorize Google Drive REST API access via OAuth 2.0.",
    )
    parser.add_argument(
        "--client-secret",
        default=os.environ.get("FINDATA_OAUTH_CLIENT", DEFAULT_OAUTH_CLIENT_PATH),
        help=(
            "Path to Desktop OAuth client JSON from GCP Console "
            f"(default: {DEFAULT_OAUTH_CLIENT_PATH})."
        ),
    )
    parser.add_argument(
        "--out",
        default=os.environ.get("FINDATA_DRIVE_OAUTH", DEFAULT_DRIVE_OAUTH_PATH),
        help=f"Path to save OAuth token JSON (default: {DEFAULT_DRIVE_OAUTH_PATH}).",
    )
    parser.add_argument(
        "--verify-folder-id",
        default=os.environ.get("FINDATA_DRIVE_FOLDER_ID", DEFAULT_ADVICE_FOLDER_ID),
        help=f"Folder ID to verify after auth (default: {DEFAULT_ADVICE_FOLDER_ID}).",
    )
    args = parser.parse_args(argv)

    try:
        client_id, client_secret, token_uri = _load_oauth_client_config(
            Path(args.client_secret)
        )
        server = http.server.HTTPServer(
            ("127.0.0.1", 0), http.server.BaseHTTPRequestHandler
        )
        try:
            port = server.server_address[1]
            redirect_uri = f"http://127.0.0.1:{port}"
            auth_url = f"{GOOGLE_AUTH_URL}?" + urllib.parse.urlencode(
                {
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "response_type": "code",
                    "scope": DRIVE_SCOPE,
                    "access_type": "offline",
                    "prompt": "consent",
                }
            )
            code = _capture_oauth_code(auth_url, server)
        finally:
            server.server_close()

        resp = requests.post(
            token_uri,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=30,
        )
        if not resp.ok:
            raise DriveUploadError(
                f"Token exchange failed (HTTP {resp.status_code}): {resp.text[:200]}"
            )
        tok = resp.json()
        if not tok.get("refresh_token"):
            raise DriveUploadError("Google did not return a refresh_token.")

        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": tok["refresh_token"],
                    "token_uri": token_uri,
                    "scopes": [DRIVE_SCOPE],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.chmod(out_path, 0o600)
        print(f"Saved Google Drive OAuth credentials to {out_path} (0600).")

        if args.verify_folder_id:
            check = requests.get(
                DRIVE_FILE_GET_URL.format(file_id=args.verify_folder_id),
                headers={"Authorization": f"Bearer {tok['access_token']}"},
                params={
                    "fields": "id,name,capabilities(canAddChildren)",
                    "supportsAllDrives": "true",
                },
                timeout=15,
            )
            if check.ok:
                info = check.json()
                can_add = (info.get("capabilities") or {}).get("canAddChildren")
                print(
                    f"Verified Drive folder '{info.get('name')}' "
                    f"({info.get('id')}), canAddChildren={can_add}."
                )
            else:
                print(
                    f"Warning: could not verify folder {args.verify_folder_id} "
                    f"(HTTP {check.status_code}).",
                    file=sys.stderr,
                )
        return 0
    except DriveUploadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
