"""Acceptance and unit tests for deterministic geometry calculations (TEST 01-07, 09, 16)."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from scan2plan.geometry import (
    GeometryError,
    build_room_polygon,
    calculate_distance,
    calculate_gross_wall_surface,
    calculate_interior_angles_deg,
    calculate_point_along_endpoints,
    calculate_point_along_segment,
    calculate_room_area,
    calculate_room_metrics,
    calculate_room_perimeter,
    calculate_room_volume,
    calculate_segment_length,
    meters_to_millimeters,
    millimeters_to_meters,
)
from scan2plan.models import Apartment, BoundarySegment, Room, Vertex

FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures" / "portable_geometry_cases.json"
EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _make_simple_apartment(
    coords: list[tuple[float, float]],
    height_m: float | None = 2.8,
    room_name: str = "Salon",
    reverse_segments: bool = False,
) -> Apartment:
    vertices = tuple(Vertex(id=f"v{i + 1}", x=x, y=y) for i, (x, y) in enumerate(coords))
    n = len(vertices)
    segments = []
    for i in range(n):
        start_id = vertices[i].id
        end_id = vertices[(i + 1) % n].id
        if reverse_segments:
            start_id, end_id = end_id, start_id
        segments.append(
            BoundarySegment(
                id=f"seg_{i + 1}",
                start_vertex_id=start_id,
                end_vertex_id=end_id,
            )
        )
    room = Room(
        id="room_001",
        name=room_name,
        vertex_ids=tuple(v.id for v in vertices),
        height_m=height_m,
    )
    return Apartment(
        project_id="TEST-GEOM",
        name="Test geometryczny",
        vertices=vertices,
        boundary_segments=tuple(segments),
        rooms=(room,),
    )


def test_01_rectangle_area_and_perimeter() -> None:
    """TEST 01 – Prostokąt (0,0), (4,0), (4,3), (0,3) -> 12 m², obwód 14 m."""
    apartment = _make_simple_apartment([(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])
    polygon = build_room_polygon(apartment.rooms[0], apartment.vertices)

    assert calculate_room_area(polygon) == pytest.approx(12.0, abs=1e-9)
    assert calculate_room_perimeter(polygon) == pytest.approx(14.0, abs=1e-9)

    metrics = calculate_room_metrics(apartment)
    assert metrics.area_m2 == pytest.approx(12.0, abs=1e-9)
    assert metrics.perimeter_m == pytest.approx(14.0, abs=1e-9)


def test_02_room_volume_and_gross_wall_surface() -> None:
    """TEST 02 – Pokój 5 x 4 m, wysokość 2,8 m -> 20 m², obwód 18 m, kubatura 56 m³, ściany 50,4 m²."""
    apartment = _make_simple_apartment(
        [(0.0, 0.0), (5.0, 0.0), (5.0, 4.0), (0.0, 4.0)],
        height_m=2.8,
    )
    metrics = calculate_room_metrics(apartment)

    assert metrics.area_m2 == pytest.approx(20.0, abs=1e-9)
    assert metrics.perimeter_m == pytest.approx(18.0, abs=1e-9)
    assert metrics.volume_m3 == pytest.approx(56.0, abs=1e-9)
    assert metrics.gross_wall_surface_m2 == pytest.approx(50.4, abs=1e-9)


def test_03_installation_point_from_start_and_end() -> None:
    """TEST 03 – Punkt instalacji na odcinku (0,0)->(4,0): 1,5 m od początku i końca."""
    apartment = _make_simple_apartment([(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])

    pt_from_start = calculate_point_along_segment(apartment, "seg_1", "v1", 1.5)
    assert pt_from_start.x == pytest.approx(1.5, abs=1e-9)
    assert pt_from_start.y == pytest.approx(0.0, abs=1e-9)

    pt_from_end = calculate_point_along_segment(apartment, "seg_1", "v2", 1.5)
    assert pt_from_end.x == pytest.approx(2.5, abs=1e-9)
    assert pt_from_end.y == pytest.approx(0.0, abs=1e-9)


def test_04_invalid_distance_along_segment_raises_controlled_error() -> None:
    """TEST 04 – Odcinek długości 3 m, odległość 5 m -> kontrolowany błąd."""
    apartment = _make_simple_apartment([(0.0, 0.0), (3.0, 0.0), (3.0, 2.0), (0.0, 2.0)])

    with pytest.raises(GeometryError, match="przekracza długość"):
        calculate_point_along_segment(apartment, "seg_1", "v1", 5.0)

    with pytest.raises(GeometryError, match="ujemna"):
        calculate_point_along_segment(apartment, "seg_1", "v1", -0.1)

    with pytest.raises(GeometryError, match="skończoną"):
        calculate_point_along_segment(apartment, "seg_1", "v1", float("nan"))

    with pytest.raises(GeometryError, match="nie należy"):
        calculate_point_along_segment(apartment, "seg_1", "v3", 1.0)

    with pytest.raises(GeometryError, match="Nie znaleziono odcinka"):
        calculate_point_along_segment(apartment, "missing_seg", "v1", 1.0)


def test_05_diagonal_segment_length_and_midpoint() -> None:
    """TEST 05 – Odcinek ukośny (0,0)->(3,4): długość 5 m, punkt w 2,5 m -> (1.5, 2.0)."""
    v1 = Vertex(id="v1", x=0.0, y=0.0)
    v2 = Vertex(id="v2", x=3.0, y=4.0)
    seg = BoundarySegment(id="diag", start_vertex_id="v1", end_vertex_id="v2")

    assert calculate_distance(v1, v2) == pytest.approx(5.0, abs=1e-9)
    assert calculate_segment_length(seg, [v1, v2]) == pytest.approx(5.0, abs=1e-9)

    pt = calculate_point_along_endpoints(v1, v2, 2.5, from_end=False)
    assert pt.x == pytest.approx(1.5, abs=1e-9)
    assert pt.y == pytest.approx(2.0, abs=1e-9)


def test_06_l_shape_room_area_perimeter_and_interior_label() -> None:
    """TEST 06 – Pomieszczenie L: (0,0),(5,0),(5,2),(3,2),(3,4),(0,4) -> 16 m², obwód 18 m."""
    apartment = _make_simple_apartment(
        [(0.0, 0.0), (5.0, 0.0), (5.0, 2.0), (3.0, 2.0), (3.0, 4.0), (0.0, 4.0)],
        height_m=2.75,
        room_name="Pokój L",
    )
    polygon = build_room_polygon(apartment.rooms[0], apartment.vertices)
    metrics = calculate_room_metrics(apartment)

    assert metrics.area_m2 == pytest.approx(16.0, abs=1e-9)
    assert metrics.perimeter_m == pytest.approx(18.0, abs=1e-9)

    # Verify label_point lies strictly inside the L-shape (not in cutout x>3 & y>2)
    lp = polygon.label_point
    assert 0.0 < lp.x < 5.0
    assert 0.0 < lp.y < 4.0
    assert not (lp.x >= 3.0 and lp.y >= 2.0)


def test_07_irregular_room_preserves_83_degree_angle_and_exact_coordinates() -> None:
    """TEST 07 – Nieregularne pomieszczenie w starej kamienicy z kątem 83°."""
    raw = (EXAMPLES_DIR / "apartment_irregular.json").read_text(encoding="utf-8")
    apartment = Apartment.model_validate_json(raw)
    polygon = build_room_polygon(apartment.rooms[0], apartment.vertices)

    # Original coordinates preserved without snapping to 90 degrees
    assert polygon.coordinates[3][0] == pytest.approx(3.2 * math.cos(math.radians(83.0)), abs=1e-12)
    assert polygon.coordinates[3][1] == pytest.approx(3.2 * math.sin(math.radians(83.0)), abs=1e-12)

    angles = calculate_interior_angles_deg(polygon)
    assert angles[0] == pytest.approx(83.0, abs=1e-6)
    assert sum(angles) == pytest.approx(360.0, abs=1e-6)
    assert not any(abs(a - 90.0) < 1e-3 for a in angles)


def test_09_missing_height_returns_null_volume_and_wall_surface() -> None:
    """TEST 09 – Brak wysokości -> pole i obwód dostępne, kubatura i ściany = None."""
    apartment = _make_simple_apartment(
        [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)],
        height_m=None,
    )
    metrics = calculate_room_metrics(apartment)

    assert metrics.area_m2 == pytest.approx(12.0, abs=1e-9)
    assert metrics.perimeter_m == pytest.approx(14.0, abs=1e-9)
    assert metrics.height_m is None
    assert metrics.volume_m3 is None
    assert metrics.gross_wall_surface_m2 is None
    assert calculate_room_volume(12.0, None) is None
    assert calculate_gross_wall_surface(14.0, None) is None


def test_reversed_segment_direction_is_accepted() -> None:
    """Odwrotny kierunek BoundarySegment względem obrysu pokoju jest dopuszczalny."""
    apartment = _make_simple_apartment(
        [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)],
        reverse_segments=True,
    )
    metrics = calculate_room_metrics(apartment)
    assert metrics.area_m2 == pytest.approx(12.0, abs=1e-9)
    assert metrics.perimeter_m == pytest.approx(14.0, abs=1e-9)
    assert metrics.segment_lengths_m["seg_1"] == pytest.approx(4.0, abs=1e-9)


def test_16_no_input_mutation_on_success_or_failure() -> None:
    """TEST 16 – Obliczenia i nieudane operacje nie zmieniają danych wejściowych."""
    apartment = _make_simple_apartment([(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)])
    snapshot = copy.deepcopy(apartment.model_dump())

    _ = calculate_room_metrics(apartment)
    _ = calculate_point_along_segment(apartment, "seg_1", "v1", 1.0)
    with pytest.raises(GeometryError):
        calculate_point_along_segment(apartment, "seg_1", "v1", 99.0)

    assert apartment.model_dump() == snapshot


def test_portable_json_fixtures() -> None:
    """Przenośne przypadki testowe JSON (gotowe pod przyszły silnik Rust/Wasm)."""
    data = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))

    for case in data["room_cases"]:
        apartment = Apartment.model_validate(case["apartment"])
        metrics = calculate_room_metrics(apartment)
        expected = case["expected"]

        assert metrics.area_m2 == pytest.approx(expected["area_m2"], abs=1e-9), case["case_id"]
        assert metrics.perimeter_m == pytest.approx(expected["perimeter_m"], abs=1e-9), case[
            "case_id"
        ]
        if expected["volume_m3"] is None:
            assert metrics.volume_m3 is None
            assert metrics.gross_wall_surface_m2 is None
        else:
            assert metrics.volume_m3 == pytest.approx(expected["volume_m3"], abs=1e-9)
            assert metrics.gross_wall_surface_m2 == pytest.approx(
                expected["gross_wall_surface_m2"], abs=1e-9
            )

    for seg_case in data["segment_point_cases"]:
        start = tuple(seg_case["start"])
        end = tuple(seg_case["end"])
        assert calculate_distance(start, end) == pytest.approx(
            seg_case["expected_length_m"], abs=1e-9
        )
        pt = calculate_point_along_endpoints(
            start, end, seg_case["distance_m"], from_end=seg_case["from_end"]
        )
        assert pt.x == pytest.approx(seg_case["expected_point"][0], abs=1e-9)
        assert pt.y == pytest.approx(seg_case["expected_point"][1], abs=1e-9)


def test_unit_conversion_helpers() -> None:
    assert meters_to_millimeters(4.0) == pytest.approx(4000.0, abs=1e-12)
    assert millimeters_to_meters(4000.0) == pytest.approx(4.0, abs=1e-12)
    with pytest.raises(GeometryError):
        meters_to_millimeters(float("inf"))
    with pytest.raises(GeometryError):
        millimeters_to_meters(float("nan"))
