import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from pymongo import ASCENDING

from app.bill_reader import extract_bill_info, months_between
from app.config import get_settings
from app.db import get_db
from app.security import resolve_info_message, verify_csrf_token
from app.settings_store import get_effective_settings
from app.utils import (
    UploadValidationError,
    add_months,
    compute_days_left,
    delete_bill_storage,
    get_bill_bytes,
    save_bill_in_db,
    validate_bill_upload,
)
from app.web import get_current_user, render

router = APIRouter()

_DATE_SOURCE_LABELS = {
    "bill": ("Read from bill", "active"),
    "matched": ("Bill verified", "active"),
    "manual": ("Manual entry", "muted"),
}


def _parse_object_id(raw_id: str) -> ObjectId | None:
    try:
        return ObjectId(raw_id)
    except InvalidId:
        return None


def _decorate_item(doc: dict, today: date | None = None, reminder_days: list[int] | None = None) -> dict:
    ref_today = today if today is not None else date.today()
    days_left = compute_days_left(doc["expiry_date"], today=ref_today)
    if days_left < 0:
        status = "expired"
        status_label = f"Expired {abs(days_left)}d ago"
        stub_num = str(abs(days_left))
        stub_unit = "DAYS AGO"
    elif days_left == 0:
        status = "expiring"
        status_label = "Expires today"
        stub_num = "0"
        stub_unit = "TODAY"
    elif days_left <= 30:
        status = "expiring"
        status_label = f"{days_left} day{'s' if days_left != 1 else ''} left"
        stub_num = str(days_left)
        stub_unit = "DAY LEFT" if days_left == 1 else "DAYS LEFT"
    else:
        status = "active"
        status_label = f"{days_left} days left"
        stub_num = str(days_left)
        stub_unit = "DAYS LEFT"

    # Visual remaining warranty percentage (0..100) for card progress bar
    try:
        p_dt = date.fromisoformat(doc["purchase_date"])
        e_dt = date.fromisoformat(doc["expiry_date"])
        total_days = max(1, (e_dt - p_dt).days)
        life_pct = max(0, min(100, round((days_left / total_days) * 100)))
    except Exception:
        life_pct = 0 if days_left <= 0 else 100

    source_key = doc.get("date_source", "manual")
    source_label, source_badge = _DATE_SOURCE_LABELS.get(source_key, ("Manual entry", "muted"))

    notifications_map = doc.get("notifications") or {}
    email_map = notifications_map.get("email") or {}
    reminders_map = doc.get("reminders") or {}

    windows = sorted(set(reminder_days or [30, 7]), reverse=True)
    email_reminder_statuses = []
    for w in windows:
        key = str(w)
        fallback = "sent" if (w == 7 and doc.get("reminder_sent")) else "pending"
        st = (email_map.get(key) or reminders_map.get(key) or {}).get("status", fallback)
        email_reminder_statuses.append({"days": w, "status": st})

    email_30_status = (email_map.get("30") or reminders_map.get("30") or {}).get("status", "pending")
    email_7_status = (email_map.get("7") or reminders_map.get("7") or {}).get(
        "status", "sent" if doc.get("reminder_sent") else "pending"
    )

    has_bill = bool(doc.get("stored_filename"))
    file_size = int(doc.get("file_size") or 0)
    return {
        "id": str(doc["_id"]),
        "name": doc["name"],
        "notes": doc.get("notes", ""),
        "purchase_date": doc["purchase_date"],
        "warranty_months": doc["warranty_months"],
        "expiry_date": doc["expiry_date"],
        "days_left": days_left,
        "life_pct": life_pct,
        "stub_num": stub_num,
        "stub_unit": stub_unit,
        "status": status,
        "status_label": status_label,
        "has_bill": has_bill,
        "original_filename": doc.get("original_filename") or ("bill" if has_bill else ""),
        "content_type": doc.get("content_type", ""),
        "file_size_kb": max(1, round(file_size / 1024)) if has_bill else 0,
        "reminder_sent": bool(doc.get("reminder_sent", False)),
        "reminder_sent_at": doc.get("reminder_sent_at"),
        "email_30_status": email_30_status,
        "email_7_status": email_7_status,
        "email_reminder_statuses": email_reminder_statuses,
        "date_source": source_key,
        "date_source_label": source_label,
        "date_source_badge": source_badge,
        "bill_verified": bool(doc.get("bill_verified", False)),
        "bill_purchase_date": doc.get("bill_purchase_date"),
        "bill_expiry_date": doc.get("bill_expiry_date"),
        "ocr_method": doc.get("ocr_method", "none"),
        "created_at": doc.get("created_at"),
    }


