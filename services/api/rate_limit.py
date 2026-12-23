"""Lightweight sliding-window rate limiter for authentication and sensitive routes."""
import time
from collections import defaultdict, deque
from typing import Deque, Dict
from fastapi import HTTPException, Request, status
from packages.config.settings import get_settings


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int, window_seconds: int):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        if get_settings().is_test:
            return
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._buckets[key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down and try again shortly.",
                headers={"Retry-After": str(self.window_seconds)},
            )
        bucket.append(now)


auth_rate_limiter = SlidingWindowRateLimiter(max_requests=20, window_seconds=60)
sensitive_rate_limiter = SlidingWindowRateLimiter(max_requests=40, window_seconds=60)


def rate_limit_auth(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    auth_rate_limiter.check(f"auth:{ip}:{request.url.path}")


def rate_limit_sensitive(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    sensitive_rate_limiter.check(f"sens:{ip}:{request.url.path}")
