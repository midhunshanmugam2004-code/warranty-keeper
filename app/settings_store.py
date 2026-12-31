from datetime import datetime, timezone

from app.config import get_settings, parse_reminder_days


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
    """Return effective notification settings for a user.

    Reminder emails are routed automatically to the user's login email (or an
    optional reminder_email override). Outgoing mail credentials are loaded solely
    from the server environment (.env), never from user settings or MongoDB.
    """
    env = get_settings()
    user_id = user.get("_id") if user else None
    doc = get_user_settings_doc(db, user_id)

    reminder_email = (doc.get("reminder_email") or (user.get("email") if user else "") or "").strip().lower()
    email_enabled = bool(doc["email_enabled"]) if "email_enabled" in doc else True

    smtp_host = (env.smtp_host or "smtp.gmail.com").strip()
    smtp_port = int(env.smtp_port or 587)
    smtp_from_name = (env.smtp_from_name or "Warranty Keeper").strip()
    smtp_user = (env.smtp_user or "").strip()
    smtp_app_password = env.smtp_app_password or ""
    smtp_configured = _is_smtp_configured(smtp_user, smtp_app_password)
    smtp_source = "env" if smtp_configured else "none"

    if doc.get("reminder_days_list"):
        reminder_days = parse_reminder_days(doc.get("reminder_days_list"))
    else:
        reminder_days = env.parsed_reminder_days

    tz = (doc.get("tz") or env.tz or "Asia/Kolkata").strip()

    return {
        "email_enabled": email_enabled,
        "reminder_email": reminder_email,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_user": smtp_user,
        "smtp_app_password": smtp_app_password,
        "smtp_from_name": smtp_from_name,
        "smtp_source": smtp_source,
        "smtp_configured": smtp_configured,
        "reminder_days_list": reminder_days,
        "reminder_days_str": ", ".join(str(d) for d in sorted(reminder_days, reverse=True)),
        "tz": tz,
    }


def save_user_settings(
    db,
    user_id,
    *,
    email_enabled: bool,
    reminder_email: str,
    reminder_days_list: list[int],
    tz: str,
) -> None:
    """Persist ONLY user notification preferences in MongoDB."""
    now = datetime.now(timezone.utc)
    db.user_settings.update_one(
        {"user_id": user_id},
        {
            "$set": {
                "user_id": user_id,
                "email_enabled": bool(email_enabled),
                "reminder_email": reminder_email.strip().lower(),
                "reminder_days_list": sorted(set(reminder_days_list)),
                "tz": tz.strip() or "Asia/Kolkata",
                "updated_at": now,
            },
            "$unset": {
                "reminder_run_hour": "",
                "reminder_run_minute": "",
                "desktop_enabled": "",
                "smtp_host": "",
                "smtp_port": "",
                "smtp_user": "",
                "smtp_from_name": "",
                "smtp_app_password_enc": "",
                "smtp_app_password": "",
            },
        },
        upsert=True,
    )
