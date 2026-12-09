from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, Request

from app.auth.provider import CurrentUser, current_user
from app.core.errors import ApiError

_hits: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()


def rate_limit(name: str, limit: int, per_s: int = 60):
    """Sliding-window limiter for expensive endpoints (per user)."""

    def dep(user: CurrentUser = Depends(current_user)) -> None:
        key = f"{name}:{user.id}"
        now = time.time()
        with _lock:
            q = _hits[key]
            while q and q[0] < now - per_s:
                q.popleft()
            if len(q) >= limit:
                raise ApiError(429, "You are doing that too quickly. Please wait a moment.", "rate_limited")
            q.append(now)

    return dep


def reset_limits() -> None:
    _hits.clear()


def paginate(page: int = 1, page_size: int = 50) -> tuple[int, int]:
    page_size = max(1, min(200, page_size))
    return (max(1, page) - 1) * page_size, page_size


def page_out(items: list, total: int, page: int, page_size: int) -> dict:
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"
