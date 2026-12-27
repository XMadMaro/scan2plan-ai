"""Safe photo sanitizer (EXIF transpose + full EXIF/XMP/IPTC strip) and photo PDF export (v0.6 – TASK 006B).

Safety guarantees:
- Reuses ``_PILLOW_LIMIT_LOCK`` and ``MAX_UNDERLAY_PIXELS`` from ``underlay_import.py``.
- Whitelists strictly JPEG, PNG, and WEBP (no HEIC/SVG/GIF/TIFF/bombs in v0.6).
- Applies ``ImageOps.exif_transpose()`` then copies raw pixel bytes into a brand-new RGB Image
  so ALL EXIF, GPS, XMP, IPTC, ICC profiles, comments, and stale thumbnails are stripped.
- Resolves photo files strictly inside ``photo_root`` rejecting ``..``, absolute paths, and symlinks.
- Atomic write + ``verify_photo_pdf()`` check with ``pypdf`` (verifies clauses, IDs, zero host path leaks).
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from scan2plan.documentation import (
    ELEMENT_KIND_LABELS_PL,
    MAX_DOSSIER_PHOTOS,
    MAX_PHOTO_UPLOAD_BYTES,
    DocumentationContext,
    DocumentationDossier,
    DocumentationError,
    PhotoAttachment,
    _validate_safe_relative_path,
    build_documentation_context,
    missing_text,
    sanitize_xml_text,
)
from scan2plan.models import Apartment
from scan2plan.pdf_export import _ensure_unicode_fonts
from scan2plan.underlay_import import MAX_UNDERLAY_PIXELS, _PILLOW_LIMIT_LOCK

_ALLOWED_PILLOW_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})


class PhotoPdfError(ValueError):
    """Raised when a photo attachment is missing, unsafe, unsupported, or unreadable."""


class PhotoPdfVerificationError(RuntimeError):
    """Raised when a generated photo PDF fails pypdf verification."""

    def __init__(self, result: PhotoPdfVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik PDF z dokumentacją fotograficzną nie przeszedł weryfikacji: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class SanitizedPhoto:
    """Cleaned metadata-free JPEG image bytes ready for safe embedding in PDF or ZIP."""

    data: bytes
    width_px: int
    height_px: int
    source_format: str
    content_type: str
    sha256: str
    had_exif: bool


@dataclass(frozen=True, slots=True)
class PhotoPdfVerificationResult:
    """Result of inspecting a generated photo PDF with pypdf."""

    path: Path
    page_count: int
    expected_page_count: int
    all_pages_have_draft_notice: bool
    has_project_id: bool
    all_photo_ids_present: bool
    orphan_warnings_present: bool
    leaked_host_path: bool
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def sanitize_photo_bytes(
    raw_bytes: bytes,
    *,
    max_bytes: int = MAX_PHOTO_UPLOAD_BYTES,
    max_pixels: int = MAX_UNDERLAY_PIXELS,
    max_dimension_px: int = 2400,
    jpeg_quality: int = 85,
) -> SanitizedPhoto:
    """Validate, EXIF-transpose, strip ALL metadata (EXIF/GPS/XMP/IPTC/ICC), and re-encode to JPEG."""
    if not raw_bytes:
        raise PhotoPdfError("Plik zdjęcia jest pusty (0 B).")
    if len(raw_bytes) > max_bytes:
        raise PhotoPdfError(
            f"Plik zdjęcia przekracza maksymalny limit rozmiaru ({max_bytes // (1024 * 1024)} MB)."
        )

    with _PILLOW_LIMIT_LOCK:
        old_limit = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = max_pixels
        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                fmt = (im.format or "").upper()
                if fmt not in _ALLOWED_PILLOW_FORMATS:
                    raise PhotoPdfError(
                        f"Nieobsługiwany format zdjęcia '{fmt or 'nieznany'}' "
                        f"(dozwolone wyłącznie JPG, PNG, WEBP; format HEIC nie jest obsługiwany w v0.6)."
                    )
                raw_w, raw_h = im.size
                if raw_w <= 0 or raw_h <= 0:
                    raise PhotoPdfError("Nieprawidłowe wymiary obrazu zdjęcia.")
                if raw_w * raw_h > max_pixels:
                    raise PhotoPdfError(
                        f"Zdjęcie ({raw_w}x{raw_h} = {raw_w * raw_h} px) przekracza limit {max_pixels} pikseli."
                    )
                had_exif = (
                    bool(im.getexif())
                    or ("exif" in im.info)
                    or ("xmp" in im.info)
                    or ("photoshop" in im.info)
                    or ("icc_profile" in im.info)
                )
                im.load()
                transposed = ImageOps.exif_transpose(im)

                # Flatten ANY transparency (RGBA, LA, PA, or tRNS on L/P/RGB) onto white before JPEG encoding.
                has_alpha = transposed.mode in ("RGBA", "LA", "PA") or (
                    "transparency" in transposed.info
                )
                if has_alpha:
                    rgba = transposed.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    rgb = bg
                elif transposed.mode != "RGB":
                    rgb = transposed.convert("RGB")
                else:
                    rgb = transposed

                if max(rgb.size) > max_dimension_px:
                    scale = max_dimension_px / float(max(rgb.size))
                    new_size = (
                        max(1, int(round(rgb.size[0] * scale))),
                        max(1, int(round(rgb.size[1] * scale))),
                    )
                    rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)

                # Rebuild a clean Image strictly from raw RGB pixel bytes: drops 100% of EXIF/GPS/XMP/IPTC/ICC.
                clean = Image.frombytes("RGB", rgb.size, rgb.tobytes())
                out = io.BytesIO()
                clean.save(out, format="JPEG", quality=jpeg_quality, optimize=True)
                jpeg_bytes = out.getvalue()
                width_px, height_px = clean.size
        except PhotoPdfError:
            raise
        except Image.DecompressionBombError as exc:
            raise PhotoPdfError("Zdjęcie przekracza bezpieczny limit liczby pikseli.") from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise PhotoPdfError("Nie udało się bezpiecznie odczytać obrazu zdjęcia.") from exc
        finally:
            Image.MAX_IMAGE_PIXELS = old_limit

    return SanitizedPhoto(
        data=jpeg_bytes,
        width_px=width_px,
        height_px=height_px,
        source_format=fmt,
        content_type="image/jpeg",
        sha256=hashlib.sha256(jpeg_bytes).hexdigest(),
        had_exif=had_exif,
    )


def _resolve_photo_file(photo_root: Path, rel_path: str) -> Path:
    try:
        norm = _validate_safe_relative_path(rel_path, "relative_path")
    except DocumentationError as exc:
        raise PhotoPdfError(str(exc)) from exc
    root_resolved = photo_root.resolve()
    parts = [p for p in norm.split("/") if p]
    cur = root_resolved
    for part in parts:
        if part in (".", ".."):
            raise PhotoPdfError("Niedozwolona ścieżka zdjęcia.")
        cur = cur / part
        try:
            if cur.is_symlink():
                raise PhotoPdfError("Odrzucono dowiązanie symboliczne (symlink) przy odczycie zdjęcia.")
        except PhotoPdfError:
            raise
        except OSError as exc:
            raise PhotoPdfError("Nie udało się zweryfikować ścieżki pliku zdjęcia.") from exc
    try:
        resolved = cur.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise PhotoPdfError("Ścieżka zdjęcia wskazuje poza dozwolony katalog roboczy.")
        if not resolved.exists():
            raise PhotoPdfError(f"Brak pliku zdjęcia '{norm}' w katalogu roboczym.")
        st = resolved.stat()
        if not stat.S_ISREG(st.st_mode):
            raise PhotoPdfError(f"Wskazana ścieżka zdjęcia nie jest zwykłym plikiem: '{norm}'.")
        if st.st_size > MAX_PHOTO_UPLOAD_BYTES:
            raise PhotoPdfError(
                f"Plik zdjęcia '{norm}' przekracza limit {MAX_PHOTO_UPLOAD_BYTES // (1024 * 1024)} MB."
            )
    except PhotoPdfError:
        raise
    except RuntimeError as exc:
        raise PhotoPdfError("Wykryto pętlę dowiązań symbolicznych przy odczycie zdjęcia.") from exc
    except OSError as exc:
        raise PhotoPdfError("Nie udało się odczytać metadanych pliku zdjęcia.") from exc
    return resolved


def _read_photo_bounded(path: Path, max_bytes: int = MAX_PHOTO_UPLOAD_BYTES) -> bytes:
    """Read a regular photo file without following symlinks and enforcing `max_bytes`."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        try:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise PhotoPdfError(
                        f"Plik zdjęcia przekracza limit {max_bytes // (1024 * 1024)} MB."
                    )
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)
    except PhotoPdfError:
        raise
    except OSError as exc:
        raise PhotoPdfError("Nie udało się bezpiecznie odczytać pliku zdjęcia.") from exc


