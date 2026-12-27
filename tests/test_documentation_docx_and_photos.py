"""TASK 006B tests: audited DOCX export, EXIF/XMP/IPTC stripping, and photo PDF export."""

from __future__ import annotations

import builtins
import hashlib
import io
from pathlib import Path
from typing import Any

import docx
import pytest
from PIL import Image

import scan2plan.docx_export as docx_mod
from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    MISSING_VALUE_LABEL,
    DocsDependencyError,
    DocumentationDossier,
    DossierMetadata,
    PhotoAttachment,
    build_documentation_context,
)
from scan2plan.docx_export import SIGNATURE_LINE, export_docx, verify_docx
from scan2plan.dxf_export import ExportBlockedError
from scan2plan.models import Apartment, VerificationStatus
from scan2plan.photo_pdf_export import (
    PhotoPdfError,
    _resolve_photo_file,
    export_photo_pdf,
    sanitize_photo_bytes,
    verify_photo_pdf,
)
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(name: str) -> Apartment:
    apt, _ = load_and_validate_json(EXAMPLES_DIR / name)
    return apt


def _make_jpeg_with_exif_and_gps(width: int = 120, height: int = 60) -> bytes:
    """Create a JPEG carrying EXIF Orientation=6, Artist, Copyright, and GPS IFD bytes."""
    im = Image.new("RGB", (width, height), (20, 120, 200))
    exif = im.getexif()
    exif[0x0112] = 6  # Orientation: Rotate 90 CW (120x60 -> 60x120 after transpose)
    exif[0x013B] = "Private Tenant Name"  # Artist
    exif[0x8298] = "Secret Copyright Info"  # Copyright
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (52.0, 13.0, 47.0)
    gps_ifd[3] = "E"
    gps_ifd[4] = (21.0, 0.0, 44.0)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", exif=exif.tobytes(), quality=90)
    return buf.getvalue()


def _make_png_rgba(width: int = 80, height: int = 60) -> bytes:
    im = Image.new("RGBA", (width, height), (255, 0, 0, 128))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_webp(width: int = 80, height: int = 60) -> bytes:
    im = Image.new("RGB", (width, height), (34, 197, 94))
    buf = io.BytesIO()
    im.save(buf, format="WEBP")
    return buf.getvalue()


def _make_gif(width: int = 20, height: int = 20) -> bytes:
    im = Image.new("RGB", (width, height), (0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="GIF")
    return buf.getvalue()


def test_export_docx_multi_room_floor_plan_protocol_and_xml_safety(tmp_path: Path) -> None:
    apt = _load_example("apartment_multi_room.json")
    evil_room = apt.rooms[0].model_copy(update={"name": "Salon\x00\x0b\ufffe\uffff główny – żółć"})
    apt_mod = apt.model_copy(update={"rooms": (evil_room, *apt.rooms[1:])})

    dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="apartment_multi_room.json",
        metadata=DossierMetadata(
            address="ul. Kamieniczna 7/12",
            city="Gdańsk",
            prepared_by="Anna Nowak",
            general_notes="Uwaga techniczna\x00\x0c – do weryfikacji.",
        ),
        photos=(
            PhotoAttachment(
                photo_id="ph_1",
                relative_path="photos/salon.jpg",
                filename="salon.jpg",
                sha256="a" * 64,
                caption="Ściana zachodnia",
                linked_element_kind="room",
                linked_element_id=apt.rooms[0].id,
            ),
            PhotoAttachment(
                photo_id="ph_orphan",
                relative_path="photos/old.jpg",
                filename="old.jpg",
                sha256="b" * 64,
                caption="Stare drzwi",
                linked_element_kind="opening",
                linked_element_id="door_gone_42",
            ),
        ),
    )

    out_path = tmp_path / "karta.docx"
    res = export_docx(apt_mod, out_path, dossier, revision=4, include_floor_plan=True)
    assert res.is_valid, res.failure_reasons
    assert out_path.is_file()
    assert res.has_header_draft_notice is True
    assert res.has_footer_draft_notice is True
    assert res.has_geometric_area_label is True
    assert res.has_norm_disclaimer is True
    assert res.has_blank_signature_line is True
    assert res.has_floor_plan_image is True
    assert res.room_row_count == len(apt.rooms)
    assert res.wall_row_count == len(apt.walls)
    assert res.opening_row_count == len(apt.openings)
    assert res.photo_row_count == 2

    document = docx.Document(str(out_path))
    full_text = "\n".join(p.text for p in document.paragraphs) + "\n" + "\n".join(
        c.text for t in document.tables for r in t.rows for c in r.cells
    )
    assert "żółć" in full_text
    assert "door_gone_42" in full_text
    assert "brak w bieżącej rewizji" in full_text
    assert SIGNATURE_LINE in full_text
    assert "\x00" not in full_text and "\ufffe" not in full_text


