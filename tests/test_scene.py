"""Tests for SceneDTO contract, Y-inversion parity, underlay transform, and safety."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from scan2plan.models import Apartment, Vertex
from scan2plan.scene import SceneDTO, build_scene
from scan2plan.svg_export import export_svg, verify_svg
from scan2plan.validation import load_and_validate_json, validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"


def test_scene_dto_parity_with_multi_room_geometry_and_svg_export(tmp_path: Path) -> None:
    apt, rep = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apt is not None and rep.is_valid

    scene = build_scene(apt, revision=5)
    assert isinstance(scene, SceneDTO)
    assert scene.revision == 5
    assert scene.coordinate_system == "svg_y_down"
    assert scene.units_model == "m"
    assert scene.validation.is_valid is True
    assert scene.metrics is not None

    # Stable identifiers present for all rooms, walls, segments, openings, vertices
    assert {r.data_room_id for r in scene.rooms} == {r.id for r in apt.rooms}
    assert {w.data_wall_id for w in scene.walls} == {w.id for w in apt.walls}
    assert {s.data_segment_id for s in scene.segments} == {s.id for s in apt.boundary_segments}
    assert {v.data_vertex_id for v in scene.vertices} == {v.id for v in apt.vertices}

    doors = [o for o in scene.openings if o.data_door_id is not None]
    windows = [o for o in scene.openings if o.data_window_id is not None]
    assert {d.data_door_id for d in doors} == {"door_entry", "door_salon_kuchnia"}
    assert {w.data_window_id for w in windows} == {"window_salon", "window_kuchnia"}

    # Door swing arc and opposite-face cutout populated deterministically
    shared_door = next(o for o in scene.openings if o.id == "door_salon_kuchnia")
    assert shared_door.door_arc_path_svg is not None
    assert shared_door.cutout_polygon_svg is not None and len(shared_door.cutout_polygon_svg) == 4

    # Single Y-inversion check: higher model Y MUST map to smaller SVG Y
    v_low = min(scene.vertices, key=lambda v: v.y_m)
    v_high = max(scene.vertices, key=lambda v: v.y_m)
    assert v_high.y_m > v_low.y_m
    assert v_high.y_svg < v_low.y_svg

    # Parity with static export_svg() viewBox and bounds
    svg_path = tmp_path / "check.svg"
    svg_res = export_svg(apt, svg_path)
    assert svg_res.is_valid
    assert verify_svg(svg_path, apt).is_valid

    # JSON roundtrip without NaN/Inf or Shapely leakage
    raw = scene.model_dump_json()
    assert "NaN" not in raw and "Infinity" not in raw
    roundtripped = SceneDTO.model_validate_json(raw)
    assert roundtripped.project_id == apt.project_id
    assert len(roundtripped.rooms) == len(apt.rooms)


def test_scene_dto_includes_calibrated_archival_underlay_transform() -> None:
    arch_path = OUTPUT_DIR / "underlay_demo" / "apartment_archival_demo.json"
    if not arch_path.is_file():
        pytest.skip("Brak syntetycznego przykładu output/underlay_demo/apartment_archival_demo.json")
    apt, rep = load_and_validate_json(arch_path)
    assert apt is not None and rep.is_valid

    scene = build_scene(apt, revision=2)
    assert scene.underlay is not None
    assert scene.underlay.id == apt.underlay.id
    assert scene.underlay.calibrated is True
    assert scene.underlay.svg_matrix is not None
    assert len(scene.underlay.svg_matrix) == 6
    assert all(math.isfinite(x) for x in scene.underlay.svg_matrix)
    assert scene.underlay.calibration_ref_a_svg is not None
    assert scene.underlay.calibration_ref_b_svg is not None
    assert len(scene.underlay.control_checks) == 2


def test_scene_dto_safe_fallback_for_invalid_proposed_geometry() -> None:
    apt, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_rectangle.json")
    assert apt is not None
    # Create self-intersecting bowtie by moving v3 across edge v1-v2 to (2, -2)
    bad_verts = tuple(
        v.model_copy(update={"x": 2.0, "y": -2.0}) if v.id == "v3" else v
        for v in apt.vertices
    )
    bad_apt = apt.model_copy(update={"vertices": bad_verts})
    rep = validate_apartment(bad_apt)
    assert rep.is_valid is False

    scene = build_scene(bad_apt, revision=1, validation_report=rep, allow_invalid=True)
    assert scene.validation.is_valid is False
    assert scene.metrics is None  # Must NEVER compute metrics on invalid polygon
    assert len(scene.vertices) == 4
    assert len(scene.segments) == 4
    assert "room_001" in scene.warnings_by_element
