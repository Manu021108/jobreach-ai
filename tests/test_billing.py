import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main
from app.config import settings
from app.db import session as db_session
from app.db.models import Base
from app.services import auth as auth_service
from app.services import billing as billing_service
from app.services import gmail_tokens, hr_database
from app.services import outreach as outreach_service
from conftest import CsrfTestClient
from app.services import profile_service


DATABASE_ROWS = [
    {
        "company_name": "Acme Corp",
        "email": "hr@acme.example",
        "hr_name": "Asha",
        "role": "Talent Lead",
        "verified": True,
    },
    {
        "company_name": "Globex",
        "email": "people@globex.example",
        "hr_name": "Ravi",
        "role": "Recruiter",
        "verified": True,
    },
]


def _query_records(query="", company="", role="", verified=None, limit=50, offset=0):
    items = DATABASE_ROWS
    needle = str(query or "").strip().lower()
    if needle:
        items = [item for item in items if needle in f"{item['company_name']} {item['email']} {item['role']}".lower()]
    if company:
        items = [item for item in items if company.lower() in item["company_name"].lower()]
    if role:
        items = [item for item in items if role.lower() in item["role"].lower()]
    if verified is not None:
        items = [item for item in items if item["verified"] is verified]
    start = max(0, offset)
    return {
        "rows": items[start:start + limit],
        "total": len(DATABASE_ROWS),
        "filtered_total": len(items),
        "verified_total": len(DATABASE_ROWS),
        "page_count": ((len(items) + limit - 1) // limit) if limit and items else 0,
    }


class FakeStripe:
    def __init__(self):
        self.created_sessions = []
        self.checkout = SimpleNamespace(Session=SimpleNamespace(create=self.create_session))
        self.Webhook = SimpleNamespace(construct_event=self.construct_event)

    def create_session(self, **kwargs):
        session = {
            "id": f"cs_test_{len(self.created_sessions) + 1}",
            "url": "https://checkout.stripe.test/session",
            "amount_total": 29900,
            "currency": "inr",
        }
        record = dict(session)
        record.update({key: kwargs[key] for key in ("mode", "client_reference_id", "metadata") if key in kwargs})
        self.created_sessions.append(record)
        return session

    def construct_event(self, payload, signature, secret):
        if signature != "valid":
            raise ValueError("bad signature")
        return json.loads(payload)


@pytest.fixture
def client_factory(monkeypatch, tmp_path):
    database = tmp_path / "billing.db"
    engine = create_engine(f"sqlite:///{database}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    modules = (
        db_session, auth_service, gmail_tokens, outreach_service, profile_service,
        billing_service, main,
    )
    for module in modules:
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(hr_database, "total_count", lambda: len(DATABASE_ROWS))
    monkeypatch.setattr(hr_database, "verified_count", lambda: len(DATABASE_ROWS))
    monkeypatch.setattr(hr_database, "preview", lambda limit=3: [
        {"company_name": item["company_name"], "role": item["role"], "verified": item["verified"]}
        for item in DATABASE_ROWS[:limit]
    ])
    monkeypatch.setattr(hr_database, "query_records", _query_records)
    monkeypatch.setattr(hr_database, "import_records", lambda limit=None, **kwargs: DATABASE_ROWS[:limit] if limit else DATABASE_ROWS)
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test")
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_test")
    monkeypatch.setattr(settings, "stripe_price_id", "")
    monkeypatch.setattr(settings, "stripe_unlock_amount", 29900)
    monkeypatch.setattr(settings, "stripe_unlock_currency", "inr")
    return lambda: (CsrfTestClient(main.app), FakeStripe())


def _signup(client, email="student@billing.example"):
    result = client.post("/api/auth/register", json={
        "name": "Billing Student",
        "email": email,
        "password": "studentpass1",
    }).json()
    assert client.post("/api/auth/verify-email", json={
        "token": result["dev_verification_token"],
    }).status_code == 200
    login = client.post("/api/auth/login", json={
        "email": email,
        "password": "studentpass1",
    })
    assert login.status_code == 200
    return login.json()


def _webhook(event_id, event_type, session_object):
    return json.dumps({
        "id": event_id,
        "type": event_type,
        "data": {"object": session_object},
    }).encode()


def _send_webhook(client, event):
    return client.post("/api/billing/webhook", content=event, headers={"stripe-signature": "valid"})


def test_free_unlock_grants_database_access(client_factory, monkeypatch):
    client, _ = client_factory()
    monkeypatch.setattr(settings, "allow_free_unlock", True)
    _signup(client, "free@billing.example")

    entitlement = client.get("/api/billing/entitlement").json()
    assert entitlement["free_unlock_enabled"] is True
    assert entitlement["unlocked"] is False
    assert client.get("/api/hr-database").json()["unlocked"] is False

    response = client.post("/api/billing/free-unlock")
    assert response.status_code == 200
    assert response.json()["unlocked"] is True
    assert response.json()["free"] is True
    assert response.json()["imported"] == 2

    unlocked = client.get("/api/hr-database").json()
    assert unlocked["unlocked"] is True
    assert unlocked["rows"] == DATABASE_ROWS
    assert len(client.get("/api/contacts").json()) == 2
    assert client.post("/api/billing/free-unlock").json()["imported"] == 0


def test_free_unlock_respects_disabled_setting(client_factory, monkeypatch):
    client, _ = client_factory()
    monkeypatch.setattr(settings, "allow_free_unlock", False)
    _signup(client, "free-disabled@billing.example")

    assert client.get("/api/billing/entitlement").json()["free_unlock_enabled"] is False
    assert client.post("/api/billing/free-unlock").status_code == 403
    assert client.get("/api/hr-database").json()["unlocked"] is False


def test_checkout_webhook_and_entitlement_gate_database(client_factory, monkeypatch):
    client, stripe = client_factory()
    monkeypatch.setattr(billing_service, "_client", lambda: stripe)
    user = _signup(client)

    settings_response = client.get("/api/settings").json()
    assert settings_response["hr_database_unlocked"] is False
    assert settings_response["hr_database_count"] == 2
    assert settings_response["hr_database_verified_count"] == 2

    locked = client.get("/api/hr-database").json()
    assert locked["unlocked"] is False
    assert locked["total"] == 2
    assert locked["filtered_total"] == 0
    assert locked["verified_total"] == 2
    assert locked["rows"] == []
    assert locked["preview"] == [
        {"company_name": "Acme Corp", "role": "Talent Lead", "verified": True},
        {"company_name": "Globex", "role": "Recruiter", "verified": True},
    ]
    assert client.post("/api/hr-database/import", json={"limit": 10}).status_code == 402

    checkout = client.post("/api/billing/checkout")
    assert checkout.status_code == 200
    session_id = checkout.json()["session_id"]
    assert checkout.json()["url"] == "https://checkout.stripe.test/session"
    assert stripe.created_sessions[0]["metadata"]["user_id"] == str(user["id"])

    invalid = client.post("/api/billing/webhook", content=b"{}", headers={"stripe-signature": "bad"})
    assert invalid.status_code == 400

    paid_event = _webhook("evt_paid", "checkout.session.completed", {
        "id": session_id,
        "client_reference_id": str(user["id"]),
        "metadata": {"user_id": str(user["id"]), "purpose": billing_service.HR_DATABASE},
        "amount_total": 29900,
        "currency": "inr",
        "payment_status": "paid",
        "payment_intent": "pi_test_1",
    })
    assert _send_webhook(client, paid_event).json()["processed"] is True
    duplicate = _send_webhook(client, paid_event)
    assert duplicate.json()["duplicate"] is True

    unlocked = client.get("/api/hr-database").json()
    assert unlocked["unlocked"] is True
    assert unlocked["rows"] == DATABASE_ROWS
    assert unlocked["filtered_total"] == 2
    assert unlocked["verified_total"] == 2
    assert unlocked["page_count"] == 1

    second_page = client.get("/api/hr-database?page=2&page_size=1").json()
    assert second_page["rows"] == [DATABASE_ROWS[1]]
    assert second_page["page_count"] == 2

    filtered = client.get("/api/hr-database?company=globex").json()
    assert filtered["filtered_total"] == 1
    assert filtered["rows"] == [DATABASE_ROWS[1]]
    assert client.post("/api/billing/checkout").status_code == 409

    imported = client.post("/api/hr-database/import", json={"company": "globex", "limit": 10})
    assert imported.status_code == 200
    assert imported.json()["added"] == 2
    assert len(client.get("/api/contacts").json()) == 2


def test_refund_revokes_entitlement(client_factory, monkeypatch):
    client, stripe = client_factory()
    monkeypatch.setattr(billing_service, "_client", lambda: stripe)
    user = _signup(client, "refund@billing.example")
    session_id = client.post("/api/billing/checkout").json()["session_id"]

    paid_event = _webhook("evt_refund_flow", "checkout.session.completed", {
        "id": session_id,
        "client_reference_id": str(user["id"]),
        "metadata": {"user_id": str(user["id"])},
        "amount_total": 29900,
        "currency": "inr",
        "payment_status": "paid",
        "payment_intent": "pi_refund_test",
    })
    assert _send_webhook(client, paid_event).status_code == 200
    assert client.get("/api/billing/entitlement").json()["unlocked"] is True

    refund_event = _webhook("evt_refunded", "charge.refunded", {
        "id": "ch_test_1",
        "payment_intent": "pi_refund_test",
        "refunded": True,
    })
    assert _send_webhook(client, refund_event).status_code == 200
    assert client.get("/api/billing/entitlement").json()["unlocked"] is False
    assert client.post("/api/hr-database/import", json={"limit": 10}).status_code == 402


def test_checkout_returns_503_when_payments_are_not_configured(client_factory, monkeypatch):
    client, _ = client_factory()
    def unavailable():
        raise billing_service.BillingError("Payments are not configured.")

    monkeypatch.setattr(billing_service, "_client", unavailable)
    _signup(client, "unconfigured@billing.example")
    response = client.post("/api/billing/checkout")
    assert response.status_code == 503
    assert response.json()["detail"] == "Payments are not configured."
