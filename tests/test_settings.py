from app.secret_store import KEYRING_SERVICE
from tests.conftest import extract_csrf, signup_and_verify


def test_settings_stores_password_only_in_keyring_never_db(client, fake_db, fake_keyring, sent_emails, monkeypatch):
    signup_and_verify(client, sent_emails, "+91 98765 43210", "StrongPass123!")
    user = fake_db.users.find_one({"phone_local_10": "9876543210"})

    csrf = extract_csrf(client.get("/settings").text)
    secret_pw = "abcd1234efgh5678"
    save = client.post(
        "/settings",
        data={
            "email_enabled": "1",
            "desktop_enabled": "1",
            "reminder_email": "alerts@example.com",
            "smtp_host": "smtp.gmail.com",
            "smtp_port": "587",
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

    # Password MUST be in keyring, NEVER in MongoDB!
    assert fake_keyring.get_password(KEYRING_SERVICE, f"smtp-app-password:{user['_id']}") == secret_pw
    db_doc = fake_db.user_settings.find_one({"user_id": user["_id"]})
    assert db_doc is not None
    assert secret_pw not in str(db_doc)
    assert "smtp_app_password" not in db_doc
    assert "smtp_app_password_enc" not in db_doc
    assert db_doc["reminder_email"] == "alerts@example.com"
    assert db_doc["smtp_user"] == "alerts@example.com"

    # Never echoed back in HTML and no separate Sender email field shown
    after = client.get("/settings")
    assert secret_pw not in after.text
    assert "Sender email (SMTP user)" not in after.text
    assert "alerts@example.com" in after.text

    # Test email button sends to reminder_email
    captured = {}

    def _fake_test(to_email, smtp_config=None, reminder_days_str="30, 7"):
        captured["to"] = to_email
        captured["from_user"] = smtp_config["smtp_user"]
        captured["pw"] = smtp_config["smtp_app_password"]

    monkeypatch.setattr("app.routes.settings.send_test_email", _fake_test)
    csrf = extract_csrf(after.text)
    t = client.post("/settings/test-email", data={"csrf_token": csrf}, follow_redirects=False)
    assert t.status_code == 303
    assert captured == {"to": "alerts@example.com", "from_user": "alerts@example.com", "pw": secret_pw}


def test_settings_blocks_ssrf_smtp_hosts(client, sent_emails):
    signup_and_verify(client, sent_emails, "ssrf@example.com", "StrongPass123!")
    csrf = extract_csrf(client.get("/settings").text)

    for bad_host in ("127.0.0.1", "localhost", "169.254.169.254", "mongodb", "10.0.0.1"):
        resp = client.post(
            "/settings",
            data={
                "smtp_host": bad_host,
                "smtp_port": "587",
                "reminder_days_list": "30, 7",
                "reminder_run_hour": "9",
                "reminder_run_minute": "0",
                "tz": "Asia/Kolkata",
                "csrf_token": csrf,
            },
        )
        assert resp.status_code == 400


def test_pwa_manifest_service_worker_and_icons(client):
    assert client.get("/manifest.webmanifest").status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("service-worker-allowed") == "/"
    assert client.get("/static/icon-192.png").status_code == 200
    assert client.get("/static/icon-512.png").status_code == 200
    assert client.get("/static/icon.svg").status_code == 200


def test_cryptfile_keyring_fallback_encrypts_secret(tmp_path, monkeypatch):
    from keyring.errors import NoKeyringError

    from app.config import get_settings
    from app.secret_store import (
        delete_smtp_app_password,
        get_smtp_app_password,
        set_smtp_app_password,
    )

    class _NoKeyring:
        def get_password(self, s, u):
            raise NoKeyringError("headless")

        def set_password(self, s, u, p):
            raise NoKeyringError("headless")

        def delete_password(self, s, u):
            raise NoKeyringError("headless")

    monkeypatch.setattr("app.secret_store.keyring", _NoKeyring())
    monkeypatch.setenv("KEYRING_DIR", str(tmp_path / "kr"))
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-cryptfile-1234567890")
    get_settings.cache_clear()

    pw = "my-secret-app-pw-1234"
    set_smtp_app_password("user42", pw)
    assert get_smtp_app_password("user42") == pw
    kr_file = tmp_path / "kr" / "crypted_pass.cfg"
    assert kr_file.is_file()
    # Must be encrypted on disk, NEVER plaintext!
    assert pw not in kr_file.read_text(encoding="utf-8", errors="ignore")

    delete_smtp_app_password("user42")
    assert get_smtp_app_password("user42") == ""
    get_settings.cache_clear()
