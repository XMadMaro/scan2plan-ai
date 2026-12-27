"""Property-based Hypothesis tests for differential inventory engine (TASK 007A)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.diff_engine import (
    ChangeKind,
    DiffOptions,
    MatchMethod,
    build_diff_scene,
    compare_apartments,
)
from scan2plan.geometry import rotate_apartment, scale_apartment, translate_apartment
from scan2plan.models import Apartment, ApartmentState, StructuralType, VerificationStatus

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "diff"
EXAMPLES_DIR = Path(__file__).parent.parent / "examples"


def _load(path: Path) -> Apartment:
    return Apartment.model_validate_json(path.read_text(encoding="utf-8"))


_BASE = _load(FIXTURES_DIR / "renovation_baseline.json")
_TGT = _load(FIXTURES_DIR / "renovation_target.json")
_MULTI = _load(EXAMPLES_DIR / "apartment_multi_room.json")
_KAMIENICA = _load(FIXTURES_DIR / "kamienica_non_orthogonal.json")


def test_idempotence_on_examples() -> None:
    for apt in (_BASE, _TGT, _MULTI):
        diff = compare_apartments(apt, apt)
        assert diff.summary.rooms_modified == 0
        assert diff.summary.rooms_added == 0
        assert diff.summary.rooms_removed == 0
        assert diff.summary.walls_modified == 0
        assert diff.summary.walls_added == 0
        assert diff.summary.walls_removed == 0
        assert diff.summary.openings_modified == 0
        assert diff.summary.openings_added == 0
        assert diff.summary.openings_removed == 0
        assert diff.summary.openings_bricked_up == 0
        assert diff.summary.openings_pierced == 0
        assert diff.summary.geometry_matched_count == 0
        assert diff.summary.structural_warning_count == 0
        assert diff.coordinate_frame_warning is None
        assert diff.summary.total_floor_area_m2.delta == pytest.approx(0.0, abs=1e-9)
        assert diff.summary.total_demolished_wall_area_m2 == pytest.approx(0.0, abs=1e-9)
        assert diff.summary.total_added_wall_area_m2 == pytest.approx(0.0, abs=1e-9)
        assert all(r.change_kind == ChangeKind.UNCHANGED and r.matched_by == MatchMethod.ID for r in diff.rooms)


def test_antisymmetry_baseline_vs_target() -> None:
    ab = compare_apartments(_BASE, _TGT)
    ba = compare_apartments(_TGT, _BASE)

    assert ab.summary.rooms_added == ba.summary.rooms_removed
    assert ab.summary.rooms_removed == ba.summary.rooms_added
    assert ab.summary.rooms_modified == ba.summary.rooms_modified
    assert ab.summary.rooms_unchanged == ba.summary.rooms_unchanged

    assert ab.summary.walls_added == ba.summary.walls_removed
    assert ab.summary.walls_removed == ba.summary.walls_added
    assert ab.summary.walls_modified == ba.summary.walls_modified
    assert ab.summary.walls_unchanged == ba.summary.walls_unchanged

    assert ab.summary.openings_added == ba.summary.openings_removed
    assert ab.summary.openings_removed == ba.summary.openings_added
    assert ab.summary.openings_bricked_up == ba.summary.openings_pierced
    assert ab.summary.openings_pierced == ba.summary.openings_bricked_up
    assert ab.summary.geometry_matched_count == ba.summary.geometry_matched_count

    assert ab.summary.total_floor_area_m2.delta == pytest.approx(
        -ba.summary.total_floor_area_m2.delta, abs=1e-9
    )
    assert ab.summary.total_volume_m3.delta == pytest.approx(
        -ba.summary.total_volume_m3.delta, abs=1e-9
    )
    assert ab.summary.total_demolished_wall_area_m2 == pytest.approx(
        ba.summary.total_added_wall_area_m2, abs=1e-6
    )
    assert ab.summary.total_added_wall_area_m2 == pytest.approx(
        ba.summary.total_demolished_wall_area_m2, abs=1e-6
    )
    assert ab.summary.total_demolished_wall_length_m == pytest.approx(
        ba.summary.total_added_wall_length_m, abs=1e-6
    )
    assert ab.summary.total_added_wall_length_m == pytest.approx(
        ba.summary.total_demolished_wall_length_m, abs=1e-6
    )
    assert ab.summary.total_gross_wall_surface_m2.delta == pytest.approx(
        -ba.summary.total_gross_wall_surface_m2.delta, abs=1e-9
    )
    assert ab.summary.total_openings_area_m2.delta == pytest.approx(
        -ba.summary.total_openings_area_m2.delta, abs=1e-9
    )
    assert ab.summary.total_net_wall_surface_m2.delta == pytest.approx(
        -ba.summary.total_net_wall_surface_m2.delta, abs=1e-9
    )
    ab_demo_polys = sum(len(w.geometry_diff.demolished_polygons_m) for w in ab.walls)
    ab_add_polys = sum(len(w.geometry_diff.added_polygons_m) for w in ab.walls)
    ba_demo_polys = sum(len(w.geometry_diff.demolished_polygons_m) for w in ba.walls)
    ba_add_polys = sum(len(w.geometry_diff.added_polygons_m) for w in ba.walls)
    assert ab_demo_polys == ba_add_polys
    assert ab_add_polys == ba_demo_polys


@settings(max_examples=25, deadline=None)
@given(
    dx=st.floats(min_value=-500.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    dy=st.floats(min_value=-500.0, max_value=500.0, allow_nan=False, allow_infinity=False),
    angle_deg=st.floats(min_value=-180.0, max_value=180.0, allow_nan=False, allow_infinity=False),
)
def test_translation_and_rotation_invariance(dx: float, dy: float, angle_deg: float) -> None:
    ref = compare_apartments(_BASE, _TGT)
    angle_rad = math.radians(angle_deg)

    b_tr = rotate_apartment(translate_apartment(_BASE, dx, dy), angle_rad)
    t_tr = rotate_apartment(translate_apartment(_TGT, dx, dy), angle_rad)
    moved = compare_apartments(b_tr, t_tr)

    assert moved.summary.rooms_unchanged == ref.summary.rooms_unchanged
    assert moved.summary.rooms_modified == ref.summary.rooms_modified
    assert moved.summary.rooms_added == ref.summary.rooms_added
    assert moved.summary.rooms_removed == ref.summary.rooms_removed
    assert moved.summary.walls_modified == ref.summary.walls_modified
    assert moved.summary.walls_added == ref.summary.walls_added
    assert moved.summary.walls_removed == ref.summary.walls_removed
    assert moved.summary.openings_bricked_up == ref.summary.openings_bricked_up
    assert moved.summary.openings_pierced == ref.summary.openings_pierced
    assert moved.summary.geometry_matched_count == ref.summary.geometry_matched_count
    assert moved.summary.total_floor_area_m2.delta == pytest.approx(
        ref.summary.total_floor_area_m2.delta, abs=1e-5
    )
    assert moved.summary.total_demolished_wall_area_m2 == pytest.approx(
        ref.summary.total_demolished_wall_area_m2, abs=1e-4
    )
    assert moved.summary.total_added_wall_area_m2 == pytest.approx(
        ref.summary.total_added_wall_area_m2, abs=1e-4
    )


@settings(max_examples=20, deadline=None)
@given(k=st.floats(min_value=0.25, max_value=4.0, allow_nan=False, allow_infinity=False))
def test_scaling_k_and_k_squared(k: float) -> None:
    base_opts = DiffOptions()
    ref = compare_apartments(_BASE, _TGT, options=base_opts)

    scaled_opts = DiffOptions(
        mode=base_opts.mode,
        tolerance_m=base_opts.tolerance_m * k,
        room_iou_threshold=base_opts.room_iou_threshold,
        wall_angle_tolerance_deg=base_opts.wall_angle_tolerance_deg,
        wall_axis_distance_tol_m=base_opts.wall_axis_distance_tol_m * k,
        wall_min_overlap_ratio=base_opts.wall_min_overlap_ratio,
        opening_overlap_ratio=base_opts.opening_overlap_ratio,
        opening_distance_tol_m=base_opts.opening_distance_tol_m * k,
        coordinate_frame_shift_warn_m=base_opts.coordinate_frame_shift_warn_m * k,
    )
    b_sc = scale_apartment(_BASE, k)
    t_sc = scale_apartment(_TGT, k)
    scaled = compare_apartments(b_sc, t_sc, options=scaled_opts)

    assert scaled.summary.rooms_added == ref.summary.rooms_added
    assert scaled.summary.walls_added == ref.summary.walls_added
    assert scaled.summary.walls_modified == ref.summary.walls_modified
    assert scaled.summary.total_floor_area_m2.delta == pytest.approx(
        ref.summary.total_floor_area_m2.delta * (k * k), rel=1e-5, abs=1e-5
    )
    assert scaled.summary.total_demolished_wall_area_m2 == pytest.approx(
        ref.summary.total_demolished_wall_area_m2 * (k * k), rel=1e-4, abs=1e-4
    )
    assert scaled.summary.total_added_wall_area_m2 == pytest.approx(
        ref.summary.total_added_wall_area_m2 * (k * k), rel=1e-4, abs=1e-4
    )
    assert scaled.summary.total_demolished_wall_length_m == pytest.approx(
        ref.summary.total_demolished_wall_length_m * k, rel=1e-4, abs=1e-4
    )
    assert scaled.summary.total_added_wall_length_m == pytest.approx(
        ref.summary.total_added_wall_length_m * k, rel=1e-4, abs=1e-4
    )
    # Verify opening width scales by k; vertical opening area scales by k under XY-only scale_apartment
    # (which preserves Z height_m by default).
    kam_t = _KAMIENICA.model_copy(
        update={
            "openings": (
                _KAMIENICA.openings[0].model_copy(update={"width_m": 1.4, "height_m": 1.8}),
            )
        }
    )
    kam_ref = compare_apartments(_KAMIENICA, kam_t)
    kam_sc = compare_apartments(scale_apartment(_KAMIENICA, k), scale_apartment(kam_t, k), options=scaled_opts)
    assert kam_sc.openings[0].width_m.delta == pytest.approx(kam_ref.openings[0].width_m.delta * k, rel=1e-4)
    assert kam_sc.openings[0].area_m2.delta == pytest.approx(kam_ref.openings[0].area_m2.delta * k, rel=1e-4)


def test_inputs_never_mutated_and_scene_json_roundtrip() -> None:
    b_before = _BASE.model_dump_json()
    t_before = _TGT.model_dump_json()
    diff = compare_apartments(_BASE, _TGT)
    scene = build_diff_scene(diff, _BASE, _TGT)
    assert _BASE.model_dump_json() == b_before
    assert _TGT.model_dump_json() == t_before
    roundtripped = type(scene).model_validate_json(scene.model_dump_json())
    assert roundtripped == scene


def test_diff_preserves_unknown_structural_type_warnings() -> None:
    # Ensure removing an UNKNOWN wall never silently passes as a partition wall.
    b = _BASE.model_copy(
        update={
            "state": ApartmentState.OBSERVED,
            "walls": tuple(
                w.model_copy(update={"structural_type": StructuralType.UNKNOWN, "status": VerificationStatus.UNVERIFIED})
                if w.id == "wall_partition"
                else w
                for w in _BASE.walls
            ),
        }
    )
    t = b.model_copy(
        update={
            "state": ApartmentState.PROPOSED,
            "walls": tuple(w for w in b.walls if w.id != "wall_partition"),
            "openings": tuple(o for o in b.openings if o.wall_id != "wall_partition"),
        }
    )
    diff = compare_apartments(b, t)
    assert any(w.code == "UNKNOWN_WALL_REMOVED" for w in diff.structural_warnings)
