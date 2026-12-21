"""Property-based tests with Hypothesis (TEST 15 – geometric and serialization invariants)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.geometry import (
    build_room_polygon,
    calculate_distance,
    calculate_point_along_segment,
    calculate_room_area,
    calculate_room_perimeter,
    calculate_segment_length,
    meters_to_millimeters,
    millimeters_to_meters,
    reverse_room_orientation,
    rotate_apartment,
    scale_apartment,
    translate_apartment,
)
from scan2plan.models import Apartment, BoundarySegment, Room, Vertex


@st.composite
def valid_room_apartments(draw: st.DrawFn) -> Apartment:
    """Generate arbitrary valid star-shaped single-room apartments (including irregular angles)."""
    n = draw(st.integers(min_value=3, max_value=8))
    # Evenly spaced base angles with bounded jitter guarantee a simple non-self-intersecting ring
    sector = 2.0 * math.pi / n
    max_jitter = sector * 0.28

    coords: list[tuple[float, float]] = []
    for i in range(n):
        jitter = draw(st.floats(min_value=-max_jitter, max_value=max_jitter, allow_nan=False, allow_infinity=False))
        angle = i * sector + jitter
        radius = draw(st.floats(min_value=1.0, max_value=25.0, allow_nan=False, allow_infinity=False))
        coords.append((radius * math.cos(angle), radius * math.sin(angle)))

    height = draw(
        st.one_of(
            st.none(),
            st.floats(min_value=1.8, max_value=6.0, allow_nan=False, allow_infinity=False),
        )
    )

    vertices = tuple(Vertex(id=f"v{i + 1}", x=x, y=y) for i, (x, y) in enumerate(coords))
    segments = tuple(
        BoundarySegment(
            id=f"s{i + 1}",
            start_vertex_id=vertices[i].id,
            end_vertex_id=vertices[(i + 1) % n].id,
        )
        for i in range(n)
    )
    room = Room(
        id="room_1",
        name="Pomieszczenie testowe",
        vertex_ids=tuple(v.id for v in vertices),
        height_m=height,
    )
    return Apartment(
        project_id="HYP-001",
        name="Property Test",
        vertices=vertices,
        boundary_segments=segments,
        rooms=(room,),
    )


@settings(max_examples=60)
@given(
    apartment=valid_room_apartments(),
    dx=st.floats(min_value=-500.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=-500.0, max_value=500.0, allow_nan=False, allow_infinity=False),
)
def test_property_translation_invariance(apartment: Apartment, dx: float, dy: float) -> None:
    """Properties 1 & 3: Translacja nie zmienia powierzchni ani obwodu."""
    orig_poly = build_room_polygon(apartment.rooms[0], apartment.vertices)
    moved = translate_apartment(apartment, dx, dy)
    moved_poly = build_room_polygon(moved.rooms[0], moved.vertices)

    assert calculate_room_area(moved_poly) == pytest.approx(
        calculate_room_area(orig_poly), rel=1e-7, abs=1e-7
    )
    assert calculate_room_perimeter(moved_poly) == pytest.approx(
        calculate_room_perimeter(orig_poly), rel=1e-7, abs=1e-7
    )


@settings(max_examples=60)
@given(
    apartment=valid_room_apartments(),
    angle_rad=st.floats(
        min_value=-2.0 * math.pi, max_value=2.0 * math.pi, allow_nan=False, allow_infinity=False
    ),
)
def test_property_rotation_invariance(apartment: Apartment, angle_rad: float) -> None:
    """Properties 2 & 4: Obrót nie zmienia powierzchni ani obwodu."""
    orig_poly = build_room_polygon(apartment.rooms[0], apartment.vertices)
    rotated = rotate_apartment(apartment, angle_rad)
    rot_poly = build_room_polygon(rotated.rooms[0], rotated.vertices)

    assert calculate_room_area(rot_poly) == pytest.approx(
        calculate_room_area(orig_poly), rel=1e-7, abs=1e-7
    )
    assert calculate_room_perimeter(rot_poly) == pytest.approx(
        calculate_room_perimeter(orig_poly), rel=1e-7, abs=1e-7
    )


@settings(max_examples=60)
@given(apartment=valid_room_apartments())
def test_property_orientation_reversal_invariance(apartment: Apartment) -> None:
    """Property 5: Odwrócenie orientacji nie zmienia wartości pola ani obwodu."""
    orig_poly = build_room_polygon(apartment.rooms[0], apartment.vertices)
    reversed_apt = reverse_room_orientation(apartment)
    rev_poly = build_room_polygon(reversed_apt.rooms[0], reversed_apt.vertices)

    assert calculate_room_area(rev_poly) == pytest.approx(
        calculate_room_area(orig_poly), rel=1e-9, abs=1e-9
    )
    assert calculate_room_perimeter(rev_poly) == pytest.approx(
        calculate_room_perimeter(orig_poly), rel=1e-9, abs=1e-9
    )


@settings(max_examples=60)
@given(
    apartment=valid_room_apartments(),
    factor=st.one_of(
        st.floats(min_value=0.1, max_value=50.0, allow_nan=False, allow_infinity=False),
        st.floats(min_value=-50.0, max_value=-0.1, allow_nan=False, allow_infinity=False),
    ),
)
def test_property_scaling_area_and_perimeter(apartment: Apartment, factor: float) -> None:
    """Properties 6 & 7: Skalowanie przez k zmienia pole przez k² i obwód przez |k|."""
    orig_poly = build_room_polygon(apartment.rooms[0], apartment.vertices)
    scaled = scale_apartment(apartment, factor)
    scaled_poly = build_room_polygon(scaled.rooms[0], scaled.vertices)

    assert calculate_room_area(scaled_poly) == pytest.approx(
        calculate_room_area(orig_poly) * (factor**2), rel=1e-6, abs=1e-6
    )
    assert calculate_room_perimeter(scaled_poly) == pytest.approx(
        calculate_room_perimeter(orig_poly) * abs(factor), rel=1e-6, abs=1e-6
    )


@settings(max_examples=80)
@given(
    x1=st.floats(min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    y1=st.floats(min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    dx=st.floats(min_value=0.1, max_value=200.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    ratio=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_property_point_along_segment_split_and_symmetry(
    x1: float, y1: float, dx: float, dy: float, ratio: float
) -> None:
    """Properties 8 & 9: Podział odcinka zachowuje sumę długości; pomiar od obu końców spójny."""
    v1 = Vertex(id="v1", x=x1, y=y1)
    v2 = Vertex(id="v2", x=x1 + dx, y=y1 + dy)
    v3 = Vertex(id="v3", x=x1 - dy, y=y1 + dx)
    seg = BoundarySegment(id="seg_main", start_vertex_id="v1", end_vertex_id="v2")
    apt = Apartment(
        project_id="SEG-HYP",
        name="Segment Test",
        vertices=(v1, v2, v3),
        boundary_segments=(
            seg,
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
        ),
        rooms=(Room(id="r1", name="T", vertex_ids=("v1", "v2", "v3")),),
    )

    total_length = calculate_segment_length(seg, apt.vertices)
    dist_from_start = ratio * total_length
    dist_from_end = total_length - dist_from_start

    pt_start = calculate_point_along_segment(apt, "seg_main", "v1", dist_from_start)
    pt_end = calculate_point_along_segment(apt, "seg_main", "v2", dist_from_end)

    # Property 8: sum of split lengths equals total segment length
    d1 = calculate_distance(v1, pt_start)
    d2 = calculate_distance(pt_start, v2)
    assert (d1 + d2) == pytest.approx(total_length, rel=1e-7, abs=1e-7)

    # Property 9: measuring d from start matches measuring (L - d) from end
    assert pt_start.x == pytest.approx(pt_end.x, rel=1e-7, abs=1e-7)
    assert pt_start.y == pytest.approx(pt_end.y, rel=1e-7, abs=1e-7)


@settings(max_examples=50)
@given(apartment=valid_room_apartments())
def test_property_json_roundtrip(apartment: Apartment) -> None:
    """Property 10: Zapis i odczyt JSON zachowują dane."""
    raw_json = apartment.model_dump_json()
    restored = Apartment.model_validate_json(raw_json)
    assert restored == apartment


@settings(max_examples=80)
@given(
    value_m=st.floats(min_value=-1e5, max_value=1e5, allow_nan=False, allow_infinity=False)
)
def test_property_unit_conversion_roundtrip(value_m: float) -> None:
    """Property 11: Konwersja jednostek m <-> mm zachowuje rzeczywiste wymiary."""
    mm_val = meters_to_millimeters(value_m)
    back_m = millimeters_to_meters(mm_val)
    assert back_m == pytest.approx(value_m, rel=1e-12, abs=1e-12)