@router.get("/")
def dashboard(request: Request, info: str = ""):
    user = get_current_user(request)
    db = get_db()
    if not user:
        if db.users.count_documents({}, limit=1) == 0:
            return RedirectResponse("/signup", status_code=303)
        return RedirectResponse("/login", status_code=303)

    effective = get_effective_settings(db, user=user)
    cursor = (
        db.items.find({"user_id": user["_id"]})
        .sort([("expiry_date", ASCENDING), ("name", ASCENDING)])
    )
    today = date.today()
    items = [_decorate_item(doc, today=today, reminder_days=effective["reminder_days_list"]) for doc in cursor]
    total_count = len(items)
    expiring_soon = sum(1 for item in items if 0 <= item["days_left"] <= 30)
    expired_count = sum(1 for item in items if item["days_left"] < 0)
    active_count = max(0, total_count - expiring_soon - expired_count)
    if total_count > 0:
        pct_active = round((active_count / total_count) * 100)
        pct_expiring = round((expiring_soon / total_count) * 100)
        pct_expired = max(0, 100 - pct_active - pct_expiring)
    else:
        pct_active = pct_expiring = pct_expired = 0

    return render(
        request,
        "dashboard.html",
        {
            "items": items,
            "total_count": total_count,
            "active_count": active_count,
            "expiring_soon": expiring_soon,
            "expired_count": expired_count,
            "pct_active": pct_active,
            "pct_expiring": pct_expiring,
            "pct_expired": pct_expired,
            "reminder_days_str": effective["reminder_days_str"],
            "smtp_configured": effective["smtp_configured"],
            "email_enabled": effective["email_enabled"],
            "reminder_email": effective["reminder_email"],
            "info": resolve_info_message(info),
        },
    )


