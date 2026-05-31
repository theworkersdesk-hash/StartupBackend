"""Email relay.

Two delivery paths controlled by ``settings.SMTP_ENABLED``:

- **SMTP** — async send via ``aiosmtplib``. Used in staging/prod once SMTP
  creds are wired (Postmark/SendGrid/Mailgun all expose plain SMTP).
- **Outbox stub** — fallback for dev. Mirrors the rendered RFC-822 message to
  ``/tmp/undiscovered-outbox/`` so reviewers can read what would have been
  sent without standing up a mail server.

Contract:
- ``send_interest_email`` / ``send_password_reset_email`` / ``send_email_otp``
  return an ``EmailDispatchResult`` with a synthetic ``provider_id`` plus
  ``dispatched_at``. The interest email also sets ``Reply-To: {investor}``
  so the founder reveals their address only by replying.
"""
from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from typing import Optional

from app.config import settings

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


def _build_message(
    *,
    to_email: str,
    reply_to: str,
    subject: str,
    body: str,
    headers: dict[str, str],
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((settings.SMTP_FROM_NAME, settings.SMTP_FROM))
    msg["To"] = to_email
    msg["Reply-To"] = reply_to
    msg["Subject"] = subject
    for k, v in headers.items():
        msg[k] = v
    msg.set_content(body)
    return msg


def _write_to_outbox(now: datetime, provider_id: str, msg: EmailMessage) -> None:
    try:
        _OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        path = _OUTBOX_DIR / f"{now.strftime('%Y%m%dT%H%M%S')}-{provider_id}.eml"
        path.write_bytes(bytes(msg))
    except OSError as exc:  # pragma: no cover - filesystem-dependent
        logger.warning("email outbox write failed: %s", exc)


async def _send_via_smtp(msg: EmailMessage) -> None:
    """Send the message via aiosmtplib using config from `settings`. Raises
    SMTPException on failure — the caller decides whether to swallow or
    surface that to the user."""
    import aiosmtplib  # local import: dev environments without SMTP don't need the dep loaded eagerly

    kwargs: dict = {
        "hostname": settings.SMTP_HOST,
        "port": settings.SMTP_PORT,
        "use_tls": settings.SMTP_USE_TLS,
        "start_tls": settings.SMTP_STARTTLS and not settings.SMTP_USE_TLS,
    }
    if settings.SMTP_USERNAME:
        kwargs["username"] = settings.SMTP_USERNAME
        kwargs["password"] = settings.SMTP_PASSWORD
    await aiosmtplib.send(msg, **kwargs)


async def _dispatch(
    *,
    to_email: str,
    reply_to: str,
    subject: str,
    body: str,
    headers: dict[str, str],
) -> EmailDispatchResult:
    """Dispatches via SMTP when ``settings.SMTP_ENABLED`` is on; falls back to
    the outbox stub in dev. SMTP failures are logged and degrade to the stub
    so a single misconfigured environment never silently drops a critical
    email like password-reset or OTP — the rendered .eml is recoverable from
    the outbox."""
    provider_id = f"smtp-{uuid.uuid4().hex}" if settings.SMTP_ENABLED else f"stub-{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)
    msg = _build_message(
        to_email=to_email,
        reply_to=reply_to,
        subject=subject,
        body=body,
        headers=headers,
    )

    delivered_at: Optional[datetime] = None
    if settings.SMTP_ENABLED:
        try:
            await _send_via_smtp(msg)
            delivered_at = now
            logger.info(
                "smtp email dispatched provider_id=%s to=%s subject=%r",
                provider_id, to_email, subject,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "smtp send failed provider_id=%s to=%s — falling back to outbox: %s",
                provider_id, to_email, exc,
            )
            _write_to_outbox(now, provider_id, msg)
    else:
        _write_to_outbox(now, provider_id, msg)
        delivered_at = now  # stub treats every send as delivered
        logger.info(
            "stub email dispatched provider_id=%s to=%s reply_to=%s subject=%r",
            provider_id, to_email, reply_to, subject,
        )

    return EmailDispatchResult(provider_id=provider_id, dispatched_at=now, delivered_at=delivered_at)


async def send_email_otp(
    *,
    to_email: str,
    otp_code: str,
    expires_in_minutes: int,
) -> EmailDispatchResult:
    """Send a 6-digit email OTP. The raw code is delivered to the user's inbox
    and is never persisted server-side (only ``sha256(code)`` is)."""
    subject = f"[Undiscovered] Your verification code: {otp_code}"
    body = (
        "Hi,\n\n"
        f"Your Undiscovered email verification code is:\n\n"
        f"    {otp_code}\n\n"
        f"It expires in {expires_in_minutes} minutes. If you did not request "
        "this code, you can ignore this email.\n\n"
        "— Undiscovered\n"
    )
    headers = {"X-Email-Type": "email-otp"}
    logger.info("email-otp queued to=%s", to_email)
    return await _dispatch(
        to_email=to_email,
        reply_to="noreply@undiscovered.in",
        subject=subject,
        body=body,
        headers=headers,
    )


async def send_password_reset_email(
    *,
    to_email: str,
    reset_url: str,
    expires_in_minutes: int,
) -> EmailDispatchResult:
    """Send a password-reset email. Stub: writes to the outbox dir, logs the
    full URL so dev can grab the token without checking mail. Replace
    ``_dispatch`` with the real provider when picked."""
    subject = "[Undiscovered] Password reset link"
    body = (
        "Hi,\n\n"
        "Someone (hopefully you) requested a password reset for your "
        "Undiscovered account. Click the link below to set a new password. "
        f"The link expires in {expires_in_minutes} minutes and can be used only once.\n\n"
        f"{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email — "
        "your password will stay unchanged.\n\n"
        "— Undiscovered\n"
    )
    headers = {"X-Email-Type": "password-reset"}
    logger.info("password-reset email queued to=%s reset_url=%s", to_email, reset_url)
    return await _dispatch(
        to_email=to_email,
        reply_to="noreply@undiscovered.in",
        subject=subject,
        body=body,
        headers=headers,
    )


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
