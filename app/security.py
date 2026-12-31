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

INFO_MESSAGES: dict[str, str] = {
    "logged_out": "You have been signed out.",
    "password_updated": "Password updated successfully. Please sign in.",
    "otp_sent": "If an account with an email address matches, a 6-digit OTP has been sent.",
    "password_changed": "Password changed successfully.",
    "profile_updated": "Profile updated successfully.",
    "email_updated": "Reminder & login email updated.",
    "settings_saved": "Notification settings saved.",
    "test_email_sent": "Test email sent! Check your reminder email inbox.",
    "item_deleted": "Item deleted.",
    "notes_saved": "Notes updated.",
    "item_saved_bill": "Item saved using purchase and expiry dates read from your bill.",
    "item_saved_matched": "Item saved — your dates matched the bill.",
    "item_saved_manual": "Item saved with manual dates (no readable dates found in bill).",
    "item_saved_no_bill": "Item saved without a bill. Email reminders will still be sent before expiry.",
}


def resolve_info_message(key: str | None) -> str:
    if not key:
        return ""
    return INFO_MESSAGES.get(key.strip(), "")


def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return _password_hasher.verify(plain_password, hashed_password)
    except Exception:
        return False


def generate_otp() -> str:
    """Generate a cryptographically secure 6-digit numeric OTP."""
    return f"{secrets.randbelow(1_000_000):06d}"


def normalize_otp(raw_otp: str) -> str:
    """Keep digits only from user-entered OTP input."""
    return re.sub(r"\D", "", raw_otp or "")


def hash_otp(raw_otp: str) -> str:
    return hash_password(normalize_otp(raw_otp))


def verify_otp(raw_otp: str, expected_hash: str) -> bool:
    normalized = normalize_otp(raw_otp)
    if len(normalized) != 6 or not expected_hash:
        return False
    return verify_password(normalized, expected_hash)


def _session_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.secret_key, salt="wk-session-v3")


def _csrf_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.secret_key, salt="wk-csrf-v1")


def create_session_cookie(
    response: Response,
    user_id: str,
    session_version: int = 0,
    keep_signed_in: bool = False,
) -> None:
    settings = get_settings()
    token = _session_serializer().dumps(
        {"uid": user_id, "sv": int(session_version), "keep": bool(keep_signed_in)}
    )
    cookie_kwargs: dict = {
        "key": SESSION_COOKIE_NAME,
        "value": token,
        "httponly": True,
        "samesite": "lax",
        "secure": settings.cookie_secure,
        "path": "/",
    }
    if keep_signed_in:
        cookie_kwargs["max_age"] = settings.keep_signed_in_max_age_seconds
    response.set_cookie(**cookie_kwargs)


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
    # First unpack with the larger bound, then enforce the token's own keep flag
    try:
        data = _session_serializer().loads(token, max_age=settings.keep_signed_in_max_age_seconds)
        uid = data.get("uid")
        sv = data.get("sv")
        keep = bool(data.get("keep", False))
        if not uid or not isinstance(sv, int):
            return None
        if not keep:
            _session_serializer().loads(token, max_age=settings.session_max_age_seconds)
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
    settings = get_settings()
    max_req = limit if limit is not None else settings.rate_limit_max_requests
    window = window_seconds if window_seconds is not None else settings.rate_limit_window_seconds
    count = record_rate_limit_hit(db, scope, key, window, now=now)
    return count <= max_req
