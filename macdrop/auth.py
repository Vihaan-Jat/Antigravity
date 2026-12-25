"""Authentication, session cookies, CSRF protection, and rate limiting."""

from __future__ import annotations

import hmac
import http.cookies
import ipaddress
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

COOKIE_NAME = "macdrop_session"
MAX_FAILED_ATTEMPTS = 6
LOCKOUT_WINDOW_SECONDS = 300
LOCKOUT_DURATION_SECONDS = 180


def generate_pin(digits: int = 6) -> str:
    """Generate a cryptographically random numeric PIN."""
    upper = 10 ** digits
    return f"{secrets.randbelow(upper):0{digits}d}"


def generate_pair_token() -> str:
    """Generate a compact URL-safe pairing token (~24 chars) for QR codes."""
    return secrets.token_urlsafe(18)


def is_loopback_ip(ip_str: str) -> bool:
    if not ip_str:
        return False
    host = ip_str.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        addr = ipaddress.ip_address(host)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            return addr.ipv4_mapped.is_loopback
        return addr.is_loopback
    except ValueError:
        return host == "localhost"


def extract_client_ip(headers, remote_addr: str, trust_proxy: bool = False) -> str:
    """Determine client IP safely, trusting forwarding headers only from loopback proxy."""
    if trust_proxy and is_loopback_ip(remote_addr):
        cf_ip = headers.get("CF-Connecting-IP")
        if cf_ip:
            return cf_ip.strip()
        xff = headers.get("X-Forwarded-For")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
        real_ip = headers.get("X-Real-IP")
        if real_ip:
            return real_ip.strip()
    return remote_addr or "unknown"


@dataclass
class Session:
    session_id: str
    csrf_token: str
    created_at: float
    expires_at: float
    client_ip: str


