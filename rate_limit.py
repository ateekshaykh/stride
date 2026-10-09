"""Sliding-window rate limiters.

RateLimiter keeps its hits in memory (per process, lost on restart). DbRateLimiter, which the app
uses, keeps them in the database so several processes and restarts share one budget.
"""
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: int, cost: int = 1) -> int | None:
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


def rate_hit_table(metadata: Any) -> Any:
    """The table DbRateLimiter keeps its hits in; add it to the app's metadata so it gets created."""
    from sqlalchemy import Column, Float, Index, Integer, String, Table
    return Table(
        'rate_hit', metadata,
        Column('id', Integer, primary_key=True),
        Column('key', String(300), nullable=False),
        Column('at', Float, nullable=False),  # wall-clock seconds, so every process agrees
        Index('ix_rate_hit_key_at', 'key', 'at'),
    )


class DbRateLimiter:
    """The same sliding-window limiter as RateLimiter, but the hits live in the database, so several
    processes (or a restart) share one budget. A hit is checked and recorded in one transaction; two
    requests landing in the same instant can both squeeze in under the limit, so treat the limit as
    accurate to within one request per concurrent caller."""

    def __init__(self, table: Any, get_engine: Callable[[], Any], clock: Callable[[], float] = time.time) -> None:
        self._table = table
        self._get_engine = get_engine
        self._clock = clock

    def hit(self, key: str, limit: int, window_seconds: int, cost: int = 1) -> int | None:
        """Same contract as RateLimiter.hit: None if allowed, else the seconds until it would be."""
        from sqlalchemy import delete, insert, select
        if limit <= 0:
            return None
        if cost > limit:
            return window_seconds
        table = self._table
        now = self._clock()
        with self._get_engine().begin() as conn:
            conn.execute(delete(table).where(table.c.key == key, table.c.at <= now - window_seconds))
            earlier = [row.at for row in conn.execute(
                select(table.c.at).where(table.c.key == key).order_by(table.c.at, table.c.id))]
            if len(earlier) + cost > limit:
                needed = len(earlier) + cost - limit
                oldest_blocking = earlier[min(needed, len(earlier)) - 1]
                return max(1, int(window_seconds - (now - oldest_blocking)) + 1)
            conn.execute(insert(table), [{'key': key, 'at': now} for _ in range(cost)])
        return None

    def prune(self, older_than_seconds: int = 86400) -> int:
        """Drops hits too old to matter to any window, so idle keys do not pile up."""
        from sqlalchemy import delete
        with self._get_engine().begin() as conn:
            result = conn.execute(delete(self._table).where(self._table.c.at < self._clock() - older_than_seconds))
            return result.rowcount
