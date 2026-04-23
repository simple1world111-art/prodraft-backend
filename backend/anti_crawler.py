"""
Anti-Crawler / Anti-Bot Middleware for FastAPI
==============================================
Multi-layered protection:
1. IP-based rate limiting (sliding window)
2. Bot User-Agent detection
3. Request fingerprinting & behavioral analysis
4. Honeypot trap detection
5. Header anomaly detection
"""

import time
import re
import hashlib
import os
from collections import defaultdict
from threading import Lock
from typing import Optional
from fastapi import Request, Response, HTTPException, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse


# ─── Configuration ───────────────────────────────────────────────
# Rate limits (requests per window)
RATE_LIMIT_WINDOW = int(os.getenv("RATE_LIMIT_WINDOW", "60"))          # seconds
RATE_LIMIT_MAX_REQUESTS = int(os.getenv("RATE_LIMIT_MAX", "120"))      # per window for normal endpoints
RATE_LIMIT_STRICT = int(os.getenv("RATE_LIMIT_STRICT", "30"))          # per window for auth endpoints
RATE_LIMIT_BAN_THRESHOLD = int(os.getenv("RATE_LIMIT_BAN_THRESHOLD", "500"))  # ban after N in window
RATE_LIMIT_BAN_DURATION = int(os.getenv("RATE_LIMIT_BAN_DURATION", "3600"))   # ban duration (seconds)

# Paths with stricter rate limiting
STRICT_PATHS = {
    "/token", "/register", "/register/email", "/send-code",
    "/auth/google", "/reset-password", "/forgot-password",
}

# Paths exempt from rate limiting (health checks, etc.)
EXEMPT_PATHS = {"/", "/docs", "/openapi.json", "/redoc"}

# Path prefixes exempt from ALL anti-crawler checks (SSR + social crawlers)
EXEMPT_PREFIXES = ("/share/",)

# IPs exempt from ALL anti-crawler checks (localhost / internal services)
EXEMPT_IPS = {"127.0.0.1", "::1", "localhost"}

# Known bot User-Agent patterns (compiled for performance)
BOT_UA_PATTERNS = re.compile(
    r"(scrapy|crawl|spider|bot|slurp|wget|curl|python-requests|"
    r"httpx|aiohttp|go-http-client|java/|php/|perl|ruby|"
    r"headlesschrome|phantomjs|selenium|puppeteer|playwright|"
    r"httpclient|libwww|mechanize|winhttp|node-fetch|"
    r"apache-httpclient|okhttp|postmanruntime|insomnia)",
    re.IGNORECASE,
)

# Legitimate bot User-Agents to allow (search engines, social previews)
ALLOWED_BOTS = re.compile(
    r"(googlebot|bingbot|yandexbot|duckduckbot|slackbot|"
    r"twitterbot|facebookexternalhit|linkedinbot|whatsapp|"
    r"telegrambot|discordbot|applebot)",
    re.IGNORECASE,
)

# Suspicious header combinations
REQUIRED_HEADERS_BROWSER = {"accept", "accept-language"}


# ─── In-Memory Storage (Thread-Safe) ─────────────────────────────
class RateLimitStore:
    """Sliding window rate limiter with in-memory storage."""

    def __init__(self):
        self._requests: dict[str, list[float]] = defaultdict(list)
        self._bans: dict[str, float] = {}  # ip -> ban_expiry_timestamp
        self._lock = Lock()
        self._last_cleanup = time.time()
        self._cleanup_interval = 300  # cleanup every 5 minutes

    def _cleanup_old(self):
        """Periodically remove expired entries to prevent memory leak."""
        now = time.time()
        if now - self._last_cleanup < self._cleanup_interval:
            return
        self._last_cleanup = now
        cutoff = now - RATE_LIMIT_WINDOW * 2

        expired_keys = [
            k for k, v in self._requests.items()
            if not v or v[-1] < cutoff
        ]
        for k in expired_keys:
            del self._requests[k]

        expired_bans = [
            k for k, v in self._bans.items()
            if v < now
        ]
        for k in expired_bans:
            del self._bans[k]

    def is_banned(self, key: str) -> bool:
        with self._lock:
            expiry = self._bans.get(key)
            if expiry and expiry > time.time():
                return True
            return False

    def ban(self, key: str, duration: int = RATE_LIMIT_BAN_DURATION):
        with self._lock:
            self._bans[key] = time.time() + duration

    def record_and_check(self, key: str, limit: int) -> tuple[bool, int]:
        """
        Record a request and check against limit.
        Returns (allowed: bool, current_count: int).
        """
        now = time.time()
        with self._lock:
            self._cleanup_old()
            window_start = now - RATE_LIMIT_WINDOW

            # Remove old timestamps
            timestamps = self._requests[key]
            self._requests[key] = [t for t in timestamps if t > window_start]
            self._requests[key].append(now)

            count = len(self._requests[key])

            # Auto-ban if severe abuse
            if count > RATE_LIMIT_BAN_THRESHOLD:
                self._bans[key] = now + RATE_LIMIT_BAN_DURATION

            return count <= limit, count


