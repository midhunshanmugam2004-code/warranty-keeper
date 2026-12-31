from tests.conftest import extract_csrf, extract_recovery_code, signup_and_verify


def test_signup_with_email_returns_recovery_code_and_argon2_hash(client, fake_db, sent_emails):
    code = signup_and_verify(client, sent_emails, "alice@example.com", "SecretPass99!", name="Alice Smith")
    assert len(code.replace("-", "")) == 16

    user = fake_db.users.find_one({"email": "alice@example.com"})
    assert user is not None
    assert user["password_hash"].startswith("$argon2")
    assert "SecretPass99!" not in user["password_hash"]
    # Recovery code must NEVER be stored in plaintext
    assert user["recovery_code_hash"].startswith("$argon2")
    assert code.replace("-", "") not in user["recovery_code_hash"]
    # No OTP email sent
    assert sent_emails == []


def test_signup_and_login_with_mobile_number_only(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "+91 98765 43210", "MobilePass1!", name="Mobile One")
    signup_and_verify(client, sent_emails, "+91 91234 56789", "MobilePass2!", name="Mobile Two")

    # Multiple mobile-only users must coexist (sparse unique email index)
    assert fake_db.users.count_documents({}) == 2
    assert fake_db.users.find_one({"phone_local_10": "9876543210"}).get("email") is None

    # Sign out and sign back in with 10-digit mobile number
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    lcsrf = extract_csrf(client.get("/login").text)
    login = client.post(
        "/login",
        data={"identifier": "9876543210", "password": "MobilePass1!", "csrf_token": lcsrf},
        follow_redirects=False,
    )
    assert login.status_code == 303
    assert "wk_session" in login.cookies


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


def test_recovery_code_resets_password_and_rotates_code(client, fake_db, sent_emails):
    old_code = signup_and_verify(client, sent_emails, "rec@example.com", "OldPass123!")
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    fcsrf = extract_csrf(client.get("/forgot-password").text)
    reset = client.post(
        "/forgot-password",
        data={
            "identifier": "rec@example.com",
            "recovery_code": old_code.lower(),  # case/space-insensitive
            "new_password": "NewPass456!",
            "confirm_password": "NewPass456!",
            "csrf_token": fcsrf,
        },
    )
    assert reset.status_code == 200
    new_code = extract_recovery_code(reset.text)
    assert new_code != old_code

    # Old recovery code must fail on reuse
    reuse = client.post(
        "/forgot-password",
        data={
            "identifier": "rec@example.com",
            "recovery_code": old_code,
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
        data={"identifier": "rec@example.com", "password": "OldPass123!", "csrf_token": lcsrf},
    ).status_code == 401
    assert client.post(
        "/login",
        data={"identifier": "rec@example.com", "password": "NewPass456!", "csrf_token": lcsrf},
        follow_redirects=False,
    ).status_code == 303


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
