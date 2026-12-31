import re
from datetime import date, datetime, timezone
from urllib.parse import quote

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse, Response
from pymongo import ASCENDING

from app.bill_reader import extract_bill_info, months_between
from app.config import get_settings
from app.db import get_db
from app.pdf_share import build_share_pdf
from app.security import resolve_info_message, verify_csrf_token
from app.settings_store import get_effective_settings
from app.utils import (
    UploadValidationError,
    add_months,
    compute_days_left,
    delete_bill_file,
    resolve_bill_path,
    validate_and_save_bill,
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


def _decorate_item(doc: dict, today: date | None = None) -> dict:
    days_left = compute_days_left(doc["expiry_date"], today=today)
    if days_left < 0:
        status = "expired"
        status_label = f"Expired {abs(days_left)}d ago"
    elif days_left == 0:
        status = "expiring"
        status_label = "Expires today"
    elif days_left <= 7:
        status = "expiring"
        status_label = f"{days_left} day{'s' if days_left != 1 else ''} left"
    elif days_left <= 30:
        status = "expiring"
        status_label = f"{days_left} days left"
    else:
        status = "active"
        status_label = f"{days_left} days left"

    source_key = doc.get("date_source", "manual")
    source_label, source_badge = _DATE_SOURCE_LABELS.get(source_key, ("Manual entry", "muted"))

    notifications_map = doc.get("notifications") or {}
    email_map = notifications_map.get("email") or {}
    desktop_map = notifications_map.get("desktop") or {}
    reminders_map = doc.get("reminders") or {}

    email_30_status = (email_map.get("30") or reminders_map.get("30") or {}).get("status", "pending")
    email_7_status = (email_map.get("7") or reminders_map.get("7") or {}).get(
        "status", "sent" if doc.get("reminder_sent") else "pending"
    )
    desktop_30_status = (desktop_map.get("30") or {}).get("status", "pending")
    desktop_7_status = (desktop_map.get("7") or {}).get("status", "pending")

    return {
        "id": str(doc["_id"]),
        "name": doc["name"],
        "notes": doc.get("notes", ""),
        "purchase_date": doc["purchase_date"],
        "warranty_months": doc["warranty_months"],
        "expiry_date": doc["expiry_date"],
        "days_left": days_left,
        "status": status,
        "status_label": status_label,
        "original_filename": doc.get("original_filename", "bill"),
        "content_type": doc.get("content_type", "application/octet-stream"),
        "file_size_kb": max(1, round(doc.get("file_size", 0) / 1024)),
        "reminder_sent": bool(doc.get("reminder_sent", False)),
        "reminder_sent_at": doc.get("reminder_sent_at"),
        "email_30_status": email_30_status,
        "email_7_status": email_7_status,
        "desktop_30_status": desktop_30_status,
        "desktop_7_status": desktop_7_status,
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
    if not user:
        return RedirectResponse("/login", status_code=303)

    db = get_db()
    cursor = (
        db.items.find({"user_id": user["_id"]})
        .sort([("expiry_date", ASCENDING), ("name", ASCENDING)])
    )
    today = date.today()
    items = [_decorate_item(doc, today=today) for doc in cursor]
    expiring_soon = sum(1 for item in items if 0 <= item["days_left"] <= 30)
    expired_count = sum(1 for item in items if item["days_left"] < 0)
    effective = get_effective_settings(db, user=user)

    return render(
        request,
        "dashboard.html",
        {
            "items": items,
            "total_count": len(items),
            "expiring_soon": expiring_soon,
            "expired_count": expired_count,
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
    bill: UploadFile = File(...),
    csrf_token: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    settings = get_settings()
    clean_notes = notes.strip()[:2000]
    form_ctx = {
        "name": name,
        "purchase_date": purchase_date,
        "warranty_months": warranty_months,
        "expiry_date": expiry_date,
        "notes": clean_notes,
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

    try:
        saved = await validate_and_save_bill(bill)
    except UploadValidationError as exc:
        return render(
            request,
            "item_new.html",
            {**form_ctx, "error": str(exc)},
            status_code=400,
        )

    saved_path = resolve_bill_path(saved["stored_filename"])
    bill_info = (
        await run_in_threadpool(extract_bill_info, saved_path, saved["content_type"])
        if saved_path
        else {
            "purchase_date": None,
            "expiry_date": None,
            "warranty_months": None,
            "text_found": False,
            "method": "none",
        }
    )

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
        delete_bill_file(saved["stored_filename"])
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
        delete_bill_file(saved["stored_filename"])
        missing = []
        if not final_purchase:
            missing.append("purchase date")
        if not final_expiry:
            missing.append("warranty expiry date (or warranty months)")
        return render(
            request,
            "item_new.html",
            {
                **form_ctx,
                "purchase_date": final_purchase.isoformat() if final_purchase else purchase_date,
                "expiry_date": final_expiry.isoformat() if final_expiry else expiry_date,
                "warranty_months": str(final_months) if final_months else warranty_months,
                "error": (
                    f"Could not read {', '.join(missing)} from the bill. "
                    "Please enter the missing field(s), re-attach the bill, and click Save Warranty."
                ),
            },
            status_code=400,
        )

    if final_expiry < final_purchase:
        delete_bill_file(saved["stored_filename"])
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

    now = datetime.now(timezone.utc)
    doc = {
        "user_id": user["_id"],
        "name": clean_name,
        "notes": clean_notes,
        "purchase_date": final_purchase.isoformat(),
        "warranty_months": final_months,
        "expiry_date": final_expiry.isoformat(),
        "stored_filename": saved["stored_filename"],
        "original_filename": saved["original_filename"],
        "content_type": saved["content_type"],
        "file_size": saved["file_size"],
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
        result = get_db().items.insert_one(doc)
    except Exception:
        delete_bill_file(saved["stored_filename"])
        raise

    if date_source == "bill":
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

    item = _decorate_item(doc)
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

    path = resolve_bill_path(doc.get("stored_filename", ""))
    if not path or not path.is_file():
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Bill file is missing on disk."},
            status_code=404,
        )

    safe_name = quote(doc.get("original_filename", "bill"))
    return FileResponse(
        path=str(path),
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

    doc = get_db().items.find_one_and_delete({"_id": oid, "user_id": user["_id"]})
    if not doc:
        return render(
            request,
            "error.html",
            {"status_code": 404, "message": "Warranty item not found."},
            status_code=404,
        )

    delete_bill_file(doc.get("stored_filename", ""))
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


@router.get("/items/{item_id}/share.pdf")
def share_item_pdf(request: Request, item_id: str, include_notes: str = "0"):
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

    with_notes = include_notes.lower() in ("1", "true", "on", "yes")
    bill_path = resolve_bill_path(doc.get("stored_filename", ""))
    pdf_bytes = build_share_pdf(doc, bill_path, include_notes=with_notes)

    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", doc.get("name", "warranty")).strip("_")[:60] or "warranty"
    filename = f"{slug}_warranty.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
