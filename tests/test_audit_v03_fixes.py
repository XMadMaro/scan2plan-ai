"""Regression tests covering all 9 findings from the independent v0.3 QA audit (RED -> GREEN)."""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import ezdxf
import pytest
from PIL import Image
from pypdf import PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from scan2plan.calibration import (
    CalibrationError,
    CalibrationInput,
    calibrate_from_points,
    calibrate_underlay,
    calibration_from_declared_scale,
    calibration_from_dxf_units,
    underlay_to_model,
)
from scan2plan.dxf_import import DxfImportError, inspect_dxf_underlay
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    ControlCheckResult,
    ControlMeasurement,
    MeasurementSource,
    OpeningType,
    Point2D,
    PointUV,
    Room,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
    VerificationStatus,
    Vertex,
)
from scan2plan.svg_export import export_underlay_overlay_svg, verify_svg
from scan2plan.underlay_import import UnderlayImportError, import_underlay
from scan2plan.validation import validate_apartment
from scan2plan.vectorization import (
    VectorizationError,
    VectorizationInput,
    VectorizedOpeningInput,
    VectorizedRoomInput,
    VectorizedSegmentInput,
    VectorizedVertexInput,
    vectorize_from_underlay,
)


def _base_v12_apartment(tmp_path: Path) -> Apartment:
    png_path = tmp_path / "base.png"
    Image.new("RGB", (1000, 800), color=(255, 255, 255)).save(png_path)
    und = import_underlay(png_path, underlay_id="und_base")
    cal_und = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.02,
            control_measurements=(
                ControlMeasurement(
                    id="chk_v",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=300),
                    expected_distance_m=3.0,
                ),
            ),
        ),
    )
    return Apartment(
        schema_version="1.2",
        project_id="AUD-V03",
        name="Audit v0.3",
        state=ApartmentState.ARCHIVAL,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, source=MeasurementSource.ARCHIVED_DOCUMENT),
            Vertex(id="v2", x=4.0, y=0.0, source=MeasurementSource.ARCHIVED_DOCUMENT),
            Vertex(id="v3", x=4.0, y=3.0, source=MeasurementSource.ARCHIVED_DOCUMENT),
            Vertex(id="v4", x=0.0, y=3.0, source=MeasurementSource.ARCHIVED_DOCUMENT),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4"),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1"),
        ),
        rooms=(Room(id="r1", name="Pokój", vertex_ids=("v1", "v2", "v3", "v4")),),
        underlay=cal_und,
    )


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scan2plan", *args],
        capture_output=True,
        text=True,
        check=False,
    )


# --- CRITICAL-1: Tampered/NaN underlay validation, underlay_to_model finiteness, verify_svg NaN ---