def _fit_single_line(
    pdf: canvas.Canvas,
    text: str,
    font_name: str,
    font_size: float,
    max_width: float,
) -> str:
    if pdf.stringWidth(text, font_name, font_size) <= max_width:
        return text
    ellipsis = "…"
    lo, hi = 0, len(text)
    best = ellipsis
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip() + ellipsis
        if pdf.stringWidth(candidate, font_name, font_size) <= max_width:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _break_long_word(
    pdf: canvas.Canvas,
    word: str,
    font_name: str,
    font_size: float,
    max_width: float,
) -> list[str]:
    pieces: list[str] = []
    cur = ""
    for ch in word:
        candidate = cur + ch
        if not cur or pdf.stringWidth(candidate, font_name, font_size) <= max_width:
            cur = candidate
        else:
            pieces.append(cur)
            cur = ch
    if cur:
        pieces.append(cur)
    return pieces


def _wrap_line(
    pdf: canvas.Canvas,
    text: str,
    font_name: str,
    font_size: float,
    max_width: float,
    *,
    max_lines: int = 3,
) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    expanded: list[str] = []
    for w in words:
        if pdf.stringWidth(w, font_name, font_size) <= max_width:
            expanded.append(w)
        else:
            expanded.extend(_break_long_word(pdf, w, font_name, font_size, max_width))

    lines: list[str] = []
    current = expanded[0]
    truncated = False
    for token in expanded[1:]:
        candidate = f"{current} {token}"
        if pdf.stringWidth(candidate, font_name, font_size) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = token
            if len(lines) == max_lines:
                truncated = True
                break
    if not truncated:
        lines.append(current)
    elif lines:
        lines[-1] = _fit_single_line(pdf, lines[-1].rstrip() + " …", font_name, font_size, max_width)
    return lines[:max_lines]


