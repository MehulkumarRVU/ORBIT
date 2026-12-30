from __future__ import annotations

import hmac

from fastapi import HTTPException, Request

from app.core.config import get_settings

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def get_auth_mode() -> str:
    return "token_required" if get_settings().api_token.strip() else "local_loopback"


def _extract_token(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.headers.get("x-orbit-token", "").strip()


def require_owner_auth(request: Request) -> str:
    """Non-lockout owner auth dependency.

    - If ORBIT_API_TOKEN is NOT set: allow loopback requests seamlessly (`local_loopback` mode).
    - If ORBIT_API_TOKEN IS set: require constant-time matching Bearer or X-Orbit-Token header.
    """
    expected = get_settings().api_token.strip()
    if not expected:
        client_host = (request.client.host if request.client else "") or "127.0.0.1"
        if client_host in LOOPBACK_HOSTS:
            return "owner_loopback"
        raise HTTPException(
            status_code=401,
            detail="Non-loopback access requires ORBIT_API_TOKEN to be configured.",
        )

    provided = _extract_token(request)
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing owner API token.",
        )
    return "owner_token"


def stable_owner_id(_actor: str) -> str:
    """Map authentication evidence to the current singleton owner key.

    Token/loopback labels are not tenant IDs and are never persisted. This fixed
    mapping remains until a separately approved multi-user identity design.
    """
    return "owner"
