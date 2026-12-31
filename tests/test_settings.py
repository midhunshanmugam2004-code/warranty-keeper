from tests.conftest import extract_csrf, signup_and_verify


def test_settings_hides_smtp_and_keyring_and_routes_to_login_email(client, fake_db, sent_emails, monkeypatch):
    signup_and_verify(client, sent_emails, "owner@example.com", "StrongPass123!")
    user = fake_db.users.find_one({"email": "owner@example.com"})

    page = client.get("/settings")
    assert page.status_code == 200
    assert "smtp_host" not in page.text
    assert "smtp_port" not in page.text
    assert "smtp_app_password" not in page.text
    assert "OS keyring" not in page.text
    assert "reset-smtp" not in page.text
    assert "test-desktop" not in page.text
    assert "desktop_enabled" not in page.text
    assert "reminder_run_hour" not in page.text
    assert "reminder_run_minute" not in page.text
    assert "Daily check hour" not in page.text
    assert "Daily check minute" not in page.text
    assert "owner@example.com" in page.text

    csrf = extract_csrf(page.text)
    save = client.post(
        "/settings",
        data={
            "email_enabled": "1",
            "reminder_email": "",
            "reminder_days_list": "30, 7",
            "tz": "Asia/Kolkata",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert save.status_code == 303

    db_doc = fake_db.user_settings.find_one({"user_id": user["_id"]})
    assert db_doc is not None
    assert db_doc["reminder_email"] == "owner@example.com"
    assert "smtp_host" not in db_doc
    assert "smtp_port" not in db_doc
    assert "smtp_user" not in db_doc
    assert "smtp_app_password" not in db_doc
    assert "smtp_app_password_enc" not in db_doc

    # Test email button routes directly to the login email using .env sender credentials
    from app.config import get_settings

    monkeypatch.setenv("SMTP_USER", "sender@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "env-app-password-1234")
    get_settings.cache_clear()

    captured = {}

    def _fake_test(to_email, smtp_config=None, reminder_days_str="30, 7"):
        captured["to"] = to_email
        captured["from_user"] = smtp_config["smtp_user"]
        captured["pw"] = smtp_config["smtp_app_password"]

    monkeypatch.setattr("app.routes.settings.send_test_email", _fake_test)
    after = client.get("/settings")
    csrf = extract_csrf(after.text)
    t = client.post("/settings/test-email", data={"csrf_token": csrf}, follow_redirects=False)
    assert t.status_code == 303
    assert captured == {
        "to": "owner@example.com",
        "from_user": "sender@example.com",
        "pw": "env-app-password-1234",
    }
    get_settings.cache_clear()


def test_settings_allows_custom_reminder_email_and_no_legacy_routes(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "custom@example.com", "StrongPass123!")
    user = fake_db.users.find_one({"email": "custom@example.com"})

    csrf = extract_csrf(client.get("/settings").text)
    save = client.post(
        "/settings",
        data={
            "email_enabled": "1",
            "reminder_email": "alerts@example.com",
            "reminder_days_list": "30, 7",
            "tz": "Asia/Kolkata",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert save.status_code == 303
    db_doc = fake_db.user_settings.find_one({"user_id": user["_id"]})
    assert db_doc["reminder_email"] == "alerts@example.com"

    assert client.post("/settings/reset-smtp", data={"csrf_token": csrf}).status_code == 404
    assert client.post("/settings/test-desktop", data={"csrf_token": csrf}).status_code == 404


def test_pwa_manifest_service_worker_and_icons(client):
    assert client.get("/manifest.webmanifest").status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("service-worker-allowed") == "/"
    assert client.get("/static/icon-192.png").status_code == 200
    assert client.get("/static/icon-512.png").status_code == 200
    assert client.get("/static/icon.svg").status_code == 200
