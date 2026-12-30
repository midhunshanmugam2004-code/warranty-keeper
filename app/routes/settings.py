import ipaddress
import logging
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app.config import parse_reminder_days
from app.db import get_db
from app.email_service import EmailSendError, send_test_email
from app.security import consume_rate_limit, resolve_info_message, verify_csrf_token
from app.settings_store import (
    clear_device_smtp_settings,
    get_effective_settings,
    save_device_settings,
)
from app.web import get_current_user, render

logger = logging.getLogger(__name__)
router = APIRouter()

_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,118}[A-Za-z0-9])?$")
_BLOCKED_HOSTS = {
    "localhost",
    "mongodb",
    "warranty-keeper-mongodb",
    "metadata.google.internal",
}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".svc", ".cluster.local")


def _is_safe_smtp_host(host: str) -> bool:
    """Reject empty, malformed, loopback, private, link-local, and internal cluster SMTP hosts (SSRF guard)."""
    candidate = host.strip().lower().rstrip(".")
    if not candidate or not _HOST_RE.match(candidate):
        return False
    if candidate in _BLOCKED_HOSTS or candidate.endswith(_BLOCKED_SUFFIXES):
        return False
    # Reject IP literals pointing to non-global addresses (loopback, RFC1918, link-local, metadata, etc.)
    try:
        ip = ipaddress.ip_address(candidate)
        return ip.is_global
    except ValueError:
        # Must be a multi-label public domain name (e.g. smtp.gmail.com)
        return "." in candidate


def _settings_context(user: dict, db, **extra) -> dict:
    effective = get_effective_settings(db)
    ctx = {
        "user_profile": user,
        "cfg": effective,
    }
    ctx.update(extra)
    return ctx


@router.get("/settings")
def settings_page(request: Request, info: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    return render(
        request,
        "settings.html",
        _settings_context(user, get_db(), info=resolve_info_message(info)),
    )


@router.post("/settings")
def save_settings_submit(
    request: Request,
    smtp_host: str = Form("smtp.gmail.com"),
    smtp_port: str = Form("587"),
    smtp_user: str = Form(""),
    smtp_app_password: str = Form(""),
    smtp_from_name: str = Form("Warranty Keeper"),
    reminder_days_list: str = Form("30, 7"),
    reminder_run_hour: str = Form("9"),
    reminder_run_minute: str = Form("0"),
    tz: str = Form("Asia/Kolkata"),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    db = get_db()
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Invalid or expired form token. Please try again."),
            status_code=403,
        )

    clean_host = smtp_host.strip()
    if not _is_safe_smtp_host(clean_host):
        return render(
            request,
            "settings.html",
            _settings_context(
                user,
                db,
                error="Enter a valid public SMTP hostname (e.g. smtp.gmail.com). Local/private hosts are blocked.",
            ),
            status_code=400,
        )

    try:
        port_num = int(smtp_port.strip())
        if not (1 <= port_num <= 65535):
            raise ValueError()
    except ValueError:
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="SMTP port must be a number between 1 and 65535 (usually 587)."),
            status_code=400,
        )

    clean_smtp_user = smtp_user.strip()
    if clean_smtp_user:
        try:
            clean_smtp_user = validate_email(clean_smtp_user, check_deliverability=False).normalized.lower()
        except EmailNotValidError:
            return render(
                request,
                "settings.html",
                _settings_context(user, db, error="Enter a valid sender email address or leave it blank."),
                status_code=400,
            )

    clean_from_name = smtp_from_name.replace("\r", " ").replace("\n", " ").strip()[:80] or "Warranty Keeper"

    try:
        hour_num = int(reminder_run_hour.strip())
        minute_num = int(reminder_run_minute.strip())
        if not (0 <= hour_num <= 23 and 0 <= minute_num <= 59):
            raise ValueError()
    except ValueError:
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Daily check time must have hour 0–23 and minute 0–59."),
            status_code=400,
        )

    clean_tz = tz.strip() or "Asia/Kolkata"
    try:
        ZoneInfo(clean_tz)
    except (ZoneInfoNotFoundError, ValueError):
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Enter a valid IANA timezone (e.g. Asia/Kolkata, UTC, America/New_York)."),
            status_code=400,
        )

    parsed_days = parse_reminder_days(reminder_days_list)
    clean_password = smtp_app_password.replace(" ", "").strip() or None

    save_device_settings(
        db,
        smtp_host=clean_host,
        smtp_port=port_num,
        smtp_user=clean_smtp_user,
        smtp_app_password=clean_password,
        smtp_from_name=clean_from_name,
        reminder_days_list=parsed_days,
        reminder_run_hour=hour_num,
        reminder_run_minute=minute_num,
        tz=clean_tz,
    )
    return RedirectResponse("/settings?info=settings_saved", status_code=303)


@router.post("/settings/test-email")
def test_email_submit(request: Request, csrf_token: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    db = get_db()
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Invalid or expired form token. Please try again."),
            status_code=403,
        )

    if not consume_rate_limit(db, "test_email", str(user["_id"]), limit=5, window_seconds=300):
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Too many test emails sent recently. Please wait a few minutes."),
            status_code=429,
        )

    effective = get_effective_settings(db)
    if not _is_safe_smtp_host(effective["smtp_host"]):
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Configured SMTP host is blocked for security."),
            status_code=400,
        )

    try:
        send_test_email(
            to_email=user["email"],
            smtp_config=effective,
            reminder_days_str=effective["reminder_days_str"],
        )
    except EmailSendError as exc:
        logger.warning("Test email failed for %s: %s", user["email"], exc)
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error=f"Could not send test email: {exc}"),
            status_code=502,
        )

    return RedirectResponse("/settings?info=test_email_sent", status_code=303)


@router.post("/settings/reset-smtp")
def reset_smtp_submit(request: Request, csrf_token: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    db = get_db()
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "settings.html",
            _settings_context(user, db, error="Invalid or expired form token. Please try again."),
            status_code=403,
        )

    clear_device_smtp_settings(db)
    return RedirectResponse("/settings?info=smtp_reset", status_code=303)
