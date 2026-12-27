"""Unit and fixture tests for deterministic differential inventory engine (TASK 007A)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scan2plan.diff_engine import (
    ChangeKind,
    DiffBlockedError,
    DiffMode,
    DiffOptions,
    DiffViewMode,
    MatchMethod,
    OpeningChangeKind,
    StructuralWarningSeverity,
    build_diff_scene,
    compare_apartments,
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

EXAMPLES_DIR = Path(__file__).parent.parent / "examples"
FIXTURES_DIR = Path(__file__).parent / "fixtures" / "diff"


def _load_apartment(path: Path) -> Apartment:
    return Apartment.model_validate_json(path.read_text(encoding="utf-8"))


def _make_rect_apartment(
    *,
    project_id: str = "P1",
    state: ApartmentState = ApartmentState.OBSERVED,
    room_id: str = "r1",
    room_name: str = "Pokój",
    width: float = 4.0,
    depth: float = 3.0,
    height_m: float | None = 2.8,
    wall_thickness: float | None = 0.2,
    structural_type: StructuralType = StructuralType.PARTITION,
    dx: float = 0.0,
    dy: float = 0.0,
    id_prefix: str = "",
    include_door: bool = False,
    door_id: str = "d1",
    door_dist: float = 1.0,
    door_width: float = 0.9,
    door_height: float | None = 2.05,
    status: VerificationStatus = VerificationStatus.MEASURED,
    wall_status: VerificationStatus = VerificationStatus.MEASURED,
) -> Apartment:
    p = id_prefix
    verts = (
        Vertex(id=f"{p}v1", x=dx, y=dy, status=status),
        Vertex(id=f"{p}v2", x=dx + width, y=dy, status=status),
        Vertex(id=f"{p}v3", x=dx + width, y=dy + depth, status=status),
        Vertex(id=f"{p}v4", x=dx, y=dy + depth, status=status),
    )
    segs = (
        BoundarySegment(id=f"{p}s1", start_vertex_id=f"{p}v1", end_vertex_id=f"{p}v2", status=status),
        BoundarySegment(id=f"{p}s2", start_vertex_id=f"{p}v2", end_vertex_id=f"{p}v3", status=status),
        BoundarySegment(id=f"{p}s3", start_vertex_id=f"{p}v3", end_vertex_id=f"{p}v4", status=status),
        BoundarySegment(id=f"{p}s4", start_vertex_id=f"{p}v4", end_vertex_id=f"{p}v1", status=status),
    )
    room = Room(
        id=room_id,
        name=room_name,
        vertex_ids=(f"{p}v1", f"{p}v2", f"{p}v3", f"{p}v4"),
        height_m=height_m,
        height_source=MeasurementSource.LASER_MEASUREMENT if height_m is not None else None,
        height_status=status,
    )
    walls = (
        Wall(
            id=f"{p}w1",
            face_segment_ids=(f"{p}s1",),
            thickness_m=wall_thickness,
            structural_type=structural_type,
            status=wall_status,
        ),
        Wall(
            id=f"{p}w2",
            face_segment_ids=(f"{p}s2",),
            thickness_m=wall_thickness,
            structural_type=StructuralType.UNKNOWN,
            status=wall_status,
        ),
        Wall(
            id=f"{p}w3",
            face_segment_ids=(f"{p}s3",),
            thickness_m=wall_thickness,
            structural_type=StructuralType.UNKNOWN,
            status=wall_status,
        ),
        Wall(
            id=f"{p}w4",
            face_segment_ids=(f"{p}s4",),
            thickness_m=wall_thickness,
            structural_type=StructuralType.UNKNOWN,
            status=wall_status,
        ),
    )
    openings: tuple[Opening, ...] = ()
    if include_door:
        openings = (
            Opening(
                id=door_id,
                opening_type=OpeningType.DOOR,
                segment_id=f"{p}s1",
                reference_vertex_id=f"{p}v1",
                distance_from_ref_m=door_dist,
                width_m=door_width,
                height_m=door_height,
                swing_direction=SwingDirection.INWARD_LEFT,
                wall_id=f"{p}w1",
                status=status,
            ),
        )
    return Apartment(
        schema_version="1.1",
        project_id=project_id,
        name=room_name,
        state=state,
        vertices=verts,
        boundary_segments=segs,
        rooms=(room,),
        walls=walls,
        openings=openings,
    )


def test_portable_renovation_fixture_id_and_geometry() -> None:
    expected = json.loads((FIXTURES_DIR / "expected_renovation_summary.json").read_text(encoding="utf-8"))
    baseline = _load_apartment(FIXTURES_DIR / expected["baseline_file"])
    target = _load_apartment(FIXTURES_DIR / expected["target_file"])

    diff = compare_apartments(baseline, target)
    assert diff.same_project_id is expected["same_project_id"]
    assert diff.baseline_state.value == expected["baseline_state"]
    assert diff.target_state.value == expected["target_state"]

    for key, val in expected["expected_counts"].items():
        assert getattr(diff.summary, key) == val, f"Mismatch for {key}"

    assert diff.summary.total_floor_area_m2.delta == pytest.approx(
        expected["expected_floor_area_delta_m2"], abs=1e-9
    )
    crit_codes = sorted(
        w.code for w in diff.structural_warnings if w.severity == StructuralWarningSeverity.CRITICAL
    )
    warn_codes = sorted(
        w.code for w in diff.structural_warnings if w.severity == StructuralWarningSeverity.WARNING
    )
    assert crit_codes == expected["expected_critical_warning_codes"]
    assert warn_codes == expected["expected_warning_codes"]

    # Geometry-matched wall must explicitly flag matched_by="geometry".
    geom_walls = [w for w in diff.walls if w.matched_by == MatchMethod.GEOMETRY]
    assert len(geom_walls) == 1
    assert geom_walls[0].baseline_id == "wall_ext_east_k"
    assert geom_walls[0].target_id == "wall_new_k_g"
    assert "thickness_m" in geom_walls[0].changed_fields
    assert "structural_type" in geom_walls[0].changed_fields

    # Bricked-up and pierced openings distinguished explicitly.
    op_by_kind = {o.change_kind: o for o in diff.openings if o.change_kind != OpeningChangeKind.UNCHANGED}
    assert op_by_kind[OpeningChangeKind.BRICKED_UP].baseline_id == "door_old_kitchen"
    assert op_by_kind[OpeningChangeKind.PIERCED].target_id == "door_new_terrace"
    assert op_by_kind[OpeningChangeKind.ADDED].target_id == "door_new_gabinet"

    # Zero Shapely types leaked; JSON roundtrip works strictly.
    dumped = diff.model_dump_json()
    reparsed = type(diff).model_validate_json(dumped)
    assert reparsed.summary == diff.summary


def test_id_only_mode_does_not_pair_by_geometry() -> None:
    baseline = _make_rect_apartment(room_id="r_old", id_prefix="old_")
    target = _make_rect_apartment(room_id="r_new", id_prefix="new_")

    diff_geom = compare_apartments(baseline, target, options=DiffOptions(mode=DiffMode.ID_AND_GEOMETRY))
    assert diff_geom.summary.rooms_unchanged == 1
    assert diff_geom.summary.walls_unchanged == 4
    assert diff_geom.summary.geometry_matched_count == 5

    diff_id = compare_apartments(baseline, target, options=DiffOptions(mode=DiffMode.ID_ONLY))
    assert diff_id.summary.rooms_removed == 1
    assert diff_id.summary.rooms_added == 1
    assert diff_id.summary.walls_removed == 4
    assert diff_id.summary.walls_added == 4
    assert diff_id.summary.geometry_matched_count == 0


def test_validation_error_blocks_diff() -> None:
    valid = _load_apartment(EXAMPLES_DIR / "apartment_rectangle.json")
    invalid = _load_apartment(EXAMPLES_DIR / "apartment_invalid.json")

    with pytest.raises(DiffBlockedError) as exc_b:
        compare_apartments(invalid, valid)
    assert exc_b.value.baseline_report is not None
    assert not exc_b.value.baseline_report.is_valid

    with pytest.raises(DiffBlockedError) as exc_t:
        compare_apartments(valid, invalid)
    assert exc_t.value.target_report is not None
    assert not exc_t.value.target_report.is_valid


def test_missing_height_and_thickness_propagate_none_not_zero() -> None:
    base = _make_rect_apartment(height_m=None, wall_thickness=None)
    tgt = _make_rect_apartment(height_m=2.8, wall_thickness=0.2)

    diff = compare_apartments(base, tgt)
    assert diff.summary.total_floor_area_m2.delta == pytest.approx(0.0, abs=1e-9)
    assert diff.summary.total_volume_m3.baseline is None
    assert diff.summary.total_volume_m3.target == pytest.approx(12.0 * 2.8, abs=1e-9)
    assert diff.summary.total_volume_m3.delta is None
    assert diff.summary.total_volume_m3.delta_pct is None
    assert diff.summary.total_gross_wall_surface_m2.delta is None
    assert diff.summary.total_net_wall_surface_m2.delta is None
    assert diff.summary.total_demolished_wall_area_m2 is None
    assert diff.summary.total_added_wall_area_m2 is None
    assert diff.rooms[0].height_m.delta is None
    assert "height_m" in diff.rooms[0].changed_fields


def test_unknown_thickness_wall_tracks_axis_and_removal_without_fake_polygon() -> None:
    base = _make_rect_apartment(wall_thickness=None, structural_type=StructuralType.LOAD_BEARING)
    tgt = base.model_copy(update={"walls": base.walls[1:]})

    diff = compare_apartments(base, tgt)
    removed = [w for w in diff.walls if w.change_kind == ChangeKind.REMOVED]
    assert len(removed) == 1
    w = removed[0]
    assert w.baseline_id == "w1"
    assert w.geometry_diff.demolished_polygons_m == ()
    assert w.geometry_diff.demolished_area_m2 is None
    assert w.geometry_diff.demolished_length_m == pytest.approx(4.0, abs=1e-9)
    assert "LOAD_BEARING_WALL_REMOVED" in w.structural_warning_codes


def test_shifted_wall_produces_exact_demolished_and_added_strips() -> None:
    base = _make_rect_apartment(width=4.0, depth=3.0, wall_thickness=0.2)
    tgt = _make_rect_apartment(width=4.0, depth=3.0, wall_thickness=0.2, dy=0.1)
    # Keep only south wall shifted? Compare whole room shifted by 0.10 m in Y:
    # South wall (thickness 0.2, y=[-0.2, 0.0] -> y=[-0.1, 0.1]) has exact 0.1 x 4.0 = 0.4 m² strip
    # demolished on one side and 0.4 m² strip added on the other side.
    diff = compare_apartments(base, tgt)
    w1 = next(w for w in diff.walls if w.baseline_id == "w1")
    assert w1.change_kind == ChangeKind.MODIFIED
    assert w1.geometry_diff.demolished_area_m2 == pytest.approx(0.4, abs=1e-6)
    assert w1.geometry_diff.added_area_m2 == pytest.approx(0.4, abs=1e-6)
    assert w1.geometry_diff.retained_area_m2 == pytest.approx(0.4, abs=1e-6)
    assert len(w1.geometry_diff.demolished_polygons_m) == 1
    assert len(w1.geometry_diff.added_polygons_m) == 1


def test_coordinate_frame_shift_emits_warning() -> None:
    base = _make_rect_apartment(dx=0.0, dy=0.0)
    tgt = _make_rect_apartment(dx=10.0, dy=0.0, room_id="r2", id_prefix="b_")

    diff = compare_apartments(base, tgt)
    assert diff.coordinate_frame_warning is not None
    assert "10,00 m" in diff.coordinate_frame_warning


def test_opening_removed_with_demolished_wall_vs_bricked_up_on_retained_wall() -> None:
    base = _make_rect_apartment(include_door=True, door_id="d1", structural_type=StructuralType.LOAD_BEARING)
    # Target removes the wall completely -> opening is REMOVED (not BRICKED_UP)
    tgt_no_wall = base.model_copy(update={"openings": (), "walls": base.walls[1:]})
    diff_rm = compare_apartments(base, tgt_no_wall)
    assert diff_rm.openings[0].change_kind == OpeningChangeKind.REMOVED

    # Target keeps the wall without the opening -> opening is BRICKED_UP
    tgt_bricked = base.model_copy(update={"openings": ()})
    diff_br = compare_apartments(base, tgt_bricked)
    assert diff_br.openings[0].change_kind == OpeningChangeKind.BRICKED_UP

    # Reverse: piercing a new door in a retained load-bearing wall -> CRITICAL warning
    diff_pierced = compare_apartments(tgt_bricked, base)
    assert diff_pierced.openings[0].change_kind == OpeningChangeKind.PIERCED
    assert "LOAD_BEARING_WALL_PIERCED" in diff_pierced.openings[0].structural_warning_codes


def test_build_diff_scene_aligns_viewbox_and_filters_modes() -> None:
    baseline = _load_apartment(FIXTURES_DIR / "renovation_baseline.json")
    target = _load_apartment(FIXTURES_DIR / "renovation_target.json")
    diff = compare_apartments(baseline, target)

    s_demo = build_diff_scene(diff, baseline, target, view_mode=DiffViewMode.DEMOLITION)
    s_new = build_diff_scene(diff, baseline, target, view_mode=DiffViewMode.NEW_ELEMENTS)
    s_comb = build_diff_scene(diff, baseline, target, view_mode=DiffViewMode.COMBINED)

    assert s_demo.coordinate_system == "svg_y_down"
    assert s_demo.viewbox == s_new.viewbox == s_comb.viewbox
    assert s_demo.transform == s_new.transform == s_comb.transform

    assert not any(w.layer_kind == "added" for w in s_demo.walls)
    assert any(w.layer_kind == "demolished" for w in s_demo.walls)
    assert not any(o.change_kind in (OpeningChangeKind.ADDED, OpeningChangeKind.PIERCED) for o in s_demo.openings)

    assert not any(w.layer_kind == "demolished" for w in s_new.walls)
    assert any(w.layer_kind == "added" for w in s_new.walls)
    assert not any(
        o.change_kind in (OpeningChangeKind.REMOVED, OpeningChangeKind.BRICKED_UP) for o in s_new.openings
    )

    assert any(w.layer_kind == "demolished" for w in s_comb.walls)
    assert any(w.layer_kind == "added" for w in s_comb.walls)

    # Single Y-axis inversion roundtrip check on transform params.
    tx = s_comb.transform
    x_m, y_m = 4.15, 2.35
    x_svg = tx.margin_x_px + (x_m - tx.min_x_m) * tx.scale_px_per_meter
    y_svg = tx.margin_y_px + (tx.max_y_m - y_m) * tx.scale_px_per_meter
    assert tx.min_x_m + (x_svg - tx.margin_x_px) / tx.scale_px_per_meter == pytest.approx(x_m, abs=1e-9)
    assert tx.max_y_m - (y_svg - tx.margin_y_px) / tx.scale_px_per_meter == pytest.approx(y_m, abs=1e-9)


def test_sub_tolerance_jitter_stays_unchanged_without_critical_warning() -> None:
    base = _make_rect_apartment(width=4.0, depth=3.0, wall_thickness=0.2, structural_type=StructuralType.LOAD_BEARING)
    tgt = _make_rect_apartment(
        width=4.0, depth=3.0, wall_thickness=0.2, structural_type=StructuralType.LOAD_BEARING, dy=0.0005
    )
    diff = compare_apartments(base, tgt, options=DiffOptions(tolerance_m=0.01))
    assert diff.summary.rooms_modified == 0
    assert diff.summary.walls_modified == 0
    assert diff.summary.structural_warning_count == 0


def test_opening_host_wall_change_symmetric_load_bearing_warning() -> None:
    # Opening reassigned from load_bearing w1 to partition w2 across two apartments.
    base = _make_rect_apartment(include_door=True, door_id="d1", structural_type=StructuralType.LOAD_BEARING)
    # Give w2 explicit partition type so only w1 is load_bearing.
    base = base.model_copy(
        update={
            "walls": tuple(
                w.model_copy(update={"structural_type": StructuralType.PARTITION}) if w.id == "w2" else w
                for w in base.walls
            )
        }
    )
    target = base.model_copy(
        update={
            "openings": (
                base.openings[0].model_copy(
                    update={"segment_id": "s2", "reference_vertex_id": "v2", "wall_id": "w2"}
                ),
            )
        }
    )
    ab = compare_apartments(base, target)
    ba = compare_apartments(target, base)
    assert "LOAD_BEARING_OPENING_MODIFIED" in ab.openings[0].structural_warning_codes
    assert "LOAD_BEARING_OPENING_MODIFIED" in ba.openings[0].structural_warning_codes
    assert "wall_id" in ab.openings[0].changed_fields


def test_thickness_known_to_none_still_detects_pierced_and_bricked_up_door() -> None:
    base = _make_rect_apartment(
        wall_thickness=0.4, structural_type=StructuralType.LOAD_BEARING, include_door=False
    )
    target = _make_rect_apartment(
        wall_thickness=None, structural_type=StructuralType.LOAD_BEARING, include_door=True, door_id="d_new"
    )
    diff_fwd = compare_apartments(base, target)
    assert diff_fwd.openings[0].change_kind == OpeningChangeKind.PIERCED
    assert "LOAD_BEARING_WALL_PIERCED" in diff_fwd.openings[0].structural_warning_codes

    diff_rev = compare_apartments(target, base)
    assert diff_rev.openings[0].change_kind == OpeningChangeKind.BRICKED_UP
    assert "LOAD_BEARING_OPENING_BRICKED_UP" in diff_rev.openings[0].structural_warning_codes


def test_demolition_view_uses_baseline_room_metadata_and_label_point() -> None:
    base = _make_rect_apartment(room_id="r1", room_name="Stary Salon", width=4.0, depth=3.0)
    tgt = _make_rect_apartment(room_id="r1", room_name="Nowy Salon", width=5.0, depth=3.0)
    diff = compare_apartments(base, tgt)
    s_demo = build_diff_scene(diff, base, tgt, view_mode=DiffViewMode.DEMOLITION)
    room = s_demo.rooms[0]
    assert room.name == "Stary Salon"
    assert "12,00 m²" in room.label_pl
    assert room.label_point_svg is not None
    # Baseline [0,4]x[0,3] center is x=2.0 m; target [0,5]x[0,3] center is x=2.5 m.
    tx = s_demo.transform
    expected_x_svg = tx.margin_x_px + (2.0 - tx.min_x_m) * tx.scale_px_per_meter
    assert room.label_point_svg.x == pytest.approx(expected_x_svg, abs=1e-6)


def test_wall_disjoint_shift_and_rotation_report_full_demolished_and_added_lengths() -> None:
    base = _make_rect_apartment(width=4.0, depth=3.0, wall_thickness=0.2)
    tgt = _make_rect_apartment(width=4.0, depth=3.0, wall_thickness=0.2, dy=0.5)
    diff = compare_apartments(base, tgt)
    w1 = next(w for w in diff.walls if w.baseline_id == "w1")
    assert w1.geometry_diff.retained_area_m2 == pytest.approx(0.0, abs=1e-9)
    assert w1.geometry_diff.demolished_length_m == pytest.approx(4.0, abs=1e-6)
    assert w1.geometry_diff.added_length_m == pytest.approx(4.0, abs=1e-6)

    # ID-matched 90-degree rotation reports full lengths as demolished and added.
    rot_tgt = base.model_copy(
        update={
            "vertices": tuple(
                Vertex(id=v.id, x=-v.y, y=v.x, status=v.status) for v in base.vertices
            )
        }
    )
    diff_rot = compare_apartments(base, rot_tgt, options=DiffOptions(mode=DiffMode.ID_ONLY))
    w1_rot = next(w for w in diff_rot.walls if w.baseline_id == "w1")
    assert w1_rot.geometry_diff.demolished_length_m == pytest.approx(4.0, abs=1e-6)
    assert w1_rot.geometry_diff.added_length_m == pytest.approx(4.0, abs=1e-6)


def test_thick_two_face_wall_opposite_face_opening_matches_without_false_pierced() -> None:
    base = Apartment(
        schema_version="1.1",
        project_id="THICK-01",
        name="Kamienica 40cm",
        state=ApartmentState.OBSERVED,
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=4.0, y=0.0),
            Vertex(id="v3", x=4.0, y=3.0),
            Vertex(id="v4", x=0.0, y=3.0),
            Vertex(id="v5", x=4.4, y=0.0),
            Vertex(id="v6", x=7.4, y=0.0),
            Vertex(id="v7", x=7.4, y=3.0),
            Vertex(id="v8", x=4.4, y=3.0),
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
            Room(id="r1", name="A", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="B", vertex_ids=("v5", "v6", "v7", "v8")),
        ),
        walls=(
            Wall(id="w_lb", face_segment_ids=("s2", "k4"), thickness_m=0.4, structural_type=StructuralType.LOAD_BEARING),
        ),
        openings=(
            Opening(
                id="d_a",
                opening_type=OpeningType.DOOR,
                segment_id="s2",
                reference_vertex_id="v2",
                distance_from_ref_m=1.0,
                width_m=0.9,
                height_m=2.1,
                wall_id="w_lb",
            ),
        ),
    )
    target = base.model_copy(
        update={
            "openings": (
                Opening(
                    id="d_b",
                    opening_type=OpeningType.DOOR,
                    segment_id="k4",
                    reference_vertex_id="v5",
                    distance_from_ref_m=1.0,
                    width_m=0.9,
                    height_m=2.1,
                    wall_id="w_lb",
                ),
            )
        }
    )
    diff = compare_apartments(base, target)
    assert diff.summary.openings_bricked_up == 0
    assert diff.summary.openings_pierced == 0
    assert diff.summary.critical_warning_count == 0
    assert diff.openings[0].matched_by == MatchMethod.GEOMETRY
    assert diff.openings[0].change_kind == OpeningChangeKind.UNCHANGED
    assert diff.openings[0].changed_fields == ()


def test_load_bearing_reclassified_and_opening_type_change_warnings() -> None:
    base = _make_rect_apartment(
        wall_thickness=0.3, structural_type=StructuralType.LOAD_BEARING, include_door=True, door_id="op1"
    )
    target = base.model_copy(
        update={
            "walls": tuple(
                w.model_copy(update={"structural_type": StructuralType.PARTITION}) if w.id == "w1" else w
                for w in base.walls
            ),
            "openings": (base.openings[0].model_copy(update={"opening_type": OpeningType.WINDOW}),),
        }
    )
    diff = compare_apartments(base, target)
    crit_codes = {w.code for w in diff.structural_warnings if w.severity == StructuralWarningSeverity.CRITICAL}
    assert "LOAD_BEARING_RECLASSIFIED" in crit_codes
    assert "LOAD_BEARING_OPENING_MODIFIED" in crit_codes


def test_two_face_wall_thickness_none_to_declared_is_not_conflated_with_gap() -> None:
    base = Apartment(
        schema_version="1.1",
        project_id="GAP-01",
        name="Ściana 2-licowa",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=4.0, y=0.0),
            Vertex(id="v3", x=4.0, y=3.0),
            Vertex(id="v4", x=0.0, y=3.0),
            Vertex(id="v5", x=4.4, y=0.0),
            Vertex(id="v6", x=7.4, y=0.0),
            Vertex(id="v7", x=7.4, y=3.0),
            Vertex(id="v8", x=4.4, y=3.0),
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
            Room(id="r1", name="A", vertex_ids=("v1", "v2", "v3", "v4")),
            Room(id="r2", name="B", vertex_ids=("v5", "v6", "v7", "v8")),
        ),
        walls=(Wall(id="w_sh", face_segment_ids=("s2", "k4"), thickness_m=None),),
    )
    target = base.model_copy(
        update={"walls": (base.walls[0].model_copy(update={"thickness_m": 0.4}),)}
    )
    diff = compare_apartments(base, target)
    w = diff.walls[0]
    assert w.change_kind == ChangeKind.MODIFIED
    assert "thickness_m" in w.changed_fields
    assert w.thickness_m.baseline is None
    assert w.thickness_m.target == pytest.approx(0.4, abs=1e-9)
    assert w.thickness_m.delta is None


def test_thick_one_face_wall_none_to_06_matches_by_geometry() -> None:
    base = _make_rect_apartment(room_id="r1", id_prefix="a_", wall_thickness=None)
    tgt = _make_rect_apartment(room_id="r1", id_prefix="b_", wall_thickness=0.6)
    diff = compare_apartments(base, tgt)
    assert diff.summary.walls_added == 0
    assert diff.summary.walls_removed == 0
    assert diff.summary.walls_modified == 4


def test_diff_id_collision_impossible_with_colons_and_dashed_mod_pattern() -> None:
    base = _make_rect_apartment(room_id="a:b", structural_type=StructuralType.PARTITION)
    r2 = _make_rect_apartment(room_id="a", dx=6.0, id_prefix="r2_")
    merged_b = base.model_copy(
        update={
            "vertices": base.vertices + r2.vertices,
            "boundary_segments": base.boundary_segments + r2.boundary_segments,
            "rooms": base.rooms + r2.rooms,
            "walls": base.walls + r2.walls,
        }
    )
    t1 = _make_rect_apartment(room_id="c", structural_type=StructuralType.UNKNOWN)
    t2 = _make_rect_apartment(room_id="b:c", dx=6.0, id_prefix="r2_")
    merged_t = t1.model_copy(
        update={
            "vertices": t1.vertices + t2.vertices,
            "boundary_segments": t1.boundary_segments + t2.boundary_segments,
            "rooms": t1.rooms + t2.rooms,
            "walls": t1.walls + t2.walls,
        }
    )
    diff = compare_apartments(merged_b, merged_t)
    room_diff_ids = [r.diff_id for r in diff.rooms]
    assert len(room_diff_ids) == len(set(room_diff_ids))

    # Metadata-only modification on wall polygon emits dashed_mod hatch pattern.
    s_comb = build_diff_scene(diff, merged_b, merged_t, view_mode=DiffViewMode.COMBINED)
    assert any(w.hatch_pattern == "dashed_mod" for w in s_comb.walls if w.polygon_svg is not None)


def test_metric_delta_rejects_bool_and_diff_options_bounds() -> None:
    from scan2plan.diff_engine import MetricDelta

    with pytest.raises(ValueError):
        MetricDelta.from_values(True, False)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DiffOptions(tolerance_m=0.0)
    with pytest.raises(ValueError):
        DiffOptions(wall_angle_tolerance_deg=45.0)

