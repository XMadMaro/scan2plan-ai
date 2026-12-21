"""Opening (doors, windows, passages) and gross vs net wall surface tests (v0.2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scan2plan.geometry import (
    calculate_apartment_metrics,
    calculate_opening_geometry,
    calculate_room_metrics,
    calculate_room_openings_area,
)
from scan2plan.models import (
    Apartment,
    Opening,
    OpeningType,
    SwingDirection,
    ValidationSeverity,
)
from scan2plan.validation import validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_multi_room() -> Apartment:
    return Apartment.model_validate_json(
        (EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8")
    )


def test_gross_and_net_wall_surfaces_with_doors_and_windows() -> None:
    """Dokładne obliczenie powierzchni ścian brutto i netto po odjęciu drzwi i okien."""
    apt = _load_multi_room()
    metrics = calculate_apartment_metrics(apt)

    salon = metrics.rooms[0]
    kuchnia = metrics.rooms[1]

    # Salon: perimeter=14.4, h=2.9 -> gross=41.76; openings = 0.9*2.05 + 0.9*2.05 + 1.5*1.5 = 5.94 -> net=35.82
    assert salon.gross_wall_surface_m2 == pytest.approx(41.76, abs=1e-9)
    assert salon.openings_area_m2 == pytest.approx(5.94, abs=1e-9)
    assert salon.net_wall_surface_m2 == pytest.approx(35.82, abs=1e-9)
    assert salon.opening_count == 3

    # Kuchnia: perimeter=12.4, h=2.9 -> gross=35.96; openings = 0.9*2.05 + 1.2*1.4 = 3.525 -> net=32.435
    assert kuchnia.gross_wall_surface_m2 == pytest.approx(35.96, abs=1e-9)
    assert kuchnia.openings_area_m2 == pytest.approx(3.525, abs=1e-9)
    assert kuchnia.net_wall_surface_m2 == pytest.approx(32.435, abs=1e-9)
    assert kuchnia.opening_count == 2

    # Apartment totals
    assert metrics.total_gross_wall_surface_m2 == pytest.approx(77.72, abs=1e-9)
    assert metrics.total_openings_area_m2 == pytest.approx(9.465, abs=1e-9)
    assert metrics.total_net_wall_surface_m2 == pytest.approx(68.255, abs=1e-9)

    # Opening 2D coordinates on south wall of Salon (v1=(0,0) -> v2=(4,0), dist=0.8, w=0.9)
    entry_geom = calculate_opening_geometry(apt, apt.openings[0])
    assert entry_geom.start_point.x == pytest.approx(0.8, abs=1e-9)
    assert entry_geom.start_point.y == pytest.approx(0.0, abs=1e-9)
    assert entry_geom.end_point.x == pytest.approx(1.7, abs=1e-9)
    assert entry_geom.end_point.y == pytest.approx(0.0, abs=1e-9)
    assert entry_geom.area_m2 == pytest.approx(1.845, abs=1e-9)
    # Inward normal for south wall (y=0) points upward into Salon (+Y)
    assert entry_geom.inward_normal is not None
    assert entry_geom.inward_normal[0] == pytest.approx(0.0, abs=1e-9)
    assert entry_geom.inward_normal[1] == pytest.approx(1.0, abs=1e-9)


def test_missing_opening_height_keeps_net_surface_null_and_emits_warning() -> None:
    """Brak wysokości otworu nie wymyśla domyślnych 2,0 m -> netto = None + WARNING."""
    apt = _load_multi_room()
    door_no_h = apt.openings[0].model_copy(update={"height_m": None})
    apt_mod = apt.model_copy(update={"openings": (door_no_h, *apt.openings[1:])})

    report = validate_apartment(apt_mod)
    assert report.is_valid is True
    assert any(
        i.code == "MISSING_OPENING_HEIGHT"
        and i.severity == ValidationSeverity.WARNING
        and i.affected_element_id == door_no_h.id
        for i in report.issues
    )

    assert calculate_room_openings_area(apt_mod, "room_salon") is None
    salon_m = calculate_room_metrics(apt_mod, "room_salon")
    assert salon_m.gross_wall_surface_m2 == pytest.approx(41.76, abs=1e-9)
    assert salon_m.openings_area_m2 is None
    assert salon_m.net_wall_surface_m2 is None

    # Kuchnia still has all opening heights known -> net surface still computed for Kuchnia!
    kuchnia_m = calculate_room_metrics(apt_mod, "room_kuchnia")
    assert kuchnia_m.net_wall_surface_m2 == pytest.approx(32.435, abs=1e-9)

    # Apartment total net must be None because Salon net is unknown
    apt_m = calculate_apartment_metrics(apt_mod)
    assert apt_m.total_gross_wall_surface_m2 == pytest.approx(77.72, abs=1e-9)
    assert apt_m.total_net_wall_surface_m2 is None


def test_opening_validation_rejects_out_of_bounds_overlap_and_excess_height() -> None:
    """Walidacja otworów wykrywa wyjście poza ścianę, nakładanie i przekroczenie wysokości."""
    apt = _load_multi_room()

    # 1. Out of bounds: segment length 4.0 m, dist 3.5 + width 0.9 = 4.4 m
    oob = Opening(
        id="door_oob",
        opening_type=OpeningType.DOOR,
        segment_id="seg_s_south",
        reference_vertex_id="v1",
        distance_from_ref_m=3.5,
        width_m=0.9,
        height_m=2.0,
    )
    rep_oob = validate_apartment(apt.model_copy(update={"openings": (oob,)}))
    assert rep_oob.is_valid is False
    assert any(i.code == "OPENING_OUT_OF_BOUNDS" and i.affected_element_id == "door_oob" for i in rep_oob.issues)

    # 2. Overlapping openings measured from opposite ends of the same 4.0 m segment:
    # op_a: [0.8, 1.7] from v1; op_b: dist 2.5 from v2 -> [0.6, 1.5] from v1 -> overlaps!
    op_overlap = Opening(
        id="door_overlap",
        opening_type=OpeningType.DOOR,
        segment_id="seg_s_south",
        reference_vertex_id="v2",
        distance_from_ref_m=2.5,
        width_m=0.9,
        height_m=2.0,
        swing_direction=SwingDirection.UNKNOWN,
    )
    rep_ov = validate_apartment(apt.model_copy(update={"openings": (apt.openings[0], op_overlap)}))
    assert rep_ov.is_valid is False
    assert any(i.code == "OVERLAPPING_OPENINGS" for i in rep_ov.issues)

    # 3. Window sill + height exceeds room height (1.2 + 2.0 = 3.2 > 2.9 m)
    tall_win = Opening(
        id="win_too_tall",
        opening_type=OpeningType.WINDOW,
        segment_id="seg_s_north",
        reference_vertex_id="v4",
        distance_from_ref_m=1.0,
        width_m=1.0,
        height_m=2.0,
        sill_height_m=1.2,
    )
    rep_tall = validate_apartment(apt.model_copy(update={"openings": (tall_win,)}))
    assert rep_tall.is_valid is False
    assert any(
        i.code == "OPENING_EXCEEDS_ROOM_HEIGHT" and i.affected_element_id == "win_too_tall"
        for i in rep_tall.issues
    )

    # 4. Reference vertex not belonging to segment
    bad_ref = Opening(
        id="door_bad_ref",
        opening_type=OpeningType.DOOR,
        segment_id="seg_s_south",
        reference_vertex_id="v4",
        distance_from_ref_m=0.5,
        width_m=0.8,
        height_m=2.0,
    )
    rep_ref = validate_apartment(apt.model_copy(update={"openings": (bad_ref,)}))
    assert rep_ref.is_valid is False
    assert any(
        i.code == "INVALID_OPENING_REFERENCE" and i.affected_element_id == "door_bad_ref"
        for i in rep_ref.issues
    )
