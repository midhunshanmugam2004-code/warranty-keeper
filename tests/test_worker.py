from datetime import date, datetime, timedelta, timezone

from app.email_service import EmailSendError
from app.worker import run_reminder_job


def _seed_user(db, email="user@example.com", phone=None, keep_signed_in=True):
    doc = {
        "password_hash": "$argon2id$dummy",
        "is_verified": True,
        "keep_signed_in": keep_signed_in,
        "created_at": datetime.now(timezone.utc),
    }
    if email:
        doc["email"] = email
    if phone:
        doc["phone"] = phone
        doc["phone_digits"] = phone
    return db.users.insert_one(doc).inserted_id


def _seed_item(db, user_id, name, expiry_date, reminder_sent=False):
    return db.items.insert_one(
        {
            "user_id": user_id,
            "name": name,
            "purchase_date": "2025-12-01",
            "warranty_months": 12,
            "expiry_date": expiry_date,
            "stored_filename": "dummy.pdf",
            "original_filename": "dummy.pdf",
            "content_type": "application/pdf",
            "file_size": 100,
            "reminder_sent": reminder_sent,
            "reminder_status": "sent" if reminder_sent else "pending",
        }
    ).inserted_id


def test_email_tracking_30d_and_7d(fake_db):
    uid = _seed_user(fake_db, email="dual@example.com", keep_signed_in=True)
    today = date(2026, 12, 27)

    _seed_item(fake_db, uid, "Laptop 30d", (today + timedelta(days=30)).isoformat())
    _seed_item(fake_db, uid, "Phone 5d", (today + timedelta(days=5)).isoformat())
    _seed_item(fake_db, uid, "Far 45d", (today + timedelta(days=45)).isoformat())

    emails = []
    r1 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append((kw["item_name"], kw["reminder_window"])),
    )
    assert r1["email"]["sent"] == 2
    assert set(emails) == {("Laptop 30d", 30), ("Phone 5d", 7)}

    # Repeat run must send nothing
    r2 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append((kw["item_name"], kw["reminder_window"])),
    )
    assert r2["email"]["sent"] == 0

    # 23 days later: Laptop 30d is now 7d left; Far 45d is now 22d left
    r3 = run_reminder_job(
        db=fake_db,
        today=today + timedelta(days=23),
        days_list=[30, 7],
        sender=lambda **kw: emails.append((kw["item_name"], kw["reminder_window"])),
    )
    assert r3["email"]["sent"] == 2
    assert ("Laptop 30d", 7) in emails
    assert ("Far 45d", 30) in emails


def test_offline_email_retries_when_internet_returns(fake_db):
    uid = _seed_user(fake_db, email="offline@example.com", keep_signed_in=True)
    today = date(2026, 12, 27)
    _seed_item(fake_db, uid, "TV", (today + timedelta(days=5)).isoformat())

    def no_internet(**kwargs):
        raise EmailSendError("SMTP error: gaierror (no internet)")

    r1 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=no_internet,
    )
    assert r1["email"]["failed"] == 1
    doc = fake_db.items.find_one({"name": "TV"})
    assert doc["notifications"]["email"]["7"]["status"] == "failed"

    # Internet comes back -> email retries & succeeds!
    emails = []
    r2 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append(kw["item_name"]),
    )
    assert r2["email"]["sent"] == 1
    assert emails == ["TV"]


def test_user_without_email_waits_until_reminder_email_added(fake_db):
    uid = _seed_user(fake_db, email=None, keep_signed_in=True)
    today = date(2026, 12, 27)
    _seed_item(fake_db, uid, "Earbuds", (today + timedelta(days=6)).isoformat())

    emails = []
    r1 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append(kw["to_email"]),
    )
    assert r1["email"]["skipped"] == 1
    assert emails == []

    # User adds reminder email in Settings -> next check sends!
    fake_db.user_settings.insert_one({"user_id": uid, "reminder_email": "mobileowner@example.com", "email_enabled": True})
    r2 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append(kw["to_email"]),
    )
    assert r2["email"]["sent"] == 1
    assert emails == ["mobileowner@example.com"]
