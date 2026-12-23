"""Shared Google OAuth 2.0 credential loader and service builder.

Eliminates duplicate token loading/refresh logic across Calendar, Gmail,
Briefing, and YouTube modules and ensures refreshed tokens are persisted
atomically back to disk.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Sequence

from jarvis_config import JARVIS_DIR
from jarvis_utils import atomic_write_text

_AUTH_LOCK = threading.Lock()
_SERVICE_CACHE: dict[tuple[str, str, str], object] = {}


def load_credentials(
    token_path: str | Path,
    scopes: Sequence[str],
    client_secrets_path: str | Path | None = None,
    allow_interactive: bool = True,
):
    """Load, refresh (and persist), or interactively obtain Google OAuth credentials."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    tok_file = Path(token_path)
    creds = None
    if tok_file.exists():
        creds = Credentials.from_authorized_user_file(str(tok_file), list(scopes))

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        atomic_write_text(tok_file, creds.to_json())
        return creds

    if not allow_interactive:
        raise FileNotFoundError(
            f"No valid Google OAuth token at {tok_file}. Authenticate via CLI first."
        )

    from google_auth_oauthlib.flow import InstalledAppFlow

    secrets_file = Path(client_secrets_path or (JARVIS_DIR / "credentials.json"))
    if not secrets_file.exists():
        raise FileNotFoundError(
            f"Missing OAuth client secrets file: {secrets_file}. "
            "Download Desktop OAuth JSON from Google Cloud Console."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(secrets_file), list(scopes))
    creds = flow.run_local_server(port=0)
    atomic_write_text(tok_file, creds.to_json())
    return creds


def get_google_service(
    api_name: str,
    api_version: str,
    token_path: str | Path,
    scopes: Sequence[str],
    client_secrets_path: str | Path | None = None,
    allow_interactive: bool = True,
):
    """Return a cached, thread-safe Google API client for (api_name, api_version, token_path)."""
    key = (api_name, api_version, str(Path(token_path).resolve()))
    with _AUTH_LOCK:
        cached = _SERVICE_CACHE.get(key)
        if cached is not None:
            return cached
        from googleapiclient.discovery import build

        creds = load_credentials(
            token_path=token_path,
            scopes=scopes,
            client_secrets_path=client_secrets_path,
            allow_interactive=allow_interactive,
        )
        service = build(api_name, api_version, credentials=creds)
        _SERVICE_CACHE[key] = service
        return service


def clear_service_cache() -> None:
    """Clear cached Google API service objects (useful after token revocation)."""
    with _AUTH_LOCK:
        _SERVICE_CACHE.clear()
