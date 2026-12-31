from datetime import date
from pathlib import Path

from app.bill_reader import parse_bill_dates
from app.config import get_settings
from tests.conftest import extract_csrf, signup_and_verify

FAKE_PDF = b"%PDF-1.4\n%test\n" + b"0" * 64


def test_parse_bill_dates_iso_and_word_formats():
    text = """
    ACME Electronics Tax Invoice
    Purchase Date: 2026-01-02
    Warranty Expiry Date: 02 Jan 2027
    """
    parsed = parse_bill_dates(text)
    assert parsed["purchase_date"] == date(2026, 1, 2)
    assert parsed["expiry_date"] == date(2027, 1, 2)
    assert parsed["warranty_months"] == 12


def test_parse_bill_dates_dmy_and_multiline_and_duration():
    text = """
    Date of Purchase
    15/03/2025
    Warranty: 2 years warranty
    """
    parsed = parse_bill_dates(text)
    assert parsed["purchase_date"] == date(2025, 3, 15)
    assert parsed["expiry_date"] is None
    assert parsed["warranty_months"] == 24


def test_parse_bill_dates_valid_till_keyword():
    text = """
    Invoice Date: 10-11-2025
    Valid Till: 02-01-2027
    """
    parsed = parse_bill_dates(text)
    assert parsed["purchase_date"] == date(2025, 11, 10)
    assert parsed["expiry_date"] == date(2027, 1, 2)


def test_upload_uses_bill_dates_when_manual_fields_blank(client, fake_db, sent_emails, monkeypatch):
    monkeypatch.setattr(
        "app.routes.items.extract_bill_info",
        lambda path, ctype: {
            "purchase_date": date(2026, 1, 2),
            "expiry_date": date(2027, 1, 2),
            "warranty_months": 12,
            "text_found": True,
            "method": "pdf_text",
        },
    )
    signup_and_verify(client, sent_emails, "autoread@example.com")
    csrf = extract_csrf(client.get("/items/new").text)

    resp = client.post(
        "/items/new",
        data={
            "name": "Headphones",
            "purchase_date": "",
            "warranty_months": "",
            "expiry_date": "",
            "csrf_token": csrf,
        },
        files={"bill": ("bill.pdf", FAKE_PDF, "application/pdf")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    doc = fake_db.items.find_one({"name": "Headphones"})
    assert doc["purchase_date"] == "2026-01-02"
    assert doc["expiry_date"] == "2027-01-02"
    assert doc["warranty_months"] == 12
    assert doc["date_source"] == "bill"
    assert doc["bill_verified"] is True


def test_upload_requires_matching_bill_dates(client, fake_db, sent_emails, monkeypatch):
    monkeypatch.setattr(
        "app.routes.items.extract_bill_info",
        lambda path, ctype: {
            "purchase_date": date(2026, 1, 2),
            "expiry_date": date(2027, 1, 2),
            "warranty_months": 12,
            "text_found": True,
            "method": "pdf_text",
        },
    )
    signup_and_verify(client, sent_emails, "mismatch@example.com")
    csrf = extract_csrf(client.get("/items/new").text)

    # Wrong manual dates -> strictly rejected with 400 and bill dates suggested
    resp = client.post(
        "/items/new",
        data={
            "name": "Phone",
            "purchase_date": "2026-12-28",
            "warranty_months": "12",
            "expiry_date": "",
            "csrf_token": csrf,
        },
        files={"bill": ("phone.pdf", FAKE_PDF, "application/pdf")},
    )
    assert resp.status_code == 400
    assert "does not match" in resp.text.lower()
    assert "2026-01-02" in resp.text
    assert "2027-01-02" in resp.text
    assert "override" not in resp.text.lower()
    assert fake_db.items.find_one({"name": "Phone"}) is None
    # No DB item, no MongoDB bill blob, and no leftover file on validation error
    assert list(Path(get_settings().upload_dir).iterdir()) == []
    assert fake_db.bill_files.count_documents({}) == 0

    # Even if someone crafts override_bill_mismatch=1, it is ignored (strict match only)
    csrf2 = extract_csrf(resp.text)
    resp_bypass = client.post(
        "/items/new",
        data={
            "name": "Phone",
            "purchase_date": "2026-12-28",
            "warranty_months": "12",
            "expiry_date": "",
            "override_bill_mismatch": "1",
            "csrf_token": csrf2,
        },
        files={"bill": ("phone.pdf", FAKE_PDF, "application/pdf")},
    )
    assert resp_bypass.status_code == 400
    assert fake_db.items.find_one({"name": "Phone"}) is None

    # Exact matching dates -> accepted and marked "matched"
    csrf3 = extract_csrf(resp_bypass.text)
    resp_ok = client.post(
        "/items/new",
        data={
            "name": "Phone",
            "purchase_date": "2026-01-02",
            "warranty_months": "12",
            "expiry_date": "2027-01-02",
            "csrf_token": csrf3,
        },
        files={"bill": ("phone.pdf", FAKE_PDF, "application/pdf")},
        follow_redirects=False,
    )
    assert resp_ok.status_code == 303
    doc = fake_db.items.find_one({"name": "Phone"})
    assert doc["date_source"] == "matched"
    assert doc["bill_verified"] is True

