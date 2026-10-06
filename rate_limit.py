"""A small in-memory sliding-window rate limiter.

Per-process and reset on restart, which is enough to stop one client from burning through
the OpenAI and PageSpeed quotas. Use a shared store (e.g. Redis) if this ever runs on
several workers or hosts.
"""
import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._hits = {}
        self._lock = threading.Lock()

    def hit(self, key, limit, window_seconds, cost=1):
        """Records `cost` uses of `key` unless that would exceed `limit` within the window.
        Returns None if allowed, otherwise the seconds until enough budget frees up.
        A limit of 0 or less disables the check."""
        if limit <= 0:
            return None
        if cost > limit:
            return window_seconds  # can never fit, however long the caller waits
        now = self._clock()
        with self._lock:
            recent = self._hits.setdefault(key, deque())
            while recent and now - recent[0] >= window_seconds:
                recent.popleft()
            if len(recent) + cost > limit:
                # Wait until enough of the oldest hits have expired to fit this request.
                needed = len(recent) + cost - limit
                oldest_blocking = recent[min(needed, len(recent)) - 1] if recent else now
                return max(1, int(window_seconds - (now - oldest_blocking)) + 1)
            recent.extend([now] * cost)
            if len(self._hits) > 10000:  # drop idle keys so memory can't grow without bound
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= window_seconds]:
                    del self._hits[k]
            return None
