"""Rejected inputs of underlay import, DXF reading, calibration, triangulation, and vectorization."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import ezdxf
import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from scan2plan import underlay_import
from scan2plan.calibration import (
    CalibrationError,
    calibrate_from_points,
    calibration_from_declared_scale,
    evaluate_control_measurements,
    underlay_to_model,
)
from scan2plan.dxf_import import DxfImportError, inspect_dxf_underlay
from scan2plan.models import ControlMeasurement, Point2D, PointUV, UnderlayCoordinateSpace
from scan2plan.triangulation import (
    DiagonalMeasurement,
    TriangulationError,
    reconstruct_polygon_from_measurements,
)
from scan2plan.underlay_import import UnderlayImportError, import_underlay
from scan2plan.vectorization import VectorizationError, VectorizationInput, vectorize_from_underlay

NAN = float("nan")


def _scanned_pdf(path: Path, size: tuple[int, int], *, rotate: int = 0) -> None:
    """PDF page containing only a raster scan (red left half, white right half)."""
    image = Image.new("RGB", size, "white")
    image.paste((255, 0, 0), (0, 0, size[0] // 2, size[1]))
    page = canvas.Canvas(str(path), pagesize=(200, 100))
    page.drawImage(ImageReader(image), 0, 0, width=200, height=100)
    page.save()
    if rotate:
        writer = PdfWriter()
        writer.add_page(PdfReader(str(path)).pages[0].rotate(rotate))
        with path.open("wb") as fh:
            writer.write(fh)


@pytest.fixture
def no_pdftoppm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(underlay_import.shutil, "which", lambda _: None)


# ---------------------------------------------------------------------------
# Underlay import
# ---------------------------------------------------------------------------

def test_scanned_pdf_without_pdftoppm_respects_page_rotation(tmp_path: Path, no_pdftoppm: None) -> None:
    pdf, png = tmp_path / "scan.pdf", tmp_path / "scan.png"
    _scanned_pdf(pdf, (40, 20), rotate=90)
    underlay = import_underlay(pdf, render_png_path=png)
    assert (underlay.width_units, underlay.height_units) == (20.0, 40.0)
    assert underlay.calibration is None and underlay.pdf_dpi is None
    with Image.open(png) as image:
        rgb = image.convert("RGB")
        # Rotated clockwise, the left half of the scan becomes the top half of the page.
        assert rgb.getpixel((10, 5))[1] < 50 and rgb.getpixel((10, 35))[1] > 200


@pytest.mark.parametrize("max_pixels", [500, 100])
def test_oversized_scan_reports_the_pixel_limit(tmp_path: Path, no_pdftoppm: None, max_pixels: int) -> None:
    """800 px is over both limits: within Pillow's own 2x tolerance and beyond it."""
    pdf, png = tmp_path / "scan.pdf", tmp_path / "scan.png"
    _scanned_pdf(pdf, (40, 20))
    with pytest.raises(UnderlayImportError, match="limit pikseli"):
        underlay_import._extract_embedded_pdf_image(PdfReader(str(pdf)).pages[0], png, max_pixels)
    assert not png.exists()


def test_small_logo_is_never_imported_instead_of_an_oversized_plan(tmp_path: Path, no_pdftoppm: None) -> None:
    pdf, png = tmp_path / "scan.pdf", tmp_path / "scan.png"
    page = canvas.Canvas(str(pdf), pagesize=(200, 100))
    page.drawImage(ImageReader(Image.new("RGB", (10, 10), "blue")), 0, 0, width=10, height=10)
    page.drawImage(ImageReader(Image.new("RGB", (40, 20), "white")), 0, 0, width=200, height=100)
    page.save()
    with pytest.raises(UnderlayImportError, match="limit pikseli"):
        underlay_import._extract_embedded_pdf_image(PdfReader(str(pdf)).pages[0], png, 500)
    assert not png.exists()


