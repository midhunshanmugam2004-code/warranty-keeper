import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import get_settings
from app.db import get_db
from app.email_service import (
    EmailSendError,
    send_password_reset_code_email,
)
from app.security import (
    clear_rate_limit,
    clear_session_cookie,
    consume_rate_limit,
    create_session_cookie,
    generate_otp,
    get_client_ip,
    hash_password,
    hash_scoped_otp,
    is_locked_out,
    normalize_phone,
    otp_expiry_time,
    record_rate_limit_hit,
    resolve_info_message,
    verify_csrf_token,
    verify_password,
    verify_scoped_otp_hash,
)
from app.settings_store import get_effective_settings
from app.utils import ensure_utc
from app.web import get_current_user, render

logger = logging.getLogger(__name__)
router = APIRouter()


def _normalize_email(raw_email: str) -> str:
    validated = validate_email(raw_email.strip(), check_deliverability=False)
    return validated.normalized.lower()


def find_user_by_identifier(db, raw_identifier: str) -> dict | None:
    """Look up a user by email address or mobile number."""
    ident = raw_identifier.strip()
    if not ident:
        return None
    if "@" in ident:
        return db.users.find_one({"email": ident.lower()})
    parsed = normalize_phone(ident)
    if not parsed:
        return None
    _, digits = parsed
    user = db.users.find_one({"phone_digits": digits})
    if user:
        return user
    # Match a 10-digit local number uniquely against a country-prefixed number
    if len(digits) == 10:
        matches = list(db.users.find({"phone_local_10": digits}).limit(2))
        if len(matches) == 1:
            return matches[0]
        if not matches:
            legacy_re = re.compile(rf"{re.escape(digits)}$")
            legacy_matches = list(db.users.find({"phone_digits": legacy_re}).limit(2))
            if len(legacy_matches) == 1:
                return legacy_matches[0]
    return None


@router.get("/signup")
def signup_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "auth_signup.html")


@router.post("/signup")
def signup_submit(
    request: Request,
    name: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: str = Form(""),
):
    clean_name = name.strip()
    raw_phone = phone.strip()
    form_ctx = {"name": clean_name, "email": email, "phone": raw_phone}

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    settings = get_settings()
    db = get_db()
    client_ip = get_client_ip(request)
    if not consume_rate_limit(
        db,
        "signup_ip",
        client_ip,
        limit=settings.rate_limit_max_requests,
        window_seconds=settings.rate_limit_window_seconds,
    ):
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Too many signup requests. Please try again later."},
            status_code=429,
        )

    if not clean_name or len(clean_name) > 80:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Please enter your name (max 80 characters)."},
            status_code=400,
        )

    try:
        clean_email = _normalize_email(email)
    except EmailNotValidError:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Please enter a valid email address."},
            status_code=400,
        )
    form_ctx["email"] = clean_email

    phone_display: str | None = None
    phone_digits: str | None = None
    if raw_phone:
        parsed_phone = normalize_phone(raw_phone)
        if not parsed_phone:
            return render(
                request,
                "auth_signup.html",
                {**form_ctx, "error": "Enter a valid mobile number (7 to 15 digits) or leave it blank."},
                status_code=400,
            )
        phone_display, phone_digits = parsed_phone

    if len(password) < 8:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Password must be at least 8 characters long."},
            status_code=400,
        )

    if password != confirm_password:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Passwords do not match."},
            status_code=400,
        )

    now = datetime.now(timezone.utc)
    existing = db.users.find_one({"email": clean_email})
    if existing:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "An account with that email already exists. Please log in."},
            status_code=409,
        )

    if phone_digits:
        phone_owner = db.users.find_one({"phone_digits": phone_digits})
        if phone_owner:
            return render(
                request,
                "auth_signup.html",
                {**form_ctx, "error": "That mobile number is already linked to another account."},
                status_code=409,
            )

    new_doc: dict = {
        "name": clean_name,
        "email": clean_email,
        "password_hash": hash_password(password),
        "is_verified": True,
        "verified_at": now,
        "session_version": 0,
        "created_at": now,
        "updated_at": now,
    }
    if phone_digits:
        new_doc["phone"] = phone_display
        new_doc["phone_digits"] = phone_digits
        if len(phone_digits) >= 10:
            new_doc["phone_local_10"] = phone_digits[-10:]

    try:
        result = db.users.insert_one(new_doc)
    except DuplicateKeyError:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "That email or mobile number is already registered."},
            status_code=409,
        )

    response = RedirectResponse("/", status_code=303)
    create_session_cookie(response, str(result.inserted_id), 0)
    return response


