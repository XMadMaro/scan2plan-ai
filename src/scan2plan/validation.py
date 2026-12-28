"""Validation engine for Scan2Plan AI apartment models (v0.1 – v0.3)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from scan2plan.calibration import (
    CALIBRATION_EPSILON,
    UNTRUSTED_CALIBRATION_SOURCES,
    UNTRUSTED_CALIBRATION_STATUSES,
    CalibrationError,
    _detect_anisotropy,
    _segment_direction_deg,
    underlay_to_model,
)
from scan2plan.geometry import (
    LENGTH_EPSILON,
    WALL_THICKNESS_TOLERANCE_M,
    GeometryError,
    RoomPolygon,
    build_room_polygon,
    build_wall_geometry,
    calculate_distance,
    check_rooms_overlap,
    check_rooms_shared_edges,
    check_wall_room_overlap,
    get_shared_wall_for_opening,
    map_segments_to_rooms,
    project_opening_to_opposite_face,
    shared_room_boundary_covered_by_passages,
    validate_room_polygon,
)
from scan2plan.models import (
    Apartment,
    BoundarySegment,
    MeasurementSource,
    Opening,
    Room,
    StructuralType,
    UnderlayFormat,
    UnderlayReference,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
    VerificationStatus,
    Vertex,
    Wall,
)

SUPPORTED_SCHEMA_VERSIONS = frozenset({"1.0", "1.1", "1.2"})

ESTIMATED_SOURCES = frozenset(
    {
        MeasurementSource.AI_ESTIMATION,
        MeasurementSource.VIDEO_ESTIMATION,
    }
)
UNVERIFIED_STATUSES = frozenset(
    {
        VerificationStatus.UNKNOWN,
        VerificationStatus.UNVERIFIED,
    }
)


def _check_uncertainty(
    uncertainty_m: float | None,
    element_id: str,
    label: str,
    issues: list[ValidationIssue],
) -> None:
    if uncertainty_m is None:
        return
    if not math.isfinite(uncertainty_m) or uncertainty_m < 0.0:
        issues.append(
            ValidationIssue(
                code="INVALID_UNCERTAINTY",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieprawidłowa niepewność pomiarowa ({uncertainty_m} m) dla {label} "
                    f"'{element_id}'. Musi być liczbą skończoną i nieujemną."
                ),
                affected_element_id=element_id,
            )
        )


def _validate_openings(
    apartment: Apartment,
    segments_by_id: dict[str, BoundarySegment],
    vertices_by_id: dict[str, Vertex],
    walls_by_id: dict[str, Wall],
    rooms_by_id: dict[str, Room],
    seg_to_rooms: dict[str, list[Room]],
    seen_global_ids: dict[str, str],
    issues: list[ValidationIssue],
) -> None:
    seen_opening_ids: set[str] = set()
    # Map segment_id -> list of (start_pos_from_seg_start, end_pos_from_seg_start, opening_id)
    intervals_by_segment: dict[str, list[tuple[float, float, str]]] = {}

    for op in apartment.openings:
        if op.id in seen_opening_ids:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_OPENING_ID",
                    severity=ValidationSeverity.ERROR,
                    message=f"Powtarzający się identyfikator otworu: '{op.id}'.",
                    affected_element_id=op.id,
                )
            )
        elif op.id in seen_global_ids:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_ELEMENT_ID",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Identyfikator otworu '{op.id}' koliduje z istniejącym elementem "
                        f"typu '{seen_global_ids[op.id]}'."
                    ),
                    affected_element_id=op.id,
                )
            )
        else:
            seen_opening_ids.add(op.id)
            seen_global_ids[op.id] = "opening"

        _check_uncertainty(op.uncertainty_m, op.id, "otworu", issues)

        if op.status == VerificationStatus.REJECTED:
            issues.append(
                ValidationIssue(
                    code="REJECTED_ELEMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Otwór '{op.id}' ma status odrzucony ('rejected').",
                    affected_element_id=op.id,
                )
            )
        elif op.status == VerificationStatus.ESTIMATED or op.source in ESTIMATED_SOURCES:
            issues.append(
                ValidationIssue(
                    code="ESTIMATED_MEASUREMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Otwór '{op.id}' zawiera dane szacunkowe.",
                    affected_element_id=op.id,
                )
            )
        elif op.status in UNVERIFIED_STATUSES:
            issues.append(
                ValidationIssue(
                    code="UNVERIFIED_DATA",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Otwór '{op.id}' ma status niezweryfikowany ('{op.status.value}')."
                    ),
                    affected_element_id=op.id,
                )
            )

        if op.wall_id is not None:
            if op.wall_id not in walls_by_id:
                issues.append(
                    ValidationIssue(
                        code="MISSING_WALL_REFERENCE",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Otwór '{op.id}' odwołuje się do nieistniejącej ściany '{op.wall_id}'."
                        ),
                        affected_element_id=op.id,
                    )
                )
            elif op.segment_id not in walls_by_id[op.wall_id].face_segment_ids:
                issues.append(
                    ValidationIssue(
                        code="OPENING_WALL_MISMATCH",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Otwór '{op.id}' na odcinku '{op.segment_id}' odwołuje się do "
                            f"niepowiązanej ściany '{op.wall_id}'."
                        ),
                        affected_element_id=op.id,
                    )
                )

        for conn_room_id in op.connects_room_ids:
            if conn_room_id not in rooms_by_id:
                issues.append(
                    ValidationIssue(
                        code="MISSING_ROOM_REFERENCE",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Otwór '{op.id}' odwołuje się do nieistniejącego pomieszczenia "
                            f"'{conn_room_id}'."
                        ),
                        affected_element_id=op.id,
                    )
                )

        # Dimension validity
        dim_valid = True
        if not math.isfinite(op.width_m) or op.width_m <= 0.0:
            dim_valid = False
            issues.append(
                ValidationIssue(
                    code="INVALID_OPENING_DIMENSION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Szerokość otworu '{op.id}' musi być dodatnią liczbą skończoną "
                        f"(podano {op.width_m} m)."
                    ),
                    affected_element_id=op.id,
                )
            )
        if not math.isfinite(op.distance_from_ref_m) or op.distance_from_ref_m < 0.0:
            dim_valid = False
            issues.append(
                ValidationIssue(
                    code="INVALID_OPENING_DIMENSION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Odległość otworu '{op.id}' od narożnika referencyjnego musi być "
                        f"nieujemną liczbą skończoną (podano {op.distance_from_ref_m} m)."
                    ),
                    affected_element_id=op.id,
                )
            )

        if op.sill_height_m is not None:
            if not math.isfinite(op.sill_height_m) or op.sill_height_m < 0.0:
                issues.append(
                    ValidationIssue(
                        code="INVALID_OPENING_DIMENSION",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Wysokość parapetu otworu '{op.id}' musi być nieujemną liczbą "
                            f"skończoną (podano {op.sill_height_m} m)."
                        ),
                        affected_element_id=op.id,
                    )
                )

        if op.height_m is None:
            issues.append(
                ValidationIssue(
                    code="MISSING_OPENING_HEIGHT",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Brak wysokości dla otworu '{op.id}'. Powierzchnia ścian netto "
                        f"dla powiązanego pomieszczenia pozostanie nieokreślona (null)."
                    ),
                    affected_element_id=op.id,
                )
            )
        elif not math.isfinite(op.height_m) or op.height_m <= 0.0:
            issues.append(
                ValidationIssue(
                    code="INVALID_OPENING_DIMENSION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Wysokość otworu '{op.id}' musi być dodatnią liczbą skończoną "
                        f"(podano {op.height_m} m)."
                    ),
                    affected_element_id=op.id,
                )
            )

        seg = segments_by_id.get(op.segment_id)
        if seg is None:
            issues.append(
                ValidationIssue(
                    code="MISSING_SEGMENT_REFERENCE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Otwór '{op.id}' odwołuje się do nieistniejącego odcinka "
                        f"'{op.segment_id}'."
                    ),
                    affected_element_id=op.id,
                )
            )
            continue

        if not seg_to_rooms.get(seg.id):
            issues.append(
                ValidationIssue(
                    code="OPENING_ON_UNUSED_SEGMENT",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Otwór '{op.id}' został umieszczony na odcinku '{seg.id}', "
                        f"który nie należy do obrysu żadnego pomieszczenia."
                    ),
                    affected_element_id=op.id,
                )
            )

        if op.reference_vertex_id not in (seg.start_vertex_id, seg.end_vertex_id):
            issues.append(
                ValidationIssue(
                    code="INVALID_OPENING_REFERENCE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Narożnik referencyjny '{op.reference_vertex_id}' otworu '{op.id}' "
                        f"nie należy do odcinka '{seg.id}'."
                    ),
                    affected_element_id=op.id,
                )
            )
            continue

        # Collect all parent rooms affected (including opposite room if opening traverses 2-face wall)
        affected_rooms: list[Room] = list(seg_to_rooms.get(seg.id, []))
        shared_wall = get_shared_wall_for_opening(apartment, op)
        if shared_wall is not None:
            opp_seg_id = (
                shared_wall.face_segment_ids[1]
                if shared_wall.face_segment_ids[0] == seg.id
                else shared_wall.face_segment_ids[0]
            )
            for opp_room in seg_to_rooms.get(opp_seg_id, []):
                if opp_room not in affected_rooms:
                    affected_rooms.append(opp_room)

        # Also include opposite rooms touching the same zero-gap flush seam when walls=()
        if shared_wall is None:
            op_sv = vertices_by_id.get(seg.start_vertex_id)
            op_ev = vertices_by_id.get(seg.end_vertex_id)
            if op_sv is not None and op_ev is not None:
                op_ax = op_ev.x - op_sv.x
                op_ay = op_ev.y - op_sv.y
                op_len2 = op_ax * op_ax + op_ay * op_ay
                if op_len2 > LENGTH_EPSILON * LENGTH_EPSILON:
                    op_len = math.sqrt(op_len2)
                    ux, uy = op_ax / op_len, op_ay / op_len
                    for other_room in apartment.rooms:
                        if other_room in affected_rooms:
                            continue
                        rn = len(other_room.vertex_ids)
                        for idx in range(rn):
                            ov1 = vertices_by_id.get(other_room.vertex_ids[idx])
                            ov2 = vertices_by_id.get(other_room.vertex_ids[(idx + 1) % rn])
                            if ov1 is None or ov2 is None:
                                continue
                            # Check collinearity (perpendicular distance <= LENGTH_EPSILON) and positive overlap
                            d1 = abs((ov1.x - op_sv.x) * uy - (ov1.y - op_sv.y) * ux)
                            d2 = abs((ov2.x - op_sv.x) * uy - (ov2.y - op_sv.y) * ux)
                            if d1 <= LENGTH_EPSILON and d2 <= LENGTH_EPSILON:
                                t_a = (ov1.x - op_sv.x) * ux + (ov1.y - op_sv.y) * uy
                                t_b = (ov2.x - op_sv.x) * ux + (ov2.y - op_sv.y) * uy
                                if min(op_len, max(t_a, t_b)) - max(0.0, min(t_a, t_b)) > LENGTH_EPSILON:
                                    affected_rooms.append(other_room)
                                    break

        affected_room_ids = {r.id for r in affected_rooms}
        if affected_room_ids:
            if len(set(op.connects_room_ids)) != len(op.connects_room_ids):
                issues.append(
                    ValidationIssue(
                        code="OPENING_ROOM_MISMATCH",
                        severity=ValidationSeverity.ERROR,
                        message=f"Otwór '{op.id}' powtarza ten sam identyfikator pomieszczenia w 'connects_room_ids'.",
                        affected_element_id=op.id,
                    )
                )
            elif len(affected_room_ids) == 1 and op.connects_room_ids:
                issues.append(
                    ValidationIssue(
                        code="OPENING_ROOM_MISMATCH",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Otwór '{op.id}' na ścianie zewnętrznej jednego pomieszczenia "
                            f"nie może deklarować połączenia w 'connects_room_ids'."
                        ),
                        affected_element_id=op.id,
                    )
                )
            for conn_room_id in op.connects_room_ids:
                if conn_room_id in rooms_by_id and conn_room_id not in affected_room_ids:
                    issues.append(
                        ValidationIssue(
                            code="OPENING_ROOM_MISMATCH",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Otwór '{op.id}' deklaruje połączenie z pomieszczeniem "
                                f"'{conn_room_id}', które nie przylega do odcinka '{seg.id}' "
                                f"ani powiązanej ściany."
                            ),
                            affected_element_id=op.id,
                        )
                    )

        # Check height against all affected rooms
        if op.height_m is not None and math.isfinite(op.height_m) and op.height_m > 0.0:
            sill = (
                op.sill_height_m
                if (
                    op.sill_height_m is not None
                    and math.isfinite(op.sill_height_m)
                    and op.sill_height_m >= 0.0
                )
                else 0.0
            )
            for parent_room in affected_rooms:
                if (
                    parent_room.height_m is not None
                    and math.isfinite(parent_room.height_m)
                    and parent_room.height_m > 0.0
                    and (sill + op.height_m) > parent_room.height_m + LENGTH_EPSILON
                ):
                    issues.append(
                        ValidationIssue(
                            code="OPENING_EXCEEDS_ROOM_HEIGHT",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Otwór '{op.id}' (parapet {sill:.2f} m + wysokość {op.height_m:.2f} m) "
                                f"przekracza wysokość pomieszczenia '{parent_room.id}' "
                                f"({parent_room.height_m:.2f} m)."
                            ),
                            affected_element_id=op.id,
                        )
                    )

        start_v = vertices_by_id.get(seg.start_vertex_id)
        end_v = vertices_by_id.get(seg.end_vertex_id)
        if not dim_valid or start_v is None or end_v is None:
            continue
        if not (
            math.isfinite(start_v.x)
            and math.isfinite(start_v.y)
            and math.isfinite(end_v.x)
            and math.isfinite(end_v.y)
        ):
            continue

        seg_length = calculate_distance(start_v, end_v)
        if seg_length <= LENGTH_EPSILON:
            continue

        if op.distance_from_ref_m + op.width_m > seg_length + LENGTH_EPSILON:
            issues.append(
                ValidationIssue(
                    code="OPENING_OUT_OF_BOUNDS",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Otwór '{op.id}' (odległość {op.distance_from_ref_m:.3f} m + szerokość "
                        f"{op.width_m:.3f} m) wykracza poza długość odcinka '{seg.id}' "
                        f"({seg_length:.3f} m)."
                    ),
                    affected_element_id=op.id,
                )
            )
            continue

        if op.reference_vertex_id == seg.start_vertex_id:
            t0 = op.distance_from_ref_m
            t1 = op.distance_from_ref_m + op.width_m
        else:
            t1 = seg_length - op.distance_from_ref_m
            t0 = t1 - op.width_m

        intervals_by_segment.setdefault(seg.id, []).append((t0, t1, op.id))

        # Validate & reserve projected interval on opposite face of a 2-face shared wall
        if shared_wall is not None and shared_wall.id in walls_by_id:
            try:
                opp_seg, _, _, opp_t0, opp_t1, opp_len = project_opening_to_opposite_face(
                    apartment, op, shared_wall
                )
            except GeometryError as exc:
                issues.append(
                    ValidationIssue(
                        code="OPENING_OUT_OF_BOUNDS_OPPOSITE_FACE",
                        severity=ValidationSeverity.ERROR,
                        message=str(exc),
                        affected_element_id=op.id,
                    )
                )
            else:
                if opp_t0 < -LENGTH_EPSILON or opp_t1 > opp_len + LENGTH_EPSILON:
                    issues.append(
                        ValidationIssue(
                            code="OPENING_OUT_OF_BOUNDS_OPPOSITE_FACE",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Otwór '{op.id}' na ścianie wspólnej '{shared_wall.id}' "
                                f"wykracza poza długość przeciwległego lica '{opp_seg.id}'."
                            ),
                            affected_element_id=op.id,
                        )
                    )
                else:
                    intervals_by_segment.setdefault(opp_seg.id, []).append((opp_t0, opp_t1, op.id))

    # Full sweep-line overlap check per segment tracking running maximum end
    for seg_id, intervals in intervals_by_segment.items():
        intervals.sort(key=lambda item: (item[0], item[1]))
        if not intervals:
            continue
        max_end, max_id = intervals[0][1], intervals[0][2]
        for t0, t1, op_id in intervals[1:]:
            if t0 < max_end - LENGTH_EPSILON:
                issues.append(
                    ValidationIssue(
                        code="OVERLAPPING_OPENINGS",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Otwory '{max_id}' i '{op_id}' na odcinku '{seg_id}' nakładają się."
                        ),
                        affected_element_id=op_id,
                    )
                )
            if t1 > max_end:
                max_end, max_id = t1, op_id


def _validate_walls(
    apartment: Apartment,
    segments_by_id: dict[str, BoundarySegment],
    seg_to_rooms: dict[str, list[Room]],
    valid_room_polygons: list[RoomPolygon],
    seen_global_ids: dict[str, str],
    issues: list[ValidationIssue],
) -> dict[str, Wall]:
    walls_by_id: dict[str, Wall] = {}
    used_face_seg_ids: dict[str, str] = {}

    for wall in apartment.walls:
        if wall.id in walls_by_id:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_WALL_ID",
                    severity=ValidationSeverity.ERROR,
                    message=f"Powtarzający się identyfikator ściany: '{wall.id}'.",
                    affected_element_id=wall.id,
                )
            )
        elif wall.id in seen_global_ids:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_ELEMENT_ID",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Identyfikator ściany '{wall.id}' koliduje z istniejącym elementem "
                        f"typu '{seen_global_ids[wall.id]}'."
                    ),
                    affected_element_id=wall.id,
                )
            )
        else:
            walls_by_id[wall.id] = wall
            seen_global_ids[wall.id] = "wall"

        _check_uncertainty(wall.uncertainty_m, wall.id, "ściany", issues)

        # Validate explicit axis endpoints (NaN/Inf or incomplete axis)
        if (wall.axis_start is None) != (wall.axis_end is None):
            issues.append(
                ValidationIssue(
                    code="INCOMPLETE_WALL_AXIS",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Ściana '{wall.id}' ma określony tylko jeden koniec osi "
                        f"(podaj oba: axis_start i axis_end, albo oba jako null)."
                    ),
                    affected_element_id=wall.id,
                )
            )
        for pt_label, pt in (("axis_start", wall.axis_start), ("axis_end", wall.axis_end)):
            if pt is not None and not (math.isfinite(pt.x) and math.isfinite(pt.y)):
                issues.append(
                    ValidationIssue(
                        code="NON_FINITE_COORDINATE",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Ściana '{wall.id}' posiada nieskończone lub nieokreślone "
                            f"współrzędne w '{pt_label}' ({pt.x}, {pt.y})."
                        ),
                        affected_element_id=wall.id,
                    )
                )

        if wall.thickness_m is None:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_WALL_THICKNESS",
                    severity=ValidationSeverity.WARNING,
                    message=f"Nieznana grubość fizycznej ściany '{wall.id}' (wartość null).",
                    affected_element_id=wall.id,
                )
            )
        elif not math.isfinite(wall.thickness_m) or wall.thickness_m <= 0.0:
            issues.append(
                ValidationIssue(
                    code="INVALID_WALL_THICKNESS",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Nieprawidłowa grubość fizycznej ściany '{wall.id}': {wall.thickness_m} m. "
                        f"Grubość musi być dodatnią liczbą skończoną lub null."
                    ),
                    affected_element_id=wall.id,
                )
            )

        if wall.structural_type == StructuralType.UNKNOWN:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_STRUCTURAL_TYPE",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Nieznana funkcja konstrukcyjna ściany '{wall.id}' ('unknown'). "
                        f"Wymagana weryfikacja przed pracami konstrukcyjnymi."
                    ),
                    affected_element_id=wall.id,
                )
            )

        if wall.status == VerificationStatus.REJECTED:
            issues.append(
                ValidationIssue(
                    code="REJECTED_ELEMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Ściana '{wall.id}' ma status odrzucony ('rejected').",
                    affected_element_id=wall.id,
                )
            )
        elif wall.status == VerificationStatus.ESTIMATED or wall.source in ESTIMATED_SOURCES:
            issues.append(
                ValidationIssue(
                    code="ESTIMATED_MEASUREMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Ściana '{wall.id}' zawiera dane szacunkowe.",
                    affected_element_id=wall.id,
                )
            )
        elif wall.status in UNVERIFIED_STATUSES:
            issues.append(
                ValidationIssue(
                    code="UNVERIFIED_DATA",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Ściana '{wall.id}' ma status niezweryfikowany ('{wall.status.value}')."
                    ),
                    affected_element_id=wall.id,
                )
            )

        if len(wall.face_segment_ids) not in (1, 2):
            issues.append(
                ValidationIssue(
                    code="INVALID_WALL_FACES",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Ściana '{wall.id}' musi posiadać 1 (zewnętrzna) lub 2 (wspólna) "
                        f"odcinki licowe (podano {len(wall.face_segment_ids)})."
                    ),
                    affected_element_id=wall.id,
                )
            )
            continue

        if len(set(wall.face_segment_ids)) != len(wall.face_segment_ids):
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_WALL_FACE_REFERENCE",
                    severity=ValidationSeverity.ERROR,
                    message=f"Ściana '{wall.id}' powtarza ten sam odcinek licowy.",
                    affected_element_id=wall.id,
                )
            )
            continue

        faces_ok = True
        for seg_id in wall.face_segment_ids:
            if seg_id not in segments_by_id:
                faces_ok = False
                issues.append(
                    ValidationIssue(
                        code="MISSING_SEGMENT_REFERENCE",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Ściana '{wall.id}' odwołuje się do nieistniejącego odcinka "
                            f"'{seg_id}'."
                        ),
                        affected_element_id=wall.id,
                    )
                )
            elif seg_id in used_face_seg_ids:
                faces_ok = False
                issues.append(
                    ValidationIssue(
                        code="DUPLICATE_WALL_FACE_REFERENCE",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Odcinek licowy '{seg_id}' w ścianie '{wall.id}' jest już "
                            f"przypisany do ściany '{used_face_seg_ids[seg_id]}'."
                        ),
                        affected_element_id=wall.id,
                    )
                )
            else:
                used_face_seg_ids[seg_id] = wall.id
                if not seg_to_rooms.get(seg_id):
                    faces_ok = False
                    issues.append(
                        ValidationIssue(
                            code="WALL_ON_UNUSED_SEGMENT",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Ściana '{wall.id}' odwołuje się do odcinka '{seg_id}', "
                                f"który nie należy do obrysu żadnego pomieszczenia."
                            ),
                            affected_element_id=wall.id,
                        )
                    )

        if not faces_ok:
            continue

        for seg_id in wall.face_segment_ids:
            face_seg = segments_by_id[seg_id]
            if (
                face_seg.structural_type != StructuralType.UNKNOWN
                and wall.structural_type != StructuralType.UNKNOWN
                and face_seg.structural_type != wall.structural_type
            ):
                issues.append(
                    ValidationIssue(
                        code="WALL_SEGMENT_CONTRADICTION",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Sprzeczna funkcja konstrukcyjna między ścianą '{wall.id}' "
                            f"('{wall.structural_type.value}') a jej licem '{seg_id}' "
                            f"('{face_seg.structural_type.value}')."
                        ),
                        affected_element_id=wall.id,
                    )
                )
            if (
                face_seg.thickness_m is not None
                and wall.thickness_m is not None
                and math.isfinite(face_seg.thickness_m)
                and math.isfinite(wall.thickness_m)
                and abs(face_seg.thickness_m - wall.thickness_m) > LENGTH_EPSILON
            ):
                issues.append(
                    ValidationIssue(
                        code="WALL_SEGMENT_CONTRADICTION",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Sprzeczna grubość między ścianą '{wall.id}' "
                            f"({wall.thickness_m:.3f} m) a jej licem '{seg_id}' "
                            f"({face_seg.thickness_m:.3f} m)."
                        ),
                        affected_element_id=wall.id,
                    )
                )

        # Shared 2-face wall must separate two distinct rooms
        if len(wall.face_segment_ids) == 2:
            rooms_a = {r.id for r in seg_to_rooms.get(wall.face_segment_ids[0], [])}
            rooms_b = {r.id for r in seg_to_rooms.get(wall.face_segment_ids[1], [])}
            if rooms_a and rooms_b and rooms_a == rooms_b:
                issues.append(
                    ValidationIssue(
                        code="SAME_ROOM_SHARED_WALL",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Wspólna ściana '{wall.id}' łączy dwa odcinki tego samego "
                            f"pomieszczenia ({next(iter(rooms_a))})."
                        ),
                        affected_element_id=wall.id,
                    )
                )
                continue

        if wall.thickness_m is not None and (
            not math.isfinite(wall.thickness_m) or wall.thickness_m <= 0.0
        ):
            continue

        try:
            wall_geom = build_wall_geometry(apartment, wall)
        except GeometryError as exc:
            msg = str(exc)
            low = msg.lower()
            if "nie pokrywają się" in low or "rozłączne" in low:
                code = "DISJOINT_WALL_FACES"
            elif "zerowa grubość" in low:
                code = "ZERO_GAP_FOR_THICK_WALL"
            else:
                code = "INVALID_WALL_GEOMETRY"
            issues.append(
                ValidationIssue(
                    code=code,
                    severity=ValidationSeverity.ERROR,
                    message=msg,
                    affected_element_id=wall.id,
                )
            )
            continue

        if len(wall.face_segment_ids) == 2:
            if wall_geom.min_gap_m is not None and wall_geom.min_gap_m <= LENGTH_EPSILON:
                issues.append(
                    ValidationIssue(
                        code="ZERO_GAP_FOR_THICK_WALL",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Lica wspólnej ściany '{wall.id}' stykają się bez niezerowej "
                            f"grubości fizycznej (min. odstęp {wall_geom.min_gap_m:.4f} m)."
                        ),
                        affected_element_id=wall.id,
                    )
                )
            elif (
                wall.thickness_m is not None
                and wall_geom.measured_gap_m is not None
            ):
                tol = max(WALL_THICKNESS_TOLERANCE_M, wall.uncertainty_m or 0.0)
                if abs(wall_geom.measured_gap_m - wall.thickness_m) > tol:
                    issues.append(
                        ValidationIssue(
                            code="WALL_THICKNESS_MISMATCH",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Niezgodność grubości ściany '{wall.id}': zadeklarowano "
                                f"{wall.thickness_m:.3f} m, natomiast zmierzona odległość między "
                                f"licami w strefie pokrycia wynosi {wall_geom.measured_gap_m:.3f} m "
                                f"(tolerancja {tol:.3f} m)."
                            ),
                            affected_element_id=wall.id,
                        )
                    )

        if valid_room_polygons and wall_geom.polygon_coordinates is not None:
            for room_id, inter_area in check_wall_room_overlap(wall_geom, valid_room_polygons):
                issues.append(
                    ValidationIssue(
                        code="WALL_OVERLAPS_ROOM",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Geometria ściany '{wall.id}' nakłada się na wnętrze pomieszczenia "
                            f"'{room_id}' (część wspólna {inter_area:.4f} m²)."
                        ),
                        affected_element_id=wall.id,
                    )
                )

    return walls_by_id


def _validate_underlay(
    underlay: UnderlayReference | None,
    seen_global_ids: dict[str, str],
    issues: list[ValidationIssue],
) -> None:
    if underlay is None:
        return

    if underlay.id in seen_global_ids:
        issues.append(
            ValidationIssue(
                code="DUPLICATE_ELEMENT_ID",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Identyfikator podkładu '{underlay.id}' koliduje z istniejącym elementem "
                    f"typu '{seen_global_ids[underlay.id]}'."
                ),
                affected_element_id=underlay.id,
            )
        )
    else:
        seen_global_ids[underlay.id] = "underlay"

    if underlay.render_image_path is not None and not underlay.render_image_path.strip():
        issues.append(
            ValidationIssue(
                code="INVALID_UNDERLAY_PATH",
                severity=ValidationSeverity.ERROR,
                message=f"Ścieżka renderowanego obrazu podkładu '{underlay.id}' nie może być pusta.",
                affected_element_id=underlay.id,
            )
        )
    if underlay.dxf_layer_filter is not None and not underlay.dxf_layer_filter.strip():
        issues.append(
            ValidationIssue(
                code="INVALID_UNDERLAY_PATH",
                severity=ValidationSeverity.ERROR,
                message=f"Nazwa filtra warstwy DXF podkładu '{underlay.id}' nie może być pusta.",
                affected_element_id=underlay.id,
            )
        )

    digest = underlay.source_sha256.strip().lower()
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        issues.append(
            ValidationIssue(
                code="INVALID_UNDERLAY_HASH",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieprawidłowy skrót SHA-256 podkładu '{underlay.id}': '{underlay.source_sha256}'."
                ),
                affected_element_id=underlay.id,
            )
        )

    if (
        not math.isfinite(underlay.width_units)
        or not math.isfinite(underlay.height_units)
        or underlay.width_units <= 0.0
        or underlay.height_units <= 0.0
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_UNDERLAY_DIMENSIONS",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieprawidłowe wymiary podkładu '{underlay.id}': "
                    f"{underlay.width_units}x{underlay.height_units}."
                ),
                affected_element_id=underlay.id,
            )
        )

    if underlay.pdf_page_width_pt is not None and (
        not math.isfinite(underlay.pdf_page_width_pt) or underlay.pdf_page_width_pt <= 0.0
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_UNDERLAY_DIMENSIONS",
                severity=ValidationSeverity.ERROR,
                message=f"Nieprawidłowa szerokość strony PDF podkładu '{underlay.id}': {underlay.pdf_page_width_pt}.",
                affected_element_id=underlay.id,
            )
        )
    if underlay.pdf_page_height_pt is not None and (
        not math.isfinite(underlay.pdf_page_height_pt) or underlay.pdf_page_height_pt <= 0.0
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_UNDERLAY_DIMENSIONS",
                severity=ValidationSeverity.ERROR,
                message=f"Nieprawidłowa wysokość strony PDF podkładu '{underlay.id}': {underlay.pdf_page_height_pt}.",
                affected_element_id=underlay.id,
            )
        )

    if underlay.source_format == UnderlayFormat.PDF:
        if underlay.pdf_page is None or underlay.pdf_page < 1:
            issues.append(
                ValidationIssue(
                    code="INVALID_UNDERLAY_DIMENSIONS",
                    severity=ValidationSeverity.ERROR,
                    message=f"Nieprawidłowy numer strony PDF dla podkładu '{underlay.id}'.",
                    affected_element_id=underlay.id,
                )
            )
        elif underlay.pdf_page_count is not None and underlay.pdf_page > underlay.pdf_page_count:
            issues.append(
                ValidationIssue(
                    code="INVALID_UNDERLAY_DIMENSIONS",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Strona PDF {underlay.pdf_page} wykracza poza liczbę stron "
                        f"({underlay.pdf_page_count}) podkładu '{underlay.id}'."
                    ),
                    affected_element_id=underlay.id,
                )
            )
        if underlay.pdf_dpi is not None and (
            not math.isfinite(underlay.pdf_dpi) or underlay.pdf_dpi <= 0.0
        ):
            issues.append(
                ValidationIssue(
                    code="INVALID_UNDERLAY_DIMENSIONS",
                    severity=ValidationSeverity.ERROR,
                    message=f"Nieprawidłowe DPI podkładu '{underlay.id}': {underlay.pdf_dpi}.",
                    affected_element_id=underlay.id,
                )
            )

    issues.append(
        ValidationIssue(
            code="ARCHIVAL_UNDERLAY_SOURCE",
            severity=ValidationSeverity.INFO,
            message=(
                f"Model wykorzystuje podkład archiwalny '{underlay.id}' ({underlay.source_format.value}). "
                f"Geometria wymaga weryfikacji pomiarami terenowymi."
            ),
            affected_element_id=underlay.id,
        )
    )

    if underlay.calibration is None:
        if underlay.source_format == UnderlayFormat.DXF and underlay.dxf_units_code == 0:
            issues.append(
                ValidationIssue(
                    code="UNDERLAY_UNITLESS_DXF",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Podkład DXF '{underlay.id}' nie ma zadeklarowanych jednostek ($INSUNITS=0) "
                        f"ani kalibracji skali."
                    ),
                    affected_element_id=underlay.id,
                )
            )
        else:
            issues.append(
                ValidationIssue(
                    code="UNDERLAY_UNCALIBRATED",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Podkład '{underlay.id}' nie został jeszcze skalibrowany."
                    ),
                    affected_element_id=underlay.id,
                )
            )
        return

    cal = underlay.calibration
    if cal.coordinate_space != underlay.coordinate_space:
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Przestrzeń współrzędnych kalibracji ('{cal.coordinate_space.value}') "
                    f"nie zgadza się z przestrzenią podkładu ('{underlay.coordinate_space.value}')."
                ),
                affected_element_id=underlay.id,
            )
        )
        return

    nested_finite = (
        math.isfinite(cal.reference_point_a.u)
        and math.isfinite(cal.reference_point_a.v)
        and math.isfinite(cal.reference_point_b.u)
        and math.isfinite(cal.reference_point_b.v)
        and math.isfinite(cal.origin_underlay.u)
        and math.isfinite(cal.origin_underlay.v)
        and math.isfinite(cal.origin_model_m.x)
        and math.isfinite(cal.origin_model_m.y)
    )
    if (
        not nested_finite
        or not math.isfinite(cal.meters_per_unit)
        or cal.meters_per_unit <= 0.0
        or not math.isfinite(cal.known_distance_m)
        or cal.known_distance_m <= 0.0
        or not math.isfinite(cal.tolerance_m)
        or cal.tolerance_m <= 0.0
        or not math.isfinite(cal.rotation_deg)
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Kalibracja podkładu '{underlay.id}' zawiera nieprawidłowe lub nieskończone "
                    f"parametry liczbowe."
                ),
                affected_element_id=underlay.id,
            )
        )
        return

    if cal.anisotropy_ratio is not None and (
        not math.isfinite(cal.anisotropy_ratio) or cal.anisotropy_ratio < 1.0 - 1e-9
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=f"Nieprawidłowy współczynnik anizotropii podkładu '{underlay.id}': {cal.anisotropy_ratio}.",
                affected_element_id=underlay.id,
            )
        )
    if cal.max_discrepancy_m is not None and (
        not math.isfinite(cal.max_discrepancy_m) or cal.max_discrepancy_m < 0.0
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=f"Nieprawidłowa maksymalna odchyłka kalibracji podkładu '{underlay.id}': {cal.max_discrepancy_m}.",
                affected_element_id=underlay.id,
            )
        )

    dist_ab_units = math.hypot(
        cal.reference_point_b.u - cal.reference_point_a.u,
        cal.reference_point_b.v - cal.reference_point_a.v,
    )
    if dist_ab_units <= CALIBRATION_EPSILON:
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=f"Punkty kalibracji A i B podkładu '{underlay.id}' pokrywają się.",
                affected_element_id=underlay.id,
            )
        )
        return

    expected_scale = cal.known_distance_m / dist_ab_units
    if abs(cal.meters_per_unit - expected_scale) > 1e-6 * max(1.0, expected_scale):
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Niespójna skala kalibracji podkładu '{underlay.id}': "
                    f"zapisano {cal.meters_per_unit:.8f} m/jedn., oczekiwano {expected_scale:.8f} m/jedn."
                ),
                affected_element_id=underlay.id,
            )
        )

    if cal.declared_scale_denom is not None and cal.declared_scale_denom <= 0:
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieprawidłowa deklarowana skala wydruku podkładu '{underlay.id}': "
                    f"1:{cal.declared_scale_denom}."
                ),
                affected_element_id=underlay.id,
            )
        )

    seen_check_ids: set[str] = set()
    checks_tampered = False
    recomputed_all_within_tol = bool(cal.control_checks)
    for chk in cal.control_checks:
        if chk.measurement_id in seen_check_ids:
            checks_tampered = True
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=f"Powtarzający się identyfikator pomiaru kontrolnego '{chk.measurement_id}' na podkładzie '{underlay.id}'.",
                    affected_element_id=underlay.id,
                )
            )
            continue
        seen_check_ids.add(chk.measurement_id)

        chk_finite = (
            math.isfinite(chk.point_a.u)
            and math.isfinite(chk.point_a.v)
            and math.isfinite(chk.point_b.u)
            and math.isfinite(chk.point_b.v)
            and math.isfinite(chk.expected_distance_m)
            and math.isfinite(chk.calibrated_distance_m)
            and math.isfinite(chk.discrepancy_m)
            and math.isfinite(chk.signed_discrepancy_m)
            and math.isfinite(chk.discrepancy_pct)
            and math.isfinite(chk.direction_angle_deg)
        )
        if not chk_finite or chk.expected_distance_m <= 0.0 or chk.discrepancy_m < 0.0:
            checks_tampered = True
            recomputed_all_within_tol = False
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=f"Pomiar kontrolny '{chk.measurement_id}' na podkładzie '{underlay.id}' zawiera nieprawidłowe wartości liczbowe.",
                    affected_element_id=underlay.id,
                )
            )
            continue

        try:
            ma = underlay_to_model(chk.point_a, cal)
            mb = underlay_to_model(chk.point_b, cal)
        except CalibrationError:
            checks_tampered = True
            recomputed_all_within_tol = False
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=f"Nie można przeliczyć pomiaru kontrolnego '{chk.measurement_id}' podkładu '{underlay.id}'.",
                    affected_element_id=underlay.id,
                )
            )
            continue

        actual_dist = math.hypot(mb.x - ma.x, mb.y - ma.y)
        if actual_dist <= CALIBRATION_EPSILON:
            checks_tampered = True
            recomputed_all_within_tol = False
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Punkty pomiaru kontrolnego '{chk.measurement_id}' na podkładzie "
                        f"'{underlay.id}' pokrywają się (zerowa długość)."
                    ),
                    affected_element_id=underlay.id,
                )
            )
            continue

        actual_signed = actual_dist - chk.expected_distance_m
        actual_disc = abs(actual_signed)
        actual_pct = (actual_disc / chk.expected_distance_m) * 100.0
        actual_angle = _segment_direction_deg(ma, mb)
        actual_within = actual_disc <= cal.tolerance_m
        angle_diff_raw = abs(chk.direction_angle_deg - actual_angle) % 180.0
        angle_diff = min(angle_diff_raw, 180.0 - angle_diff_raw)
        if not actual_within:
            recomputed_all_within_tol = False

        if (
            abs(chk.calibrated_distance_m - actual_dist) > 1e-6 * max(1.0, actual_dist)
            or abs(chk.discrepancy_m - actual_disc) > 1e-6 * max(1.0, actual_disc)
            or abs(chk.signed_discrepancy_m - actual_signed) > 1e-6 * max(1.0, actual_disc)
            or abs(chk.discrepancy_pct - actual_pct) > 1e-4 * max(1.0, actual_pct)
            or chk.direction_angle_deg < 0.0
            or chk.direction_angle_deg >= 180.0
            or angle_diff > 1e-4
            or chk.within_tolerance != actual_within
        ):
            checks_tampered = True
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Wynik pomiaru kontrolnego '{chk.measurement_id}' na podkładzie '{underlay.id}' "
                        f"jest niespójny z geometrią kalibracji (oczekiwano d={actual_dist:.4f} m, "
                        f"Δ={actual_disc:.4f} m, kąt={actual_angle:.2f}°, within_tolerance={actual_within})."
                    ),
                    affected_element_id=underlay.id,
                )
            )

    if not cal.control_checks:
        if cal.max_discrepancy_m is not None or cal.anisotropy_suspected or cal.anisotropy_ratio is not None:
            checks_tampered = True
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Brak pomiarów kontrolnych podkładu '{underlay.id}', ale zapisano "
                        f"pola pochodne (max_discrepancy_m / anisotropy_*)."
                    ),
                    affected_element_id=underlay.id,
                )
            )
    elif not checks_tampered:
        recomputed_max_disc = max(chk.discrepancy_m for chk in cal.control_checks)
        if cal.max_discrepancy_m is None or abs(cal.max_discrepancy_m - recomputed_max_disc) > 1e-6:
            checks_tampered = True
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Pole max_discrepancy_m podkładu '{underlay.id}' "
                        f"({cal.max_discrepancy_m}) jest niespójne z wynikami pomiarów "
                        f"kontrolnych ({recomputed_max_disc:.6f} m)."
                    ),
                    affected_element_id=underlay.id,
                )
            )
        ref_ma = underlay_to_model(cal.reference_point_a, cal)
        ref_mb = underlay_to_model(cal.reference_point_b, cal)
        recomputed_aniso, recomputed_ratio = _detect_anisotropy(
            _segment_direction_deg(ref_ma, ref_mb), cal.control_checks
        )
        ratio_mismatch = (
            (recomputed_ratio is None) != (cal.anisotropy_ratio is None)
            or (
                recomputed_ratio is not None
                and cal.anisotropy_ratio is not None
                and abs(cal.anisotropy_ratio - recomputed_ratio) > 1e-6 * max(1.0, recomputed_ratio)
            )
        )
        if cal.anisotropy_suspected != recomputed_aniso or ratio_mismatch:
            checks_tampered = True
            issues.append(
                ValidationIssue(
                    code="INVALID_CALIBRATION",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Pola anizotropii podkładu '{underlay.id}' są niespójne "
                        f"z wynikami pomiarów kontrolnych (oczekiwano suspected={recomputed_aniso}, "
                        f"ratio={recomputed_ratio})."
                    ),
                    affected_element_id=underlay.id,
                )
            )

    if cal.status == VerificationStatus.REJECTED or cal.known_distance_status == VerificationStatus.REJECTED:
        issues.append(
            ValidationIssue(
                code="REJECTED_ELEMENT",
                severity=ValidationSeverity.WARNING,
                message=f"Kalibracja podkładu '{underlay.id}' zawiera element ze statusem odrzuconym ('rejected').",
                affected_element_id=underlay.id,
            )
        )

    untrusted_check_found = False
    for chk in cal.control_checks:
        if chk.status == VerificationStatus.REJECTED:
            untrusted_check_found = True
            issues.append(
                ValidationIssue(
                    code="REJECTED_ELEMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Pomiar kontrolny '{chk.measurement_id}' na podkładzie '{underlay.id}' ma status 'rejected'.",
                    affected_element_id=underlay.id,
                )
            )
        elif (
            (cal.status == VerificationStatus.APPROVED and (chk.source is None or chk.status is None))
            or (chk.source is not None and chk.source in UNTRUSTED_CALIBRATION_SOURCES)
            or (chk.status is not None and chk.status in UNTRUSTED_CALIBRATION_STATUSES)
        ):
            untrusted_check_found = True

    known_untrusted_cross = (
        cal.known_distance_source in UNTRUSTED_CALIBRATION_SOURCES
        or cal.known_distance_status
        in (
            VerificationStatus.REJECTED,
            VerificationStatus.ESTIMATED,
            VerificationStatus.UNKNOWN,
        )
    )
    known_untrusted_approved = (
        cal.known_distance_source in UNTRUSTED_CALIBRATION_SOURCES
        or cal.known_distance_status in UNTRUSTED_CALIBRATION_STATUSES
    )
    known_untrusted = (
        known_untrusted_approved
        if cal.status == VerificationStatus.APPROVED
        else known_untrusted_cross
    )
    if cal.status in (VerificationStatus.CROSS_CHECKED, VerificationStatus.APPROVED) and (
        not cal.control_checks
        or checks_tampered
        or not recomputed_all_within_tol
        or cal.anisotropy_suspected
        or known_untrusted
        or untrusted_check_found
    ):
        issues.append(
            ValidationIssue(
                code="INVALID_CALIBRATION_STATUS",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Kalibracja podkładu '{underlay.id}' nie może mieć statusu '{cal.status.value}' "
                    f"bez spójnych, wiarygodnych pomiarów kontrolnych w tolerancji i bez podejrzenia anizotropii."
                ),
                affected_element_id=underlay.id,
            )
        )

    if not cal.control_checks:
        issues.append(
            ValidationIssue(
                code="CALIBRATION_NOT_CROSS_CHECKED",
                severity=ValidationSeverity.WARNING,
                message=(
                    f"Kalibracja podkładu '{underlay.id}' nie posiada pomiarów kontrolnych "
                    f"(status: '{cal.status.value}')."
                ),
                affected_element_id=underlay.id,
            )
        )
    else:
        for chk in cal.control_checks:
            if not chk.within_tolerance:
                issues.append(
                    ValidationIssue(
                        code="CALIBRATION_DISCREPANCY",
                        severity=ValidationSeverity.WARNING,
                        message=(
                            f"Pomiar kontrolny '{chk.measurement_id}' na podkładzie '{underlay.id}' "
                            f"przekracza tolerancję: odchyłka {chk.discrepancy_m * 1000.0:.1f} mm "
                            f"({chk.discrepancy_pct:.2f}% > {cal.tolerance_m * 1000.0:.1f} mm)."
                        ),
                        affected_element_id=underlay.id,
                    )
                )

    if cal.anisotropy_suspected:
        ratio_str = (
            f" (~{(cal.anisotropy_ratio - 1.0) * 100.0:.2f}%)"
            if cal.anisotropy_ratio is not None and math.isfinite(cal.anisotropy_ratio)
            else ""
        )
        issues.append(
            ValidationIssue(
                code="CALIBRATION_ANISOTROPY_SUSPECTED",
                severity=ValidationSeverity.WARNING,
                message=(
                    f"Wykryto podejrzenie anizotropii/skurczu skanu między osiami dla podkładu "
                    f"'{underlay.id}'{ratio_str}. Nie zastosowano rozciągania osi."
                ),
                affected_element_id=underlay.id,
            )
        )


def validate_apartment(apartment: Apartment) -> ValidationReport:
    """Validate an Apartment model (v1.0 or v1.1) and return a structured ValidationReport.

    Never mutates input data and never auto-repairs invalid geometry.
    """
    issues: list[ValidationIssue] = []

    # 0. Schema version & feature gate
    if apartment.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        issues.append(
            ValidationIssue(
                code="UNSUPPORTED_SCHEMA_VERSION",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieobsługiwana wersja schematu: '{apartment.schema_version}'. "
                    f"Obsługiwane wersje to: {', '.join(sorted(SUPPORTED_SCHEMA_VERSIONS))}."
                ),
                affected_element_id=apartment.project_id,
            )
        )
    elif apartment.schema_version == "1.0" and (
        apartment.walls or apartment.openings or apartment.underlay is not None
    ):
        issues.append(
            ValidationIssue(
                code="UNSUPPORTED_SCHEMA_FEATURE",
                severity=ValidationSeverity.ERROR,
                message=(
                    "Pola 'walls', 'openings' oraz 'underlay' nie są obsługiwane w schema_version='1.0'. "
                    "Użyj schema_version='1.1' (walls/openings) lub '1.2' (underlay)."
                ),
                affected_element_id=apartment.project_id,
            )
        )
    elif apartment.schema_version == "1.1" and apartment.underlay is not None:
        issues.append(
            ValidationIssue(
                code="UNSUPPORTED_SCHEMA_FEATURE",
                severity=ValidationSeverity.ERROR,
                message=(
                    "Pole 'underlay' nie jest obsługiwane w schema_version='1.1'. "
                    "Użyj schema_version='1.2'."
                ),
                affected_element_id=apartment.project_id,
            )
        )

    # 1. Units check
    if apartment.units != "m":
        issues.append(
            ValidationIssue(
                code="UNSUPPORTED_UNITS",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieobsługiwana jednostka modelu: '{apartment.units}'. "
                    f"Wymagane jednostki wewnętrzne to metry ('m')."
                ),
                affected_element_id=apartment.project_id,
            )
        )

    # 2. Scope check: v1.0 single room; v1.1 supports 1+ rooms
    if len(apartment.rooms) == 0:
        issues.append(
            ValidationIssue(
                code="UNSUPPORTED_ROOM_COUNT",
                severity=ValidationSeverity.ERROR,
                message="Model mieszkania musi zawierać co najmniej jedno pomieszczenie (podano 0).",
                affected_element_id=apartment.project_id,
            )
        )
    elif apartment.schema_version == "1.0" and len(apartment.rooms) > 1:
        issues.append(
            ValidationIssue(
                code="UNSUPPORTED_ROOM_COUNT",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieobsługiwany zakres dla schema_version='1.0': podano {len(apartment.rooms)} "
                    f"pomieszczeń. Dla modeli wielopomieszczeniowych użyj schema_version='1.1' "
                    f"z jawnym modelem ścian."
                ),
                affected_element_id=apartment.project_id,
            )
        )

    # 3. Vertex ID uniqueness, coordinates, uncertainty, trustworthiness
    vertices_by_id: dict[str, Vertex] = {}
    seen_global_ids: dict[str, str] = {}

    for vertex in apartment.vertices:
        if vertex.id in vertices_by_id:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_VERTEX_ID",
                    severity=ValidationSeverity.ERROR,
                    message=f"Powtarzający się identyfikator narożnika: '{vertex.id}'.",
                    affected_element_id=vertex.id,
                )
            )
        else:
            vertices_by_id[vertex.id] = vertex
            seen_global_ids[vertex.id] = "vertex"

        if not (math.isfinite(vertex.x) and math.isfinite(vertex.y)):
            issues.append(
                ValidationIssue(
                    code="NON_FINITE_COORDINATE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Narożnik '{vertex.id}' zawiera nieskończoną lub nieokreśloną "
                        f"współrzędną (x={vertex.x}, y={vertex.y})."
                    ),
                    affected_element_id=vertex.id,
                )
            )

        _check_uncertainty(vertex.uncertainty_m, vertex.id, "narożnika", issues)

        if vertex.status == VerificationStatus.REJECTED:
            issues.append(
                ValidationIssue(
                    code="REJECTED_ELEMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Narożnik '{vertex.id}' ma status odrzucony ('rejected').",
                    affected_element_id=vertex.id,
                )
            )
        elif vertex.status == VerificationStatus.ESTIMATED or vertex.source in ESTIMATED_SOURCES:
            issues.append(
                ValidationIssue(
                    code="ESTIMATED_MEASUREMENT",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Narożnik '{vertex.id}' pochodzi z szacunku "
                        f"(źródło: '{vertex.source.value}', status: '{vertex.status.value}')."
                    ),
                    affected_element_id=vertex.id,
                )
            )
        elif vertex.status in UNVERIFIED_STATUSES:
            issues.append(
                ValidationIssue(
                    code="UNVERIFIED_DATA",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Współrzędne narożnika '{vertex.id}' mają status niezweryfikowany "
                        f"('{vertex.status.value}')."
                    ),
                    affected_element_id=vertex.id,
                )
            )

    # 4. Boundary segments validation
    segments_by_id: dict[str, BoundarySegment] = {}
    segment_pairs: dict[frozenset[str], str] = {}
    wall_owned_segment_ids: set[str] = {
        seg_id for wall in apartment.walls for seg_id in wall.face_segment_ids
    }

    for seg in apartment.boundary_segments:
        if seg.id in segments_by_id:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_SEGMENT_ID",
                    severity=ValidationSeverity.ERROR,
                    message=f"Powtarzający się identyfikator odcinka: '{seg.id}'.",
                    affected_element_id=seg.id,
                )
            )
        elif seg.id in seen_global_ids:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_ELEMENT_ID",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Identyfikator odcinka '{seg.id}' koliduje z istniejącym elementem "
                        f"typu '{seen_global_ids[seg.id]}'."
                    ),
                    affected_element_id=seg.id,
                )
            )
        else:
            segments_by_id[seg.id] = seg
            seen_global_ids[seg.id] = "boundary_segment"

        _check_uncertainty(seg.uncertainty_m, seg.id, "odcinka", issues)

        if seg.thickness_m is None:
            if seg.id not in wall_owned_segment_ids:
                issues.append(
                    ValidationIssue(
                        code="UNKNOWN_WALL_THICKNESS",
                        severity=ValidationSeverity.WARNING,
                        message=(
                            f"Nieznana grubość ściany dla odcinka '{seg.id}' (wartość null)."
                        ),
                        affected_element_id=seg.id,
                    )
                )
        elif not math.isfinite(seg.thickness_m) or seg.thickness_m <= 0.0:
            issues.append(
                ValidationIssue(
                    code="INVALID_WALL_THICKNESS",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Nieprawidłowa grubość ściany ({seg.thickness_m} m) dla odcinka "
                        f"'{seg.id}'. Grubość musi być dodatnią liczbą skończoną lub null."
                    ),
                    affected_element_id=seg.id,
                )
            )

        if seg.structural_type == StructuralType.UNKNOWN and seg.id not in wall_owned_segment_ids:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_STRUCTURAL_TYPE",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Nieznana funkcja konstrukcyjna ściany dla odcinka '{seg.id}' "
                        f"('unknown'). Wymagana weryfikacja przed pracami konstrukcyjnymi."
                    ),
                    affected_element_id=seg.id,
                )
            )

        if seg.status == VerificationStatus.REJECTED:
            issues.append(
                ValidationIssue(
                    code="REJECTED_ELEMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Odcinek '{seg.id}' ma status odrzucony ('rejected').",
                    affected_element_id=seg.id,
                )
            )
        elif seg.status == VerificationStatus.ESTIMATED or (
            seg.source is not None and seg.source in ESTIMATED_SOURCES
        ):
            issues.append(
                ValidationIssue(
                    code="ESTIMATED_MEASUREMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Odcinek '{seg.id}' zawiera dane szacunkowe.",
                    affected_element_id=seg.id,
                )
            )
        elif seg.status in UNVERIFIED_STATUSES:
            issues.append(
                ValidationIssue(
                    code="UNVERIFIED_DATA",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Odcinek '{seg.id}' ma status niezweryfikowany ('{seg.status.value}')."
                    ),
                    affected_element_id=seg.id,
                )
            )

        start_v = vertices_by_id.get(seg.start_vertex_id)
        end_v = vertices_by_id.get(seg.end_vertex_id)
        missing_endpoint = False

        if (
            seg.source is None
            and seg.status
            in (
                VerificationStatus.MEASURED,
                VerificationStatus.CROSS_CHECKED,
                VerificationStatus.APPROVED,
            )
            and (
                start_v is None
                or end_v is None
                or start_v.source in UNTRUSTED_CALIBRATION_SOURCES
                or end_v.source in UNTRUSTED_CALIBRATION_SOURCES
            )
        ):
            issues.append(
                ValidationIssue(
                    code="MISSING_MEASUREMENT_SOURCE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Odcinek '{seg.id}' ma status '{seg.status.value}' bez jawnego źródła "
                        f"pomiaru (source=null) i nie dziedziczy wiarygodnego źródła z narożników."
                    ),
                    affected_element_id=seg.id,
                )
            )

        if start_v is None:
            missing_endpoint = True
            issues.append(
                ValidationIssue(
                    code="MISSING_VERTEX_REFERENCE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Odcinek '{seg.id}' odwołuje się do nieistniejącego narożnika "
                        f"początkowego '{seg.start_vertex_id}'."
                    ),
                    affected_element_id=seg.id,
                )
            )
        if end_v is None:
            missing_endpoint = True
            issues.append(
                ValidationIssue(
                    code="MISSING_VERTEX_REFERENCE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Odcinek '{seg.id}' odwołuje się do nieistniejącego narożnika "
                        f"końcowego '{seg.end_vertex_id}'."
                    ),
                    affected_element_id=seg.id,
                )
            )

        if seg.start_vertex_id == seg.end_vertex_id:
            issues.append(
                ValidationIssue(
                    code="ZERO_LENGTH_SEGMENT",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Odcinek '{seg.id}' ma ten sam narożnik początkowy i końcowy "
                        f"('{seg.start_vertex_id}') – zerowa długość."
                    ),
                    affected_element_id=seg.id,
                )
            )
            continue

        if not missing_endpoint and start_v is not None and end_v is not None:
            if (
                math.isfinite(start_v.x)
                and math.isfinite(start_v.y)
                and math.isfinite(end_v.x)
                and math.isfinite(end_v.y)
            ):
                length = calculate_distance(start_v, end_v)
                if length <= LENGTH_EPSILON:
                    issues.append(
                        ValidationIssue(
                            code="ZERO_LENGTH_SEGMENT",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Odcinek '{seg.id}' ma zerową długość "
                                f"(narożniki '{seg.start_vertex_id}' i '{seg.end_vertex_id}' "
                                f"pokrywają się)."
                            ),
                            affected_element_id=seg.id,
                        )
                    )

        pair = frozenset((seg.start_vertex_id, seg.end_vertex_id))
        if pair in segment_pairs:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_SEGMENT",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Powielony odcinek '{seg.id}': para narożników "
                        f"('{seg.start_vertex_id}', '{seg.end_vertex_id}') jest już zdefiniowana "
                        f"przez odcinek '{segment_pairs[pair]}'."
                    ),
                    affected_element_id=seg.id,
                )
            )
        else:
            segment_pairs[pair] = seg.id

    # 5. Room validation
    rooms_by_id: dict[str, Room] = {}
    used_segment_pairs: set[frozenset[str]] = set()
    used_vertex_ids: set[str] = set()
    valid_room_polygons: list[RoomPolygon] = []
    valid_polygons_by_id: dict[str, RoomPolygon] = {}

    openings_by_segment: dict[str, list[Opening]] = {}
    for op in apartment.openings:
        openings_by_segment.setdefault(op.segment_id, []).append(op)

    for room in apartment.rooms:
        if room.id in rooms_by_id:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_ROOM_ID",
                    severity=ValidationSeverity.ERROR,
                    message=f"Powtarzający się identyfikator pomieszczenia: '{room.id}'.",
                    affected_element_id=room.id,
                )
            )
        elif room.id in seen_global_ids:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_ELEMENT_ID",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Identyfikator pomieszczenia '{room.id}' koliduje z istniejącym "
                        f"elementem typu '{seen_global_ids[room.id]}'."
                    ),
                    affected_element_id=room.id,
                )
            )
        else:
            rooms_by_id[room.id] = room
            seen_global_ids[room.id] = "room"

        _check_uncertainty(room.height_uncertainty_m, room.id, "wysokości pomieszczenia", issues)

        if room.height_status == VerificationStatus.REJECTED:
            issues.append(
                ValidationIssue(
                    code="REJECTED_ELEMENT",
                    severity=ValidationSeverity.WARNING,
                    message=f"Wysokość pomieszczenia '{room.id}' ma status odrzucony ('rejected').",
                    affected_element_id=room.id,
                )
            )

        if room.height_m is None:
            issues.append(
                ValidationIssue(
                    code="MISSING_ROOM_HEIGHT",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Brak wysokości dla pomieszczenia '{room.id}' ('{room.name}'). "
                        f"Kubatura i powierzchnia ścian pozostaną nieokreślone (null)."
                    ),
                    affected_element_id=room.id,
                )
            )
        elif not math.isfinite(room.height_m) or room.height_m <= 0.0:
            issues.append(
                ValidationIssue(
                    code="INVALID_ROOM_HEIGHT",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Nieprawidłowa wysokość pomieszczenia '{room.id}': {room.height_m} m. "
                        f"Wysokość musi być dodatnią liczbą skończoną lub null."
                    ),
                    affected_element_id=room.id,
                )
            )
        else:
            if room.height_source is None:
                issues.append(
                    ValidationIssue(
                        code="MISSING_MEASUREMENT_SOURCE",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Pomieszczenie '{room.id}' posiada podaną wysokość ({room.height_m:.2f} m), "
                            f"ale brakuje źródła pomiaru (height_source=null)."
                        ),
                        affected_element_id=room.id,
                    )
                )
            if room.height_status == VerificationStatus.ESTIMATED or (
                room.height_source is not None and room.height_source in ESTIMATED_SOURCES
            ):
                issues.append(
                    ValidationIssue(
                        code="ESTIMATED_MEASUREMENT",
                        severity=ValidationSeverity.WARNING,
                        message=(
                            f"Wysokość pomieszczenia '{room.id}' jest wartością szacunkową."
                        ),
                        affected_element_id=room.id,
                    )
                )
            elif room.height_status in UNVERIFIED_STATUSES:
                issues.append(
                    ValidationIssue(
                        code="UNVERIFIED_DATA",
                        severity=ValidationSeverity.WARNING,
                        message=(
                            f"Wysokość pomieszczenia '{room.id}' ma status niezweryfikowany "
                            f"('{room.height_status.value}')."
                        ),
                        affected_element_id=room.id,
                    )
                )

            room_seg_ids = {
                segment_pairs[
                    frozenset((room.vertex_ids[i], room.vertex_ids[(i + 1) % len(room.vertex_ids)]))
                ]
                for i in range(len(room.vertex_ids))
                if len(room.vertex_ids) >= 2
                and frozenset(
                    (room.vertex_ids[i], room.vertex_ids[(i + 1) % len(room.vertex_ids)])
                )
                in segment_pairs
            }
            has_room_openings = any(openings_by_segment.get(sid) for sid in room_seg_ids) or any(
                (w := get_shared_wall_for_opening(apartment, op)) is not None
                and any(sid in room_seg_ids for sid in w.face_segment_ids)
                for op in apartment.openings
            )
            if not has_room_openings:
                issues.append(
                    ValidationIssue(
                        code="GROSS_WALL_SURFACE_ONLY",
                        severity=ValidationSeverity.INFO,
                        message=(
                            f"Powierzchnia ścian dla pomieszczenia '{room.id}' jest liczona jako "
                            f"powierzchnia brutto (brak zdefiniowanych otworów do odliczenia)."
                        ),
                        affected_element_id=room.id,
                    )
                )

        polygon_issues = validate_room_polygon(room, vertices_by_id)
        existing_keys = {(i.code, i.affected_element_id) for i in issues}
        for p_issue in polygon_issues:
            if (p_issue.code, p_issue.affected_element_id) not in existing_keys:
                issues.append(p_issue)

        if not polygon_issues:
            rp = build_room_polygon(room, vertices_by_id)
            valid_room_polygons.append(rp)
            valid_polygons_by_id[room.id] = rp

        n = len(room.vertex_ids)
        if n >= 2:
            for i in range(n):
                u = room.vertex_ids[i]
                v = room.vertex_ids[(i + 1) % n]
                used_vertex_ids.add(u)
                used_vertex_ids.add(v)
                pair = frozenset((u, v))
                if pair not in segment_pairs:
                    issues.append(
                        ValidationIssue(
                            code="MISSING_BOUNDARY_SEGMENT",
                            severity=ValidationSeverity.ERROR,
                            message=(
                                f"Brak odcinka obrysu w 'boundary_segments' dla krawędzi "
                                f"('{u}', '{v}') pomieszczenia '{room.id}'."
                            ),
                            affected_element_id=room.id,
                        )
                    )
                else:
                    used_segment_pairs.add(pair)

    # 6. Multi-room topological checks (overlap and geometrically verified PASSAGE on shared edges)
    if len(valid_room_polygons) > 1:
        for id_a, id_b, overlap_area in check_rooms_overlap(valid_room_polygons):
            issues.append(
                ValidationIssue(
                    code="ROOM_OVERLAP",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Pomieszczenia '{id_a}' i '{id_b}' nakładają się na siebie "
                        f"(część wspólna {overlap_area:.4f} m²)."
                    ),
                    affected_element_id=id_b,
                )
            )

        for id_a, id_b, shared_len in check_rooms_shared_edges(valid_room_polygons):
            poly_a = valid_polygons_by_id[id_a]
            poly_b = valid_polygons_by_id[id_b]
            if not shared_room_boundary_covered_by_passages(apartment, poly_a, poly_b):
                issues.append(
                    ValidationIssue(
                        code="SHARED_INNER_BOUNDARY_COLLISION",
                        severity=ValidationSeverity.ERROR,
                        message=(
                            f"Pomieszczenia '{id_a}' i '{id_b}' współdzielą wewnętrzny obrys "
                            f"na długości {shared_len:.3f} m bez fizycznej ściany o niezerowej "
                            f"grubości ani pełnego przejścia ('passage') pokrywającego całą krawędź styku."
                        ),
                        affected_element_id=id_b,
                    )
                )

    # 7. Physical walls, openings, and archival underlay validation
    _validate_underlay(apartment.underlay, seen_global_ids, issues)
    seg_to_rooms = map_segments_to_rooms(apartment)
    walls_by_id = _validate_walls(
        apartment=apartment,
        segments_by_id=segments_by_id,
        seg_to_rooms=seg_to_rooms,
        valid_room_polygons=valid_room_polygons,
        seen_global_ids=seen_global_ids,
        issues=issues,
    )
    _validate_openings(
        apartment=apartment,
        segments_by_id=segments_by_id,
        vertices_by_id=vertices_by_id,
        walls_by_id=walls_by_id,
        rooms_by_id=rooms_by_id,
        seg_to_rooms=seg_to_rooms,
        seen_global_ids=seen_global_ids,
        issues=issues,
    )

    # 8. Informational checks for unused vertices/segments
    for pair, seg_id in segment_pairs.items():
        if pair not in used_segment_pairs:
            issues.append(
                ValidationIssue(
                    code="UNUSED_BOUNDARY_SEGMENT",
                    severity=ValidationSeverity.INFO,
                    message=(
                        f"Odcinek '{seg_id}' nie należy do obrysu żadnego zdefiniowanego "
                        f"pomieszczenia."
                    ),
                    affected_element_id=seg_id,
                )
            )

    for vertex_id in vertices_by_id:
        if vertex_id not in used_vertex_ids:
            issues.append(
                ValidationIssue(
                    code="UNUSED_VERTEX",
                    severity=ValidationSeverity.INFO,
                    message=(
                        f"Narożnik '{vertex_id}' nie jest używany w obrysie żadnego pomieszczenia."
                    ),
                    affected_element_id=vertex_id,
                )
            )

    return ValidationReport.from_issues(
        issues=issues,
        project_id=apartment.project_id,
        schema_version=apartment.schema_version,
    )


def report_with_rejected_errors(report: ValidationReport) -> ValidationReport:
    """Promote ``REJECTED_ELEMENT`` warnings to ``ERROR`` for export and diff gates.

    Keeps ``REJECTED`` markable in the editor (and AI proposals) without losing history,
    while strictly blocking deliverables and state diffs containing rejected measurements.
    """
    if not any(i.code == "REJECTED_ELEMENT" and i.severity != ValidationSeverity.ERROR for i in report.issues):
        return report
    promoted = [
        i.model_copy(update={"severity": ValidationSeverity.ERROR})
        if i.code == "REJECTED_ELEMENT"
        else i
        for i in report.issues
    ]
    return ValidationReport.from_issues(
        issues=promoted,
        project_id=report.project_id,
        schema_version=report.schema_version,
    )


def validate_apartment_data(raw_data: Any) -> tuple[Apartment | None, ValidationReport]:
    """Validate raw parsed JSON dictionary via Pydantic and domain rules."""
    project_id = raw_data.get("project_id") if isinstance(raw_data, dict) else None
    schema_version = (
        str(raw_data.get("schema_version", "1.0")) if isinstance(raw_data, dict) else "1.0"
    )

    try:
        apartment = Apartment.model_validate(raw_data)
    except ValidationError as exc:
        issues = [
            ValidationIssue(
                code="SCHEMA_VALIDATION_ERROR",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Błąd struktury danych w polu "
                    f"'{'.'.join(str(part) for part in err['loc']) or '<root>'}': {err['msg']}"
                ),
                affected_element_id=project_id if isinstance(project_id, str) and project_id.strip() else None,
            )
            for err in exc.errors()
        ]
        return None, ValidationReport.from_issues(
            issues=issues,
            project_id=project_id if isinstance(project_id, str) and project_id.strip() else None,
            schema_version=schema_version,
        )

    return apartment, validate_apartment(apartment)


def load_and_validate_json(path: Path) -> tuple[Apartment | None, ValidationReport]:
    """Load an apartment JSON file from disk and validate both schema and geometry."""
    if not path.exists():
        report = ValidationReport.from_issues(
            issues=[
                ValidationIssue(
                    code="FILE_NOT_FOUND",
                    severity=ValidationSeverity.ERROR,
                    message=f"Nie znaleziono pliku wejściowego: '{path}'.",
                    affected_element_id=None,
                )
            ]
        )
        return None, report

    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        report = ValidationReport.from_issues(
            issues=[
                ValidationIssue(
                    code="INVALID_JSON",
                    severity=ValidationSeverity.ERROR,
                    message=f"Nie można odczytać lub sparsować pliku JSON '{path}': {exc}",
                    affected_element_id=None,
                )
            ]
        )
        return None, report

    return validate_apartment_data(raw_data)


def write_validation_report(report: ValidationReport, output_path: Path) -> Path:
    """Write a ValidationReport to UTF-8 RFC 8259 JSON atomically."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        report.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")
    try:
        tmp_path.write_text(payload + "\n", encoding="utf-8")
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return output_path
