import io

from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.main import app
from tests.conftest import extract_csrf, signup_and_verify

FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_share_pdf_includes_details_and_respects_include_notes(client, sent_emails):
    signup_and_verify(client, sent_emails, "share@example.com", "StrongPass123!")
    csrf = extract_csrf(client.get("/items/new").text)

    resp = client.post(
        "/items/new",
        data={
            "name": "MacBook Air M3",
            "purchase_date": "2026-01-15",
            "warranty_months": "12",
            "notes": "SECRET_SERIAL_998877",
            "csrf_token": csrf,
        },
        files={"bill": ("receipt.png", FAKE_PNG, "image/png")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    item_id = resp.headers["location"].split("?")[0].rsplit("/", 1)[-1]

    # Default share PDF (without "Include notes") MUST exclude notes!
    pdf_no_notes = client.get(f"/items/{item_id}/share.pdf")
    assert pdf_no_notes.status_code == 200
    assert pdf_no_notes.headers["content-type"] == "application/pdf"
    assert pdf_no_notes.headers["x-content-type-options"] == "nosniff"
    text_no_notes = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_no_notes.content)).pages)
    assert "MacBook Air M3" in text_no_notes
    assert "2027-01-15" in text_no_notes
    assert "SECRET_SERIAL_998877" not in text_no_notes

    # With include_notes=1 -> notes MUST be present!
    pdf_with_notes = client.get(f"/items/{item_id}/share.pdf?include_notes=1")
    assert pdf_with_notes.status_code == 200
    text_with_notes = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_with_notes.content)).pages)
    assert "MacBook Air M3" in text_with_notes
    assert "SECRET_SERIAL_998877" in text_with_notes


def test_share_pdf_enforces_user_isolation(fake_db, sent_emails):
    with TestClient(app) as alice:
        signup_and_verify(alice, sent_emails, "alice_share@example.com")
        csrf = extract_csrf(alice.get("/items/new").text)
        resp = alice.post(
            "/items/new",
            data={"name": "Alice Laptop", "purchase_date": "2026-01-01", "warranty_months": "12", "csrf_token": csrf},
            files={"bill": ("bill.png", FAKE_PNG, "image/png")},
            follow_redirects=False,
        )
        alice_item_id = resp.headers["location"].split("?")[0].rsplit("/", 1)[-1]

    with TestClient(app) as bob:
        signup_and_verify(bob, sent_emails, "bob_share@example.com")
        assert bob.get(f"/items/{alice_item_id}/share.pdf").status_code == 404
