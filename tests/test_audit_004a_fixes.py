"""TDD RED -> GREEN regression tests for all 12 findings from the TASK 004A QA audit (C-1, H-1..4, M-1..4, L-1..3)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.edit_history import EditSession
from scan2plan.edit_operations import (
    AddOpeningOperation,
    ApprovedElementProtectedError,
    DeleteOpeningOperation,
    EditBlockedError,
    MoveCoupledWallEndOperation,
    MoveVertexOperation,
    ResizeSegmentOperation,
    SetVerificationStatusOperation,
    StaleRevisionError,
    TranslateWallRigidOperation,
    UpdateOpeningOperation,
    UpdateRoomOperation,
    UpdateWallOperation,
    parse_edit_operation,
)
from scan2plan.editor import apply_operation, preview_operation
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    OpeningType,
    Point2D,
    PointUV,
    Room,
    StructuralType,
    UnderlayCalibration,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.scene import ScenePoint, build_scene
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_multi() -> Apartment:
    apt, rep = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apt is not None and rep.is_valid
    return apt


def _make_t_junction_apartment() -> Apartment:
    """3-room T-junction with vertical wall w_vert (0.15 m) meeting horizontal wall w_horiz (thickness_m=None)."""
    return Apartment(
        schema_version="1.1",
        project_id="T-JUNC-01",
        name="Węzeł T",
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=(
            # r1: [0..4] x [0..3.2]
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=4.0, y=0.0),
            Vertex(id="v3", x=4.0, y=3.2),
            Vertex(id="v4", x=0.0, y=3.2),
            # r2: [4.15..7.15] x [0..3.2]
            Vertex(id="v5", x=4.15, y=0.0),
            Vertex(id="v6", x=7.15, y=0.0),
            Vertex(id="v7", x=7.15, y=3.2),
            Vertex(id="v8", x=4.15, y=3.2),
            # r3: [0..4] x [3.35..6.0]
            Vertex(id="v9", x=0.0, y=3.35),
            Vertex(id="v10", x=4.0, y=3.35),
            Vertex(id="v11", x=4.0, y=6.0),
            Vertex(id="v12", x=0.0, y=6.0),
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
            BoundarySegment(id="t1", start_vertex_id="v9", end_vertex_id="v10"),
            BoundarySegment(id="t2", start_vertex_id="v10", end_vertex_id="v11"),
            BoundarySegment(id="t3", start_vertex_id="v11", end_vertex_id="v12"),
            BoundarySegment(id="t4", start_vertex_id="v12", end_vertex_id="v9"),
        ),
        rooms=(
            Room(id="r1", name="Salon", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="Kuchnia", vertex_ids=("v5", "v6", "v7", "v8")),
            Room(id="r3", name="Sypialnia", vertex_ids=("v9", "v10", "v11", "v12")),
        ),
        walls=(
            Wall(id="w_vert", face_segment_ids=("s2", "k4"), thickness_m=0.15),
            Wall(id="w_horiz", face_segment_ids=("s3", "t1"), thickness_m=None),
        ),
    )


def test_c1_indirect_approved_protection_on_opposite_face_through_wall_opening() -> None:
    """C-1: Shifting a vertex on seg_s_east moves door_salon_kuchnia's cutout on APPROVED seg_k_west."""
    multi = _load_multi()
    sess = EditSession(multi)
    sess.apply(
        SetVerificationStatusOperation(
            target_kind="segment",
            target_id="seg_k_west",
            new_status=VerificationStatus.APPROVED,
            expected_revision=0,
        )
    )

    op_move = MoveVertexOperation(vertex_id="v2", new_x=4.0, new_y=-0.5, expected_revision=1)
    prev_m = sess.preview(op_move)
    assert prev_m.can_apply is False
    assert any(
        v.element_kind == "segment" and v.element_id == "seg_k_west" and v.indirect
        for v in prev_m.approved_violations
    )
    with pytest.raises(ApprovedElementProtectedError):
        sess.apply(op_move)

    op_resize = ResizeSegmentOperation(
        segment_id="seg_s_east",
        anchor_vertex_id="v3",
        new_length_m=3.6,
        expected_revision=1,
    )
    prev_r = sess.preview(op_resize)
    assert prev_r.can_apply is False
    assert any(
        v.element_kind == "segment" and v.element_id == "seg_k_west" and v.indirect
        for v in prev_r.approved_violations
    )
    with pytest.raises(ApprovedElementProtectedError):
        sess.apply(op_resize)