def test_critical_1_validation_blocks_forged_calibration_and_nested_nan(tmp_path: Path) -> None:
    apt = _base_v12_apartment(tmp_path)
    assert apt.underlay is not None and apt.underlay.calibration is not None
    und = apt.underlay
    cal = und.calibration
    chk = cal.control_checks[0]

    cases: list[tuple[str, Apartment]] = [
        (
            "forged_within_tolerance",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={
                                    "control_checks": (
                                        chk.model_copy(update={"discrepancy_m": 0.50, "within_tolerance": True}),
                                    )
                                }
                            )
                        }
                    )
                }
            ),
        ),
        (
            "forged_calibrated_distance",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={
                                    "control_checks": (
                                        chk.model_copy(
                                            update={
                                                "point_a": PointUV(u=0, v=400),
                                                "point_b": PointUV(u=0, v=300),  # 1.0 m, not 3.0 m!
                                                "calibrated_distance_m": 3.0,
                                                "discrepancy_m": 0.0,
                                                "signed_discrepancy_m": 0.0,
                                                "discrepancy_pct": 0.0,
                                                "within_tolerance": True,
                                            }
                                        ),
                                    )
                                }
                            )
                        }
                    )
                }
            ),
        ),
        (
            "forged_meters_per_unit",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={"calibration": cal.model_copy(update={"meters_per_unit": 0.50})}
                    )
                }
            ),
        ),
        (
            "degenerate_ref_ab",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={"reference_point_b": cal.reference_point_a}
                            )
                        }
                    )
                }
            ),
        ),
        (
            "nan_origin_underlay",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={"origin_underlay": PointUV(u=math.nan, v=0.0)}
                            )
                        }
                    )
                }
            ),
        ),
        (
            "nan_origin_model",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={"origin_model_m": Point2D(x=math.nan, y=0.0)}
                            )
                        }
                    )
                }
            ),
        ),
        (
            "nan_ref_point",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={"reference_point_a": PointUV(u=math.inf, v=0.0)}
                            )
                        }
                    )
                }
            ),
        ),
        (
            "nan_anisotropy_ratio",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={"calibration": cal.model_copy(update={"anisotropy_ratio": math.nan})}
                    )
                }
            ),
        ),
        (
            "nan_pdf_page_size",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(update={"pdf_page_width_pt": math.nan})
                }
            ),
        ),
        (
            "coord_space_mismatch",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={
                            "calibration": cal.model_copy(
                                update={"coordinate_space": UnderlayCoordinateSpace.DXF_UNITS}
                            )
                        }
                    )
                }
            ),
        ),
        (
            "blank_render_image_path",
            apt.model_copy(update={"underlay": und.model_copy(update={"render_image_path": "   "})}),
        ),
        (
            "underlay_id_collides_vertex",
            apt.model_copy(update={"underlay": und.model_copy(update={"id": "v1"})}),
        ),
        (
            "duplicate_control_check_ids",
            apt.model_copy(
                update={
                    "underlay": und.model_copy(
                        update={"calibration": cal.model_copy(update={"control_checks": (chk, chk)})}
                    )
                }
            ),
        ),
    ]

    for name, bad_apt in cases:
        rep = validate_apartment(bad_apt)
        assert rep.is_valid is False, f"Case '{name}' unexpectedly passed validation!"

    # underlay_to_model must also reject non-finite origin_underlay
    bad_cal = cal.model_copy(update={"origin_underlay": PointUV(u=math.nan, v=0.0)})
    with pytest.raises(CalibrationError):
        underlay_to_model(PointUV(u=10, v=20), bad_cal)

    # verify_svg must reject NaN inside SVG transform/line attributes
    nan_svg = tmp_path / "nan.svg"
    nan_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<g id="layer-underlay"><image transform="matrix(nan 0 0 1 0 0)" href="data:image/png;base64,AA=="/></g>'
        '<polygon data-room-id="r1" points="0,0 10,0 10,10"/>'
        '<line data-segment-id="s1" x1="0" y1="0" x2="10" y2="0"/>'
        '<line data-segment-id="s2" x1="10" y1="0" x2="10" y2="10"/>'
        '<line data-segment-id="s3" x1="10" y1="10" x2="0" y2="10"/>'
        '<line data-segment-id="s4" x1="0" y1="10" x2="0" y2="0"/>'
        '<circle data-vertex-id="v1" cx="0" cy="0" r="1"/>'
        '<circle data-vertex-id="v2" cx="10" cy="0" r="1"/>'
        '<circle data-vertex-id="v3" cx="10" cy="10" r="1"/>'
        '<circle data-vertex-id="v4" cx="0" cy="10" r="1"/>'
        '<text>DOKUMENTACJA ROBOCZA – DO WERYFIKACJI</text>'
        '</svg>',
        encoding="utf-8",
    )
    svg_res = verify_svg(nan_svg, apt)
    assert svg_res.is_valid is False


# --- CRITICAL-2: PDF CropBox, /Rotate, fallback multi-image & no fake DPI, non-integer DPI ---


