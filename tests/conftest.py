import re
from pathlib import Path

import mongomock
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import ensure_indexes
from app.main import app


@pytest.fixture
def fake_db(tmp_path: Path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-pytest-only-1234567890")
    monkeypatch.setenv("UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("MAX_UPLOAD_MB", "5")
    monkeypatch.setenv("OTP_EXPIRE_MINUTES", "10")
    monkeypatch.setenv("OTP_MAX_ATTEMPTS", "5")
    monkeypatch.setenv("OTP_RESEND_COOLDOWN_SECONDS", "60")
    monkeypatch.setenv("REMINDER_DAYS_LIST", "30,7")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    get_settings.cache_clear()

    mongo_client = mongomock.MongoClient(tz_aware=True)
    db = mongo_client["warranty_keeper_test"]
    ensure_indexes(db)

    monkeypatch.setattr("app.db.get_db", lambda: db)
    monkeypatch.setattr("app.web.get_db", lambda: db)
    monkeypatch.setattr("app.routes.auth.get_db", lambda: db)
    monkeypatch.setattr("app.routes.items.get_db", lambda: db)
    monkeypatch.setattr("app.routes.profile.get_db", lambda: db)
    monkeypatch.setattr("app.routes.settings.get_db", lambda: db)
    monkeypatch.setattr("app.db.ping_db", lambda: True)
    monkeypatch.setattr("app.main.ping_db", lambda: True)
    monkeypatch.setattr("app.main.ensure_indexes", lambda: None)

    yield db
    get_settings.cache_clear()


@pytest.fixture
def sent_emails(monkeypatch):
    outbox = []

    def _fake_send(to_email: str, code: str, expire_minutes: int, smtp_config=None):
        outbox.append({"to": to_email, "code": code, "expire_minutes": expire_minutes})

    monkeypatch.setattr("app.routes.auth.send_password_reset_code_email", _fake_send)
    return outbox


@pytest.fixture
def client(fake_db, sent_emails):
    with TestClient(app) as c:
        yield c


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, "Expected CSRF token hidden input in HTML form"
    return match.group(1)


def signup_and_verify(
    client: TestClient,
    sent_emails: list,
    email: str,
    password: str = "StrongPass123!",
    name: str = "Test User",
):
    signup_page = client.get("/signup")
    csrf = extract_csrf(signup_page.text)
    resp = client.post(
        "/signup",
        data={
            "name": name,
            "email": email,
            "password": password,
            "confirm_password": password,
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert "wk_session" in resp.cookies
    return None