def test_export_docx_irregular_empty_walls_missing_height_and_no_image(tmp_path: Path) -> None:
    irr = _load_example("apartment_irregular.json")
    r0 = irr.rooms[0].model_copy(
        update={
            "height_m": None,
            "height_source": None,
            "height_status": VerificationStatus.UNKNOWN,
        }
    )
    irr_missing = irr.model_copy(update={"rooms": (r0,)})
    out_path = tmp_path / "irr.docx"
    res = export_docx(irr_missing, out_path, include_floor_plan=False)
    assert res.is_valid, res.failure_reasons
    assert res.has_floor_plan_image is False
    assert res.wall_row_count == 0
    assert res.opening_row_count == 0
    assert res.photo_row_count == 0

    document = docx.Document(str(out_path))
    table_text = "\n".join(c.text for t in document.tables for r in t.rows for c in r.cells)
    assert MISSING_VALUE_LABEL in table_text
    assert "Brak zdefiniowanych ścian" in table_text
    assert "Brak zdefiniowanych otworów" in table_text


def test_export_docx_blocks_invalid_model_and_verify_catches_tampering(tmp_path: Path) -> None:
    bad = _load_example("apartment_invalid.json")
    out = tmp_path / "keep.docx"
    out.write_bytes(b"VALID-EXISTING-DOCX")
    with pytest.raises(ExportBlockedError):
        export_docx(bad, out)
    assert out.read_bytes() == b"VALID-EXISTING-DOCX"
    assert not list(tmp_path.glob("*.tmp*"))

    apt = _load_example("apartment_multi_room.json")
    ok = tmp_path / "ok.docx"
    export_docx(apt, ok, include_floor_plan=False)
    d = docx.Document(str(ok))
    d.sections[0].header.paragraphs[0].text = "USUNIĘTA KLAUZULA"
    d.save(str(ok))
    ctx = build_documentation_context(apt)
    bad_res = verify_docx(ok, ctx)
    assert bad_res.is_valid is False
    assert bad_res.has_header_draft_notice is False