def test_h1_move_coupled_wall_end_blocks_t_junction_other_wall_distortion() -> None:
    """H-1: MoveCoupledWallEnd must not silently taper an adjacent 2-face wall in a T-junction."""
    apt_t = _make_t_junction_apartment()
    op = MoveCoupledWallEndOperation(
        wall_id="w_vert",
        primary_segment_id="s2",
        anchor_vertex_id="v2",
        new_length_m=2.7,
        expected_revision=0,
    )
    prev = preview_operation(apt_t, op, base_revision=0)
    assert prev.can_apply is False
    assert any(
        c.code == "COUPLED_OTHER_WALL_DISTORTION" and c.affected_element_id == "w_horiz"
        for c in prev.conflicts
    )
    with pytest.raises(EditBlockedError):
        apply_operation(apt_t, op, base_revision=0)


def test_h2_indirectly_recalculated_segments_and_walls_downgrade_measured_status() -> None:
    """H-2: Segments/walls altered by geometric ops without explicit status downgrade from MEASURED."""
    multi = _load_multi()

    # MoveVertex: adjacent segments & walls become UNVERIFIED, source preserved
    res_mv = apply_operation(
        multi,
        MoveVertexOperation(vertex_id="v2", new_x=4.0, new_y=-0.3, expected_revision=0),
        base_revision=0,
    )
    s_map = {s.id: s for s in res_mv.apartment.boundary_segments}
    w_map = {w.id: w for w in res_mv.apartment.walls}
    assert s_map["seg_s_south"].status == VerificationStatus.UNVERIFIED
    assert s_map["seg_s_east"].status == VerificationStatus.UNVERIFIED
    assert w_map["wall_ext_south_salon"].status == VerificationStatus.UNVERIFIED
    assert w_map["wall_shared_001"].status == VerificationStatus.UNVERIFIED
    # Unrelated segment stays MEASURED
    assert s_map["seg_k_east"].status == VerificationStatus.MEASURED

    # TranslateWallRigid (status=None): adjacent stretched/shrunk segments & wall downgrade
    res_tr = apply_operation(
        multi,
        TranslateWallRigidOperation(wall_id="wall_shared_001", dx_m=0.25, dy_m=0.0, expected_revision=0),
        base_revision=0,
    )
    st_map = {s.id: s for s in res_tr.apartment.boundary_segments}
    wt_map = {w.id: w for w in res_tr.apartment.walls}
    assert st_map["seg_s_south"].status == VerificationStatus.UNVERIFIED
    assert st_map["seg_k_south"].status == VerificationStatus.UNVERIFIED
    assert wt_map["wall_shared_001"].status == VerificationStatus.UNVERIFIED

    # ResizeSegment (status=None): resized segment AND adjacent recalculated segment downgrade
    res_rs = apply_operation(
        multi,
        ResizeSegmentOperation(
            segment_id="seg_s_south", anchor_vertex_id="v2", new_length_m=4.5, expected_revision=0
        ),
        base_revision=0,
    )
    sr_map = {s.id: s for s in res_rs.apartment.boundary_segments}
    assert sr_map["seg_s_south"].status == VerificationStatus.UNVERIFIED
    assert sr_map["seg_s_west"].status == VerificationStatus.UNVERIFIED