def test_critical_2_pdf_cropbox_rotate_fallback_and_fractional_dpi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. CropBox smaller than MediaBox: pdftoppm must render CropBox (300x300 px at 72 dpi)
    raw_pdf = tmp_path / "raw_crop.pdf"
    c = canvas.Canvas(str(raw_pdf), pagesize=(600, 800))
    c.rect(120, 120, 200, 200, stroke=1, fill=0)
    c.showPage()
    c.save()

    crop_pdf = tmp_path / "cropped.pdf"
    w = PdfWriter()
    w.append(str(raw_pdf))
    w.pages[0].cropbox.lower_left = (100, 100)
    w.pages[0].cropbox.upper_right = (400, 400)
    with crop_pdf.open("wb") as fh:
        w.write(fh)

    crop_png = tmp_path / "crop.png"
    ref_crop = import_underlay(crop_pdf, pdf_dpi=72.0, render_png_path=crop_png)
    assert ref_crop.width_units == pytest.approx(300.0, abs=2.0)
    assert ref_crop.height_units == pytest.approx(300.0, abs=2.0)
    assert ref_crop.pdf_page_width_pt == pytest.approx(300.0, abs=0.5)
    assert ref_crop.pdf_page_height_pt == pytest.approx(300.0, abs=0.5)

    # 2. Fractional DPI (150.4): rendered width matches stored effective_dpi!
    frac_pdf = tmp_path / "frac.pdf"
    c = canvas.Canvas(str(frac_pdf), pagesize=(600, 400))
    c.rect(50, 50, 200, 200, stroke=1, fill=0)
    c.showPage()
    c.save()
    ref_frac = import_underlay(frac_pdf, pdf_dpi=150.4, render_png_path=tmp_path / "frac.png", declared_scale=50)
    expected_w_px = round((600.0 / 72.0) * ref_frac.pdf_dpi)
    assert abs(ref_frac.width_units - expected_w_px) <= 1.0

    # 3. Rotated 90° PDF: effective displayed dimensions swap to 360x720 pt
    img_scan = tmp_path / "scan_land.png"
    Image.new("RGB", (1000, 500), color=(220, 220, 220)).save(img_scan)
    rot_src = tmp_path / "rot_src.pdf"
    c = canvas.Canvas(str(rot_src), pagesize=(720, 360))
    c.drawImage(str(img_scan), 0, 0, width=720, height=360)
    c.showPage()
    c.save()
    rot_pdf = tmp_path / "rot90.pdf"
    wr = PdfWriter()
    wr.append(str(rot_src))
    wr.pages[0].rotate(90)
    with rot_pdf.open("wb") as fh:
        wr.write(fh)

    ref_rot = import_underlay(rot_pdf, pdf_dpi=100.0, render_png_path=tmp_path / "rot90.png")
    assert ref_rot.pdf_page_width_pt == pytest.approx(360.0, abs=1.0)
    assert ref_rot.pdf_page_height_pt == pytest.approx(720.0, abs=1.0)
    assert ref_rot.width_units == pytest.approx(500.0, abs=2.0)
    assert ref_rot.height_units == pytest.approx(1000.0, abs=2.0)

    # 4. Fallback without pdftoppm: picks largest image, rotates per /Rotate, NEVER guesses DPI/declared_scale
    logo = tmp_path / "logo.png"
    Image.new("RGB", (50, 50), color=(0, 0, 0)).save(logo)
    big = tmp_path / "big_scan.png"
    Image.new("RGB", (1200, 600), color=(240, 240, 240)).save(big)
    multi_img_pdf = tmp_path / "multi_img.pdf"
    c = canvas.Canvas(str(multi_img_pdf), pagesize=(720, 360))
    c.drawImage(str(logo), 0, 0, width=30, height=30)
    c.drawImage(str(big), 50, 50, width=600, height=300)
    c.showPage()
    c.save()
    multi_rot_pdf = tmp_path / "multi_rot.pdf"
    wm = PdfWriter()
    wm.append(str(multi_img_pdf))
    wm.pages[0].rotate(90)
    with multi_rot_pdf.open("wb") as fh:
        wm.write(fh)

    monkeypatch.setattr("scan2plan.underlay_import.shutil.which", lambda _name: None)
    ref_fb = import_underlay(multi_rot_pdf, render_png_path=tmp_path / "fb.png", declared_scale=50)
    assert ref_fb.width_units == 600.0
    assert ref_fb.height_units == 1200.0
    assert ref_fb.pdf_dpi is None
    assert ref_fb.calibration is None


