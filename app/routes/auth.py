import logging
from datetime import datetime, timedelta, timezone

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from pymongo.errors import DuplicateKeyError

from app.config import get_settings
from app.db import get_db
from app.email_service import EmailSendError, send_otp_email
from app.security import (
    clear_rate_limit,
    clear_session_cookie,
    consume_rate_limit,
    create_session_cookie,
    generate_otp,
    get_client_ip,
    hash_otp,
    hash_password,
    is_locked_out,
    normalize_otp,
    record_rate_limit_hit,
    resolve_info_message,
    verify_csrf_token,
    verify_otp,
    verify_password,
)
from app.settings_store import get_effective_settings
from app.web import get_current_user, render

logger = logging.getLogger(__name__)
router = APIRouter()


def _parse_email(raw_email: str) -> str:
    """Validate and normalize an email address. Raises ValueError if invalid."""
    ident = (raw_email or "").strip()
    if not ident:
        raise ValueError("Please enter your email address.")
    try:
        return validate_email(ident, check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise ValueError("Please enter a valid email address.") from exc


def find_user_by_identifier(db, raw_identifier: str) -> dict | None:
    """Look up a user by email address."""
    ident = (raw_identifier or "").strip().lower()
    if not ident or "@" not in ident:
        return None
    return db.users.find_one({"email": ident})


@router.get("/signup")
def signup_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "auth_signup.html")


@router.post("/signup")
def signup_submit(
    request: Request,
    name: str = Form(""),
    identifier: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    keep_signed_in: str = Form(""),
    csrf_token: str = Form(""),
):
    clean_name = name.strip()
    raw_ident = (email or identifier).strip()
    keep = keep_signed_in.lower() in ("1", "true", "on", "yes")
    form_ctx = {"name": clean_name, "identifier": raw_ident, "email": raw_ident, "keep_signed_in": keep}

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

    if len(clean_name) > 80:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "Name must be 80 characters or fewer."},
            status_code=400,
        )

    try:
        clean_email = _parse_email(raw_ident)
    except ValueError as exc:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": str(exc)},
            status_code=400,
        )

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

    if db.users.find_one({"email": clean_email}):
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "An account with that email already exists. Please sign in."},
            status_code=409,
        )

    now = datetime.now(timezone.utc)
    display_name = clean_name or clean_email.split("@", 1)[0]

    new_doc: dict = {
        "name": display_name,
        "email": clean_email,
        "password_hash": hash_password(password),
        "is_verified": True,
        "keep_signed_in": keep,
        "session_version": 0,
        "created_at": now,
        "updated_at": now,
    }

    try:
        result = db.users.insert_one(new_doc)
    except DuplicateKeyError:
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "An account with that email already exists."},
            status_code=409,
        )

    response = RedirectResponse("/", status_code=303)
    create_session_cookie(response, str(result.inserted_id), 0, keep_signed_in=keep)
    return response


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
    keep_signed_in: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = (identifier or email).strip()
    keep = keep_signed_in.lower() in ("1", "true", "on", "yes")
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_login.html",
            {"identifier": raw_ident, "keep_signed_in": keep, "error": "Invalid or expired form token. Please try again."},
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
                "keep_signed_in": keep,
                "error": f"Too many failed sign-in attempts. Please wait {settings.login_lockout_minutes} minutes.",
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
            {"identifier": raw_ident, "keep_signed_in": keep, "error": "Invalid email address or password."},
            status_code=401,
        )

    clear_rate_limit(db, "login_fail", lock_key)

    db.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"is_verified": True, "keep_signed_in": keep, "updated_at": datetime.now(timezone.utc)}},
    )

    response = RedirectResponse("/", status_code=303)
    create_session_cookie(response, str(user["_id"]), int(user.get("session_version", 0)), keep_signed_in=keep)
    return response


