"""Tests for importing archival PNG, JPG, PDF, and DXF floor-plan underlays (v0.3)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import ezdxf
import pytest
from PIL import Image
from pypdf import PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from scan2plan.dxf_import import DxfImportError, inspect_dxf_underlay
from scan2plan.models import UnderlayCoordinateSpace, UnderlayFormat, VerificationStatus
from scan2plan.underlay_import import (
    UnderlayImportError,
    compute_file_sha256,
    import_underlay,
)


def _create_scaled_pdf(path: Path, scale: int = 50) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    w_pt = 4.0 * (1000.0 / scale) * mm
    h_pt = 3.0 * (1000.0 / scale) * mm
    c.setLineWidth(1.5)
    c.rect(30 * mm, 100 * mm, w_pt, h_pt, stroke=1, fill=0)
    c.drawString(30 * mm, 92 * mm, f"Rzut archiwalny DEMO 1:{scale}")
    c.showPage()
    c.save()


def _create_dxf_mm(path: Path, *, unitless: bool = False) -> None:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 0 if unitless else 4  # 4 = mm, 0 = unitless
    msp = doc.modelspace()
    doc.layers.add("WALLS")
    doc.layers.add("FURNITURE")
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((4000, 0), (4000, 3000), dxfattribs={"layer": "WALLS"})
    msp.add_lwpolyline(
        [(4000, 3000), (0, 3000), (0, 0)],
        dxfattribs={"layer": "WALLS"},
    )
    msp.add_circle((2000, 1500), radius=300, dxfattribs={"layer": "FURNITURE"})
    doc.saveas(path)


def test_import_png_and_jpg_with_exif_transpose_without_mutating_source(tmp_path: Path) -> None:
    png_path = tmp_path / "plan.png"
    img = Image.new("RGB", (800, 600), color=(255, 255, 255))
    img.save(png_path)
    orig_hash = hashlib.sha256(png_path.read_bytes()).hexdigest()

    ref = import_underlay(png_path, underlay_id="und_png")
    assert ref.id == "und_png"
    assert ref.source_format == UnderlayFormat.PNG
    assert ref.coordinate_space == UnderlayCoordinateSpace.IMAGE_PX
    assert ref.source_sha256 == orig_hash
    assert ref.width_units == 800.0
    assert ref.height_units == 600.0
    assert ref.calibration is None
    assert compute_file_sha256(png_path) == orig_hash

    # JPG with EXIF Orientation=6 (90° CW -> displayed dimensions swapped 600x800!)
    jpg_path = tmp_path / "rotated.jpg"
    raw_jpg = Image.new("RGB", (800, 600), color=(240, 240, 240))
    exif = raw_jpg.getexif()
    exif[274] = 6  # Rotate 90 CW
    raw_jpg.save(jpg_path, format="JPEG", exif=exif.tobytes())
    jpg_orig_hash = compute_file_sha256(jpg_path)

    norm_png = tmp_path / "rotated_norm.png"
    jpg_ref = import_underlay(jpg_path, render_png_path=norm_png)
    assert jpg_ref.source_format == UnderlayFormat.JPG
    assert jpg_ref.width_units == 600.0
    assert jpg_ref.height_units == 800.0
    assert jpg_ref.render_image_path == str(norm_png)
    assert norm_png.is_file()
    with Image.open(norm_png) as out_im:
        assert out_im.size == (600, 800)
    # Original source file remains untouched
    assert compute_file_sha256(jpg_path) == jpg_orig_hash


def test_import_image_rejects_decompression_bomb_and_corrupt_file(tmp_path: Path) -> None:
    png_path = tmp_path / "big.png"
    Image.new("RGB", (200, 200), color=(255, 255, 255)).save(png_path)
    with pytest.raises(UnderlayImportError, match="limit|rozdzielcz|pikseli"):
        import_underlay(png_path, max_pixels=10_000)

    bad_path = tmp_path / "corrupt.png"
    bad_path.write_bytes(b"not a real png file")
    with pytest.raises(UnderlayImportError):
        import_underlay(bad_path)


def test_import_pdf_metadata_render_and_declared_scale_remains_unverified(tmp_path: Path) -> None:
    pdf_path = tmp_path / "archival_1_50.pdf"
    _create_scaled_pdf(pdf_path, scale=50)
    src_hash = compute_file_sha256(pdf_path)

    # Without rendering -> PDF_PT coordinate space
    ref_pt = import_underlay(pdf_path, declared_scale=50)
    assert ref_pt.source_format == UnderlayFormat.PDF
    assert ref_pt.coordinate_space == UnderlayCoordinateSpace.PDF_PT
    assert ref_pt.pdf_page == 1
    assert ref_pt.pdf_page_count == 1
    assert ref_pt.pdf_page_width_pt == pytest.approx(A4[0], abs=0.5)
    assert ref_pt.pdf_page_height_pt == pytest.approx(A4[1], abs=0.5)
    assert ref_pt.source_sha256 == src_hash
    assert ref_pt.calibration is not None
    assert ref_pt.calibration.declared_scale_denom == 50
    assert ref_pt.calibration.status == VerificationStatus.UNVERIFIED
    # 1:50 -> 1 pt = (50/1000) * (25.4/72) m
    assert ref_pt.calibration.meters_per_unit == pytest.approx(
        (50.0 / 1000.0) * (25.4 / 72.0), rel=1e-9
    )

    # With rendering at 150 DPI -> IMAGE_PX coordinate space
    rendered = tmp_path / "page1.png"
    ref_px = import_underlay(pdf_path, pdf_dpi=150.0, render_png_path=rendered, declared_scale=50)
    assert ref_px.coordinate_space == UnderlayCoordinateSpace.IMAGE_PX
    assert ref_px.pdf_dpi == 150.0
    assert rendered.is_file()
    assert ref_px.calibration is not None
    assert ref_px.calibration.status == VerificationStatus.UNVERIFIED
    assert ref_px.calibration.meters_per_unit == pytest.approx(
        (50.0 / 1000.0) * (25.4 / 150.0), rel=1e-9
    )
    assert compute_file_sha256(pdf_path) == src_hash


def test_import_pdf_rejects_encrypted_bad_page_and_bad_dpi(tmp_path: Path) -> None:
    pdf_path = tmp_path / "plain.pdf"
    _create_scaled_pdf(pdf_path)

    with pytest.raises(UnderlayImportError, match="stron"):
        import_underlay(pdf_path, pdf_page=2)
    with pytest.raises(UnderlayImportError, match="DPI|dpi"):
        import_underlay(pdf_path, pdf_dpi=10.0)

    enc_path = tmp_path / "encrypted.pdf"
    writer = PdfWriter()
    writer.append(str(pdf_path))
    writer.encrypt("secret123")
    with enc_path.open("wb") as fh:
        writer.write(fh)

    with pytest.raises(UnderlayImportError, match="zaszyfrowan"):
        import_underlay(enc_path)


def test_import_pdf_falls_back_to_embedded_image_when_pdftoppm_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Create a PDF containing an embedded raster image
    img_path = tmp_path / "scan.png"
    Image.new("RGB", (600, 400), color=(230, 230, 230)).save(img_path)
    pdf_path = tmp_path / "scanned.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=A4)
    c.drawImage(str(img_path), 0, 0, width=A4[0], height=A4[1])
    c.showPage()
    c.save()

    monkeypatch.setattr("scan2plan.underlay_import.shutil.which", lambda _name: None)
    rendered = tmp_path / "fallback.png"
    ref = import_underlay(pdf_path, render_png_path=rendered)
    assert rendered.is_file()
    assert ref.coordinate_space == UnderlayCoordinateSpace.IMAGE_PX
    assert ref.width_units == 600.0
    assert ref.height_units == 400.0

    # Pure vector PDF with no embedded image and no pdftoppm -> explicit clear error
    vec_pdf = tmp_path / "vector_only.pdf"
    _create_scaled_pdf(vec_pdf)
    with pytest.raises(UnderlayImportError, match="pdftoppm"):
        import_underlay(vec_pdf, render_png_path=tmp_path / "vec_out.png")


def test_import_dxf_units_layers_unsupported_entities_and_unitless_guard(tmp_path: Path) -> None:
    dxf_mm = tmp_path / "plan_mm.dxf"
    _create_dxf_mm(dxf_mm, unitless=False)

    insp_all = inspect_dxf_underlay(dxf_mm)
    assert insp_all.unsupported_entity_counts.get("CIRCLE") == 1

    insp = inspect_dxf_underlay(dxf_mm, layer_filter="WALLS")
    assert insp.units_code == 4
    assert insp.declared_units == "mm"
    assert len(insp.segments) == 4  # 2 LINE + 2 segments from LWPOLYLINE
    assert "CIRCLE" not in insp.unsupported_entity_counts
    assert insp.bounds == pytest.approx((0.0, 0.0, 4000.0, 3000.0), abs=1e-6)

    ref_mm = import_underlay(dxf_mm, dxf_layer="WALLS")
    assert ref_mm.source_format == UnderlayFormat.DXF
    assert ref_mm.coordinate_space == UnderlayCoordinateSpace.DXF_UNITS
    assert ref_mm.dxf_declared_units == "mm"
    assert ref_mm.dxf_layer_filter == "WALLS"
    assert ref_mm.calibration is not None
    assert ref_mm.calibration.meters_per_unit == pytest.approx(0.001, rel=1e-12)
    assert ref_mm.calibration.y_axis_inverted is False
    assert ref_mm.calibration.status == VerificationStatus.UNVERIFIED
    assert "CIRCLE" not in ref_mm.dxf_unsupported_entity_counts

    ref_all = import_underlay(dxf_mm)
    assert ref_all.dxf_unsupported_entity_counts["CIRCLE"] == 1

    # Unitless DXF ($INSUNITS=0): must NOT guess units!
    dxf_unitless = tmp_path / "plan_unitless.dxf"
    _create_dxf_mm(dxf_unitless, unitless=True)
    ref_ul = import_underlay(dxf_unitless)
    assert ref_ul.dxf_units_code == 0
    assert ref_ul.dxf_declared_units is None
    assert ref_ul.calibration is None

    # Explicit override units works cleanly
    ref_override = import_underlay(dxf_unitless, dxf_units="cm")
    assert ref_override.calibration is not None
    assert ref_override.calibration.meters_per_unit == pytest.approx(0.01, rel=1e-12)

    # Corrupt DXF raises DxfImportError
    bad_dxf = tmp_path / "broken.dxf"
    bad_dxf.write_text("NOT A DXF", encoding="utf-8")
    with pytest.raises(DxfImportError):
        inspect_dxf_underlay(bad_dxf)


def test_import_rejects_unsupported_extension_and_dwg(tmp_path: Path) -> None:
    dwg_path = tmp_path / "plan.dwg"
    dwg_path.write_bytes(b"AC1024")
    with pytest.raises(UnderlayImportError, match="DWG|nieobsługiwan"):
        import_underlay(dwg_path)
