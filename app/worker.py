import inspect
import logging
import signal
import threading
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from pymongo import ReturnDocument
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import get_settings, parse_reminder_days
from app.db import close_db, ensure_indexes, get_db
from app.email_service import EmailSendError, send_warranty_reminder_email
from app.settings_store import get_effective_settings
from app.utils import compute_days_left

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [worker] %(message)s",
)
logger = logging.getLogger(__name__)

STALE_CLAIM_MINUTES = 15


def _today_for_tz(tz_name: str | None) -> date:
    if tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name)).date()
        except Exception:
            pass
    return date.today()


def _call_email_sender(sender, *, smtp_config: dict | None, reminder_window: int, **kwargs) -> None:
    sig = inspect.signature(sender)
    params = sig.parameters
    has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_varkw or "reminder_window" in params:
        kwargs["reminder_window"] = reminder_window
    if (has_varkw or "smtp_config" in params) and smtp_config is not None:
        kwargs["smtp_config"] = smtp_config
    sender(**kwargs)


def _is_email_done(item: dict, window: int) -> bool:
    notifications = item.get("notifications") or {}
    state = ((notifications.get("email") or {}).get(str(window)) or {}).get("status")
    if state in ("sent", "skipped"):
        return True
    # Backward compatibility with legacy fields
    if window == 7 and item.get("reminder_sent"):
        return True
    legacy_reminders = item.get("reminders") or {}
    if (legacy_reminders.get(str(window)) or {}).get("status") in ("sent", "skipped"):
        return True
    return False


def _run_email_for_user(
    target_db: Database,
    user: dict,
    effective: dict,
    windows: list[int],
    ref_today: date,
    now_utc: datetime,
    stale_before: datetime,
    email_sender,
    summary: dict,
) -> None:
    prev_window: int | None = None
    for window in windows:
        cutoff_iso = (ref_today + timedelta(days=window)).isoformat()
        status_field = f"notifications.email.{window}.status"
        claimed_field = f"notifications.email.{window}.claimed_at"
        sent_field = f"notifications.email.{window}.sent_at"
        err_field = f"notifications.email.{window}.last_error"
        attempt_field = f"notifications.email.{window}.last_attempt_at"
        larger_windows = [w for w in windows if w > window]

        attempted_ids = []
        while True:
            expiry_filter: dict = {"$lte": cutoff_iso}
            if prev_window is not None:
                prev_cutoff_iso = (ref_today + timedelta(days=prev_window)).isoformat()
                expiry_filter["$gt"] = prev_cutoff_iso

            and_clauses: list[dict] = [
                {"user_id": user["_id"]},
                {"expiry_date": expiry_filter},
                {
                    "$or": [
                        {status_field: {"$in": ["pending", "failed", None]}},
                        {status_field: {"$exists": False}},
                        {status_field: "sending", claimed_field: {"$lte": stale_before}},
                    ]
                },
            ]
            if window == 7:
                and_clauses.append({"reminder_sent": {"$ne": True}})

            query: dict = {"$and": and_clauses}
            if attempted_ids:
                query["_id"] = {"$nin": attempted_ids}

            item = target_db.items.find_one_and_update(
                query,
                {"$set": {status_field: "sending", claimed_field: now_utc}},
                sort=[("expiry_date", 1)],
                return_document=ReturnDocument.AFTER,
            )
            if not item:
                break

            attempted_ids.append(item["_id"])
            if _is_email_done(item, window):
                target_db.items.update_one(
                    {"_id": item["_id"]},
                    {"$set": {status_field: "sent"}, "$unset": {claimed_field: ""}},
                )
                continue

            summary["checked"] += 1
            summary["email"]["checked"] += 1
            days_left = compute_days_left(item["expiry_date"], today=ref_today)

            target_email = (effective.get("reminder_email") or "").strip()
            if not target_email:
                target_db.items.update_one(
                    {"_id": item["_id"]},
                    {
                        "$set": {
                            status_field: "failed",
                            err_field: "No reminder email configured in Settings.",
                            attempt_field: datetime.now(timezone.utc),
                        },
                        "$unset": {claimed_field: ""},
                    },
                )
                summary["skipped"] += 1
                summary["email"]["skipped"] += 1
                continue

            ok = False
            err_msg: str | None = None
            try:
                _call_email_sender(
                    email_sender,
                    smtp_config=effective if email_sender is send_warranty_reminder_email else None,
                    reminder_window=window,
                    to_email=target_email,
                    item_name=item["name"],
                    expiry_date=item["expiry_date"],
                    days_left=days_left,
                    purchase_date=item["purchase_date"],
                    warranty_months=item["warranty_months"],
                )
                ok = True
            except EmailSendError as exc:
                err_msg = str(exc)

            if not ok:
                logger.warning(
                    "Pending retry for email %d-day reminder on item %s: %s",
                    window,
                    item["_id"],
                    err_msg or "delivery failed",
                )
                fail_set: dict = {
                    status_field: "failed",
                    err_field: err_msg or "delivery failed",
                    attempt_field: datetime.now(timezone.utc),
                }
                if window == 7:
                    fail_set["reminder_status"] = "failed"
                    fail_set["reminder_last_error"] = err_msg or "delivery failed"
                    fail_set["reminder_last_attempt_at"] = datetime.now(timezone.utc)
                target_db.items.update_one(
                    {"_id": item["_id"]},
                    {"$set": fail_set, "$unset": {claimed_field: ""}},
                )
                summary["failed"] += 1
                summary["email"]["failed"] += 1
                continue

            sent_now = datetime.now(timezone.utc)
            done_set: dict = {
                status_field: "sent",
                sent_field: sent_now,
            }
            if window == 7:
                done_set["reminder_sent"] = True
                done_set["reminder_status"] = "sent"
                done_set["reminder_sent_at"] = sent_now

            # Skip larger unsent windows (avoid sending 30d and 7d emails together in one run)
            channel_map = ((item.get("notifications") or {}).get("email")) or {}
            for lw in larger_windows:
                lw_state = (channel_map.get(str(lw)) or {}).get("status")
                if lw_state not in ("sent", "skipped"):
                    done_set[f"notifications.email.{lw}.status"] = "skipped"

            target_db.items.update_one(
                {"_id": item["_id"]},
                {"$set": done_set, "$unset": {err_field: "", claimed_field: ""}},
            )
            summary["sent"] += 1
            summary["email"]["sent"] += 1

        prev_window = window


