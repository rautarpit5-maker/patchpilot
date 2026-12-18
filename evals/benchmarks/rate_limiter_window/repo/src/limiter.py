"""Per-key sliding window rate limiter."""

from collections import defaultdict, deque


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int, window_sec: float) -> None:
        self.max_requests = max_requests
        self.window_sec = window_sec
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, now: float) -> bool:
        bucket = self._hits[key]
        # Keep timestamps from the window
        while bucket and (now - bucket[0]) > self.window_sec:
            bucket.popleft()
        if len(bucket) > self.max_requests:
            return False
        bucket.append(now)
        return True
