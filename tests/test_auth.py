from tests.conftest import extract_csrf, signup_and_verify


def test_signup_instant_login_and_logout_flow(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "alice@example.com", "SecretPass99!", name="Alice Smith")

    user = fake_db.users.find_one({"email": "alice@example.com"})
    assert user is not None
    assert user["name"] == "Alice Smith"
    assert user["is_verified"] is True
    # Password must be hashed with Argon2, never stored in plaintext
    assert user["password_hash"].startswith("$argon2")
    assert "SecretPass99!" not in user["password_hash"]
    # No email OTP sent during signup
    assert sent_emails == []

    # Dashboard is accessible immediately while logged in and shows user's name in navbar
    dash = client.get("/")
    assert dash.status_code == 200
    assert "My Warranties" in dash.text
    assert "Alice Smith" in dash.text

    # Logout clears session cookie
    csrf = extract_csrf(dash.text)
    out = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"].startswith("/login")

    # Dashboard redirects back to login
    assert client.get("/", follow_redirects=False).status_code == 303

    # Log back in
    login_page = client.get("/login")
    csrf = extract_csrf(login_page.text)
    login = client.post(
        "/login",
        data={"email": "alice@example.com", "password": "SecretPass99!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert login.status_code == 303
    assert "wk_session" in login.cookies


def test_duplicate_signup_rejected(client, sent_emails):
    signup_and_verify(client, sent_emails, "dup@example.com", "Password123!", name="First")
    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    scsr = extract_csrf(client.get("/signup").text)
    dup = client.post(
        "/signup",
        data={
            "name": "Second",
            "email": "dup@example.com",
            "password": "Password123!",
            "confirm_password": "Password123!",
            "csrf_token": scsr,
        },
    )
    assert dup.status_code == 409


def test_legacy_verify_redirects_cleanly(client):
    resp = client.get("/verify", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_csrf_protection_blocks_missing_or_bad_token(client):
    client.get("/signup")
    resp = client.post(
        "/signup",
        data={
            "name": "No CSRF",
            "email": "nocsrf@example.com",
            "password": "Password123!",
            "confirm_password": "Password123!",
            "csrf_token": "wrong-token",
        },
    )
    assert resp.status_code == 403
