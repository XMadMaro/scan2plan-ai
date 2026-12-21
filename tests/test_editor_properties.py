"""Property-based tests (Hypothesis) for TASK 004A deterministic editing engine."""

from __future__ import annotations

import copy
import math

from hypothesis import given, settings, strategies as st
import pytest

from scan2plan.edit_history import EditSession
from scan2plan.edit_operations import (
    MoveVertexOperation,
    ResizeSegmentOperation,
    TranslateWallRigidOperation,
    parse_edit_operation,
)
from scan2plan.editor import apply_operation, preview_operation
from scan2plan.geometry import (
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_distance,
    calculate_segment_length,
    rotate_apartment,
    translate_apartment,
)
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Room,
    SwingDirection,
    VerificationStatus,
    Vertex,
    Wall,
)


def _rect_apartment(width: float, height: float, reverse_seg1: bool = False) -> Apartment:
    s1 = (
        BoundarySegment(id="s1", start_vertex_id="v2", end_vertex_id="v1")
        if reverse_seg1
        else BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2")
    )
    return Apartment(
        schema_version="1.1",
        project_id="PROP-EDIT",
        name="Prop Test",
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=width, y=0.0),
            Vertex(id="v3", x=width, y=height),
            Vertex(id="v4", x=0.0, y=height),
        ),
        boundary_segments=(
            s1,
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4"),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1"),
        ),
        rooms=(Room(id="r1", name="Pokój", vertex_ids=("v1", "v2", "v3", "v4")),),
    )


def _two_room_apartment(w1: float, w2: float, h: float, thickness: float) -> Apartment:
    x2 = w1 + thickness
    return Apartment(
        schema_version="1.1",
        project_id="PROP-SHARED",
        name="Dwa pokoje",
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=w1, y=0.0),
            Vertex(id="v3", x=w1, y=h),
            Vertex(id="v4", x=0.0, y=h),
            Vertex(id="v5", x=x2, y=0.0),
            Vertex(id="v6", x=x2 + w2, y=0.0),
            Vertex(id="v7", x=x2 + w2, y=h),
            Vertex(id="v8", x=x2, y=h),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4"),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1"),
            BoundarySegment(id="k1", start_vertex_id="v5", end_vertex_id="v6"),
            BoundarySegment(id="k2", start_vertex_id="v6", end_vertex_id="v7"),
            BoundarySegment(id="k3", start_vertex_id="v7", end_vertex_id="v8"),
            BoundarySegment(id="k4", start_vertex_id="v8", end_vertex_id="v5"),
        ),
        rooms=(
            Room(id="r1", name="Salon", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="Kuchnia", vertex_ids=("v5", "v6", "v7", "v8")),
        ),
        walls=(
            Wall(id="w_shared", face_segment_ids=("s2", "k4"), thickness_m=thickness),
        ),
        openings=(
            Opening(
                id="d1",
                opening_type=OpeningType.DOOR,
                segment_id="s2",
                reference_vertex_id="v2",
                distance_from_ref_m=0.5,
                width_m=0.8,
                height_m=2.0,
                swing_direction=SwingDirection.INWARD_LEFT,
                wall_id="w_shared",
                connects_room_ids=("r1", "r2"),
                source=MeasurementSource.LASER_MEASUREMENT,
                status=VerificationStatus.MEASURED,
            ),
        ),
    )


