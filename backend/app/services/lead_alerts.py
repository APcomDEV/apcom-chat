"""
APCOM addition: tell the team the moment a lead is captured.

Upstream records a lead and (optionally) queues a CRM push; its Slack and
assignment routing are still stored-only. This sends, per install settings
in backend/.env:

  LEAD_NOTIFY_ENABLED=true          master switch (off by default: upstream behaviour)
  LEAD_NOTIFY_EMAILS=a@x.com,b@y.com  who gets the email (none = no email)
  LEAD_NOTIFY_PUSH=true             in-app + push to staff who can see unassigned chats
  LEAD_NOTIFY_QUALIFIED_ONLY=false  only leads the AI marked qualified

The email goes out the way ticket emails do: through the org's connected email
inbox, else the platform SMTP settings. Everything runs after the lead is
committed, in a background thread with its own DB session, and never raises:
an alert must not slow or break the conversation it reports on.
"""

import asyncio
import threading
from email.message import EmailMessage
from email.utils import make_msgid
from typing import List, Optional

from app.core.config import settings
from app.core.logger import get_logger

logger = get_logger(__name__)

# Same audience as upstream's "New chat" push, imported so the two can't drift
from app.services.chat_notifications import UNASSIGNED_CHAT_VIEWERS as LEAD_ALERT_VIEWERS  # noqa: E402

_FIELD_LABELS = {
    "name": "Name",
    "email": "Email",
    "phone": "Phone",
    "company": "Company",
}


def lead_alert_recipients() -> List[str]:
    """LEAD_NOTIFY_EMAILS as a clean list (comma/semicolon separated, blanks dropped)."""
    raw = (settings.LEAD_NOTIFY_EMAILS or "").replace(";", ",")
    seen, out = set(), []
    for part in raw.split(","):
        address = part.strip()
        if address and "@" in address and address.lower() not in seen:
            seen.add(address.lower())
            out.append(address)
    return out


def _wants_alert(response) -> bool:
    if not settings.LEAD_NOTIFY_ENABLED or response is None:
        return False
    if settings.LEAD_NOTIFY_QUALIFIED_ONLY and not getattr(response, "qualified", False):
        return False
    return True


def conversation_link(session_id) -> Optional[str]:
    """The dashboard URL that opens this conversation (same as a push click)."""
    if not session_id:
        return None
    return f"{settings.FRONTEND_URL.rstrip('/')}/conversations?session={session_id}"


def _one_line(value) -> str:
    """Visitor/AI-provided text on one line: an embedded CR/LF would make
    EmailMessage refuse the Subject header (and drop the whole email)."""
    return " ".join(str(value or "").split())


def _display_name(fields: dict) -> str:
    name = _one_line(fields.get("name"))
    company = _one_line(fields.get("company"))
    if name and company:
        return f"{name} ({company})"
    return name or company or _one_line(fields.get("email")) or "a visitor"


def build_lead_email(response, from_email: str, recipients: List[str]) -> EmailMessage:
    """Plain-text alert: who, how to reach them, what they want, where the chat is."""
    fields = dict(getattr(response, "field_values", None) or {})
    lines = ["A new lead was captured by APCOM Chat.", ""]
    for key, label in _FIELD_LABELS.items():
        value = fields.get(key)
        if value:
            lines.append(f"{label}: {value}")
    extra = {k: v for k, v in fields.items() if k not in _FIELD_LABELS and v not in (None, "")}
    for key, value in sorted(extra.items()):
        lines.append(f"{key.replace('_', ' ').capitalize()}: {value}")
    summary = (getattr(response, "summary", None) or "").strip()
    if summary:
        lines += ["", "Summary:", summary]
    lines += [
        "",
        f"Consent to contact: {'yes' if getattr(response, 'consent', False) else 'no'}",
        f"Qualified: {'yes' if getattr(response, 'qualified', False) else 'no'}",
    ]
    created = getattr(response, "created_at", None)
    if created is not None:
        lines.append(f"Captured: {created.strftime('%Y-%m-%d %H:%M UTC')}")
    link = conversation_link(getattr(response, "session_id", None))
    if link:
        lines += ["", f"Open the conversation: {link}"]

    message = EmailMessage()
    message["From"] = from_email
    message["To"] = ", ".join(recipients)
    message["Subject"] = f"New lead from APCOM Chat: {_display_name(fields)}"
    reply_to = (fields.get("email") or "").strip()
    if reply_to and "@" in reply_to and "\n" not in reply_to and "\r" not in reply_to:
        message["Reply-To"] = reply_to
    message["Message-ID"] = make_msgid()
    message.set_content("\n".join(lines) + "\n")
    return message


def _send_email(db, response) -> bool:
    recipients = lead_alert_recipients()
    if not recipients:
        return False
    from app.services.ticket_email import resolve_org_smtp, send_smtp
    cfg = resolve_org_smtp(db, response.organization_id)
    message = build_lead_email(response, cfg["from_email"], recipients)
    send_smtp(cfg, message, to_addrs=recipients)
    return True


async def _send_push(db, response) -> int:
    from app.models.notification import NotificationType
    from app.repositories.user import UserRepository
    from app.services.notifications import notify_user

    users = UserRepository(db).get_users_with_any_permission(
        response.organization_id, LEAD_ALERT_VIEWERS
    )
    fields = dict(response.field_values or {})
    title = f"New lead: {_display_name(fields)}"
    summary = (response.summary or "").strip()
    message = summary[:180] if summary else "A visitor left their details in the chat."
    metadata = {"event": "lead_captured", "lead_id": str(response.id)}
    if response.session_id:
        metadata["session_id"] = str(response.session_id)
    for user in users:
        await notify_user(db, user.id, NotificationType.CHAT, title, message, metadata)
    return len(users)


def send_lead_alert(response_id) -> None:
    """Load the lead in a fresh session and send the email and push. Never raises."""
    from app.database import SessionLocal
    from app.models.lead_capture import LeadCaptureResponse

    db = SessionLocal()
    try:
        response = db.get(LeadCaptureResponse, response_id)
        if not _wants_alert(response):
            return
        try:
            if _send_email(db, response):
                logger.info(f"Lead alert emailed for lead {response.id}")
        except Exception as e:
            logger.error(f"Lead alert email failed for lead {response_id}: {e}")
        if settings.LEAD_NOTIFY_PUSH:
            try:
                count = asyncio.run(_send_push(db, response))
                logger.info(f"Lead alert pushed to {count} user(s) for lead {response.id}")
            except Exception as e:
                logger.error(f"Lead alert push failed for lead {response_id}: {e}")
    except Exception as e:
        logger.error(f"Lead alert failed for lead {response_id}: {e}")
    finally:
        db.close()


def schedule_lead_alert(response) -> bool:
    """Called after a lead is committed. Returns whether an alert was started."""
    try:
        if not _wants_alert(response):
            return False
        threading.Thread(
            target=send_lead_alert, args=(response.id,), name="lead-alert", daemon=True
        ).start()
        return True
    except Exception as e:
        logger.error(f"Could not start lead alert: {e}")
        return False
