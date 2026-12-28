"""Property-based Hypothesis tests for Quantity Takeoff invariants (v0.9 – TASK 009A)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from scan2plan.geometry import (
    reverse_room_orientation,
    rotate_apartment,
    scale_apartment,
    translate_apartment,
)
from scan2plan.models import (
    Apartment,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Room,
    VerificationStatus,
    Vertex,
)
from scan2plan.takeoff_engine import calculate_takeoff
from scan2plan.takeoff_models import RoomFinishSpec, TakeoffProfile, WasteRates


def _make_skew_room(width: float, depth: float, skew: float, height_m: float = 2.70) -> Apartment:
    vs = (
        Vertex(id="v1", x=0.0, y=0.0, status=VerificationStatus.MEASURED),
        Vertex(id="v2", x=width, y=0.0, status=VerificationStatus.MEASURED),
        Vertex(id="v3", x=width + skew, y=depth, status=VerificationStatus.MEASURED),
        Vertex(id="v4", x=skew, y=depth, status=VerificationStatus.MEASURED),
    )
    segs = (
        BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", source=MeasurementSource.MANUAL_MEASUREMENT),
        BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", source=MeasurementSource.MANUAL_MEASUREMENT),
        BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", source=MeasurementSource.MANUAL_MEASUREMENT),
        BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", source=MeasurementSource.MANUAL_MEASUREMENT),
    )
    door = Opening(
        id="d1",
        opening_type=OpeningType.DOOR,
        segment_id="s1",
        reference_vertex_id="v1",
        distance_from_ref_m=0.2,
        width_m=min(0.85, width * 0.4),
        height_m=2.00,
    )
    room = Room(
        id="r1",
        name="Pokój skośny",
        vertex_ids=("v1", "v2", "v3", "v4"),
        height_m=height_m,
        height_source=MeasurementSource.MANUAL_MEASUREMENT,
        height_status=VerificationStatus.MEASURED,
    )
    return Apartment(
        schema_version="1.1",
        project_id="HYP-009",
        name="Hypothesis Takeoff",
        vertices=vs,
        boundary_segments=segs,
        rooms=(room,),
        openings=(door,),
    )


@settings(max_examples=40, deadline=None)
@given(
    width=st.floats(min_value=2.5, max_value=12.0, allow_nan=False, allow_infinity=False),
    depth=st.floats(min_value=2.5, max_value=12.0, allow_nan=False, allow_infinity=False),
    skew=st.floats(min_value=-1.5, max_value=1.5, allow_nan=False, allow_infinity=False),
    dx=st.floats(min_value=-50.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=-50.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    angle=st.floats(min_value=-math.pi, max_value=math.pi, allow_nan=False, allow_infinity=False),
)
def test_takeoff_euclidean_and_orientation_invariance(
    width: float, depth: float, skew: float, dx: float, dy: float, angle: float
) -> None:
    apt = _make_skew_room(width, depth, skew)
    base = calculate_takeoff(apt)
    moved = calculate_takeoff(rotate_apartment(translate_apartment(apt, dx, dy), angle))
    flipped = calculate_takeoff(reverse_room_orientation(apt))

    for other in (moved, flipped):
        assert math.isclose(other.total_floor_area_m2, base.total_floor_area_m2, rel_tol=1e-7, abs_tol=1e-7)
        assert math.isclose(other.total_ceiling_area_flat_m2, base.total_ceiling_area_flat_m2, rel_tol=1e-7, abs_tol=1e-7)
        assert other.total_plaster_wall_area_m2 is not None and base.total_plaster_wall_area_m2 is not None
        assert math.isclose(other.total_plaster_wall_area_m2, base.total_plaster_wall_area_m2, rel_tol=1e-7, abs_tol=1e-7)
        assert other.total_baseboard_length_m is not None and base.total_baseboard_length_m is not None
        assert math.isclose(other.total_baseboard_length_m, base.total_baseboard_length_m, rel_tol=1e-7, abs_tol=1e-7)


@settings(max_examples=40, deadline=None)
@given(
    width=st.floats(min_value=3.0, max_value=8.0, allow_nan=False, allow_infinity=False),
    depth=st.floats(min_value=3.0, max_value=8.0, allow_nan=False, allow_infinity=False),
    k=st.floats(min_value=0.5, max_value=3.0, allow_nan=False, allow_infinity=False),
)
def test_takeoff_scaling_k_and_k_squared(width: float, depth: float, k: float) -> None:
    # Note: scale_apartment scales x, y, width_m by k while keeping height_m fixed
    apt = _make_skew_room(width, depth, 0.4, height_m=2.70)
    base = calculate_takeoff(apt)
    scaled = calculate_takeoff(scale_apartment(apt, k))

    assert math.isclose(scaled.total_floor_area_m2, base.total_floor_area_m2 * (k * k), rel_tol=1e-7, abs_tol=1e-7)
    assert math.isclose(scaled.total_ceiling_area_flat_m2, base.total_ceiling_area_flat_m2 * (k * k), rel_tol=1e-7, abs_tol=1e-7)
    assert base.total_baseboard_length_m is not None and scaled.total_baseboard_length_m is not None
    assert math.isclose(scaled.total_baseboard_length_m, base.total_baseboard_length_m * k, rel_tol=1e-7, abs_tol=1e-7)
    assert base.total_gross_wall_surface_m2 is not None and scaled.total_gross_wall_surface_m2 is not None
    assert math.isclose(scaled.total_gross_wall_surface_m2, base.total_gross_wall_surface_m2 * k, rel_tol=1e-7, abs_tol=1e-7)


@settings(max_examples=40, deadline=None)
@given(
    waste_low=st.floats(min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    delta=st.floats(min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    threshold=st.floats(min_value=0.1, max_value=5.0, allow_nan=False, allow_infinity=False),
)
def test_takeoff_waste_monotonicity_knr_geq_net_and_json_roundtrip(
    waste_low: float, delta: float, threshold: float
) -> None:
    apt = _make_skew_room(4.0, 3.5, 0.3, height_m=2.70)
    p_low = TakeoffProfile(
        waste_rates=WasteRates(plaster_pct=waste_low, tiles_pct=waste_low),
        opening_deduction_mode="exact_net",
        room_finishes=(RoomFinishSpec(room_id="r1", floor_finish="tiles", wall_finish="paint"),),
    )
    p_high = TakeoffProfile(
        waste_rates=WasteRates(plaster_pct=waste_low + delta, tiles_pct=waste_low + delta),
        opening_deduction_mode="knr_threshold",
        deduction_threshold_m2=threshold,
        room_finishes=(RoomFinishSpec(room_id="r1", floor_finish="tiles", wall_finish="paint"),),
    )
    r_low = calculate_takeoff(apt, profile=p_low)
    r_high = calculate_takeoff(apt, profile=p_high)

    assert r_high.total_plaster_wall_area_m2 is not None and r_low.total_plaster_wall_area_m2 is not None
    assert r_high.total_plaster_wall_area_m2 + 1e-9 >= r_low.total_plaster_wall_area_m2

    t_low = next(m for m in r_low.materials if m.line_id == "floor_tiles").quantity
    t_high = next(m for m in r_high.materials if m.line_id == "floor_tiles").quantity
    assert t_low.gross is not None and t_high.gross is not None
    assert t_high.gross + 1e-9 >= t_low.gross

    # JSON roundtrip preserves report identically
    raw = r_high.model_dump_json()
    reloaded = type(r_high).model_validate_json(raw)
    assert reloaded == r_high
    with pytest.raises(ValidationError):
        TakeoffProfile.model_validate({"waste_rates": {"tiles_pct": -1.0}})


@settings(max_examples=40, deadline=None)
@given(
    tile_h=st.floats(min_value=0.3, max_value=2.7, allow_nan=False, allow_infinity=False),
    sill_h=st.floats(min_value=0.0, max_value=1.2, allow_nan=False, allow_infinity=False),
    win_h=st.floats(min_value=0.5, max_value=1.4, allow_nan=False, allow_infinity=False),
)
def test_takeoff_tile_plus_paint_conservation_with_window(
    tile_h: float, sill_h: float, win_h: float
) -> None:
    apt = _make_skew_room(4.5, 3.5, 0.25, height_m=2.70)
    win = Opening(
        id="win1",
        opening_type=OpeningType.WINDOW,
        segment_id="s3",
        reference_vertex_id="v3",
        distance_from_ref_m=0.5,
        width_m=1.20,
        height_m=win_h,
        sill_height_m=sill_h,
    )
    apt_w = apt.model_copy(update={"openings": (*apt.openings, win)})
    profile = TakeoffProfile(
        opening_deduction_mode="exact_net",
        paint_above_tiles=True,
        room_finishes=(
            RoomFinishSpec(room_id="r1", wall_finish="tiles", tile_height_m=tile_h),
        ),
    )
    rep = calculate_takeoff(apt_w, profile=profile)
    r = rep.rooms[0]
    assert r.tile_wall_area_m2 is not None
    assert r.paint_wall_area_m2 is not None
    assert r.net_wall_surface_m2 is not None
    assert math.isclose(
        r.tile_wall_area_m2 + r.paint_wall_area_m2,
        r.net_wall_surface_m2,
        rel_tol=1e-7,
        abs_tol=1e-7,
    )
