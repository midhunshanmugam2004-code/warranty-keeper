from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.utils import add_months
from tests.conftest import extract_csrf, signup_and_verify

FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
FAKE_PDF = b"%PDF-1.4\n%test\n" + b"0" * 64


def test_add_months_clamps_end_of_month():
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)  # leap year
    assert add_months(date(2025, 1, 31), 1) == date(2025, 2, 28)
    assert add_months(date(2025, 6, 15), 12) == date(2026, 6, 15)


def test_upload_list_view_delete_and_random_filename(client, fake_db, sent_emails):
    signup_and_verify(client, sent_emails, "owner@example.com")

    form_page = client.get("/items/new")
    csrf = extract_csrf(form_page.text)

    resp = client.post(
        "/items/new",
        data={
            "name": "Laptop Charger",
            "purchase_date": "2026-01-15",
            "warranty_months": "12",
            "csrf_token": csrf,
        },
        files={"bill": ("my original receipt.png", FAKE_PNG, "image/png")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    item_url = resp.headers["location"].split("?")[0]
    item_id = item_url.rsplit("/", 1)[-1]

    doc = fake_db.items.find_one({"name": "Laptop Charger"})
    assert doc is not None
    # Stored filename must be randomized, not the original filename
    assert doc["stored_filename"] != "my original receipt.png"
    assert doc["stored_filename"].endswith(".png")
    assert doc["expiry_date"] == "2027-01-15"
    stored_path = Path(get_settings().upload_dir) / doc["stored_filename"]
    assert stored_path.is_file()

    # Dashboard shows item
    dash = client.get("/")
    assert "Laptop Charger" in dash.text
    assert "2027-01-15" in dash.text

    # Bill endpoint serves file
    bill = client.get(f"/items/{item_id}/bill")
    assert bill.status_code == 200
    assert bill.headers["x-content-type-options"] == "nosniff"
    assert bill.content == FAKE_PNG

    # Delete removes DB doc and file on disk
    detail = client.get(item_url)
    csrf = extract_csrf(detail.text)
    dresp = client.post(f"/items/{item_id}/delete", data={"csrf_token": csrf}, follow_redirects=False)
    assert dresp.status_code == 303
    assert fake_db.items.find_one({"name": "Laptop Charger"}) is None
    assert not stored_path.exists()


def test_upload_rejects_bad_type_magic_and_size(client, sent_emails):
    signup_and_verify(client, sent_emails, "validator@example.com")
    csrf = extract_csrf(client.get("/items/new").text)

    # Disallowed extension
    r1 = client.post(
        "/items/new",
        data={"name": "X", "purchase_date": "2026-01-01", "warranty_months": "12", "csrf_token": csrf},
        files={"bill": ("shell.txt", b"hello", "text/plain")},
    )
    assert r1.status_code == 400

    # Fake PDF (wrong magic bytes)
    r2 = client.post(
        "/items/new",
        data={"name": "X", "purchase_date": "2026-01-01", "warranty_months": "12", "csrf_token": csrf},
        files={"bill": ("fake.pdf", b"not actually a pdf", "application/pdf")},
    )
    assert r2.status_code == 400

    # Oversized (> 5 MB)
    too_big = FAKE_PDF + b"A" * (5 * 1024 * 1024 + 10)
    r3 = client.post(
        "/items/new",
        data={"name": "X", "purchase_date": "2026-01-01", "warranty_months": "12", "csrf_token": csrf},
        files={"bill": ("huge.pdf", too_big, "application/pdf")},
    )
    assert r3.status_code == 400


def test_users_cannot_access_each_others_items(fake_db, sent_emails):
    with TestClient(app) as alice:
        signup_and_verify(alice, sent_emails, "alice@example.com")
        csrf = extract_csrf(alice.get("/items/new").text)
        resp = alice.post(
            "/items/new",
            data={"name": "Alice TV", "purchase_date": "2026-01-01", "warranty_months": "12", "csrf_token": csrf},
            files={"bill": ("tv.pdf", FAKE_PDF, "application/pdf")},
            follow_redirects=False,
        )
        alice_item_id = resp.headers["location"].split("?")[0].rsplit("/", 1)[-1]

    with TestClient(app) as bob:
        signup_and_verify(bob, sent_emails, "bob@example.com")
        assert "Alice TV" not in bob.get("/").text
        assert bob.get(f"/items/{alice_item_id}").status_code == 404
        assert bob.get(f"/items/{alice_item_id}/bill").status_code == 404
        csrf_bob = extract_csrf(bob.get("/").text)
        assert bob.post(f"/items/{alice_item_id}/delete", data={"csrf_token": csrf_bob}).status_code == 404

    assert fake_db.items.find_one({"name": "Alice TV"}) is not None