@router.get("/items/new")
def new_item_page(request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    settings = get_settings()
    return render(
        request,
        "item_new.html",
        {
            "max_upload_mb": settings.max_upload_mb,
            "today_iso": date.today().isoformat(),
        },
    )


@router.post("/items/new")
async def create_item(
    request: Request,
    name: str = Form(""),
    purchase_date: str = Form(""),
    warranty_months: str = Form(""),
    expiry_date: str = Form(""),
    notes: str = Form(""),
    no_file: str = Form(""),
    bill: UploadFile | None = File(None),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    settings = get_settings()
    clean_notes = notes.strip()[:2000]
    skip_file = no_file.lower() in ("1", "true", "on", "yes")
    form_ctx = {
        "name": name,
        "purchase_date": purchase_date,
        "warranty_months": warranty_months,
        "expiry_date": expiry_date,
        "notes": clean_notes,
        "no_file": skip_file,
        "max_upload_mb": settings.max_upload_mb,
        "today_iso": date.today().isoformat(),
    }

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "item_new.html",
            {**form_ctx, "error": "Invalid or expired form token. Please try again."},
            status_code=403,
        )

    clean_name = name.strip()
    if not clean_name or len(clean_name) > 120:
        return render(
            request,
            "item_new.html",
            {**form_ctx, "error": "Item name is required (max 120 characters)."},
            status_code=400,
        )

    # Parse optional manual fields
    manual_purchase: date | None = None
    if purchase_date.strip():
        try:
            manual_purchase = date.fromisoformat(purchase_date.strip())
        except ValueError:
            return render(
                request,
                "item_new.html",
                {**form_ctx, "error": "Enter a valid purchase date (YYYY-MM-DD) or leave it blank to read from the bill."},
                status_code=400,
            )

    manual_months: int | None = None
    if warranty_months.strip():
        try:
            manual_months = int(warranty_months.strip())
            if manual_months < 1 or manual_months > 240:
                raise ValueError()
        except ValueError:
            return render(
                request,
                "item_new.html",
                {**form_ctx, "error": "Warranty months must be between 1 and 240, or leave it blank to read from the bill."},
                status_code=400,
            )

    manual_expiry: date | None = None
    if expiry_date.strip():
        try:
            manual_expiry = date.fromisoformat(expiry_date.strip())
        except ValueError:
            return render(
                request,
                "item_new.html",
                {**form_ctx, "error": "Enter a valid expiry date (YYYY-MM-DD) or leave it blank to read from the bill."},
                status_code=400,
            )

    has_upload = (not skip_file) and bool(bill and (bill.filename or "").strip())
    if not skip_file and not has_upload:
        return render(
            request,
            "item_new.html",
            {
                **form_ctx,
                "error": "Please attach a bill file, or tick \"I don't have a file\" to enter the purchase and expiry dates manually.",
            },
            status_code=400,
        )

    saved: dict | None = None
    raw_bytes: bytes | None = None
    bill_info: dict = {
        "purchase_date": None,
        "expiry_date": None,
        "warranty_months": None,
        "text_found": False,
        "method": "none",
    }

    if has_upload and bill is not None:
        try:
            saved, raw_bytes = await validate_bill_upload(bill)
        except UploadValidationError as exc:
            return render(
                request,
                "item_new.html",
                {**form_ctx, "error": str(exc)},
                status_code=400,
            )

        suffix = Path(saved["stored_filename"]).suffix
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(raw_bytes)
                tmp_path = Path(tmp.name)
            bill_info = await run_in_threadpool(extract_bill_info, tmp_path, saved["content_type"])
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    bill_purchase: date | None = bill_info["purchase_date"]
    bill_expiry: date | None = bill_info["expiry_date"]
    bill_months: int | None = bill_info["warranty_months"]

    # If bill gives purchase date + duration (without explicit expiry), derive bill expiry
    if bill_purchase and not bill_expiry and bill_months:
        bill_expiry = add_months(bill_purchase, bill_months)

    # Compute effective manual expiry if user gave purchase date + months
    effective_manual_expiry = manual_expiry
    if effective_manual_expiry is None and manual_purchase and manual_months:
        effective_manual_expiry = add_months(manual_purchase, manual_months)

    # Validate manual inputs against readable bill dates
    mismatches: list[str] = []
    if manual_purchase and bill_purchase and manual_purchase != bill_purchase:
        mismatches.append(
            f"Purchase date: bill shows {bill_purchase.isoformat()}, you entered {manual_purchase.isoformat()}."
        )
    if effective_manual_expiry and bill_expiry and abs((effective_manual_expiry - bill_expiry).days) > 1:
        mismatches.append(
            f"Expiry date: bill shows {bill_expiry.isoformat()}, you entered/calculated {effective_manual_expiry.isoformat()}."
        )

    if mismatches:
        suggested_purchase = bill_purchase or manual_purchase
        suggested_expiry = bill_expiry or effective_manual_expiry
        suggested_months = bill_months
        if suggested_purchase and suggested_expiry and not suggested_months:
            suggested_months = months_between(suggested_purchase, suggested_expiry)
        return render(
            request,
            "item_new.html",
            {
                **form_ctx,
                "purchase_date": suggested_purchase.isoformat() if suggested_purchase else purchase_date,
                "expiry_date": suggested_expiry.isoformat() if suggested_expiry else expiry_date,
                "warranty_months": str(suggested_months) if suggested_months else warranty_months,
                "mismatches": mismatches,
                "error": (
                    "The attached bill does not match the dates you entered. "
                    "Both dates must match the bill. We filled in the dates read from the bill below — "
                    "please re-attach the bill and click Save Warranty."
                ),
            },
            status_code=400,
        )

    # Determine final dates (prefer bill dates when manual fields are blank)
    final_purchase = manual_purchase or bill_purchase
    final_expiry = manual_expiry or (add_months(manual_purchase, manual_months) if (manual_purchase and manual_months) else None) or bill_expiry
    final_months = manual_months or bill_months

    if final_purchase and not final_expiry and final_months:
        final_expiry = add_months(final_purchase, final_months)
    if final_purchase and final_expiry and not final_months:
        final_months = months_between(final_purchase, final_expiry)

    if not final_purchase or not final_expiry:
        missing = []
        if not final_purchase:
            missing.append("purchase date")
        if not final_expiry:
            missing.append("warranty expiry date (or warranty months)")
        msg = (
            f"Please enter {', '.join(missing)} (or upload a bill so Warranty Keeper can read them automatically)."
            if not has_upload
            else (
                f"Could not read {', '.join(missing)} from the bill. "
                "Please enter the missing field(s), re-attach the bill, and click Save Warranty."
            )
        )
        return render(
            request,
            "item_new.html",
            {
                **form_ctx,
                "purchase_date": final_purchase.isoformat() if final_purchase else purchase_date,
                "expiry_date": final_expiry.isoformat() if final_expiry else expiry_date,
                "warranty_months": str(final_months) if final_months else warranty_months,
                "error": msg,
            },
            status_code=400,
        )

    if final_expiry < final_purchase:
        return render(
            request,
            "item_new.html",
            {
                **form_ctx,
                "error": "Warranty expiry date cannot be earlier than the purchase date.",
            },
            status_code=400,
        )

    if not final_months:
        final_months = months_between(final_purchase, final_expiry)

    # Record how dates were verified
    used_manual = bool(manual_purchase or manual_months or manual_expiry)
    has_bill_dates = bool(bill_purchase or bill_expiry)
    if has_bill_dates and used_manual:
        date_source = "matched"
        bill_verified = True
    elif has_bill_dates:
        date_source = "bill"
        bill_verified = True
    else:
        date_source = "manual"
        bill_verified = False

    db = get_db()
    if saved is not None and raw_bytes is not None:
        save_bill_in_db(db, user["_id"], saved, raw_bytes)
    now = datetime.now(timezone.utc)
    doc = {
        "user_id": user["_id"],
        "name": clean_name,
        "notes": clean_notes,
        "purchase_date": final_purchase.isoformat(),
        "warranty_months": final_months,
        "expiry_date": final_expiry.isoformat(),
        "stored_filename": saved["stored_filename"] if saved else "",
        "original_filename": saved["original_filename"] if saved else "",
        "content_type": saved["content_type"] if saved else "",
        "file_size": saved["file_size"] if saved else 0,
        "storage": "mongodb" if saved else "none",
        "reminder_sent": False,
        "reminder_status": "pending",
        "reminder_sent_at": None,
        "date_source": date_source,
        "bill_verified": bill_verified,
        "bill_purchase_date": bill_purchase.isoformat() if bill_purchase else None,
        "bill_expiry_date": bill_expiry.isoformat() if bill_expiry else None,
        "ocr_method": bill_info["method"],
        "created_at": now,
    }
    try:
        result = db.items.insert_one(doc)
    except Exception:
        if saved is not None:
            delete_bill_storage(db, doc)
        raise

    if not saved:
        info_key = "item_saved_no_bill"
    elif date_source == "bill":
        info_key = "item_saved_bill"
    elif date_source == "matched":
        info_key = "item_saved_matched"
    else:
        info_key = "item_saved_manual"

    return RedirectResponse(f"/items/{result.inserted_id}?info={info_key}", status_code=303)


@router.get("/items/{item_id}")
def view_item(request: Request, item_id: str, info: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    oid = _parse_object_id(item_id)
    if not oid:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )

    doc = get_db().items.find_one({"_id": oid, "user_id": user["_id"]})
    if not doc:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )

    effective = get_effective_settings(get_db(), user=user)
    item = _decorate_item(doc, reminder_days=effective["reminder_days_list"])
    return render(
        request,
        "item_detail.html",
        {
            "item": item,
            "is_image": item["content_type"].startswith("image/"),
            "is_pdf": item["content_type"] == "application/pdf",
            "info": resolve_info_message(info),
        },
    )