@router.get("/forgot-password")
def forgot_password_page(request: Request, info: str = "", step: str = "request", identifier: str = ""):
    if get_current_user(request):
        return RedirectResponse("/profile", status_code=303)
    active_step = "verify" if step == "verify" else "request"
    return render(
        request,
        "auth_forgot.html",
        {
            "step": active_step,
            "identifier": identifier.strip(),
            "info": resolve_info_message(info),
        },
    )


@router.post("/forgot-password")
def forgot_password_request_otp(
    request: Request,
    identifier: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = identifier.strip()
    form_ctx = {"identifier": raw_ident, "step": "request"}

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    if not raw_ident:
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Enter your registered email address."},
            status_code=400,
        )

    settings = get_settings()
    db = get_db()
    client_ip = get_client_ip(request)
    if not consume_rate_limit(
        db,
        "forgot_otp_ip",
        client_ip,
        limit=settings.rate_limit_max_requests,
        window_seconds=settings.rate_limit_window_seconds,
    ):
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Too many OTP requests. Please try again later."},
            status_code=429,
        )

    effective_env = get_effective_settings(db, user=None)
    if not effective_env.get("smtp_configured"):
        return render(
            request,
            "auth_forgot.html",
            {
                **form_ctx,
                "error": (
                    "Outgoing email is not configured on this computer yet. "
                    "Set SMTP_USER and SMTP_APP_PASSWORD in .env to send OTP codes."
                ),
            },
            status_code=503,
        )

    user = find_user_by_identifier(db, raw_ident)
    if not user:
        # Avoid leaking which emails/phones exist
        return render(
            request,
            "auth_forgot.html",
            {
                "step": "verify",
                "identifier": raw_ident,
                "info": resolve_info_message("otp_sent"),
            },
        )

    effective = get_effective_settings(db, user=user)
    target_email = (effective.get("reminder_email") or user.get("email") or "").strip().lower()
    if not target_email:
        return render(
            request,
            "auth_forgot.html",
            {
                **form_ctx,
                "error": "No email address is linked to this account.",
            },
            status_code=400,
        )

    now = datetime.now(timezone.utc)
    otp_id = f"reset:{user['_id']}"
    existing = db.otp_codes.find_one({"_id": otp_id})
    if existing:
        sent_at = existing.get("created_at")
        if sent_at is not None and sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=timezone.utc)
        if sent_at and (now - sent_at).total_seconds() < settings.otp_resend_cooldown_seconds:
            wait_sec = max(1, int(settings.otp_resend_cooldown_seconds - (now - sent_at).total_seconds()))
            return render(
                request,
                "auth_forgot.html",
                {
                    "step": "verify",
                    "identifier": raw_ident,
                    "error": f"Please wait {wait_sec} seconds before requesting another OTP.",
                },
                status_code=429,
            )

    otp_code = generate_otp()
    expires_at = now + timedelta(minutes=settings.otp_expire_minutes)
    db.otp_codes.replace_one(
        {"_id": otp_id},
        {
            "_id": otp_id,
            "user_id": user["_id"],
            "email": target_email,
            "otp_hash": hash_otp(otp_code),
            "attempts": 0,
            "max_attempts": settings.otp_max_attempts,
            "created_at": now,
            "expires_at": expires_at,
        },
        upsert=True,
    )

    try:
        send_otp_email(
            to_email=target_email,
            otp_code=otp_code,
            expire_minutes=settings.otp_expire_minutes,
            purpose="password reset",
            smtp_config=effective,
        )
    except EmailSendError as exc:
        db.otp_codes.delete_one({"_id": otp_id})
        logger.warning("Failed to send password reset OTP for user %s: %s", user["_id"], exc)
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": f"Could not send OTP email: {exc}"},
            status_code=502,
        )

    return render(
        request,
        "auth_forgot.html",
        {
            "step": "verify",
            "identifier": raw_ident,
            "info": resolve_info_message("otp_sent"),
        },
    )


