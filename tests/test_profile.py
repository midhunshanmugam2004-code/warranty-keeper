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
    assert user["phone_local_10"] == "9876543210"

    csrf = extract_csrf(client.get("/profile").text)
    client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)

    login_csrf = extract_csrf(client.get("/login").text)
    assert client.post(
        "/login",
        data={"identifier": "9876543210", "password": "OldPass123!", "csrf_token": login_csrf},
        follow_redirects=False,
    ).status_code == 303


def test_profile_email_change_requires_password(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "first@example.com", "Pass12345!", name="User One")
    csrf = extract_csrf(client.get("/profile").text)

    bad_pw = client.post(
        "/profile/email",
        data={"new_email": "second@example.com", "current_password": "WrongPassword", "csrf_token": csrf},
    )
    assert bad_pw.status_code == 401
    assert fake_db.users.find_one({"email": "first@example.com"}) is not None

    req = client.post(
        "/profile/email",
        data={"new_email": "second@example.com", "current_password": "Pass12345!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert req.status_code == 303
    assert fake_db.users.find_one({"email": "second@example.com"}) is not None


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
