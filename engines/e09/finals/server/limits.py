"""Small in-memory rate limiter (sliding window), used per workspace and per address."""

from __future__ import annotations
import collections, threading, time


class RateLimiter:
    def __init__(self):
        self._hits: dict[str, collections.deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_s: float) -> bool:
        """Count this attempt and say whether it is within `limit` per `window_s`."""
        now = time.time()
        with self._lock:
            q = self._hits.setdefault(key, collections.deque())
            while q and q[0] < now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 5000:
                self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - window_s}
            return True