@router.get("/verify")
def verify_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    return RedirectResponse("/login?info=already_verified", status_code=303)


@router.get("/login")
def login_page(request: Request, info: str = ""):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "auth_login.html", {"info": resolve_info_message(info)})


@router.post("/login")
def login_submit(
    request: Request,
    identifier: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = (identifier or email).strip()
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_login.html",
            {"identifier": raw_ident, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    settings = get_settings()
    db = get_db()
    client_ip = get_client_ip(request)
    lock_key = f"{client_ip}:{raw_ident.lower()}"
    window_seconds = settings.login_lockout_minutes * 60

    if is_locked_out(db, "login_fail", lock_key, max_attempts=settings.login_max_attempts) or is_locked_out(
        db, "login_fail_ip", client_ip, max_attempts=settings.login_max_attempts * 2
    ):
        return render(
            request,
            "auth_login.html",
            {
                "identifier": raw_ident,
                "error": f"Too many failed login attempts. Please wait {settings.login_lockout_minutes} minutes and try again.",
            },
            status_code=429,
        )

    user = find_user_by_identifier(db, raw_ident)
    if not user or not verify_password(password, user.get("password_hash", "")):
        record_rate_limit_hit(db, "login_fail", lock_key, window_seconds)
        record_rate_limit_hit(db, "login_fail_ip", client_ip, window_seconds)
        return render(
            request,
            "auth_login.html",
            {"identifier": raw_ident, "error": "Invalid email/mobile number or password."},
            status_code=401,
        )

    clear_rate_limit(db, "login_fail", lock_key)

    # Auto-activate legacy unverified accounts from before OTP verification was removed
    if not user.get("is_verified"):
        now = datetime.now(timezone.utc)
        db.users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {"is_verified": True, "verified_at": now, "updated_at": now},
                "$unset": {
                    "verification_code_hash": "",
                    "verification_expires_at": "",
                    "verification_attempts": "",
                },
            },
        )

    response = RedirectResponse("/", status_code=303)
    create_session_cookie(response, str(user["_id"]), int(user.get("session_version", 0)))
    return response


@router.get("/forgot-password")
def forgot_password_page(request: Request, info: str = ""):
    if get_current_user(request):
        return RedirectResponse("/profile", status_code=303)
    return render(request, "auth_forgot.html", {"info": resolve_info_message(info)})


