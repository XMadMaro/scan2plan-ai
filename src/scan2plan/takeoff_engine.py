"""Deterministic Quantity Takeoff engine (v0.9 – TASK 009A).

Reuses ``calculate_apartment_metrics()`` and ``compare_apartments()`` without duplicating geometry
logic or mutating input models. Missing dimensions propagate strictly as ``None``.
"""

from __future__ import annotations

from typing import Literal

from scan2plan.diff_engine import (
    ApartmentDiff,
    ChangeKind,
    OpeningChangeKind,
    OpeningDiff,
    StructuralWarningSeverity,
    WallDiff,
    compare_apartments,
)
from scan2plan.dxf_export import ExportBlockedError
from scan2plan.geometry import (
    LENGTH_EPSILON,
    calculate_apartment_metrics,
    get_room_openings,
    map_segments_to_rooms,
)
from scan2plan.models import (
    Apartment,
    Opening,
    OpeningType,
    Room,
    RoomMetrics,
    StructuralType,
    Wall,
)
from scan2plan.takeoff_models import (
    DemolitionTakeoffItem,
    MaterialSummaryLine,
    NormAreaIndicators,
    QuantityValue,
    RoomFinishSpec,
    RoomTakeoff,
    TakeoffError,
    TakeoffProfile,
    TakeoffReport,
    TakeoffWarning,
    TakeoffWarningSeverity,
)
from scan2plan.validation import report_with_rejected_errors, validate_apartment

_EPS = 1e-9
_NON_TILE_FLOOR_FINISHES = frozenset({"panels", "parquet", "screed", "carpet", "other"})
_PAINT_WALL_FINISHES = frozenset({"paint"})
_STRUCTURAL_RANK: dict[StructuralType, int] = {
    StructuralType.LOAD_BEARING: 3,
    StructuralType.UNKNOWN: 2,
    StructuralType.OTHER: 1,
    StructuralType.PARTITION: 0,
}


def _checked_non_negative(val: float, label: str) -> float:
    """Clamp only floating-point noise around zero; raise on genuinely negative geometry."""
    if abs(val) <= _EPS:
        return 0.0
    if val < -_EPS:
        raise TakeoffError(
            f"Ujemna wartość przedmiarowa ({label}): {val:.4f} – sprawdź poprawność geometrii lub otworów."
        )
    return val


def _sum_complete(values: list[float | None]) -> float | None:
    if any(v is None for v in values):
        return None
    return sum(v for v in values if v is not None)


def _compute_norm_indicators(area_m2: float, height_m: float | None) -> NormAreaIndicators:
    if height_m is None:
        return NormAreaIndicators(
            pn_70_b_02365_factor=None,
            pn_70_b_02365_area_m2=None,
            pn_iso_9836_factor=None,
            pn_iso_9836_area_m2=None,
        )
    if height_m >= 2.20 - _EPS:
        f_pn70 = 1.0
    elif height_m >= 1.40 - _EPS:
        f_pn70 = 0.5
    else:
        f_pn70 = 0.0
    f_iso = 1.0 if height_m >= 1.90 - _EPS else 0.0
    return NormAreaIndicators(
        pn_70_b_02365_factor=f_pn70,
        pn_70_b_02365_area_m2=area_m2 * f_pn70,
        pn_iso_9836_factor=f_iso,
        pn_iso_9836_area_m2=area_m2 * f_iso,
    )


def _warn_missing_opening_heights(
    openings: list[Opening],
    *,
    room_id: str,
    warnings: list[TakeoffWarning],
    seen_warn_keys: set[tuple[str, str]],
    code: str = "OPENING_HEIGHT_UNKNOWN",
) -> None:
    for op in openings:
        if op.height_m is None:
            key = (code, op.id)
            if key in seen_warn_keys:
                continue
            seen_warn_keys.add(key)
            warnings.append(
                TakeoffWarning(
                    code=code,
                    severity="WARNING",
                    message_pl=(
                        f"Otwór '{op.id}' w pomieszczeniu '{room_id}' nie ma podanej wysokości – "
                        "powierzchnia netto robót ściennych pozostaje nieokreślona."
                    ),
                    affected_element_id=op.id,
                )
            )