def test_h3_allowed_root_and_underlay_base_dir_enforced_across_all_session_methods() -> None:
    """H-3: preview/apply/undo/redo must enforce allowed_root and preserve underlay_base_dir for DXF."""
    dxf_demo = EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.dxf"
    if not dxf_demo.is_file():
        pytest.skip("Brak archival_kamienica_demo.dxf")

    multi = _load_multi()
    cal = UnderlayCalibration(
        coordinate_space=UnderlayCoordinateSpace.DXF_UNITS,
        reference_point_a=PointUV(u=0.0, v=0.0),
        reference_point_b=PointUV(u=1000.0, v=0.0),
        known_distance_m=1.0,
        meters_per_unit=0.001,
        origin_underlay=PointUV(u=0.0, v=0.0),
        y_axis_inverted=False,
    )
    und_outside = UnderlayReference(
        id="und_dxf",
        source_path=str(dxf_demo),
        source_format=UnderlayFormat.DXF,
        source_sha256="a" * 64,
        coordinate_space=UnderlayCoordinateSpace.DXF_UNITS,
        width_units=7500.0,
        height_units=3000.0,
        dxf_units_code=4,
        dxf_declared_units="mm",
        calibration=cal,
    )
    apt_dxf = multi.model_copy(update={"schema_version": "1.2", "underlay": und_outside})

    # Jail to tests/ -> DXF outside tests/ must NOT load in get_scene, preview, apply, undo, redo!
    jail = Path(__file__).resolve().parent
    sess_jailed = EditSession(apt_dxf, allowed_root=jail)
    op = UpdateRoomOperation(room_id="room_salon", name="Salon Jailed", expected_revision=0)
    assert len(sess_jailed.get_scene().underlay.dxf_segments_svg) == 0
    assert len(sess_jailed.preview(op).proposed_scene.underlay.dxf_segments_svg) == 0
    assert len(sess_jailed.apply(op).scene.underlay.dxf_segments_svg) == 0
    assert len(sess_jailed.undo().scene.underlay.dxf_segments_svg) == 0
    assert len(sess_jailed.redo().scene.underlay.dxf_segments_svg) == 0

    # Relative path with underlay_base_dir -> DXF segments preserved across preview/apply/undo/redo
    und_rel = und_outside.model_copy(update={"source_path": "archival_kamienica_demo.dxf"})
    apt_rel = multi.model_copy(update={"schema_version": "1.2", "underlay": und_rel})
    base_dir = EXAMPLES_DIR / "underlay_demo"
    sess_rel = EditSession(apt_rel, underlay_base_dir=base_dir, allowed_root=base_dir)
    assert len(sess_rel.get_scene().underlay.dxf_segments_svg) > 0
    assert len(sess_rel.preview(op).proposed_scene.underlay.dxf_segments_svg) > 0
    assert len(sess_rel.apply(op).scene.underlay.dxf_segments_svg) > 0
    assert len(sess_rel.undo().scene.underlay.dxf_segments_svg) > 0
    assert len(sess_rel.redo().scene.underlay.dxf_segments_svg) > 0


def test_h4_build_scene_allow_invalid_survives_nan_wall_thickness_and_axes() -> None:
    """H-4: build_scene(allow_invalid=True) must not crash when Wall has NaN thickness or axis."""
    multi = _load_multi()
    bad_walls_1 = tuple(
        w.model_copy(update={"thickness_m": math.nan}) if w.id == "wall_ext_south_salon" else w
        for w in multi.walls
    )
    scene_1 = build_scene(multi.model_copy(update={"walls": bad_walls_1}), allow_invalid=True)
    assert scene_1.validation.is_valid is False
    assert scene_1.metrics is None

    bad_walls_2 = tuple(
        w.model_copy(
            update={
                "thickness_m": None,
                "axis_start": Point2D(x=math.nan, y=0.0),
                "axis_end": Point2D(x=math.inf, y=0.0),
            }
        )
        if w.id == "wall_ext_south_salon"
        else w
        for w in multi.walls
    )
    scene_2 = build_scene(multi.model_copy(update={"walls": bad_walls_2}), allow_invalid=True)
    assert scene_2.validation.is_valid is False
    assert scene_2.metrics is None


