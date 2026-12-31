import io
import textwrap
from datetime import date
from pathlib import Path

from PIL import Image
from pypdf import PdfReader, PdfWriter

from app.utils import compute_days_left

# A4 in PDF points (72 pt/inch)
_A4_W = 595.28
_A4_H = 841.89
_MARGIN = 48.0


def _pdf_escape(text: str) -> str:
    """Escape text for a PDF literal string using WinAnsi-safe ASCII/Latin-1."""
    safe = text.encode("latin-1", errors="replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _format_days_left(days_left: int) -> tuple[str, tuple[float, float, float]]:
    if days_left < 0:
        overdue = abs(days_left)
        return f"Expired {overdue} day{'s' if overdue != 1 else ''} ago", (0.73, 0.11, 0.11)
    if days_left == 0:
        return "Expires today", (0.71, 0.33, 0.04)
    if days_left <= 30:
        return f"{days_left} day{'s' if days_left != 1 else ''} left", (0.71, 0.33, 0.04)
    return f"{days_left} days left", (0.08, 0.50, 0.24)


def _text_cmd(font: str, size: float, x: float, y: float, text: str, rgb=(0.06, 0.09, 0.16)) -> str:
    r, g, b = rgb
    return (
        f"BT /{font} {size:.1f} Tf {r:.3f} {g:.3f} {b:.3f} rg "
        f"1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(text)}) Tj ET"
    )


def _build_minimal_pdf(content_stream: str) -> bytes:
    stream_bytes = content_stream.encode("latin-1", errors="replace")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_A4_W:.2f} {_A4_H:.2f}] "
            "/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n"
        ).encode("ascii"),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>\nendobj\n",
        (
            f"6 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        (
            f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return buf.getvalue()


def _build_summary_page_pdf(item: dict, include_notes: bool, today: date | None = None) -> bytes:
    """Render page 1 as a clean, searchable vector PDF (details, days left, optional notes)."""
    days_left = compute_days_left(item["expiry_date"], today=today)
    days_label, status_rgb = _format_days_left(days_left)
    ref_day = today.isoformat() if today else date.today().isoformat()

    cmds: list[str] = []

    # Top blue banner
    cmds.append("0.145 0.388 0.922 rg 0 778 595.28 63.89 re f")
    cmds.append(_text_cmd("F2", 18, _MARGIN, 804, "Warranty Keeper", rgb=(1, 1, 1)))
    cmds.append(_text_cmd("F1", 11, _A4_W - _MARGIN - 102, 806, "Warranty Summary", rgb=(0.86, 0.92, 1)))

    y = 735.0
    for line in textwrap.wrap(str(item.get("name", "Warranty Item")), width=42)[:3]:
        cmds.append(_text_cmd("F2", 22, _MARGIN, y, line))
        y -= 28

    y -= 6
    # Status badge box
    badge_w = max(145.0, len(days_label) * 7.8 + 30.0)
    r, g, b = status_rgb
    cmds.append(f"0.973 0.980 0.988 rg {r:.3f} {g:.3f} {b:.3f} RG 1.2 w {_MARGIN:.2f} {y - 10:.2f} {badge_w:.2f} 28 re B")
    cmds.append(_text_cmd("F2", 12, _MARGIN + 14, y - 1, days_label, rgb=status_rgb))
    y -= 48

    # 2x2 details grid
    tiles = [
        ("Purchase Date", str(item.get("purchase_date", "-"))),
        ("Expiry Date", str(item.get("expiry_date", "-"))),
        ("Warranty Length", f"{item.get('warranty_months', '-')} months"),
        ("Days Left", f"{days_left}" if days_left >= 0 else f"{days_left} (expired)"),
    ]
    gap = 18.0
    tile_w = (_A4_W - 2 * _MARGIN - gap) / 2.0
    tile_h = 62.0
    for idx, (label, val) in enumerate(tiles):
        col = idx % 2
        row = idx // 2
        x0 = _MARGIN + col * (tile_w + gap)
        y0 = y - tile_h - row * (tile_h + 14.0)
        cmds.append(f"0.973 0.980 0.988 rg 0.886 0.910 0.941 RG 0.8 w {x0:.2f} {y0:.2f} {tile_w:.2f} {tile_h:.2f} re B")
        cmds.append(_text_cmd("F1", 10, x0 + 14, y0 + 38, label, rgb=(0.39, 0.45, 0.55)))
        cmds.append(_text_cmd("F2", 14, x0 + 14, y0 + 16, val))

    y -= 2 * (tile_h + 14.0) + 14.0

    # Attached bill row
    cmds.append(f"0.886 0.910 0.941 RG 0.8 w {_MARGIN:.2f} {y:.2f} m {_A4_W - _MARGIN:.2f} {y:.2f} l S")
    y -= 24
    orig_name = str(item.get("original_filename", "bill"))
    cmds.append(_text_cmd("F2", 11, _MARGIN, y, "Attached Bill:"))
    cmds.append(_text_cmd("F1", 11, _MARGIN + 82, y, orig_name[:70]))
    y -= 26

    # Optional Notes — strictly omitted unless include_notes=True
    notes_text = (item.get("notes") or "").strip()
    if include_notes and notes_text:
        cmds.append(f"0.886 0.910 0.941 RG 0.8 w {_MARGIN:.2f} {y:.2f} m {_A4_W - _MARGIN:.2f} {y:.2f} l S")
        y -= 24
        cmds.append(_text_cmd("F2", 12, _MARGIN, y, "Notes"))
        y -= 20
        for raw_line in notes_text.splitlines():
            wrapped = textwrap.wrap(raw_line, width=78) or [""]
            for line in wrapped:
                if y < 78:
                    break
                cmds.append(_text_cmd("F1", 11, _MARGIN, y, line))
                y -= 16

    # Footer
    cmds.append(f"0.886 0.910 0.941 RG 0.8 w {_MARGIN:.2f} 56 m {_A4_W - _MARGIN:.2f} 56 l S")
    cmds.append(
        _text_cmd(
            "F1",
            9,
            _MARGIN,
            38,
            f"Exported from Warranty Keeper on {ref_day} | Bill attached on following page(s).",
            rgb=(0.39, 0.45, 0.55),
        )
    )

    return _build_minimal_pdf("\n".join(cmds))


def _image_bill_to_pdf(bill_path: Path) -> bytes:
    Image.MAX_IMAGE_PIXELS = 25_000_000
    with Image.open(bill_path) as raw:
        rgb = raw.convert("RGB")
        canvas_w, canvas_h = 1240, 1754
        margin = 80
        rgb.thumbnail((canvas_w - 2 * margin, canvas_h - 2 * margin))
        canvas = Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255))
        canvas.paste(rgb, ((canvas_w - rgb.width) // 2, (canvas_h - rgb.height) // 2))
        buf = io.BytesIO()
        canvas.save(buf, format="PDF", resolution=150.0)
        return buf.getvalue()


def build_share_pdf(
    item: dict,
    bill_path: Path | None,
    include_notes: bool = False,
    today: date | None = None,
) -> bytes:
    """Create a shareable PDF with item details, days left, optional notes, and attached bill."""
    writer = PdfWriter()
    summary_pdf = _build_summary_page_pdf(item, include_notes=include_notes, today=today)
    for page in PdfReader(io.BytesIO(summary_pdf)).pages:
        writer.add_page(page)

    if bill_path and bill_path.is_file():
        content_type = item.get("content_type", "")
        if content_type == "application/pdf":
            try:
                for page in PdfReader(str(bill_path)).pages:
                    writer.add_page(page)
            except Exception:
                pass
        elif content_type in ("image/jpeg", "image/png"):
            try:
                bill_pdf = _image_bill_to_pdf(bill_path)
                for page in PdfReader(io.BytesIO(bill_pdf)).pages:
                    writer.add_page(page)
            except Exception:
                pass

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
