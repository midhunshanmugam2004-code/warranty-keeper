import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.email_service import (
    EmailSendError,
    build_email_message,
    send_test_email,
    send_warranty_reminder_email,
)
from app.main import app
from tests.conftest import extract_csrf, signup_and_verify


def test_security_headers_and_csp(client):
    resp = client.get("/login")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "SAMEORIGIN"
    assert resp.headers["referrer-policy"] == "same-origin"
    assert "camera=()" in resp.headers["permissions-policy"]
    assert "script-src 'self'" in resp.headers["content-security-policy"]
    assert "unsafe-inline" not in resp.headers["content-security-policy"].split("script-src")[1].split(";")[0]
    assert resp.headers["cache-control"] == "private, no-store"


def test_untrusted_info_query_param_is_ignored(client, sent_emails):
    spoof = "URGENT+Call+555-0199+now"
    login = client.get(f"/login?info={spoof}")
    assert "555-0199" not in login.text

    signup_and_verify(client, sent_emails, "flash@example.com")
    dash = client.get(f"/?info={spoof}")
    assert "555-0199" not in dash.text

    prof = client.get(f"/profile?info={spoof}")
    assert "555-0199" not in prof.text


def test_email_html_escaping_and_header_sanitization(monkeypatch):
    captured = {}

    def _fake_send(to_email, subject, body_text, body_html=None, smtp_config=None):
        captured["msg"] = build_email_message(to_email, subject, body_text, body_html, smtp_config=smtp_config)
        captured["html"] = body_html

    monkeypatch.setattr("app.email_service.send_email", _fake_send)
    send_warranty_reminder_email(
        to_email="user@example.com",
        item_name='<script>alert("xss")</script>\r\nBcc:evil@example.com',
        expiry_date="2027-01-01",
        days_left=5,
        purchase_date="2026-01-01",
        warranty_months=12,
    )
    assert "<script>" not in captured["html"]
    assert "&lt;script&gt;" in captured["html"]
    assert "\r" not in captured["msg"]["Subject"]
    assert "\n" not in captured["msg"]["Subject"]

    send_test_email(
        to_email="<b>bad</b>@example.com",
        reminder_days_str="30, 7",
    )
    assert "<b>bad</b>" not in captured["html"]
    assert "&lt;b&gt;bad&lt;/b&gt;" in captured["html"]


def test_session_invalidated_on_logout_and_password_change(fake_db, sent_emails):
    with TestClient(app) as browser1:
        signup_and_verify(browser1, sent_emails, "sess@example.com", "OldPass123!")
        stale_cookie = browser1.cookies.get("wk_session")
        assert stale_cookie

        # Change password rotates session_version -> old cookie must fail
        csrf = extract_csrf(browser1.get("/profile").text)
        r = browser1.post(
            "/profile/password",
            data={
                "current_password": "OldPass123!",
                "new_password": "NewPass456!",
                "confirm_password": "NewPass456!",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert browser1.get("/").status_code == 200

        with TestClient(app) as browser2:
            browser2.cookies.set("wk_session", stale_cookie)
            assert browser2.get("/", follow_redirects=False).status_code == 303

        # Logout invalidates even the rotated cookie server-side
        after_change_cookie = browser1.cookies.get("wk_session")
        csrf = extract_csrf(browser1.get("/profile").text)
        browser1.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

        with TestClient(app) as browser3:
            browser3.cookies.set("wk_session", after_change_cookie)
            assert browser3.get("/", follow_redirects=False).status_code == 303


def test_login_lockout_blocks_brute_force(client, sent_emails):
    signup_and_verify(client, sent_emails, "lock@example.com", "CorrectPass1!")
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    lcsrf = extract_csrf(client.get("/login").text)
    for _ in range(10):
        resp = client.post(
            "/login",
            data={"identifier": "lock@example.com", "password": "wrong", "csrf_token": lcsrf},
        )
        assert resp.status_code == 401

    locked = client.post(
        "/login",
        data={"identifier": "lock@example.com", "password": "CorrectPass1!", "csrf_token": lcsrf},
    )
    assert locked.status_code == 429


def test_email_change_password_protection(client, sent_emails):
    signup_and_verify(client, sent_emails, "cool@example.com", "Pass12345!")
    csrf = extract_csrf(client.get("/profile").text)
    wrong = client.post(
        "/profile/email",
        data={"new_email": "next1@example.com", "current_password": "WrongPassword", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert wrong.status_code == 401

    ok = client.post(
        "/profile/email",
        data={"new_email": "next2@example.com", "current_password": "Pass12345!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_forgot_password_does_not_leak_smtp_failure(client, sent_emails, monkeypatch):
    signup_and_verify(client, sent_emails, "smtpfail@example.com", "Pass12345!")
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    def _boom(*args, **kwargs):
        raise EmailSendError("smtp down")

    monkeypatch.setattr("app.routes.auth.send_password_reset_code_email", _boom)
    fcsrf = extract_csrf(client.get("/forgot-password").text)
    resp = client.post(
        "/forgot-password",
        data={"identifier": "smtpfail@example.com", "csrf_token": fcsrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "info=reset_sent" in resp.headers["location"]


def test_production_rejects_default_or_short_secret_key():
    bad_default = Settings(app_env="production", secret_key="dev-insecure-change-me")
    with pytest.raises(RuntimeError):
        bad_default.validate_runtime_security()

    bad_short = Settings(app_env="production", secret_key="short-secret")
    with pytest.raises(RuntimeError):
        bad_short.validate_runtime_security()

    good = Settings(app_env="production", secret_key="a" * 32)
    good.validate_runtime_security()