def test_m1_m2_m3_m4_medium_findings_closed() -> None:
    """M-1 stale op.expected_revision, M-2 bool rejection & revision>=0, M-3 safety warnings, M-4 None height."""
    multi = _load_multi()

    # M-1: stale operation.expected_revision MUST NOT be overridden by matching expected_revision kwarg
    stale_op = UpdateRoomOperation(room_id="room_salon", name="StaleTest", expected_revision=0)
    prev_stale = preview_operation(multi, stale_op, base_revision=5, expected_revision=5)
    assert prev_stale.stale_revision is True
    assert prev_stale.can_apply is False
    with pytest.raises(StaleRevisionError):
        apply_operation(multi, stale_op, base_revision=5, expected_revision=5)

    # M-2: reject bool in numeric & revision fields, reject negative revision in build_scene/SceneDTO
    with pytest.raises(ValidationError):
        parse_edit_operation('{"operation":"move_vertex","vertex_id":"v1","new_x":true,"new_y":0.0}')
    with pytest.raises(ValidationError):
        parse_edit_operation(
            '{"operation":"move_vertex","vertex_id":"v1","new_x":1.0,"new_y":0.0,"expected_revision":true}'
        )
    with pytest.raises(ValidationError):
        ScenePoint(x=True, y=0.0)
    with pytest.raises(ValidationError):
        build_scene(multi, revision=-5)

    # M-3: safety_warnings emitted for LOAD_BEARING wall across Add/Update/DeleteOpening & ResizeSegment
    lb_walls = tuple(
        w.model_copy(update={"structural_type": StructuralType.LOAD_BEARING})
        if w.id == "wall_shared_001"
        else w
        for w in multi.walls
    )
    part_segs = tuple(
        s.model_copy(update={"structural_type": StructuralType.PARTITION})
        if s.id == "seg_s_east"
        else s
        for s in multi.boundary_segments
    )
    apt_lb = multi.model_copy(update={"walls": lb_walls, "boundary_segments": part_segs})

    assert len(
        preview_operation(
            apt_lb,
            AddOpeningOperation(
                opening_id="op_lb",
                opening_type=OpeningType.PASSAGE,
                segment_id="seg_s_east",
                reference_vertex_id="v2",
                distance_from_ref_m=0.1,
                width_m=0.8,
                wall_id=None,
            ),
        ).safety_warnings
    ) >= 1
    assert len(
        preview_operation(
            apt_lb, UpdateOpeningOperation(opening_id="door_salon_kuchnia", width_m=1.1)
        ).safety_warnings
    ) >= 1
    assert len(
        preview_operation(
            apt_lb, DeleteOpeningOperation(opening_id="door_salon_kuchnia")
        ).safety_warnings
    ) >= 1
    assert len(
        preview_operation(
            apt_lb,
            ResizeSegmentOperation(segment_id="seg_s_east", anchor_vertex_id="v2", new_length_m=3.5),
        ).safety_warnings
    ) >= 1

    # M-4: height_m=None cannot be marked MEASURED or CROSS_CHECKED
    no_h_rooms = tuple(
        r.model_copy(update={"height_m": None, "height_source": None, "height_status": VerificationStatus.UNVERIFIED})
        if r.id == "room_salon"
        else r
        for r in multi.rooms
    )
    apt_noh = multi.model_copy(update={"rooms": no_h_rooms})
    with pytest.raises(EditBlockedError):
        apply_operation(
            apt_noh,
            UpdateRoomOperation(room_id="room_salon", height_status=VerificationStatus.MEASURED),
        )
    with pytest.raises(EditBlockedError):
        apply_operation(
            apt_noh,
            SetVerificationStatusOperation(
                target_kind="room_height",
                target_id="room_salon",
                new_status=VerificationStatus.CROSS_CHECKED,
            ),
        )


