from tests.conftest import extract_csrf, signup_and_verify


def test_signup_with_email_creates_argon2_hash_and_skips_recovery_code(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "alice@example.com", "SecretPass99!", name="Alice Smith")

    user = fake_db.users.find_one({"email": "alice@example.com"})
    assert user is not None
    assert user["password_hash"].startswith("$argon2")
    assert "SecretPass99!" not in user["password_hash"]
    assert "recovery_code_hash" not in user
    assert sent_emails == []


def test_signup_rejects_mobile_number_only(client, fake_db, sent_emails):
    scsr = extract_csrf(client.get("/signup").text)
    resp = client.post(
        "/signup",
        data={
            "name": "Mobile User",
            "identifier": "+91 98765 43210",
            "password": "MobilePass1!",
            "confirm_password": "MobilePass1!",
            "csrf_token": scsr,
        },
    )
    assert resp.status_code == 400
    assert fake_db.users.count_documents({}) == 0

    login_page = client.get("/login")
    assert "Use recovery code" not in login_page.text
    assert "mobile number" not in login_page.text.lower()
    assert "Forgot password?" in login_page.text


def test_keep_me_signed_in_and_sign_out(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "keep@example.com", "KeepPass123!", keep_signed_in=False)
    csrf = extract_csrf(client.get("/").text)
    out = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert out.status_code == 303
    assert fake_db.users.find_one({"email": "keep@example.com"})["keep_signed_in"] is False

    # Sign in WITHOUT "Keep me signed in" -> session-only cookie (no Max-Age)
    lcsrf = extract_csrf(client.get("/login").text)
    short_login = client.post(
        "/login",
        data={"identifier": "keep@example.com", "password": "KeepPass123!", "csrf_token": lcsrf},
        follow_redirects=False,
    )
    assert short_login.status_code == 303
    assert "max-age=" not in short_login.headers.get("set-cookie", "").lower()
    assert fake_db.users.find_one({"email": "keep@example.com"})["keep_signed_in"] is False

    # Sign in WITH "Keep me signed in" -> persistent cookie (Max-Age set) + keep_signed_in=True
    long_login = client.post(
        "/login",
        data={
            "identifier": "keep@example.com",
            "password": "KeepPass123!",
            "keep_signed_in": "1",
            "csrf_token": lcsrf,
        },
        follow_redirects=False,
    )
    assert long_login.status_code == 303
    assert "max-age=" in long_login.headers.get("set-cookie", "").lower()
    assert fake_db.users.find_one({"email": "keep@example.com"})["keep_signed_in"] is True


def test_email_otp_resets_password_and_prevents_reuse(client, fake_db, sent_emails, monkeypatch):
    from app.config import get_settings

    signup_and_verify(client, sent_emails, "otp@example.com", "OldPass123!")
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    # Configure shared sender credentials for OTP test (email sending itself is mocked)
    monkeypatch.setenv("SMTP_USER", "sender@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "env-app-password-1234")
    get_settings.cache_clear()

    sent_otps = []

    def _capture_otp(to_email, otp_code, expire_minutes=10, purpose="password reset", smtp_config=None):
        sent_otps.append((to_email, otp_code))

    monkeypatch.setattr("app.routes.auth.send_otp_email", _capture_otp)

    fcsrf = extract_csrf(client.get("/forgot-password").text)
    req = client.post(
        "/forgot-password",
        data={"identifier": "otp@example.com", "csrf_token": fcsrf},
    )
    assert req.status_code == 200
    assert len(sent_otps) == 1
    to_email, otp_code = sent_otps[0]
    assert to_email == "otp@example.com"
    assert len(otp_code) == 6 and otp_code.isdigit()

    # OTP MUST be hashed with Argon2 in MongoDB, NEVER stored plaintext
    otp_doc = fake_db.otp_codes.find_one({"email": "otp@example.com"})
    assert otp_doc is not None
    assert otp_doc["otp_hash"].startswith("$argon2")
    assert otp_code not in otp_doc["otp_hash"]

    # Immediate resend blocked by cooldown
    resend = client.post(
        "/forgot-password",
        data={"identifier": "otp@example.com", "csrf_token": fcsrf},
    )
    assert resend.status_code == 429

    # Wrong OTP rejected
    wrong = client.post(
        "/forgot-password/verify",
        data={
            "identifier": "otp@example.com",
            "otp_code": "000000" if otp_code != "000000" else "111111",
            "new_password": "NewPass456!",
            "confirm_password": "NewPass456!",
            "csrf_token": fcsrf,
        },
    )
    assert wrong.status_code == 400

    # Correct OTP resets password and redirects to login
    reset = client.post(
        "/forgot-password/verify",
        data={
            "identifier": "otp@example.com",
            "otp_code": otp_code,
            "new_password": "NewPass456!",
            "confirm_password": "NewPass456!",
            "csrf_token": fcsrf,
        },
        follow_redirects=False,
    )
    assert reset.status_code == 303
    assert "/login?info=password_updated" in reset.headers["location"]

    # OTP reuse must fail
    reuse = client.post(
        "/forgot-password/verify",
        data={
            "identifier": "otp@example.com",
            "otp_code": otp_code,
            "new_password": "AnotherPass7!",
            "confirm_password": "AnotherPass7!",
            "csrf_token": fcsrf,
        },
    )
    assert reuse.status_code == 400

    # Old password fails, new password succeeds
    lcsrf = extract_csrf(client.get("/login").text)
    assert client.post(
        "/login",
        data={"identifier": "otp@example.com", "password": "OldPass123!", "csrf_token": lcsrf},
    ).status_code == 401
    assert client.post(
        "/login",
        data={"identifier": "otp@example.com", "password": "NewPass456!", "csrf_token": lcsrf},
        follow_redirects=False,
    ).status_code == 303
    get_settings.cache_clear()


def test_duplicate_signup_and_bad_csrf(client, sent_emails):
    signup_and_verify(client, sent_emails, "dup@example.com", "Password123!")
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    scsr = extract_csrf(client.get("/signup").text)
    dup = client.post(
        "/signup",
        data={
            "identifier": "dup@example.com",
            "password": "Password123!",
            "confirm_password": "Password123!",
            "csrf_token": scsr,
        },
    )
    assert dup.status_code == 409

    bad_csrf = client.post(
        "/signup",
        data={
            "identifier": "nocsrf@example.com",
            "password": "Password123!",
            "confirm_password": "Password123!",
            "csrf_token": "wrong-token",
        },
    )
    assert bad_csrf.status_code == 403
