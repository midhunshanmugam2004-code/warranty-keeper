import logging
import re
from datetime import datetime, timezone

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import get_settings
from app.db import get_db
from app.security import (
    clear_rate_limit,
    clear_session_cookie,
    consume_rate_limit,
    create_session_cookie,
    generate_recovery_code,
    get_client_ip,
    hash_password,
    hash_recovery_code,
    is_locked_out,
    normalize_phone,
    record_rate_limit_hit,
    resolve_info_message,
    verify_csrf_token,
    verify_password,
    verify_recovery_code,
)
from app.web import get_current_user, render

logger = logging.getLogger(__name__)
router = APIRouter()


def _parse_identifier(raw_identifier: str) -> tuple[str | None, str | None, str | None]:
    """Parse signup identifier as either email OR mobile number.

    Returns (clean_email, phone_display, phone_digits). Raises ValueError on invalid input.
    """
    ident = (raw_identifier or "").strip()
    if not ident:
        raise ValueError("Enter an email address or a mobile number.")
    if "@" in ident:
        try:
            clean_email = validate_email(ident, check_deliverability=False).normalized.lower()
            return clean_email, None, None
        except EmailNotValidError as exc:
            raise ValueError("Please enter a valid email address.") from exc
    parsed = normalize_phone(ident)
    if not parsed:
        raise ValueError("Enter a valid email address or mobile number (7 to 15 digits).")
    phone_display, phone_digits = parsed
    return None, phone_display, phone_digits


def find_user_by_identifier(db, raw_identifier: str) -> dict | None:
    """Look up a user by email address or mobile number."""
    ident = (raw_identifier or "").strip()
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
    identifier: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    keep_signed_in: str = Form(""),
    csrf_token: str = Form(""),
):
    clean_name = name.strip()
    # Support unified "identifier" field as well as separate email/phone inputs
    raw_ident = (identifier or email or phone).strip()
    keep = keep_signed_in.lower() in ("1", "true", "on", "yes")
    form_ctx = {"name": clean_name, "identifier": raw_ident, "keep_signed_in": keep}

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
        clean_email, phone_display, phone_digits = _parse_identifier(raw_ident)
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

    if clean_email and db.users.find_one({"email": clean_email}):
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "An account with that email already exists. Please sign in."},
            status_code=409,
        )
    if phone_digits and db.users.find_one({"phone_digits": phone_digits}):
        return render(
            request,
            "auth_signup.html",
            {**form_ctx, "error": "An account with that mobile number already exists. Please sign in."},
            status_code=409,
        )

    now = datetime.now(timezone.utc)
    recovery_code = generate_recovery_code()
    display_name = clean_name or (clean_email.split("@", 1)[0] if clean_email else phone_display)

    new_doc: dict = {
        "name": display_name,
        "password_hash": hash_password(password),
        "recovery_code_hash": hash_recovery_code(recovery_code),
        "is_verified": True,
        "keep_signed_in": keep,
        "session_version": 0,
        "created_at": now,
        "updated_at": now,
    }
    if clean_email:
        new_doc["email"] = clean_email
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

    # Render the one-time recovery code ONCE directly (never stored in plaintext or URL).
    response = render(
        request,
        "auth_recovery_show.html",
        {
            "recovery_code": recovery_code,
            "heading": "Save your one-time recovery code",
            "subheading": (
                "Because Warranty Keeper runs locally with no OTPs or SMS, this code is the only way "
                "to reset a forgotten password. Store it somewhere safe — it will not be shown again."
            ),
            "needs_email_reminder": not bool(clean_email),
            "next_url": "/settings" if not clean_email else "/",
            "next_label": "Add reminder email in Settings" if not clean_email else "Continue to My Warranties",
            "signed_in": True,
        },
        status_code=201,
    )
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
            {"identifier": raw_ident, "keep_signed_in": keep, "error": "Invalid email/mobile number or password."},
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
def forgot_password_page(request: Request, info: str = ""):
    if get_current_user(request):
        return RedirectResponse("/profile", status_code=303)
    return render(request, "auth_forgot.html", {"info": resolve_info_message(info)})


@router.post("/forgot-password")
def forgot_password_submit(
    request: Request,
    identifier: str = Form(""),
    recovery_code: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: str = Form(""),
):
    raw_ident = identifier.strip()
    form_ctx = {"identifier": raw_ident}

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
    lock_key = f"rec:{client_ip}:{raw_ident.lower()}"
    window_seconds = settings.login_lockout_minutes * 60

    if is_locked_out(db, "recovery_fail", lock_key, max_attempts=settings.login_max_attempts):
        return render(
            request,
            "auth_forgot.html",
            {
                **form_ctx,
                "error": f"Too many invalid recovery attempts. Please wait {settings.login_lockout_minutes} minutes.",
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

    user = find_user_by_identifier(db, raw_ident)
    stored_hash = (user or {}).get("recovery_code_hash", "")
    if not user or not stored_hash or not verify_recovery_code(recovery_code, stored_hash):
        record_rate_limit_hit(db, "recovery_fail", lock_key, window_seconds)
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "Invalid email/mobile number or recovery code."},
            status_code=400,
        )

    clear_rate_limit(db, "recovery_fail", lock_key)

    # Atomically consume old recovery code, rotate a fresh one, update password, invalidate old sessions
    new_recovery_code = generate_recovery_code()
    now = datetime.now(timezone.utc)
    updated = db.users.find_one_and_update(
        {"_id": user["_id"], "recovery_code_hash": stored_hash},
        {
            "$set": {
                "password_hash": hash_password(new_password),
                "recovery_code_hash": hash_recovery_code(new_recovery_code),
                "keep_signed_in": False,
                "updated_at": now,
            },
            "$inc": {"session_version": 1},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        return render(
            request,
            "auth_forgot.html",
            {**form_ctx, "error": "This recovery code has already been used."},
            status_code=400,
        )

    response = render(
        request,
        "auth_recovery_show.html",
        {
            "recovery_code": new_recovery_code,
            "heading": "Password reset — save your new recovery code",
            "subheading": (
                "Your previous recovery code has been invalidated. Save this new one-time code somewhere safe, "
                "then sign in with your new password."
            ),
            "needs_email_reminder": False,
            "next_url": "/login?info=password_updated",
            "next_label": "Go to Sign in",
            "signed_in": False,
        },
    )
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
