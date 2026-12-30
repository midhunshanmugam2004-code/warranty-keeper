from tests.conftest import extract_csrf, signup_and_verify


def test_settings_encrypts_password_and_sends_test_email(client, fake_db, sent_emails, monkeypatch):
    signup_and_verify(client, sent_emails, "owner@example.com", "StrongPass123!")

    page = client.get("/settings")
    assert page.status_code == 200
    csrf = extract_csrf(page.text)

    secret_pw = "abcd1234efgh5678"
    save = client.post(
        "/settings",
        data={
            "smtp_host": "smtp.gmail.com",
            "smtp_port": "587",
            "smtp_user": "sender@gmail.com",
            "smtp_app_password": secret_pw,
            "smtp_from_name": "My Warranty App",
            "reminder_days_list": "30, 7",
            "reminder_run_hour": "8",
            "reminder_run_minute": "30",
            "tz": "Asia/Kolkata",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert save.status_code == 303

    # Must NEVER store plaintext SMTP app password in MongoDB
    doc = fake_db.app_settings.find_one({"_id": "device"})
    assert doc is not None
    assert secret_pw not in str(doc)
    assert doc.get("smtp_app_password_enc")

    # Must NEVER leak saved password back in HTML
    after = client.get("/settings")
    assert after.status_code == 200
    assert secret_pw not in after.text
    assert "30, 7" in after.text

    # Send test email goes to the logged-in user's login email
    captured = {}

    def _fake_test_email(to_email, smtp_config=None, reminder_days_str="30, 7"):
        captured["to"] = to_email
        captured["pw"] = smtp_config["smtp_app_password"]
        captured["days"] = reminder_days_str

    monkeypatch.setattr("app.routes.settings.send_test_email", _fake_test_email)
    csrf = extract_csrf(after.text)
    test_resp = client.post("/settings/test-email", data={"csrf_token": csrf}, follow_redirects=False)
    assert test_resp.status_code == 303
    assert captured == {"to": "owner@example.com", "pw": secret_pw, "days": "30, 7"}


def test_pwa_manifest_service_worker_and_icons(client):
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    data = manifest.json()
    assert data["name"] == "Warranty Keeper"
    assert data["display"] == "standalone"

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("service-worker-allowed") == "/"

    assert client.get("/static/icon-192.png").status_code == 200
    assert client.get("/static/icon-512.png").status_code == 200
    assert client.get("/static/icon.svg").status_code == 200


def test_settings_blocks_ssrf_smtp_hosts(client, sent_emails):
    signup_and_verify(client, sent_emails, "ssrf@example.com", "StrongPass123!")
    csrf = extract_csrf(client.get("/settings").text)

    for bad_host in ("127.0.0.1", "localhost", "169.254.169.254", "mongodb", "warranty-keeper-mongodb", "10.0.0.1"):
        resp = client.post(
            "/settings",
            data={
                "smtp_host": bad_host,
                "smtp_port": "587",
                "smtp_user": "",
                "smtp_app_password": "",
                "smtp_from_name": "Test",
                "reminder_days_list": "30, 7",
                "reminder_run_hour": "9",
                "reminder_run_minute": "0",
                "tz": "Asia/Kolkata",
                "csrf_token": csrf,
            },
        )
        assert resp.status_code == 400, f"Expected 400 for blocked host {bad_host}"

