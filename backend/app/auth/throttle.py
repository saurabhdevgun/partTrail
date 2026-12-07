"""A limit on failed sign-in attempts from one network address at one company.

Locking an account after five wrong passwords stops guessing one person's password. This stops
the other attack: trying a few passwords on many accounts (stuffing passwords leaked elsewhere).
After `limit` failures in `window` seconds from one address, sign-in from there is refused,
right password or not, until the oldest failure is older than the window.

Kept in this server's memory: fine for one server; with several, each counts its own share.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable


class Throttle:
    def __init__(
        self,
        limit: int = 20,
        window: float = 600.0,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window = window
        self.clock = clock
        self.max_keys = max_keys
        self._failures: OrderedDict[Hashable, deque[float]] = OrderedDict()

    def _recent(self, key: Hashable) -> deque[float]:
        found = self._failures.get(key)
        if found is None:
            return deque()
        cutoff = self.clock() - self.window
        while found and found[0] <= cutoff:
            found.popleft()
        if not found:
            del self._failures[key]
        return found

    def wait(self, key: Hashable) -> int:
        """Seconds until this address may try again; 0 when it may now."""
        if self.limit <= 0:
            return 0
        recent = self._recent(key)
        if len(recent) < self.limit:
            return 0
        return max(1, int(recent[0] + self.window - self.clock()) + 1)

    def failed(self, key: Hashable) -> None:
        if self.limit <= 0:
            return
        recent = self._recent(key)
        recent.append(self.clock())
        self._failures[key] = recent
        self._failures.move_to_end(key)
        while len(self._failures) > self.max_keys:  # a flood of addresses can't use up memory
            self._failures.popitem(last=False)
