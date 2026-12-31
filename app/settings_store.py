from datetime import datetime, timezone

from app.config import get_settings, parse_reminder_days
from app.secret_store import get_smtp_app_password


def _is_smtp_configured(user: str, password: str) -> bool:
    return bool(
        user
        and password
        and "replace-with" not in password
        and "your-address@gmail.com" not in user
    )


def get_user_settings_doc(db, user_id) -> dict:
    if db is None or user_id is None:
        return {}
    try:
        doc = db.user_settings.find_one({"user_id": user_id})
        if doc:
            return doc
    except Exception:
        pass
    return {}


def get_effective_settings(db=None, user: dict | None = None) -> dict:
    """Return effective notification & SMTP settings for a user.

    SMTP app password is read ONLY from the OS keyring (via app.secret_store),
    never from MongoDB. Non-secret settings live in db.user_settings with .env fallback.
    """
    env = get_settings()
    user_id = user.get("_id") if user else None
    doc = get_user_settings_doc(db, user_id)

    smtp_host = (doc.get("smtp_host") or env.smtp_host or "smtp.gmail.com").strip()
    smtp_port = int(doc.get("smtp_port") or env.smtp_port or 587)
    smtp_from_name = (doc.get("smtp_from_name") or env.smtp_from_name or "Warranty Keeper").strip()

    reminder_email = (doc.get("reminder_email") or (user.get("email") if user else "") or "").strip().lower()
    email_enabled = bool(doc["email_enabled"]) if "email_enabled" in doc else True
    desktop_enabled = bool(doc["desktop_enabled"]) if "desktop_enabled" in doc else True

    user_smtp_user = (doc.get("smtp_user") or "").strip().lower()
    keyring_pw = get_smtp_app_password(str(user_id)) if user_id else ""

    if keyring_pw and (reminder_email or user_smtp_user):
        smtp_user = reminder_email or user_smtp_user
        smtp_app_password = keyring_pw
        smtp_source = "keyring"
    elif keyring_pw and env.smtp_user:
        smtp_user = env.smtp_user
        smtp_app_password = keyring_pw
        smtp_source = "keyring"
    elif _is_smtp_configured(env.smtp_user, env.smtp_app_password):
        smtp_user = env.smtp_user
        smtp_app_password = env.smtp_app_password
        smtp_source = "env"
    else:
        smtp_user = reminder_email or user_smtp_user or env.smtp_user
        smtp_app_password = ""
        smtp_source = "none"

    if doc.get("reminder_days_list"):
        reminder_days = parse_reminder_days(doc.get("reminder_days_list"))
    else:
        reminder_days = env.parsed_reminder_days

    reminder_run_hour = int(doc["reminder_run_hour"]) if "reminder_run_hour" in doc else env.reminder_run_hour
    reminder_run_minute = int(doc["reminder_run_minute"]) if "reminder_run_minute" in doc else env.reminder_run_minute
    tz = (doc.get("tz") or env.tz or "Asia/Kolkata").strip()

    return {
        "email_enabled": email_enabled,
        "desktop_enabled": desktop_enabled,
        "reminder_email": reminder_email,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_user": smtp_user,
        "smtp_app_password": smtp_app_password,
        "smtp_from_name": smtp_from_name,
        "smtp_source": smtp_source,
        "smtp_configured": _is_smtp_configured(smtp_user, smtp_app_password),
        "has_saved_password": bool(keyring_pw),
        "reminder_days_list": reminder_days,
        "reminder_days_str": ", ".join(str(d) for d in sorted(reminder_days, reverse=True)),
        "reminder_run_hour": reminder_run_hour,
        "reminder_run_minute": reminder_run_minute,
        "tz": tz,
    }


def save_user_settings(
    db,
    user_id,
    *,
    email_enabled: bool,
    desktop_enabled: bool,
    reminder_email: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_from_name: str,
    reminder_days_list: list[int],
    reminder_run_hour: int,
    reminder_run_minute: int,
    tz: str,
) -> None:
    """Persist ONLY non-secret preferences in MongoDB (never store SMTP password here)."""
    now = datetime.now(timezone.utc)
    db.user_settings.update_one(
        {"user_id": user_id},
        {
            "$set": {
                "user_id": user_id,
                "email_enabled": bool(email_enabled),
                "desktop_enabled": bool(desktop_enabled),
                "reminder_email": reminder_email.strip().lower(),
                "smtp_host": smtp_host.strip(),
                "smtp_port": int(smtp_port),
                "smtp_user": smtp_user.strip().lower(),
                "smtp_from_name": smtp_from_name.strip() or "Warranty Keeper",
                "reminder_days_list": sorted(set(reminder_days_list)),
                "reminder_run_hour": int(reminder_run_hour),
                "reminder_run_minute": int(reminder_run_minute),
                "tz": tz.strip() or "Asia/Kolkata",
                "updated_at": now,
            },
            "$unset": {"smtp_app_password_enc": "", "smtp_app_password": ""},
        },
        upsert=True,
    )


def clear_user_smtp_metadata(db, user_id) -> None:
    db.user_settings.update_one(
        {"user_id": user_id},
        {
            "$unset": {
                "smtp_host": "",
                "smtp_port": "",
                "smtp_user": "",
                "smtp_from_name": "",
                "smtp_app_password_enc": "",
                "smtp_app_password": "",
            },
            "$set": {"updated_at": datetime.now(timezone.utc)},
        },
        upsert=True,
    )