def _opening_deduction_area(
    openings: list[Opening],
    *,
    band_bottom_m: float,
    band_top_m: float,
    threshold_m2: float | None,
    require_sill_for_windows: bool,
    room_id: str,
    warnings: list[TakeoffWarning],
    seen_warn_keys: set[tuple[str, str]],
    warning_code_missing_sill: str,
    warning_code_missing_height: str,
) -> float | None:
    """Compute exact opening area intersecting ``[band_bottom_m, band_top_m]``.

    Returns ``None`` if any opening lacks required height or (for windows when requested)
    ``sill_height_m``. When ``threshold_m2`` is given, skips openings whose total area
    ``width * height <= threshold_m2``.
    """
    total = 0.0
    band_h = band_top_m - band_bottom_m
    if band_h <= _EPS:
        return 0.0
    for op in openings:
        if op.height_m is None:
            key = (warning_code_missing_height, op.id)
            if key not in seen_warn_keys:
                seen_warn_keys.add(key)
                warnings.append(
                    TakeoffWarning(
                        code=warning_code_missing_height,
                        severity="WARNING",
                        message_pl=(
                            f"Otwór '{op.id}' w pomieszczeniu '{room_id}' nie ma podanej wysokości – "
                            "powierzchnia netto robót ściennych pozostaje nieokreślona."
                        ),
                        affected_element_id=op.id,
                    )
                )
            return None
        full_area = op.width_m * op.height_m
        if threshold_m2 is not None and full_area <= threshold_m2 + _EPS:
            continue
        if op.opening_type == OpeningType.WINDOW:
            if op.sill_height_m is None:
                if require_sill_for_windows:
                    key = (warning_code_missing_sill, op.id)
                    if key not in seen_warn_keys:
                        seen_warn_keys.add(key)
                        warnings.append(
                            TakeoffWarning(
                                code=warning_code_missing_sill,
                                severity="WARNING",
                                message_pl=(
                                    f"Okno '{op.id}' w pomieszczeniu '{room_id}' nie ma wysokości parapetu "
                                    "(sill_height_m) – nie można obliczyć przecięcia z pasem okładziny."
                                ),
                                affected_element_id=op.id,
                            )
                        )
                    return None
                ov_h = min(op.height_m, band_h)
                total += op.width_m * ov_h
                continue
            op_bottom = op.sill_height_m
            op_top = op.sill_height_m + op.height_m
        else:
            op_bottom = 0.0
            op_top = op.height_m
        ov_h = max(0.0, min(op_top, band_top_m) - max(op_bottom, band_bottom_m))
        total += op.width_m * ov_h
    return total


def _compute_baseboard_length(
    room: Room,
    perimeter_m: float,
    openings: list[Opening],
    warnings: list[TakeoffWarning],
) -> float:
    subtract = 0.0
    for op in openings:
        if op.opening_type in (OpeningType.DOOR, OpeningType.PASSAGE):
            subtract += op.width_m
        elif op.opening_type == OpeningType.WINDOW:
            if op.sill_height_m is None:
                warnings.append(
                    TakeoffWarning(
                        code="WINDOW_SILL_HEIGHT_UNKNOWN",
                        severity="WARNING",
                        message_pl=(
                            f"Okno '{op.id}' w pomieszczeniu '{room.name}' nie ma wysokości parapetu "
                            "(sill_height_m) – nie zostało odjęte od długości listew przypodłogowych."
                        ),
                        affected_element_id=op.id,
                    )
                )
            elif op.sill_height_m <= LENGTH_EPSILON:
                subtract += op.width_m
    return _checked_non_negative(perimeter_m - subtract, f"listwy przypodłogowe '{room.id}'")


