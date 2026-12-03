"""APCOM lead alerts (app/services/lead_alerts.py): .env switches, email content,
push audience, and the hook in record_lead_capture."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.config import settings
from app.models.customer import Customer
from app.models.lead_capture import LeadCaptureConfig
from app.services import lead_alerts
from app.services.conversation_token import VERIFIED_SCOPE
from app.services.lead_capture import record_lead_capture


@pytest.fixture
def alerts_on(monkeypatch):
    monkeypatch.setattr(settings, "LEAD_NOTIFY_ENABLED", True)
    monkeypatch.setattr(settings, "LEAD_NOTIFY_EMAILS", "sales@apcom.test, boss@apcom.test")
    monkeypatch.setattr(settings, "LEAD_NOTIFY_PUSH", True)
    monkeypatch.setattr(settings, "LEAD_NOTIFY_QUALIFIED_ONLY", False)
    monkeypatch.setattr(settings, "FRONTEND_URL", "https://chat.apcom.test/")


def _lead(**overrides):
    base = dict(
        id=uuid4(), organization_id=uuid4(), session_id=uuid4(),
        field_values={"name": "Jane Doe", "email": "jane@acme.test", "company": "Acme",
                      "phone": "+64211234567", "service_interest": "SEO and content"},
        summary="Wants a tailored SEO quote within 1 to 3 months.",
        consent=True, qualified=True,
        created_at=datetime(2026, 12, 3, 7, 46, tzinfo=timezone.utc),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


# --- switches ---------------------------------------------------------------

def test_off_by_default_keeps_upstream_behaviour(monkeypatch):
    monkeypatch.setattr(settings, "LEAD_NOTIFY_ENABLED", False)
    started = []
    monkeypatch.setattr(lead_alerts.threading, "Thread", lambda **kw: started.append(kw))
    assert lead_alerts.schedule_lead_alert(_lead()) is False
    assert started == []


def test_enabled_starts_a_background_alert(alerts_on, monkeypatch):
    started = []

    class FakeThread:
        def __init__(self, **kw):
            started.append(kw)

        def start(self):
            started.append("started")

    monkeypatch.setattr(lead_alerts.threading, "Thread", FakeThread)
    lead = _lead()
    assert lead_alerts.schedule_lead_alert(lead) is True
    assert started[0]["target"] is lead_alerts.send_lead_alert
    assert started[0]["args"] == (lead.id,)
    assert started[0]["daemon"] is True
    assert started[1] == "started"


def test_qualified_only_skips_unqualified_leads(alerts_on, monkeypatch):
    monkeypatch.setattr(settings, "LEAD_NOTIFY_QUALIFIED_ONLY", True)
    assert lead_alerts._wants_alert(_lead(qualified=False)) is False
    assert lead_alerts._wants_alert(_lead(qualified=True)) is True


def test_recipients_are_parsed_and_deduplicated(monkeypatch):
    monkeypatch.setattr(settings, "LEAD_NOTIFY_EMAILS", " a@x.test; B@x.test,b@x.test,,not-an-email ")
    assert lead_alerts.lead_alert_recipients() == ["a@x.test", "B@x.test"]
    monkeypatch.setattr(settings, "LEAD_NOTIFY_EMAILS", "")
    assert lead_alerts.lead_alert_recipients() == []


# --- email ------------------------------------------------------------------

def test_email_carries_the_lead_and_a_link(alerts_on):
    lead = _lead()
    msg = lead_alerts.build_lead_email(lead, "support@apcom.test", ["sales@apcom.test"])
    body = msg.get_content()
    assert msg["Subject"] == "New lead from APCOM Chat: Jane Doe (Acme)"
    assert msg["From"] == "support@apcom.test"
    assert msg["To"] == "sales@apcom.test"
    assert msg["Reply-To"] == "jane@acme.test"
    for text in ("Name: Jane Doe", "Email: jane@acme.test", "Phone: +64211234567",
                 "Company: Acme", "Service interest: SEO and content",
                 "Wants a tailored SEO quote", "Consent to contact: yes",
                 "Captured: 2026-12-03 07:46 UTC",
                 f"https://chat.apcom.test/conversations?session={lead.session_id}"):
        assert text in body


def test_email_refuses_header_injection_in_reply_to(alerts_on):
    lead = _lead(field_values={"name": "X", "email": "x@a.test\r\nBcc: evil@b.test"})
    msg = lead_alerts.build_lead_email(lead, "support@apcom.test", ["sales@apcom.test"])
    assert msg["Reply-To"] is None
    assert msg["Bcc"] is None


def test_line_breaks_in_a_name_cannot_break_the_subject(alerts_on):
    lead = _lead(field_values={"name": "Jane\r\nBcc: evil@b.test", "company": "Ac\nme", "email": "jane@acme.test"})
    msg = lead_alerts.build_lead_email(lead, "support@apcom.test", ["sales@apcom.test"])
    assert msg["Subject"] == "New lead from APCOM Chat: Jane Bcc: evil@b.test (Ac me)"
    assert msg["Bcc"] is None
    assert msg.as_string()  # serialises without raising


def test_email_goes_through_the_org_smtp(alerts_on, monkeypatch):
    sent = {}
    monkeypatch.setattr("app.services.ticket_email.resolve_org_smtp",
                        lambda db, org: {"from_email": "support@apcom.test"})
    monkeypatch.setattr("app.services.ticket_email.send_smtp",
                        lambda cfg, message, to_addrs=None: sent.update(cfg=cfg, msg=message, to=to_addrs))
    assert lead_alerts._send_email(object(), _lead()) is True
    assert sent["to"] == ["sales@apcom.test", "boss@apcom.test"]
    assert sent["msg"]["From"] == "support@apcom.test"


def test_no_recipients_means_no_email(alerts_on, monkeypatch):
    monkeypatch.setattr(settings, "LEAD_NOTIFY_EMAILS", "")
    monkeypatch.setattr("app.services.ticket_email.send_smtp",
                        lambda *a, **k: pytest.fail("must not send"))
    assert lead_alerts._send_email(object(), _lead()) is False


# --- push -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_push_goes_to_staff_who_see_unassigned_chats(alerts_on, monkeypatch):
    asked, pushed = {}, []

    class FakeRepo:
        def __init__(self, db):
            pass

        def get_users_with_any_permission(self, org_id, perms):
            asked.update(org=org_id, perms=tuple(perms))
            return [SimpleNamespace(id="u1"), SimpleNamespace(id="u2")]

    async def fake_notify(db, user_id, type_, title, message, metadata=None):
        pushed.append((user_id, title, message, metadata))

    monkeypatch.setattr("app.repositories.user.UserRepository", FakeRepo)
    monkeypatch.setattr("app.services.notifications.notify_user", fake_notify)
    lead = _lead()
    assert await lead_alerts._send_push(object(), lead) == 2
    assert asked["perms"] == lead_alerts.LEAD_ALERT_VIEWERS
    assert [p[0] for p in pushed] == ["u1", "u2"]
    assert pushed[0][1] == "New lead: Jane Doe (Acme)"
    assert pushed[0][3]["session_id"] == str(lead.session_id)
    assert pushed[0][3]["event"] == "lead_captured"


# --- hook in record_lead_capture --------------------------------------------

def test_recording_a_lead_schedules_the_alert(db, test_agent, test_organization_id, monkeypatch):
    cfg = LeadCaptureConfig(
        agent_id=test_agent.id, enabled=True, require_consent=True,
        fields=[{"key": "email", "standard": True, "enabled": True, "required": True}],
    )
    db.add(cfg)
    customer = Customer(email=f"{uuid4().hex}@noemail.com", organization_id=test_organization_id)
    db.add(customer)
    db.commit()
    scheduled = []
    monkeypatch.setattr(lead_alerts, "schedule_lead_alert", lambda resp: scheduled.append(resp) or True)
    resp = record_lead_capture(
        db, cfg, organization_id=test_organization_id, agent_id=test_agent.id,
        customer_id=customer.id, session_id=None, lead_data={"email": "jane@acme.test"},
        summary="Wants a demo", consent=True, scope=VERIFIED_SCOPE,
    )
    assert resp is not None
    assert scheduled == [resp]


def test_alert_failure_never_breaks_recording(db, test_agent, test_organization_id, monkeypatch):
    cfg = LeadCaptureConfig(
        agent_id=test_agent.id, enabled=True, require_consent=False,
        fields=[{"key": "email", "standard": True, "enabled": True, "required": True}],
    )
    db.add(cfg)
    customer = Customer(email=f"{uuid4().hex}@noemail.com", organization_id=test_organization_id)
    db.add(customer)
    db.commit()

    def boom(resp):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(lead_alerts, "schedule_lead_alert", boom)
    resp = record_lead_capture(
        db, cfg, organization_id=test_organization_id, agent_id=test_agent.id,
        customer_id=customer.id, session_id=None, lead_data={"email": "bob@acme.test"},
        summary=None, consent=False, scope=VERIFIED_SCOPE,
    )
    assert resp is not None
    assert resp.field_values["email"] == "bob@acme.test"
