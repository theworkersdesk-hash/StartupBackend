"""Support-ticket logic.

Tickets are stored in MongoDB, **bucketed by user type** — one collection per
role (`support_tickets_founder`, `_investor`, `_vibe_coder`). Each user may hold
at most ``MAX_ACTIVE_TICKETS`` tickets in an *active* status at once.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.database import get_mongo_db
from app.services.mongo_repo import SUPPORT_TICKET_COLLECTIONS

MAX_ACTIVE_TICKETS = 3

STATUS_OPEN = "OPEN"
STATUS_IN_PROGRESS = "IN_PROGRESS"
STATUS_RESOLVED = "RESOLVED"
STATUS_CLOSED = "CLOSED"

ALL_STATUSES = {STATUS_OPEN, STATUS_IN_PROGRESS, STATUS_RESOLVED, STATUS_CLOSED}
# "Active" = still needs attention; these count toward the per-user cap.
ACTIVE_STATUSES = {STATUS_OPEN, STATUS_IN_PROGRESS}


class SupportError(Exception):
    """Base for support-domain errors."""


class UnsupportedRole(SupportError):
    """Role has no ticket bucket (e.g. admin)."""


class TicketLimitReached(SupportError):
    def __init__(self, active: int) -> None:
        self.active = active
        super().__init__(f"{active} active tickets already open")


class TicketNotFound(SupportError):
    pass


class InvalidStatus(SupportError):
    pass


def collection_name_for(role: str) -> str:
    try:
        return SUPPORT_TICKET_COLLECTIONS[role]
    except KeyError as exc:
        raise UnsupportedRole(role) from exc


def _coll(role: str):
    return get_mongo_db()[collection_name_for(role)]


def _clean(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    doc.pop("_id", None)
    return doc


async def count_active(role: str, user_id: str) -> int:
    return await _coll(role).count_documents(
        {"user_id": user_id, "status": {"$in": list(ACTIVE_STATUSES)}}
    )


async def create_ticket(
    *,
    role: str,
    user_id: str,
    user_info: dict[str, Any],
    email: str,
    issue: str,
    description: str,
) -> dict[str, Any]:
    """Insert a new OPEN ticket after enforcing the active-ticket cap.

    Raises TicketLimitReached if the user already has MAX_ACTIVE_TICKETS in an
    active status, and UnsupportedRole for roles without a bucket."""
    active = await count_active(role, user_id)
    if active >= MAX_ACTIVE_TICKETS:
        raise TicketLimitReached(active)

    now = datetime.now(timezone.utc)
    doc = {
        "ticket_id": str(uuid.uuid4()),
        "user_id": user_id,
        "role": role,
        "user_info": user_info,
        "email": email,
        "issue": issue,
        "description": description,
        "status": STATUS_OPEN,
        "admin_notes": [],
        "created_at": now,
        "updated_at": now,
        "resolved_at": None,
        "closed_at": None,
    }
    await _coll(role).insert_one(dict(doc))
    return _clean(doc)  # type: ignore[return-value]


async def list_my_tickets(role: str, user_id: str) -> list[dict[str, Any]]:
    cursor = _coll(role).find({"user_id": user_id}).sort("created_at", -1)
    return [_clean(d) async for d in cursor]  # type: ignore[misc]


async def active_summary(role: str, user_id: str) -> dict[str, Any]:
    active = await count_active(role, user_id)
    return {
        "active_count": active,
        "max_active": MAX_ACTIVE_TICKETS,
        "can_create": active < MAX_ACTIVE_TICKETS,
    }


async def admin_list(
    role: Optional[str] = None,
    status: Optional[str] = None,
    user_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Admin view across one role bucket or all of them. Returned newest-first;
    the admin UI groups by user_id."""
    roles = [role] if role else list(SUPPORT_TICKET_COLLECTIONS.keys())
    query: dict[str, Any] = {}
    if status:
        query["status"] = status.upper()
    if user_id:
        query["user_id"] = user_id

    results: list[dict[str, Any]] = []
    for r in roles:
        if r not in SUPPORT_TICKET_COLLECTIONS:
            continue
        cursor = get_mongo_db()[SUPPORT_TICKET_COLLECTIONS[r]].find(query).sort("created_at", -1)
        results.extend([_clean(d) async for d in cursor])  # type: ignore[misc]
    results.sort(key=lambda d: d.get("created_at") or datetime.min, reverse=True)
    return results


async def admin_action(
    *,
    role: str,
    ticket_id: str,
    status: Optional[str],
    note: Optional[str],
    admin_label: str,
) -> dict[str, Any]:
    """Apply an admin action: optional status change and/or an internal note."""
    coll = _coll(role)
    existing = await coll.find_one({"ticket_id": ticket_id})
    if existing is None:
        raise TicketNotFound(ticket_id)

    now = datetime.now(timezone.utc)
    set_ops: dict[str, Any] = {"updated_at": now}
    if status is not None:
        s = status.upper()
        if s not in ALL_STATUSES:
            raise InvalidStatus(status)
        set_ops["status"] = s
        if s == STATUS_RESOLVED:
            set_ops["resolved_at"] = now
        elif s == STATUS_CLOSED:
            set_ops["closed_at"] = now

    update: dict[str, Any] = {"$set": set_ops}
    if note:
        update["$push"] = {"admin_notes": {"note": note, "by": admin_label, "at": now}}

    await coll.update_one({"ticket_id": ticket_id}, update)
    return _clean(await coll.find_one({"ticket_id": ticket_id}))  # type: ignore[return-value]