def _draw_page_chrome(
    pdf: canvas.Canvas,
    font_reg: str,
    font_bold: str,
    ctx: DocumentationContext,
    page_num: int,
    total_pages: int,
    page_w: float,
    page_h: float,
) -> None:
    pdf.setFillColor(colors.HexColor("#FEF3C7"))
    pdf.rect(14 * mm, page_h - 18 * mm, page_w - 28 * mm, 8 * mm, fill=1, stroke=0)
    pdf.setFillColor(colors.HexColor("#7C2D12"))
    pdf.setFont(font_bold, 9)
    pdf.drawCentredString(page_w / 2.0, page_h - 15.2 * mm, sanitize_xml_text(ctx.draft_notice))

    right_text = _fit_single_line(
        pdf,
        sanitize_xml_text(f"{ctx.apartment.project_id} | rewizja r{ctx.revision}"),
        font_reg,
        8,
        62 * mm,
    )
    right_w = pdf.stringWidth(right_text, font_reg, 8)
    left_max_w = (page_w - 28 * mm) - right_w - 6 * mm
    left_text = _fit_single_line(
        pdf,
        sanitize_xml_text(f"Dokumentacja fotograficzna – {ctx.apartment.name}"),
        font_bold,
        10.5,
        max(40 * mm, left_max_w),
    )

    pdf.setFillColor(colors.HexColor("#0F172A"))
    pdf.setFont(font_bold, 10.5)
    pdf.drawString(14 * mm, page_h - 25 * mm, left_text)
    pdf.setFont(font_reg, 8)
    pdf.setFillColor(colors.HexColor("#475569"))
    pdf.drawRightString(page_w - 14 * mm, page_h - 25 * mm, right_text)

    pdf.setStrokeColor(colors.HexColor("#CBD5E1"))
    pdf.setLineWidth(0.5)
    pdf.line(14 * mm, 14 * mm, page_w - 14 * mm, 14 * mm)
    pdf.setFillColor(colors.HexColor("#64748B"))
    pdf.setFont(font_reg, 7.5)
    pdf.drawString(
        14 * mm,
        9.5 * mm,
        f"{ctx.draft_notice} | Obrazy oczyszczone z EXIF/GPS/XMP/IPTC | UTC: {ctx.generated_at_utc}",
    )
    pdf.drawRightString(page_w - 14 * mm, 9.5 * mm, f"Strona {page_num} / {total_pages}")