@router.post("/forgot-password")
def forgot_password_submit(
    request: Request,
    identifier: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = identifier.strip()
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_forgot.html",
            {"identifier": raw_ident, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    if not raw_ident:
        return render(
            request,
            "auth_forgot.html",
            {"error": "Enter your registered email address or mobile number."},
            status_code=400,
        )

    settings = get_settings()
    db = get_db()
    client_ip = get_client_ip(request)
    if not consume_rate_limit(
        db,
        "forgot_ip",
        client_ip,
        limit=settings.rate_limit_max_requests,
        window_seconds=settings.rate_limit_window_seconds,
    ):
        return render(
            request,
            "auth_forgot.html",
            {"identifier": raw_ident, "error": "Too many reset requests. Please try again later."},
            status_code=429,
        )

    user = find_user_by_identifier(db, raw_ident)
    if user:
        now = datetime.now(timezone.utc)
        sent_at = ensure_utc(user.get("reset_sent_at"))
        cooldown = timedelta(seconds=settings.otp_resend_cooldown_seconds)
        if not sent_at or (now - sent_at) >= cooldown:
            code = generate_otp()
            db.users.update_one(
                {"_id": user["_id"]},
                {
                    "$set": {
                        "reset_code_hash": hash_scoped_otp("reset", user["email"], code),
                        "reset_expires_at": otp_expiry_time(),
                        "reset_attempts": 0,
                        "reset_sent_at": now,
                        "updated_at": now,
                    }
                },
            )
            effective_smtp = get_effective_settings(db)
            try:
                send_password_reset_code_email(
                    user["email"],
                    code,
                    settings.otp_expire_minutes,
                    smtp_config=effective_smtp,
                )
            except EmailSendError as exc:
                logger.warning("Password reset email failed for %s: %s", user["email"], exc)

    return RedirectResponse(
        f"/reset-password?identifier={quote_plus(raw_ident)}&info=reset_sent",
        status_code=303,
    )


@router.get("/reset-password")
def reset_password_page(request: Request, identifier: str = "", info: str = ""):
    if get_current_user(request):
        return RedirectResponse("/profile", status_code=303)
    return render(
        request,
        "auth_reset.html",
        {"identifier": identifier.strip(), "info": resolve_info_message(info)},
    )


@router.post("/reset-password")
def reset_password_submit(
    request: Request,
    identifier: str = Form(""),
    code: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = identifier.strip()
    form_ctx = {"identifier": raw_ident}

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    clean_code = code.strip()
    if not (len(clean_code) == 6 and clean_code.isdigit()):
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "Enter the 6-digit numeric reset code."},
            status_code=400,
        )

    if len(new_password) < 8:
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "New password must be at least 8 characters long."},
            status_code=400,
        )

    if new_password != confirm_password:
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "New passwords do not match."},
            status_code=400,
        )

    settings = get_settings()
    db = get_db()
    client_ip = get_client_ip(request)
    if not consume_rate_limit(
        db,
        "reset_ip",
        client_ip,
        limit=settings.rate_limit_max_requests,
        window_seconds=settings.rate_limit_window_seconds,
    ):
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "Too many reset attempts. Please try again later."},
            status_code=429,
        )

    user = find_user_by_identifier(db, raw_ident)
    if not user or not user.get("reset_code_hash"):
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "Invalid or expired reset code."},
            status_code=400,
        )

    now = datetime.now(timezone.utc)
    expires_at = ensure_utc(user.get("reset_expires_at"))
    attempts = int(user.get("reset_attempts", 0))

    if attempts >= settings.otp_max_attempts:
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "Too many incorrect attempts. Please request a new reset code."},
            status_code=429,
        )

    if not expires_at or now > expires_at:
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "This reset code has expired. Please request a new code."},
            status_code=400,
        )

    expected_hash = user.get("reset_code_hash", "")
    if not verify_scoped_otp_hash("reset", user["email"], clean_code, expected_hash):
        updated = db.users.find_one_and_update(
            {
                "_id": user["_id"],
                "$or": [
                    {"reset_attempts": {"$lt": settings.otp_max_attempts}},
                    {"reset_attempts": {"$exists": False}},
                ],
            },
            {"$inc": {"reset_attempts": 1}, "$set": {"updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            return render(
                request,
                "auth_reset.html",
                {**form_ctx, "error": "Too many incorrect attempts. Please request a new reset code."},
                status_code=429,
            )
        new_attempts = int(updated.get("reset_attempts", attempts + 1))
        remaining = max(0, settings.otp_max_attempts - new_attempts)
        if remaining == 0:
            msg = "Too many incorrect attempts. Please request a new reset code."
            status_code = 429
        else:
            msg = f"Incorrect reset code. {remaining} attempt{'s' if remaining != 1 else ''} remaining."
            status_code = 400
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": msg},
            status_code=status_code,
        )

    consumed = db.users.find_one_and_update(
        {
            "_id": user["_id"],
            "reset_code_hash": expected_hash,
            "reset_attempts": {"$lt": settings.otp_max_attempts},
        },
        {
            "$set": {"password_hash": hash_password(new_password), "is_verified": True, "updated_at": now},
            "$inc": {"session_version": 1},
            "$unset": {
                "reset_code_hash": "",
                "reset_expires_at": "",
                "reset_attempts": "",
            },
        },
        return_document=ReturnDocument.AFTER,
    )
    if not consumed:
        return render(
            request,
            "auth_reset.html",
            {**form_ctx, "error": "This reset code is no longer valid. Please request a new code."},
            status_code=429,
        )

    return RedirectResponse("/login?info=password_updated", status_code=303)


@router.post("/logout")
def logout_submit(request: Request, csrf_token: str = Form("")):
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "error.html",
            {"status_code": 403, "message": "Invalid or expired form token."},
            status_code=403,
        )
    user = get_current_user(request)
    if user:
        get_db().users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"session_version": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
        )
    response = RedirectResponse("/login?info=logged_out", status_code=303)
    clear_session_cookie(response)
    return response
