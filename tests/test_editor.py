"""Acceptance and regression tests for TASK 004A – Deterministic Editing Engine."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.edit_history import EditSession, HistoryTransitionResult
from scan2plan.edit_operations import (
    AddOpeningOperation,
    ApprovedElementProtectedError,
    DeleteOpeningOperation,
    EditBlockedError,
    EditImpactPreview,
    MoveCoupledWallEndOperation,
    MoveVertexOperation,
    ResizeSegmentOperation,
    SetVerificationStatusOperation,
    StaleRevisionError,
    TranslateWallRigidOperation,
    UpdateOpeningOperation,
    UpdateRoomOperation,
    UpdateSegmentOperation,
    UpdateWallOperation,
    parse_edit_operation,
)
from scan2plan.editor import apply_operation, preview_operation
from scan2plan.geometry import (
    build_room_polygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_distance,
    calculate_interior_angles_deg,
    calculate_room_metrics,
    calculate_segment_length,
)
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Room,
    StructuralType,
    SwingDirection,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.validation import load_and_validate_json, validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"


def _load_example(filename: str) -> Apartment:
    apt, report = load_and_validate_json(EXAMPLES_DIR / filename)
    assert apt is not None and report.is_valid
    return apt


def _make_83_deg_room() -> Apartment:
    """Room with an explicit 83° angle at v1 (0,0)-(4,0)-(4+3*cos(83°), 3*sin(83°))-(3*cos(83°), 3*sin(83°))."""
    rad = math.radians(83.0)
    dx = 3.0 * math.cos(rad)
    dy = 3.0 * math.sin(rad)
    return Apartment(
        schema_version="1.1",
        project_id="KAMIENICA-83",
        name="Pokój 83 stopnie",
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, source=MeasurementSource.LASER_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=4.0, y=0.0, source=MeasurementSource.LASER_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=4.0 + dx, y=dy, source=MeasurementSource.LASER_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=dx, y=dy, source=MeasurementSource.LASER_MEASUREMENT, status=VerificationStatus.MEASURED),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", status=VerificationStatus.MEASURED),
        ),
        rooms=(
            Room(
                id="r1",
                name="Pokój 83°",
                vertex_ids=("v1", "v2", "v3", "v4"),
                height_m=3.1,
                height_source=MeasurementSource.LASER_MEASUREMENT,
                height_status=VerificationStatus.MEASURED,
            ),
        ),
    )


def _make_tapered_shared_wall_apartment() -> Apartment:
    """Two rooms separated by a non-parallel (tapered) 2-face wall (0.15 m at y=0, 0.28 m at y=3)."""
    return Apartment(
        schema_version="1.1",
        project_id="TAPER-01",
        name="Ściana klinowa",
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=4.0, y=0.0),
            Vertex(id="v3", x=4.0, y=3.0),
            Vertex(id="v4", x=0.0, y=3.0),
            Vertex(id="v5", x=4.15, y=0.0),
            Vertex(id="v6", x=7.2, y=0.0),
            Vertex(id="v7", x=7.2, y=3.0),
            Vertex(id="v8", x=4.28, y=3.0),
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
            Room(id="r1", name="Pokój 1", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="Pokój 2", vertex_ids=("v5", "v6", "v7", "v8")),
        ),
        walls=(
            Wall(id="w_taper", face_segment_ids=("s2", "k4"), thickness_m=None),
        ),
    )


def _make_overhanging_shared_wall_apartment() -> Apartment:
    """Two rooms where the opposite face extends 2 m past the moving end (ambiguous 1:1 coupling)."""
    return Apartment(
        schema_version="1.1",
        project_id="OVERHANG-01",
        name="Ściana o nierównych licach",
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=4.0, y=0.0),
            Vertex(id="v3", x=4.0, y=3.0),
            Vertex(id="v4", x=0.0, y=3.0),
            Vertex(id="v5", x=4.15, y=0.0),
            Vertex(id="v6", x=7.15, y=0.0),
            Vertex(id="v7", x=7.15, y=5.0),
            Vertex(id="v8", x=4.15, y=5.0),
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
            Room(id="r1", name="Pokój 1", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="Korytarz", vertex_ids=("v5", "v6", "v7", "v8")),
        ),
        walls=(
            Wall(id="w_overhang", face_segment_ids=("s2", "k4"), thickness_m=0.15),
        ),
    )


# ---------------------------------------------------------------------------
# 1-5: move_vertex, resize_segment (start/end anchor, oblique direction, 83° preservation)
# ---------------------------------------------------------------------------

def test_01_move_vertex_updates_coordinates_and_recalculates_metrics() -> None:
    apt = _load_example("apartment_rectangle.json")
    op = MoveVertexOperation(vertex_id="v2", new_x=5.0, new_y=0.0, expected_revision=0)
    preview = preview_operation(apt, op, base_revision=0)

    assert preview.can_apply is True
    assert preview.validation.is_valid is True
    assert len(preview.moved_vertices) == 1
    assert preview.moved_vertices[0].vertex_id == "v2"
    assert preview.moved_vertices[0].new_x == pytest.approx(5.0)
    assert preview.moved_vertices[0].new_y == pytest.approx(0.0)
    assert preview.room_deltas[0].old_area_m2 == pytest.approx(12.0)
    assert preview.room_deltas[0].new_area_m2 == pytest.approx(13.5)

    applied = apply_operation(apt, op, base_revision=0)
    assert applied.new_revision == 1
    assert calculate_room_metrics(applied.apartment).area_m2 == pytest.approx(13.5)
    # Source must NOT be silently changed when omitted
    v2_before = next(v for v in apt.vertices if v.id == "v2")
    v2_after = next(v for v in applied.apartment.vertices if v.id == "v2")
    assert v2_after.source == v2_before.source
    # Status must NOT be auto-promoted to MEASURED
    assert v2_after.status != VerificationStatus.MEASURED


def test_02_03_resize_segment_with_start_and_end_anchor() -> None:
    apt = _load_example("apartment_rectangle.json")

    # Anchor at start (v1): v2 moves from (4, 0) to (4.5, 0)
    op_start = ResizeSegmentOperation(
        segment_id="segment_001",
        anchor_vertex_id="v1",
        new_length_m=4.5,
        expected_revision=0,
    )
    res_start = apply_operation(apt, op_start, base_revision=0)
    vmap_s = {v.id: v for v in res_start.apartment.vertices}
    assert (vmap_s["v1"].x, vmap_s["v1"].y) == (0.0, 0.0)
    assert (vmap_s["v2"].x, vmap_s["v2"].y) == pytest.approx((4.5, 0.0))
    assert calculate_segment_length(res_start.apartment.boundary_segments[0], vmap_s) == pytest.approx(4.5)

    # Anchor at end (v2): v1 moves from (0, 0) to (-0.5, 0)
    op_end = ResizeSegmentOperation(
        segment_id="segment_001",
        anchor_vertex_id="v2",
        new_length_m=4.5,
        expected_revision=0,
    )
    res_end = apply_operation(apt, op_end, base_revision=0)
    vmap_e = {v.id: v for v in res_end.apartment.vertices}
    assert (vmap_e["v2"].x, vmap_e["v2"].y) == (4.0, 0.0)
    assert (vmap_e["v1"].x, vmap_e["v1"].y) == pytest.approx((-0.5, 0.0))
    assert calculate_segment_length(res_end.apartment.boundary_segments[0], vmap_e) == pytest.approx(4.5)


def test_04_05_resize_preserves_oblique_direction_and_83_deg_angle() -> None:
    apt = _make_83_deg_room()
    angles_before = calculate_interior_angles_deg(build_room_polygon(apt.rooms[0], apt.vertices))
    assert angles_before[0] == pytest.approx(83.0, abs=1e-6)

    # Resize bottom segment s1 (v1 -> v2) from 4.0 to 4.6 m, keeping v1 fixed
    # v1, v4 do not move -> angle at v1 MUST remain exactly 83.0°!
    op = ResizeSegmentOperation(
        segment_id="s1",
        anchor_vertex_id="v1",
        new_length_m=4.6,
        expected_revision=0,
        source=MeasurementSource.LASER_MEASUREMENT,
        status=VerificationStatus.MEASURED,
    )
    res = apply_operation(apt, op, base_revision=0)
    angles_after = calculate_interior_angles_deg(build_room_polygon(res.apartment.rooms[0], res.apartment.vertices))
    assert angles_after[0] == pytest.approx(83.0, abs=1e-6)

    # Also resize the oblique segment s4 (v4 -> v1) anchoring at v1: direction (83°) must remain exact
    op_oblique = ResizeSegmentOperation(
        segment_id="s4",
        anchor_vertex_id="v1",
        new_length_m=3.5,
        expected_revision=1,
    )
    res2 = apply_operation(res.apartment, op_oblique, base_revision=1)
    vmap2 = {v.id: v for v in res2.apartment.vertices}
    rad = math.radians(83.0)
    assert vmap2["v4"].x == pytest.approx(3.5 * math.cos(rad), abs=1e-9)
    assert vmap2["v4"].y == pytest.approx(3.5 * math.sin(rad), abs=1e-9)
    angles_after2 = calculate_interior_angles_deg(build_room_polygon(res2.apartment.rooms[0], res2.apartment.vertices))
    assert angles_after2[0] == pytest.approx(83.0, abs=1e-6)
    # Calculated moving vertex must NEVER be auto-marked MEASURED!
    assert vmap2["v4"].status == VerificationStatus.UNVERIFIED
    # And its measurement source was NOT silently changed
    assert vmap2["v4"].source == MeasurementSource.LASER_MEASUREMENT


# ---------------------------------------------------------------------------
# 6-8: Invalid geometry detection (self-intersection, room collision, opening OOB)
# ---------------------------------------------------------------------------

def test_06_07_08_invalid_edits_blocked_without_crash_or_mutation() -> None:
    # 6. Self-intersection (moving v3 across v1-v2 edge creates a genuine bowtie)
    rect = _load_example("apartment_rectangle.json")
    rect_copy = copy.deepcopy(rect)
    op_self = MoveVertexOperation(vertex_id="v3", new_x=2.0, new_y=-2.0, expected_revision=0)
    prev_self = preview_operation(rect, op_self, base_revision=0)
    assert prev_self.can_apply is False
    assert prev_self.validation.is_valid is False
    assert any(i.code == "SELF_INTERSECTING_POLYGON" for i in prev_self.validation.issues)
    assert prev_self.room_deltas[0].new_area_m2 is None  # Must not compute metrics on invalid polygon
    with pytest.raises(EditBlockedError):
        apply_operation(rect, op_self, base_revision=0)
    assert rect == rect_copy

    # 7. Room overlap / collision in multi-room model
    multi = _load_example("apartment_multi_room.json")
    op_collide = TranslateWallRigidOperation(wall_id="wall_shared_001", dx_m=3.5, dy_m=0.0, expected_revision=0)
    prev_collide = preview_operation(multi, op_collide, base_revision=0)
    assert prev_collide.can_apply is False
    assert prev_collide.validation.is_valid is False
    with pytest.raises(EditBlockedError):
        apply_operation(multi, op_collide, base_revision=0)

    # 8. Opening out of bounds after shrinking wall
    # door_entry on seg_s_south: distance=0.8, width=0.9 -> needs >= 1.7 m
    op_oob = ResizeSegmentOperation(
        segment_id="seg_s_south",
        anchor_vertex_id="v1",
        new_length_m=1.2,
        expected_revision=0,
    )
    prev_oob = preview_operation(multi, op_oob, base_revision=0)
    assert prev_oob.can_apply is False
    assert any(i.code == "OPENING_OUT_OF_BOUNDS" for i in prev_oob.validation.issues)
    assert any(oi.opening_id == "door_entry" and not oi.valid_after for oi in prev_oob.opening_impacts)
    with pytest.raises(EditBlockedError):
        apply_operation(multi, op_oob, base_revision=0)


# ---------------------------------------------------------------------------
# 9-12: Shared wall operations (move_coupled_wall_end, translate_wall_rigid, ambiguous refusal)
# ---------------------------------------------------------------------------

def test_09_10_11_12_shared_wall_coupled_end_rigid_translate_and_ambiguity_refusal() -> None:
    multi = _load_example("apartment_multi_room.json")

    # 9. move_coupled_wall_end on parallel aligned 2-face wall_shared_001 (seg_s_east & seg_k_west, len 3.2 -> 3.6)
    op_coupled = MoveCoupledWallEndOperation(
        wall_id="wall_shared_001",
        primary_segment_id="seg_s_east",
        anchor_vertex_id="v2",
        new_length_m=3.6,
        expected_revision=0,
    )
    prev_c = preview_operation(multi, op_coupled, base_revision=0)
    assert prev_c.can_apply is True
    res_c = apply_operation(multi, op_coupled, base_revision=0)
    w_before = build_wall_geometry(multi, multi.walls[0])
    w_after = build_wall_geometry(res_c.apartment, res_c.apartment.walls[0])
    assert w_after.measured_gap_m == pytest.approx(w_before.measured_gap_m, abs=1e-9)
    vmap_c = {v.id: v for v in res_c.apartment.vertices}
    assert vmap_c["v3"].y == pytest.approx(3.6)
    assert vmap_c["v8"].y == pytest.approx(3.6)
    assert vmap_c["v2"].y == pytest.approx(0.0)
    assert vmap_c["v5"].y == pytest.approx(0.0)

    # 10 & 11. translate_wall_rigid preserves wall thickness, length, and opening offsets
    op_rigid = TranslateWallRigidOperation(
        wall_id="wall_shared_001",
        dx_m=0.25,
        dy_m=0.0,
        expected_revision=0,
    )
    res_r = apply_operation(multi, op_rigid, base_revision=0)
    assert validate_apartment(res_r.apartment).is_valid is True
    w_r = build_wall_geometry(res_r.apartment, res_r.apartment.walls[0])
    assert w_r.measured_gap_m == pytest.approx(0.15, abs=1e-9)
    vmap_r = {v.id: v for v in res_r.apartment.vertices}
    seg_s_east = next(s for s in res_r.apartment.boundary_segments if s.id == "seg_s_east")
    seg_k_west = next(s for s in res_r.apartment.boundary_segments if s.id == "seg_k_west")
    assert calculate_segment_length(seg_s_east, vmap_r) == pytest.approx(3.2, abs=1e-9)
    assert calculate_segment_length(seg_k_west, vmap_r) == pytest.approx(3.2, abs=1e-9)
    metrics_r = calculate_apartment_metrics(res_r.apartment)
    salon_m = next(r for r in metrics_r.rooms if r.room_id == "room_salon")
    kuchnia_m = next(r for r in metrics_r.rooms if r.room_id == "room_kuchnia")
    assert salon_m.area_m2 == pytest.approx(4.25 * 3.2)
    assert kuchnia_m.area_m2 == pytest.approx(2.75 * 3.2)

    # 12A. Tapered (non-parallel) faces -> controlled refusal for move_coupled_wall_end
    taper = _make_tapered_shared_wall_apartment()
    op_taper = MoveCoupledWallEndOperation(
        wall_id="w_taper",
        primary_segment_id="s2",
        anchor_vertex_id="v2",
        new_length_m=3.5,
        expected_revision=0,
    )
    prev_t = preview_operation(taper, op_taper, base_revision=0)
    assert prev_t.can_apply is False
    assert any(c.code == "AMBIGUOUS_COUPLED_WALL_FACES" for c in prev_t.conflicts)
    with pytest.raises(EditBlockedError):
        apply_operation(taper, op_taper, base_revision=0)

    # 12B. Overhanging (unaligned moving end) -> controlled refusal for move_coupled_wall_end
    overhang = _make_overhanging_shared_wall_apartment()
    op_over = MoveCoupledWallEndOperation(
        wall_id="w_overhang",
        primary_segment_id="s2",
        anchor_vertex_id="v2",
        new_length_m=3.4,
        expected_revision=0,
    )
    prev_o = preview_operation(overhang, op_over, base_revision=0)
    assert prev_o.can_apply is False
    assert any(c.code == "AMBIGUOUS_COUPLED_WALL_FACES" for c in prev_o.conflicts)


# ---------------------------------------------------------------------------
# 13-16: Openings CRUD & single physical opening deducted on both faces of shared wall
# ---------------------------------------------------------------------------

def test_13_14_15_16_openings_crud_and_shared_wall_deduction() -> None:
    multi = _load_example("apartment_multi_room.json")
    session = EditSession(multi)

    # Delete existing shared door first so we can add a new one cleanly
    res_del = session.apply(DeleteOpeningOperation(opening_id="door_salon_kuchnia", expected_revision=0))
    assert res_del.new_revision == 1
    assert all(o.id != "door_salon_kuchnia" for o in session.apartment.openings)
    m_no_shared = calculate_apartment_metrics(session.apartment)

    # Add single physical door on shared wall_shared_001
    add_op = AddOpeningOperation(
        opening_id="door_new_shared",
        opening_type=OpeningType.DOOR,
        segment_id="seg_s_east",
        reference_vertex_id="v2",
        distance_from_ref_m=1.0,
        width_m=0.8,
        height_m=2.0,
        swing_direction=SwingDirection.INWARD_LEFT,
        wall_id="wall_shared_001",
        connects_room_ids=("room_salon", "room_kuchnia"),
        source=MeasurementSource.LASER_MEASUREMENT,
        status=VerificationStatus.MEASURED,
        expected_revision=1,
    )
    res_add = session.apply(add_op)
    assert res_add.new_revision == 2
    m_after_add = calculate_apartment_metrics(session.apartment)
    assert m_after_add.opening_count == m_no_shared.opening_count + 1

    # Both Salon and Kuchnia lose 0.8 * 2.0 = 1.6 m² net wall surface from that single opening!
    s_before = next(r for r in m_no_shared.rooms if r.room_id == "room_salon")
    k_before = next(r for r in m_no_shared.rooms if r.room_id == "room_kuchnia")
    s_after = next(r for r in m_after_add.rooms if r.room_id == "room_salon")
    k_after = next(r for r in m_after_add.rooms if r.room_id == "room_kuchnia")
    assert s_before.net_wall_surface_m2 - s_after.net_wall_surface_m2 == pytest.approx(1.6)
    assert k_before.net_wall_surface_m2 - k_after.net_wall_surface_m2 == pytest.approx(1.6)

    # Update door width 0.8 -> 0.9 m
    upd_op = UpdateOpeningOperation(
        opening_id="door_new_shared",
        width_m=0.9,
        expected_revision=2,
    )
    res_upd = session.apply(upd_op)
    assert res_upd.new_revision == 3
    m_after_upd = calculate_apartment_metrics(session.apartment)
    s_upd = next(r for r in m_after_upd.rooms if r.room_id == "room_salon")
    k_upd = next(r for r in m_after_upd.rooms if r.room_id == "room_kuchnia")
    assert s_before.net_wall_surface_m2 - s_upd.net_wall_surface_m2 == pytest.approx(1.8)
    assert k_before.net_wall_surface_m2 - k_upd.net_wall_surface_m2 == pytest.approx(1.8)


# ---------------------------------------------------------------------------
# 17-18: Direct and indirect APPROVED protection + explicit unlock via set_verification_status
# ---------------------------------------------------------------------------

def test_17_18_approved_protection_direct_indirect_and_explicit_unlock() -> None:
    multi = _load_example("apartment_multi_room.json")
    session = EditSession(multi)

    # Explicitly approve seg_k_south, wall_shared_001, and room_salon height
    session.apply(
        SetVerificationStatusOperation(
            target_kind="segment",
            target_id="seg_k_south",
            new_status=VerificationStatus.APPROVED,
            expected_revision=0,
        )
    )
    session.apply(
        SetVerificationStatusOperation(
            target_kind="room_height",
            target_id="room_salon",
            new_status=VerificationStatus.APPROVED,
            expected_revision=1,
        )
    )

    # 17A. Direct edit of APPROVED segment (even trying to downgrade status via update_segment!) -> BLOCKED
    bypass_seg = UpdateSegmentOperation(
        segment_id="seg_k_south",
        structural_type=StructuralType.PARTITION,
        status=VerificationStatus.UNVERIFIED,
        expected_revision=2,
    )
    prev_bypass = session.preview(bypass_seg)
    assert prev_bypass.can_apply is False
    assert any(v.element_id == "seg_k_south" for v in prev_bypass.approved_violations)
    with pytest.raises(ApprovedElementProtectedError):
        session.apply(bypass_seg)

    # 17B. Direct edit of APPROVED room height (even trying to pass height_status=UNVERIFIED) -> BLOCKED
    bypass_room = UpdateRoomOperation(
        room_id="room_salon",
        height_m=3.0,
        height_status=VerificationStatus.UNVERIFIED,
        expected_revision=2,
    )
    with pytest.raises(ApprovedElementProtectedError):
        session.apply(bypass_room)

    # 18. INDIRECT modification: moving wall_shared_001 shifts v5, which changes length of APPROVED seg_k_south!
    indirect_op = TranslateWallRigidOperation(
        wall_id="wall_shared_001",
        dx_m=0.20,
        dy_m=0.0,
        expected_revision=2,
    )
    prev_ind = session.preview(indirect_op)
    assert prev_ind.can_apply is False
    assert any(v.element_id == "seg_k_south" and v.indirect for v in prev_ind.approved_violations)
    with pytest.raises(ApprovedElementProtectedError):
        session.apply(indirect_op)

    # Also indirect: moving vertex v6 directly changes APPROVED seg_k_south!
    indirect_v = MoveVertexOperation(vertex_id="v6", new_x=7.5, new_y=0.0, expected_revision=2)
    prev_iv = session.preview(indirect_v)
    assert prev_iv.can_apply is False
    assert any(v.element_id == "seg_k_south" for v in prev_iv.approved_violations)

    # Explicit unlock via SetVerificationStatusOperation allows the edit cleanly
    session.apply(
        SetVerificationStatusOperation(
            target_kind="segment",
            target_id="seg_k_south",
            new_status=VerificationStatus.MEASURED,
            reason="Weryfikacja ponowna po pomiarze kontrolnym",
            expected_revision=2,
        )
    )
    res_after_unlock = session.apply(
        TranslateWallRigidOperation(
            wall_id="wall_shared_001",
            dx_m=0.20,
            dy_m=0.0,
            expected_revision=3,
        )
    )
    assert res_after_unlock.new_revision == 4


def test_update_wall_thickness_conflict_and_unknown_not_auto_changed() -> None:
    multi = _load_example("apartment_multi_room.json")
    # 2-face wall_shared_001 has geometric gap 0.15 m; changing declared thickness to 0.30 m without moving faces MUST fail
    op_thick = UpdateWallOperation(
        wall_id="wall_shared_001",
        thickness_m=0.30,
        expected_revision=0,
    )
    prev = preview_operation(multi, op_thick, base_revision=0)
    assert prev.can_apply is False
    assert any(i.code == "WALL_THICKNESS_MISMATCH" for i in prev.validation.issues)
    assert any(c.code == "WALL_THICKNESS_GEOMETRY_CONFLICT" for c in prev.conflicts)

    # Updating unrelated field on wall with UNKNOWN structural_type must keep UNKNOWN
    op_ext = UpdateWallOperation(
        wall_id="wall_ext_south_salon",
        status=VerificationStatus.MEASURED,
        expected_revision=0,
    )
    res_ext = apply_operation(multi, op_ext, base_revision=0)
    ext_after = next(w for w in res_ext.apartment.walls if w.id == "wall_ext_south_salon")
    assert ext_after.structural_type == StructuralType.UNKNOWN


# ---------------------------------------------------------------------------
# 19-28: Immutability, Undo/Redo, monotonic revisions, stale previews, is_dirty, Preview==Apply
# ---------------------------------------------------------------------------

def test_19_to_28_session_revisions_undo_redo_dirty_and_preview_apply_parity() -> None:
    rect = _load_example("apartment_rectangle.json")
    original_json = rect.model_dump_json()
    session = EditSession(rect, max_history=3)

    assert session.current_revision == 0
    assert session.is_dirty is False
    assert session.can_undo is False
    assert session.can_redo is False

    # 19. Preview does not mutate anything
    op1 = ResizeSegmentOperation(segment_id="segment_001", anchor_vertex_id="v1", new_length_m=4.5, expected_revision=0)
    prev1 = session.preview(op1)
    assert prev1.can_apply is True
    assert session.current_revision == 0
    assert session.is_dirty is False
    assert session.apartment.model_dump_json() == original_json

    # 28. Apply matches preview exactly
    res1 = session.apply_preview(prev1.preview_id)
    assert res1.new_revision == 1
    assert session.is_dirty is True
    assert session.can_undo is True
    assert calculate_room_metrics(session.apartment).area_m2 == pytest.approx(prev1.room_deltas[0].new_area_m2)

    # 24. Stale expected_revision rejected without mutation
    stale_op = ResizeSegmentOperation(segment_id="segment_001", anchor_vertex_id="v1", new_length_m=5.0, expected_revision=0)
    with pytest.raises(StaleRevisionError):
        session.apply(stale_op)
    assert session.current_revision == 1

    # 21 & 26 & 27. Undo returns to saved state -> is_dirty becomes False, revision monotonically increments!
    prev_before_undo = session.preview(
        UpdateRoomOperation(room_id="room_001", name="Salon główny", expected_revision=1)
    )
    undo_res = session.undo()
    assert isinstance(undo_res, HistoryTransitionResult)
    assert undo_res.new_revision == 2  # Monotonic!
    assert session.current_revision == 2
    assert session.apartment.model_dump_json() == original_json
    assert session.is_dirty is False  # Returned to saved state!
    assert session.can_redo is True

    # 25. Stale preview created before Undo MUST be rejected even after Redo!
    with pytest.raises(StaleRevisionError):
        session.apply_preview(prev_before_undo.preview_id)

    # 22. Redo restores edited state and increments revision monotonically
    redo_res = session.redo()
    assert redo_res.new_revision == 3
    assert session.is_dirty is True
    assert calculate_room_metrics(session.apartment).area_m2 == pytest.approx(prev1.room_deltas[0].new_area_m2)

    # Still rejects pre-undo preview_id after redo
    with pytest.raises(StaleRevisionError):
        session.apply_preview(prev_before_undo.preview_id)

    # 23. Undo then apply new op clears Redo branch
    session.undo()  # rev 4
    assert session.can_redo is True
    session.apply(UpdateRoomOperation(room_id="room_001", name="Pokój dzienny", expected_revision=4))  # rev 5
    assert session.can_redo is False
    assert session.is_dirty is True

    # Mark saved -> is_dirty becomes False
    session.mark_saved()
    assert session.is_dirty is False

    # Bounded history check (max_history=3)
    for idx in range(5):
        session.apply(
            UpdateRoomOperation(
                room_id="room_001",
                name=f"Pokój {idx}",
                expected_revision=session.current_revision,
            )
        )
    assert len(session.history) == 3


# ---------------------------------------------------------------------------
# 29-35: NaN/Inf rejection, schema 1.0/1.1/1.2 compat, underlay preservation, JSON serialization
# ---------------------------------------------------------------------------

def test_29_30_31_32_35_nan_inf_schema_compat_underlay_and_json_roundtrip() -> None:
    # 29. NaN / Inf rejected at contract level
    for bad_val in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValidationError):
            MoveVertexOperation(vertex_id="v1", new_x=bad_val, new_y=0.0)
        with pytest.raises(ValidationError):
            ResizeSegmentOperation(segment_id="s1", anchor_vertex_id="v1", new_length_m=bad_val)

    # 30. Schema 1.0 stays 1.0 and rejects v1.1 opening addition without silently bumping schema_version
    apt_v10 = _load_example("apartment_rectangle.json")
    assert apt_v10.schema_version == "1.0"
    res_v10 = apply_operation(
        apt_v10,
        UpdateRoomOperation(room_id="room_001", height_m=2.75, expected_revision=0),
        base_revision=0,
    )
    assert res_v10.apartment.schema_version == "1.0"
    prev_v10_op = preview_operation(
        apt_v10,
        AddOpeningOperation(
            opening_id="d1",
            opening_type=OpeningType.DOOR,
            segment_id="segment_001",
            reference_vertex_id="v1",
            distance_from_ref_m=0.5,
            width_m=0.9,
            expected_revision=0,
        ),
        base_revision=0,
    )
    assert prev_v10_op.can_apply is False
    assert any(i.code == "UNSUPPORTED_SCHEMA_FEATURE" for i in prev_v10_op.validation.issues)

    # 31 & 32. Schema 1.2 with archival underlay preserved intact across edits & stable IDs
    arch_path = OUTPUT_DIR / "underlay_demo" / "apartment_archival_demo.json"
    if arch_path.is_file():
        apt_v12, rep_v12 = load_and_validate_json(arch_path)
        assert apt_v12 is not None and rep_v12.is_valid and apt_v12.underlay is not None
        res_v12 = apply_operation(
            apt_v12,
            UpdateRoomOperation(room_id="room_salon", height_m=3.05, height_source=MeasurementSource.LASER_MEASUREMENT, expected_revision=0),
            base_revision=0,
        )
        assert res_v12.apartment.schema_version == "1.2"
        assert res_v12.apartment.state == ApartmentState.ARCHIVAL
        assert res_v12.apartment.underlay == apt_v12.underlay
        assert [r.id for r in res_v12.apartment.rooms] == [r.id for r in apt_v12.rooms]

    # 35. Discriminated union JSON serialization & roundtrip
    raw_payload = json.dumps(
        {
            "operation": "resize_segment",
            "segment_id": "segment_001",
            "anchor_vertex_id": "v1",
            "new_length_m": 4.25,
            "expected_revision": 0,
            "source": "manual_measurement",
        }
    )
    parsed = parse_edit_operation(raw_payload)
    assert isinstance(parsed, ResizeSegmentOperation)
    assert parsed.new_length_m == pytest.approx(4.25)
    prev = preview_operation(apt_v10, parsed, base_revision=0)
    prev_json = prev.model_dump_json()
    prev_roundtrip = EditImpactPreview.model_validate_json(prev_json)
    assert prev_roundtrip.preview_id == prev.preview_id
    assert prev_roundtrip.can_apply == prev.can_apply


def test_extra_edge_cases_normal_offset_clear_height_opening_approval_and_preview_mismatch() -> None:
    multi = _load_example("apartment_multi_room.json")
    session = EditSession(multi)

    # Translate wall along outward normal of face_segment_ids[0] (seg_s_east outward normal is +X)
    op_norm = TranslateWallRigidOperation(
        wall_id="wall_shared_001",
        normal_offset_m=0.20,
        expected_revision=0,
    )
    res_norm = session.apply(op_norm)
    assert res_norm.new_revision == 1
    vmap = {v.id: v for v in session.apartment.vertices}
    assert vmap["v2"].x == pytest.approx(4.20)
    assert vmap["v5"].x == pytest.approx(4.35)

    # Clear height to unknown (None) -> volume & gross/net wall surface become None; approving None height blocked
    session.apply(UpdateRoomOperation(room_id="room_salon", clear_height=True, expected_revision=1))
    salon_m = calculate_room_metrics(session.apartment, "room_salon")
    assert salon_m.height_m is None
    assert salon_m.volume_m3 is None
    assert salon_m.gross_wall_surface_m2 is None
    with pytest.raises(EditBlockedError):
        session.apply(
            SetVerificationStatusOperation(
                target_kind="room_height",
                target_id="room_salon",
                new_status=VerificationStatus.APPROVED,
                expected_revision=2,
            )
        )

    # Approve door_salon_kuchnia -> moving wall_shared_001 or seg_s_east must be blocked indirectly
    session.apply(
        SetVerificationStatusOperation(
            target_kind="opening",
            target_id="door_salon_kuchnia",
            new_status=VerificationStatus.APPROVED,
            expected_revision=2,
        )
    )
    with pytest.raises(ApprovedElementProtectedError):
        session.apply(
            TranslateWallRigidOperation(
                wall_id="wall_shared_001",
                dx_m=-0.10,
                dy_m=0.0,
                expected_revision=3,
            )
        )

    # Approve seg_k_east -> adding an opening on APPROVED segment must be blocked indirectly
    session.apply(
        SetVerificationStatusOperation(
            target_kind="segment",
            target_id="seg_k_east",
            new_status=VerificationStatus.APPROVED,
            expected_revision=3,
        )
    )
    with pytest.raises(ApprovedElementProtectedError):
        session.apply(
            AddOpeningOperation(
                opening_id="win_extra",
                opening_type=OpeningType.WINDOW,
                segment_id="seg_k_east",
                reference_vertex_id="v6",
                distance_from_ref_m=0.5,
                width_m=1.0,
                expected_revision=4,
            )
        )

    # Preview/apply binding: cannot apply a different operation under another preview_id
    op_a = UpdateRoomOperation(room_id="room_kuchnia", name="Kuchnia A", expected_revision=4)
    op_b = UpdateRoomOperation(room_id="room_kuchnia", name="Kuchnia B", expected_revision=4)
    prev_a = session.preview(op_a)
    with pytest.raises(EditBlockedError):
        session.apply(op_b, preview_id=prev_a.preview_id)
    assert session.current_revision == 4

    # Assigning status=APPROVED inside update_* without set_verification_status must be blocked
    with pytest.raises(EditBlockedError):
        session.apply(
            UpdateWallOperation(
                wall_id="wall_ext_south_salon",
                status=VerificationStatus.APPROVED,
                expected_revision=4,
            )
        )

