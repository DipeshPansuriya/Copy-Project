"""Per-client backoff on repeated failed code lookups.

The 6-digit code is the only secret for non-password clips, so guessing is the
attack. A guess that misses never touches an existing item, so a per-code
lockout cannot stop it; the counter has to follow the client. After
`max_misses` unknown codes within `window` seconds the client is blocked for
`base_block` seconds, doubling on each further strike up to `max_block`.

State is in process memory (per worker, reset on restart) and bounded. It adds
no new request or response fields; blocked clients get 429 + Retry-After, the
same shape the rate limiter already returns.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from .config import settings


@dataclass
class _Entry:
    misses: int = 0
    window_start: float = 0.0
    strikes: int = 0
    blocked_until: float = 0.0
    last_seen: float = 0.0


class LookupGuard:
    def __init__(
        self,
        max_misses: int | None = None,
        window: float | None = None,
        base_block: float | None = None,
        max_block: float | None = None,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # None = read the live setting on every call (keeps config testable).
        self._max_misses = max_misses
        self._window = window
        self._base_block = base_block
        self._max_block = max_block
        self._max_entries = max_entries
        self._clock = clock
        self._state: dict[str, _Entry] = {}

    def _cfg(self) -> tuple[int, float, float, float]:
        return (
            self._max_misses if self._max_misses is not None else settings.lookup_max_misses,
            self._window if self._window is not None else settings.lookup_window_seconds,
            self._base_block if self._base_block is not None else settings.lookup_block_seconds,
            self._max_block if self._max_block is not None else settings.lookup_max_block_seconds,
        )

    def reset(self) -> None:
        self._state.clear()

    def check(self, client: str) -> int:
        """Seconds the client must still wait (0 = allowed)."""
        entry = self._state.get(client)
        if entry is None:
            return 0
        remaining = entry.blocked_until - self._clock()
        return max(0, int(remaining + 0.999)) if remaining > 0 else 0

    def record_miss(self, client: str) -> None:
        max_misses, window, base_block, max_block = self._cfg()
        now = self._clock()
        entry = self._state.get(client)
        if entry is None:
            self._make_room(now, window, max_block)
            entry = self._state[client] = _Entry(window_start=now)
        entry.last_seen = now
        if now - entry.window_start > window:
            entry.misses = 0
            entry.window_start = now
        entry.misses += 1
        if entry.misses >= max_misses:
            entry.strikes += 1
            block = min(base_block * (2 ** (entry.strikes - 1)), max_block)
            entry.blocked_until = now + block
            entry.misses = 0
            entry.window_start = now

    def _make_room(self, now: float, window: float, max_block: float) -> None:
        if len(self._state) < self._max_entries:
            return
        idle = max(window, max_block) * 2
        for key in [
            k for k, e in self._state.items() if now - e.last_seen > idle and e.blocked_until <= now
        ]:
            del self._state[key]
        while len(self._state) >= self._max_entries:
            oldest = min(self._state, key=lambda k: self._state[k].last_seen)
            del self._state[oldest]


guard = LookupGuard()