def _resolve_room_takeoff(
    apartment: Apartment,
    room: Room,
    metrics: RoomMetrics,
    spec: RoomFinishSpec,
    profile: TakeoffProfile,
) -> RoomTakeoff:
    warnings: list[TakeoffWarning] = []
    seen_warn_keys: set[tuple[str, str]] = set()
    openings = get_room_openings(apartment, room)
    height_m = metrics.height_m
    gross_wall = metrics.gross_wall_surface_m2
    threshold = (
        profile.deduction_threshold_m2
        if profile.opening_deduction_mode == "knr_threshold"
        else None
    )

    if height_m is None:
        warnings.append(
            TakeoffWarning(
                code="ROOM_HEIGHT_UNKNOWN",
                severity="WARNING",
                message_pl=(
                    f"Pomieszczenie '{room.name}' nie ma podanej wysokości – kubatura oraz "
                    "powierzchnie ścian (tynk, malowanie, płytki ścienne) pozostają nieokreślone."
                ),
                affected_element_id=room.id,
            )
        )

    if spec.wall_finish in ("wallpaper", "other"):
        warnings.append(
            TakeoffWarning(
                code="WALL_FINISH_NO_MATERIAL_LINE",
                severity="INFO",
                message_pl=(
                    f"Pomieszczenie '{room.name}' ma wykończenie ścian '{spec.wall_finish}', "
                    "dla którego nie generuje się osobnej pozycji farby ani płytek."
                ),
                affected_element_id=room.id,
            )
        )

    net_wall_checked: float | None = (
        _checked_non_negative(metrics.net_wall_surface_m2, f"ściany netto '{room.id}'")
        if metrics.net_wall_surface_m2 is not None
        else None
    )

    plaster_deduction: float | None
    plaster_area: float | None
    if not spec.include_plaster:
        plaster_deduction = metrics.openings_area_m2
        plaster_area = 0.0
    elif height_m is None or gross_wall is None:
        plaster_deduction = metrics.openings_area_m2
        plaster_area = None
    elif profile.opening_deduction_mode == "exact_net":
        plaster_deduction = metrics.openings_area_m2
        if net_wall_checked is None:
            _warn_missing_opening_heights(
                openings,
                room_id=room.id,
                warnings=warnings,
                seen_warn_keys=seen_warn_keys,
            )
        plaster_area = net_wall_checked
    else:
        plaster_deduction = _opening_deduction_area(
            openings,
            band_bottom_m=0.0,
            band_top_m=height_m,
            threshold_m2=threshold,
            require_sill_for_windows=False,
            room_id=room.id,
            warnings=warnings,
            seen_warn_keys=seen_warn_keys,
            warning_code_missing_sill="WINDOW_SILL_HEIGHT_UNKNOWN",
            warning_code_missing_height="OPENING_HEIGHT_UNKNOWN",
        )
        plaster_area = (
            _checked_non_negative(gross_wall - plaster_deduction, f"tynki '{room.id}'")
            if plaster_deduction is not None
            else None
        )

    tile_wall_area: float | None = 0.0
    paint_wall_area: float | None = 0.0
    if spec.wall_finish == "tiles":
        if spec.tile_height_m is None:
            paint_wall_area = 0.0
            if height_m is None or gross_wall is None:
                tile_wall_area = None
            else:
                if net_wall_checked is None:
                    _warn_missing_opening_heights(
                        openings,
                        room_id=room.id,
                        warnings=warnings,
                        seen_warn_keys=seen_warn_keys,
                        code="OPENING_HEIGHT_UNKNOWN_FOR_TILES",
                    )
                tile_wall_area = net_wall_checked
        elif height_m is None or gross_wall is None:
            tile_wall_area = None
            paint_wall_area = None if profile.paint_above_tiles else 0.0
        else:
            tile_band_h = min(spec.tile_height_m, height_m)
            if spec.tile_height_m > height_m + _EPS:
                warnings.append(
                    TakeoffWarning(
                        code="TILE_HEIGHT_EXCEEDS_ROOM",
                        severity="INFO",
                        message_pl=(
                            f"Wysokość płytek ({spec.tile_height_m:.2f} m) w pomieszczeniu "
                            f"'{room.name}' przekracza wysokość stropu ({height_m:.2f} m) – "
                            "przycięto pas do wysokości pomieszczenia."
                        ),
                        affected_element_id=room.id,
                    )
                )
            tile_gross = metrics.perimeter_m * tile_band_h
            tile_ded = _opening_deduction_area(
                openings,
                band_bottom_m=0.0,
                band_top_m=tile_band_h,
                threshold_m2=None,
                require_sill_for_windows=True,
                room_id=room.id,
                warnings=warnings,
                seen_warn_keys=seen_warn_keys,
                warning_code_missing_sill="WINDOW_SILL_HEIGHT_UNKNOWN_FOR_TILES",
                warning_code_missing_height="OPENING_HEIGHT_UNKNOWN_FOR_TILES",
            )
            tile_wall_area = (
                _checked_non_negative(tile_gross - tile_ded, f"płytki ścienne '{room.id}'")
                if tile_ded is not None
                else None
            )

            if profile.paint_above_tiles and tile_band_h < height_m - _EPS:
                upper_gross = metrics.perimeter_m * (height_m - tile_band_h)
                upper_ded = _opening_deduction_area(
                    openings,
                    band_bottom_m=tile_band_h,
                    band_top_m=height_m,
                    threshold_m2=threshold,
                    require_sill_for_windows=True,
                    room_id=room.id,
                    warnings=warnings,
                    seen_warn_keys=seen_warn_keys,
                    warning_code_missing_sill="WINDOW_SILL_HEIGHT_UNKNOWN_FOR_PAINT_BAND",
                    warning_code_missing_height="OPENING_HEIGHT_UNKNOWN_FOR_PAINT_BAND",
                )
                paint_wall_area = (
                    _checked_non_negative(upper_gross - upper_ded, f"malowanie nad płytkami '{room.id}'")
                    if upper_ded is not None
                    else None
                )
            else:
                paint_wall_area = 0.0
    elif spec.wall_finish in _PAINT_WALL_FINISHES:
        if height_m is None or gross_wall is None:
            paint_wall_area = None
        elif profile.opening_deduction_mode == "exact_net":
            if net_wall_checked is None:
                _warn_missing_opening_heights(
                    openings,
                    room_id=room.id,
                    warnings=warnings,
                    seen_warn_keys=seen_warn_keys,
                )
            paint_wall_area = net_wall_checked
        else:
            paint_ded = _opening_deduction_area(
                openings,
                band_bottom_m=0.0,
                band_top_m=height_m,
                threshold_m2=threshold,
                require_sill_for_windows=False,
                room_id=room.id,
                warnings=warnings,
                seen_warn_keys=seen_warn_keys,
                warning_code_missing_sill="WINDOW_SILL_HEIGHT_UNKNOWN",
                warning_code_missing_height="OPENING_HEIGHT_UNKNOWN",
            )
            paint_wall_area = (
                _checked_non_negative(gross_wall - paint_ded, f"malowanie '{room.id}'")
                if paint_ded is not None
                else None
            )

    baseboard_len = (
        _compute_baseboard_length(room, metrics.perimeter_m, openings, warnings)
        if spec.include_baseboard
        else 0.0
    )

    floor_tiles_area = metrics.area_m2 if spec.floor_finish == "tiles" else 0.0
    flooring_area = metrics.area_m2 if spec.floor_finish in _NON_TILE_FLOOR_FINISHES else 0.0
    ceiling_paint_area = (
        metrics.area_m2
        if (profile.include_ceiling_paint and spec.ceiling_finish != "none")
        else 0.0
    )

    return RoomTakeoff(
        room_id=room.id,
        room_name=room.name,
        finish=spec,
        floor_area_m2=metrics.area_m2,
        ceiling_area_flat_m2=metrics.area_m2,
        perimeter_m=metrics.perimeter_m,
        height_m=height_m,
        volume_m3=metrics.volume_m3,
        gross_wall_surface_m2=gross_wall,
        openings_area_m2=metrics.openings_area_m2,
        net_wall_surface_m2=net_wall_checked,
        opening_count=metrics.opening_count,
        plaster_deduction_area_m2=plaster_deduction,
        plaster_wall_area_m2=plaster_area,
        paint_wall_area_m2=paint_wall_area,
        tile_wall_area_m2=tile_wall_area,
        baseboard_length_m=baseboard_len,
        floor_tiles_area_m2=floor_tiles_area,
        flooring_area_m2=flooring_area,
        ceiling_paint_area_m2=ceiling_paint_area,
        norm_indicators=_compute_norm_indicators(metrics.area_m2, height_m),
        warnings=tuple(warnings),
    )