@pytest.mark.parametrize("max_pixels", [500, 100])
def test_oversized_raster_reports_the_limit(tmp_path: Path, max_pixels: int) -> None:
    path = tmp_path / "plan.png"
    Image.new("RGB", (40, 20)).save(path)
    with pytest.raises(UnderlayImportError, match="limit"):
        import_underlay(path, max_pixels=max_pixels)


def test_invalid_import_requests(tmp_path: Path) -> None:
    pdf, image = tmp_path / "scan.pdf", tmp_path / "plan.png"
    _scanned_pdf(pdf, (40, 20))
    Image.new("RGB", (40, 20)).save(image)
    text = tmp_path / "plan.txt"
    text.write_text("x", encoding="utf-8")
    render = tmp_path / "render.png"
    cases: list[tuple[Path, dict[str, Any]]] = [
        (tmp_path / "missing.png", {}),
        (text, {}),
        (image, {"underlay_id": "   "}),
        (pdf, {"pdf_page": 0}),
        (pdf, {"pdf_page": 2}),
        (pdf, {"pdf_dpi": NAN}),
        (pdf, {"render_png_path": render, "max_pixels": 10}),
    ]
    for path, kwargs in cases:
        with pytest.raises(UnderlayImportError):
            import_underlay(path, **kwargs)
    assert not render.exists()


# ---------------------------------------------------------------------------
# DXF
# ---------------------------------------------------------------------------

def test_dxf_old_style_polylines(tmp_path: Path) -> None:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    msp.add_polyline2d([(0, 0), (4, 0), (4, 3)], close=True)
    msp.add_polyline3d([(0, 0, 5), (0, 7, 9)])
    msp.add_polyline2d([(0, 0, 0.5), (1, 0, 0)], format="xyb")
    msp.add_polymesh((3, 3))
    msp.add_line((1, 1), (1, 1))  # zero length, ignored
    path = tmp_path / "old.dxf"
    doc.saveas(path)

    result = inspect_dxf_underlay(path)
    lengths = [math.hypot(s.end.u - s.start.u, s.end.v - s.start.v) for s in result.segments]
    assert sorted(lengths) == pytest.approx([3.0, 4.0, 5.0, 7.0])
    assert result.unsupported_entity_counts == {"POLYLINE_ARC": 1, "POLYMESH": 1}
    assert any("3D" in note for note in result.notes)


def test_dxf_errors(tmp_path: Path) -> None:
    path = tmp_path / "plan.dxf"
    ezdxf.new("R2010").saveas(path)
    with pytest.raises(DxfImportError):
        inspect_dxf_underlay(tmp_path / "missing.dxf")
    with pytest.raises(DxfImportError, match="jednostka"):
        inspect_dxf_underlay(path, override_units="parsec")
    # An empty drawing has no extent, but must not produce zero or infinite dimensions.
    underlay = import_underlay(path, dxf_units="mm")
    assert underlay.width_units > 0 and underlay.height_units > 0


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------

def _two_point(**changes: Any) -> Any:
    args: dict[str, Any] = {
        "point_a": PointUV(u=0, v=0),
        "point_b": PointUV(u=400, v=0),
        "known_distance_m": 4.0,
        "coordinate_space": UnderlayCoordinateSpace.IMAGE_PX,
        "y_axis_inverted": True,
    }
    return calibrate_from_points(**{**args, **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"known_distance_m": 0.0},
        {"known_distance_m": NAN},
        {"tolerance_m": 0.0},
        {"tolerance_m": math.inf},
        {"rotation_deg": NAN},
        {"point_b": PointUV(u=0, v=0)},
        {"point_b": PointUV(u=NAN, v=0)},
        {"origin_model_m": Point2D(x=NAN, y=0)},
    ],
)
def test_calibration_rejects_bad_numbers(changes: dict[str, Any]) -> None:
    with pytest.raises(CalibrationError):
        _two_point(**changes)