class AuthManager:
    """Thread-safe PIN/token auth, session store, and brute-force rate limiter."""

    def __init__(
        self,
        pin: Optional[str] = None,
        require_auth: bool = True,
        session_ttl_hours: int = 24,
    ) -> None:
        self._lock = threading.Lock()
        self.require_auth = require_auth
        self.session_ttl_seconds = max(300, int(session_ttl_hours) * 3600)
        self._pin = self._sanitize_pin(pin) if pin else generate_pin(6)
        self._pair_token = generate_pair_token()
        self._sessions: dict[str, Session] = {}
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    @staticmethod
    def _sanitize_pin(pin: str) -> str:
        cleaned = str(pin).strip()
        if not (4 <= len(cleaned) <= 64):
            raise ValueError("Passcode/PIN must be between 4 and 64 characters.")
        return cleaned

    @property
    def pin(self) -> str:
        with self._lock:
            return self._pin

    @property
    def pair_token(self) -> str:
        with self._lock:
            return self._pair_token

    def regenerate_credentials(self, pin: Optional[str] = None) -> tuple[str, str]:
        """Rotate PIN and pairing token and revoke all active sessions."""
        new_pin = self._sanitize_pin(pin) if pin else generate_pin(6)
        new_token = generate_pair_token()
        with self._lock:
            self._pin = new_pin
            self._pair_token = new_token
            self._sessions.clear()
            self._failures.clear()
            self._locked_until.clear()
        return new_pin, new_token

    def active_session_count(self) -> int:
        now = time.time()
        with self._lock:
            self._prune_expired_locked(now)
            return len(self._sessions)

    def _prune_expired_locked(self, now: float) -> None:
        expired = [sid for sid, s in self._sessions.items() if s.expires_at <= now]
        for sid in expired:
            self._sessions.pop(sid, None)
        expired_locks = [ip for ip, until in self._locked_until.items() if until <= now]
        for ip in expired_locks:
            self._locked_until.pop(ip, None)

    def retry_after_seconds(self, client_ip: str) -> int:
        now = time.time()
        with self._lock:
            until = self._locked_until.get(client_ip, 0.0)
            if until > now:
                return max(1, int(until - now))
            return 0

    def _record_failure_locked(self, client_ip: str, now: float) -> None:
        window_start = now - LOCKOUT_WINDOW_SECONDS
        hist = [ts for ts in self._failures.get(client_ip, []) if ts >= window_start]
        hist.append(now)
        self._failures[client_ip] = hist
        if len(hist) >= MAX_FAILED_ATTEMPTS:
            self._locked_until[client_ip] = now + LOCKOUT_DURATION_SECONDS
            self._failures.pop(client_ip, None)

    def _create_session_locked(self, client_ip: str, now: float) -> Session:
        session_id = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(24)
        session = Session(
            session_id=session_id,
            csrf_token=csrf_token,
            created_at=now,
            expires_at=now + self.session_ttl_seconds,
            client_ip=client_ip,
        )
        self._sessions[session_id] = session
        return session

    def authenticate_pin(self, candidate: str, client_ip: str) -> tuple[Optional[Session], int]:
        """Attempt PIN login. Returns (Session, 0) or (None, retry_after_seconds)."""
        now = time.time()
        with self._lock:
            self._prune_expired_locked(now)
            until = self._locked_until.get(client_ip, 0.0)
            if until > now:
                return None, max(1, int(until - now))
            if hmac.compare_digest(str(candidate).strip().encode("utf-8"), self._pin.encode("utf-8")):
                self._failures.pop(client_ip, None)
                return self._create_session_locked(client_ip, now), 0
            self._record_failure_locked(client_ip, now)
            until = self._locked_until.get(client_ip, 0.0)
            if until > now:
                return None, max(1, int(until - now))
            return None, 0

    def authenticate_pair_token(self, token: str, client_ip: str) -> Optional[Session]:
        """Exchange QR pairing token for a session."""
        if not token:
            return None
        now = time.time()
        with self._lock:
            self._prune_expired_locked(now)
            until = self._locked_until.get(client_ip, 0.0)
            if until > now:
                return None
            if hmac.compare_digest(token.strip().encode("utf-8"), self._pair_token.encode("utf-8")):
                self._failures.pop(client_ip, None)
                return self._create_session_locked(client_ip, now)
            self._record_failure_locked(client_ip, now)
            return None

    def extract_session_id(self, cookie_header: Optional[str]) -> Optional[str]:
        if not cookie_header:
            return None
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(cookie_header)
        except http.cookies.CookieError:
            return None
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def validate_session(self, cookie_header: Optional[str]) -> Optional[Session]:
        if not self.require_auth:
            return Session(
                session_id="no-auth",
                csrf_token="no-auth",
                created_at=0.0,
                expires_at=time.time() + 86400,
                client_ip="lan",
            )
        sid = self.extract_session_id(cookie_header)
        if not sid:
            return None
        now = time.time()
        with self._lock:
            session = self._sessions.get(sid)
            if not session:
                return None
            if session.expires_at <= now:
                self._sessions.pop(sid, None)
                return None
            return session

    def verify_csrf(self, session: Session, token: Optional[str]) -> bool:
        if not self.require_auth:
            return True
        if not token:
            return False
        return hmac.compare_digest(token.encode("utf-8"), session.csrf_token.encode("utf-8"))

    def revoke_session(self, cookie_header: Optional[str]) -> None:
        sid = self.extract_session_id(cookie_header)
        if not sid:
            return
        with self._lock:
            self._sessions.pop(sid, None)

    def make_session_cookie(self, session: Session, secure: bool = False) -> str:
        attrs = [
            f"{COOKIE_NAME}={session.session_id}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={self.session_ttl_seconds}",
        ]
        if secure:
            attrs.append("Secure")
        return "; ".join(attrs)

    @staticmethod
    def clear_session_cookie(secure: bool = False) -> str:
        attrs = [
            f"{COOKIE_NAME}=",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            "Max-Age=0",
        ]
        if secure:
            attrs.append("Secure")
        return "; ".join(attrs)