def _wall_uniform_height(apartment: Apartment, wall_id: str | None) -> float | None:
    """Return uniform room height for a wall only when all touching rooms share one known height."""
    if wall_id is None:
        return None
    wall_map: dict[str, Wall] = {w.id: w for w in apartment.walls}
    wall = wall_map.get(wall_id)
    if wall is None:
        return None
    seg_rooms = map_segments_to_rooms(apartment)
    heights: list[float | None] = []
    seen_rooms: set[str] = set()
    for seg_id in wall.face_segment_ids:
        for room in seg_rooms.get(seg_id, []):
            if room.id not in seen_rooms:
                seen_rooms.add(room.id)
                heights.append(room.height_m)
    if not heights or any(h is None for h in heights):
        return None
    first = heights[0]
    assert first is not None
    if all(h is not None and abs(h - first) <= _EPS for h in heights):
        return first
    return None


def _wall_openings(apartment: Apartment, wall_id: str | None) -> list[Opening]:
    if wall_id is None:
        return []
    wall = next((w for w in apartment.walls if w.id == wall_id), None)
    if wall is None:
        return []
    face_ids = set(wall.face_segment_ids)
    seen: set[str] = set()
    matched: list[Opening] = []
    for op in apartment.openings:
        if (op.wall_id == wall.id or op.segment_id in face_ids) and op.id not in seen:
            seen.add(op.id)
            matched.append(op)
    return matched


def _most_conservative_structural_type(candidates: list[StructuralType | None]) -> StructuralType:
    valid = [c for c in candidates if c is not None]
    if not valid:
        return StructuralType.UNKNOWN
    return max(valid, key=lambda st: _STRUCTURAL_RANK[st])


def _max_warning_severity(
    diff: ApartmentDiff,
    element_kind: Literal["wall", "opening"],
    element_ids: set[str],
    codes: tuple[str, ...],
) -> TakeoffWarningSeverity | None:
    if not codes:
        return None
    code_set = set(codes)
    severities = [
        w.severity
        for w in diff.structural_warnings
        if w.element_kind == element_kind and w.element_id in element_ids and w.code in code_set
    ]
    if not severities:
        return None
    if any(s == StructuralWarningSeverity.CRITICAL for s in severities):
        return "CRITICAL"
    if any(s == StructuralWarningSeverity.WARNING for s in severities):
        return "WARNING"
    return "INFO"