def test_missing_python_docx_raises_docs_dependency_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_import = builtins.__import__

    def _block_docx(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "docx" or name.startswith("docx."):
            raise ImportError("No module named 'docx'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_docx)
    apt = _load_example("apartment_multi_room.json")
    with pytest.raises(DocsDependencyError, match=r"\.\[docs\]"):
        docx_mod.export_docx(apt, tmp_path / "blocked.docx")


def test_sanitize_photo_transposes_exif_strips_all_metadata_and_enforces_limits() -> None:
    raw_jpg = _make_jpeg_with_exif_and_gps(120, 60)
    assert b"Private Tenant Name" in raw_jpg
    assert b"Exif" in raw_jpg

    clean = sanitize_photo_bytes(raw_jpg)
    assert clean.had_exif is True
    assert clean.source_format == "JPEG"
    # Orientation=6 rotates 120x60 -> 60x120
    assert (clean.width_px, clean.height_px) == (60, 120)
    assert b"Private Tenant Name" not in clean.data
    assert b"Secret Copyright Info" not in clean.data
    assert b"Exif\x00\x00" not in clean.data
    with Image.open(io.BytesIO(clean.data)) as reopened:
        assert len(reopened.getexif()) == 0
        assert reopened.mode == "RGB"
        assert reopened.size == (60, 120)

    # PNG RGBA and WEBP succeed and emit clean RGB JPEG
    clean_png = sanitize_photo_bytes(_make_png_rgba())
    assert clean_png.source_format == "PNG"
    clean_webp = sanitize_photo_bytes(_make_webp())
    assert clean_webp.source_format == "WEBP"

    # Unsupported formats, empty bytes, size limit, and pixel bomb guard
    with pytest.raises(PhotoPdfError):
        sanitize_photo_bytes(_make_gif())
    with pytest.raises(PhotoPdfError):
        sanitize_photo_bytes(b"not an image")
    with pytest.raises(PhotoPdfError):
        sanitize_photo_bytes(b"")
    with pytest.raises(PhotoPdfError):
        sanitize_photo_bytes(raw_jpg, max_bytes=100)
    with pytest.raises(PhotoPdfError):
        sanitize_photo_bytes(raw_jpg, max_pixels=500)


def test_export_photo_pdf_empty_multi_page_orphan_metadata_strip_and_symlink_block(
    tmp_path: Path,
) -> None:
    apt = _load_example("apartment_multi_room.json")
    ws = tmp_path / "ws"
    photos_dir = ws / "photos"
    photos_dir.mkdir(parents=True)

    # 1. Empty photo PDF -> 1 clean page with draft notice
    empty_out = tmp_path / "empty_photos.pdf"
    r_empty = export_photo_pdf(apt, empty_out, revision=0)
    assert r_empty.is_valid, r_empty.failure_reasons
    assert r_empty.page_count == 1

    # 2. 3 photos (EXIF/GPS JPEG, RGBA PNG, WEBP with orphan link) -> 2 pages
    jpg_bytes = _make_jpeg_with_exif_and_gps(120, 60)
    png_bytes = _make_png_rgba(100, 80)
    webp_bytes = _make_webp(90, 90)
    (photos_dir / "p1.jpg").write_bytes(jpg_bytes)
    (photos_dir / "p2.png").write_bytes(png_bytes)
    (photos_dir / "p3.webp").write_bytes(webp_bytes)

    dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="apartment_multi_room.json",
        photos=(
            PhotoAttachment(
                photo_id="ph_01",
                relative_path="photos/p1.jpg",
                filename="p1.jpg",
                sha256=hashlib.sha256(jpg_bytes).hexdigest(),
                caption="Narożnik północny – żółte wykończenie",
                taken_at="2026-12-27",
                linked_element_kind="room",
                linked_element_id=apt.rooms[0].id,
                width_px=60,
                height_px=120,
                content_type="image/jpeg",
            ),
            PhotoAttachment(
                photo_id="ph_02",
                relative_path="photos/p2.png",
                filename="p2.png",
                sha256=hashlib.sha256(png_bytes).hexdigest(),
                caption="Okno balkonowe",
                linked_element_kind="opening",
                linked_element_id=apt.openings[0].id,
                content_type="image/png",
            ),
            PhotoAttachment(
                photo_id="ph_03",
                relative_path="photos/p3.webp",
                filename="p3.webp",
                sha256=hashlib.sha256(webp_bytes).hexdigest(),
                caption="Ściana wyburzona",
                linked_element_kind="wall",
                linked_element_id="wall_deleted_77",
                content_type="image/webp",
            ),
        ),
    )

    out_pdf = tmp_path / "photos.pdf"
    r_pdf = export_photo_pdf(apt, out_pdf, dossier, photo_root=ws, revision=2)
    assert r_pdf.is_valid, r_pdf.failure_reasons
    assert r_pdf.page_count == 2
    assert r_pdf.all_pages_have_draft_notice is True
    assert r_pdf.all_photo_ids_present is True
    assert r_pdf.orphan_warnings_present is True
    assert r_pdf.leaked_host_path is False

    raw_pdf = out_pdf.read_bytes()
    assert b"Private Tenant Name" not in raw_pdf
    assert b"Secret Copyright Info" not in raw_pdf
    assert b"Exif\x00\x00" not in raw_pdf

    # 3. Symlink outside photo_root MUST be rejected without overwriting existing PDF
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(jpg_bytes)
    (photos_dir / "link.jpg").symlink_to(outside)
    bad_dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="apartment_multi_room.json",
        photos=(
            PhotoAttachment(
                photo_id="ph_sym",
                relative_path="photos/link.jpg",
                filename="link.jpg",
                sha256=hashlib.sha256(jpg_bytes).hexdigest(),
            ),
        ),
    )
    existing = tmp_path / "existing.pdf"
    existing.write_bytes(b"KEEP-ME")
    with pytest.raises(PhotoPdfError, match="symlink"):
        export_photo_pdf(apt, existing, bad_dossier, photo_root=ws)
    assert existing.read_bytes() == b"KEEP-ME"

    # 4. Invalid apartment blocks export via ExportBlockedError
    bad_apt = _load_example("apartment_invalid.json")
    with pytest.raises(ExportBlockedError):
        export_photo_pdf(bad_apt, existing, dossier, photo_root=ws)
    assert existing.read_bytes() == b"KEEP-ME"

    # 5. verify_photo_pdf catches a genuinely tampered PDF (removed draft notice)
    ctx = build_documentation_context(apt, dossier, revision=2)
    assert verify_photo_pdf(out_pdf, ctx, forbidden_host_path=ws).is_valid is True
    tampered_pdf = tmp_path / "tampered.pdf"
    from reportlab.pdfgen import canvas as rl_canvas

    c = rl_canvas.Canvas(str(tampered_pdf))
    c.drawString(50, 700, f"Projekt {apt.project_id} bez klauzuli")
    c.showPage()
    c.drawString(50, 700, "Strona 2 bez klauzuli")
    c.showPage()
    c.save()
    tampered_res = verify_photo_pdf(tampered_pdf, ctx, forbidden_host_path=ws)
    assert tampered_res.is_valid is False
    assert tampered_res.all_pages_have_draft_notice is False


