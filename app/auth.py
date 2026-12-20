"""Optional PIN authentication with HMAC-signed HttpOnly cookies and brute-force rate limiting."""

from collections import defaultdict, deque
import hashlib
import hmac
import time

from fastapi import Request

from app.config import settings

SESSION_COOKIE_NAME = "diet_tracker_session"
_TOKEN_CONTEXT = b"diet-tracker-session-v1"
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300


class LoginRateLimiter:
    """In-memory sliding-window rate limiter to block PIN brute-force attacks (OWASP API2/API4)."""

    def __init__(
        self,
        max_attempts: int = LOGIN_MAX_ATTEMPTS,
        window_seconds: int = LOGIN_WINDOW_SECONDS,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def retry_after_seconds(self, key: str) -> int:
        """Return seconds until unlock if rate-limited, or 0 if allowed."""
        now = time.monotonic()
        bucket = self._prune(key, now)
        if len(bucket) < self.max_attempts:
            return 0
        oldest = bucket[0]
        return max(1, int(self.window_seconds - (now - oldest)))

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
        bucket.append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)

    def clear_all(self) -> None:
        self._failures.clear()


login_rate_limiter = LoginRateLimiter()


def get_client_ip(request: Request) -> str:
    """Extract client IP respecting reverse-proxy X-Forwarded-For (Render/Ingress)."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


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
