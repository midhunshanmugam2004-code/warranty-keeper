import base64
import hashlib
import logging
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings, parse_reminder_days

logger = logging.getLogger(__name__)

DEVICE_SETTINGS_ID = "device"


def _fernet() -> Fernet:
    """Derive a Fernet encryption key from the app's SECRET_KEY."""
    secret = get_settings().secret_key.encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(b"wk-smtp-v1:" + secret).digest())
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    if not plain:
        return ""
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        logger.warning("Could not decrypt stored SMTP app password (SECRET_KEY may have changed).")
        return ""


def _is_smtp_configured(user: str, password: str) -> bool:
    return bool(
        user
        and password
        and "replace-with" not in password
        and "your-address@gmail.com" not in user
    )


def get_device_settings_doc(db) -> dict | None:
    if db is None:
        return None
    try:
        return db.app_settings.find_one({"_id": DEVICE_SETTINGS_ID})
    except Exception:
        return None


def get_effective_settings(db=None) -> dict:
    """Return effective SMTP & reminder settings (per-device MongoDB config over .env fallback)."""
    env = get_settings()
    doc = get_device_settings_doc(db) or {}

    smtp_host = (doc.get("smtp_host") or env.smtp_host or "smtp.gmail.com").strip()
    smtp_port = int(doc.get("smtp_port") or env.smtp_port or 587)
    smtp_from_name = (doc.get("smtp_from_name") or env.smtp_from_name or "Warranty Keeper").strip()

    app_smtp_user = (doc.get("smtp_user") or "").strip()
    app_smtp_pw = decrypt_secret(doc.get("smtp_app_password_enc") or "")

    if app_smtp_user and app_smtp_pw:
        smtp_user = app_smtp_user
        smtp_app_password = app_smtp_pw
        smtp_source = "app"
    elif app_smtp_user:
        smtp_user = app_smtp_user
        smtp_app_password = ""
        smtp_source = "app"
    elif _is_smtp_configured(env.smtp_user, env.smtp_app_password):
        smtp_user = env.smtp_user
        smtp_app_password = env.smtp_app_password
        smtp_source = "env"
    else:
        smtp_user = env.smtp_user
        smtp_app_password = env.smtp_app_password
        smtp_source = "none"

    if doc.get("reminder_days_list"):
        reminder_days = parse_reminder_days(doc.get("reminder_days_list"))
    else:
        reminder_days = env.parsed_reminder_days

    reminder_run_hour = int(doc["reminder_run_hour"]) if "reminder_run_hour" in doc else env.reminder_run_hour
    reminder_run_minute = int(doc["reminder_run_minute"]) if "reminder_run_minute" in doc else env.reminder_run_minute
    tz = (doc.get("tz") or env.tz or "Asia/Kolkata").strip()

    return {
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_user": smtp_user,
        "smtp_app_password": smtp_app_password,
        "smtp_from_name": smtp_from_name,
        "smtp_source": smtp_source,
        "smtp_configured": _is_smtp_configured(smtp_user, smtp_app_password),
        "has_saved_password": bool(app_smtp_pw),
        "reminder_days_list": reminder_days,
        "reminder_days_str": ", ".join(str(d) for d in sorted(reminder_days, reverse=True)),
        "reminder_run_hour": reminder_run_hour,
        "reminder_run_minute": reminder_run_minute,
        "tz": tz,
    }


def save_device_settings(
    db,
    *,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_app_password: str | None,
    smtp_from_name: str,
    reminder_days_list: list[int],
    reminder_run_hour: int,
    reminder_run_minute: int,
    tz: str,
) -> None:
    now = datetime.now(timezone.utc)
    set_doc: dict = {
        "smtp_host": smtp_host.strip(),
        "smtp_port": int(smtp_port),
        "smtp_user": smtp_user.strip(),
        "smtp_from_name": smtp_from_name.strip() or "Warranty Keeper",
        "reminder_days_list": sorted(set(reminder_days_list)),
        "reminder_run_hour": int(reminder_run_hour),
        "reminder_run_minute": int(reminder_run_minute),
        "tz": tz.strip() or "Asia/Kolkata",
        "updated_at": now,
    }
    if smtp_app_password:
        set_doc["smtp_app_password_enc"] = encrypt_secret(smtp_app_password)

    db.app_settings.update_one(
        {"_id": DEVICE_SETTINGS_ID},
        {"$set": set_doc},
        upsert=True,
    )


def clear_device_smtp_settings(db) -> None:
    db.app_settings.update_one(
        {"_id": DEVICE_SETTINGS_ID},
        {
            "$unset": {
                "smtp_host": "",
                "smtp_port": "",
                "smtp_user": "",
                "smtp_app_password_enc": "",
                "smtp_from_name": "",
            },
            "$set": {"updated_at": datetime.now(timezone.utc)},
        },
        upsert=True,
    )
