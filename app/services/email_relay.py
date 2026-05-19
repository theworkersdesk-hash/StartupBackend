"""Email-relay stub for V5 investor "Interested" clicks (UND-097).

Real implementation (SES/Resend) is on hold pending vendor selection. This stub
records the would-be email payload so the rest of the V5 flow is testable and
the relay can be swapped in by replacing `_dispatch` only.

Contract:
- send_interest_email() returns a synthetic `email_provider_id` and timestamps;
  in production this becomes the SES/Resend message-id and a real delivery
  webhook updates `email_delivered_at`.
- The investor's email is set as the `Reply-To` header — the founder reveals
  their own email by replying.
"""
from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Where the stub mirrors outbound emails. Replace with SES/Resend client.
_OUTBOX_DIR = Path(os.environ.get("EMAIL_RELAY_OUTBOX", "/tmp/undiscovered-outbox"))


@dataclass
class EmailDispatchResult:
    provider_id: str
    dispatched_at: datetime
    delivered_at: Optional[datetime]


def _render_subject(investor_name: str, startup_name: str) -> str:
    return f"[Undiscovered] {investor_name} is interested in {startup_name}"


def _render_body(
    *,
    investor_name: str,
    investor_firm: Optional[str],
    investor_linkedin: str,
    investor_message: str,
    startup_name: str,
    profile_url: str,
    settings_url: str,
    acceptance_rate: Optional[float],
) -> str:
    accept_pct = f"{(acceptance_rate * 100):.0f}%" if acceptance_rate is not None else "—"
    firm = investor_firm or "Independent"
    return (
        f"Hi,\n\n"
        f"{investor_name} from {firm} has expressed interest in your "
        f"startup {startup_name} on Undiscovered.\n\n"
        f"Their message:\n"
        f"---\n{investor_message}\n---\n\n"
        f"About {investor_name}:\n"
        f"  - LinkedIn: {investor_linkedin}\n"
        f"  - Firm: {firm}\n"
        f"  - Founder Response Rate on Undiscovered: {accept_pct}\n\n"
        f"You can reply directly to this email to start a conversation.\n"
        f"{investor_name} will see your reply at their inbox.\n\n"
        f"If this message is unwanted or spammy, mark it as spam — our team\n"
        f"reviews flagged investors and may remove them from the platform.\n\n"
        f"— Undiscovered\n"
        f"View {startup_name}'s public profile: {profile_url}\n"
        f"Manage notifications: {settings_url}\n"
    )


async def _dispatch(
    *,
    to_email: str,
    reply_to: str,
    subject: str,
    body: str,
    headers: dict[str, str],
) -> EmailDispatchResult:
    """Stub: writes the email to disk + logs. Replace with real SES/Resend call."""
    provider_id = f"stub-{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)
    try:
        _OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        path = _OUTBOX_DIR / f"{now.strftime('%Y%m%dT%H%M%S')}-{provider_id}.eml"
        rendered = (
            f"From: notifications@undiscovered.in\n"
            f"To: {to_email}\n"
            f"Reply-To: {reply_to}\n"
            f"Subject: {subject}\n"
            + "".join(f"{k}: {v}\n" for k, v in headers.items())
            + "\n"
            + body
        )
        path.write_text(rendered, encoding="utf-8")
    except OSError as exc:  # pragma: no cover - filesystem-dependent
        logger.warning("email outbox write failed: %s", exc)

    logger.info(
        "stub email dispatched provider_id=%s to=%s reply_to=%s subject=%r",
        provider_id, to_email, reply_to, subject,
    )
    # Stub treats every send as delivered immediately.
    return EmailDispatchResult(provider_id=provider_id, dispatched_at=now, delivered_at=now)


async def send_interest_email(
    *,
    founder_email: str,
    investor_email: str,
    investor_name: str,
    investor_firm: Optional[str],
    investor_linkedin: str,
    investor_message: str,
    startup_name: str,
    startup_slug: str,
    connection_request_id: uuid.UUID,
    founder_response_rate: Optional[float] = None,
    base_url: str = "https://undiscovered.in",
) -> EmailDispatchResult:
    subject = _render_subject(investor_name, startup_name)
    body = _render_body(
        investor_name=investor_name,
        investor_firm=investor_firm,
        investor_linkedin=investor_linkedin,
        investor_message=investor_message,
        startup_name=startup_name,
        profile_url=f"{base_url}/startup/{startup_slug}",
        settings_url=f"{base_url}/founder/settings",
        acceptance_rate=founder_response_rate,
    )
    headers = {
        "List-Unsubscribe": f"<mailto:unsub+{connection_request_id}@undiscovered.in>",
        "X-Connection-Request-ID": str(connection_request_id),
    }
    return await _dispatch(
        to_email=founder_email,
        reply_to=investor_email,
        subject=subject,
        body=body,
        headers=headers,
    )