# Global store instance
_store = RateLimitStore()

# ─── Suspicious behavior tracking ────────────────────────────────
class BehaviorTracker:
    """Track suspicious request patterns per IP."""

    def __init__(self):
        self._scores: dict[str, float] = defaultdict(float)
        self._last_decay: dict[str, float] = {}
        self._lock = Lock()

    def add_score(self, ip: str, points: float):
        with self._lock:
            now = time.time()
            # Decay old scores (half-life of 5 minutes)
            last = self._last_decay.get(ip, now)
            elapsed = now - last
            decay_factor = 0.5 ** (elapsed / 300)
            self._scores[ip] = self._scores[ip] * decay_factor + points
            self._last_decay[ip] = now

    def get_score(self, ip: str) -> float:
        with self._lock:
            now = time.time()
            last = self._last_decay.get(ip, now)
            elapsed = now - last
            decay_factor = 0.5 ** (elapsed / 300)
            return self._scores.get(ip, 0) * decay_factor

    def reset(self, ip: str):
        with self._lock:
            self._scores[ip] = 0


_behavior = BehaviorTracker()

# Threshold for auto-banning based on behavior score
BEHAVIOR_BAN_THRESHOLD = float(os.getenv("BEHAVIOR_BAN_THRESHOLD", "50"))