def run_reminder_job(
    db: Database | None = None,
    today: date | None = None,
    days_before: int | None = None,
    days_list: list[int] | None = None,
    sender=send_warranty_reminder_email,
    enable_email: bool = True,
) -> dict:
    """Send configured pre-expiry email reminders to each user's login email."""
    target_db = db if db is not None else get_db()
    ref_today = today if today is not None else date.today()
    now_utc = datetime.now(timezone.utc)
    stale_before = now_utc - timedelta(minutes=STALE_CLAIM_MINUTES)

    summary = {
        "checked": 0,
        "sent": 0,
        "failed": 0,
        "skipped": 0,
        "email": {"checked": 0, "sent": 0, "failed": 0, "skipped": 0},
    }

    for user in target_db.users.find({}):
        effective = get_effective_settings(target_db, user=user)
        user_today = today if today is not None else _today_for_tz(effective.get("tz"))
        if days_list is not None:
            windows = parse_reminder_days(days_list)
        elif days_before is not None:
            windows = [max(1, int(days_before))]
        else:
            windows = parse_reminder_days(effective["reminder_days_list"])

        if enable_email and effective["email_enabled"]:
            _run_email_for_user(
                target_db, user, effective, windows, user_today, now_utc, stale_before,
                sender, summary,
            )

    logger.info("Reminder job complete (today=%s): %s", ref_today.isoformat(), summary)
    return summary


def main() -> None:
    stop_event = threading.Event()

    def _handle_signal(signum, frame):
        logger.info("Received signal %s; shutting down worker.", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        ensure_indexes()
    except PyMongoError as exc:
        logger.warning("Could not ensure indexes on worker startup: %s", exc)

    poll_seconds = max(60, int(get_settings().reminder_poll_seconds))
    logger.info("Warranty Keeper email worker started (poll every %ds; retries when offline).", poll_seconds)

    while not stop_event.is_set():
        try:
            run_reminder_job(enable_email=True)
        except PyMongoError as exc:
            logger.error("Reminder run failed due to DB error: %s", exc)
        if stop_event.wait(timeout=poll_seconds):
            break

    close_db()
    logger.info("Worker exited cleanly.")


if __name__ == "__main__":
    main()
