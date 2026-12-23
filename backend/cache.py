"""Small thread-safe caching primitives shared by backend modules.

- `TTLSingleFlightCache`: short-TTL result cache where concurrent misses for the same key
  are coalesced into a single computation ("single-flight"). Invalidation bumps a generation
  counter so a computation that started before an invalidation never repopulates the cache
  with stale data.
- `BoundedTTLCache`: TTL cache with a hard entry cap (LRU eviction) and expired-entry purging.
"""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, Hashable, Iterator, Optional, Tuple

_MISSING = object()


class TTLSingleFlightCache:
    def __init__(self, ttl_sec: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_sec = max(0.0, float(ttl_sec))
        self._clock = clock
        self._state_lock = threading.Lock()
        self._entries: Dict[Hashable, Tuple[float, Any]] = {}
        self._key_locks: Dict[Hashable, threading.Lock] = {}
        self._generation = 0
        self.hits = 0
        self.misses = 0

    def _fresh(self, key: Hashable) -> Any:
        entry = self._entries.get(key)
        if entry is None:
            return _MISSING
        stored_at, value = entry
        if self.ttl_sec <= 0 or (self._clock() - stored_at) >= self.ttl_sec:
            self._entries.pop(key, None)
            return _MISSING
        return value

    def get_or_compute(self, key: Hashable, compute: Callable[[], Any]) -> Any:
        """Return a deep copy of the cached value for `key`, computing it at most once concurrently."""
        if self.ttl_sec <= 0:
            return compute()

        with self._state_lock:
            value = self._fresh(key)
            if value is not _MISSING:
                self.hits += 1
                return copy.deepcopy(value)
            key_lock = self._key_locks.setdefault(key, threading.Lock())

        with key_lock:
            with self._state_lock:
                value = self._fresh(key)
                if value is not _MISSING:
                    # Another thread computed it while we waited (single-flight join).
                    self.hits += 1
                    return copy.deepcopy(value)
                self.misses += 1
                generation = self._generation

            result = compute()

            with self._state_lock:
                if generation == self._generation:
                    self._entries[key] = (self._clock(), copy.deepcopy(result))
            return result

    def invalidate(self) -> None:
        with self._state_lock:
            self._generation += 1
            self._entries.clear()

    def __len__(self) -> int:
        with self._state_lock:
            return len(self._entries)


class BoundedTTLCache:
    """TTL cache with a max entry count (LRU eviction). Not internally locked: callers hold a lock."""

    def __init__(
        self,
        ttl_sec: float,
        max_entries: int = 64,
        *,
        retain_sec: Optional[float] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_sec = max(0.0, float(ttl_sec))
        self.max_entries = max(1, int(max_entries))
        # Expired entries are kept (as stale fallbacks) until `retain_sec`, then purged.
        self.retain_sec = self.ttl_sec if retain_sec is None else max(0.0, float(retain_sec))
        self._clock = clock
        self._data: "OrderedDict[str, Tuple[float, Any]]" = OrderedDict()

    def get_entry(self, key: str) -> Optional[Tuple[float, Any]]:
        """Return (stored_at, value) even if expired (callers decide freshness)."""
        entry = self._data.get(key)
        if entry is not None:
            self._data.move_to_end(key)
        return entry

    def is_fresh(self, entry: Optional[Tuple[float, Any]]) -> bool:
        return (
            entry is not None
            and self.ttl_sec > 0
            and (self._clock() - entry[0]) < self.ttl_sec
        )

    def set(self, key: str, value: Any) -> None:
        self._data[key] = (self._clock(), value)
        self._data.move_to_end(key)
        self.purge_expired(self.retain_sec)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)

    def purge_expired(self, max_age_sec: Optional[float] = None) -> int:
        """Drop entries older than `max_age_sec` (default: retain_sec). Returns number removed."""
        limit = self.retain_sec if max_age_sec is None else max_age_sec
        if limit <= 0:
            return 0
        now = self._clock()
        stale = [k for k, (ts, _) in self._data.items() if (now - ts) >= limit]
        for k in stale:
            self._data.pop(k, None)
        return len(stale)

    def pop(self, key: str, default: Any = None) -> Any:
        entry = self._data.pop(key, None)
        return default if entry is None else entry

    def clear(self) -> None:
        self._data.clear()

    def keys(self) -> Iterator[str]:
        return iter(list(self._data.keys()))

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def __len__(self) -> int:
        return len(self._data)
