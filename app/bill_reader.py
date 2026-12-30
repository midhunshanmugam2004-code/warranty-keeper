import logging
import re
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_MONTH_NAMES = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))

_DATE_PATTERNS = [
    # YYYY-MM-DD / YYYY/MM/DD / YYYY.MM.DD
    ("ymd", re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")),
    # DD/MM/YYYY / DD-MM-YYYY / DD.MM.YYYY (also 2-digit year)
    ("dmy_num", re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b")),
    # DD Mon YYYY / DD-Month-YYYY / 15th Jan, 2026
    (
        "dmy_word",
        re.compile(
            rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s,.-]+({_MONTH_NAMES})[\s,.-]+(\d{{2,4}})\b",
            re.IGNORECASE,
        ),
    ),
    # Mon DD, YYYY / December 28, 2026
    (
        "mdy_word",
        re.compile(
            rf"\b({_MONTH_NAMES})[\s.-]+(\d{{1,2}})(?:st|nd|rd|th)?[\s,.-]+(\d{{2,4}})\b",
            re.IGNORECASE,
        ),
    ),
]

_PURCHASE_KEYWORDS = re.compile(
    r"(?:date\s+of\s+purchase|purchase\s+date|purchased\s+on|bought\s+on|"
    r"date\s+of\s+invoice|invoice\s+date|inv\.?\s*date|invoice\s+dt\.?|"
    r"bill\s+date|order\s+date|sale\s+date|tax\s+invoice\s+date|dated|"
    r"start\s+date|warranty\s+start)",
    re.IGNORECASE,
)

_EXPIRY_KEYWORDS = re.compile(
    r"(?:warranty\s+expir(?:y|ation|es)(?:\s+date|\s+on)?|"
    r"warranty\s+valid\s+(?:till|until|thru|through|up\s*to|upto)|"
    r"warranty\s+end(?:\s+date)?|"
    r"expir(?:y|ation|es)(?:\s+date|\s+on)?|"
    r"valid\s+(?:till|until|thru|through|up\s*to|upto)|"
    r"end\s+date|exp\.?\s*date|exp\s*[:.])",
    re.IGNORECASE,
)

_DURATION_PATTERN = re.compile(
    r"(?:warranty(?:\s+period|\s+duration|\s+term)?\s*[:\-]?\s*)?"
    r"\b(\d{1,3})\s*(months?|mos?\.?|years?|yrs?\.?)\b"
    r"(?:\s*(?:of\s+)?warranty)?",
    re.IGNORECASE,
)

_WARRANTY_WORD = re.compile(r"\bwarranty\b|\bguarantee\b", re.IGNORECASE)


def _normalize_year(raw: int) -> int:
    if raw < 100:
        return 2000 + raw
    return raw


def _safe_date(year: int, month: int, day: int) -> date | None:
    if not (2000 <= year <= 2100):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_dates_in_text(text: str) -> list[tuple[int, date]]:
    """Return list of (start_pos, date) found in text, deduplicated by span."""
    found: list[tuple[int, int, date]] = []
    for kind, pattern in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(not (end <= s or start >= e) for s, e, _ in found):
                continue
            parsed: date | None = None
            if kind == "ymd":
                y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
                parsed = _safe_date(y, m, d)
            elif kind == "dmy_num":
                a, b, y = int(match.group(1)), int(match.group(2)), _normalize_year(int(match.group(3)))
                # Default to DD/MM/YYYY (India/global), swap if MM/DD/YYYY is unambiguous
                if b > 12 and 1 <= a <= 12:
                    parsed = _safe_date(y, a, b)
                else:
                    parsed = _safe_date(y, b, a)
            elif kind == "dmy_word":
                d = int(match.group(1))
                m = _MONTH_MAP[match.group(2).lower()]
                y = _normalize_year(int(match.group(3)))
                parsed = _safe_date(y, m, d)
            elif kind == "mdy_word":
                m = _MONTH_MAP[match.group(1).lower()]
                d = int(match.group(2))
                y = _normalize_year(int(match.group(3)))
                parsed = _safe_date(y, m, d)
            if parsed is not None:
                found.append((start, end, parsed))

    found.sort(key=lambda item: item[0])
    return [(start, d) for start, _, d in found]


def _extract_warranty_months(lines: list[str]) -> int | None:
    for line in lines:
        if not _WARRANTY_WORD.search(line):
            continue
        for match in _DURATION_PATTERN.finditer(line):
            num = int(match.group(1))
            unit = match.group(2).lower()
            months = num * 12 if unit.startswith("y") else num
            if 1 <= months <= 240:
                return months
    return None


def months_between(start: date, end: date) -> int:
    """Estimate whole calendar months between start and end (clamped to 1..240)."""
    diff = (end.year - start.year) * 12 + (end.month - start.month)
    # Round up if end day is well past start day, down if well before
    if end.day - start.day >= 15:
        diff += 1
    elif start.day - end.day >= 15:
        diff -= 1
    return max(1, min(240, diff))


def parse_bill_dates(text: str) -> dict:
    """Parse purchase date, warranty expiry date, and warranty duration from bill text."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    purchase_date: date | None = None
    expiry_date: date | None = None
    all_dates: list[date] = []

    for idx, line in enumerate(lines):
        line_dates = [d for _, d in _parse_dates_in_text(line)]
        all_dates.extend(line_dates)

        # If a label sits on this line and its date is on the next line, inspect next line too
        next_dates: list[date] = []
        if not line_dates and idx + 1 < len(lines):
            next_dates = [d for _, d in _parse_dates_in_text(lines[idx + 1])]

        candidate_dates = line_dates or next_dates

        has_expiry = bool(_EXPIRY_KEYWORDS.search(line))
        has_purchase = bool(_PURCHASE_KEYWORDS.search(line))

        if has_expiry and has_purchase and len(line_dates) >= 2:
            # Both labels on the same line: assign date closest to each label
            exp_pos = _EXPIRY_KEYWORDS.search(line).start()
            pur_pos = _PURCHASE_KEYWORDS.search(line).start()
            dated_spans = _parse_dates_in_text(line)
            for pos, d in dated_spans:
                if abs(pos - pur_pos) <= abs(pos - exp_pos) and purchase_date is None:
                    purchase_date = d
                elif expiry_date is None:
                    expiry_date = d
            continue

        if has_expiry and candidate_dates and expiry_date is None:
            # Prefer a date after the expiry keyword on the same line
            if line_dates:
                kw_pos = _EXPIRY_KEYWORDS.search(line).start()
                after = [d for pos, d in _parse_dates_in_text(line) if pos >= kw_pos]
                expiry_date = after[0] if after else line_dates[0]
            else:
                expiry_date = candidate_dates[0]
        elif has_purchase and candidate_dates and purchase_date is None:
            if line_dates:
                kw_pos = _PURCHASE_KEYWORDS.search(line).start()
                after = [d for pos, d in _parse_dates_in_text(line) if pos >= kw_pos]
                purchase_date = after[0] if after else line_dates[0]
            else:
                purchase_date = candidate_dates[0]

    warranty_months = _extract_warranty_months(lines)

    # Sanity check: expiry date should not be before purchase date
    if purchase_date and expiry_date and expiry_date < purchase_date:
        logger.warning(
            "Parsed expiry_date %s is before purchase_date %s; ignoring inconsistent pair.",
            expiry_date,
            purchase_date,
        )
        expiry_date = None

    if purchase_date and expiry_date and warranty_months is None:
        warranty_months = months_between(purchase_date, expiry_date)

    return {
        "purchase_date": purchase_date,
        "expiry_date": expiry_date,
        "warranty_months": warranty_months,
        "all_dates": all_dates,
    }


def _ocr_image(image) -> str:
    import pytesseract
    from PIL import ImageOps

    gray = ImageOps.grayscale(image)
    gray = ImageOps.autocontrast(gray)
    # Upscale small images slightly for sharper OCR
    if gray.width < 1200:
        scale = min(2, max(1, 1200 // max(1, gray.width)))
        if scale > 1:
            gray = gray.resize((gray.width * scale, gray.height * scale))
    return pytesseract.image_to_string(gray, config="--oem 3 --psm 6")


def extract_bill_text(file_path: Path, content_type: str) -> tuple[str, str]:
    """Extract text from a PDF or image bill locally. Returns (text, method)."""
    if content_type == "application/pdf":
        text = ""
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(file_path))
            chunks = []
            for page in reader.pages[:5]:
                page_text = page.extract_text() or ""
                if page_text.strip():
                    chunks.append(page_text)
            text = "\n".join(chunks).strip()
        except Exception as exc:
            logger.warning("PDF text extraction failed for %s: %s", file_path.name, exc)

        if len(text) >= 20:
            return text, "pdf_text"

        # Fallback to local OCR for scanned PDFs
        try:
            from pdf2image import convert_from_path

            pages = convert_from_path(str(file_path), dpi=200, first_page=1, last_page=2)
            ocr_chunks = [_ocr_image(p) for p in pages]
            ocr_text = "\n".join(ocr_chunks).strip()
            if ocr_text:
                return ocr_text, "ocr"
        except Exception as exc:
            logger.warning("Scanned PDF OCR failed for %s: %s", file_path.name, exc)

        return text, "pdf_text" if text else "none"

    if content_type in ("image/jpeg", "image/png"):
        try:
            from PIL import Image

            Image.MAX_IMAGE_PIXELS = 25_000_000
            with Image.open(file_path) as img:
                if img.width * img.height > Image.MAX_IMAGE_PIXELS:
                    logger.warning("Image %s exceeds pixel limit; skipping OCR.", file_path.name)
                    return "", "none"
                ocr_text = _ocr_image(img).strip()
            return ocr_text, "ocr" if ocr_text else "none"
        except Exception as exc:
            logger.warning("Image OCR failed for %s: %s", file_path.name, exc)
            return "", "none"

    return "", "none"


def extract_bill_info(file_path: Path, content_type: str) -> dict:
    """Read a bill file locally and parse purchase/expiry dates and warranty duration."""
    text, method = extract_bill_text(file_path, content_type)
    parsed = parse_bill_dates(text) if text else {
        "purchase_date": None,
        "expiry_date": None,
        "warranty_months": None,
        "all_dates": [],
    }
    return {
        **parsed,
        "text_found": bool(text.strip()),
        "method": method,
    }
