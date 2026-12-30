import calendar
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import UploadFile

from app.config import get_settings

ALLOWED_EXTENSIONS = {
    ".jpg": ".jpg",
    ".jpeg": ".jpg",
    ".png": ".png",
    ".pdf": ".pdf",
}

CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".pdf": "application/pdf",
}


class UploadValidationError(ValueError):
    """Raised when an uploaded bill fails type, signature, or size validation."""


def add_months(start: date, months: int) -> date:
    """Add calendar months to a date, clamping the day to the target month's last day."""
    total_months = (start.month - 1) + months
    target_year = start.year + total_months // 12
    target_month = total_months % 12 + 1
    last_day = calendar.monthrange(target_year, target_month)[1]
    return date(target_year, target_month, min(start.day, last_day))


def compute_days_left(expiry_date_str: str, today: date | None = None) -> int:
    ref = today if today is not None else date.today()
    expiry = date.fromisoformat(expiry_date_str)
    return (expiry - ref).days


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _matches_magic_bytes(ext: str, content: bytes) -> bool:
    if ext == ".jpg":
        return content.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".pdf":
        return content.startswith(b"%PDF-")
    return False


def sanitize_display_filename(filename: str | None, fallback_ext: str) -> str:
    raw = Path(filename or f"bill{fallback_ext}").name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", raw).strip()
    return cleaned[:120] or f"bill{fallback_ext}"


async def validate_and_save_bill(upload: UploadFile) -> dict:
    """Validate bill extension, size (<= MAX_UPLOAD_MB), and file signature; save with random name."""
    settings = get_settings()
    orig_name = Path(upload.filename or "").name
    ext_key = Path(orig_name).suffix.lower()
    canonical_ext = ALLOWED_EXTENSIONS.get(ext_key)
    if not canonical_ext:
        raise UploadValidationError("Only JPG, PNG, or PDF files are allowed.")

    # Read at most max_bytes + 1 so oversized uploads are rejected immediately
    data = await upload.read(settings.max_upload_bytes + 1)
    if not data:
        raise UploadValidationError("The uploaded file is empty.")
    if len(data) > settings.max_upload_bytes:
        raise UploadValidationError(
            f"File is too large. Maximum allowed size is {settings.max_upload_mb} MB."
        )
    if not _matches_magic_bytes(canonical_ext, data):
        raise UploadValidationError(
            "File contents do not match its extension. Please upload a real JPG, PNG, or PDF."
        )

    upload_dir = Path(settings.upload_dir).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{uuid.uuid4().hex}{canonical_ext}"
    dest = (upload_dir / stored_filename).resolve()
    if dest.parent != upload_dir:
        raise UploadValidationError("Invalid upload path.")

    dest.write_bytes(data)
    return {
        "stored_filename": stored_filename,
        "original_filename": sanitize_display_filename(orig_name, canonical_ext),
        "content_type": CONTENT_TYPES[canonical_ext],
        "file_size": len(data),
    }


def resolve_bill_path(stored_filename: str) -> Path | None:
    """Safely resolve a stored bill filename inside UPLOAD_DIR."""
    if not stored_filename or "/" in stored_filename or "\\" in stored_filename:
        return None
    upload_dir = Path(settings.upload_dir if (settings := get_settings()) else "").resolve()
    candidate = (upload_dir / stored_filename).resolve()
    if candidate.parent != upload_dir:
        return None
    return candidate


def delete_bill_file(stored_filename: str) -> None:
    path = resolve_bill_path(stored_filename)
    if path and path.is_file():
        path.unlink()
