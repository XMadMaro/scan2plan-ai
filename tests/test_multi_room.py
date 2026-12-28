"""Multi-room and physical wall geometry & validation tests (v0.2 – TASK 002)."""

from __future__ import annotations

import copy
import math
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.geometry import (
    GeometryError,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_wall_axis,
    calculate_wall_metrics,
    rotate_apartment,
    scale_apartment,
    translate_apartment,
)
from scan2plan.models import (
    Apartment,
    BoundarySegment,
    MeasurementSource,
    Room,
    StructuralType,
    ValidationSeverity,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.validation import validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_multi_room() -> Apartment:
    return Apartment.model_validate_json(
        (EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8")
    )


def test_multi_room_shared_wall_15cm_metrics_and_axis() -> None:
    """Dwa pomieszczenia oddzielone fizyczną ścianą 15 cm zachowują rozłączne obrysy."""
    apt = _load_multi_room()
    snapshot = copy.deepcopy(apt.model_dump())

    report = validate_apartment(apt)
    assert report.is_valid is True
    assert report.error_count == 0

    metrics = calculate_apartment_metrics(apt)
    assert metrics.room_count == 2
    assert metrics.wall_count == 7
    assert metrics.opening_count == 4

    # Independent manual values: Salon 4.0*3.2=12.80, Kuchnia 3.0*3.2=9.60 -> 22.40 m²
    assert metrics.rooms[0].area_m2 == pytest.approx(12.80, abs=1e-9)
    assert metrics.rooms[1].area_m2 == pytest.approx(9.60, abs=1e-9)
    assert metrics.total_geometric_floor_area_m2 == pytest.approx(22.40, abs=1e-9)
    assert metrics.total_volume_m3 == pytest.approx(64.96, abs=1e-9)

    shared_wall = apt.walls[0]
    wgeom = build_wall_geometry(apt, shared_wall)
    assert wgeom.measured_gap_m == pytest.approx(0.15, abs=1e-9)
    assert wgeom.min_gap_m == pytest.approx(0.15, abs=1e-9)
    assert wgeom.max_gap_m == pytest.approx(0.15, abs=1e-9)
    assert wgeom.footprint_area_m2 == pytest.approx(0.48, abs=1e-9)

    axis = calculate_wall_axis(apt, shared_wall)
    assert axis is not None
    assert axis[0].x == pytest.approx(4.075, abs=1e-9)
    assert axis[1].x == pytest.approx(4.075, abs=1e-9)

    wmetrics = calculate_wall_metrics(apt, shared_wall)
    assert wmetrics.is_shared_wall is True
    assert wmetrics.axis_length_m == pytest.approx(3.2, abs=1e-9)

    # Exterior wall offset outward does not intrude into room
    ext_wall = apt.walls[1]  # south exterior wall of Salon (y=0 -> y=-0.38)
    ext_geom = build_wall_geometry(apt, ext_wall)
    assert ext_geom.polygon_coordinates is not None
    ys = [pt[1] for pt in ext_geom.polygon_coordinates]
    assert min(ys) == pytest.approx(-0.38, abs=1e-9)
    assert max(ys) == pytest.approx(0.0, abs=1e-9)

    # No mutation
    assert apt.model_dump() == snapshot


def test_exterior_wall_with_unknown_thickness_never_invents_geometry() -> None:
    """Ściana zewnętrzna z thickness_m=None nie wymyśla fikcyjnej grubości."""
    apt = _load_multi_room()
    wall_no_t = apt.walls[1].model_copy(update={"thickness_m": None})
    apt_mod = apt.model_copy(update={"walls": (apt.walls[0], wall_no_t, *apt.walls[2:])})

    geom = build_wall_geometry(apt_mod, wall_no_t)
    assert geom.polygon_coordinates is None
    assert geom.axis_start is None
    assert geom.footprint_area_m2 is None

    report = validate_apartment(apt_mod)
    assert report.is_valid is True
    assert any(
        i.code == "UNKNOWN_WALL_THICKNESS" and i.affected_element_id == wall_no_t.id
        for i in report.issues
    )


def test_tapered_non_parallel_old_building_wall_is_supported() -> None:
    """Ściana w starej kamienicy o zmiennej grubości (0,24 m -> 0,30 m) zachowuje rzeczywistą geometrię."""
    apt = Apartment(
        schema_version="1.1",
        project_id="KAMIENICA-WALL",
        name="Krzywa ściana działowa",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=4.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=4.0, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=0.0, y=3.0, status=VerificationStatus.MEASURED),
            # Right room face starts at 4.24 at y=0 and widens to 4.30 at y=3
            Vertex(id="v5", x=4.24, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v6", x=7.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v7", x=7.0, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v8", x=4.30, y=3.0, status=VerificationStatus.MEASURED),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s5", start_vertex_id="v5", end_vertex_id="v6", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s6", start_vertex_id="v6", end_vertex_id="v7", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s7", start_vertex_id="v7", end_vertex_id="v8", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s8", start_vertex_id="v8", end_vertex_id="v5", status=VerificationStatus.MEASURED),
        ),
        rooms=(
            Room(id="r1", name="Pokój 1", vertex_ids=("v1", "v2", "v3", "v4"), height_m=3.1, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
            Room(id="r2", name="Pokój 2", vertex_ids=("v5", "v6", "v7", "v8"), height_m=3.1, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
        ),
        walls=(
            Wall(
                id="w_taper",
                face_segment_ids=("s2", "s8"),
                thickness_m=0.27,
                uncertainty_m=0.04,
                structural_type=StructuralType.UNKNOWN,
                status=VerificationStatus.MEASURED,
            ),
        ),
    )

    report = validate_apartment(apt)
    assert report.is_valid is True
    geom = build_wall_geometry(apt, apt.walls[0])
    # Trapezoid footprint: (0.24 + 0.30)/2 * 3.0 = 0.81 m²
    assert geom.footprint_area_m2 == pytest.approx(0.81, abs=1e-9)
    assert geom.min_gap_m == pytest.approx(0.24, abs=1e-3)
    assert geom.max_gap_m == pytest.approx(0.30, abs=1e-3)


def test_overlapping_rooms_are_rejected_and_never_summed() -> None:
    """Nakładające się pomieszczenia blokują walidację (ROOM_OVERLAP) i sumowanie powierzchni."""
    apt = _load_multi_room()
    # Shift Kuchnia west vertices from x=4.15 to x=3.5 -> overlaps Salon by 0.5*3.2 = 1.6 m²
    shifted_vertices = tuple(
        v.model_copy(update={"x": 3.5}) if v.id in ("v5", "v8") else v
        for v in apt.vertices
    )
    apt_overlap = apt.model_copy(update={"vertices": shifted_vertices, "walls": (), "openings": ()})

    report = validate_apartment(apt_overlap)
    assert report.is_valid is False
    assert any(
        i.code == "ROOM_OVERLAP" and i.severity == ValidationSeverity.ERROR
        for i in report.issues
    )
    with pytest.raises(GeometryError, match="nakładają się"):
        calculate_apartment_metrics(apt_overlap)


def test_shared_inner_boundary_without_wall_or_passage_is_rejected() -> None:
    """Styk dwóch pokoi krawędzią bez grubości ściany ani przejścia jest błędem."""
    apt = _load_multi_room()
    # Move Kuchnia west face flush onto Salon east face (x=4.0)
    flush_vertices = tuple(
        v.model_copy(update={"x": 4.0}) if v.id in ("v5", "v8") else v
        for v in apt.vertices
    )
    apt_flush = apt.model_copy(update={"vertices": flush_vertices, "openings": ()})

    report = validate_apartment(apt_flush)
    assert report.is_valid is False
    error_codes = {i.code for i in report.issues if i.severity == ValidationSeverity.ERROR}
    assert "SHARED_INNER_BOUNDARY_COLLISION" in error_codes
    assert "ZERO_GAP_FOR_THICK_WALL" in error_codes


def test_wall_thickness_mismatch_and_same_room_wall_are_rejected() -> None:
    """Niezgodność zadeklarowanej grubości ściany z przerwą między licami -> ERROR."""
    apt = _load_multi_room()

    # Declare 0.30 m thickness when actual gap is 0.15 m
    bad_wall = apt.walls[0].model_copy(update={"thickness_m": 0.30})
    apt_mismatch = apt.model_copy(update={"walls": (bad_wall, *apt.walls[1:])})
    report_m = validate_apartment(apt_mismatch)
    assert report_m.is_valid is False
    assert any(
        i.code == "WALL_THICKNESS_MISMATCH" and i.affected_element_id == "wall_shared_001"
        for i in report_m.issues
    )

    # Shared wall connecting two faces of the SAME room -> ERROR
    same_room_wall = Wall(id="w_same", face_segment_ids=("seg_s_east", "seg_s_west"), thickness_m=4.0)
    apt_same = apt.model_copy(update={"walls": (same_room_wall,)})
    report_s = validate_apartment(apt_same)
    assert report_s.is_valid is False
    assert any(
        i.code == "SAME_ROOM_SHARED_WALL" and i.affected_element_id == "w_same"
        for i in report_s.issues
    )


def test_exterior_wall_overlapping_neighbor_room_is_rejected() -> None:
    """Ściana 1-licowa o grubości wchodzącej w sąsiednie pomieszczenie -> WALL_OVERLAPS_ROOM."""
    apt = _load_multi_room()
    # Replace 2-face shared wall with a 1-face wall of thickness 0.50 m protruding into Kuchnia!
    intruding_wall = Wall(id="w_intrude", face_segment_ids=("seg_s_east",), thickness_m=0.50)
    apt_intrude = apt.model_copy(update={"walls": (intruding_wall,)})
    report = validate_apartment(apt_intrude)
    assert report.is_valid is False
    assert any(
        i.code == "WALL_OVERLAPS_ROOM" and i.affected_element_id == "w_intrude"
        for i in report.issues
    )


@settings(max_examples=40)
@given(
    dx=st.floats(min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    angle_rad=st.floats(min_value=-math.pi, max_value=math.pi, allow_nan=False, allow_infinity=False),
    factor=st.floats(min_value=0.5, max_value=5.0, allow_nan=False, allow_infinity=False),
)
def test_property_multi_room_rigid_and_scale_invariants(
    dx: float, dy: float, angle_rad: float, factor: float
) -> None:
    """Property test: translacja, obrót i skalowanie zachowują spójność wielopomieszczeniową."""
    base = _load_multi_room()
    base_metrics = calculate_apartment_metrics(base)

    moved = rotate_apartment(translate_apartment(base, dx, dy), angle_rad)
    assert validate_apartment(moved).is_valid is True
    moved_metrics = calculate_apartment_metrics(moved)
    assert moved_metrics.total_geometric_floor_area_m2 == pytest.approx(
        base_metrics.total_geometric_floor_area_m2, rel=1e-7, abs=1e-7
    )
    assert moved_metrics.walls[0].measured_gap_m == pytest.approx(0.15, rel=1e-7, abs=1e-7)

    scaled = scale_apartment(base, factor)
    assert validate_apartment(scaled).is_valid is True
    scaled_metrics = calculate_apartment_metrics(scaled)
    assert scaled_metrics.total_geometric_floor_area_m2 == pytest.approx(
        base_metrics.total_geometric_floor_area_m2 * (factor**2), rel=1e-6, abs=1e-6
    )
    assert scaled_metrics.walls[0].measured_gap_m == pytest.approx(
        0.15 * factor, rel=1e-6, abs=1e-6
    )
