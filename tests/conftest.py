import re
from pathlib import Path

import mongomock
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import ensure_indexes
from app.main import app


class _InMemoryKeyring:
    """In-memory fake keyring backend so tests never touch an OS keyring or database."""

    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        from keyring.errors import PasswordDeleteError

        key = (service, username)
        if key not in self.store:
            raise PasswordDeleteError("not found")
        del self.store[key]


@pytest.fixture
def fake_keyring(monkeypatch):
    kr = _InMemoryKeyring()
    monkeypatch.setattr("app.secret_store.keyring", kr)
    return kr


@pytest.fixture
def fake_db(tmp_path: Path, monkeypatch, fake_keyring):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-pytest-only-1234567890")
    monkeypatch.setenv("UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("MAX_UPLOAD_MB", "5")
    monkeypatch.setenv("REMINDER_DAYS_LIST", "30,7")
    monkeypatch.setenv("SMTP_USER", "")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "")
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
    """Safety net: block real SMTP during all tests and capture outgoing messages."""
    outbox = []

    def _fake_smtp(*args, **kwargs):
        outbox.append({"args": args, "kwargs": kwargs})

    monkeypatch.setattr("app.email_service.send_email", _fake_smtp)
    return outbox


@pytest.fixture
def client(fake_db, sent_emails):
    with TestClient(app) as c:
        yield c


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, "Expected CSRF token hidden input in HTML form"
    return match.group(1)


def extract_recovery_code(html: str) -> str:
    match = re.search(r'id="recovery-code-value"[^>]*>([A-Z0-9\-]+)</code>', html)
    assert match, "Expected one-time recovery code in signup/reset response"
    return match.group(1)


def signup_and_verify(
    client: TestClient,
    sent_emails: list,
    identifier: str,
    password: str = "StrongPass123!",
    name: str = "Test User",
    keep_signed_in: bool = False,
) -> str:
    """Create an account with email OR mobile number (no OTP) and return the one-time recovery code."""
    signup_page = client.get("/signup")
    csrf = extract_csrf(signup_page.text)
    data = {
        "name": name,
        "identifier": identifier,
        "password": password,
        "confirm_password": password,
        "csrf_token": csrf,
    }
    if keep_signed_in:
        data["keep_signed_in"] = "1"
    resp = client.post("/signup", data=data, follow_redirects=False)
    assert resp.status_code == 201
    assert "wk_session" in resp.cookies
    return extract_recovery_code(resp.text)