def _draw_photo_slot(
    pdf: canvas.Canvas,
    font_reg: str,
    font_bold: str,
    photo: PhotoAttachment,
    cleaned: SanitizedPhoto,
    *,
    is_orphan: bool,
    x: float,
    y_bottom: float,
    slot_w: float,
    slot_h: float,
) -> None:
    pdf.setStrokeColor(colors.HexColor("#CBD5E1"))
    pdf.setFillColor(colors.white)
    pdf.setLineWidth(0.6)
    pdf.rect(x, y_bottom, slot_w, slot_h, fill=1, stroke=1)

    meta_h = 31 * mm
    img_pad = 3 * mm
    box_x = x + img_pad
    box_y = y_bottom + meta_h + img_pad
    box_w = slot_w - 2 * img_pad
    box_h = slot_h - meta_h - 2 * img_pad

    aspect = cleaned.width_px / float(cleaned.height_px)
    if box_w / box_h > aspect:
        draw_h = box_h
        draw_w = draw_h * aspect
    else:
        draw_w = box_w
        draw_h = draw_w / aspect
    draw_x = box_x + (box_w - draw_w) / 2.0
    draw_y = box_y + (box_h - draw_h) / 2.0

    pdf.drawImage(
        ImageReader(io.BytesIO(cleaned.data)),
        draw_x,
        draw_y,
        width=draw_w,
        height=draw_h,
        preserveAspectRatio=True,
        mask=None,
    )

    # Metadata strip (31 mm tall: generous gap between wrapped caption and bottom data line)
    pdf.setFillColor(colors.HexColor("#F8FAFC"))
    pdf.rect(x + 0.3, y_bottom + 0.3, slot_w - 0.6, meta_h, fill=1, stroke=0)
    pdf.setStrokeColor(colors.HexColor("#E2E8F0"))
    pdf.line(x, y_bottom + meta_h, x + slot_w, y_bottom + meta_h)

    text_x = x + 4 * mm
    max_text_w = slot_w - 8 * mm
    ty = y_bottom + meta_h - 4.8 * mm

    pdf.setFillColor(colors.HexColor("#0F172A"))
    pdf.setFont(font_bold, 7.5)
    # Keep photo_id intact on the header line; fit filename within remaining width.
    header_full = sanitize_xml_text(f"{photo.photo_id}  |  {photo.filename}")
    if pdf.stringWidth(header_full, font_bold, 7.5) <= max_text_w:
        header_line = header_full
    else:
        id_prefix = sanitize_xml_text(f"{photo.photo_id}  |  ")
        rem_w = max_text_w - pdf.stringWidth(id_prefix, font_bold, 7.5)
        if rem_w >= 18 * mm:
            header_line = id_prefix + _fit_single_line(
                pdf, sanitize_xml_text(photo.filename), font_bold, 7.5, rem_w
            )
        else:
            header_line = sanitize_xml_text(photo.photo_id)
    pdf.drawString(text_x, ty, header_line)
    ty -= 4.5 * mm

    pdf.setFont(font_reg, 7.5)
    link_label = ELEMENT_KIND_LABELS_PL[photo.linked_element_kind]
    if photo.linked_element_id:
        link_label = f"{link_label}: {photo.linked_element_id}"
    if is_orphan:
        pdf.setFillColor(colors.HexColor("#B91C1C"))
        link_text = sanitize_xml_text(f"Powiązanie: {link_label} (nie występuje w bieżącej rewizji)")
    else:
        pdf.setFillColor(colors.HexColor("#334155"))
        link_text = sanitize_xml_text(f"Powiązanie: {link_label}")
    pdf.drawString(text_x, ty, _fit_single_line(pdf, link_text, font_reg, 7.5, max_text_w))
    ty -= 4.5 * mm

    pdf.setFillColor(colors.HexColor("#0F172A"))
    caption_text = f"Opis: {missing_text(photo.caption)}"
    for line in _wrap_line(pdf, sanitize_xml_text(caption_text), font_reg, 7.5, max_text_w, max_lines=3):
        pdf.drawString(text_x, ty, line)
        ty -= 3.7 * mm

    pdf.setFillColor(colors.HexColor("#64748B"))
    pdf.setFont(font_reg, 6.8)
    taken = missing_text(photo.taken_at)
    footer_line = _fit_single_line(
        pdf,
        sanitize_xml_text(
            f"Data: {taken} | {cleaned.width_px}x{cleaned.height_px} px | SHA-256: {photo.sha256[:16]}"
        ),
        font_reg,
        6.8,
        max_text_w,
    )
    pdf.drawString(text_x, y_bottom + 2.4 * mm, footer_line)