@router.post("/forgot-password/verify")
def forgot_password_verify_otp(
    request: Request,
    identifier: str = Form(""),
    otp_code: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = identifier.strip()
    form_ctx = {"identifier": raw_ident, "step": "verify"}

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    settings = get_settings()
    db = get_db()
    client_ip = get_client_ip(request)
    lock_key = f"otp:{client_ip}:{raw_ident.lower()}"
    window_seconds = settings.login_lockout_minutes * 60

    if is_locked_out(db, "otp_verify_fail", lock_key, max_attempts=settings.login_max_attempts):
        return render(
            request,
            "auth_forgot.html",
            {
                **form_ctx,
                "error": f"Too many invalid OTP attempts. Please wait {settings.login_lockout_minutes} minutes.",
            },
            status_code=429,
        )

    if len(new_password) < 8:
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "New password must be at least 8 characters long."},
            status_code=400,
        )

    if new_password != confirm_password:
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "New passwords do not match."},
            status_code=400,
        )

    if len(normalize_otp(otp_code)) != 6:
        record_rate_limit_hit(db, "otp_verify_fail", lock_key, window_seconds)
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Enter the 6-digit OTP sent to your email."},
            status_code=400,
        )

    user = find_user_by_identifier(db, raw_ident)
    if not user:
        record_rate_limit_hit(db, "otp_verify_fail", lock_key, window_seconds)
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Invalid or expired OTP code."},
            status_code=400,
        )

    otp_id = f"reset:{user['_id']}"
    otp_doc = db.otp_codes.find_one({"_id": otp_id})
    now = datetime.now(timezone.utc)
    if not otp_doc:
        record_rate_limit_hit(db, "otp_verify_fail", lock_key, window_seconds)
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Invalid or expired OTP code. Please request a new one."},
            status_code=400,
        )

    expires_at = otp_doc.get("expires_at")
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not expires_at or now > expires_at:
        db.otp_codes.delete_one({"_id": otp_id})
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "That OTP code has expired. Please request a new one."},
            status_code=400,
        )

    attempts = int(otp_doc.get("attempts", 0))
    max_attempts = int(otp_doc.get("max_attempts", settings.otp_max_attempts))
    if attempts >= max_attempts:
        db.otp_codes.delete_one({"_id": otp_id})
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Too many wrong OTP attempts. Please request a new OTP."},
            status_code=400,
        )

    if not verify_otp(otp_code, otp_doc.get("otp_hash", "")):
        new_attempts = attempts + 1
        record_rate_limit_hit(db, "otp_verify_fail", lock_key, window_seconds)
        if new_attempts >= max_attempts:
            db.otp_codes.delete_one({"_id": otp_id})
            return render(
                request,
                "auth_forgot.html",
                {**form_ctx, "error": "Too many wrong OTP attempts. Please request a new OTP."},
                status_code=400,
            )
        db.otp_codes.update_one({"_id": otp_id}, {"$set": {"attempts": new_attempts}})
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Invalid OTP code. Please check your email and try again."},
            status_code=400,
        )

    # Atomically consume OTP so it can never be reused
    consumed = db.otp_codes.find_one_and_delete({"_id": otp_id, "otp_hash": otp_doc.get("otp_hash", "")})
    if not consumed:
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "That OTP code has already been used."},
            status_code=400,
        )

    clear_rate_limit(db, "otp_verify_fail", lock_key)
    db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "password_hash": hash_password(new_password),
                "keep_signed_in": False,
                "updated_at": now,
            },
            "$unset": {"recovery_code_hash": ""},
            "$inc": {"session_version": 1},
        },
    )

    response = RedirectResponse("/login?info=password_updated", status_code=303)
    clear_session_cookie(response)
    return response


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
            {
                "$inc": {"session_version": 1},
                "$set": {"keep_signed_in": False, "updated_at": datetime.now(timezone.utc)},
            },
        )
    response = RedirectResponse("/login?info=logged_out", status_code=303)
    clear_session_cookie(response)
    return response
