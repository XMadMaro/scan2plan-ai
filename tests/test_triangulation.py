"""Laser rangefinder triangulation tests (unit, CLI, and Hypothesis property-based)."""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.geometry import (
    build_room_polygon,
    calculate_distance,
    calculate_interior_angles_deg,
    calculate_room_area,
    calculate_room_metrics,
    calculate_room_perimeter,
)
from scan2plan.models import Apartment, VerificationStatus
from scan2plan.triangulation import (
    DiagonalMeasurement,
    RoomMeasurementInput,
    TriangulationError,
    build_apartment_from_measurements,
    load_measurement_input_json,
    reconstruct_polygon_from_measurements,
)
from scan2plan.validation import validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def test_triangulate_rectangle_and_triangle() -> None:
    # 3-4-5 right triangle (0 diagonals needed)
    tri_res = reconstruct_polygon_from_measurements([3.0, 4.0, 5.0])
    assert len(tri_res.coordinates) == 3
    assert tri_res.interior_angles_deg[1] == pytest.approx(90.0, abs=1e-6)

    # 4x3 rectangle with diagonal 5.0 m
    rect_res = reconstruct_polygon_from_measurements(
        [4.0, 3.0, 4.0, 3.0],
        diagonals=[DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=5.0)],
    )
    assert rect_res.coordinates[0].x == pytest.approx(0.0, abs=1e-9)
    assert rect_res.coordinates[1].x == pytest.approx(4.0, abs=1e-9)
    assert rect_res.coordinates[2].x == pytest.approx(4.0, abs=1e-9)
    assert rect_res.coordinates[2].y == pytest.approx(3.0, abs=1e-9)
    assert rect_res.coordinates[3].x == pytest.approx(0.0, abs=1e-9)
    assert rect_res.coordinates[3].y == pytest.approx(3.0, abs=1e-9)


def test_triangulate_irregular_83_degree_kamienica_with_cross_check() -> None:
    """Pomiary z dalmierza wiernie odtwarzają pokój w kamienicy z kątem 83° i kontrolą przekątnej."""
    measurement = load_measurement_input_json(EXAMPLES_DIR / "measurements_kamienica.json")
    apt, res = build_apartment_from_measurements(measurement)

    assert res.within_tolerance is True
    assert res.max_discrepancy_m < 1e-9
    assert "v2-v4" in res.check_discrepancies_m
    assert res.interior_angles_deg[0] == pytest.approx(83.0, abs=1e-6)
    assert apt.vertices[0].status == VerificationStatus.CROSS_CHECKED

    report = validate_apartment(apt)
    assert report.is_valid is True

    # Compare metrics against ground-truth apartment_irregular.json
    ref_apt = Apartment.model_validate_json(
        (EXAMPLES_DIR / "apartment_irregular.json").read_text(encoding="utf-8")
    )
    ref_metrics = calculate_room_metrics(ref_apt)
    tri_metrics = calculate_room_metrics(apt)
    assert tri_metrics.area_m2 == pytest.approx(ref_metrics.area_m2, abs=1e-9)
    assert tri_metrics.perimeter_m == pytest.approx(ref_metrics.perimeter_m, abs=1e-9)


def test_triangulate_quadrilateral_with_alternate_diagonal_1_3() -> None:
    """Czworokąt z podaną wyłącznie alternatywną przekątną (1, 3) zamiast (0, 2)."""
    res = reconstruct_polygon_from_measurements(
        [4.0, 3.0, 4.0, 3.0],
        diagonals=[DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=5.0)],
    )
    assert res.coordinates[2].x == pytest.approx(4.0, abs=1e-9)
    assert res.coordinates[2].y == pytest.approx(3.0, abs=1e-9)
    assert all(angle == pytest.approx(90.0, abs=1e-6) for angle in res.interior_angles_deg)


def test_triangulate_rejects_inconsistent_and_missing_diagonals() -> None:
    # Triangle inequality violation (1 + 2 < 5)
    with pytest.raises(TriangulationError, match="nierówności trójkąta"):
        reconstruct_polygon_from_measurements([5.0, 1.0, 2.0])

    # Missing required diagonal for 4-gon
    with pytest.raises(TriangulationError, match="co najmniej 1"):
        reconstruct_polygon_from_measurements([4.0, 3.0, 4.0, 3.0])

    # Redundant diagonal discrepancy > tolerance (5 cm off)
    bad_check = reconstruct_polygon_from_measurements(
        [4.0, 3.0, 4.0, 3.0],
        diagonals=[
            DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=5.0),
            DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=5.05),
        ],
        check_tolerance_m=0.01,
    )
    assert bad_check.within_tolerance is False
    assert bad_check.max_discrepancy_m == pytest.approx(0.05, abs=1e-9)


@settings(max_examples=50)
@given(
    n=st.integers(min_value=3, max_value=6),
    radii=st.lists(
        st.floats(min_value=2.0, max_value=12.0, allow_nan=False, allow_infinity=False),
        min_size=6,
        max_size=6,
    ),
)
def test_property_triangulation_roundtrip_preserves_area_perimeter_and_angles(
    n: int, radii: list[float]
) -> None:
    """Property test: współrzędne -> boki+przekątne -> triangulacja zachowuje pole, obwód i kąty."""
    # Construct strictly convex CCW n-gon on concentric radii
    # Regular angles with modest radius variation keep every fan triangle well-conditioned
    pts = [
        (
            (3.0 + (radii[i] % 1.5)) * math.cos(2.0 * math.pi * i / n),
            (3.0 + (radii[i] % 1.5)) * math.sin(2.0 * math.pi * i / n),
        )
        for i in range(n)
    ]
    sides = [calculate_distance(pts[i], pts[(i + 1) % n]) for i in range(n)]
    diags = [
        DiagonalMeasurement(
            from_vertex_index=0,
            to_vertex_index=k,
            length_m=calculate_distance(pts[0], pts[k]),
        )
        for k in range(2, n - 1)
    ]

    measurement = RoomMeasurementInput(
        project_id="HYP-TRI",
        side_lengths_m=tuple(sides),
        diagonals=tuple(diags),
    )
    apt, tri_res = build_apartment_from_measurements(measurement)
    tri_poly = build_room_polygon(apt.rooms[0], apt.vertices)

    # Independent polygon from original pts
    orig_vertices = tuple(
        apt.vertices[i].model_copy(update={"x": pts[i][0], "y": pts[i][1]}) for i in range(n)
    )
    orig_poly = build_room_polygon(apt.rooms[0], orig_vertices)

    assert calculate_room_area(tri_poly) == pytest.approx(
        calculate_room_area(orig_poly), rel=1e-6, abs=1e-6
    )
    assert calculate_room_perimeter(tri_poly) == pytest.approx(
        calculate_room_perimeter(orig_poly), rel=1e-6, abs=1e-6
    )
    orig_angles = calculate_interior_angles_deg(orig_poly)
    for got, exp in zip(tri_res.interior_angles_deg, orig_angles, strict=True):
        assert got == pytest.approx(exp, rel=1e-5, abs=1e-5)


def test_cli_triangulate_and_validate_generated_apartment(tmp_path: Path) -> None:
    out_json = tmp_path / "from_laser.json"
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "scan2plan",
            "triangulate",
            str(EXAMPLES_DIR / "measurements_kamienica.json"),
            "--output",
            str(out_json),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert out_json.is_file()
    assert "83,0°" in res.stdout

    val_res = subprocess.run(
        [sys.executable, "-m", "scan2plan", "validate", str(out_json)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert val_res.returncode == 0, val_res.stderr
