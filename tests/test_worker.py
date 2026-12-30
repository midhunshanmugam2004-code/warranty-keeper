from datetime import date, datetime, timedelta, timezone

from app.email_service import EmailSendError
from app.worker import run_reminder_job


def _seed_user(db, email="user@example.com"):
    return db.users.insert_one(
        {
            "email": email,
            "password_hash": "$argon2id$dummy",
            "is_verified": True,
            "created_at": datetime.now(timezone.utc),
        }
    ).inserted_id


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


def test_worker_sends_30_day_and_7_day_reminders_once_each(fake_db):
    uid = _seed_user(fake_db)
    today = date(2026, 12, 27)

    _seed_item(fake_db, uid, "Far Future 45d", (today + timedelta(days=45)).isoformat())
    _seed_item(fake_db, uid, "Due 30d", (today + timedelta(days=30)).isoformat())
    _seed_item(fake_db, uid, "Due 20d", (today + timedelta(days=20)).isoformat())
    _seed_item(fake_db, uid, "Due 5d", (today + timedelta(days=5)).isoformat())
    _seed_item(fake_db, uid, "Legacy Sent 3d", (today + timedelta(days=3)).isoformat(), reminder_sent=True)

    sent = []
    r1 = run_reminder_job(db=fake_db, today=today, days_list=[30, 7], sender=lambda **kw: sent.append(kw))
    assert r1 == {"checked": 3, "sent": 3, "failed": 0, "skipped": 0}
    pairs = {(s["item_name"], s["reminder_window"]) for s in sent}
    assert pairs == {
        ("Due 30d", 30),
        ("Due 20d", 30),
        ("Due 5d", 7),
    }

    # Immediate repeat sends nothing
    r2 = run_reminder_job(db=fake_db, today=today, days_list=[30, 7], sender=lambda **kw: sent.append(kw))
    assert r2 == {"checked": 0, "sent": 0, "failed": 0, "skipped": 0}

    # 23 days later: "Due 30d" is now 7d left -> gets its 7-day reminder; "Due 20d" expired -> gets 7-day reminder;
    # "Far Future 45d" is now 22d left -> gets its 30-day reminder!
    later = today + timedelta(days=23)
    sent_later = []
    r3 = run_reminder_job(db=fake_db, today=later, days_list=[30, 7], sender=lambda **kw: sent_later.append(kw))
    assert r3 == {"checked": 3, "sent": 3, "failed": 0, "skipped": 0}
    later_pairs = {(s["item_name"], s["reminder_window"]) for s in sent_later}
    assert later_pairs == {
        ("Due 30d", 7),
        ("Due 20d", 7),
        ("Far Future 45d", 30),
    }


def test_worker_retries_after_smtp_failure(fake_db):
    uid = _seed_user(fake_db)
    today = date(2026, 12, 27)
    _seed_item(fake_db, uid, "Flaky 7d", (today + timedelta(days=5)).isoformat())
    _seed_item(fake_db, uid, "Flaky 30d", (today + timedelta(days=25)).isoformat())

    def failing_sender(**kwargs):
        raise EmailSendError("Temporary SMTP failure")

    r1 = run_reminder_job(db=fake_db, today=today, days_list=[30, 7], sender=failing_sender)
    assert r1 == {"checked": 2, "sent": 0, "failed": 2, "skipped": 0}
    assert fake_db.items.find_one({"name": "Flaky 7d"})["reminders"]["7"]["status"] == "failed"
    assert fake_db.items.find_one({"name": "Flaky 30d"})["reminders"]["30"]["status"] == "failed"

    sent = []
    r2 = run_reminder_job(db=fake_db, today=today, days_list=[30, 7], sender=lambda **kw: sent.append(kw))
    assert r2 == {"checked": 2, "sent": 2, "failed": 0, "skipped": 0}
    assert fake_db.items.find_one({"name": "Flaky 7d"})["reminder_sent"] is True
    assert fake_db.items.find_one({"name": "Flaky 30d"})["reminders"]["30"]["status"] == "sent"
