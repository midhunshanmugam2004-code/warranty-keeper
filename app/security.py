import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pwdlib import PasswordHash
from pymongo import ReturnDocument

from app.config import get_settings

SESSION_COOKIE_NAME = "wk_session"
CSRF_COOKIE_NAME = "wk_csrf"

_password_hasher = PasswordHash.recommended()
_PHONE_ALLOWED_RE = re.compile(r"^[+\d\s\-()]+$")

INFO_MESSAGES: dict[str, str] = {
    "logged_out": "You have been logged out.",
    "already_verified": "Email already verified. Please log in.",
    "password_updated": "Password updated successfully. Please log in.",
    "password_changed": "Password changed successfully.",
    "reset_sent": "If a verified account matches, we sent a 6-digit reset code to its email address.",
    "profile_updated": "Profile updated successfully.",
    "email_change_sent": "We sent a 6-digit confirmation code to your new email address.",
    "email_updated": "Email address updated. Reminders will be sent to your new login email.",
    "settings_saved": "Email and reminder settings saved on this device.",
    "test_email_sent": "Test email sent! Check your login email inbox.",
    "smtp_reset": "Cleared saved email overrides. Using .env defaults again.",
    "item_deleted": "Item deleted.",
    "item_saved_bill": "Item saved using purchase and expiry dates read from your bill.",
    "item_saved_matched": "Item saved — your dates matched the bill.",
    "item_saved_manual": "Item saved with manual dates (no readable dates found in bill).",
}


def resolve_info_message(key: str | None) -> str:
    if not key:
        return ""
    return INFO_MESSAGES.get(key.strip(), "")


def normalize_phone(raw_phone: str) -> tuple[str, str] | None:
    """Validate and normalize a mobile number.

    Returns (display_phone, digits_only) or None if invalid.
    Accepts 7 to 15 digits (optionally with leading +, spaces, hyphens, parentheses).
    """
    cleaned = raw_phone.strip()
    if not cleaned or not _PHONE_ALLOWED_RE.match(cleaned):
        return None
    digits = re.sub(r"\D", "", cleaned)
    if not (7 <= len(digits) <= 15):
        return None
    display = f"+{digits}" if cleaned.startswith("+") else digits
    return display, digits


def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return _password_hasher.verify(plain_password, hashed_password)
    except Exception:
        return False


def generate_otp() -> str:
    """Generate a cryptographically random 6-digit numeric verification code."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_scoped_otp(purpose: str, subject: str, code: str) -> str:
    """Hash a 6-digit OTP with HMAC-SHA256 bound to a purpose and subject."""
    settings = get_settings()
    message = f"{purpose}:{subject.strip().lower()}:{code.strip()}".encode("utf-8")
    return hmac.new(settings.secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_scoped_otp_hash(purpose: str, subject: str, code: str, expected_hash: str) -> bool:
    if not code or not expected_hash:
        return False
    actual = hash_scoped_otp(purpose, subject, code)
    return hmac.compare_digest(actual, expected_hash)


def otp_expiry_time() -> datetime:
    settings = get_settings()
    return datetime.now(timezone.utc) + timedelta(minutes=settings.otp_expire_minutes)


def _session_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.secret_key, salt="wk-session-v2")


def _csrf_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.secret_key, salt="wk-csrf-v1")


def create_session_cookie(response: Response, user_id: str, session_version: int = 0) -> None:
    settings = get_settings()
    token = _session_serializer().dumps({"uid": user_id, "sv": int(session_version)})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.session_max_age_seconds,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


def get_session_data(request: Request) -> tuple[str, int] | None:
    """Return (user_id, session_version) if the session cookie is valid, else None."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    settings = get_settings()
    try:
        data = _session_serializer().loads(token, max_age=settings.session_max_age_seconds)
        uid = data.get("uid")
        sv = data.get("sv")
        if not uid or not isinstance(sv, int):
            return None
        return str(uid), sv
    except (BadSignature, SignatureExpired):
        return None