@router.get("/items/{item_id}/bill")
def serve_bill(request: Request, item_id: str):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    oid = _parse_object_id(item_id)
    if not oid:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Bill not found."},
            status_code=404,
        )

    # Strict ownership check: user_id must match current logged-in user
    doc = get_db().items.find_one({"_id": oid, "user_id": user["_id"]})
    if not doc:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Bill not found."},
            status_code=404,
        )

    bill_bytes = get_bill_bytes(get_db(), doc)
    if bill_bytes is None:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "No bill attached for this item." if not doc.get("stored_filename") else "Bill file is missing in storage."},
            status_code=404,
        )

    safe_name = quote(doc.get("original_filename", "bill"))
    return Response(
        content=bill_bytes,
        media_type=doc.get("content_type", "application/octet-stream"),
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{safe_name}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/items/{item_id}/delete")
def delete_item(request: Request, item_id: str, csrf_token: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "error.html",
            {"status_code": 403, "message": "Invalid or expired form token."},
            status_code=403,
        )

    oid = _parse_object_id(item_id)
    if not oid:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )

    db = get_db()
    doc = db.items.find_one_and_delete({"_id": oid, "user_id": user["_id"]})
    if not doc:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )

    delete_bill_storage(db, doc)
    return RedirectResponse("/?info=item_deleted", status_code=303)


@router.post("/items/{item_id}/notes")
def update_item_notes(
    request: Request,
    item_id: str,
    notes: str = Form(""),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not verify_csrf_token(request, csrf_token):
        return render(
            request,
            "error.html",
            {"status_code": 403, "message": "Invalid or expired form token."},
            status_code=403,
        )
    oid = _parse_object_id(item_id)
    if not oid:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )
    res = get_db().items.update_one(
        {"_id": oid, "user_id": user["_id"]},
        {"$set": {"notes": notes.strip()[:2000], "updated_at": datetime.now(timezone.utc)}},
    )
    if res.matched_count == 0:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )
    return RedirectResponse(f"/items/{item_id}?info=notes_saved", status_code=303)