# --- HIGH-1: Anisotropy blind spots (45/135, 90/45 at 1.5%) and relative threshold ---


def test_high_1_anisotropy_catches_symmetric_diagonals_and_uses_relative_threshold(tmp_path: Path) -> None:
    png_path = tmp_path / "aniso.png"
    Image.new("RGB", (1000, 800), color=(255, 255, 255)).save(png_path)
    und = import_underlay(png_path)

    # (A) 5% Y-shrink + symmetric 45°/135° checks (ref=0°): MUST flag anisotropy!
    cal_sym = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.20,
            control_measurements=(
                ControlMeasurement(
                    id="d1",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=400, v=600 - 300 / 1.05),
                    expected_distance_m=math.hypot(3.0, 3.0),
                ),
                ControlMeasurement(
                    id="d2",
                    point_a=PointUV(u=400, v=600),
                    point_b=PointUV(u=100, v=600 - 300 / 1.05),
                    expected_distance_m=math.hypot(3.0, 3.0),
                ),
            ),
        ),
    )
    assert cal_sym.calibration is not None
    assert cal_sym.calibration.anisotropy_suspected is True
    assert cal_sym.calibration.status == VerificationStatus.UNVERIFIED

    # (B) 1.5% Y-shrink + 90° and 45° checks (tol=0.10): MUST flag anisotropy!
    cal_15 = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.10,
            control_measurements=(
                ControlMeasurement(
                    id="chk_90",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=600 - 300 / 1.015),
                    expected_distance_m=3.0,
                ),
                ControlMeasurement(
                    id="chk_45",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=400, v=600 - 300 / 1.015),
                    expected_distance_m=math.hypot(3.0, 3.0),
                ),
            ),
        ),
    )
    assert cal_15.calibration is not None
    assert cal_15.calibration.anisotropy_suspected is True
    assert cal_15.calibration.anisotropy_ratio == pytest.approx(1.015, rel=1e-3)
    assert cal_15.calibration.status == VerificationStatus.UNVERIFIED

    # (C) Relative threshold: uniform 2x ref error with 0.6% axis diff (2.000 vs 2.012) must NOT flag!
    cal_rel = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=8.0,  # 2x wrong ref -> ratios ~2.0
            tolerance_m=0.05,
            control_measurements=(
                ControlMeasurement(
                    id="chk_h",
                    point_a=PointUV(u=100, v=500),
                    point_b=PointUV(u=500, v=500),
                    expected_distance_m=4.0,  # ratio = 2.000
                ),
                ControlMeasurement(
                    id="chk_v",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=300),
                    expected_distance_m=6.0 / 2.012,  # ratio = 2.012 (0.6% relative diff!)
                ),
            ),
        ),
    )
    assert cal_rel.calibration is not None
    assert cal_rel.calibration.anisotropy_suspected is False


# --- HIGH-2: DXF bulge arcs, POLYFACE/POLYMESH, 3D polyline note, layer_filter scope ---


