"""v0.7.1 Batch 1 hardening regression tests (RED -> GREEN).

Covers:
1. CRITICAL: VerificationStatus.REJECTED and missing source checks in validation.py.
2. HIGH: Calibration provenance laundering (AI_ESTIMATION / REJECTED -> CROSS_CHECKED) & APPROVED without checks.
3. HIGH: Triangulation n > 10 silent convexity, height_status cross_checked without check, n=3 computed coords measured.
4. HIGH: Wall vs BoundarySegment contradictions & unattached opening connects_room_ids.
5. HIGH: diff_engine _opening_on_retained_wall false BRICKED_UP / PIERCED on shortened wall lacking polygon.
6. HIGH: editor UpdateWallOperation bypassing APPROVED face_segment_ids.
7. MEDIUM: diff_engine build_diff_scene DEMOLITION axis fallback for thickness_m=None walls.
8. HIGH/LOW: PhotoAttachment.caption control-char alignment with PhotoIndexRecord + bbox OverflowError & GeoJSON pre-check.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.calibration import calibrate_from_points
from scan2plan.diff_engine import (
    DiffViewMode,
    OpeningChangeKind,
    build_diff_scene,
    compare_apartments,
)
from scan2plan.documentation import PhotoAttachment
from scan2plan.edit_operations import UpdateWallOperation
from scan2plan.editor import apply_operation
from scan2plan.models import (
    Apartment,
    BoundarySegment,
    ControlMeasurement,
    MeasurementSource,
    Opening,
    OpeningType,
    PointUV,
    Room,
    StructuralType,
    UnderlayCoordinateSpace,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.property_models import PhotoIndexRecord, SiteContextRecord
from scan2plan.triangulation import (
    DiagonalMeasurement,
    RoomMeasurementInput,
    build_apartment_from_measurements,
    reconstruct_polygon_from_measurements,
)
from scan2plan.validation import validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _base_multi() -> Apartment:
    return Apartment.model_validate_json((EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8"))


def test_rejected_status_and_missing_source_block_validation(tmp_path: Path) -> None:
    from scan2plan.diff_engine import DiffBlockedError
    from scan2plan.documentation import build_documentation_context
    from scan2plan.dxf_export import ExportBlockedError, export_dxf
    from scan2plan.pdf_export import export_pdf
    from scan2plan.svg_export import export_svg

    base = _base_multi()
    rejected_verts = (
        base.vertices[0].model_copy(update={"status": VerificationStatus.REJECTED}),
        *base.vertices[1:],
    )
    rejected_segs = (
        base.boundary_segments[0].model_copy(update={"source": None, "status": VerificationStatus.REJECTED}),
        *base.boundary_segments[1:],
    )
    rejected_walls = (
        base.walls[0].model_copy(update={"status": VerificationStatus.REJECTED}),
        *base.walls[1:],
    )
    rejected_ops = (
        base.openings[0].model_copy(update={"status": VerificationStatus.REJECTED}),
        *base.openings[1:],
    )
    rejected_rooms = (
        base.rooms[0].model_copy(update={"height_source": None, "height_status": VerificationStatus.REJECTED}),
        *base.rooms[1:],
    )
    bad = base.model_copy(
        update={
            "vertices": rejected_verts,
            "boundary_segments": rejected_segs,
            "walls": rejected_walls,
            "openings": rejected_ops,
            "rooms": rejected_rooms,
        }
    )
    report = validate_apartment(bad)
    assert not report.is_valid
    error_codes = {i.code for i in report.issues if i.severity.value == "ERROR"}
    warn_codes = {i.code for i in report.issues if i.severity.value == "WARNING"}
    assert "MISSING_MEASUREMENT_SOURCE" in error_codes
    assert "REJECTED_ELEMENT" in warn_codes
    assert "REJECTED_ELEMENT" not in error_codes

    # A model with ONLY a REJECTED element stays editable (WARNING) but MUST hard-block exports and diffs.
    only_rejected = base.model_copy(
        update={
            "walls": (
                base.walls[0].model_copy(update={"status": VerificationStatus.REJECTED}),
                *base.walls[1:],
            )
        }
    )
    rep_rej = validate_apartment(only_rejected)
    assert rep_rej.is_valid is True
    assert any(i.code == "REJECTED_ELEMENT" and i.severity.value == "WARNING" for i in rep_rej.issues)

    with pytest.raises(ExportBlockedError):
        export_dxf(only_rejected, tmp_path / "rej.dxf")
    with pytest.raises(ExportBlockedError):
        export_pdf(only_rejected, tmp_path / "rej.pdf")
    with pytest.raises(ExportBlockedError):
        export_svg(only_rejected, tmp_path / "rej.svg")
    with pytest.raises(ExportBlockedError):
        build_documentation_context(only_rejected)
    with pytest.raises(DiffBlockedError):
        compare_apartments(base, only_rejected)
    with pytest.raises(DiffBlockedError):
        compare_apartments(only_rejected, base)


def test_calibration_cannot_launder_ai_or_rejected_and_approved_requires_checks() -> None:
    cal = calibrate_from_points(
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        point_a=PointUV(u=0.0, v=0.0),
        point_b=PointUV(u=100.0, v=0.0),
        known_distance_m=5.0,
        y_axis_inverted=True,
        known_distance_source=MeasurementSource.AI_ESTIMATION,
        known_distance_status=VerificationStatus.REJECTED,
        control_measurements=(
            ControlMeasurement(
                id="chk_1",
                point_a=PointUV(u=0.0, v=0.0),
                point_b=PointUV(u=0.0, v=100.0),
                expected_distance_m=5.0,
                source=MeasurementSource.AI_ESTIMATION,
                status=VerificationStatus.REJECTED,
            ),
        ),
    )
    assert cal.status != VerificationStatus.CROSS_CHECKED
    assert cal.control_checks[0].source == MeasurementSource.AI_ESTIMATION
    assert cal.control_checks[0].status == VerificationStatus.REJECTED

    # APPROVED calibration without control checks must fail validation.
    from scan2plan.models import UnderlayFormat, UnderlayReference

    unverified_approved = cal.model_copy(
        update={
            "known_distance_source": MeasurementSource.MANUAL_MEASUREMENT,
            "known_distance_status": VerificationStatus.MEASURED,
            "control_checks": (),
            "status": VerificationStatus.APPROVED,
        }
    )
    base = _base_multi()
    apt = base.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="ul_1",
                source_path="plan.png",
                source_format=UnderlayFormat.PNG,
                source_sha256="a" * 64,
                coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
                width_units=200.0,
                height_units=200.0,
                calibration=unverified_approved,
            ),
        }
    )
    report = validate_apartment(apt)
    assert not report.is_valid
    assert any(i.code == "INVALID_CALIBRATION_STATUS" for i in report.issues)


def test_triangulation_n11_convexity_height_status_and_n3_calculated_coords() -> None:
    import math

    # Regular 11-gon with radius 5.0 m and 1 check diagonal.
    n = 11
    r = 5.0
    pts = [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)]
    sides = [math.hypot(pts[(i + 1) % n][0] - pts[i][0], pts[(i + 1) % n][1] - pts[i][1]) for i in range(n)]
    diags = [
        DiagonalMeasurement(
            from_vertex_index=0,
            to_vertex_index=j,
            length_m=math.hypot(pts[j][0] - pts[0][0], pts[j][1] - pts[0][1]),
        )
        for j in range(2, n - 1)
    ]
    # Add one cross-check diagonal (vertex 1 to 3).
    diags.append(
        DiagonalMeasurement(
            from_vertex_index=1,
            to_vertex_index=3,
            length_m=math.hypot(pts[3][0] - pts[1][0], pts[3][1] - pts[1][1]),
        )
    )
    res = reconstruct_polygon_from_measurements(side_lengths_m=sides, diagonals=diags, check_tolerance_m=0.05)
    assert res.convexity_unverified is True

    # Triangle (n=3) computed coordinates must NOT be marked MEASURED, and height must NOT be CROSS_CHECKED without check.
    tri_input = RoomMeasurementInput(
        project_id="TRI-1",
        apartment_name="Trójkąt",
        room_id="r1",
        room_name="Pokój",
        side_lengths_m=[3.0, 4.0, 5.0],
        diagonals=[],
        height_m=2.7,
        source=MeasurementSource.LASER_MEASUREMENT,
        check_tolerance_m=0.02,
    )
    apt3, _ = build_apartment_from_measurements(tri_input)
    assert all(v.status != VerificationStatus.MEASURED for v in apt3.vertices)
    assert apt3.rooms[0].height_status != VerificationStatus.CROSS_CHECKED

    # Missing height -> UNKNOWN (not UNVERIFIED).
    tri_no_h = tri_input.model_copy(update={"height_m": None})
    apt_nh, _ = build_apartment_from_measurements(tri_no_h)
    assert apt_nh.rooms[0].height_status == VerificationStatus.UNKNOWN


def test_wall_segment_contradiction_and_unattached_connects_room_ids() -> None:
    base = _base_multi()
    w0 = base.walls[0]
    seg_id = w0.face_segment_ids[0]
    segs = tuple(
        s.model_copy(update={"structural_type": StructuralType.PARTITION, "thickness_m": 0.10})
        if s.id == seg_id
        else s
        for s in base.boundary_segments
    )
    walls = (
        w0.model_copy(update={"structural_type": StructuralType.LOAD_BEARING, "thickness_m": 0.50}),
        *base.walls[1:],
    )
    bad_wall = base.model_copy(update={"boundary_segments": segs, "walls": walls})
    rep_w = validate_apartment(bad_wall)
    assert not rep_w.is_valid
    assert any(i.code == "WALL_SEGMENT_CONTRADICTION" for i in rep_w.issues)

    # Opening on outer wall of room 1 claiming connects_room_ids=(room_1, room_2) when room_2 doesn't touch it.
    outer_op = next(o for o in base.openings if o.opening_type == OpeningType.WINDOW)
    bad_ops = tuple(
        o.model_copy(update={"connects_room_ids": (base.rooms[0].id, base.rooms[1].id)})
        if o.id == outer_op.id
        else o
        for o in base.openings
    )
    bad_conn = base.model_copy(update={"openings": bad_ops})
    rep_c = validate_apartment(bad_conn)
    assert not rep_c.is_valid
    assert any(i.code == "OPENING_ROOM_MISMATCH" for i in rep_c.issues)


def test_editor_update_wall_blocks_approved_face_segment() -> None:
    base = _base_multi()
    w0 = base.walls[0]
    face_id = w0.face_segment_ids[0]
    apt = base.model_copy(
        update={
            "walls": (
                w0.model_copy(update={"status": VerificationStatus.UNVERIFIED}),
                *base.walls[1:],
            ),
            "boundary_segments": tuple(
                s.model_copy(update={"status": VerificationStatus.APPROVED}) if s.id == face_id else s
                for s in base.boundary_segments
            ),
        }
    )
    from scan2plan.edit_operations import ApprovedElementProtectedError

    with pytest.raises(ApprovedElementProtectedError):
        apply_operation(
            apt,
            UpdateWallOperation(
                wall_id=w0.id,
                structural_type=StructuralType.LOAD_BEARING,
            ),
        )


def test_diff_shortened_wall_without_poly_and_demolition_axis_fallback() -> None:
    def _make_room(length_x: float, has_thickness: bool, with_door: bool) -> Apartment:
        verts = (
            Vertex(id="v1", x=0.0, y=0.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=length_x, y=0.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=length_x, y=3.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=0.0, y=3.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
        )
        t = 0.20 if has_thickness else None
        segs = (
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", thickness_m=t, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", thickness_m=None, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", thickness_m=None, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", thickness_m=None, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
        )
        walls = (
            Wall(id="w1", face_segment_ids=("s1",), thickness_m=t, structural_type=StructuralType.PARTITION, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
        )
        ops = (
            Opening(
                id="d1",
                opening_type=OpeningType.DOOR,
                segment_id="s1",
                wall_id="w1",
                reference_vertex_id="v1",
                distance_from_ref_m=3.8,
                width_m=0.9,
                height_m=2.0,
                source=MeasurementSource.MANUAL_MEASUREMENT,
                status=VerificationStatus.MEASURED,
            ),
        ) if with_door else ()
        return Apartment(
            schema_version="1.1",
            project_id="SHORT-1",
            name="Test",
            state="observed",
            vertices=verts,
            boundary_segments=segs,
            walls=walls,
            openings=ops,
            rooms=(Room(id="r1", name="Pokój", vertex_ids=("v1", "v2", "v3", "v4"), height_m=2.7, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),),
        )

    # Door is at x=[3.8, 4.7] on a 5.0 m wall with thickness 0.20; target shortens wall to 3.0 m with thickness=None!
    base = _make_room(5.0, has_thickness=True, with_door=True)
    tgt = _make_room(3.0, has_thickness=False, with_door=False)
    diff = compare_apartments(base, tgt)
    d1 = next(o for o in diff.openings if o.baseline_id == "d1")
    # Door was on the demolished portion [3.8, 4.7], NOT on retained [0, 3.0] -> must be REMOVED, not BRICKED_UP!
    assert d1.change_kind == OpeningChangeKind.REMOVED

    # In DEMOLITION view, wall w1 without target polygon must render baseline axis (end x=5.0), NOT target axis (end x=3.0).
    base_no_t = _make_room(5.0, has_thickness=False, with_door=False)
    tgt_no_t = _make_room(3.0, has_thickness=False, with_door=False)
    diff_nt = compare_apartments(base_no_t, tgt_no_t)
    scene_demo = build_diff_scene(diff_nt, base_no_t, tgt_no_t, view_mode=DiffViewMode.DEMOLITION)
    w1_demo = next(w for w in scene_demo.walls if w.element_id == "w1")
    assert w1_demo.axis_end_svg is not None
    # Transform maps x=5.0 -> margin + 500 px, x=3.0 -> margin + 300 px.
    expected_x5 = scene_demo.transform.margin_x_px + (5.0 - scene_demo.transform.min_x_m) * scene_demo.transform.scale_px_per_meter
    assert w1_demo.axis_end_svg.x == pytest.approx(expected_x5, abs=0.5)


def test_photo_caption_alignment_bbox_overflow_and_geojson_precheck() -> None:
    # PhotoAttachment accepted caption must always be accepted by PhotoIndexRecord!
    att = PhotoAttachment(
        photo_id="ph_1",
        relative_path="photos/a.jpg",
        filename="a.jpg",
        sha256="a" * 64,
        caption="Linia 1\r\nLinia 2\tz tabem",
    )
    idx = PhotoIndexRecord(
        photo_id=att.photo_id,
        linked_relative_path=att.relative_path,
        filename=att.filename,
        caption=att.caption,
        linked_element_kind=att.linked_element_kind,
        linked_element_id=att.linked_element_id,
        sha256=att.sha256,
    )
    assert idx.caption is not None

    # Huge int in bbox raises ValidationError (not OverflowError).
    with pytest.raises(ValidationError):
        SiteContextRecord(
            context_id="ctx_big",
            owner_kind="building",
            owner_id="b1",
            source_kind="local_import",
            bbox_epsg2180=(10**400, 0.0, 1.0, 1.0),
            attribution_pl="Offline",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )

    # Oversized GeoJSON (>2 MB) rejected BEFORE AfterValidator (string_too_long from Field(max_length=...)).
    with pytest.raises(ValidationError) as exc_info:
        SiteContextRecord(
            context_id="ctx_huge_geo",
            owner_kind="building",
            owner_id="b1",
            source_kind="local_import",
            geometry_geojson_json="x" * (2 * 1024 * 1024 + 1),
            attribution_pl="Offline",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )
    assert exc_info.value.errors()[0]["type"] == "string_too_long"

    # Non-string caption raises ValidationError (never AttributeError).
    with pytest.raises(ValidationError):
        PhotoIndexRecord(
            photo_id="ph_bad",
            linked_relative_path="photos/a.jpg",
            filename="a.jpg",
            caption=123,  # type: ignore[arg-type]
            linked_element_kind="general",
            sha256="a" * 64,
        )


def test_audit_batch1_followups_calibration_none_triangulation_ai_and_zero_overlap_wall() -> None:
    # 1. Calibration with known_distance_status=UNKNOWN must NOT become CROSS_CHECKED.
    cal_unk = calibrate_from_points(
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        point_a=PointUV(u=0.0, v=0.0),
        point_b=PointUV(u=100.0, v=0.0),
        known_distance_m=5.0,
        y_axis_inverted=True,
        known_distance_source=MeasurementSource.MANUAL_MEASUREMENT,
        known_distance_status=VerificationStatus.UNKNOWN,
        control_measurements=(
            ControlMeasurement(
                id="chk_ok",
                point_a=PointUV(u=0.0, v=0.0),
                point_b=PointUV(u=0.0, v=100.0),
                expected_distance_m=5.0,
                source=MeasurementSource.MANUAL_MEASUREMENT,
                status=VerificationStatus.MEASURED,
            ),
        ),
    )
    assert cal_unk.status != VerificationStatus.CROSS_CHECKED

    # 2. ControlCheckResult with source=None/status=None cannot pass APPROVED calibration validation.
    from scan2plan.models import UnderlayFormat, UnderlayReference

    base = _base_multi()
    cal_ok = calibrate_from_points(
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        point_a=PointUV(u=0.0, v=0.0),
        point_b=PointUV(u=100.0, v=0.0),
        known_distance_m=5.0,
        y_axis_inverted=True,
        known_distance_status=VerificationStatus.MEASURED,
        control_measurements=(
            ControlMeasurement(
                id="chk_ok",
                point_a=PointUV(u=0.0, v=0.0),
                point_b=PointUV(u=0.0, v=100.0),
                expected_distance_m=5.0,
                source=MeasurementSource.MANUAL_MEASUREMENT,
                status=VerificationStatus.MEASURED,
            ),
        ),
    )
    stripped_chk = cal_ok.control_checks[0].model_copy(update={"source": None, "status": None})
    apt_cal = base.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="ul_none",
                source_path="p.png",
                source_format=UnderlayFormat.PNG,
                source_sha256="a" * 64,
                coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
                width_units=200.0,
                height_units=200.0,
                calibration=cal_ok.model_copy(
                    update={"control_checks": (stripped_chk,), "status": VerificationStatus.APPROVED}
                ),
            ),
        }
    )
    assert not validate_apartment(apt_cal).is_valid

    # 3. seg.source=None + APPROVED on USER_STATEMENT vertex fails validation.
    bad_seg_apt = base.model_copy(
        update={
            "vertices": (
                base.vertices[0].model_copy(update={"source": MeasurementSource.USER_STATEMENT}),
                *base.vertices[1:],
            ),
            "boundary_segments": (
                base.boundary_segments[0].model_copy(update={"source": None, "status": VerificationStatus.APPROVED}),
                *base.boundary_segments[1:],
            ),
        }
    )
    assert any(i.code == "MISSING_MEASUREMENT_SOURCE" for i in validate_apartment(bad_seg_apt).issues)

    # 4. Triangulation with AI_ESTIMATION and passing diagonal must NOT become CROSS_CHECKED.
    ai_tri = RoomMeasurementInput(
        project_id="TRI-AI",
        apartment_name="AI",
        room_id="r1",
        room_name="Pokój",
        side_lengths_m=[4.0, 3.0, 4.0, 3.0],
        diagonals=[
            DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=5.0),
            DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=5.0),
        ],
        height_m=2.7,
        source=MeasurementSource.AI_ESTIMATION,
        check_tolerance_m=0.02,
    )
    apt_ai, _ = build_apartment_from_measurements(ai_tri)
    assert all(v.status != VerificationStatus.CROSS_CHECKED for v in apt_ai.vertices)

    # 5. Thick non-overlapping walls within tolerance_m must NOT report BRICKED_UP.
    def _thick_wall(x0: float, x1: float, with_door: bool) -> Apartment:
        verts = (
            Vertex(id="v1", x=x0, y=0.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=x1, y=0.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=x1, y=3.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=x0, y=3.0, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
        )
        segs = (
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", thickness_m=0.2, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", thickness_m=None, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", thickness_m=None, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", thickness_m=None, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),
        )
        ops = (
            Opening(
                id="d1",
                opening_type=OpeningType.DOOR,
                segment_id="s1",
                wall_id="w1",
                reference_vertex_id="v1",
                distance_from_ref_m=2.1,
                width_m=0.9,
                height_m=2.0,
                source=MeasurementSource.MANUAL_MEASUREMENT,
                status=VerificationStatus.MEASURED,
            ),
        ) if with_door else ()
        return Apartment(
            schema_version="1.1",
            project_id="GAP-1",
            name="Test",
            state="observed",
            vertices=verts,
            boundary_segments=segs,
            walls=(Wall(id="w1", face_segment_ids=("s1",), thickness_m=0.2, structural_type=StructuralType.PARTITION, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),),
            openings=ops,
            rooms=(Room(id="r1", name="Pokój", vertex_ids=("v1", "v2", "v3", "v4"), height_m=2.7, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),),
        )

    diff_gap = compare_apartments(_thick_wall(0.0, 3.0, True), _thick_wall(3.04, 6.04, False))
    d1_gap = next(o for o in diff_gap.openings if o.baseline_id == "d1")
    assert d1_gap.change_kind == OpeningChangeKind.REMOVED