def _build_demolition_items(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    warnings: list[TakeoffWarning],
) -> tuple[
    list[DemolitionTakeoffItem],
    float | None,
    float | None,
    float | None,
    float | None,
    float | None,
    float | None,
]:
    items: list[DemolitionTakeoffItem] = []
    demo_lens: list[float | None] = []
    demo_areas: list[float | None] = []
    demo_vols: list[float | None] = []
    add_lens: list[float | None] = []
    add_areas: list[float | None] = []
    add_vols: list[float | None] = []

    def _add_wall_part(
        wd: WallDiff,
        kind: str,
        length: float | None,
        area_fp: float | None,
        apt: Apartment,
        wid: str | None,
        thick: float | None,
        stype: StructuralType,
        *,
        is_partial_modified: bool,
    ) -> None:
        h_m = _wall_uniform_height(apt, wid)
        if h_m is None:
            warnings.append(
                TakeoffWarning(
                    code="WALL_HEIGHT_AMBIGUOUS_FOR_DIFF",
                    severity="WARNING",
                    message_pl=(
                        f"Ściana '{wid or wd.diff_id}' ({kind}): brak jednoznacznej wspólnej wysokości "
                        "przyległych pomieszczeń – objętość i powierzchnia pionowa pozostają nieokreślone."
                    ),
                    affected_element_id=wid,
                )
            )
        wall_ops = [] if is_partial_modified else _wall_openings(apt, wid)
        openings_area: float | None = 0.0
        if wall_ops:
            for op in wall_ops:
                if op.height_m is None:
                    openings_area = None
                    warnings.append(
                        TakeoffWarning(
                            code="OPENING_HEIGHT_UNKNOWN_FOR_DIFF",
                            severity="WARNING",
                            message_pl=(
                                f"Otwór '{op.id}' na ścianie '{wid or wd.diff_id}' nie ma wysokości – "
                                "powierzchnia pionowa i objętość netto ściany pozostają nieokreślone."
                            ),
                            affected_element_id=op.id,
                        )
                    )
                    break
                openings_area = (openings_area or 0.0) + op.width_m * op.height_m
        elif is_partial_modified and (length is not None and length > _EPS):
            warnings.append(
                TakeoffWarning(
                    code="MODIFIED_WALL_VOLUME_GROSS",
                    severity="INFO",
                    message_pl=(
                        f"Fragment zmodyfikowanej ściany '{wid or wd.diff_id}' ({kind}) wyliczono "
                        "jako wartość brutto (bez geometrycznego przecięcia z otworami)."
                    ),
                    affected_element_id=wid,
                )
            )

        area_elev: float | None
        if (
            h_m is None
            or length is None
            or openings_area is None
            or (is_partial_modified and length <= _EPS)
        ):
            area_elev = None
        else:
            area_elev = _checked_non_negative(
                length * h_m - openings_area,
                f"powierzchnia pionowa ściany '{wid or wd.diff_id}'",
            )

        vol: float | None
        if h_m is None or openings_area is None:
            vol = None
        else:
            gross_vol: float | None
            if area_fp is not None:
                gross_vol = area_fp * h_m
            elif thick is not None and length is not None:
                gross_vol = length * thick * h_m
            else:
                gross_vol = None

            if gross_vol is None:
                vol = None
            elif openings_area <= _EPS:
                vol = gross_vol
            elif thick is not None:
                vol = _checked_non_negative(
                    gross_vol - openings_area * thick,
                    f"objętość ściany '{wid or wd.diff_id}'",
                )
            else:
                vol = None
                warnings.append(
                    TakeoffWarning(
                        code="WALL_THICKNESS_UNKNOWN_FOR_DIFF",
                        severity="WARNING",
                        message_pl=(
                            f"Ściana '{wid or wd.diff_id}' ({kind}) ma otwory, ale brak grubości – "
                            "objętość netto pozostaje nieokreślona."
                        ),
                        affected_element_id=wid,
                    )
                )

        elem_ids = {x for x in (wd.baseline_id, wd.target_id, wd.diff_id) if x is not None}
        items.append(
            DemolitionTakeoffItem(
                diff_id=wd.diff_id,
                element_kind="wall",
                change_kind=kind,
                baseline_id=wd.baseline_id,
                target_id=wd.target_id,
                structural_type=stype,
                length_m=length,
                thickness_m=thick,
                height_m=h_m,
                area_footprint_m2=area_fp,
                area_elevation_m2=area_elev,
                volume_m3=vol,
                warning_codes=wd.structural_warning_codes,
                warning_severity=_max_warning_severity(
                    diff, "wall", elem_ids, wd.structural_warning_codes
                ),
            )
        )
        if kind == "removed":
            demo_lens.append(length)
            demo_areas.append(area_fp)
            demo_vols.append(vol)
        else:
            add_lens.append(length)
            add_areas.append(area_fp)
            add_vols.append(vol)

    for wd in diff.walls:
        if wd.change_kind == ChangeKind.REMOVED:
            len_m = (
                wd.geometry_diff.demolished_length_m
                if wd.geometry_diff.demolished_length_m > _EPS
                else wd.length_m.baseline
            )
            area_fp = (
                wd.geometry_diff.demolished_area_m2
                if wd.geometry_diff.demolished_area_m2 is not None
                else wd.footprint_area_m2.baseline
            )
            _add_wall_part(
                wd,
                "removed",
                len_m,
                area_fp,
                baseline,
                wd.baseline_id,
                wd.thickness_m.baseline,
                wd.baseline_structural_type or StructuralType.UNKNOWN,
                is_partial_modified=False,
            )
        elif wd.change_kind == ChangeKind.ADDED:
            len_m = (
                wd.geometry_diff.added_length_m
                if wd.geometry_diff.added_length_m > _EPS
                else wd.length_m.target
            )
            area_fp = (
                wd.geometry_diff.added_area_m2
                if wd.geometry_diff.added_area_m2 is not None
                else wd.footprint_area_m2.target
            )
            _add_wall_part(
                wd,
                "added",
                len_m,
                area_fp,
                target,
                wd.target_id,
                wd.thickness_m.target,
                wd.target_structural_type or StructuralType.UNKNOWN,
                is_partial_modified=False,
            )
        elif wd.change_kind == ChangeKind.MODIFIED:
            if wd.geometry_diff.demolished_length_m > _EPS or (
                wd.geometry_diff.demolished_area_m2 is not None
                and wd.geometry_diff.demolished_area_m2 > _EPS
            ):
                _add_wall_part(
                    wd,
                    "removed",
                    wd.geometry_diff.demolished_length_m,
                    wd.geometry_diff.demolished_area_m2,
                    baseline,
                    wd.baseline_id,
                    wd.thickness_m.baseline,
                    _most_conservative_structural_type(
                        [wd.baseline_structural_type, wd.target_structural_type]
                    ),
                    is_partial_modified=True,
                )
            if wd.geometry_diff.added_length_m > _EPS or (
                wd.geometry_diff.added_area_m2 is not None
                and wd.geometry_diff.added_area_m2 > _EPS
            ):
                _add_wall_part(
                    wd,
                    "added",
                    wd.geometry_diff.added_length_m,
                    wd.geometry_diff.added_area_m2,
                    target,
                    wd.target_id,
                    wd.thickness_m.target,
                    _most_conservative_structural_type(
                        [wd.baseline_structural_type, wd.target_structural_type]
                    ),
                    is_partial_modified=True,
                )

    def _opening_wall_info(apt: Apartment, wall_id: str | None) -> tuple[StructuralType | None, float | None]:
        if wall_id is None:
            return None, None
        for w in apt.walls:
            if w.id == wall_id:
                return w.structural_type, w.thickness_m
        return None, None

    def _add_opening(od: OpeningDiff) -> None:
        if od.change_kind == OpeningChangeKind.BRICKED_UP:
            local_stype, thick = _opening_wall_info(baseline, od.baseline_wall_id)
            host_wid = od.baseline_wall_id
            w_m, h_m, area_e = od.width_m.baseline, od.height_m.baseline, od.area_m2.baseline
        elif od.change_kind == OpeningChangeKind.PIERCED:
            local_stype, thick = _opening_wall_info(target, od.target_wall_id)
            host_wid = od.target_wall_id
            w_m, h_m, area_e = od.width_m.target, od.height_m.target, od.area_m2.target
        else:
            return

        elem_ids = {x for x in (od.baseline_id, od.target_id, od.diff_id) if x is not None}
        candidates: list[StructuralType | None] = [local_stype]
        for wd in diff.walls:
            if host_wid is not None and (wd.baseline_id == host_wid or wd.target_id == host_wid):
                candidates.extend([wd.baseline_structural_type, wd.target_structural_type])
        for sw in diff.structural_warnings:
            if (
                sw.element_kind == "opening"
                and sw.element_id in elem_ids
                and sw.code in od.structural_warning_codes
            ):
                candidates.append(sw.structural_type)
        stype = _most_conservative_structural_type(candidates)

        vol = (area_e * thick) if (area_e is not None and thick is not None) else None
        items.append(
            DemolitionTakeoffItem(
                diff_id=od.diff_id,
                element_kind="opening",
                change_kind=od.change_kind.value,
                baseline_id=od.baseline_id,
                target_id=od.target_id,
                structural_type=stype,
                length_m=w_m,
                thickness_m=thick,
                height_m=h_m,
                area_footprint_m2=None,
                area_elevation_m2=area_e,
                volume_m3=vol,
                warning_codes=od.structural_warning_codes,
                warning_severity=_max_warning_severity(
                    diff, "opening", elem_ids, od.structural_warning_codes
                ),
            )
        )

    for od in diff.openings:
        _add_opening(od)

    demo_len_total = _sum_complete(demo_lens) if demo_lens else 0.0
    demo_area_total = _sum_complete(demo_areas) if demo_areas else 0.0
    demo_vol_total = _sum_complete(demo_vols) if demo_vols else 0.0
    add_len_total = _sum_complete(add_lens) if add_lens else 0.0
    add_area_total = _sum_complete(add_areas) if add_areas else 0.0
    add_vol_total = _sum_complete(add_vols) if add_vols else 0.0
    return (
        items,
        demo_len_total,
        demo_area_total,
        demo_vol_total,
        add_len_total,
        add_area_total,
        add_vol_total,
    )


