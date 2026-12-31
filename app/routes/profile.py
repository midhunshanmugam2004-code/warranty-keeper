import logging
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
    create_session_cookie,
    hash_password,
    is_locked_out,
    normalize_phone,
    record_rate_limit_hit,
    resolve_info_message,
    verify_csrf_token,
    verify_password,
)
from app.web import get_current_user, render

logger = logging.getLogger(__name__)
router = APIRouter()


def _profile_context(user: dict, **extra) -> dict:
    item_count = get_db().items.count_documents({"user_id": user["_id"]})
    ctx = {
        "user_profile": user,
        "item_count": item_count,
    }
    ctx.update(extra)
    return ctx


@router.get("/profile")
def profile_page(request: Request, info: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    return render(request, "profile.html", _profile_context(user, info=resolve_info_message(info)))


@router.post("/profile/info")
def update_profile_info(
    request: Request,
    name: str = Form(""),
    phone: str = Form(""),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "profile.html",
            _profile_context(user, error="Invalid or expired form token. Please try again."),
            status_code=403,
        )

    clean_name = name.strip()
    if not clean_name or len(clean_name) > 80:
        return render(
            request,
            "profile.html",
            _profile_context(user, error="Please enter your name (max 80 characters)."),
            status_code=400,
        )

    raw_phone = phone.strip()
    now = datetime.now(timezone.utc)
    db = get_db()
    set_doc: dict = {"name": clean_name, "updated_at": now}
    unset_doc: dict = {}

    if raw_phone:
        parsed_phone = normalize_phone(raw_phone)
        if not parsed_phone:
            return render(
                request,
                "profile.html",
                _profile_context(user, error="Enter a valid mobile number (7 to 15 digits) or leave it blank."),
                status_code=400,
            )
        phone_display, phone_digits = parsed_phone
        existing_phone = db.users.find_one({"phone_digits": phone_digits, "_id": {"$ne": user["_id"]}})
        if existing_phone:
            return render(
                request,
                "profile.html",
                _profile_context(user, error="That mobile number is already linked to another account."),
                status_code=409,
            )
        set_doc["phone"] = phone_display
        set_doc["phone_digits"] = phone_digits
        if len(phone_digits) >= 10:
            set_doc["phone_local_10"] = phone_digits[-10:]
        else:
            unset_doc["phone_local_10"] = ""
    else:
        if not user.get("email"):
            return render(
                request,
                "profile.html",
                _profile_context(user, error="Add an email address before removing your mobile number."),
                status_code=400,
            )
        unset_doc["phone"] = ""
        unset_doc["phone_digits"] = ""
        unset_doc["phone_local_10"] = ""

    update_op: dict = {"$set": set_doc}
    if unset_doc:
        update_op["$unset"] = unset_doc

    try:
        db.users.update_one({"_id": user["_id"]}, update_op)
    except DuplicateKeyError:
        return render(
            request,
            "profile.html",
            _profile_context(user, error="That mobile number is already linked to another account."),
            status_code=409,
        )

    return RedirectResponse("/profile?info=profile_updated", status_code=303)


@router.post("/profile/email")
def update_email(
    request: Request,
    new_email: str = Form(""),
    current_password: str = Form(""),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "profile.html",
            _profile_context(user, error="Invalid or expired form token. Please try again."),
            status_code=403,
        )

    settings = get_settings()
    db = get_db()
    pw_lock_key = f"pw_check:{user['_id']}"
    if is_locked_out(db, "profile_pw_fail", pw_lock_key, max_attempts=settings.login_max_attempts):
        return render(
            request,
            "profile.html",
            _profile_context(
                user,
                email_error=f"Too many incorrect password attempts. Please wait {settings.login_lockout_minutes} minutes.",
            ),
            status_code=429,
        )

    if not verify_password(current_password, user.get("password_hash", "")):
        record_rate_limit_hit(db, "profile_pw_fail", pw_lock_key, settings.login_lockout_minutes * 60)
        return render(
            request,
            "profile.html",
            _profile_context(user, email_error="Current password is incorrect."),
            status_code=401,
        )

    clear_rate_limit(db, "profile_pw_fail", pw_lock_key)

    try:
        clean_new = validate_email(new_email.strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return render(
            request,
            "profile.html",
            _profile_context(user, email_error="Please enter a valid email address."),
            status_code=400,
        )

    if clean_new == user.get("email"):
        return render(
            request,
            "profile.html",
            _profile_context(user, email_error="That is already your current email address."),
            status_code=400,
        )

    if db.users.find_one({"email": clean_new, "_id": {"$ne": user["_id"]}}):
        return render(
            request,
            "profile.html",
            _profile_context(user, email_error="That email address is already registered to another account."),
            status_code=409,
        )

    now = datetime.now(timezone.utc)
    try:
        updated_user = db.users.find_one_and_update(
            {"_id": user["_id"]},
            {
                "$set": {"email": clean_new, "is_verified": True, "updated_at": now},
                "$inc": {"session_version": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        return render(
            request,
            "profile.html",
            _profile_context(user, email_error="That email address is already registered to another account."),
            status_code=409,
        )

    response = RedirectResponse("/profile?info=email_updated", status_code=303)
    new_sv = int((updated_user or user).get("session_version", 0))
    create_session_cookie(response, str(user["_id"]), new_sv, keep_signed_in=bool(user.get("keep_signed_in", False)))
    return response


@router.post("/profile/password")
def change_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "profile.html",
            _profile_context(user, password_error="Invalid or expired form token. Please try again."),
            status_code=403,
        )

    settings = get_settings()
    db = get_db()
    pw_lock_key = f"pw_check:{user['_id']}"
    if is_locked_out(db, "profile_pw_fail", pw_lock_key, max_attempts=settings.login_max_attempts):
        return render(
            request,
            "profile.html",
            _profile_context(
                user,
                password_error=f"Too many incorrect password attempts. Please wait {settings.login_lockout_minutes} minutes.",
            ),
            status_code=429,
        )

    if not verify_password(current_password, user.get("password_hash", "")):
        record_rate_limit_hit(db, "profile_pw_fail", pw_lock_key, settings.login_lockout_minutes * 60)
        return render(
            request,
            "profile.html",
            _profile_context(user, password_error="Current password is incorrect."),
            status_code=401,
        )

    clear_rate_limit(db, "profile_pw_fail", pw_lock_key)

    if len(new_password) < 8:
        return render(
            request,
            "profile.html",
            _profile_context(user, password_error="New password must be at least 8 characters long."),
            status_code=400,
        )

    if new_password != confirm_password:
        return render(
            request,
            "profile.html",
            _profile_context(user, password_error="New passwords do not match."),
            status_code=400,
        )

    updated_user = db.users.find_one_and_update(
        {"_id": user["_id"]},
        {
            "$set": {"password_hash": hash_password(new_password), "updated_at": datetime.now(timezone.utc)},
            "$inc": {"session_version": 1},
        },
        return_document=ReturnDocument.AFTER,
    )
    response = RedirectResponse("/profile?info=password_changed", status_code=303)
    new_sv = int((updated_user or user).get("session_version", 0))
    create_session_cookie(response, str(user["_id"]), new_sv, keep_signed_in=bool(user.get("keep_signed_in", False)))
    return response