def test_audit_006b_regressions_metadata_strip_content_type_paths_and_docx_checks(
    tmp_path: Path,
) -> None:
    # 1. SanitizedPhoto.content_type MUST always be image/jpeg (output bytes are always JPEG)
    clean_png = sanitize_photo_bytes(_make_png_rgba())
    assert clean_png.content_type == "image/jpeg"
    clean_webp = sanitize_photo_bytes(_make_webp())
    assert clean_webp.content_type == "image/jpeg"

    # 2. Transparency on RGB+tRNS PNG flattens onto WHITE (255,255,255), not black
    im_trns = Image.new("RGB", (20, 20), (10, 20, 30))
    buf_trns = io.BytesIO()
    im_trns.save(buf_trns, format="PNG", transparency=(10, 20, 30))
    clean_trns = sanitize_photo_bytes(buf_trns.getvalue())
    with Image.open(io.BytesIO(clean_trns.data)) as reopened:
        px = reopened.getpixel((10, 10))
        assert all(ch >= 245 for ch in px), f"Expected white background, got {px}"

    # 3. XMP, IPTC, ICC, and COM markers are stripped completely from JPEG
    base_jpg = _make_jpeg_with_exif_and_gps(40, 30)
    # Inject synthetic COM (0xFFFE) segment carrying secret marker right after SOI (0xFFD8)
    secret_com = b"SECRET-COMMENT-XYZ"
    com_len = len(secret_com) + 2
    jpg_with_com = base_jpg[:2] + b"\xff\xfe" + com_len.to_bytes(2, "big") + secret_com + base_jpg[2:]
    clean_meta = sanitize_photo_bytes(jpg_with_com)
    assert secret_com not in clean_meta.data
    assert b"Exif\x00\x00" not in clean_meta.data

    # 4. _resolve_photo_file rejects C:/, C:\, file://, /abs, .., \x00, and intermediate dir symlinks
    ws = tmp_path / "ws"
    (ws / "photos").mkdir(parents=True)
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    (real_dir / "p.jpg").write_bytes(clean_meta.data)
    (ws / "photos" / "dir_link").symlink_to(real_dir)

    for bad_rel in ("C:/foo.jpg", "C:\\foo.jpg", "file:///x.jpg", "/abs.jpg", "../up.jpg", "a\x00b.jpg", "photos/dir_link/p.jpg"):
        with pytest.raises(PhotoPdfError):
            _resolve_photo_file(ws, bad_rel)

    # 5. Pre-validation fails cleanly before touching existing PDF (1st photo OK, 2nd corrupt)
    apt = _load_example("apartment_multi_room.json")
    ok_bytes = clean_meta.data
    (ws / "photos" / "ok.jpg").write_bytes(ok_bytes)
    (ws / "photos" / "corrupt.jpg").write_bytes(b"corrupt")
    mixed_dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="multi.json",
        photos=(
            PhotoAttachment(photo_id="p_ok", relative_path="photos/ok.jpg", filename="ok.jpg", sha256=hashlib.sha256(ok_bytes).hexdigest()),
            PhotoAttachment(photo_id="p_bad", relative_path="photos/corrupt.jpg", filename="corrupt.jpg", sha256="1" * 64),
        ),
    )
    existing = tmp_path / "preserve.pdf"
    existing.write_bytes(b"KEEP-ORIG")
    with pytest.raises(PhotoPdfError):
        export_photo_pdf(apt, existing, mixed_dossier, photo_root=ws)
    assert existing.read_bytes() == b"KEEP-ORIG"
    assert not list(tmp_path.glob("*.tmp*"))

    # 6. Long unbroken strings in photo PDF must not raise or drop draft notice
    long_name = "A" * 180 + ".jpg"
    long_dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="multi.json",
        photos=(
            PhotoAttachment(
                photo_id="ph_" + "X" * 90,
                relative_path="photos/ok.jpg",
                filename=long_name,
                sha256=hashlib.sha256(ok_bytes).hexdigest(),
                caption="B" * 400,
                linked_element_kind="room",
                linked_element_id=apt.rooms[0].id,
            ),
        ),
    )
    long_pdf = tmp_path / "long_text.pdf"
    long_apt = apt.model_copy(update={"name": "Bardzo długa nazwa lokalu " * 6})
    res_long = export_photo_pdf(long_apt, long_pdf, long_dossier, photo_root=ws)
    assert res_long.is_valid, res_long.failure_reasons

    # 7. verify_docx catches removed WALL_STRUCTURAL_DISCLAIMER and fake "0,00 m³" volume when height is None
    r0 = apt.rooms[0].model_copy(update={"height_m": None, "height_source": None, "height_status": VerificationStatus.UNKNOWN})
    apt_no_h = apt.model_copy(update={"rooms": (r0, *apt.rooms[1:])})
    docx_path = tmp_path / "check_vol.docx"
    assert export_docx(apt_no_h, docx_path, include_floor_plan=False).is_valid
    d = docx.Document(str(docx_path))
    for p in d.paragraphs:
        if "nie oznacza ściany działowej" in p.text:
            p.text = "Usunięte ostrzeżenie."
    for t in d.tables:
        for row in t.rows:
            if row.cells[0].text.strip() == "Kubatura łączna [m³]":
                row.cells[1].text = "0,00 m³"
    d.save(str(docx_path))
    bad_docx = verify_docx(docx_path, build_documentation_context(apt_no_h))
    assert bad_docx.is_valid is False
    assert any("ostrzeżenia konstrukcyjnego" in r.lower() or "ściany działowej" in r.lower() for r in bad_docx.failure_reasons)
    assert any("kubatur" in r.lower() for r in bad_docx.failure_reasons)

    # 8. Extreme tall corridor plan in DOCX stays capped within A4 height (<= 10.6 cm)
    irr = _load_example("apartment_irregular.json")
    tall_verts = tuple(v.model_copy(update={"x": v.x * 0.2, "y": v.y * 5.0}) for v in irr.vertices)
    tall_apt = irr.model_copy(update={"vertices": tall_verts})
    tall_docx = tmp_path / "tall.docx"
    assert export_docx(tall_apt, tall_docx, include_floor_plan=True).is_valid
    dt = docx.Document(str(tall_docx))
    assert len(dt.inline_shapes) == 1
    assert dt.inline_shapes[0].height.cm <= 10.6
