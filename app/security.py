"""Shared security helpers: rate limiting and secret/PII scrubbing."""

from collections import deque
import re
import threading
import time


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter (per key, e.g. client IP)."""

    def __init__(self, *, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1.0, float(window_seconds))
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._hits.setdefault(key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - dq[0])) + 1)
                return False, retry_after
            dq.append(now)
            return True, 0


_SECRET_SCRUB_PATTERNS = [
    (re.compile(r"([?&](?:key|api_key|token|secret)=)[^&\s'\"]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bAQ\.[A-Za-z0-9_-]{8,}"), "AQ.[REDACTED]"),
    (re.compile(r"\b(Api-Key|Bearer|Token)\s+\S+", re.IGNORECASE), r"\1 [REDACTED]"),
    (re.compile(r"mongodb(?:\+srv)?://[^\s'\"]+", re.IGNORECASE), "mongodb://[REDACTED]"),
]


def sanitize_error_text(text: str, *, max_len: int = 180) -> str:
    """Strip potential secrets/URIs from error strings before storing or returning."""
    cleaned = text or ""
    for pat, repl in _SECRET_SCRUB_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned[:max_len]

