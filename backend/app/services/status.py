"""The ONLY place segment status transitions are enforced.

draft -> translated -> in_review -> approved -> audio_rendered, plus needs_review, changes_requested, rejected.
"""
from __future__ import annotations

from app.core.errors import ApiError

STATUSES = ("draft", "translated", "in_review", "approved", "audio_rendered", "needs_review", "changes_requested", "rejected")
STAFF = {"admin", "coordinator"}
ALL = {"admin", "coordinator", "linguist", "system"}
LING = {"admin", "coordinator", "linguist"}

# (from, to) -> roles allowed
TRANSITIONS: dict[tuple[str, str], set[str]] = {
    ("draft", "translated"): ALL,
    ("draft", "needs_review"): ALL,
    ("draft", "in_review"): ALL,
    ("translated", "in_review"): ALL,
    ("translated", "approved"): ALL,  # ai_only auto-approve
    ("translated", "needs_review"): ALL,
    ("translated", "draft"): ALL,
    ("in_review", "approved"): LING,
    ("in_review", "changes_requested"): LING,
    ("in_review", "rejected"): STAFF,
    ("in_review", "needs_review"): ALL,
    ("in_review", "translated"): ALL,
    ("approved", "audio_rendered"): ALL,
    ("approved", "in_review"): LING,  # text/voice/timing edit invalidates approval
    ("approved", "changes_requested"): STAFF,
    ("audio_rendered", "in_review"): LING,
    ("audio_rendered", "approved"): ALL,  # audio invalidated, still approved text
    ("audio_rendered", "changes_requested"): STAFF,
    ("needs_review", "in_review"): ALL,
    ("needs_review", "translated"): ALL,
    ("needs_review", "approved"): LING,
    ("needs_review", "audio_rendered"): ALL,
    ("needs_review", "rejected"): STAFF,
    ("changes_requested", "in_review"): LING,
    ("changes_requested", "translated"): ALL,
    ("changes_requested", "approved"): STAFF,
    ("rejected", "draft"): STAFF,
    ("rejected", "in_review"): STAFF,
}

# edits that make existing audio stale
AUDIO_INVALIDATING = {"translation", "voice_override_id", "speed", "delivery", "start_ms", "end_ms", "kind", "speaker_id"}


def allowed(frm: str, to: str, role: str) -> bool:
    if frm == to:
        return True
    return role in TRANSITIONS.get((frm, to), set())


def transition(seg, to: str, role: str, reason: str = "") -> None:
    if to not in STATUSES:
        raise ApiError(400, f"'{to}' is not a valid status.", "bad_status")
    frm = seg.status
    if frm == to:
        if reason:
            seg.status_reason = reason
        return
    if (frm, to) not in TRANSITIONS:
        raise ApiError(409, f"A line cannot go from '{frm}' to '{to}'.", "bad_transition")
    if not allowed(frm, to, role):
        raise ApiError(403, f"Your role cannot move a line from '{frm}' to '{to}'.", "forbidden_transition")
    seg.status = to
    seg.status_reason = reason


def on_edit(seg, changed: set[str], role: str) -> None:
    """Apply side effects of an edit: audio stale, approval invalidated."""
    if changed & AUDIO_INVALIDATING:
        seg.audio_stale = True
        if seg.status in ("audio_rendered", "approved"):
            seg.status = "in_review"
            seg.status_reason = "changed since last approval"
        elif seg.status in ("draft",) and seg.translation:
            seg.status = "translated"
