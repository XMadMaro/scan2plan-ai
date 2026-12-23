"""Damaged or tampered models must be reported by code, never repaired or measured."""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scan2plan.calibration import calibrate_from_points
from scan2plan.geometry import (
    GeometryError,
    RoomPolygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_distance,
    calculate_gross_wall_surface,
    calculate_net_wall_surface,
    calculate_opening_geometry,
    calculate_room_metrics,
    calculate_room_openings_area,
    calculate_room_volume,
    calculate_segment_length,
    is_opening_on_shared_room_boundary,
    reverse_room_orientation,
    rotate_apartment,
    scale_apartment,
    translate_apartment,
)
from scan2plan.models import (
    Apartment,
    ControlMeasurement,
    Point2D,
    PointUV,
    UnderlayCalibration,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
    VerificationStatus,
)
from scan2plan.scene import build_scene
from scan2plan.validation import load_and_validate_json, validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
NAN = float("nan")
SHARED = "wall_shared_001"
GHOST = "ghost"


@pytest.fixture
def multi() -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apartment is not None
    return apartment


def _with(apartment: Apartment, field: str, element_id: str, **changes: Any) -> Apartment:
    items = tuple(
        item.model_copy(update=changes) if item.id == element_id else item
        for item in getattr(apartment, field)
    )
    return apartment.model_copy(update={field: items})


def _get(apartment: Apartment, field: str, element_id: str) -> Any:
    return next(item for item in getattr(apartment, field) if item.id == element_id)


def _codes(apartment: Apartment, element_id: str | None = None) -> set[str]:
    return {
        issue.code
        for issue in validate_apartment(apartment).issues
        if element_id is None or issue.affected_element_id == element_id
    }


# ---------------------------------------------------------------------------
# Model validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("field", "element_id", "changes", "expected"),
    [
        ("openings", "door_entry", {"uncertainty_m": -0.1}, "INVALID_UNCERTAINTY"),
        ("openings", "door_entry", {"status": VerificationStatus.ESTIMATED}, "ESTIMATED_MEASUREMENT"),
        ("openings", "door_entry", {"connects_room_ids": (GHOST,)}, "MISSING_ROOM_REFERENCE"),
        ("openings", "door_entry", {"width_m": 0.0}, "INVALID_OPENING_DIMENSION"),
        ("openings", "door_entry", {"width_m": NAN}, "INVALID_OPENING_DIMENSION"),
        ("openings", "door_entry", {"height_m": -1.0}, "INVALID_OPENING_DIMENSION"),
        ("openings", "door_entry", {"distance_from_ref_m": -0.5}, "INVALID_OPENING_DIMENSION"),
        ("openings", "window_salon", {"sill_height_m": -0.5}, "INVALID_OPENING_DIMENSION"),
        ("openings", "door_entry", {"segment_id": GHOST}, "MISSING_SEGMENT_REFERENCE"),
        ("walls", SHARED, {"face_segment_ids": ()}, "INVALID_WALL_FACES"),
        ("walls", SHARED, {"face_segment_ids": ("seg_s_east", "seg_s_east")}, "DUPLICATE_WALL_FACE_REFERENCE"),
        ("walls", SHARED, {"face_segment_ids": ("seg_s_east", GHOST)}, "MISSING_SEGMENT_REFERENCE"),
        ("walls", SHARED, {"face_segment_ids": ("seg_s_east", "seg_s_west")}, "SAME_ROOM_SHARED_WALL"),
        ("walls", SHARED, {"status": VerificationStatus.ESTIMATED}, "ESTIMATED_MEASUREMENT"),
        ("boundary_segments", "seg_s_south", {"status": VerificationStatus.ESTIMATED}, "ESTIMATED_MEASUREMENT"),
        ("boundary_segments", "seg_s_south", {"start_vertex_id": GHOST}, "MISSING_VERTEX_REFERENCE"),
        ("rooms", "room_salon", {"vertex_ids": ("v1", "v2", "v3", GHOST)}, "MISSING_VERTEX_REFERENCE"),
        ("rooms", "room_salon", {"vertex_ids": ("v1", "v2", "v3", "v2")}, "DUPLICATE_ROOM_VERTEX"),
        ("rooms", "room_salon", {"vertex_ids": ("v1", "v3", "v2", "v4")}, "SELF_INTERSECTING_POLYGON"),
    ],
)
def test_broken_element_is_reported(
    multi: Apartment, field: str, element_id: str, changes: dict[str, Any], expected: str
) -> None:
    assert expected not in _codes(multi)
    broken = _with(multi, field, element_id, **changes)
    assert expected in _codes(broken, element_id)
    if expected != "ESTIMATED_MEASUREMENT":
        assert validate_apartment(broken).is_valid is False


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("openings", "DUPLICATE_OPENING_ID"),
        ("walls", "DUPLICATE_WALL_ID"),
        ("boundary_segments", "DUPLICATE_SEGMENT_ID"),
        ("vertices", "DUPLICATE_VERTEX_ID"),
        ("rooms", "DUPLICATE_ROOM_ID"),
    ],
)
def test_duplicate_and_colliding_identifiers(multi: Apartment, field: str, code: str) -> None:
    items = getattr(multi, field)
    assert code in _codes(multi.model_copy(update={field: (*items, items[0])}))
    if field != "vertices":  # the same id used by two different kinds of elements
        clash = _with(multi, field, items[-1].id, id=multi.vertices[0].id)
        assert "DUPLICATE_ELEMENT_ID" in _codes(clash)


