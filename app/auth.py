"""Multi-user authentication with scrypt PIN hashing, HMAC-signed HttpOnly cookies, and rate limiting."""

from collections import defaultdict, deque
import hashlib
import hmac
import secrets
import time

from fastapi import Request

from app.config import settings

SESSION_COOKIE_NAME = "diet_tracker_session"
_TOKEN_CONTEXT = b"diet-tracker-multiuser-v1"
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
    """Extract client IP using the rightmost X-Forwarded-For hop added by the trusted reverse proxy.

    Using the rightmost hop (rather than the spoofable leftmost value) prevents clients
    from bypassing rate limiting by injecting arbitrary X-Forwarded-For headers.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def effective_invite_code() -> str:
    """Return active invite code (falls back to APP_ACCESS_PIN for seamless upgrades)."""
    return settings.invite_code.strip() or settings.app_access_pin.strip()


def _signing_key() -> bytes:
    raw = (
        settings.session_secret.strip()
        or settings.app_access_pin.strip()
        or settings.invite_code.strip()
        or "local-dev-insecure-key"
    )
    return hmac.new(raw.encode("utf-8"), _TOKEN_CONTEXT, hashlib.sha256).digest()


def is_auth_required() -> bool:
    """Return True when private access protection is configured."""
    return bool(effective_invite_code() or settings.session_secret.strip())


def verify_invite_code(candidate: str) -> bool:
    """Constant-time validation of the invite code."""
    expected = effective_invite_code()
    if not expected:
        return True
    return hmac.compare_digest(candidate.strip(), expected)


def hash_pin(pin: str) -> str:
    """Hash a user PIN with scrypt + random 16-byte salt (stdlib, zero external deps)."""
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(
        pin.strip().encode("utf-8"),
        salt=salt.encode("ascii"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    ).hex()
    return f"scrypt${salt}${digest}"


def verify_pin_hash(candidate: str, stored_hash: str) -> bool:
    """Verify a candidate PIN against a stored scrypt hash in constant time."""
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    _, salt, expected_hex = parts
    digest = hashlib.scrypt(
        candidate.strip().encode("utf-8"),
        salt=salt.encode("ascii"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    ).hex()
    return hmac.compare_digest(digest, expected_hex)


def build_user_session_cookie(
    user_id: int,
    username: str,
    ttl_seconds: int | None = None,
) -> str:
    """Sign a compact session cookie identifying user_id, username, and expiration timestamp."""
    ttl = ttl_seconds if ttl_seconds is not None else settings.session_cookie_max_age_days * 86400
    exp = int(time.time()) + ttl
    payload = f"{user_id}:{username}:{exp}"
    sig = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def parse_user_session_cookie(cookie_value: str) -> tuple[int, str] | None:
    """Verify HMAC signature and server-side expiration, returning (user_id, username) or None."""
    if not cookie_value:
        return None
    parts = cookie_value.split(":")
    if len(parts) != 4:
        return None
    raw_id, username, raw_exp, provided_sig = parts
    if not raw_id.isdigit() or not username or not raw_exp.isdigit():
        return None
    if int(raw_exp) <= int(time.time()):
        return None
    payload = f"{raw_id}:{username}:{raw_exp}"
    expected_sig = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        return None
    return int(raw_id), username


def get_session_user(request: Request) -> tuple[int, str] | None:
    """Extract authenticated (user_id, username) from request cookie."""
    cookie_value = request.cookies.get(SESSION_COOKIE_NAME, "")
    return parse_user_session_cookie(cookie_value)


def is_https_request(request: Request) -> bool:
    """Detect HTTPS directly or behind a reverse proxy (Render, HF Spaces, Ingress)."""
    if request.url.scheme == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    first_proto = forwarded_proto.split(",")[0].strip().lower()
    return first_proto == "https"
