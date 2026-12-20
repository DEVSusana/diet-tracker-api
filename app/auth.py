"""Optional PIN authentication using an HMAC-signed HttpOnly session cookie."""

import hashlib
import hmac

from fastapi import Request

from app.config import settings

SESSION_COOKIE_NAME = "diet_tracker_session"
_TOKEN_CONTEXT = b"diet-tracker-session-v1"


def _configured_pin() -> str:
    return settings.app_access_pin.strip()


def is_pin_required() -> bool:
    """Return True when APP_ACCESS_PIN is configured."""
    return bool(_configured_pin())


def build_session_token(pin: str) -> str:
    """Derive a deterministic HMAC-SHA256 session token (never stores raw PIN)."""
    return hmac.new(pin.encode("utf-8"), _TOKEN_CONTEXT, hashlib.sha256).hexdigest()


def verify_pin(candidate: str) -> bool:
    """Constant-time PIN comparison to prevent timing attacks."""
    expected = _configured_pin()
    if not expected:
        return True
    return hmac.compare_digest(candidate.strip(), expected)


def is_request_authenticated(request: Request) -> bool:
    """Check whether the incoming request is authorized."""
    expected_pin = _configured_pin()
    if not expected_pin:
        return True
    cookie_value = request.cookies.get(SESSION_COOKIE_NAME, "")
    if not cookie_value:
        return False
    expected_token = build_session_token(expected_pin)
    return hmac.compare_digest(cookie_value, expected_token)


def is_https_request(request: Request) -> bool:
    """Detect HTTPS directly or behind a reverse proxy (Render, HF Spaces, Ingress)."""
    if request.url.scheme == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    first_proto = forwarded_proto.split(",")[0].strip().lower()
    return first_proto == "https"
