"""Support-ticket router.

User side (`/support`) — any authenticated founder / investor / vibe-coder can
raise tickets (max 3 active at a time) and view their own. Admin side
(`/admin/support`) — view tickets user-wise and act on them.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_admin, get_current_user
from app.lib.crypto import decrypt_pii
from app.models import User
from app.schemas import SupportTicketAdminAction, SupportTicketCreate
from app.services import support

router = APIRouter(prefix="/support", tags=["support"])
admin_router = APIRouter(prefix="/admin/support", tags=["admin", "support"])


def _role_str(user: User) -> str:
    return user.role.value.lower()


async def _user_info(session: AsyncSession, user: User) -> dict:
    """Snapshot of who raised the ticket — stored alongside it for the admin."""
    account_email = await decrypt_pii(session, user.email_encrypted)
    full_name = await decrypt_pii(session, getattr(user, "full_name_encrypted", None))
    return {
        "user_id": str(user.id),
        "username": user.username,
        "account_email": account_email,
        "full_name": full_name,
        "role": _role_str(user),
    }


# ---- user endpoints -----------------------------------------------------

@router.get("/tickets/limit")
async def my_ticket_limit(
    user: User = Depends(get_current_user),
) -> dict:
    """Active-ticket usage so the UI can disable the form at the cap."""
    try:
        return await support.active_summary(_role_str(user), str(user.id))
    except support.UnsupportedRole:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support tickets are not available for this account type.",
        )


@router.get("/tickets")
async def list_my_tickets(
    user: User = Depends(get_current_user),
) -> list[dict]:
    try:
        return await support.list_my_tickets(_role_str(user), str(user.id))
    except support.UnsupportedRole:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support tickets are not available for this account type.",
        )


@router.post("/tickets", status_code=status.HTTP_201_CREATED)
async def create_ticket(
    req: SupportTicketCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    role = _role_str(user)
    try:
        info = await _user_info(session, user)
        return await support.create_ticket(
            role=role,
            user_id=str(user.id),
            user_info=info,
            email=req.email,
            issue=req.issue,
            description=req.description,
        )
    except support.UnsupportedRole:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Support tickets are not available for this account type.",
        )
    except support.TicketLimitReached as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"You already have {exc.active} active support tickets "
                f"(max {support.MAX_ACTIVE_TICKETS}). Resolve or wait for an "
                "existing ticket to close before raising a new one."
            ),
        )


# ---- admin endpoints ----------------------------------------------------

@admin_router.get("/tickets")
async def admin_list_tickets(
    role: str | None = Query(None, description="founder | investor | vibe_coder"),
    status_filter: str | None = Query(None, alias="status"),
    user_id: str | None = Query(None),
    _admin: User = Depends(get_current_admin),
) -> dict:
    tickets = await support.admin_list(role=role, status=status_filter, user_id=user_id)
    return {"results": tickets, "count": len(tickets)}


@admin_router.patch("/tickets/{role}/{ticket_id}")
async def admin_update_ticket(
    role: str,
    ticket_id: str,
    req: SupportTicketAdminAction,
    admin: User = Depends(get_current_admin),
) -> dict:
    if req.status is None and req.note is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide a status and/or a note.",
        )
    label = admin.username or str(admin.id)
    try:
        return await support.admin_action(
            role=role,
            ticket_id=ticket_id,
            status=req.status,
            note=req.note,
            admin_label=label,
        )
    except support.UnsupportedRole:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown ticket bucket")
    except support.TicketNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    except support.InvalidStatus:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid status. Allowed: {', '.join(sorted(support.ALL_STATUSES))}",
        )
