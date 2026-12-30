import inspect
import logging
import signal
import threading
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from pymongo import ReturnDocument
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import parse_reminder_days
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


def _call_sender(sender, *, smtp_config: dict | None, reminder_window: int, **kwargs) -> None:
    """Invoke sender while staying compatible with minimal mock senders in tests."""
    sig = inspect.signature(sender)
    params = sig.parameters
    has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_varkw or "reminder_window" in params:
        kwargs["reminder_window"] = reminder_window
    if (has_varkw or "smtp_config" in params) and smtp_config is not None:
        kwargs["smtp_config"] = smtp_config
    sender(**kwargs)


def run_reminder_job(
    db: Database | None = None,
    today: date | None = None,
    days_before: int | None = None,
    days_list: list[int] | None = None,
    sender=send_warranty_reminder_email,
) -> dict:
    """Send due warranty reminders for each configured lead window (default: 7 and 30 days).

    Windows are processed smallest-first (e.g. 7, then 30). If an item is already within the
    7-day window and has never received a 30-day reminder, we send only the urgent 7-day
    reminder and mark the 30-day reminder as skipped so users never receive duplicate emails
    in the same run.
    """
    target_db = db if db is not None else get_db()
    effective = get_effective_settings(target_db)
    ref_today = today if today is not None else date.today()

    if days_list is not None:
        windows = parse_reminder_days(days_list)
    elif days_before is not None:
        windows = [max(1, int(days_before))]
    else:
        windows = parse_reminder_days(effective["reminder_days_list"])

    smtp_config = effective if sender is send_warranty_reminder_email else None
    now_utc = datetime.now(timezone.utc)
    stale_before = now_utc - timedelta(minutes=STALE_CLAIM_MINUTES)

    summary = {"checked": 0, "sent": 0, "failed": 0, "skipped": 0}
    prev_window: int | None = None

    for window in windows:
        cutoff_iso = (ref_today + timedelta(days=window)).isoformat()
        status_field = f"reminders.{window}.status"
        claimed_field = f"reminders.{window}.claimed_at"
        sent_field = f"reminders.{window}.sent_at"
        err_field = f"reminders.{window}.last_error"
        attempt_field = f"reminders.{window}.last_attempt_at"
        larger_windows = [w for w in windows if w > window]

        attempted_ids = []
        while True:
            expiry_filter: dict = {"$lte": cutoff_iso}
            if prev_window is not None:
                # Items closer than or inside the previous smaller window are handled there.
                prev_cutoff_iso = (ref_today + timedelta(days=prev_window)).isoformat()
                expiry_filter["$gt"] = prev_cutoff_iso

            and_clauses: list[dict] = [
                {"expiry_date": expiry_filter},
                {
                    "$or": [
                        {status_field: {"$in": ["pending", "failed", None]}},
                        {status_field: {"$exists": False}},
                        {
                            status_field: "sending",
                            claimed_field: {"$lte": stale_before},
                        },
                    ]
                },
            ]
            # Legacy compatibility: skip 7-day reminder if old reminder_sent=True was already sent.
            if window == 7:
                and_clauses.append({"reminder_sent": {"$ne": True}})

            query: dict = {"$and": and_clauses}
            if attempted_ids:
                query["_id"] = {"$nin": attempted_ids}

            item = target_db.items.find_one_and_update(
                query,
                {
                    "$set": {
                        status_field: "sending",
                        claimed_field: now_utc,
                    }
                },
                sort=[("expiry_date", 1)],
                return_document=ReturnDocument.AFTER,
            )
            if not item:
                break

            attempted_ids.append(item["_id"])
            summary["checked"] += 1
            user = target_db.users.find_one({"_id": item["user_id"]})
            if not user:
                logger.warning("Skipping item %s (window=%dd): owner missing", item["_id"], window)
                target_db.items.update_one(
                    {"_id": item["_id"]},
                    {"$set": {status_field: "skipped"}},
                )
                summary["skipped"] += 1
                continue

            days_left = compute_days_left(item["expiry_date"], today=ref_today)
            try:
                _call_sender(
                    sender,
                    smtp_config=smtp_config,
                    reminder_window=window,
                    to_email=user["email"],
                    item_name=item["name"],
                    expiry_date=item["expiry_date"],
                    days_left=days_left,
                    purchase_date=item["purchase_date"],
                    warranty_months=item["warranty_months"],
                )
            except EmailSendError as exc:
                logger.error(
                    "Failed %d-day reminder for item %s (%s): %s",
                    window,
                    item["_id"],
                    user["email"],
                    exc,
                )
                fail_set: dict = {
                    status_field: "failed",
                    err_field: str(exc),
                    attempt_field: datetime.now(timezone.utc),
                }
                if window == 7:
                    fail_set["reminder_status"] = "failed"
                    fail_set["reminder_last_error"] = str(exc)
                    fail_set["reminder_last_attempt_at"] = datetime.now(timezone.utc)
                target_db.items.update_one({"_id": item["_id"]}, {"$set": fail_set})
                summary["failed"] += 1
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

            # Skip any larger unsent windows (e.g. skip 30d when 7d is already sent)
            existing_reminders = item.get("reminders") or {}
            for lw in larger_windows:
                lw_state = (existing_reminders.get(str(lw)) or {}).get("status")
                if lw_state not in ("sent", "skipped"):
                    done_set[f"reminders.{lw}.status"] = "skipped"

            unset_doc: dict = {err_field: "", claimed_field: ""}
            if window == 7:
                unset_doc["reminder_last_error"] = ""
                unset_doc["reminder_claimed_at"] = ""

            target_db.items.update_one(
                {"_id": item["_id"]},
                {"$set": done_set, "$unset": unset_doc},
            )
            summary["sent"] += 1

        prev_window = window

    logger.info("Reminder job complete (windows=%s, today=%s): %s", windows, ref_today.isoformat(), summary)
    return summary


def seconds_until_next_run(hour: int, minute: int, tz_name: str, now_dt: datetime | None = None) -> float:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    now = now_dt.astimezone(tz) if now_dt else datetime.now(tz)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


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

    effective = get_effective_settings(get_db())
    logger.info(
        "Warranty Keeper worker started (windows=%s, daily=%02d:%02d %s, smtp_configured=%s)",
        effective["reminder_days_list"],
        effective["reminder_run_hour"],
        effective["reminder_run_minute"],
        effective["tz"],
        effective["smtp_configured"],
    )

    # Catch-up run immediately on startup for any reminders missed while device was off
    try:
        run_reminder_job()
    except PyMongoError as exc:
        logger.error("Startup reminder run failed due to DB error: %s", exc)

    while not stop_event.is_set():
        effective = get_effective_settings(get_db())
        wait_seconds = seconds_until_next_run(
            effective["reminder_run_hour"],
            effective["reminder_run_minute"],
            effective["tz"],
        )
        logger.info(
            "Next daily reminder run in %.0f seconds (windows=%s).",
            wait_seconds,
            effective["reminder_days_list"],
        )
        if stop_event.wait(timeout=wait_seconds):
            break
        try:
            run_reminder_job()
        except PyMongoError as exc:
            logger.error("Daily reminder run failed due to DB error: %s", exc)

    close_db()
    logger.info("Worker exited cleanly.")


if __name__ == "__main__":
    main()