def test_high_2_dxf_bulge_arcs_polyface_and_layer_filter(tmp_path: Path) -> None:
    dxf_path = tmp_path / "adv.dxf"
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALLS")
    doc.layers.add("OTHER")
    msp = doc.modelspace()
    msp.add_line((0, 0), (1000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_lwpolyline([(0, 0, 0, 0, 1.0), (1000, 0, 0, 0, 0.0)], dxfattribs={"layer": "WALLS"})
    pf = msp.add_polyface(dxfattribs={"layer": "WALLS"})
    pf.append_face([(1000, 1000, 0), (2000, 1000, 0), (2000, 2000, 0), (1000, 2000, 0)])
    pf.append_face([(3000, 1000, 0), (4000, 1000, 0), (4000, 2000, 0), (3000, 2000, 0)])
    msp.add_circle((500, 500), radius=100, dxfattribs={"layer": "OTHER"})
    doc.saveas(dxf_path)

    insp = inspect_dxf_underlay(dxf_path, layer_filter="WALLS")
    # Only the 1 linear LINE should remain; no garbage edges to (0,0) from POLYFACE, no silent bulge flattening
    assert insp.unsupported_entity_counts.get("POLYFACE") == 1
    assert insp.unsupported_entity_counts.get("LWPOLYLINE_ARC") == 1
    assert "CIRCLE" not in insp.unsupported_entity_counts
    assert len(insp.segments) == 1
    assert insp.bounds == pytest.approx((0.0, 0.0, 1000.0, 0.0), abs=1e-6)


# --- HIGH-3: SVG overlay rejects PDF_PT and corrupt DXF, preserves dxf_layer_filter ---


def test_high_3_svg_overlay_pdf_pt_corrupt_dxf_and_layer_filter(tmp_path: Path) -> None:
    pdf_path = tmp_path / "vec.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=A4)
    c.rect(50, 50, 200, 200)
    c.showPage()
    c.save()

    und_pdf_pt = import_underlay(pdf_path, declared_scale=50)
    apt_pdf_pt = vectorize_from_underlay(
        VectorizationInput(
            project_id="PDF-PT",
            name="PDF PT",
            underlay=und_pdf_pt,
            vertices=(
                VectorizedVertexInput(id="v1", u=50, v=250),
                VectorizedVertexInput(id="v2", u=250, v=250),
                VectorizedVertexInput(id="v3", u=250, v=50),
            ),
            boundary_segments=(
                VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
            ),
            rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
        )
    )
    with pytest.raises(ValueError, match="PDF_PT|render|raster"):
        export_underlay_overlay_svg(apt_pdf_pt, tmp_path / "pdf_pt.svg")

    dxf_path = tmp_path / "layers.dxf"
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALLS")
    doc.layers.add("FURN")
    msp = doc.modelspace()
    msp.add_line((0, 0), (4000, 0), dxfattribs={"layer": "WALLS"})
    msp.add_line((500, 500), (1500, 500), dxfattribs={"layer": "FURN"})
    doc.saveas(dxf_path)

    und_dxf = import_underlay(dxf_path, dxf_layer="WALLS")
    apt_dxf = vectorize_from_underlay(
        VectorizationInput(
            project_id="DXF-LYR",
            name="DXF layer",
            underlay=und_dxf,
            vertices=(
                VectorizedVertexInput(id="v1", u=0, v=0),
                VectorizedVertexInput(id="v2", u=4000, v=0),
                VectorizedVertexInput(id="v3", u=4000, v=3000),
            ),
            boundary_segments=(
                VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
            ),
            rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
        )
    )
    svg_out = tmp_path / "dxf_ov.svg"
    res = export_underlay_overlay_svg(apt_dxf, svg_out)
    assert res.is_valid is True
    svg_txt = svg_out.read_text(encoding="utf-8")
    assert 'data-dxf-layer="WALLS"' in svg_txt
    assert 'data-dxf-layer="FURN"' not in svg_txt

    # Corrupt DXF must fail loudly instead of emitting empty layer-underlay
    dxf_path.write_text("CORRUPT GARBAGE", encoding="utf-8")
    with pytest.raises((DxfImportError, ValueError)):
        export_underlay_overlay_svg(apt_dxf, tmp_path / "dxf_corrupt.svg")


# --- MEDIUM-1: Multi-file CLI atomicity when JSON output path fails ---


def test_medium_1_cli_atomicity_preserves_overlay_and_render_png(tmp_path: Path) -> None:
    png_path = tmp_path / "src.png"
    Image.new("RGB", (600, 600), color=(255, 255, 255)).save(png_path)
    out_dir_as_target = tmp_path / "already_dir"
    out_dir_as_target.mkdir()

    existing_render = tmp_path / "keep_render.png"
    existing_render.write_bytes(b"KEEP_PNG")
    res_imp = _run_cli(
        "import-underlay",
        str(png_path),
        "--output",
        str(out_dir_as_target),
        "--render-png",
        str(existing_render),
    )
    assert res_imp.returncode != 0
    assert existing_render.read_bytes() == b"KEEP_PNG"

    und_json = tmp_path / "und.json"
    cal_in = tmp_path / "cal_in.json"
    cal_json = tmp_path / "cal.json"
    assert _run_cli("import-underlay", str(png_path), "--output", str(und_json)).returncode == 0
    cal_in.write_text(
        '{"point_a": {"u": 0, "v": 600}, "point_b": {"u": 400, "v": 600}, "known_distance_m": 4.0}',
        encoding="utf-8",
    )
    assert _run_cli("calibrate", str(und_json), str(cal_in), "--output", str(cal_json)).returncode == 0

    spec = tmp_path / "spec.json"
    spec.write_text(
        '{"project_id": "AT", "name": "AT", "underlay_path": "' + str(cal_json) + '",'
        '"vertices": [{"id":"v1","u":0,"v":600},{"id":"v2","u":400,"v":600},{"id":"v3","u":400,"v":300}],'
        '"boundary_segments": [{"id":"s1","start_vertex_id":"v1","end_vertex_id":"v2"},'
        '{"id":"s2","start_vertex_id":"v2","end_vertex_id":"v3"},'
        '{"id":"s3","start_vertex_id":"v3","end_vertex_id":"v1"}],'
        '"rooms": [{"id":"r1","name":"R","vertex_ids":["v1","v2","v3"]}]}',
        encoding="utf-8",
    )
    existing_svg = tmp_path / "keep_overlay.svg"
    existing_svg.write_text("<keep/>", encoding="utf-8")
    res_vec = _run_cli(
        "vectorize",
        str(spec),
        "--output",
        str(out_dir_as_target),
        "--overlay-svg",
        str(existing_svg),
    )
    assert res_vec.returncode != 0
    assert existing_svg.read_text(encoding="utf-8") == "<keep/>"


# --- MEDIUM-2 & MEDIUM-3 & LOW-1 ---


def test_medium_2_3_and_low_1_validation_exif_allowed_root_and_stale_notes(tmp_path: Path) -> None:
    # MEDIUM-2: align_horizontal + nonzero rotation_deg rejected; bad tolerance_m rejected; NaN val_m rejected
    with pytest.raises(CalibrationError):
        calibrate_from_points(
            coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
            point_a=PointUV(u=0, v=0),
            point_b=PointUV(u=100, v=0),
            known_distance_m=1.0,
            y_axis_inverted=True,
            align_horizontal=True,
            rotation_deg=25.0,
        )
    with pytest.raises(CalibrationError):
        calibration_from_declared_scale(UnderlayCoordinateSpace.PDF_PT, 50, tolerance_m=-1.0)
    with pytest.raises(CalibrationError):
        calibration_from_dxf_units(4, tolerance_m=math.nan)

    png_path = tmp_path / "p.png"
    Image.new("RGB", (600, 600), color=(255, 255, 255)).save(png_path)
    und = import_underlay(png_path)
    cal_und = calibrate_underlay(
        und,
        CalibrationInput(point_a=PointUV(u=0, v=600), point_b=PointUV(u=400, v=600), known_distance_m=4.0),
    )
    # LOW-1: stale "nie posiada wiarygodnej skali" note must be removed after calibration
    assert all("nie posiada wiarygodnej skali" not in n for n in cal_und.notes)

    with pytest.raises(VectorizationError):
        vectorize_from_underlay(
            VectorizationInput(
                project_id="NAN-OP",
                name="NaN op",
                underlay=cal_und,
                vertices=(
                    VectorizedVertexInput(id="v1", u=0, v=600),
                    VectorizedVertexInput(id="v2", u=400, v=600),
                    VectorizedVertexInput(id="v3", u=400, v=300),
                ),
                boundary_segments=(
                    VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                    VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                    VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
                ),
                rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
                openings=(
                    VectorizedOpeningInput(
                        id="op1",
                        opening_type=OpeningType.DOOR,
                        segment_id="s1",
                        reference_vertex_id="v1",
                        distance_from_ref_m=math.nan,
                        width_m=0.9,
                    ),
                ),
            )
        )

    # Room height_m without height_source must NOT keep MEASURED status
    apt_h = vectorize_from_underlay(
        VectorizationInput(
            project_id="H-SRC",
            name="H src",
            underlay=cal_und,
            vertices=(
                VectorizedVertexInput(id="v1", u=0, v=600),
                VectorizedVertexInput(id="v2", u=400, v=600),
                VectorizedVertexInput(id="v3", u=400, v=300),
            ),
            boundary_segments=(
                VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
            ),
            rooms=(
                VectorizedRoomInput(
                    id="r1",
                    name="R",
                    vertex_ids=("v1", "v2", "v3"),
                    height_m=2.8,
                    height_source=None,
                    height_status=VerificationStatus.MEASURED,
                ),
            ),
        )
    )
    assert apt_h.rooms[0].height_status == VerificationStatus.UNVERIFIED

    # MEDIUM-3: allowed_root blocks path traversal
    safe_root = tmp_path / "safe"
    safe_root.mkdir()
    outside_cal = tmp_path / "outside.json"
    outside_cal.write_text(cal_und.model_dump_json(), encoding="utf-8")
    with pytest.raises(VectorizationError, match="katalogu|dozwolon"):
        vectorize_from_underlay(
            VectorizationInput(
                project_id="TRAV",
                name="Trav",
                underlay_path="../outside.json",
                vertices=(
                    VectorizedVertexInput(id="v1", u=0, v=600),
                    VectorizedVertexInput(id="v2", u=400, v=600),
                    VectorizedVertexInput(id="v3", u=400, v=300),
                ),
                boundary_segments=(
                    VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                    VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                    VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
                ),
                rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
            ),
            base_dir=safe_root,
            allowed_root=safe_root,
        )

    # MEDIUM-3: EXIF=6 JPG with embed_image=False and no render_image_path must reject un-transposed link
    jpg_exif = tmp_path / "exif6.jpg"
    raw = Image.new("RGB", (800, 500), color=(235, 235, 235))
    exif = raw.getexif()
    exif[274] = 6
    raw.save(jpg_exif, format="JPEG", exif=exif.tobytes())
    und_exif = import_underlay(jpg_exif)
    cal_exif = calibrate_underlay(
        und_exif,
        CalibrationInput(point_a=PointUV(u=0, v=800), point_b=PointUV(u=500, v=800), known_distance_m=5.0),
    )
    apt_exif = vectorize_from_underlay(
        VectorizationInput(
            project_id="EXIF-LINK",
            name="Exif link",
            underlay=cal_exif,
            vertices=(
                VectorizedVertexInput(id="v1", u=0, v=800),
                VectorizedVertexInput(id="v2", u=500, v=800),
                VectorizedVertexInput(id="v3", u=500, v=300),
            ),
            boundary_segments=(
                VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
            ),
            rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
        )
    )
    with pytest.raises(ValueError, match="EXIF"):
        export_underlay_overlay_svg(apt_exif, tmp_path / "exif_link.svg", embed_image=False)

    # LOW-1: CLI export --with-underlay warns on stderr when model has no underlay
    res_warn = _run_cli(
        "export",
        "examples/apartment_rectangle.json",
        "--output",
        str(tmp_path / "no_und_out"),
        "--with-underlay",
    )
    assert res_warn.returncode == 0
    assert "underlay" in res_warn.stderr.lower() or "podkład" in res_warn.stderr.lower()


def test_reaudit_v03_new_1_2_3_tampered_fields_dxf_render_flag_and_25deg_anisotropy(
    tmp_path: Path,
) -> None:
    """Re-audit NEW-1 (validation bypass), NEW-2 (DXF --render-png), NEW-3 (10% shrink 25°/155°)."""
    apt = _base_v12_apartment(tmp_path)
    assert apt.underlay is not None and apt.underlay.calibration is not None
    und = apt.underlay
    cal = und.calibration
    chk = cal.control_checks[0]

    # NEW-1A: Forged direction_angle_deg=0.0 hiding 5% Y-shrink must be rejected
    shrunk_cal_und = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.20,
            control_measurements=(
                ControlMeasurement(
                    id="chk_y5",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=600 - 300 / 1.05),
                    expected_distance_m=3.0,
                ),
            ),
        ),
    )
    sc = shrunk_cal_und.calibration
    assert sc is not None and sc.anisotropy_suspected is True
    forged_angle_und = shrunk_cal_und.model_copy(
        update={
            "calibration": sc.model_copy(
                update={
                    "control_checks": (sc.control_checks[0].model_copy(update={"direction_angle_deg": 0.0}),),
                    "anisotropy_suspected": False,
                    "anisotropy_ratio": None,
                    "status": VerificationStatus.CROSS_CHECKED,
                }
            )
        }
    )
    assert validate_apartment(apt.model_copy(update={"underlay": forged_angle_und})).is_valid is False

    # NEW-1B..E: Forged signed_discrepancy_m, discrepancy_pct, anisotropy_ratio, max_discrepancy_m=None, point_a==point_b
    new1_cases = [
        cal.model_copy(update={"control_checks": (chk.model_copy(update={"signed_discrepancy_m": 999.0}),)}),
        cal.model_copy(update={"control_checks": (chk.model_copy(update={"discrepancy_pct": -42.0}),)}),
        cal.model_copy(update={"anisotropy_ratio": 999.0}),
        cal.model_copy(update={"max_discrepancy_m": None}),
        cal.model_copy(
            update={
                "control_checks": (
                    chk.model_copy(
                        update={
                            "point_b": chk.point_a,
                            "calibrated_distance_m": 0.0,
                            "discrepancy_m": chk.expected_distance_m,
                            "signed_discrepancy_m": -chk.expected_distance_m,
                            "discrepancy_pct": 100.0,
                            "within_tolerance": False,
                        }
                    ),
                ),
                "max_discrepancy_m": chk.expected_distance_m,
                "status": VerificationStatus.UNVERIFIED,
            }
        ),
    ]
    for bad_cal in new1_cases:
        rep = validate_apartment(apt.model_copy(update={"underlay": und.model_copy(update={"calibration": bad_cal})}))
        assert rep.is_valid is False

    # NEW-2: import-underlay DXF with --render-png must leave render_image_path=null
    dxf_path = tmp_path / "plan.dxf"
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.modelspace().add_line((0, 0), (1000, 0))
    doc.saveas(dxf_path)
    out_dxf_json = tmp_path / "dxf_und.json"
    never_png = tmp_path / "never_created.png"
    res = _run_cli("import-underlay", str(dxf_path), "-o", str(out_dxf_json), "--render-png", str(never_png))
    assert res.returncode == 0, res.stderr
    assert not never_png.exists()
    import json

    assert json.loads(out_dxf_json.read_text(encoding="utf-8"))["render_image_path"] is None

    # NEW-3: 10% Y-shrink + symmetric 25°/155° checks must still flag anisotropy
    dx = 300.0 * math.cos(math.radians(25.0))
    dy = 300.0 * math.sin(math.radians(25.0))
    cal_10 = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.50,
            control_measurements=(
                ControlMeasurement(
                    id="c25",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100 + dx, v=600 - dy / 1.10),
                    expected_distance_m=3.0,
                ),
                ControlMeasurement(
                    id="c155",
                    point_a=PointUV(u=100 + dx, v=600),
                    point_b=PointUV(u=100, v=600 - dy / 1.10),
                    expected_distance_m=3.0,
                ),
            ),
        ),
    )
    assert cal_10.calibration is not None
    assert cal_10.calibration.anisotropy_suspected is True
    assert cal_10.calibration.status == VerificationStatus.UNVERIFIED