def test_no_rooms_and_unknown_schema(multi: Apartment) -> None:
    empty = multi.model_copy(update={"rooms": ()})
    assert "UNSUPPORTED_ROOM_COUNT" in _codes(empty)
    assert "UNSUPPORTED_SCHEMA_VERSION" in _codes(multi.model_copy(update={"schema_version": "9.9"}))


def _reference_paths(node: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """Paths of every element id and every reference to an element."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _reference_paths(value, (*path, key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _reference_paths(value, (*path, index))
    elif isinstance(node, str) and any(str(key).endswith(("_id", "_ids")) for key in path):
        yield path


def test_every_dangling_reference_is_reported_without_a_crash() -> None:
    raw = json.loads((EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8"))
    paths = [path for path in _reference_paths(raw) if path != ("project_id",)]
    assert len(paths) > 40
    for path in paths:
        damaged = copy.deepcopy(raw)
        node = damaged
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = GHOST
        apartment = Apartment.model_validate_json(json.dumps(damaged))
        assert validate_apartment(apartment).is_valid is False, path
        build_scene(apartment, allow_invalid=True)  # the editor must still be able to show it


@pytest.mark.parametrize("segment_id", ["seg_s_east", "seg_k_west"])
def test_door_in_a_wall_with_a_missing_face(multi: Apartment, segment_id: str) -> None:
    segments = tuple(s for s in multi.boundary_segments if s.id != segment_id)
    assert "MISSING_SEGMENT_REFERENCE" in _codes(multi.model_copy(update={"boundary_segments": segments}), SHARED)


def test_unreadable_files(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_bytes(b"\xff\xfe{")
    for path, code in ((tmp_path / "missing.json", "FILE_NOT_FOUND"), (broken, "INVALID_JSON")):
        apartment, report = load_and_validate_json(path)
        assert apartment is None and report.is_valid is False
        assert [issue.code for issue in report.issues] == [code]


# ---------------------------------------------------------------------------
# Underlay and calibration tampering
# ---------------------------------------------------------------------------

def _calibration(*, vertical_px: float = 400.0) -> UnderlayCalibration:
    return calibrate_from_points(
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        point_a=PointUV(u=0, v=0),
        point_b=PointUV(u=400, v=0),
        known_distance_m=4.0,
        y_axis_inverted=True,
        control_measurements=[
            ControlMeasurement(id="h", point_a=PointUV(u=0, v=0), point_b=PointUV(u=200, v=0), expected_distance_m=2.0),
            ControlMeasurement(
                id="v", point_a=PointUV(u=0, v=0), point_b=PointUV(u=0, v=vertical_px), expected_distance_m=4.0
            ),
        ],
    )


def _with_underlay(multi: Apartment, calibration: UnderlayCalibration | None, **changes: Any) -> Apartment:
    underlay = UnderlayReference(
        id="u1",
        source_path="plan.png",
        source_format=UnderlayFormat.PNG,
        source_sha256="a" * 64,
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        width_units=800.0,
        height_units=600.0,
        calibration=calibration,
    )
    return multi.model_copy(update={"schema_version": "1.2", "underlay": underlay.model_copy(update=changes)})


def test_honest_underlay_is_valid(multi: Apartment) -> None:
    calibration = _calibration()
    assert calibration.status == VerificationStatus.CROSS_CHECKED
    assert validate_apartment(_with_underlay(multi, calibration)).is_valid
    assert "UNDERLAY_UNCALIBRATED" in _codes(_with_underlay(multi, None))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"id": "v1"}, "DUPLICATE_ELEMENT_ID"),
        ({"render_image_path": "  "}, "INVALID_UNDERLAY_PATH"),
        ({"dxf_layer_filter": "  "}, "INVALID_UNDERLAY_PATH"),
        ({"source_sha256": "xyz"}, "INVALID_UNDERLAY_HASH"),
        ({"width_units": 0.0}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"height_units": math.inf}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"pdf_page_width_pt": 0.0}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"pdf_page_height_pt": NAN}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"source_format": UnderlayFormat.PDF}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"source_format": UnderlayFormat.PDF, "pdf_page": 3, "pdf_page_count": 2}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"source_format": UnderlayFormat.PDF, "pdf_page": 1, "pdf_dpi": 0.0}, "INVALID_UNDERLAY_DIMENSIONS"),
        ({"source_format": UnderlayFormat.DXF, "dxf_units_code": 0}, "UNDERLAY_UNITLESS_DXF"),
    ],
)
def test_broken_underlay_is_reported(multi: Apartment, changes: dict[str, Any], expected: str) -> None:
    assert expected in _codes(_with_underlay(multi, None, **changes))


def _change_check(index: int, **changes: Any) -> Callable[[UnderlayCalibration], dict[str, Any]]:
    def build(calibration: UnderlayCalibration) -> dict[str, Any]:
        checks = list(calibration.control_checks)
        checks[index] = checks[index].model_copy(update=changes)
        return {"control_checks": tuple(checks)}

    return build


@pytest.mark.parametrize(
    "tamper",
    [
        lambda c: {"meters_per_unit": 0.02},
        lambda c: {"meters_per_unit": NAN},
        lambda c: {"tolerance_m": 0.0},
        lambda c: {"reference_point_b": c.reference_point_a},
        lambda c: {"coordinate_space": UnderlayCoordinateSpace.PDF_PT},
        lambda c: {"declared_scale_denom": 0},
        lambda c: {"anisotropy_ratio": 0.5},
        lambda c: {"max_discrepancy_m": -1.0},
        lambda c: {"max_discrepancy_m": 0.5},
        lambda c: {"control_checks": ()},
        lambda c: {"control_checks": (c.control_checks[0], c.control_checks[0])},
        _change_check(0, expected_distance_m=0.0),
        _change_check(0, calibrated_distance_m=NAN),
        _change_check(0, calibrated_distance_m=3.0),
        _change_check(0, calibrated_distance_m=2.001),  # too small to look like a stretched scan
        _change_check(0, within_tolerance=False),
        _change_check(1, point_b=PointUV(u=0, v=0)),
    ],
)
def test_tampered_calibration_invalidates_the_model(
    multi: Apartment, tamper: Callable[[UnderlayCalibration], dict[str, Any]]
) -> None:
    calibration = _calibration()
    apartment = _with_underlay(multi, calibration.model_copy(update=tamper(calibration)))
    assert "INVALID_CALIBRATION" in _codes(apartment, "u1")
    assert validate_apartment(apartment).is_valid is False


def test_stretched_scan_cannot_pretend_to_be_cross_checked(multi: Apartment) -> None:
    stretched = _calibration(vertical_px=440.0)
    assert stretched.status == VerificationStatus.UNVERIFIED and stretched.anisotropy_suspected
    honest = _with_underlay(multi, stretched)
    assert {"CALIBRATION_ANISOTROPY_SUSPECTED", "CALIBRATION_DISCREPANCY"} <= _codes(honest)
    assert validate_apartment(honest).is_valid

    promoted = stretched.model_copy(update={"status": VerificationStatus.CROSS_CHECKED})
    assert "INVALID_CALIBRATION_STATUS" in _codes(_with_underlay(multi, promoted))
    hidden = stretched.model_copy(update={"anisotropy_suspected": False, "anisotropy_ratio": None})
    assert "INVALID_CALIBRATION" in _codes(_with_underlay(multi, hidden))


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

def test_geometry_refuses_broken_numbers_and_references(multi: Apartment) -> None:
    segment = _get(multi, "boundary_segments", "seg_s_south")
    door = _get(multi, "openings", "door_entry")
    wall = _get(multi, "walls", SHARED)
    calls: list[Callable[[], object]] = [
        lambda: calculate_distance((0.0, NAN), (1.0, 0.0)),
        lambda: calculate_distance("x", (1.0, 0.0)),  # type: ignore[arg-type]
        lambda: calculate_segment_length(segment.model_copy(update={"start_vertex_id": GHOST}), multi.vertices),
        lambda: calculate_segment_length(segment.model_copy(update={"end_vertex_id": GHOST}), multi.vertices),
        lambda: calculate_room_volume(10.0, 0.0),
        lambda: calculate_gross_wall_surface(NAN, 2.5),
        lambda: calculate_gross_wall_surface(10.0, -2.5),
        lambda: calculate_net_wall_surface(0.0, 1.0),
        lambda: calculate_net_wall_surface(10.0, -1.0),
        lambda: calculate_net_wall_surface(10.0, 11.0),
        lambda: calculate_room_metrics(multi),  # two rooms, none chosen
        lambda: calculate_room_metrics(multi, GHOST),
        lambda: calculate_room_openings_area(multi, GHOST),
        lambda: calculate_room_metrics(multi.model_copy(update={"rooms": ()})),
        lambda: calculate_apartment_metrics(multi.model_copy(update={"rooms": ()})),
        lambda: calculate_opening_geometry(multi, door.model_copy(update={"width_m": 0.0})),
        lambda: calculate_opening_geometry(multi, door.model_copy(update={"height_m": 0.0})),
        lambda: calculate_opening_geometry(multi, door.model_copy(update={"distance_from_ref_m": -1.0})),
        lambda: build_wall_geometry(multi, wall.model_copy(update={"face_segment_ids": ()})),
        lambda: build_wall_geometry(multi, wall.model_copy(update={"face_segment_ids": (GHOST,)})),
        lambda: build_wall_geometry(multi, wall.model_copy(update={"face_segment_ids": ("seg_s_east", "seg_k_south")})),
        lambda: build_wall_geometry(_with(multi, "vertices", "v3", x=4.0, y=0.0), wall),
        lambda: translate_apartment(multi, math.inf, 0.0),
        lambda: rotate_apartment(multi, NAN),
        lambda: scale_apartment(multi, 0.0),
        lambda: reverse_room_orientation(multi, GHOST),
    ]
    for index, call in enumerate(calls):
        with pytest.raises(GeometryError):
            call()
            pytest.fail(f"call {index} returned a value for broken input")


def test_unknown_heights_stay_unknown(multi: Apartment) -> None:
    assert calculate_room_volume(10.0, None) is None
    assert calculate_gross_wall_surface(10.0, None) is None
    assert calculate_net_wall_surface(None, 1.0) is None
    without_height = _with(multi, "openings", "door_entry", height_m=None)
    assert calculate_room_openings_area(without_height, "room_salon") is None


def test_reversing_one_room_keeps_metrics(multi: Apartment) -> None:
    turned = reverse_room_orientation(multi, "room_salon")
    assert _get(turned, "rooms", "room_kuchnia") == _get(multi, "rooms", "room_kuchnia")
    assert _get(turned, "rooms", "room_salon").vertex_ids != _get(multi, "rooms", "room_salon").vertex_ids
    before, after = calculate_room_metrics(multi, "room_salon"), calculate_room_metrics(turned, "room_salon")
    assert after.area_m2 == pytest.approx(before.area_m2) and after.perimeter_m == pytest.approx(before.perimeter_m)


def test_opening_on_a_boundary_shared_without_a_wall(multi: Apartment) -> None:
    door = _get(multi, "openings", "door_salon_kuchnia")  # on x = 4, from y = 1.1 to 2.0

    def rectangle(room_id: str, x0: float, y0: float, x1: float, y1: float) -> RoomPolygon:
        return RoomPolygon(
            room_id=room_id,
            vertex_ids=("a", "b", "c", "d"),
            coordinates=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
            bounds_m=(x0, y0, x1, y1),
            label_point=Point2D(x=(x0 + x1) / 2, y=(y0 + y1) / 2),
        )

    def neighbour(x: float, y0: float, y1: float) -> RoomPolygon:
        return rectangle("b", x, y0, x + 3, y1)

    salon = rectangle("a", 0, 0, 4, 3.2)

    assert is_opening_on_shared_room_boundary(door, multi, salon, neighbour(4, 0, 3.2)) is True
    assert is_opening_on_shared_room_boundary(door, multi, salon, neighbour(4, 0, 1.5)) is False
    assert is_opening_on_shared_room_boundary(door, multi, salon, neighbour(4.15, 0, 3.2)) is False
    broken = door.model_copy(update={"width_m": 0.0})
    assert is_opening_on_shared_room_boundary(broken, multi, salon, neighbour(4, 0, 3.2)) is False
