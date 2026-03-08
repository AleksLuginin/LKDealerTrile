from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from threading import Lock


class FixedWindowRateLimiter:
    def __init__(self, max_requests: int, window_seconds: int):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._store: dict[str, deque[datetime]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        now = datetime.now(UTC)
        threshold = now - timedelta(seconds=self.window_seconds)

        with self._lock:
            bucket = self._store[key]
            while bucket and bucket[0] < threshold:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = int((bucket[0] + timedelta(seconds=self.window_seconds) - now).total_seconds())
                return False, max(retry_after, 1)

            bucket.append(now)
            return True, 0
