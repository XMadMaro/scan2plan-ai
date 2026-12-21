"""Tests for manual vectorization on archival underlays, v1.2 validation, and overlay SVG."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from scan2plan.calibration import CalibrationInput, calibrate_underlay
from scan2plan.geometry import (
    build_room_polygon,
    calculate_apartment_metrics,
    calculate_interior_angles_deg,
)
from scan2plan.models import (
    ApartmentState,
    ControlMeasurement,
    MeasurementSource,
    OpeningType,
    PointUV,
    SwingDirection,
    UnderlayFormat,
    VerificationStatus,
)
from scan2plan.svg_export import export_underlay_overlay_svg
from scan2plan.underlay_import import import_underlay
from scan2plan.validation import validate_apartment
from scan2plan.vectorization import (
    VectorizationError,
    VectorizationInput,
    VectorizedOpeningInput,
    VectorizedRoomInput,
    VectorizedSegmentInput,
    VectorizedVertexInput,
    VectorizedWallInput,
    vectorize_from_underlay,
)


def _create_archival_png_83deg_two_rooms(path: Path) -> None:
    """Create a 1000x600 PNG where 100 px = 1.0 m (origin offset u=100, v=500)."""
    im = Image.new("RGB", (1000, 600), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    # Salon: 4.0 x 3.2 m (u=100..500, v=500..180)
    draw.rectangle([100, 180, 500, 500], outline=(40, 40, 40), width=2)
    # Kuchnia separated by 15 cm wall (15 px): u=515..815, v=500..180
    draw.rectangle([515, 180, 815, 500], outline=(40, 40, 40), width=2)
    im.save(path)


def test_vectorize_multi_room_from_calibrated_png_and_export_overlay_svg(tmp_path: Path) -> None:
    png_path = tmp_path / "demo_archival.png"
    _create_archival_png_83deg_two_rooms(png_path)
    und = import_underlay(png_path, underlay_id="und_demo_png")
    cal_und = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=500),
            point_b=PointUV(u=500, v=500),
            known_distance_m=4.0,
            tolerance_m=0.02,
            control_measurements=(
                ControlMeasurement(
                    id="chk_height",
                    point_a=PointUV(u=100, v=500),
                    point_b=PointUV(u=100, v=180),
                    expected_distance_m=3.2,
                ),
            ),
        ),
    )

    spec = VectorizationInput(
        project_id="ARCH-001",
        name="Rzut archiwalny DEMO",
        underlay=cal_und,
        vertices=(
            VectorizedVertexInput(id="v1", u=100, v=500),
            VectorizedVertexInput(id="v2", u=500, v=500),
            VectorizedVertexInput(id="v3", u=500, v=180),
            VectorizedVertexInput(id="v4", u=100, v=180),
            VectorizedVertexInput(id="v5", u=515, v=500),
            VectorizedVertexInput(id="v6", u=815, v=500),
            VectorizedVertexInput(id="v7", u=815, v=180),
            VectorizedVertexInput(id="v8", u=515, v=180),
        ),
        boundary_segments=(
            VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v4"),
            VectorizedSegmentInput(id="s4", start_vertex_id="v4", end_vertex_id="v1"),
            VectorizedSegmentInput(id="s5", start_vertex_id="v5", end_vertex_id="v6"),
            VectorizedSegmentInput(id="s6", start_vertex_id="v6", end_vertex_id="v7"),
            VectorizedSegmentInput(id="s7", start_vertex_id="v7", end_vertex_id="v8"),
            VectorizedSegmentInput(id="s8", start_vertex_id="v8", end_vertex_id="v5"),
        ),
        rooms=(
            VectorizedRoomInput(id="r1", name="Salon", vertex_ids=("v1", "v2", "v3", "v4"), height_m=None),
            VectorizedRoomInput(id="r2", name="Kuchnia", vertex_ids=("v5", "v6", "v7", "v8"), height_m=None),
        ),
        walls=(
            VectorizedWallInput(id="w_mid", face_segment_ids=("s2", "s8"), thickness_m=0.15),
        ),
        openings=(
            VectorizedOpeningInput(
                id="d1",
                opening_type=OpeningType.DOOR,
                segment_id="s2",
                reference_vertex_id="v2",
                distance_from_ref_units=110.0,
                width_units=90.0,
                swing_direction=SwingDirection.INWARD_LEFT,
                wall_id="w_mid",
                connects_room_ids=("r1", "r2"),
            ),
        ),
    )

    apt = vectorize_from_underlay(spec)
    assert apt.schema_version == "1.2"
    assert apt.state == ApartmentState.ARCHIVAL
    assert apt.underlay is not None
    assert apt.underlay.source_format == UnderlayFormat.PNG
    assert apt.underlay.calibration is not None
    assert apt.underlay.calibration.status == VerificationStatus.CROSS_CHECKED
    # Honesty: traced vertices MUST remain UNVERIFIED even when calibration is CROSS_CHECKED!
    assert all(v.source == MeasurementSource.ARCHIVED_DOCUMENT for v in apt.vertices)
    assert all(v.status == VerificationStatus.UNVERIFIED for v in apt.vertices)
    assert all(r.height_m is None for r in apt.rooms)

    report = validate_apartment(apt)
    assert report.is_valid is True, report.issues
    assert any(i.code == "ARCHIVAL_UNDERLAY_SOURCE" for i in report.issues)

    metrics = calculate_apartment_metrics(apt)
    assert metrics.total_geometric_floor_area_m2 == pytest.approx(22.40, abs=1e-6)
    assert metrics.total_volume_m3 is None

    overlay_svg = tmp_path / "overlay.svg"
    res = export_underlay_overlay_svg(apt, overlay_svg, embed_image=True)
    assert res.is_valid is True, res.failure_reasons
    svg_text = overlay_svg.read_text(encoding="utf-8")
    assert "PODKŁAD ARCHIWALNY – DO WERYFIKACJI TERENOWEJ" in svg_text
    assert "data:image/png;base64," in svg_text
    root = ET.fromstring(svg_text)
    ns = {"s": "http://www.w3.org/2000/svg"}
    assert root.find(".//s:image", ns) is not None
    assert root.find(".//s:g[@id='layer-underlay']", ns) is not None
    assert root.find(".//s:g[@id='layer-calibration']", ns) is not None


def test_vectorize_preserves_83_degree_kamienica_angle(tmp_path: Path) -> None:
    png_path = tmp_path / "kam83.png"
    Image.new("RGB", (1000, 800), color=(255, 255, 255)).save(png_path)
    und = import_underlay(png_path)
    cal_und = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=700),
            point_b=PointUV(u=500, v=700),
            known_distance_m=4.0,
        ),
    )
    dx = 300.0 * math.cos(math.radians(83.0))
    dy = 300.0 * math.sin(math.radians(83.0))
    spec = VectorizationInput(
        project_id="KAM-83",
        name="Kamienica 83°",
        underlay=cal_und,
        vertices=(
            VectorizedVertexInput(id="v1", u=100, v=700),
            VectorizedVertexInput(id="v2", u=500, v=700),
            VectorizedVertexInput(id="v3", u=500 + dx, v=700 - dy),
            VectorizedVertexInput(id="v4", u=100 + dx, v=700 - dy),
        ),
        boundary_segments=(
            VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v4"),
            VectorizedSegmentInput(id="s4", start_vertex_id="v4", end_vertex_id="v1"),
        ),
        rooms=(VectorizedRoomInput(id="r1", name="Pokój", vertex_ids=("v1", "v2", "v3", "v4")),),
    )
    apt = vectorize_from_underlay(spec)
    angles = calculate_interior_angles_deg(build_room_polygon(apt.rooms[0], apt.vertices))
    assert any(abs(a - 83.0) < 1e-6 for a in angles)


def test_vectorize_rejects_uncalibrated_underlay_and_schema_compat(tmp_path: Path) -> None:
    png_path = tmp_path / "uncal.png"
    Image.new("RGB", (600, 400), color=(255, 255, 255)).save(png_path)
    und = import_underlay(png_path)

    spec = VectorizationInput(
        project_id="UNCAL",
        name="Brak kalibracji",
        underlay=und,
        vertices=(
            VectorizedVertexInput(id="v1", u=0, v=0),
            VectorizedVertexInput(id="v2", u=100, v=0),
            VectorizedVertexInput(id="v3", u=100, v=100),
        ),
        boundary_segments=(
            VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
        ),
        rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
    )
    with pytest.raises(VectorizationError, match="kalibracj|skalibrowan"):
        vectorize_from_underlay(spec)

    # schema_version 1.0 and 1.1 must reject underlay field (UNSUPPORTED_SCHEMA_FEATURE)
    cal_und = calibrate_underlay(
        und,
        CalibrationInput(point_a=PointUV(u=0, v=400), point_b=PointUV(u=400, v=400), known_distance_m=4.0),
    )
    apt_v12 = vectorize_from_underlay(spec.model_copy(update={"underlay": cal_und}))
    for old_ver in ("1.0", "1.1"):
        rep = validate_apartment(apt_v12.model_copy(update={"schema_version": old_ver}))
        assert rep.is_valid is False
        assert any(i.code == "UNSUPPORTED_SCHEMA_FEATURE" for i in rep.issues)

    # Forging CROSS_CHECKED without control checks must be rejected by validation
    forged_cal = cal_und.calibration.model_copy(update={"status": VerificationStatus.CROSS_CHECKED})
    forged_und = cal_und.model_copy(update={"calibration": forged_cal})
    rep_forged = validate_apartment(apt_v12.model_copy(update={"underlay": forged_und}))
    assert rep_forged.is_valid is False
    assert any(i.code == "INVALID_CALIBRATION_STATUS" for i in rep_forged.issues)


def test_overlay_svg_resolves_cwd_relative_underlay_and_fails_loudly_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CWD-relative source_path osadza <image> nawet przy innym base_dir; brak pliku rzuca błąd."""
    monkeypatch.chdir(tmp_path)
    img_dir = tmp_path / "sub"
    img_dir.mkdir()
    rel_img = Path("sub/plan.png")
    Image.new("RGB", (500, 400), color=(245, 245, 245)).save(rel_img)
    und = import_underlay(rel_img)
    cal_und = calibrate_underlay(
        und,
        CalibrationInput(point_a=PointUV(u=0, v=400), point_b=PointUV(u=400, v=400), known_distance_m=4.0),
    )
    apt = vectorize_from_underlay(
        VectorizationInput(
            project_id="REL-PATH",
            name="Relative",
            underlay=cal_und,
            vertices=(
                VectorizedVertexInput(id="v1", u=0, v=400),
                VectorizedVertexInput(id="v2", u=400, v=400),
                VectorizedVertexInput(id="v3", u=400, v=100),
            ),
            boundary_segments=(
                VectorizedSegmentInput(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
                VectorizedSegmentInput(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
                VectorizedSegmentInput(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
            ),
            rooms=(VectorizedRoomInput(id="r1", name="R", vertex_ids=("v1", "v2", "v3")),),
        )
    )
    other_base = tmp_path / "specs"
    other_base.mkdir()
    out_svg = tmp_path / "overlay_rel.svg"
    res = export_underlay_overlay_svg(apt, out_svg, base_dir=other_base, embed_image=True)
    assert res.is_valid is True
    assert "data:image/png;base64," in out_svg.read_text(encoding="utf-8")

    # Missing image file must raise instead of silently leaving empty layer-underlay
    rel_img.unlink()
    with pytest.raises(FileNotFoundError, match="podkładu"):
        export_underlay_overlay_svg(apt, tmp_path / "overlay_missing.svg", base_dir=other_base)