def get_or_create_csrf_token(request: Request) -> tuple[str, bool]:
    """Return (csrf_token, is_new). Token is stored in a signed HTTP-only cookie."""
    cookie_val = request.cookies.get(CSRF_COOKIE_NAME)
    if cookie_val:
        try:
            data = _csrf_serializer().loads(cookie_val, max_age=86400 * 7)
            token = data.get("t")
            if isinstance(token, str) and len(token) >= 32:
                return token, False
        except (BadSignature, SignatureExpired):
            pass
    return secrets.token_urlsafe(32), True


def set_csrf_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    signed = _csrf_serializer().dumps({"t": token})
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=signed,
        max_age=86400 * 7,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def verify_csrf_token(request: Request, form_token: str | None) -> bool:
    """Validate that the submitted form CSRF token matches the signed HTTP-only cookie."""
    if not form_token:
        return False
    cookie_val = request.cookies.get(CSRF_COOKIE_NAME)
    if not cookie_val:
        return False
    try:
        data = _csrf_serializer().loads(cookie_val, max_age=86400 * 7)
        expected = data.get("t")
        if not isinstance(expected, str):
            return False
        return hmac.compare_digest(expected, form_token)
    except (BadSignature, SignatureExpired):
        return False


def get_client_ip(request: Request) -> str:
    """Return the direct peer IP address (does not trust spoofable X-Forwarded-For)."""
    return request.client.host if request.client and request.client.host else "unknown"


def _rate_limit_id(scope: str, key: str) -> str:
    digest = hashlib.sha256(f"{scope}:{key.strip().lower()}".encode("utf-8")).hexdigest()
    return f"{scope}:{digest[:32]}"


def is_locked_out(db, scope: str, key: str, max_attempts: int | None = None, now: datetime | None = None) -> bool:
    """Return True if the (scope, key) failure counter has reached max_attempts and has not expired."""
    settings = get_settings()
    limit = max_attempts if max_attempts is not None else settings.login_max_attempts
    ref_now = now if now is not None else datetime.now(timezone.utc)
    doc = db.rate_limits.find_one({"_id": _rate_limit_id(scope, key)})
    if not doc:
        return False
    expires_at = doc.get("expires_at")
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not expires_at or ref_now > expires_at:
        return False
    return int(doc.get("count", 0)) >= limit


def record_rate_limit_hit(
    db,
    scope: str,
    key: str,
    window_seconds: int,
    now: datetime | None = None,
) -> int:
    """Increment a fixed-window counter in MongoDB and return the updated count."""
    ref_now = now if now is not None else datetime.now(timezone.utc)
    doc_id = _rate_limit_id(scope, key)
    expires_at = ref_now + timedelta(seconds=window_seconds)

    existing = db.rate_limits.find_one({"_id": doc_id})
    if existing:
        existing_exp = existing.get("expires_at")
        if existing_exp is not None and existing_exp.tzinfo is None:
            existing_exp = existing_exp.replace(tzinfo=timezone.utc)
        if not existing_exp or ref_now > existing_exp:
            db.rate_limits.replace_one(
                {"_id": doc_id},
                {"_id": doc_id, "count": 1, "expires_at": expires_at},
                upsert=True,
            )
            return 1

    updated = db.rate_limits.find_one_and_update(
        {"_id": doc_id},
        {
            "$inc": {"count": 1},
            "$setOnInsert": {"expires_at": expires_at},
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int((updated or {}).get("count", 1))


def clear_rate_limit(db, scope: str, key: str) -> None:
    db.rate_limits.delete_one({"_id": _rate_limit_id(scope, key)})


def consume_rate_limit(
    db,
    scope: str,
    key: str,
    limit: int | None = None,
    window_seconds: int | None = None,
    now: datetime | None = None,
) -> bool:
    """Return True if the request is allowed, False if the rate limit is exceeded."""
    settings = get_settings()
    max_req = limit if limit is not None else settings.rate_limit_max_requests
    window = window_seconds if window_seconds is not None else settings.rate_limit_window_seconds
    count = record_rate_limit_hit(db, scope, key, window, now=now)
    return count <= max_req