# ─── Helper Functions ─────────────────────────────────────────────
def get_client_ip(request: Request) -> str:
    """Extract real client IP from proxy headers."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    xri = request.headers.get("x-real-ip")
    if xri:
        return xri.strip()
    return request.client.host if request.client else "unknown"


def get_request_fingerprint(request: Request) -> str:
    """Generate a fingerprint from request characteristics."""
    parts = [
        get_client_ip(request),
        request.headers.get("user-agent", ""),
        request.headers.get("accept-language", ""),
        request.headers.get("accept-encoding", ""),
    ]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def is_bot_ua(ua: str) -> bool:
    """Check if User-Agent matches known bot patterns."""
    if not ua or len(ua) < 10:
        return True  # Empty or extremely short UA is suspicious
    if ALLOWED_BOTS.search(ua):
        return False  # Allow legitimate bots
    return bool(BOT_UA_PATTERNS.search(ua))


def has_header_anomalies(request: Request) -> tuple[bool, str]:
    """
    Detect header anomalies common in scrapers/bots.
    Returns (is_suspicious, reason).
    """
    headers = request.headers

    ua = headers.get("user-agent", "")

    # 1. Missing essential browser headers
    present_headers = set(k.lower() for k in headers.keys())
    missing = REQUIRED_HEADERS_BROWSER - present_headers
    if missing and not ALLOWED_BOTS.search(ua):
        return True, f"Missing browser headers: {missing}"

    # 2. Accept header mismatch — browser claims but sends non-browser Accept
    accept = headers.get("accept", "")
    if ua and "mozilla" in ua.lower() and accept and "text/html" not in accept.lower() and "application/json" not in accept.lower() and "*/*" not in accept:
        return True, "Accept header mismatch for browser UA"

    # 3. Connection header with suspicious values
    conn = headers.get("connection", "").lower()
    if conn == "close" and "mozilla" in ua.lower():
        # Real browsers use keep-alive
        return True, "Browser UA with Connection: close"

    return False, ""


# ─── Honeypot endpoints ──────────────────────────────────────────
HONEYPOT_PATHS = {
    "/wp-admin", "/wp-login.php", "/.env", "/admin/login",
    "/phpmyadmin", "/administrator", "/.git/config",
    "/xmlrpc.php", "/api/v1/admin", "/config.json",
}


# ─── Main Middleware ──────────────────────────────────────────────
class AntiCrawlerMiddleware(BaseHTTPMiddleware):
    """
    Multi-layered anti-crawler protection middleware.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        ip = get_client_ip(request)
        path = request.url.path.rstrip("/") or "/"
        method = request.method.upper()
        ua = request.headers.get("user-agent", "")

        # ── Exempt internal/localhost requests (Next.js SSR, etc.) ──
        if ip in EXEMPT_IPS:
            return await call_next(request)

        # ── Layer 0: Check if IP is banned ──
        if _store.is_banned(ip):
            # Still allow exempt-prefix paths (SSR + social crawlers) even if IP is banned
            if not any(path.startswith(prefix) for prefix in EXEMPT_PREFIXES):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Please try again later."},
                    headers={"Retry-After": str(RATE_LIMIT_BAN_DURATION)},
                )

        # ── Early exit for exempt prefix paths (SSR, social preview crawlers) ──
        if any(path.startswith(prefix) for prefix in EXEMPT_PREFIXES):
            return await call_next(request)

        # ── Layer 1: Honeypot trap ──
        if path.lower() in HONEYPOT_PATHS or path.lower().startswith(("/.env", "/.git")):
            # Silently ban — only scanners/bots hit these paths
            _store.ban(ip, RATE_LIMIT_BAN_DURATION * 2)
            _behavior.add_score(ip, 30)
            # Return 404 to not reveal the trap
            return JSONResponse(
                status_code=404,
                content={"detail": "Not found"},
            )

        # ── Layer 2: Bot User-Agent detection ──
        if is_bot_ua(ua):
            _behavior.add_score(ip, 5)
            # Don't block immediately — some legitimate tools have bot-like UAs
            # But apply much stricter rate limits
            rate_key = f"bot:{ip}"
            allowed, count = _store.record_and_check(rate_key, limit=10)
            if not allowed:
                _store.ban(ip, RATE_LIMIT_BAN_DURATION)
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded."},
                    headers={"Retry-After": str(RATE_LIMIT_BAN_DURATION)},
                )

        # ── Layer 3: Header anomaly detection ──
        suspicious, reason = has_header_anomalies(request)
        if suspicious:
            _behavior.add_score(ip, 3)

        # ── Layer 4: Behavior score check ──
        behavior_score = _behavior.get_score(ip)
        if behavior_score >= BEHAVIOR_BAN_THRESHOLD:
            _store.ban(ip, RATE_LIMIT_BAN_DURATION)
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please try again later."},
                headers={"Retry-After": str(RATE_LIMIT_BAN_DURATION)},
            )

        # ── Layer 5: IP-based rate limiting ──
        if path not in EXEMPT_PATHS:
            # Determine rate limit based on path sensitivity
            if path in STRICT_PATHS:
                limit = RATE_LIMIT_STRICT
                rate_key = f"strict:{ip}:{path}"
            else:
                limit = RATE_LIMIT_MAX_REQUESTS
                rate_key = f"normal:{ip}"

            allowed, count = _store.record_and_check(rate_key, limit)

            if not allowed:
                _behavior.add_score(ip, 10)
                remaining_window = RATE_LIMIT_WINDOW
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please slow down."},
                    headers={
                        "Retry-After": str(remaining_window),
                        "X-RateLimit-Limit": str(limit),
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": str(int(time.time()) + remaining_window),
                    },
                )

        # ── Layer 6: Rapid-fire detection (same fingerprint) ──
        fingerprint = get_request_fingerprint(request)
        fp_key = f"fp:{fingerprint}"
        fp_allowed, fp_count = _store.record_and_check(fp_key, RATE_LIMIT_MAX_REQUESTS)
        if not fp_allowed:
            _behavior.add_score(ip, 15)

        # ── Process request ──
        response = await call_next(request)

        # Add security headers to response
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"

        # Add rate limit info headers (for non-exempt paths)
        if path not in EXEMPT_PATHS:
            limit_val = RATE_LIMIT_STRICT if path in STRICT_PATHS else RATE_LIMIT_MAX_REQUESTS
            response.headers["X-RateLimit-Limit"] = str(limit_val)

        return response


# ─── API endpoint to check/report status (for admin) ─────────────
def get_anti_crawler_stats() -> dict:
    """Return current anti-crawler statistics for admin dashboard."""
    with _store._lock:
        return {
            "active_tracking": len(_store._requests),
            "active_bans": len([k for k, v in _store._bans.items() if v > time.time()]),
            "banned_ips": [
                {"ip": k, "expires_in": int(v - time.time())}
                for k, v in _store._bans.items()
                if v > time.time()
            ],
        }


def manually_ban_ip(ip: str, duration: int = 3600):
    """Manually ban an IP address."""
    _store.ban(ip, duration)


def manually_unban_ip(ip: str):
    """Manually unban an IP address."""
    with _store._lock:
        _store._bans.pop(ip, None)
    _behavior.reset(ip)