def calculate_takeoff(
    apartment: Apartment,
    *,
    profile: TakeoffProfile | None = None,
    baseline: Apartment | None = None,
    diff: ApartmentDiff | None = None,
    require_valid: bool = True,
) -> TakeoffReport:
    """Compute a deterministic, pure quantity takeoff report without mutating inputs."""
    active_profile = profile or TakeoffProfile()
    if require_valid:
        report = report_with_rejected_errors(validate_apartment(apartment))
        if not report.is_valid:
            raise ExportBlockedError(
                report,
                "Nie można wyliczyć przedmiaru – model mieszkania zawiera błędy blokujące lub elementy odrzucone.",
            )
        if baseline is not None:
            b_report = report_with_rejected_errors(validate_apartment(baseline))
            if not b_report.is_valid:
                raise ExportBlockedError(
                    b_report,
                    "Nie można wyliczyć przedmiaru rozbiórek – stan bazowy zawiera błędy blokujące lub elementy odrzucone.",
                )

    if diff is not None:
        if baseline is None:
            raise TakeoffError(
                "Przekazano raport różnic 'diff' bez stanu bazowego 'baseline' – "
                "nie można bezpiecznie wyznaczyć wysokości, grubości ani typu konstrukcyjnego ścian."
            )
        if diff.target_project_id != apartment.project_id or diff.target_state != apartment.state:
            raise TakeoffError(
                f"Raport różnic ({diff.target_project_id}, {diff.target_state.value}) "
                f"nie odpowiada bieżącemu modelowi ({apartment.project_id}, {apartment.state.value})."
            )
        if diff.baseline_project_id != baseline.project_id or diff.baseline_state != baseline.state:
            raise TakeoffError(
                f"Raport różnic ({diff.baseline_project_id}, {diff.baseline_state.value}) "
                f"nie odpowiada stanowi bazowemu ({baseline.project_id}, {baseline.state.value})."
            )

    if baseline is not None and diff is None:
        diff = compare_apartments(baseline, apartment)

    metrics = calculate_apartment_metrics(apartment)
    metrics_by_id = {rm.room_id: rm for rm in metrics.rooms}
    spec_by_id = {s.room_id: s for s in active_profile.room_finishes}

    warnings: list[TakeoffWarning] = []
    valid_room_ids = {r.id for r in apartment.rooms}
    for spec in active_profile.room_finishes:
        if spec.room_id not in valid_room_ids:
            warnings.append(
                TakeoffWarning(
                    code="UNKNOWN_ROOM_IN_PROFILE",
                    severity="WARNING",
                    message_pl=(
                        f"Profil wykończeń odwołuje się do nieistniejącego pomieszczenia '{spec.room_id}'."
                    ),
                    affected_element_id=spec.room_id,
                )
            )

    room_takeoffs: list[RoomTakeoff] = []
    for room in apartment.rooms:
        rm = metrics_by_id[room.id]
        spec = spec_by_id.get(room.id) or RoomFinishSpec(
            room_id=room.id,
            include_plaster=active_profile.include_default_plaster,
            include_baseboard=active_profile.include_default_baseboard,
        )
        rt = _resolve_room_takeoff(apartment, room, rm, spec, active_profile)
        room_takeoffs.append(rt)
        warnings.extend(rt.warnings)

    total_floor = sum(rt.floor_area_m2 for rt in room_takeoffs)
    total_ceiling = sum(rt.ceiling_area_flat_m2 for rt in room_takeoffs)
    total_vol = _sum_complete([rt.volume_m3 for rt in room_takeoffs])
    total_gross_wall = _sum_complete([rt.gross_wall_surface_m2 for rt in room_takeoffs])
    total_openings = _sum_complete([rt.openings_area_m2 for rt in room_takeoffs])
    total_net_wall = _sum_complete([rt.net_wall_surface_m2 for rt in room_takeoffs])
    total_plaster = _sum_complete([rt.plaster_wall_area_m2 for rt in room_takeoffs])
    total_paint = _sum_complete([rt.paint_wall_area_m2 for rt in room_takeoffs])
    total_wall_tiles = _sum_complete([rt.tile_wall_area_m2 for rt in room_takeoffs])
    total_floor_tiles = sum(rt.floor_tiles_area_m2 for rt in room_takeoffs)
    total_flooring = sum(rt.flooring_area_m2 for rt in room_takeoffs)
    total_ceiling_paint = sum(rt.ceiling_paint_area_m2 for rt in room_takeoffs)
    total_baseboard = _sum_complete([rt.baseboard_length_m for rt in room_takeoffs])
    total_pn70 = _sum_complete([rt.norm_indicators.pn_70_b_02365_area_m2 for rt in room_takeoffs])
    total_iso = _sum_complete([rt.norm_indicators.pn_iso_9836_area_m2 for rt in room_takeoffs])

    def _missing_rooms(attr: str) -> tuple[str, ...]:
        return tuple(rt.room_id for rt in room_takeoffs if getattr(rt, attr) is None)

    w = active_profile.waste_rates
    materials: list[MaterialSummaryLine] = [
        MaterialSummaryLine(
            line_id="floor_tiles",
            category="floor_tiles",
            label_pl="Płytki podłogowe",
            unit="m2",
            quantity=QuantityValue.from_net(total_floor_tiles, w.tiles_pct),
            is_complete=True,
        ),
        MaterialSummaryLine(
            line_id="flooring",
            category="flooring",
            label_pl="Okładziny podłogowe (panele/parkiet/inne)",
            unit="m2",
            quantity=QuantityValue.from_net(total_flooring, w.flooring_pct),
            is_complete=True,
        ),
        MaterialSummaryLine(
            line_id="ceiling_paint",
            category="ceiling",
            label_pl="Sufity płaskie (malowanie / wykończenie 2.5D)",
            unit="m2",
            quantity=QuantityValue.from_net(total_ceiling_paint, w.ceiling_pct),
            is_complete=True,
            note_pl="Model 2.5D zakłada płaski strop bez skosów i podciągów.",
        ),
        MaterialSummaryLine(
            line_id="wall_plaster",
            category="wall_plaster",
            label_pl="Tynki ścienne",
            unit="m2",
            quantity=QuantityValue.from_net(total_plaster, w.plaster_pct),
            is_complete=total_plaster is not None,
            missing_room_ids=_missing_rooms("plaster_wall_area_m2"),
            note_pl=(
                f"Próg odliczenia KNR: otwory <= {active_profile.deduction_threshold_m2:.2f} m² nieodliczane."
                if active_profile.opening_deduction_mode == "knr_threshold"
                else "Dokładna powierzchnia netto (wszystkie otwory odliczone)."
            ),
        ),
        MaterialSummaryLine(
            line_id="wall_paint",
            category="wall_paint",
            label_pl="Malowanie ścian",
            unit="m2",
            quantity=QuantityValue.from_net(total_paint, w.paint_pct),
            is_complete=total_paint is not None,
            missing_room_ids=_missing_rooms("paint_wall_area_m2"),
        ),
        MaterialSummaryLine(
            line_id="wall_tiles",
            category="wall_tiles",
            label_pl="Płytki ścienne",
            unit="m2",
            quantity=QuantityValue.from_net(total_wall_tiles, w.tiles_pct),
            is_complete=total_wall_tiles is not None,
            missing_room_ids=_missing_rooms("tile_wall_area_m2"),
            note_pl="Otwory zawsze odliczane dokładnie na przecięciu z pasem płytek.",
        ),
        MaterialSummaryLine(
            line_id="baseboard",
            category="baseboard",
            label_pl="Listwy przypodłogowe",
            unit="m",
            quantity=QuantityValue.from_net(total_baseboard, w.baseboards_pct),
            is_complete=total_baseboard is not None,
            missing_room_ids=_missing_rooms("baseboard_length_m"),
        ),
    ]

    demo_items: list[DemolitionTakeoffItem] = []
    demo_len: float | None = None
    demo_area_fp: float | None = None
    demo_vol: float | None = None
    add_len: float | None = None
    add_area_fp: float | None = None
    add_vol: float | None = None
    structural_warnings = ()
    if diff is not None:
        assert baseline is not None
        (
            demo_items,
            demo_len,
            demo_area_fp,
            demo_vol,
            add_len,
            add_area_fp,
            add_vol,
        ) = _build_demolition_items(diff, baseline, apartment, warnings)
        structural_warnings = diff.structural_warnings
        materials.extend(
            [
                MaterialSummaryLine(
                    line_id="demolition_wall",
                    category="demolition_wall",
                    label_pl="Rozbiórki ścian (długość osiowa)",
                    unit="m",
                    quantity=QuantityValue.from_net(demo_len, 0.0),
                    is_complete=demo_len is not None,
                ),
                MaterialSummaryLine(
                    line_id="demolition_wall_volume",
                    category="demolition_wall",
                    label_pl="Rozbiórki ścian (objętość)",
                    unit="m3",
                    quantity=QuantityValue.from_net(demo_vol, 0.0),
                    is_complete=demo_vol is not None,
                    note_pl="Wymaga znanej grubości ściany i jednoznacznej wysokości (otwory odliczone dla pełnych ścian).",
                ),
                MaterialSummaryLine(
                    line_id="new_wall",
                    category="new_wall",
                    label_pl="Nowe ściany (długość osiowa)",
                    unit="m",
                    quantity=QuantityValue.from_net(add_len, 0.0),
                    is_complete=add_len is not None,
                ),
                MaterialSummaryLine(
                    line_id="new_wall_volume",
                    category="new_wall",
                    label_pl="Nowe ściany (objętość)",
                    unit="m3",
                    quantity=QuantityValue.from_net(add_vol, 0.0),
                    is_complete=add_vol is not None,
                ),
                MaterialSummaryLine(
                    line_id="bricked_up_opening",
                    category="bricked_up_opening",
                    label_pl="Zamurowania otworów",
                    unit="pcs",
                    quantity=QuantityValue.from_net(
                        float(sum(1 for it in demo_items if it.change_kind == "bricked_up")), 0.0
                    ),
                    is_complete=True,
                ),
                MaterialSummaryLine(
                    line_id="pierced_opening",
                    category="pierced_opening",
                    label_pl="Wykucia otworów",
                    unit="pcs",
                    quantity=QuantityValue.from_net(
                        float(sum(1 for it in demo_items if it.change_kind == "pierced")), 0.0
                    ),
                    is_complete=True,
                ),
            ]
        )

    return TakeoffReport(
        project_id=apartment.project_id,
        project_name=apartment.name,
        state=apartment.state,
        profile=active_profile,
        has_diff=diff is not None,
        baseline_project_id=diff.baseline_project_id if diff is not None else None,
        room_count=len(room_takeoffs),
        total_floor_area_m2=total_floor,
        total_ceiling_area_flat_m2=total_ceiling,
        total_volume_m3=total_vol,
        total_gross_wall_surface_m2=total_gross_wall,
        total_openings_area_m2=total_openings,
        total_net_wall_surface_m2=total_net_wall,
        total_plaster_wall_area_m2=total_plaster,
        total_paint_wall_area_m2=total_paint,
        total_wall_tiles_area_m2=total_wall_tiles,
        total_floor_tiles_area_m2=total_floor_tiles,
        total_flooring_area_m2=total_flooring,
        total_ceiling_paint_area_m2=total_ceiling_paint,
        total_baseboard_length_m=total_baseboard,
        total_pn_70_b_02365_area_m2=total_pn70,
        total_pn_iso_9836_area_m2=total_iso,
        total_demolished_wall_length_m=demo_len,
        total_demolished_wall_area_footprint_m2=demo_area_fp,
        total_demolished_wall_volume_m3=demo_vol,
        total_added_wall_length_m=add_len,
        total_added_wall_area_footprint_m2=add_area_fp,
        total_added_wall_volume_m3=add_vol,
        rooms=tuple(room_takeoffs),
        materials=tuple(materials),
        demolition_and_new=tuple(demo_items),
        warnings=tuple(warnings),
        structural_warnings=structural_warnings,
    )