def test_control_measurements_are_validated() -> None:
    calibration = _two_point()

    def control(name: str = "c", b: PointUV = PointUV(u=0, v=100), expected: float = 1.0) -> ControlMeasurement:
        return ControlMeasurement(id=name, point_a=PointUV(u=0, v=0), point_b=b, expected_distance_m=expected)

    for bad in (
        [control(), control()],
        [control(expected=0.0)],
        [control(expected=NAN)],
        [control(b=PointUV(u=0, v=0))],
    ):
        with pytest.raises(CalibrationError):
            evaluate_control_measurements(calibration, bad)
    with pytest.raises(CalibrationError):
        evaluate_control_measurements(calibration, [control()], tolerance_m=0.0)


@pytest.mark.parametrize("changes", [{"meters_per_unit": 0.0}, {"meters_per_unit": NAN}, {"rotation_deg": NAN}])
def test_tampered_calibration_is_not_used(changes: dict[str, float]) -> None:
    with pytest.raises(CalibrationError):
        underlay_to_model(PointUV(u=1, v=1), _two_point().model_copy(update=changes))


def test_declared_scale() -> None:
    # 1:50 at 254 DPI: one pixel is 0.1 mm on paper, so 5 mm in reality.
    scan = calibration_from_declared_scale(UnderlayCoordinateSpace.IMAGE_PX, 50, dpi=254.0)
    assert scan.meters_per_unit == pytest.approx(0.005) and scan.status.value == "unverified"
    for space, denominator, kwargs in (
        (UnderlayCoordinateSpace.IMAGE_PX, 50, {}),
        (UnderlayCoordinateSpace.IMAGE_PX, 50, {"dpi": NAN}),
        (UnderlayCoordinateSpace.DXF_UNITS, 50, {}),
        (UnderlayCoordinateSpace.PDF_PT, 0, {}),
        (UnderlayCoordinateSpace.PDF_PT, 50, {"tolerance_m": 0.0}),
    ):
        with pytest.raises(CalibrationError):
            calibration_from_declared_scale(space, denominator, **kwargs)


# ---------------------------------------------------------------------------
# Triangulation and vectorization
# ---------------------------------------------------------------------------

def _diagonal(i: int, j: int, length: float = 5.0) -> DiagonalMeasurement:
    return DiagonalMeasurement(from_vertex_index=i, to_vertex_index=j, length_m=length)


@pytest.mark.parametrize(
    ("sides", "diagonals", "kwargs"),
    [
        ([3.0, 4.0], [], {}),
        ([4.0, 3.0, 4.0, NAN], [_diagonal(0, 2)], {}),
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 2)], {"check_tolerance_m": -1.0}),
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 7)], {}),
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 1)], {}),
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 2, 0.0)], {}),
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 2), _diagonal(2, 0)], {}),
        ([4.0, 3.0, 4.0, 3.0], [], {}),
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 2, 7.0)], {}),  # 4 + 3 = 7: flat triangle
        ([4.0, 3.0, 4.0, 3.0], [_diagonal(0, 2)], {"triangle_orientations": (1,)}),
    ],
)
def test_triangulation_rejects_impossible_measurements(
    sides: list[float], diagonals: list[DiagonalMeasurement], kwargs: dict[str, Any]
) -> None:
    with pytest.raises(TriangulationError):
        reconstruct_polygon_from_measurements(sides, diagonals, **kwargs)


def test_triangulation_with_explicit_orientation() -> None:
    result = reconstruct_polygon_from_measurements(
        [4.0, 3.0, 4.0, 3.0], [_diagonal(0, 2)], triangle_orientations=(1, 1)
    )
    assert result.convexity_unverified is False
    assert result.interior_angles_deg == pytest.approx((90.0,) * 4)


def test_vectorization_needs_exactly_one_underlay_source(tmp_path: Path) -> None:
    spec = {"project_id": "P", "name": "N", "vertices": [], "boundary_segments": [], "rooms": []}
    for extra in ({}, {"underlay_path": "missing.json"}):
        parsed = VectorizationInput.model_validate_json(json.dumps({**spec, **extra}))
        with pytest.raises(VectorizationError):
            vectorize_from_underlay(parsed, base_dir=tmp_path)
