"""UsageMeter interface (reserve / settle / refund) with a simple local implementation.

Noun integration: replace LocalUsageMeter with an adapter onto Noun's hours metering (add a dubbing usage kind).
"""
from __future__ import annotations

from typing import Protocol

from app.core.config import get_settings
from app.core.errors import ApiError


class UsageMeter(Protocol):
    def reserve(self, user_id: str, minutes: float, project_id: str) -> str: ...
    def settle(self, reservation: str, actual_minutes: float) -> None: ...
    def refund(self, reservation: str) -> None: ...


class LocalUsageMeter:
    """Tracks reserved/settled media minutes in memory per process; limit from settings (0 = unlimited)."""

    def __init__(self):
        self.res: dict[str, tuple[str, float]] = {}
        self.used: dict[str, float] = {}

    def reserve(self, user_id: str, minutes: float, project_id: str) -> str:
        limit = float(getattr(get_settings(), "monthly_minutes_limit", 0) or 0)
        if limit and self.used.get(user_id, 0) + minutes > limit:
            raise ApiError(402, "Your monthly dubbing minutes are used up.", "quota")
        rid = f"{project_id}:{len(self.res)}"
        self.res[rid] = (user_id, minutes)
        return rid

    def settle(self, reservation: str, actual_minutes: float) -> None:
        u, _ = self.res.pop(reservation, ("", 0))
        if u:
            self.used[u] = self.used.get(u, 0) + actual_minutes

    def refund(self, reservation: str) -> None:
        self.res.pop(reservation, None)


meter: UsageMeter = LocalUsageMeter()