@settings(max_examples=40, deadline=None)
@given(
    width=st.floats(min_value=1.5, max_value=10.0, allow_nan=False, allow_infinity=False),
    height=st.floats(min_value=1.5, max_value=10.0, allow_nan=False, allow_infinity=False),
    new_len=st.floats(min_value=0.8, max_value=12.0, allow_nan=False, allow_infinity=False),
    angle_deg=st.floats(min_value=-180.0, max_value=180.0, allow_nan=False, allow_infinity=False),
    tx=st.floats(min_value=-50.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    ty=st.floats(min_value=-50.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    reverse_seg1=st.booleans(),
    anchor_at_v1=st.booleans(),
)
def test_prop_resize_segment_invariants_under_rotation_translation_and_orientation(
    width: float,
    height: float,
    new_len: float,
    angle_deg: float,
    tx: float,
    ty: float,
    reverse_seg1: bool,
    anchor_at_v1: bool,
) -> None:
    base = translate_apartment(rotate_apartment(_rect_apartment(width, height, reverse_seg1), angle_deg), tx, ty)
    anchor_id = "v1" if anchor_at_v1 else "v2"
    moving_id = "v2" if anchor_at_v1 else "v1"

    op = ResizeSegmentOperation(
        segment_id="s1",
        anchor_vertex_id=anchor_id,
        new_length_m=new_len,
        expected_revision=0,
    )
    prev = preview_operation(base, op, base_revision=0)
    res = apply_operation(base, op, base_revision=0)

    assert prev.can_apply is True
    assert res.apartment.model_dump() == apply_operation(base, parse_edit_operation(op.model_dump_json()), base_revision=0).apartment.model_dump()

    vmap_b = {v.id: v for v in base.vertices}
    vmap_a = {v.id: v for v in res.apartment.vertices}

    # Anchor vertex bit-for-bit unchanged
    assert (vmap_a[anchor_id].x, vmap_a[anchor_id].y) == (vmap_b[anchor_id].x, vmap_b[anchor_id].y)
    # New segment length equals requested new_len
    assert calculate_distance(vmap_a[anchor_id], vmap_a[moving_id]) == pytest.approx(new_len, rel=1e-9, abs=1e-9)
    # Unit direction preserved
    old_dx = vmap_b[moving_id].x - vmap_b[anchor_id].x
    old_dy = vmap_b[moving_id].y - vmap_b[anchor_id].y
    new_dx = vmap_a[moving_id].x - vmap_a[anchor_id].x
    new_dy = vmap_a[moving_id].y - vmap_a[anchor_id].y
    old_l = math.hypot(old_dx, old_dy)
    new_l = math.hypot(new_dx, new_dy)
    assert (old_dx / old_l) * (new_dx / new_l) + (old_dy / old_l) * (new_dy / new_l) == pytest.approx(1.0, abs=1e-9)
    # Preview area equals applied area
    assert calculate_apartment_metrics(res.apartment).total_geometric_floor_area_m2 == pytest.approx(
        prev.room_deltas[0].new_area_m2, rel=1e-9, abs=1e-9
    )


@settings(max_examples=30, deadline=None)
@given(
    w1=st.floats(min_value=2.0, max_value=6.0, allow_nan=False, allow_infinity=False),
    w2=st.floats(min_value=2.0, max_value=6.0, allow_nan=False, allow_infinity=False),
    h=st.floats(min_value=2.2, max_value=5.0, allow_nan=False, allow_infinity=False),
    thickness=st.floats(min_value=0.10, max_value=0.35, allow_nan=False, allow_infinity=False),
    shift=st.floats(min_value=-1.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    angle_deg=st.floats(min_value=-180.0, max_value=180.0, allow_nan=False, allow_infinity=False),
)
def test_prop_translate_wall_rigid_preserves_length_thickness_and_undo_reversibility(
    w1: float,
    w2: float,
    h: float,
    thickness: float,
    shift: float,
    angle_deg: float,
) -> None:
    apt = rotate_apartment(_two_room_apartment(w1, w2, h, thickness), angle_deg)
    rad = math.radians(angle_deg)
    dx = shift * math.cos(rad)
    dy = shift * math.sin(rad)

    session = EditSession(apt)
    op = TranslateWallRigidOperation(wall_id="w_shared", dx_m=dx, dy_m=dy, expected_revision=0)
    prev = session.preview(op)
    assert prev.can_apply is True

    res = session.apply_preview(prev.preview_id)
    w_before = build_wall_geometry(apt, apt.walls[0])
    w_after = build_wall_geometry(res.apartment, res.apartment.walls[0])
    assert w_after.measured_gap_m == pytest.approx(w_before.measured_gap_m, abs=1e-8)
    assert w_after.footprint_area_m2 == pytest.approx(w_before.footprint_area_m2, rel=1e-7, abs=1e-8)
    assert calculate_segment_length(res.apartment.boundary_segments[1], res.apartment.vertices) == pytest.approx(h, abs=1e-8)
    # Total area of both rooms combined stays constant under shifting the shared wall along X!
    m_before = calculate_apartment_metrics(apt)
    m_after = calculate_apartment_metrics(res.apartment)
    assert m_after.total_geometric_floor_area_m2 == pytest.approx(m_before.total_geometric_floor_area_m2, rel=1e-7, abs=1e-8)

    # Undo/Redo exact reversibility + monotonic revisions
    before_json = apt.model_dump_json()
    after_json = res.apartment.model_dump_json()
    u = session.undo()
    assert u.new_revision == 2
    assert session.apartment.model_dump_json() == before_json
    assert session.is_dirty is False
    r = session.redo()
    assert r.new_revision == 3
    assert session.apartment.model_dump_json() == after_json


@settings(max_examples=25, deadline=None)
@given(
    bad_x=st.floats(min_value=0.5, max_value=3.5, allow_nan=False, allow_infinity=False),
    bad_y=st.floats(min_value=-20.0, max_value=-0.5, allow_nan=False, allow_infinity=False),
)
def test_prop_failed_operations_never_mutate_session(bad_x: float, bad_y: float) -> None:
    apt = _rect_apartment(4.0, 3.0)
    session = EditSession(apt)
    snap_before = copy.deepcopy(session.apartment)

    # Moving v3 below y=0 with x in [0.5, 3.5] makes edge v3->v4 cross v1->v2 -> guaranteed bowtie
    op = MoveVertexOperation(vertex_id="v3", new_x=bad_x, new_y=bad_y, expected_revision=0)
    prev = session.preview(op)
    assert prev.can_apply is False
    with pytest.raises(Exception):
        session.apply(op)

    assert session.apartment == snap_before
    assert session.current_revision == 0
    assert session.can_undo is False
    assert session.is_dirty is False