def verify_photo_pdf(
    path: Path,
    ctx: DocumentationContext,
    *,
    forbidden_host_path: Path | None = None,
) -> PhotoPdfVerificationResult:
    """Inspect a generated photo PDF with pypdf for page count, clauses, IDs, and path hygiene."""
    reader = PdfReader(str(path))
    reasons: list[str] = []
    expected_pages = 1 if not ctx.dossier.photos else math.ceil(len(ctx.dossier.photos) / 2)
    page_count = len(reader.pages)
    if page_count != expected_pages:
        reasons.append(f"Liczba stron PDF foto ({page_count}) != oczekiwane {expected_pages}.")

    page_texts = [p.extract_text() or "" for p in reader.pages]
    # Header AND footer must both carry draft_notice on every page (>= 2 occurrences per page).
    all_have_notice = bool(page_texts) and all(txt.count(ctx.draft_notice) >= 2 for txt in page_texts)
    if not all_have_notice:
        reasons.append("Nie każda strona PDF foto zawiera klauzulę roboczą w nagłówku i stopce.")

    full_text = "\n".join(page_texts)
    has_project_id = sanitize_xml_text(ctx.apartment.project_id) in full_text
    if not has_project_id:
        reasons.append("Brak identyfikatora projektu w PDF foto.")

    if not ctx.dossier.photos:
        all_photo_ids_present = True
        if "Brak załączonych zdjęć" not in full_text:
            reasons.append("Brak informacji o braku zdjęć na pustej karcie PDF foto.")
    else:
        missing_ids = [
            p.photo_id for p in ctx.dossier.photos if sanitize_xml_text(p.photo_id) not in full_text
        ]
        all_photo_ids_present = len(missing_ids) == 0
        if missing_ids:
            reasons.append(f"Brak identyfikatorów zdjęć w PDF foto: {', '.join(missing_ids[:5])}.")

    orphan_warnings_present = True
    for orphan in ctx.orphaned_photos:
        if (
            sanitize_xml_text(orphan.linked_element_id) not in full_text
            or "nie występuje w bieżącej rewizji" not in full_text
        ):
            orphan_warnings_present = False
            reasons.append(f"Brak ostrzeżenia o osieroconym powiązaniu zdjęcia '{orphan.photo_id}'.")

    leaked_host_path = False
    if forbidden_host_path is not None:
        host_str = str(forbidden_host_path.resolve())
        meta_text = str(reader.metadata or "")
        if host_str and (host_str in full_text or host_str in meta_text):
            leaked_host_path = True
            reasons.append("Wykryto wyciek ścieżki hosta w tekście lub metadanych PDF foto.")

    return PhotoPdfVerificationResult(
        path=path,
        page_count=page_count,
        expected_page_count=expected_pages,
        all_pages_have_draft_notice=all_have_notice,
        has_project_id=has_project_id,
        all_photo_ids_present=all_photo_ids_present,
        orphan_warnings_present=orphan_warnings_present,
        leaked_host_path=leaked_host_path,
        failure_reasons=tuple(reasons),
    )


