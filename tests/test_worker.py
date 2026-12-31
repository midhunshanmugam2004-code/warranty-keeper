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


def test_separate_email_and_desktop_tracking_30d_and_7d(fake_db):
    uid = _seed_user(fake_db, email="dual@example.com", keep_signed_in=True)
    today = date(2026, 12, 27)

    _seed_item(fake_db, uid, "Laptop 30d", (today + timedelta(days=30)).isoformat())
    _seed_item(fake_db, uid, "Phone 5d", (today + timedelta(days=5)).isoformat())
    _seed_item(fake_db, uid, "Far 45d", (today + timedelta(days=45)).isoformat())

    emails = []
    toasts = []
    r1 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append((kw["item_name"], kw["reminder_window"])),
        desktop_sender=lambda t, b: (toasts.append((t, b)) or True, None),
        only_keep_signed_in_for_desktop=True,
    )
    assert r1["email"]["sent"] == 2
    assert r1["desktop"]["sent"] == 2
    assert set(emails) == {("Laptop 30d", 30), ("Phone 5d", 7)}

    # Repeat run must send nothing on either channel
    r2 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append((kw["item_name"], kw["reminder_window"])),
        desktop_sender=lambda t, b: (toasts.append((t, b)) or True, None),
        only_keep_signed_in_for_desktop=True,
    )
    assert r2["email"]["sent"] == 0
    assert r2["desktop"]["sent"] == 0

    # 23 days later: Laptop 30d is now 7d left; Far 45d is now 22d left
    r3 = run_reminder_job(
        db=fake_db,
        today=today + timedelta(days=23),
        days_list=[30, 7],
        sender=lambda **kw: emails.append((kw["item_name"], kw["reminder_window"])),
        desktop_sender=lambda t, b: (toasts.append((t, b)) or True, None),
        only_keep_signed_in_for_desktop=True,
    )
    assert r3["email"]["sent"] == 2
    assert r3["desktop"]["sent"] == 2
    assert ("Laptop 30d", 7) in emails
    assert ("Far 45d", 30) in emails


def test_offline_email_retry_does_not_block_desktop(fake_db):
    uid = _seed_user(fake_db, email="offline@example.com", keep_signed_in=True)
    today = date(2026, 12, 27)
    _seed_item(fake_db, uid, "TV", (today + timedelta(days=5)).isoformat())

    def no_internet(**kwargs):
        raise EmailSendError("SMTP error: gaierror (no internet)")

    toasts = []
    r1 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=no_internet,
        desktop_sender=lambda t, b: (toasts.append((t, b)) or True, None),
    )
    # Desktop succeeded, email waits to retry!
    assert r1["desktop"]["sent"] == 1
    assert r1["email"]["failed"] == 1
    doc = fake_db.items.find_one({"name": "TV"})
    assert doc["notifications"]["desktop"]["7"]["status"] == "sent"
    assert doc["notifications"]["email"]["7"]["status"] == "failed"

    # Internet comes back -> email retries & succeeds; desktop is NOT sent a second time!
    emails = []
    r2 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        sender=lambda **kw: emails.append(kw["item_name"]),
        desktop_sender=lambda t, b: (toasts.append((t, b)) or True, None),
    )
    assert r2["email"]["sent"] == 1
    assert r2["desktop"]["sent"] == 0
    assert emails == ["TV"]
    assert len(toasts) == 1


def test_tray_desktop_only_notifies_keep_signed_in_users(fake_db):
    u_keep = _seed_user(fake_db, email="keep@example.com", keep_signed_in=True)
    u_nokeep = _seed_user(fake_db, email="nokeep@example.com", keep_signed_in=False)
    today = date(2026, 12, 27)
    _seed_item(fake_db, u_keep, "Keep Item", (today + timedelta(days=5)).isoformat())
    _seed_item(fake_db, u_nokeep, "NoKeep Item", (today + timedelta(days=5)).isoformat())

    toasts = []
    res = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        enable_email=False,
        enable_desktop=True,
        desktop_sender=lambda t, b: (toasts.append(b) or True, None),
        only_keep_signed_in_for_desktop=True,
    )
    assert res["desktop"]["sent"] == 1
    assert "Keep Item" in toasts[0]
    assert all("NoKeep Item" not in msg for msg in toasts)


def test_mobile_only_user_waits_until_reminder_email_added(fake_db):
    uid = _seed_user(fake_db, email=None, phone="9876543210", keep_signed_in=True)
    today = date(2026, 12, 27)
    _seed_item(fake_db, uid, "Earbuds", (today + timedelta(days=6)).isoformat())

    emails = []
    r1 = run_reminder_job(
        db=fake_db,
        today=today,
        days_list=[30, 7],
        enable_desktop=False,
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
        enable_desktop=False,
        sender=lambda **kw: emails.append(kw["to_email"]),
    )
    assert r2["email"]["sent"] == 1
    assert emails == ["mobileowner@example.com"]
