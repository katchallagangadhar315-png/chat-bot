"""In-memory sliding-window rate limiter keyed by IP address and user ID."""

import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple

from fastapi import HTTPException, Request, status

from app.config import get_settings


class SlidingWindowRateLimiter:
    """Thread-safe sliding window rate limiter."""

    def __init__(self, window_seconds: int = 60) -> None:
        self.window_seconds = window_seconds
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int) -> Tuple[bool, int]:
        """Record an attempt and return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        """Clear all buckets (useful in unit tests)."""
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter(window_seconds=60)
image_rate_limiter = SlidingWindowRateLimiter(window_seconds=3600)


def get_client_ip(request: Request) -> str:
    """Extract client IP respecting X-Forwarded-For when deployed behind a proxy."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def enforce_rate_limit(request: Request, user_id: int | None = None, custom_limit: int | None = None) -> None:
    """Enforce per-IP and optional per-user rate limits."""
    settings = get_settings()
    limit = custom_limit or settings.RATE_LIMIT_PER_MINUTE
    ip = get_client_ip(request)

    allowed_ip, retry_ip = rate_limiter.check(f"ip:{ip}", limit)
    if not allowed_ip:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded for your IP. Please wait {retry_ip}s and try again.",
            headers={"Retry-After": str(retry_ip)},
        )

    if user_id is not None:
        allowed_user, retry_user = rate_limiter.check(f"user:{user_id}", limit)
        if not allowed_user:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"You are sending requests too quickly. Please wait {retry_user}s and try again.",
                headers={"Retry-After": str(retry_user)},
            )


def enforce_image_rate_limit(request: Request, user_id: int | None = None) -> None:
    """Enforce a separate hourly rate limit for image generation and editing."""
    settings = get_settings()
    limit = max(1, settings.IMAGE_RATE_LIMIT_PER_HOUR)
    ip = get_client_ip(request)

    allowed_ip, retry_ip = image_rate_limiter.check(f"img-ip:{ip}", limit)
    if not allowed_ip:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Hourly image generation limit ({limit}/hr) reached. Please try again in {retry_ip}s.",
            headers={"Retry-After": str(retry_ip)},
        )

    if user_id is not None:
        allowed_user, retry_user = image_rate_limiter.check(f"img-user:{user_id}", limit)
        if not allowed_user:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"You reached your hourly image limit ({limit}/hr). Please try again in {retry_user}s.",
                headers={"Retry-After": str(retry_user)},
            )
