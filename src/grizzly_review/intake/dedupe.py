"""Remember keys for a limited time and report repeats.

Used twice in intake:
- delivery ID: drops the same message sent again (replays, redeliveries)
- repo + PR + commit SHA: drops different messages about code already reviewed
"""

import time
from collections import OrderedDict
from collections.abc import Callable


class TTLDeduper:
    """In-memory TTL set with a size cap. Intake runs as one replica, so one process is enough;
    the worker also checks the audit log before posting (persistent dedupe)."""

    def __init__(
        self,
        ttl_seconds: float = 3600,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._seen: OrderedDict[str, float] = OrderedDict()

    def seen_before(self, key: str) -> bool:
        """Record the key. True if it was already seen within the TTL."""
        now = self._clock()
        while self._seen:
            oldest_key, recorded_at = next(iter(self._seen.items()))
            if now - recorded_at < self._ttl:
                break
            del self._seen[oldest_key]
        if key in self._seen:
            return True
        self._seen[key] = now
        if len(self._seen) > self._max:
            self._seen.popitem(last=False)
        return False

    def forget(self, key: str) -> None:
        """Drop a key, so a retry of a message we failed to queue isn't treated as a duplicate."""
        self._seen.pop(key, None)
