"""The only code that writes `field_results` or changes `votes_status`: this is its front door, and app/settling/ does the
work.

Everything runs in the caller's transaction. Lock order, everywhere: form, version, tasks (by id), field_results. The
audit log is locked last, by the database, at commit. Someone who locks a B form and station forms takes the B form first.

A form that is counted keeps its accepted numbers until new ones are ready. A decision that changes a counted number
goes to `proposed_results`. When the numbers it leads to need no more checks, all of them are accepted in one step."""
from app.checks import Value
from app.settling.asking import PRIORITY, open_task, send_to_people
from app.settling.base import (
    COUNTED,
    LIVE,
    NOT_USABLE,
    OTHER_VOTE_FIELDS,
    advance,
    is_current,
    lock_version,
    vote_fields,
)
from app.settling.decisions import settle_task
from app.settling.readings import ai_saw, settle_ai
from app.settling.splitting import settle_split
from app.settling.state import register_changed
from app.settling.versions import let_go, make_current, reject_version, reprocess, restore_version
from app.settling.wrong_sum import leave_to_reviewer, settle_wrong_sum

__all__ = [
    "COUNTED", "LIVE", "NOT_USABLE", "OTHER_VOTE_FIELDS", "PRIORITY", "Value", "advance", "ai_saw", "is_current", "leave_to_reviewer",
    "let_go", "lock_version", "make_current", "open_task", "register_changed", "reject_version", "reprocess", "restore_version", "send_to_people",
    "settle_ai", "settle_split", "settle_task", "settle_wrong_sum", "vote_fields",
]  # fmt: skip
