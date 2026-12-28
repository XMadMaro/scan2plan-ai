"""Unit tests for Quantity Takeoff contracts and engine (v0.9 – TASK 009A).

All expected values are computed independently by hand (never using ``takeoff_engine``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.dxf_export import ExportBlockedError
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Room,
    StructuralType,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.takeoff_engine import calculate_takeoff
from scan2plan.takeoff_models import (
    FLAT_CEILING_NOTE_PL,
    HEIGHT_NORM_NOTE_PL,
    PRESET_TYPICAL_WASTE,
    STRUCTURAL_TAKEOFF_DISCLAIMER_PL,
    RoomFinishSpec,
    TakeoffProfile,
    WasteRates,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _make_rect_room(
    *,
    width: float = 4.0,
    depth: float = 3.0,
    height_m: float | None = 2.70,
    openings: tuple[Opening, ...] = (),
    wall_type: StructuralType = StructuralType.UNKNOWN,
    wall_thickness_m: float | None = 0.15,
    status: VerificationStatus = VerificationStatus.MEASURED,
    project_id: str = "T-009",
    state: ApartmentState = ApartmentState.OBSERVED,
) -> Apartment:
    vs = (
        Vertex(id="v1", x=0.0, y=0.0, status=status),
        Vertex(id="v2", x=width, y=0.0, status=status),
        Vertex(id="v3", x=width, y=depth, status=status),
        Vertex(id="v4", x=0.0, y=depth, status=status),
    )
    segs = (
        BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
        BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
        BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
        BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
    )
    walls = (
        Wall(id="w1", face_segment_ids=("s1",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
        Wall(id="w2", face_segment_ids=("s2",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
        Wall(id="w3", face_segment_ids=("s3",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
        Wall(id="w4", face_segment_ids=("s4",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
    )
    room = Room(
        id="r1",
        name="Łazienka",
        vertex_ids=("v1", "v2", "v3", "v4"),
        height_m=height_m,
        height_source=MeasurementSource.MANUAL_MEASUREMENT if height_m is not None else None,
        height_status=status if height_m is not None else VerificationStatus.UNKNOWN,
    )
    return Apartment(
        schema_version="1.1",
        project_id=project_id,
        name="Test 009",
        state=state,
        vertices=vs,
        boundary_segments=segs,
        rooms=(room,),
        walls=walls,
        openings=openings,
    )


def test_default_profile_is_pure_geometry_zero_waste_and_no_mutation() -> None:
    door = Opening(
        id="d1",
        opening_type=OpeningType.DOOR,
        segment_id="s1",
        reference_vertex_id="v1",
        distance_from_ref_m=0.5,
        width_m=0.90,
        height_m=2.00,
    )
    win = Opening(
        id="win1",
        opening_type=OpeningType.WINDOW,
        segment_id="s3",
        reference_vertex_id="v3",
        distance_from_ref_m=1.0,
        width_m=1.20,
        height_m=1.20,
        sill_height_m=0.90,
    )
    apt = _make_rect_room(width=4.0, depth=3.0, height_m=2.70, openings=(door, win))
    before_json = apt.model_dump_json()

    report = calculate_takeoff(apt)

    # Zero mutation
    assert apt.model_dump_json() == before_json
    assert report.draft_notice == "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI"
    assert report.flat_ceiling_note_pl == FLAT_CEILING_NOTE_PL
    assert report.height_norm_note_pl == HEIGHT_NORM_NOTE_PL
    assert report.structural_disclaimer_pl == STRUCTURAL_TAKEOFF_DISCLAIMER_PL

    # Independent hand arithmetic:
    # floor = 4*3 = 12.0 m2, flat ceiling = 12.0 m2, perimeter = 14.0 m, h = 2.70 m
    # gross walls = 14*2.7 = 37.8 m2
    # openings = (0.9*2.0) + (1.2*1.2) = 1.80 + 1.44 = 3.24 m2
    # net walls = 37.8 - 3.24 = 34.56 m2
    # baseboard = 14.0 - 0.90 (door only; window sill=0.90 > 0) = 13.10 m
    assert report.total_floor_area_m2 == pytest.approx(12.0)
    assert report.total_ceiling_area_flat_m2 == pytest.approx(12.0)
    assert report.total_volume_m3 == pytest.approx(32.4)
    assert report.total_gross_wall_surface_m2 == pytest.approx(37.8)
    assert report.total_openings_area_m2 == pytest.approx(3.24)
    assert report.total_net_wall_surface_m2 == pytest.approx(34.56)
    assert report.total_plaster_wall_area_m2 == pytest.approx(34.56)
    assert report.total_paint_wall_area_m2 == pytest.approx(34.56)
    assert report.total_baseboard_length_m == pytest.approx(13.10)

    # Default waste is strictly 0.0%
    plaster_line = next(m for m in report.materials if m.line_id == "wall_plaster")
    assert plaster_line.quantity.waste_pct == 0.0
    assert plaster_line.quantity.net == pytest.approx(34.56)
    assert plaster_line.quantity.gross == pytest.approx(34.56)


def test_tile_band_exact_opening_intersection_paint_above_and_preset_waste() -> None:
    # 4x3 room, perimeter=14, h=2.70, tile_height=1.50
    # Door: 0.90 x 2.00 (z in [0.0, 2.0]) -> tile overlap [0, 1.5]=1.35, upper [1.5, 2.0]=0.45
    # Window: 0.80 x 1.20 (sill=0.90, z in [0.9, 2.1]) -> area=0.96 (<= 1.0 KNR threshold!)
    #   tile overlap [0.9, 1.5]=0.48 (ALWAYS deducted from tiles!)
    #   upper overlap [1.5, 2.1]=0.48 (SKIPPED from paint band in knr_threshold=1.0 mode!)
    door = Opening(
        id="d1",
        opening_type=OpeningType.DOOR,
        segment_id="s1",
        reference_vertex_id="v1",
        distance_from_ref_m=0.5,
        width_m=0.90,
        height_m=2.00,
    )
    win = Opening(
        id="win1",
        opening_type=OpeningType.WINDOW,
        segment_id="s3",
        reference_vertex_id="v3",
        distance_from_ref_m=1.0,
        width_m=0.80,
        height_m=1.20,
        sill_height_m=0.90,
    )
    apt = _make_rect_room(width=4.0, depth=3.0, height_m=2.70, openings=(door, win))
    profile = TakeoffProfile(
        waste_rates=PRESET_TYPICAL_WASTE,
        opening_deduction_mode="knr_threshold",
        deduction_threshold_m2=1.0,
        paint_above_tiles=True,
        room_finishes=(
            RoomFinishSpec(
                room_id="r1",
                floor_finish="tiles",
                wall_finish="tiles",
                ceiling_finish="paint",
                tile_height_m=1.50,
            ),
        ),
    )
    report = calculate_takeoff(apt, profile=profile)
    r = report.rooms[0]

    # Tiles: gross=14*1.5=21.0; ded = 1.35 + 0.48 = 1.83 -> 19.17 m2
    assert r.tile_wall_area_m2 == pytest.approx(19.17)
    # Paint above tiles: gross=14*1.2=16.8; ded (KNR threshold skips win 0.96<=1.0, keeps door 1.80) = 0.45 -> 16.35 m2
    assert r.paint_wall_area_m2 == pytest.approx(16.35)
    # Plaster full height (KNR skips win 0.96<=1.0, deducts door 1.80): 37.8 - 1.80 = 36.0 m2
    assert r.plaster_wall_area_m2 == pytest.approx(36.0)
    # Floor tiles = 12.0 m2 -> gross with +10% preset = 13.2 m2
    ft_line = next(m for m in report.materials if m.line_id == "floor_tiles")
    assert ft_line.quantity.net == pytest.approx(12.0)
    assert ft_line.quantity.waste_pct == 10.0
    assert ft_line.quantity.gross == pytest.approx(13.2)
    # Wall tiles gross with +10% = 21.087 m2
    wt_line = next(m for m in report.materials if m.line_id == "wall_tiles")
    assert wt_line.quantity.gross == pytest.approx(19.17 * 1.10)
    # Baseboard gross with +10% = 13.10 * 1.10 = 14.41 m
    bb_line = next(m for m in report.materials if m.line_id == "baseboard")
    assert bb_line.quantity.gross == pytest.approx(13.10 * 1.10)


def test_missing_dimensions_never_become_zero_and_window_sill_warnings() -> None:
    # Missing room height -> volume/gross/net/plaster/paint/wall_tiles/norms are ALL None
    apt_no_h = _make_rect_room(height_m=None)
    rep_no_h = calculate_takeoff(apt_no_h)
    assert rep_no_h.total_volume_m3 is None
    assert rep_no_h.total_gross_wall_surface_m2 is None
    assert rep_no_h.total_net_wall_surface_m2 is None
    assert rep_no_h.total_plaster_wall_area_m2 is None
    assert rep_no_h.total_paint_wall_area_m2 is None
    assert rep_no_h.total_pn_70_b_02365_area_m2 is None
    assert rep_no_h.total_pn_iso_9836_area_m2 is None
    assert any(w.code == "ROOM_HEIGHT_UNKNOWN" for w in rep_no_h.warnings)
    plaster_line = next(m for m in rep_no_h.materials if m.line_id == "wall_plaster")
    assert plaster_line.quantity.net is None
    assert plaster_line.quantity.gross is None
    assert plaster_line.is_complete is False
    assert plaster_line.missing_room_ids == ("r1",)

    # Window without sill_height_m -> NOT deducted from baseboard + warning; tile band -> None + warning
    win_no_sill = Opening(
        id="w_nosill",
        opening_type=OpeningType.WINDOW,
        segment_id="s3",
        reference_vertex_id="v3",
        distance_from_ref_m=1.0,
        width_m=1.50,
        height_m=1.20,
        sill_height_m=None,
    )
    apt_ws = _make_rect_room(height_m=2.70, openings=(win_no_sill,))
    profile_tiles = TakeoffProfile(
        room_finishes=(RoomFinishSpec(room_id="r1", wall_finish="tiles", tile_height_m=1.50),)
    )
    rep_ws = calculate_takeoff(apt_ws, profile=profile_tiles)
    assert rep_ws.total_baseboard_length_m == pytest.approx(14.0)  # window NOT subtracted
    assert rep_ws.total_wall_tiles_area_m2 is None
    codes = {w.code for w in rep_ws.warnings}
    assert "WINDOW_SILL_HEIGHT_UNKNOWN" in codes
    assert "WINDOW_SILL_HEIGHT_UNKNOWN_FOR_TILES" in codes

    # French balcony window (sill_height_m == 0.0) IS deducted from baseboard
    win_floor = win_no_sill.model_copy(update={"sill_height_m": 0.0})
    apt_wf = _make_rect_room(height_m=2.70, openings=(win_floor,))
    rep_wf = calculate_takeoff(apt_wf)
    assert rep_wf.total_baseboard_length_m == pytest.approx(12.50)


def test_flat_ceiling_norm_indicators_thresholds() -> None:
    # PN-70/B-02365: >=2.20 -> 1.0, [1.40, 2.20) -> 0.5, <1.40 -> 0.0
    # PN-ISO 9836: >=1.90 -> 1.0, <1.90 -> 0.0
    for h, pn70_f, iso_f in (
        (2.50, 1.0, 1.0),
        (2.00, 0.5, 1.0),
        (1.60, 0.5, 0.0),
        (1.20, 0.0, 0.0),
    ):
        rep = calculate_takeoff(_make_rect_room(width=4.0, depth=2.5, height_m=h))
        ni = rep.rooms[0].norm_indicators
        assert ni.pn_70_b_02365_factor == pn70_f
        assert ni.pn_70_b_02365_area_m2 == pytest.approx(10.0 * pn70_f)
        assert ni.pn_iso_9836_factor == iso_f
        assert ni.pn_iso_9836_area_m2 == pytest.approx(10.0 * iso_f)


def test_demolition_carries_structural_type_warnings_and_volume_rules() -> None:
    # Load-bearing wall removed in target -> CRITICAL warning, volume computed when thickness+height known
    baseline = _make_rect_room(
        width=4.0,
        depth=3.0,
        height_m=2.80,
        wall_type=StructuralType.LOAD_BEARING,
        wall_thickness_m=0.25,
        state=ApartmentState.OBSERVED,
    )
    target = baseline.model_copy(
        update={
            "state": ApartmentState.PROPOSED,
            "walls": tuple(w for w in baseline.walls if w.id != "w2"),
        }
    )
    rep = calculate_takeoff(target, baseline=baseline)
    assert rep.has_diff is True
    assert len(rep.demolition_and_new) >= 1
    removed_w2 = next(it for it in rep.demolition_and_new if it.baseline_id == "w2")
    assert removed_w2.structural_type == StructuralType.LOAD_BEARING
    assert removed_w2.warning_severity == "CRITICAL"
    assert removed_w2.length_m == pytest.approx(3.0)
    assert removed_w2.thickness_m == pytest.approx(0.25)
    assert removed_w2.height_m == pytest.approx(2.80)
    assert removed_w2.volume_m3 == pytest.approx(3.0 * 0.25 * 2.80)
    assert rep.total_demolished_wall_volume_m3 == pytest.approx(3.0 * 0.25 * 2.80)
    assert len(rep.structural_warnings) >= 1

    # Unknown thickness -> volume stays None (never 0.0!)
    base_no_thick = _make_rect_room(
        width=4.0,
        depth=3.0,
        height_m=2.80,
        wall_type=StructuralType.UNKNOWN,
        wall_thickness_m=None,
    )
    targ_no_thick = base_no_thick.model_copy(
        update={"walls": tuple(w for w in base_no_thick.walls if w.id != "w2")}
    )
    rep_nt = calculate_takeoff(targ_no_thick, baseline=base_no_thick)
    removed_nt = next(it for it in rep_nt.demolition_and_new if it.baseline_id == "w2")
    assert removed_nt.structural_type == StructuralType.UNKNOWN
    assert removed_nt.volume_m3 is None
    assert rep_nt.total_demolished_wall_volume_m3 is None


def test_rejected_element_blocks_takeoff_and_profiles_reject_bool_and_dups() -> None:
    apt_rej = _make_rect_room(status=VerificationStatus.REJECTED)
    with pytest.raises(ExportBlockedError):
        calculate_takeoff(apt_rej)

    with pytest.raises(ValidationError):
        WasteRates(tiles_pct=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TakeoffProfile(deduction_threshold_m2=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TakeoffProfile(
            room_finishes=(RoomFinishSpec(room_id="r1"), RoomFinishSpec(room_id="r1"))
        )

    # Real multi-room example smoke test (ensures shared 2-face walls calculate cleanly)
    apt_multi = Apartment.model_validate(
        json.loads((EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8"))
    )
    rep_multi = calculate_takeoff(apt_multi)
    assert rep_multi.room_count == len(apt_multi.rooms)
    assert rep_multi.total_floor_area_m2 == pytest.approx(22.40)
    assert rep_multi.total_ceiling_area_flat_m2 == pytest.approx(22.40)


def test_audit_009a_regressions_reclass_diff_openings_negative_and_strict_outputs() -> None:
    from scan2plan.diff_engine import compare_apartments
    from scan2plan.takeoff_models import QuantityValue, RoomTakeoff, TakeoffError

    # 1. HIGH #1: PIERCED opening on wall reclassified LOAD_BEARING -> PARTITION keeps LOAD_BEARING + CRITICAL
    base_reclass = _make_rect_room(
        width=4.0,
        depth=3.0,
        height_m=2.70,
        wall_type=StructuralType.LOAD_BEARING,
        wall_thickness_m=0.25,
        state=ApartmentState.OBSERVED,
    )
    new_door = Opening(
        id="d_pierced",
        opening_type=OpeningType.DOOR,
        segment_id="s1",
        reference_vertex_id="v1",
        distance_from_ref_m=0.5,
        width_m=0.90,
        height_m=2.00,
    )
    target_reclass = base_reclass.model_copy(
        update={
            "state": ApartmentState.PROPOSED,
            "boundary_segments": tuple(
                s.model_copy(update={"structural_type": StructuralType.PARTITION}) if s.id == "s1" else s
                for s in base_reclass.boundary_segments
            ),
            "walls": tuple(
                w.model_copy(update={"structural_type": StructuralType.PARTITION}) if w.id == "w1" else w
                for w in base_reclass.walls
            ),
            "openings": (new_door,),
        }
    )
    rep_reclass = calculate_takeoff(target_reclass, baseline=base_reclass)
    pierced = next(it for it in rep_reclass.demolition_and_new if it.change_kind == "pierced")
    assert pierced.structural_type == StructuralType.LOAD_BEARING
    assert pierced.warning_severity == "CRITICAL"

    # 2. HIGH #2: passing diff without baseline raises TakeoffError; mismatched state raises TakeoffError
    diff_obj = compare_apartments(base_reclass, target_reclass)
    with pytest.raises(TakeoffError):
        calculate_takeoff(target_reclass, diff=diff_obj)
    with pytest.raises(TakeoffError):
        calculate_takeoff(
            target_reclass.model_copy(update={"state": ApartmentState.AS_BUILT}),
            baseline=base_reclass,
            diff=diff_obj,
        )

    # 3. MEDIUM #3: removed wall volume deducts openings on that wall (4.0*0.15*2.7 - 0.9*2.0*0.15 = 1.62 - 0.27 = 1.35 m3)
    base_op = _make_rect_room(
        width=4.0,
        depth=3.0,
        height_m=2.70,
        wall_type=StructuralType.PARTITION,
        wall_thickness_m=0.15,
        openings=(
            Opening(
                id="d_w1",
                opening_type=OpeningType.DOOR,
                segment_id="s1",
                reference_vertex_id="v1",
                distance_from_ref_m=0.5,
                width_m=0.90,
                height_m=2.00,
                wall_id="w1",
            ),
        ),
    )
    targ_op = base_op.model_copy(
        update={
            "state": ApartmentState.PROPOSED,
            "walls": tuple(w for w in base_op.walls if w.id != "w1"),
            "openings": (),
        }
    )
    rep_op = calculate_takeoff(targ_op, baseline=base_op)
    rem_w1 = next(it for it in rep_op.demolition_and_new if it.baseline_id == "w1")
    assert rem_w1.volume_m3 == pytest.approx(1.35)
    assert rem_w1.area_elevation_m2 == pytest.approx(4.0 * 2.70 - 0.90 * 2.00)

    # 4. MEDIUM #4: _max_warning_severity matches element_kind + element_id and returns None on unmatched code
    from scan2plan.takeoff_engine import _max_warning_severity

    assert _max_warning_severity(diff_obj, "opening", {"d_pierced"}, ("NO_SUCH_CODE",)) is None
    assert _max_warning_severity(diff_obj, "wall", {"w1"}, ("LOAD_BEARING_WALL_PIERCED",)) is None

    # 5. MEDIUM #5: exact_net emits OPENING_HEIGHT_UNKNOWN when opening.height_m is None
    op_noh = Opening(
        id="d_noh",
        opening_type=OpeningType.DOOR,
        segment_id="s1",
        reference_vertex_id="v1",
        distance_from_ref_m=0.5,
        width_m=0.90,
        height_m=None,
    )
    rep_noh = calculate_takeoff(_make_rect_room(height_m=2.70, openings=(op_noh,)))
    assert rep_noh.total_plaster_wall_area_m2 is None
    assert any(w.code == "OPENING_HEIGHT_UNKNOWN" for w in rep_noh.warnings)

    # 6. MEDIUM #6: genuinely negative baseboard raises TakeoffError instead of silently clamping to 0
    two_doors = (
        Opening(id="da", opening_type=OpeningType.DOOR, segment_id="s1", reference_vertex_id="v1", distance_from_ref_m=0.0, width_m=8.0, height_m=2.0),
        Opening(id="db", opening_type=OpeningType.DOOR, segment_id="s3", reference_vertex_id="v3", distance_from_ref_m=0.0, width_m=8.0, height_m=2.0),
    )
    with pytest.raises(TakeoffError):
        calculate_takeoff(_make_rect_room(width=4.0, depth=3.0, openings=two_doors), require_valid=False)

    # 7. LOW #7 & #8 & #9: full tiles no height -> paint=0.0; include_plaster=False KNR -> no dup warning; wallpaper INFO
    rep_ft_noh = calculate_takeoff(
        _make_rect_room(height_m=None),
        profile=TakeoffProfile(
            room_finishes=(RoomFinishSpec(room_id="r1", wall_finish="tiles", tile_height_m=None),)
        ),
    )
    assert rep_ft_noh.rooms[0].tile_wall_area_m2 is None
    assert rep_ft_noh.rooms[0].paint_wall_area_m2 == 0.0

    rep_np = calculate_takeoff(
        _make_rect_room(height_m=2.70, openings=(op_noh,)),
        profile=TakeoffProfile(
            opening_deduction_mode="knr_threshold",
            room_finishes=(RoomFinishSpec(room_id="r1", wall_finish="paint", include_plaster=False),),
        ),
    )
    assert rep_np.rooms[0].plaster_wall_area_m2 == 0.0
    assert [w.code for w in rep_np.warnings].count("OPENING_HEIGHT_UNKNOWN") == 1

    rep_wp = calculate_takeoff(
        _make_rect_room(height_m=2.70),
        profile=TakeoffProfile(
            room_finishes=(RoomFinishSpec(room_id="r1", wall_finish="wallpaper", floor_finish="panels", ceiling_finish="none"),),
        ),
    )
    assert rep_wp.rooms[0].flooring_area_m2 == pytest.approx(12.0)
    assert rep_wp.rooms[0].ceiling_paint_area_m2 == 0.0
    assert any(w.code == "WALL_FINISH_NO_MATERIAL_LINE" for w in rep_wp.warnings)

    # 8. LOW #10: QuantityValue consistency & strict non-bool output DTOs
    with pytest.raises(ValidationError):
        QuantityValue(net=10.0, waste_pct=0.0, gross=None)
    with pytest.raises(ValidationError):
        QuantityValue(net=10.0, waste_pct=10.0, gross=12.0)
    with pytest.raises(ValidationError):
        RoomTakeoff.model_validate(
            {**rep_wp.rooms[0].model_dump(mode="python"), "floor_area_m2": True}
        )

    # Exact norm boundaries: 2.20 / 1.90 / 1.40 / 1.399
    for h, f70, fiso in ((2.20, 1.0, 1.0), (1.90, 0.5, 1.0), (1.40, 0.5, 0.0), (1.399, 0.0, 0.0)):
        ni = calculate_takeoff(_make_rect_room(height_m=h)).rooms[0].norm_indicators
        assert (ni.pn_70_b_02365_factor, ni.pn_iso_9836_factor) == (f70, fiso)