def test_l1_l2_l3_low_findings_closed() -> None:
    """L-1 1-face wall axis cleared on thickness edit, L-2 overlapping opening valid_after=False, L-3 tapered normal & sub-eps move."""
    multi = _load_multi()

    # L-1: 1-face wall explicit axis cleared on thickness change or clear_thickness
    walls_ax = tuple(
        w.model_copy(
            update={"axis_start": Point2D(x=0.0, y=-0.19), "axis_end": Point2D(x=4.0, y=-0.19)}
        )
        if w.id == "wall_ext_south_salon"
        else w
        for w in multi.walls
    )
    apt_ax = multi.model_copy(update={"walls": walls_ax})
    res_th = apply_operation(
        apt_ax,
        UpdateWallOperation(wall_id="wall_ext_south_salon", thickness_m=0.60, expected_revision=0),
        base_revision=0,
    )
    w_th = next(w for w in res_th.apartment.walls if w.id == "wall_ext_south_salon")
    assert w_th.axis_start is None and w_th.axis_end is None
    res_cl = apply_operation(
        apt_ax,
        UpdateWallOperation(wall_id="wall_ext_south_salon", clear_thickness=True, expected_revision=0),
        base_revision=0,
    )
    w_cl = next(w for w in res_cl.apartment.walls if w.id == "wall_ext_south_salon")
    assert w_cl.axis_start is None and w_cl.axis_end is None

    # L-2: newly added overlapping opening placed BEFORE existing opening must report valid_after=False
    prev_ov = preview_operation(
        multi,
        AddOpeningOperation(
            opening_id="door_overlap_before",
            opening_type=OpeningType.DOOR,
            segment_id="seg_s_south",
            reference_vertex_id="v1",
            distance_from_ref_m=0.5,
            width_m=0.6,
        ),
    )
    assert prev_ov.can_apply is False
    imp = next(oi for oi in prev_ov.opening_impacts if oi.opening_id == "door_overlap_before")
    assert imp.valid_after is False

    # L-3A: normal_offset_m on non-parallel (tapered) 2-face wall refused as ambiguous
    taper = Apartment(
        schema_version="1.1",
        project_id="TAPER-NORM",
        name="Klin",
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
            Room(id="r1", name="P1", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="P2", vertex_ids=("v5", "v6", "v7", "v8")),
        ),
        walls=(Wall(id="w_taper", face_segment_ids=("s2", "k4"), thickness_m=None),),
    )
    prev_tn = preview_operation(
        taper,
        TranslateWallRigidOperation(wall_id="w_taper", normal_offset_m=0.2, expected_revision=0),
    )
    assert prev_tn.can_apply is False
    assert any(c.code == "AMBIGUOUS_WALL_NORMAL" for c in prev_tn.conflicts)

    # L-3B: sub-epsilon vertex shift must NOT mutate v2.x silently below COORD_CHANGE_EPSILON
    sess_eps = EditSession(multi)
    sess_eps.apply(
        SetVerificationStatusOperation(
            target_kind="segment",
            target_id="seg_s_east",
            new_status=VerificationStatus.APPROVED,
            expected_revision=0,
        )
    )
    v2_orig = next(v for v in sess_eps.apartment.vertices if v.id == "v2")
    res_eps = sess_eps.apply(
        MoveVertexOperation(vertex_id="v2", new_x=v2_orig.x + 5e-13, new_y=v2_orig.y, expected_revision=1)
    )
    v2_after = next(v for v in res_eps.apartment.vertices if v.id == "v2")
    assert v2_after.x == v2_orig.x and v2_after.y == v2_orig.y
