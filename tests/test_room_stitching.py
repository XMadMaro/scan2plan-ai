"""Unit tests for v1.2 SE(2) multi-room stitching (TASK 012A)."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from scan2plan.geometry import calculate_apartment_metrics
from scan2plan.mobile_capture_models import (
    CapturedRoomInput,
    MobileCaptureBundle,
    RoomStitchLink,
)
from scan2plan.models import MeasurementSource, Point2D, VerificationStatus
from scan2plan.room_stitching import stitch_capture_bundle
from scan2plan.triangulation import DiagonalMeasurement


def test_stitch_two_rectangles_with_wall_thickness_and_missing_height() -> None:
    bundle = MobileCaptureBundle(
        project_id="V12-TWO",
        apartment_name="Mieszkanie 2-pokojowe",
        rooms=(
            CapturedRoomInput(
                room_id="salon",
                room_name="Salon",
                mode="rectangle",
                width_m=4.0,
                length_m=3.0,
                height_m=2.7,
            ),
            CapturedRoomInput(
                room_id="kuchnia",
                room_name="Kuchnia",
                mode="rectangle",
                width_m=3.0,
                length_m=3.0,
                height_m=None,
            ),
        ),
        stitch_links=(
            # Salon segment 1: (4,0)->(4,3); Kuchnia segment 3: (0,3)->(0,0).
            RoomStitchLink(
                link_id="l1",
                from_room_id="salon",
                from_segment_index=1,
                to_room_id="kuchnia",
                to_segment_index=3,
                wall_thickness_m=0.2,
            ),
        ),
    )
    apt, diag, report = stitch_capture_bundle(bundle)
    assert report.is_valid
    metrics = calculate_apartment_metrics(apt)
    # 12.0 + 9.0 = 21.0 m2 exact; total volume MUST stay None because kuchnia has height_m=None.
    assert metrics.total_geometric_floor_area_m2 == pytest.approx(21.0, abs=1e-9)
    assert metrics.total_volume_m3 is None
    assert diag.disconnected_room_ids == ()
    assert diag.rooms[1].translation_m.x == pytest.approx(4.2, abs=1e-9)
    # No invented wall thickness on outer segments.
    assert all(seg.thickness_m is None for seg in apt.boundary_segments)


def test_stitch_missing_wall_thickness_warns_and_arcore_stays_unverified() -> None:
    bundle = MobileCaptureBundle(
        project_id="V12-ARCORE",
        rooms=(
            CapturedRoomInput(
                room_id="r1",
                room_name="Pokój 1",
                mode="arcore_corners",
                corners_m=(
                    Point2D(x=0.0, y=0.0),
                    Point2D(x=4.0, y=0.0),
                    Point2D(x=3.5, y=3.0),
                    Point2D(x=0.0, y=2.8),
                ),
                source=MeasurementSource.LASER_MEASUREMENT,  # must be forced to ARCORE!
            ),
            CapturedRoomInput(
                room_id="r2",
                room_name="Pokój 2",
                mode="triangulation",
                side_lengths_m=(3.0, 4.0, 3.0, 4.0),
                diagonals=(
                    DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=5.0),
                    DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=5.0),
                ),
            ),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="lnk",
                from_room_id="r1",
                from_segment_index=1,
                to_room_id="r2",
                to_segment_index=3,
                wall_thickness_m=None,
            ),
        ),
    )
    apt, diag, report = stitch_capture_bundle(bundle)
    assert report.is_valid  # Slanted ARCore edge is not flagged by current axis-aligned collision tolerance.
    assert diag.rooms[0].source == MeasurementSource.ARCORE
    assert diag.rooms[0].status == VerificationStatus.UNVERIFIED
    assert diag.rooms[1].status == VerificationStatus.CROSS_CHECKED
    assert any("MISSING_WALL_THICKNESS_GAP_ZERO" in w for w in diag.warnings_pl)
    assert any("ARCore" in w for w in diag.warnings_pl)
    assert len(apt.rooms) == 2

    # Two axis-aligned rectangles flush (wall_thickness_m=None -> gap=0.0m) MUST be blocked
    # by validation (SHARED_INNER_BOUNDARY_COLLISION), proving no thickness is ever invented.
    flush_rects = MobileCaptureBundle(
        project_id="V12-FLUSH",
        rooms=(
            CapturedRoomInput(room_id="salon", room_name="Salon", mode="rectangle", width_m=4.5, length_m=3.0),
            CapturedRoomInput(room_id="kuchnia", room_name="Kuchnia", mode="rectangle", width_m=3.0, length_m=3.0),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="l1",
                from_room_id="salon",
                from_segment_index=1,
                to_room_id="kuchnia",
                to_segment_index=3,
                wall_thickness_m=None,
            ),
        ),
    )
    _f_apt, f_diag, f_report = stitch_capture_bundle(flush_rects)
    assert any("MISSING_WALL_THICKNESS_GAP_ZERO" in w for w in f_diag.warnings_pl)
    assert not f_report.is_valid
    assert any(i.code == "SHARED_INNER_BOUNDARY_COLLISION" for i in f_report.issues)


def test_stitch_loop_closure_reports_exact_error_without_auto_repair() -> None:
    # Two rectangles in a loop where the second link disagrees by 50 mm.
    bundle = MobileCaptureBundle(
        project_id="V12-LOOP",
        rooms=(
            CapturedRoomInput(room_id="a", room_name="A", mode="rectangle", width_m=4.0, length_m=3.0),
            CapturedRoomInput(room_id="b", room_name="B", mode="rectangle", width_m=3.0, length_m=3.0),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="l1",
                from_room_id="a",
                from_segment_index=1,
                to_room_id="b",
                to_segment_index=3,
                wall_thickness_m=0.20,
            ),
            RoomStitchLink(
                link_id="l2",
                from_room_id="a",
                from_segment_index=1,
                to_room_id="b",
                to_segment_index=3,
                wall_thickness_m=0.25,
            ),
        ),
    )
    _apt, diag, report = stitch_capture_bundle(bundle)
    assert report.is_valid
    assert len(diag.loop_closures) == 1
    assert diag.loop_closures[0].position_error_mm == pytest.approx(50.0, abs=1e-6)
    assert diag.loop_closures[0].angle_error_deg == pytest.approx(0.0, abs=1e-6)


def test_stitch_disconnected_room_and_invalid_paths() -> None:
    bundle = MobileCaptureBundle(
        project_id="V12-DISC",
        rooms=(
            CapturedRoomInput(room_id="r1", room_name="R1", mode="rectangle", width_m=4.0, length_m=3.0),
            CapturedRoomInput(room_id="r2", room_name="R2", mode="rectangle", width_m=2.0, length_m=2.0),
        ),
    )
    apt, diag, report = stitch_capture_bundle(bundle)
    assert report.is_valid
    assert diag.disconnected_room_ids == ("r2",)
    assert any("DISCONNECTED_ROOM" in w for w in diag.warnings_pl)
    assert math.isclose(calculate_apartment_metrics(apt).total_geometric_floor_area_m2, 16.0)

    with pytest.raises(ValidationError):
        MobileCaptureBundle(
            project_id="BAD",
            rooms=(CapturedRoomInput(room_id="r1", room_name="R1", mode="rectangle", width_m=2.0, length_m=2.0),),
            photos=({"archive_path": "../escape.jpg", "sha256": "a" * 64},),  # type: ignore[arg-type]
        )


def test_stitch_reverse_traversal_offset_and_unequal_edges_exact() -> None:
    # Link direction goes B->A while room A is the BFS root, forcing reverse traversal
    # with non-zero offset AND unequal segment lengths (A edge=4.0m, B edge=2.0m).
    bundle_fwd = MobileCaptureBundle(
        project_id="V12-FWD",
        rooms=(
            CapturedRoomInput(room_id="a", room_name="A", mode="rectangle", width_m=4.0, length_m=3.0),
            CapturedRoomInput(room_id="b", room_name="B", mode="rectangle", width_m=2.0, length_m=2.0),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="ab",
                from_room_id="a",
                from_segment_index=0,  # (0,0)->(4,0), length 4.0
                to_room_id="b",
                to_segment_index=2,  # (2,2)->(0,2), length 2.0
                offset_along_m=0.5,
                wall_thickness_m=0.2,
            ),
        ),
    )
    bundle_rev = MobileCaptureBundle(
        project_id="V12-REV",
        rooms=(
            CapturedRoomInput(room_id="b", room_name="B", mode="rectangle", width_m=2.0, length_m=2.0),
            CapturedRoomInput(room_id="a", room_name="A", mode="rectangle", width_m=4.0, length_m=3.0),
        ),
        stitch_links=bundle_fwd.stitch_links,
    )
    apt_f, _df, rep_f = stitch_capture_bundle(bundle_fwd)
    apt_r, _dr, rep_r = stitch_capture_bundle(bundle_rev)
    assert rep_f.is_valid and rep_r.is_valid
    # Check relative vector between a_v1 and b_v3 is identical (up to rigid transform; here angle=0 so exact).
    vf = {v.id: v for v in apt_f.vertices}
    vr = {v.id: v for v in apt_r.vertices}
    dfx = vf["b_v3"].x - vf["a_v1"].x
    dfy = vf["b_v3"].y - vf["a_v1"].y
    drx = vr["b_v3"].x - vr["a_v1"].x
    dry = vr["b_v3"].y - vr["a_v1"].y
    assert drx == pytest.approx(dfx, abs=1e-9)
    assert dry == pytest.approx(dfy, abs=1e-9)
    assert dfx == pytest.approx(3.5, abs=1e-9)
    assert dfy == pytest.approx(-0.2, abs=1e-9)


def test_stitch_cw_arcore_with_ccw_rectangle_no_overlap() -> None:
    cw_room = CapturedRoomInput(
        room_id="r1",
        room_name="AR CW",
        mode="arcore_corners",
        # Clockwise winding!
        corners_m=(
            Point2D(x=0.0, y=0.0),
            Point2D(x=0.0, y=3.0),
            Point2D(x=4.0, y=3.0),
            Point2D(x=4.0, y=0.0),
        ),
    )
    ccw_room = CapturedRoomInput(
        room_id="r2",
        room_name="Rect CCW",
        mode="rectangle",
        width_m=3.0,
        length_m=3.0,
    )
    link = RoomStitchLink(
        link_id="cw_ccw",
        from_room_id="r1",
        from_segment_index=2,  # (4,3)->(4,0), outward normal +x
        to_room_id="r2",
        to_segment_index=3,  # (0,3)->(0,0), outward normal -x
        wall_thickness_m=0.2,
    )
    for ordered_rooms in ((cw_room, ccw_room), (ccw_room, cw_room)):
        apt, _diag, report = stitch_capture_bundle(
            MobileCaptureBundle(project_id="CW-CCW", rooms=ordered_rooms, stitch_links=(link,))
        )
        assert report.is_valid, [i.message for i in report.issues]
        assert not any(i.code == "ROOM_OVERLAP" for i in report.issues)
        metrics = calculate_apartment_metrics(apt)
        assert metrics.total_geometric_floor_area_m2 == pytest.approx(21.0, abs=1e-9)


def test_capture_models_reject_nested_nan_inf_bool_and_warn_diagonal_exceeded() -> None:
    with pytest.raises(ValidationError):
        CapturedRoomInput(
            room_id="nan_r",
            room_name="NaN",
            mode="arcore_corners",
            corners_m=({"x": float("nan"), "y": 0.0}, {"x": 1.0, "y": 0.0}, {"x": 0.0, "y": 1.0}),  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        CapturedRoomInput(
            room_id="bool_r",
            room_name="Bool",
            mode="arcore_corners",
            corners_m=({"x": True, "y": 0.0}, {"x": 1.0, "y": 0.0}, {"x": 0.0, "y": 1.0}),  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        CapturedRoomInput(
            room_id="tri_bool",
            room_name="TriBool",
            mode="triangulation",
            side_lengths_m=(3.0, 4.0, 3.0, 4.0),
            diagonals=({"from_vertex_index": False, "to_vertex_index": 2, "length_m": 5.0},),  # type: ignore[arg-type]
            triangle_orientations=(True, 1),  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        MobileCaptureBundle(
            project_id="BAD-CTRL",
            rooms=(CapturedRoomInput(room_id="r1", room_name="R1", mode="rectangle", width_m=2.0, length_m=2.0),),
            control_measurements=(
                {
                    "id": "c1",
                    "point_a": {"u": float("nan"), "v": 0.0},
                    "point_b": {"u": 1.0, "v": 0.0},
                    "expected_distance_m": float("inf"),
                },
            ),  # type: ignore[arg-type]
        )

    # Diagonal discrepancy exceeding tolerance emits explicit Polish warning + UNVERIFIED.
    bundle_bad_diag = MobileCaptureBundle(
        project_id="DIAG-WARN",
        rooms=(
            CapturedRoomInput(
                room_id="r1",
                room_name="R1",
                mode="triangulation",
                side_lengths_m=(3.0, 4.0, 3.0, 4.0),
                diagonals=(
                    DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=5.0),
                    DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=5.2),
                ),
                check_tolerance_m=0.01,
            ),
        ),
    )
    _apt, diag, _rep = stitch_capture_bundle(bundle_bad_diag)
    assert diag.rooms[0].status == VerificationStatus.UNVERIFIED
    assert any("przekracza tolerancję" in w for w in diag.warnings_pl)


def test_stitch_materializes_mobile_openings_on_ccw_and_cw_rooms() -> None:
    from scan2plan.mobile_capture_models import CapturedOpeningInput
    from scan2plan.models import OpeningType

    bundle = MobileCaptureBundle(
        project_id="V12-OPENINGS",
        rooms=(
            CapturedRoomInput(
                room_id="salon",
                room_name="Salon",
                mode="rectangle",
                width_m=4.0,
                length_m=3.0,
                height_m=2.7,
                openings=(
                    CapturedOpeningInput(
                        opening_id="d1",
                        opening_type=OpeningType.DOOR,
                        segment_index=0,
                        distance_from_start_m=0.8,
                        width_m=0.9,
                        height_m=2.05,
                    ),
                    CapturedOpeningInput(
                        opening_id="w1",
                        opening_type=OpeningType.WINDOW,
                        segment_index=2,
                        distance_from_start_m=1.0,
                        width_m=1.5,
                        height_m=None,
                        sill_height_m=0.85,
                    ),
                ),
            ),
        ),
    )
    apt, _diag, report = stitch_capture_bundle(bundle)
    assert report.is_valid, [i.message for i in report.issues]
    assert len(apt.openings) == 2
    assert apt.openings[0].id == "salon_d1"
    assert apt.openings[0].segment_id == "salon_s1"
    assert apt.openings[0].opening_type == OpeningType.DOOR
    assert apt.openings[1].id == "salon_w1"
    assert apt.openings[1].height_m is None
    assert apt.openings[1].sill_height_m == pytest.approx(0.85, abs=1e-9)