def export_photo_pdf(
    apartment: Apartment,
    output_path: Path,
    dossier: DocumentationDossier | None = None,
    photo_root: Path | None = None,
    *,
    linked_relative_path: str | None = None,
    revision: int = 0,
    generated_at_utc: str | None = None,
    preloaded_sanitized_photos: Mapping[str, SanitizedPhoto] | None = None,
) -> PhotoPdfVerificationResult:
    """Export an audited A4 photo documentation PDF with EXIF/GPS/XMP/IPTC stripped from all images."""
    ctx = build_documentation_context(
        apartment,
        dossier,
        linked_relative_path=linked_relative_path,
        revision=revision,
        generated_at_utc=generated_at_utc,
    )
    if len(ctx.dossier.photos) > MAX_DOSSIER_PHOTOS:
        raise PhotoPdfError(f"Liczba zdjęć przekracza limit ({MAX_DOSSIER_PHOTOS}).")

    # Pre-validate and sanitize ALL photos BEFORE touching the output file.
    prepared_photos: list[tuple[PhotoAttachment, SanitizedPhoto]] = []
    if ctx.dossier.photos:
        for photo in ctx.dossier.photos:
            if (
                preloaded_sanitized_photos is not None
                and photo.photo_id in preloaded_sanitized_photos
            ):
                cleaned = preloaded_sanitized_photos[photo.photo_id]
            else:
                if photo_root is None:
                    raise PhotoPdfError(
                        "Wymagany jest katalog 'photo_root' do bezpiecznego odczytu zdjęć."
                    )
                resolved = _resolve_photo_file(photo_root, photo.relative_path)
                raw_bytes = _read_photo_bounded(resolved)
                cleaned = sanitize_photo_bytes(raw_bytes)
            prepared_photos.append((photo, cleaned))

    font_reg, font_bold = _ensure_unicode_fonts()
    page_w, page_h = A4
    total_pages = 1 if not prepared_photos else math.ceil(len(prepared_photos) / 2)
    orphan_ids = {o.photo_id for o in ctx.orphaned_photos}

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.stem}.tmp.", suffix=".pdf")
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        pdf = canvas.Canvas(str(tmp_path), pagesize=A4)
        pdf.setTitle(sanitize_xml_text(f"Dokumentacja fotograficzna – {ctx.apartment.project_id}"))

        if not prepared_photos:
            _draw_page_chrome(pdf, font_reg, font_bold, ctx, 1, 1, page_w, page_h)
            pdf.setFillColor(colors.HexColor("#475569"))
            pdf.setFont(font_reg, 10)
            pdf.drawCentredString(
                page_w / 2.0,
                page_h / 2.0,
                "Brak załączonych zdjęć w karcie lokalu.",
            )
            pdf.showPage()
        else:
            slot_w = page_w - 28 * mm
            slot_h = 118 * mm
            top_slot_y = page_h - 32 * mm - slot_h
            bot_slot_y = 19 * mm

            for page_idx in range(total_pages):
                _draw_page_chrome(pdf, font_reg, font_bold, ctx, page_idx + 1, total_pages, page_w, page_h)
                pair = prepared_photos[page_idx * 2 : page_idx * 2 + 2]
                for slot_idx, (photo, cleaned) in enumerate(pair):
                    sy = top_slot_y if slot_idx == 0 else bot_slot_y
                    _draw_photo_slot(
                        pdf,
                        font_reg,
                        font_bold,
                        photo,
                        cleaned,
                        is_orphan=(photo.photo_id in orphan_ids),
                        x=14 * mm,
                        y_bottom=sy,
                        slot_w=slot_w,
                        slot_h=slot_h,
                    )
                pdf.showPage()

        pdf.save()
        result = verify_photo_pdf(tmp_path, ctx, forbidden_host_path=photo_root)
        if not result.is_valid:
            raise PhotoPdfVerificationError(result)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return PhotoPdfVerificationResult(
        path=target,
        page_count=result.page_count,
        expected_page_count=result.expected_page_count,
        all_pages_have_draft_notice=result.all_pages_have_draft_notice,
        has_project_id=result.has_project_id,
        all_photo_ids_present=result.all_photo_ids_present,
        orphan_warnings_present=result.orphan_warnings_present,
        leaked_host_path=result.leaked_host_path,
        failure_reasons=result.failure_reasons,
    )
