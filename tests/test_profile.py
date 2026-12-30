from tests.conftest import extract_csrf, signup_and_verify


def test_profile_update_name_and_mobile_login(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "midhun@example.com", "OldPass123!", name="Old Name")

    page = client.get("/profile")
    assert page.status_code == 200
    csrf = extract_csrf(page.text)

    resp = client.post(
        "/profile/info",
        data={"name": "Midhun S", "phone": "+91 98765 43210", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    user = fake_db.users.find_one({"email": "midhun@example.com"})
    assert user["name"] == "Midhun S"
    assert user["phone"] == "+919876543210"
    assert user["phone_digits"] == "919876543210"
    assert user["phone_local_10"] == "9876543210"

    # Logout and log back in with mobile number (10 digits and with country code)
    csrf = extract_csrf(client.get("/profile").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    login_csrf = extract_csrf(client.get("/login").text)
    login_10 = client.post(
        "/login",
        data={"identifier": "9876543210", "password": "OldPass123!", "csrf_token": login_csrf},
        follow_redirects=False,
    )
    assert login_10.status_code == 303
    assert "wk_session" in login_10.cookies

    csrf = extract_csrf(client.get("/").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    login_csrf = extract_csrf(client.get("/login").text)
    login_full = client.post(
        "/login",
        data={"identifier": "+91 98765 43210", "password": "OldPass123!", "csrf_token": login_csrf},
        follow_redirects=False,
    )
    assert login_full.status_code == 303


def test_profile_email_change_requires_password(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "first@example.com", "Pass12345!", name="User One")
    csrf = extract_csrf(client.get("/profile").text)

    # Wrong current password rejected
    bad_pw = client.post(
        "/profile/email",
        data={"new_email": "second@example.com", "current_password": "WrongPassword", "csrf_token": csrf},
    )
    assert bad_pw.status_code == 401
    assert fake_db.users.find_one({"email": "first@example.com"}) is not None

    # Correct password updates login & reminder email immediately (no OTP required)
    req = client.post(
        "/profile/email",
        data={"new_email": "second@example.com", "current_password": "Pass12345!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert req.status_code == 303
    assert fake_db.users.find_one({"email": "second@example.com"}) is not None
    assert fake_db.users.find_one({"email": "first@example.com"}) is None


def test_forgot_and_reset_password_via_mobile(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "reset@example.com", "InitialPass1!", name="Reset User")
    csrf = extract_csrf(client.get("/profile").text)
    client.post(
        "/profile/info",
        data={"name": "Reset User", "phone": "+91 91234 56789", "csrf_token": csrf},
        follow_redirects=False,
    )
    csrf = extract_csrf(client.get("/profile").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    # Request reset using mobile number -> email goes to registered email
    fcsrf = extract_csrf(client.get("/forgot-password").text)
    fresp = client.post(
        "/forgot-password",
        data={"identifier": "9123456789", "csrf_token": fcsrf},
        follow_redirects=False,
    )
    assert fresp.status_code == 303
    assert sent_emails[-1]["to"] == "reset@example.com"
    code = sent_emails[-1]["code"]

    # Reset with valid code
    rcsr = extract_csrf(client.get(fresp.headers["location"]).text)
    rresp = client.post(
        "/reset-password",
        data={
            "identifier": "9123456789",
            "code": code,
            "new_password": "BrandNewPassword99!",
            "confirm_password": "BrandNewPassword99!",
            "csrf_token": rcsr,
        },
        follow_redirects=False,
    )
    assert rresp.status_code == 303
    assert rresp.headers["location"].startswith("/login")

    # Old password fails, new password succeeds
    lcsrf = extract_csrf(client.get("/login").text)
    assert client.post(
        "/login",
        data={"identifier": "reset@example.com", "password": "InitialPass1!", "csrf_token": lcsrf},
    ).status_code == 401
    assert client.post(
        "/login",
        data={"identifier": "9123456789", "password": "BrandNewPassword99!", "csrf_token": lcsrf},
        follow_redirects=False,
    ).status_code == 303


def test_profile_change_password(client, sent_emails):
    signup_and_verify(client, sent_emails, "chpw@example.com", "OldSecure1!", name="Change PW")
    csrf = extract_csrf(client.get("/profile").text)
    resp = client.post(
        "/profile/password",
        data={
            "current_password": "OldSecure1!",
            "new_password": "NewSecure2!",
            "confirm_password": "NewSecure2!",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    lcsrf = extract_csrf(client.get("/login").text)
    assert client.post(
        "/login",
        data={"identifier": "chpw@example.com", "password": "NewSecure2!", "csrf_token": lcsrf},
        follow_redirects=False,
    ).status_code == 303
