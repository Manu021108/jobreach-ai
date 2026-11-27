import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main
from app.db import session as db_session
from app.db.models import Base
from app.services import auth as auth_service
from app.services import billing as billing_service
from app.services import hr_database
from app.services import outreach as outreach_service
from app.services import profile_service


class CsrfTestClient(TestClient):
    """TestClient that automatically injects CSRF tokens from cookies into headers."""

    def _inject_csrf(self, headers):
        headers = dict(headers or {})
        cookies = dict(self.cookies)
        csrf_token = cookies.get("jr_csrf")
        if csrf_token:
            headers["X-CSRF-Token"] = csrf_token
        return headers

    def request(self, method, url, **kwargs):
        headers = self._inject_csrf(kwargs.get("headers", {}))
        kwargs["headers"] = headers
        return super().request(method, url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def put(self, url, **kwargs):
        return self.request("PUT", url, **kwargs)

    def delete(self, url, **kwargs):
        return self.request("DELETE", url, **kwargs)


@pytest.fixture
def client(monkeypatch):
    database = Path(tempfile.mkdtemp(prefix="jr-test-")) / "test.db"
    engine = create_engine(f"sqlite:///{database}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    monkeypatch.setattr(auth_service, "SessionLocal", factory)
    monkeypatch.setattr(outreach_service, "SessionLocal", factory)
    monkeypatch.setattr(profile_service, "SessionLocal", factory)
    monkeypatch.setattr(billing_service, "SessionLocal", factory)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(hr_database, "total_count", lambda: 0)
    monkeypatch.setattr(hr_database, "verified_count", lambda: 0)

    # Ensure dev tokens are enabled in tests so register/resend return usable tokens
    monkeypatch.setattr(main.settings, "auth_dev_tokens", True)
    monkeypatch.setattr(main.settings, "allow_free_unlock", True)

    # Disable rate limiting during tests by using a unique key per test invocation
    _counter = [0]
    def _unique_key(request):
        _counter[0] += 1
        return f"test-client-{_counter[0]}"
    limiter = main.app.state.limiter
    monkeypatch.setattr(limiter, "key_func", _unique_key)

    return CsrfTestClient(main.app)
