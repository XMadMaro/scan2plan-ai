"""Protection of APPROVED walls and corners, ambiguous edits, and history limits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from scan2plan.edit_history import MAX_CACHED_PREVIEWS, EditSession
from scan2plan.edit_operations import (
    ApprovedElementProtectedError,
    EditBlockedError,
    StaleRevisionError,
    parse_edit_operation,
)
from scan2plan.editor import apply_operation, preview_operation
from scan2plan.models import Apartment, Point2D
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
SHARED = "wall_shared_001"
GHOST = "ghost"


@pytest.fixture
def multi() -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apartment is not None
    return apartment


def _op(kind: str, **fields: Any) -> Any:
    return parse_edit_operation({"operation": kind, **fields})


def _approve(apartment: Apartment, kind: str, target: str) -> Apartment:
    return _set_status(apartment, kind, target, "approved")


def _set_status(apartment: Apartment, kind: str, target: str, status: str) -> Apartment:
    operation = _op("set_verification_status", target_kind=kind, target_id=target, new_status=status)
    return apply_operation(apartment, operation).apartment


def _replace(apartment: Apartment, field: str, element_id: str, **changes: Any) -> Apartment:
    items = tuple(
        item.model_copy(update=changes) if item.id == element_id else item
        for item in getattr(apartment, field)
    )
    return apartment.model_copy(update={field: items})


def _codes(apartment: Apartment, operation: Any) -> list[str]:
    before = apartment.model_dump_json()
    preview = preview_operation(apartment, operation)
    assert preview.can_apply is False and preview.blocking_reasons_pl
    assert apartment.model_dump_json() == before
    return [conflict.code for conflict in preview.conflicts]


# ---------------------------------------------------------------------------
# APPROVED walls and corners
# ---------------------------------------------------------------------------

APPROVED_WALL_EDITS = [
    ("direct", _op("update_wall", wall_id=SHARED, thickness_m=0.15)),
    ("face corner", _op("move_vertex", vertex_id="v2", new_x=3.9, new_y=0.0)),
    ("face metadata", _op("update_segment", segment_id="seg_s_east", structural_type="partition")),
    ("opening in the wall", _op("update_opening", opening_id="door_salon_kuchnia", width_m=0.8)),
    ("removed opening", _op("delete_opening", opening_id="door_salon_kuchnia")),
    ("rigid move", _op("translate_wall_rigid", wall_id=SHARED, dx_m=0.1, dy_m=0.0)),
]


@pytest.mark.parametrize(("label", "operation"), APPROVED_WALL_EDITS, ids=[x[0] for x in APPROVED_WALL_EDITS])
def test_approved_wall_blocks_direct_and_indirect_edits(multi: Apartment, label: str, operation: Any) -> None:
    locked = _approve(multi, "wall", SHARED)
    violations = {v.element_id: v for v in preview_operation(locked, operation).approved_violations}
    assert SHARED in violations
    assert violations[SHARED].indirect is (getattr(operation, "wall_id", None) != SHARED)
    with pytest.raises(ApprovedElementProtectedError):
        apply_operation(locked, operation)


def test_approved_wall_allows_unrelated_edit_and_edit_after_unlock(multi: Apartment) -> None:
    locked = _approve(multi, "wall", SHARED)
    apply_operation(locked, _op("update_room", room_id="room_salon", name="Pokój dzienny"))
    unlocked = _set_status(locked, "wall", SHARED, "unverified")
    apply_operation(unlocked, _op("delete_opening", opening_id="door_salon_kuchnia"))


def test_approved_corner_blocks_direct_and_indirect_moves(multi: Apartment) -> None:
    locked = _approve(multi, "vertex", "v2")
    direct = _op("move_vertex", vertex_id="v2", new_x=3.9, new_y=0.0)
    indirect = _op("translate_wall_rigid", wall_id=SHARED, dx_m=0.1, dy_m=0.0)
    for operation, is_indirect in ((direct, False), (indirect, True)):
        violations = {v.element_id: v.indirect for v in preview_operation(locked, operation).approved_violations}
        assert violations.get("v2") is is_indirect
        with pytest.raises(ApprovedElementProtectedError):
            apply_operation(locked, operation)


@pytest.mark.parametrize(
    ("kind", "target"),
    [
        ("vertex", "v2"),
        ("segment", "seg_s_east"),
        ("wall", SHARED),
        ("opening", "door_entry"),
        ("room_height", "room_salon"),
    ],
)
def test_unlocking_is_an_explicit_named_operation(multi: Apartment, kind: str, target: str) -> None:
    locked = _approve(multi, kind, target)
    operation = _op("set_verification_status", target_kind=kind, target_id=target, new_status="unverified")
    assert "Odblokowanie" in preview_operation(locked, operation).operation_summary_pl
    assert _codes(multi, _op("set_verification_status", target_kind=kind, target_id=GHOST, new_status="unverified"))


@pytest.mark.parametrize(
    "operation",
    [
        _op("update_room", room_id="room_salon", height_status="approved"),
        _op("move_vertex", vertex_id="v2", new_x=4.0, new_y=0.0, status="approved"),
        _op("update_wall", wall_id=SHARED, status="approved"),
    ],
)
def test_approval_cannot_hide_inside_another_operation(multi: Apartment, operation: Any) -> None:
    assert "APPROVED_STATUS_REQUIRES_EXPLICIT_OPERATION" in _codes(multi, operation)


# ---------------------------------------------------------------------------
# Missing and ambiguous targets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "operation",
    [
        _op("move_vertex", vertex_id=GHOST, new_x=0, new_y=0),
        _op("resize_segment", segment_id=GHOST, anchor_vertex_id="v1", new_length_m=3),
        _op("move_coupled_wall_end", wall_id=GHOST, primary_segment_id="seg_s_east", anchor_vertex_id="v2", new_length_m=3),
        _op("translate_wall_rigid", wall_id=GHOST, normal_offset_m=0.1),
        _op("update_room", room_id=GHOST, name="X"),
        _op("update_segment", segment_id=GHOST, thickness_m=0.1),
        _op("update_wall", wall_id=GHOST, thickness_m=0.1),
        _op("update_opening", opening_id=GHOST, width_m=1),
        _op("delete_opening", opening_id=GHOST),
    ],
    ids=lambda operation: operation.operation,
)
def test_unknown_element_is_refused(multi: Apartment, operation: Any) -> None:
    assert _codes(multi, operation) == ["ELEMENT_NOT_FOUND"]


def test_anchor_must_belong_to_the_edited_face(multi: Apartment) -> None:
    assert _codes(multi, _op("resize_segment", segment_id="seg_s_south", anchor_vertex_id="v3", new_length_m=3)) == [
        "INVALID_ANCHOR_VERTEX"
    ]

    def coupled(wall: str = SHARED, segment: str = "seg_s_east", anchor: str = "v2") -> Any:
        return _op(
            "move_coupled_wall_end",
            wall_id=wall,
            primary_segment_id=segment,
            anchor_vertex_id=anchor,
            new_length_m=3.0,
        )

    assert _codes(multi, coupled(anchor="v1")) == ["INVALID_ANCHOR_VERTEX"]
    assert _codes(multi, coupled(segment="seg_s_south")) == ["INVALID_WALL_FACE_REFERENCE"]
    assert _codes(multi, coupled(wall="wall_ext_south_salon", segment="seg_s_south", anchor="v1")) == [
        "AMBIGUOUS_COUPLED_WALL_FACES"
    ]


def test_coupled_end_moves_both_faces_from_either_anchor(multi: Apartment) -> None:
    for anchor, moved in (("v2", {"v3", "v8"}), ("v3", {"v2", "v5"})):
        operation = _op(
            "move_coupled_wall_end",
            wall_id=SHARED,
            primary_segment_id="seg_s_east",
            anchor_vertex_id=anchor,
            new_length_m=3.0,
        )
        preview = preview_operation(multi, operation)
        assert {delta.vertex_id for delta in preview.moved_vertices} == moved


def test_degenerate_segment_has_no_direction(multi: Apartment) -> None:
    flat = _replace(multi, "vertices", "v2", x=0.0, y=0.0)
    codes = _codes(flat, _op("resize_segment", segment_id="seg_s_south", anchor_vertex_id="v1", new_length_m=3))
    assert codes == ["DEGENERATE_SEGMENT"]


# ---------------------------------------------------------------------------
# Metadata updates
# ---------------------------------------------------------------------------

def test_segment_metadata_set_and_cleared(multi: Apartment) -> None:
    def segment(apartment: Apartment) -> Any:
        return next(s for s in apartment.boundary_segments if s.id == "seg_s_south")

    edited = apply_operation(
        multi,
        _op("update_segment", segment_id="seg_s_south", thickness_m=0.38, source="user_statement", uncertainty_m=0.02),
    ).apartment
    assert (segment(edited).thickness_m, segment(edited).uncertainty_m) == (0.38, 0.02)
    assert segment(edited).source.value == "user_statement"
    cleared = apply_operation(
        edited, _op("update_segment", segment_id="seg_s_south", clear_thickness=True, clear_uncertainty=True)
    ).apartment
    assert segment(cleared).thickness_m is None and segment(cleared).uncertainty_m is None


def test_declared_thickness_must_match_the_measured_gap(multi: Apartment) -> None:
    assert _codes(multi, _op("update_segment", segment_id="seg_s_east", thickness_m=0.30))
    assert _codes(multi, _op("update_wall", wall_id=SHARED, thickness_m=0.30))


def test_wall_metadata_set_and_cleared_with_structural_warning(multi: Apartment) -> None:
    operation = _op("update_wall", wall_id="wall_ext_south_salon", structural_type="load_bearing", source="user_statement", uncertainty_m=0.03)
    result = apply_operation(multi, operation)
    wall = next(w for w in result.apartment.walls if w.id == "wall_ext_south_salon")
    assert (wall.structural_type.value, wall.uncertainty_m) == ("load_bearing", 0.03)
    assert preview_operation(multi, operation).safety_warnings
    cleared = apply_operation(
        result.apartment, _op("update_wall", wall_id="wall_ext_south_salon", clear_uncertainty=True)
    ).apartment
    assert next(w for w in cleared.walls if w.id == "wall_ext_south_salon").uncertainty_m is None


def test_opening_fields_set_moved_and_cleared(multi: Apartment) -> None:
    def window(apartment: Apartment) -> Any:
        return next(o for o in apartment.openings if o.id == "window_salon")

    edited = apply_operation(
        multi,
        _op("update_opening", opening_id="window_salon", height_m=1.4, sill_height_m=0.9, uncertainty_m=0.01),
    ).apartment
    assert (window(edited).height_m, window(edited).sill_height_m, window(edited).uncertainty_m) == (1.4, 0.9, 0.01)
    moved = apply_operation(
        edited,
        _op(
            "update_opening",
            opening_id="window_salon",
            segment_id="seg_s_west",
            wall_id="wall_ext_west_salon",
            reference_vertex_id="v1",
            distance_from_ref_m=0.5,
        ),
    ).apartment
    assert (window(moved).segment_id, window(moved).wall_id) == ("seg_s_west", "wall_ext_west_salon")
    cleared = apply_operation(
        moved,
        _op(
            "update_opening",
            opening_id="window_salon",
            clear_height=True,
            clear_sill_height=True,
            clear_uncertainty=True,
            clear_wall_id=True,
        ),
    ).apartment
    result = window(cleared)
    assert (result.height_m, result.sill_height_m, result.uncertainty_m, result.wall_id) == (None,) * 4


def test_explicit_wall_axis_is_dropped_only_for_the_moved_wall(multi: Apartment) -> None:
    axes = {
        "wall_ext_east_kuchnia": (Point2D(x=7.34, y=0.0), Point2D(x=7.34, y=3.2)),
        "wall_ext_west_salon": (Point2D(x=-0.19, y=3.2), Point2D(x=-0.19, y=0.0)),
    }
    for wall_id, (start, end) in axes.items():
        multi = _replace(multi, "walls", wall_id, axis_start=start, axis_end=end)
    preview = preview_operation(multi, _op("move_vertex", vertex_id="v7", new_x=7.0, new_y=3.2))
    assert preview.can_apply, preview.blocking_reasons_pl
    edited = apply_operation(multi, _op("move_vertex", vertex_id="v7", new_x=7.0, new_y=3.2)).apartment
    walls = {wall.id: wall for wall in edited.walls}
    assert walls["wall_ext_east_kuchnia"].axis_start is None and walls["wall_ext_east_kuchnia"].axis_end is None
    assert walls["wall_ext_west_salon"].axis_start == axes["wall_ext_west_salon"][0]


@pytest.mark.parametrize(
    "payload",
    [
        {"operation": "move_vertex", "vertex_id": "v1", "new_x": 0, "new_y": 0, "uncertainty_m": 0.1, "clear_uncertainty": True},
        {"operation": "update_room", "room_id": "r", "height_m": 2, "clear_height": True},
        {"operation": "update_room", "room_id": "r", "height_uncertainty_m": 1, "clear_height_uncertainty": True},
        {"operation": "update_segment", "segment_id": "s", "thickness_m": 1, "clear_thickness": True},
        {"operation": "update_segment", "segment_id": "s", "uncertainty_m": 1, "clear_uncertainty": True},
        {"operation": "update_wall", "wall_id": "w", "thickness_m": 1, "clear_thickness": True},
        {"operation": "update_wall", "wall_id": "w", "uncertainty_m": 1, "clear_uncertainty": True},
        {"operation": "update_opening", "opening_id": "o", "height_m": 1, "clear_height": True},
        {"operation": "update_opening", "opening_id": "o", "sill_height_m": 1, "clear_sill_height": True},
        {"operation": "update_opening", "opening_id": "o", "wall_id": "w", "clear_wall_id": True},
        {"operation": "update_opening", "opening_id": "o", "uncertainty_m": 1, "clear_uncertainty": True},
        {"operation": "delete_opening", "opening_id": "o", "expected_revision": -1},
    ],
)
def test_contradictory_operations_do_not_parse(payload: dict[str, Any]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        parse_edit_operation(payload)


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

def test_history_limits_and_empty_stacks(multi: Apartment) -> None:
    for bad in ({"max_history": 0}, {"max_history": True}, {"initial_revision": -1}):
        with pytest.raises(ValueError):
            EditSession(multi, **bad)

    session = EditSession(multi, max_history=2)
    assert session.max_history == 2
    with pytest.raises(EditBlockedError):
        session.undo()
    with pytest.raises(EditBlockedError):
        session.redo()
    for name in ("A", "B", "C"):
        session.apply(_op("update_room", room_id="room_salon", name=name))
    session.undo()
    session.undo()
    with pytest.raises(EditBlockedError):
        session.undo()  # the oldest of three edits fell out of a two-step history
    assert next(r for r in session.apartment.rooms if r.id == "room_salon").name == "A"


def test_old_preview_expires_from_the_cache(multi: Apartment) -> None:
    session = EditSession(multi)
    operation = _op("update_room", room_id="room_salon", name="Pokój")
    first = session.preview(operation).preview_id
    for _ in range(MAX_CACHED_PREVIEWS):
        latest = session.preview(operation).preview_id
    with pytest.raises(StaleRevisionError):
        session.apply_preview(first)
    session.apply_preview(latest)
    assert session.current_revision == 1


