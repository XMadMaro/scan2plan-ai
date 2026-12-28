"""Pure deterministic editing engine with dry-run impact preview and human-in-the-loop guards (v0.4 – TASK 004A).

Design guarantees:
- Framework-independent (no FastAPI, React, CLI, or DB dependencies).
- Pure functions: inputs are never mutated; failed operations leave callers untouched.
- Single Source of Truth: all validation delegates to `validate_apartment()` and `geometry.py`.
- Direct & indirect APPROVED protection: unlocking requires explicit `set_verification_status`.
- Never invents missing dimensions, never silently overwrites measurement sources,
  and never auto-marks program-calculated coordinates as MEASURED.
"""

from __future__ import annotations

import math
import uuid
from pathlib import Path

from scan2plan.edit_operations import (
    AddOpeningOperation,
    ApprovedElementProtectedError,
    ApprovedViolation,
    DeleteOpeningOperation,
    EditApplyResult,
    EditBlockedError,
    EditConflict,
    EditImpactPreview,
    EditOperation,
    MoveCoupledWallEndOperation,
    MoveVertexOperation,
    OpeningImpact,
    ResizeSegmentOperation,
    RoomMetricsDelta,
    SegmentDelta,
    SetVerificationStatusOperation,
    StaleRevisionError,
    TranslateWallRigidOperation,
    UpdateOpeningOperation,
    UpdateRoomOperation,
    UpdateSegmentOperation,
    UpdateWallOperation,
    VertexDelta,
)
from scan2plan.geometry import (
    LENGTH_EPSILON,
    WALL_THICKNESS_TOLERANCE_M,
    GeometryError,
    build_room_polygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    compute_segment_outward_normal,
    format_pl_number,
    get_shared_wall_for_opening,
    map_segments_to_rooms,
)
from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    BoundarySegment,
    Opening,
    Point2D,
    StructuralType,
    ValidationSeverity,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.scene import build_scene
from scan2plan.validation import validate_apartment

COUPLED_PARALLEL_CROSS_TOL: float = 1e-3  # ~0.057 deg max face taper for coupled end adjustment
COORD_CHANGE_EPSILON: float = 1e-12
_VERIFIED_HEIGHT_STATUSES = frozenset(
    {
        VerificationStatus.MEASURED,
        VerificationStatus.CROSS_CHECKED,
        VerificationStatus.APPROVED,
    }
)


def _segment_angle_deg(x1: float, y1: float, x2: float, y2: float) -> float:
    return math.degrees(math.atan2(y2 - y1, x2 - x1)) % 360.0


def _shortest_angle_delta_deg(old_deg: float, new_deg: float) -> float:
    diff = (new_deg - old_deg + 180.0) % 360.0 - 180.0
    return 0.0 if abs(diff) <= 1e-12 else diff


def _downgrade_calculated_status(
    current_status: VerificationStatus,
    changed: bool,
) -> VerificationStatus:
    """Never promote calculated coordinates/lengths to MEASURED; downgrade stale verified flags."""
    if not changed:
        return current_status
    if current_status in (VerificationStatus.MEASURED, VerificationStatus.CROSS_CHECKED):
        return VerificationStatus.UNVERIFIED
    return current_status


def _check_disallowed_approved_assignment(operation: EditOperation) -> list[EditConflict]:
    """Ensure APPROVED status can ONLY be assigned via SetVerificationStatusOperation."""
    if isinstance(operation, SetVerificationStatusOperation):
        return []

    conflicts: list[EditConflict] = []
    if isinstance(operation, UpdateRoomOperation):
        if operation.height_status == VerificationStatus.APPROVED:
            conflicts.append(
                EditConflict(
                    code="APPROVED_STATUS_REQUIRES_EXPLICIT_OPERATION",
                    affected_element_id=operation.room_id,
                    message_pl=(
                        "Zmiana statusu na 'approved' wymaga osobnej, świadomej operacji "
                        "'set_verification_status'."
                    ),
                )
            )
    else:
        status_val = getattr(operation, "status", None)
        if status_val == VerificationStatus.APPROVED:
            target_id = (
                getattr(operation, "vertex_id", None)
                or getattr(operation, "segment_id", None)
                or getattr(operation, "wall_id", None)
                or getattr(operation, "opening_id", None)
            )
            conflicts.append(
                EditConflict(
                    code="APPROVED_STATUS_REQUIRES_EXPLICIT_OPERATION",
                    affected_element_id=target_id,
                    message_pl=(
                        "Nadanie statusu 'approved' wymaga osobnej, świadomej operacji "
                        "'set_verification_status'."
                    ),
                )
            )
    return conflicts


def _clear_stale_explicit_wall_axes(
    apartment: Apartment,
    moved_vertex_ids: set[str],
    preserved_wall_ids: set[str] | None = None,
) -> tuple[Wall, ...]:
    """Clear explicit axis_start/axis_end on walls whose face vertices shifted non-rigidly."""
    preserved = preserved_wall_ids or set()
    seg_map = {s.id: s for s in apartment.boundary_segments}
    updated: list[Wall] = []
    for w in apartment.walls:
        if w.id in preserved or (w.axis_start is None and w.axis_end is None):
            updated.append(w)
            continue
        touches_moved = any(
            seg_map[sid].start_vertex_id in moved_vertex_ids
            or seg_map[sid].end_vertex_id in moved_vertex_ids
            for sid in w.face_segment_ids
            if sid in seg_map
        )
        if touches_moved:
            updated.append(w.model_copy(update={"axis_start": None, "axis_end": None}))
        else:
            updated.append(w)
    return tuple(updated)


def _downgrade_affected_segments_and_walls(
    apartment: Apartment,
    moved_vertex_ids: set[str],
    *,
    explicit_segment_ids: set[str] | None = None,
    explicit_wall_ids: set[str] | None = None,
) -> Apartment:
    """Downgrade MEASURED/CROSS_CHECKED to UNVERIFIED on segments & walls recalculated by vertex shifts.

    Preserves measurement source and leaves APPROVED untouched so `_find_approved_violations` blocks it.
    """
    if not moved_vertex_ids:
        return apartment
    exp_segs = explicit_segment_ids or set()
    exp_walls = explicit_wall_ids or set()

    affected_seg_ids: set[str] = set()
    new_segments: list[BoundarySegment] = []
    for seg in apartment.boundary_segments:
        touches = seg.start_vertex_id in moved_vertex_ids or seg.end_vertex_id in moved_vertex_ids
        if touches:
            affected_seg_ids.add(seg.id)
            if seg.id not in exp_segs:
                new_status = _downgrade_calculated_status(seg.status, True)
                if new_status != seg.status:
                    seg = seg.model_copy(update={"status": new_status})
        new_segments.append(seg)

    new_walls: list[Wall] = []
    for wall in apartment.walls:
        touches = any(sid in affected_seg_ids for sid in wall.face_segment_ids)
        if touches and wall.id not in exp_walls:
            new_status = _downgrade_calculated_status(wall.status, True)
            if new_status != wall.status:
                wall = wall.model_copy(update={"status": new_status})
        new_walls.append(wall)

    return apartment.model_copy(
        update={"boundary_segments": tuple(new_segments), "walls": tuple(new_walls)}
    )


def _check_other_walls_distortion(
    before: Apartment,
    candidate: Apartment,
    *,
    exclude_wall_id: str,
    moved_vertex_ids: set[str],
    source_wall_id: str,
) -> list[EditConflict]:
    """Ensure modifying one wall does not silently distort thickness/taper of adjacent 2-face walls."""
    if not moved_vertex_ids:
        return []
    segment_map = {s.id: s for s in before.boundary_segments}
    conflicts: list[EditConflict] = []
    for other_w in before.walls:
        if other_w.id == exclude_wall_id or len(other_w.face_segment_ids) != 2:
            continue
        touches = any(
            segment_map[sid].start_vertex_id in moved_vertex_ids
            or segment_map[sid].end_vertex_id in moved_vertex_ids
            for sid in other_w.face_segment_ids
            if sid in segment_map
        )
        if not touches:
            continue
        distorted = False
        try:
            g_before = build_wall_geometry(before, other_w)
            g_after = build_wall_geometry(candidate, other_w)
            for attr in ("measured_gap_m", "min_gap_m", "max_gap_m"):
                vb = getattr(g_before, attr)
                va = getattr(g_after, attr)
                if vb is not None and va is not None and abs(va - vb) > 1e-6:
                    distorted = True
                    break
        except GeometryError:
            distorted = True
        if distorted:
            conflicts.append(
                EditConflict(
                    code="COUPLED_OTHER_WALL_DISTORTION",
                    affected_element_id=other_w.id,
                    message_pl=(
                        f"Modyfikacja ściany '{source_wall_id}' zniekształciłaby grubość lub kształt "
                        f"sąsiedniej ściany 2-licowej '{other_w.id}'."
                    ),
                )
            )
    return conflicts


def _find_approved_violations(
    before: Apartment,
    after: Apartment,
    operation: EditOperation,
    direct_targets: set[tuple[str, str]],
) -> list[ApprovedViolation]:
    """Detect ALL direct and indirect modifications to APPROVED elements."""
    if isinstance(operation, SetVerificationStatusOperation):
        return []

    violations: list[ApprovedViolation] = []
    seen: set[tuple[str, str]] = set()

    def _add(kind: str, elem_id: str, indirect: bool, msg: str) -> None:
        key = (kind, elem_id)
        if key not in seen:
            seen.add(key)
            violations.append(
                ApprovedViolation(
                    element_kind=kind,  # type: ignore[arg-type]
                    element_id=elem_id,
                    indirect=indirect,
                    message_pl=msg,
                )
            )

    before_verts = {v.id: v for v in before.vertices}
    after_verts = {v.id: v for v in after.vertices}
    before_segs = {s.id: s for s in before.boundary_segments}
    after_segs = {s.id: s for s in after.boundary_segments}
    before_walls = {w.id: w for w in before.walls}
    after_walls = {w.id: w for w in after.walls}
    before_ops = {o.id: o for o in before.openings}
    after_ops = {o.id: o for o in after.openings}
    before_rooms = {r.id: r for r in before.rooms}
    after_rooms = {r.id: r for r in after.rooms}

    moved_vertex_ids: set[str] = set()
    for vid, bv in before_verts.items():
        av = after_verts.get(vid)
        if av is None:
            moved_vertex_ids.add(vid)
            continue
        if abs(av.x - bv.x) > COORD_CHANGE_EPSILON or abs(av.y - bv.y) > COORD_CHANGE_EPSILON:
            moved_vertex_ids.add(vid)

    # 1. Vertices
    for vid, bv in before_verts.items():
        if bv.status != VerificationStatus.APPROVED:
            continue
        av = after_verts.get(vid)
        is_direct = ("vertex", vid) in direct_targets
        if av is None or av != bv or is_direct:
            _add(
                "vertex",
                vid,
                not is_direct,
                f"Narożnik '{vid}' posiada status 'approved'. Odblokuj go osobną operacją 'set_verification_status' przed modyfikacją.",
            )

    # Track opening changes by segment and wall (including opposite faces of shared walls)
    affected_seg_ids_by_openings: set[str] = set()
    affected_wall_ids_by_openings: set[str] = set()

    def _record_opening_refs(op_obj: Opening, apt_ref: Apartment) -> None:
        affected_seg_ids_by_openings.add(op_obj.segment_id)
        if op_obj.wall_id is not None:
            affected_wall_ids_by_openings.add(op_obj.wall_id)
        shared_w = get_shared_wall_for_opening(apt_ref, op_obj)
        if shared_w is not None:
            affected_wall_ids_by_openings.add(shared_w.id)
            affected_seg_ids_by_openings.update(shared_w.face_segment_ids)
        else:
            for w in apt_ref.walls:
                if op_obj.segment_id in w.face_segment_ids:
                    affected_wall_ids_by_openings.add(w.id)

    for oid, bop in before_ops.items():
        aop = after_ops.get(oid)
        if aop is None or aop != bop:
            _record_opening_refs(bop, before)
            if aop is not None:
                _record_opening_refs(aop, after)
        else:
            # C-1: Moving a vertex of a host segment (or opposite face) shifts through-wall cutouts
            # on the opposite face even when Opening fields themselves remain unchanged.
            host_seg = before_segs.get(bop.segment_id)
            host_moved = host_seg is not None and (
                host_seg.start_vertex_id in moved_vertex_ids
                or host_seg.end_vertex_id in moved_vertex_ids
            )
            opp_moved = False
            shared_w = get_shared_wall_for_opening(before, bop)
            if shared_w is not None:
                opp_moved = any(
                    before_segs[sid].start_vertex_id in moved_vertex_ids
                    or before_segs[sid].end_vertex_id in moved_vertex_ids
                    for sid in shared_w.face_segment_ids
                    if sid in before_segs
                )
            if host_moved or opp_moved:
                _record_opening_refs(bop, before)
    for oid, aop in after_ops.items():
        if oid not in before_ops:
            _record_opening_refs(aop, after)

    # 2. BoundarySegments
    for sid, bseg in before_segs.items():
        if bseg.status != VerificationStatus.APPROVED:
            continue
        aseg = after_segs.get(sid)
        is_direct = ("segment", sid) in direct_targets
        attrs_changed = aseg is None or aseg != bseg
        endpoints_moved = (
            bseg.start_vertex_id in moved_vertex_ids or bseg.end_vertex_id in moved_vertex_ids
        )
        openings_changed = sid in affected_seg_ids_by_openings
        if attrs_changed or endpoints_moved or openings_changed or is_direct:
            reason_part = (
                "bezpośrednio"
                if is_direct
                else "pośrednio (przesunięcie narożnika lub zmiana powiązanego otworu)"
            )
            _add(
                "segment",
                sid,
                not is_direct,
                f"Odcinek '{sid}' posiada status 'approved' i zostałby naruszony {reason_part}. "
                f"Odblokuj go osobną operacją 'set_verification_status'.",
            )

    # 3. Physical Walls
    for wid, bwall in before_walls.items():
        if bwall.status != VerificationStatus.APPROVED:
            continue
        awall = after_walls.get(wid)
        is_direct = ("wall", wid) in direct_targets
        attrs_changed = awall is None or awall != bwall
        face_moved = any(
            (before_segs[sid].start_vertex_id in moved_vertex_ids or before_segs[sid].end_vertex_id in moved_vertex_ids)
            for sid in bwall.face_segment_ids
            if sid in before_segs
        )
        face_attrs_changed = any(
            after_segs.get(sid) != before_segs.get(sid)
            for sid in bwall.face_segment_ids
        )
        openings_changed = wid in affected_wall_ids_by_openings or any(
            sid in affected_seg_ids_by_openings for sid in bwall.face_segment_ids
        )
        if attrs_changed or face_moved or face_attrs_changed or openings_changed or is_direct:
            reason_part = (
                "bezpośrednio"
                if is_direct
                else "pośrednio (zmiana lica, narożnika lub powiązanego otworu)"
            )
            _add(
                "wall",
                wid,
                not is_direct,
                f"Ściana '{wid}' posiada status 'approved' i zostałaby naruszona {reason_part}. "
                f"Odblokuj ją osobną operacją 'set_verification_status'.",
            )

    # 3b. Indirectly protect APPROVED face segments when their parent Wall changes.
    for wid, bwall in before_walls.items():
        awall = after_walls.get(wid)
        if awall == bwall:
            continue
        for sid in bwall.face_segment_ids:
            bseg = before_segs.get(sid)
            if bseg is not None and bseg.status == VerificationStatus.APPROVED:
                _add(
                    "segment",
                    sid,
                    True,
                    f"Odcinek licowy '{sid}' ściany '{wid}' posiada status 'approved' i zostałby "
                    f"naruszony pośrednio przez zmianę ściany. Odblokuj go osobną operacją "
                    f"'set_verification_status'.",
                )

    # 4. Openings
    for oid, bop in before_ops.items():
        if bop.status != VerificationStatus.APPROVED:
            continue
        aop = after_ops.get(oid)
        is_direct = ("opening", oid) in direct_targets
        attrs_changed = aop is None or aop != bop
        host_seg = before_segs.get(bop.segment_id)
        host_moved = host_seg is not None and (
            host_seg.start_vertex_id in moved_vertex_ids
            or host_seg.end_vertex_id in moved_vertex_ids
        )
        opp_moved = False
        shared_w = get_shared_wall_for_opening(before, bop)
        if shared_w is not None:
            for sid in shared_w.face_segment_ids:
                s = before_segs.get(sid)
                if s is not None and (
                    s.start_vertex_id in moved_vertex_ids or s.end_vertex_id in moved_vertex_ids
                ):
                    opp_moved = True
        if attrs_changed or host_moved or opp_moved or is_direct:
            reason_part = (
                "bezpośrednio"
                if is_direct
                else "pośrednio (przesunięcie narożnika ściany z otworem)"
            )
            _add(
                "opening",
                oid,
                not is_direct,
                f"Otwór '{oid}' posiada status 'approved' i zostałby naruszony {reason_part}. "
                f"Odblokuj go osobną operacją 'set_verification_status'.",
            )

    # 5. Room height_status
    for rid, broom in before_rooms.items():
        if broom.height_status != VerificationStatus.APPROVED:
            continue
        aroom = after_rooms.get(rid)
        is_direct = ("room_height", rid) in direct_targets
        height_changed = (
            aroom is None
            or aroom.height_m != broom.height_m
            or aroom.height_source != broom.height_source
            or aroom.height_status != broom.height_status
            or aroom.height_uncertainty_m != broom.height_uncertainty_m
        )
        if height_changed or is_direct:
            _add(
                "room_height",
                rid,
                False,
                f"Wysokość pomieszczenia '{rid}' posiada status 'approved'. "
                f"Odblokuj ją osobną operacją 'set_verification_status'.",
            )

    return violations


def _build_candidate(
    apartment: Apartment,
    operation: EditOperation,
) -> tuple[
    Apartment,
    list[EditConflict],
    dict[str, str],
    str,
    set[tuple[str, str]],
    list[str],
]:
    """Apply operation purely to construct a candidate Apartment without mutating input.

    Returns:
        (candidate, conflicts, moved_vertex_origins, summary_pl, direct_targets, safety_warnings)
    """
    conflicts: list[EditConflict] = _check_disallowed_approved_assignment(operation)
    moved_origins: dict[str, str] = {}
    direct_targets: set[tuple[str, str]] = set()
    safety_warnings: list[str] = []

    vertex_map = {v.id: v for v in apartment.vertices}
    segment_map = {s.id: s for s in apartment.boundary_segments}
    wall_map = {w.id: w for w in apartment.walls}
    room_map = {r.id: r for r in apartment.rooms}
    opening_map = {o.id: o for o in apartment.openings}

    def _warn_structural(elem_label: str, stype: StructuralType) -> None:
        if stype == StructuralType.LOAD_BEARING:
            safety_warnings.append(
                f"Uwaga konstrukcyjna: {elem_label} oznaczono jako ścianę nośną (load_bearing). "
                f"Każda ingerencja wymaga oceny uprawnionego konstruktora."
            )
        elif stype == StructuralType.UNKNOWN:
            safety_warnings.append(
                f"Uwaga konstrukcyjna: {elem_label} ma nieznaną funkcję konstrukcyjną (unknown) – "
                f"wymagana weryfikacja przed pracami budowlanymi."
            )

    def _warn_for_segment_and_walls(seg_id: str, explicit_wall_id: str | None = None) -> None:
        s_obj = segment_map.get(seg_id)
        if s_obj is not None:
            _warn_structural(f"odcinek '{s_obj.id}'", s_obj.structural_type)
        warned_walls: set[str] = set()
        if explicit_wall_id and explicit_wall_id in wall_map:
            warned_walls.add(explicit_wall_id)
            _warn_structural(f"ściana '{explicit_wall_id}'", wall_map[explicit_wall_id].structural_type)
        for w_obj in apartment.walls:
            if seg_id in w_obj.face_segment_ids and w_obj.id not in warned_walls:
                warned_walls.add(w_obj.id)
                _warn_structural(f"ściana '{w_obj.id}'", w_obj.structural_type)

    # 1. MoveVertexOperation
    if isinstance(operation, MoveVertexOperation):
        direct_targets.add(("vertex", operation.vertex_id))
        summary = (
            f"Przesunięcie narożnika '{operation.vertex_id}' do "
            f"({format_pl_number(operation.new_x, 3)} m, {format_pl_number(operation.new_y, 3)} m)"
        )
        v = vertex_map.get(operation.vertex_id)
        if v is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.vertex_id,
                    message_pl=f"Nie znaleziono narożnika o identyfikatorze '{operation.vertex_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        coords_changed = (
            abs(operation.new_x - v.x) > COORD_CHANGE_EPSILON
            or abs(operation.new_y - v.y) > COORD_CHANGE_EPSILON
        )
        new_status = (
            operation.status
            if operation.status is not None
            else _downgrade_calculated_status(v.status, coords_changed)
        )
        new_source = operation.source if operation.source is not None else v.source
        new_unc = (
            None
            if operation.clear_uncertainty
            else (operation.uncertainty_m if operation.uncertainty_m is not None else v.uncertainty_m)
        )
        new_v = v.model_copy(
            update={
                "x": operation.new_x if coords_changed else v.x,
                "y": operation.new_y if coords_changed else v.y,
                "source": new_source,
                "status": new_status,
                "uncertainty_m": new_unc,
            }
        )
        if coords_changed:
            moved_origins[v.id] = "user_input"
            for seg in apartment.boundary_segments:
                if v.id in (seg.start_vertex_id, seg.end_vertex_id):
                    _warn_for_segment_and_walls(seg.id)

        new_vertices = tuple(new_v if item.id == v.id else item for item in apartment.vertices)
        new_walls = _clear_stale_explicit_wall_axes(apartment, set(moved_origins))
        candidate = apartment.model_copy(update={"vertices": new_vertices, "walls": new_walls})
        candidate = _downgrade_affected_segments_and_walls(candidate, set(moved_origins))
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 2. ResizeSegmentOperation
    if isinstance(operation, ResizeSegmentOperation):
        direct_targets.add(("segment", operation.segment_id))
        summary = (
            f"Zmiana długości odcinka '{operation.segment_id}' do "
            f"{format_pl_number(operation.new_length_m)} m (nieruchomy narożnik '{operation.anchor_vertex_id}')"
        )
        seg = segment_map.get(operation.segment_id)
        if seg is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.segment_id,
                    message_pl=f"Nie znaleziono odcinka o identyfikatorze '{operation.segment_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        if operation.anchor_vertex_id == seg.start_vertex_id:
            moving_id = seg.end_vertex_id
        elif operation.anchor_vertex_id == seg.end_vertex_id:
            moving_id = seg.start_vertex_id
        else:
            conflicts.append(
                EditConflict(
                    code="INVALID_ANCHOR_VERTEX",
                    affected_element_id=operation.anchor_vertex_id,
                    message_pl=(
                        f"Narożnik '{operation.anchor_vertex_id}' nie jest końcem odcinka "
                        f"'{seg.id}' (końce: '{seg.start_vertex_id}', '{seg.end_vertex_id}')."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        anchor_v = vertex_map.get(operation.anchor_vertex_id)
        moving_v = vertex_map.get(moving_id)
        if anchor_v is None or moving_v is None:
            conflicts.append(
                EditConflict(
                    code="MISSING_VERTEX_REFERENCE",
                    affected_element_id=seg.id,
                    message_pl=f"Brak narożników dla odcinka '{seg.id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        dx = moving_v.x - anchor_v.x
        dy = moving_v.y - anchor_v.y
        old_len = math.hypot(dx, dy)
        if old_len <= LENGTH_EPSILON:
            conflicts.append(
                EditConflict(
                    code="DEGENERATE_SEGMENT",
                    affected_element_id=seg.id,
                    message_pl=f"Odcinek '{seg.id}' ma zerową długość – nie można wyznaczyć kierunku.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        ux, uy = dx / old_len, dy / old_len
        new_x = anchor_v.x + operation.new_length_m * ux
        new_y = anchor_v.y + operation.new_length_m * uy
        coords_changed = (
            abs(new_x - moving_v.x) > COORD_CHANGE_EPSILON
            or abs(new_y - moving_v.y) > COORD_CHANGE_EPSILON
        )

        # Calculated vertex coordinates NEVER auto-promoted to MEASURED and NEVER silently change source
        new_moving_v = moving_v.model_copy(
            update={
                "x": new_x if coords_changed else moving_v.x,
                "y": new_y if coords_changed else moving_v.y,
                "status": _downgrade_calculated_status(moving_v.status, coords_changed),
            }
        )
        new_seg = seg.model_copy(
            update={
                "source": operation.source if operation.source is not None else seg.source,
                "status": (
                    operation.status
                    if operation.status is not None
                    else _downgrade_calculated_status(seg.status, coords_changed)
                ),
                "uncertainty_m": (
                    operation.uncertainty_m
                    if operation.uncertainty_m is not None
                    else seg.uncertainty_m
                ),
            }
        )
        if coords_changed:
            moved_origins[moving_id] = "calculated"
            for s_item in apartment.boundary_segments:
                if moving_id in (s_item.start_vertex_id, s_item.end_vertex_id) or s_item.id == seg.id:
                    _warn_for_segment_and_walls(s_item.id)

        new_vertices = tuple(new_moving_v if item.id == moving_id else item for item in apartment.vertices)
        new_segments = tuple(new_seg if item.id == seg.id else item for item in apartment.boundary_segments)
        new_walls = _clear_stale_explicit_wall_axes(apartment, set(moved_origins))
        candidate = apartment.model_copy(
            update={"vertices": new_vertices, "boundary_segments": new_segments, "walls": new_walls}
        )
        candidate = _downgrade_affected_segments_and_walls(
            candidate,
            set(moved_origins),
            explicit_segment_ids={seg.id} if operation.status is not None else set(),
        )
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 3. MoveCoupledWallEndOperation
    if isinstance(operation, MoveCoupledWallEndOperation):
        direct_targets.add(("wall", operation.wall_id))
        direct_targets.add(("segment", operation.primary_segment_id))
        summary = (
            f"Korekta powiązanych końców ściany '{operation.wall_id}' "
            f"(lico '{operation.primary_segment_id}' → {format_pl_number(operation.new_length_m)} m)"
        )
        wall = wall_map.get(operation.wall_id)
        if wall is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.wall_id,
                    message_pl=f"Nie znaleziono ściany o identyfikatorze '{operation.wall_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        if len(wall.face_segment_ids) != 2:
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_COUPLED_WALL_FACES",
                    affected_element_id=wall.id,
                    message_pl=(
                        f"Operacja 'move_coupled_wall_end' dotyczy wyłącznie ścian 2-licowych "
                        f"(ściana '{wall.id}' ma {len(wall.face_segment_ids)} lico – użyj 'resize_segment')."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        if operation.primary_segment_id not in wall.face_segment_ids:
            conflicts.append(
                EditConflict(
                    code="INVALID_WALL_FACE_REFERENCE",
                    affected_element_id=operation.primary_segment_id,
                    message_pl=(
                        f"Odcinek '{operation.primary_segment_id}' nie należy do ściany '{wall.id}'."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        opp_segment_id = (
            wall.face_segment_ids[1]
            if wall.face_segment_ids[0] == operation.primary_segment_id
            else wall.face_segment_ids[0]
        )
        primary_seg = segment_map.get(operation.primary_segment_id)
        opp_seg = segment_map.get(opp_segment_id)
        if primary_seg is None or opp_seg is None:
            conflicts.append(
                EditConflict(
                    code="MISSING_SEGMENT_REFERENCE",
                    affected_element_id=wall.id,
                    message_pl=f"Brak odcinków lic dla ściany '{wall.id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        if operation.anchor_vertex_id == primary_seg.start_vertex_id:
            primary_moving_id = primary_seg.end_vertex_id
        elif operation.anchor_vertex_id == primary_seg.end_vertex_id:
            primary_moving_id = primary_seg.start_vertex_id
        else:
            conflicts.append(
                EditConflict(
                    code="INVALID_ANCHOR_VERTEX",
                    affected_element_id=operation.anchor_vertex_id,
                    message_pl=(
                        f"Narożnik '{operation.anchor_vertex_id}' nie jest końcem lica "
                        f"'{primary_seg.id}'."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        p_ids = {primary_seg.start_vertex_id, primary_seg.end_vertex_id}
        o_ids = {opp_seg.start_vertex_id, opp_seg.end_vertex_id}
        if p_ids & o_ids:
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_COUPLED_WALL_FACES",
                    affected_element_id=wall.id,
                    message_pl=(
                        f"Lica ściany '{wall.id}' współdzielą narożnik – brak jednoznacznej "
                        f"geometrii ściany o niezerowej grubości."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        try:
            build_wall_geometry(apartment, wall)
        except GeometryError as exc:
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_COUPLED_WALL_FACES",
                    affected_element_id=wall.id,
                    message_pl=f"Nieprawidłowa geometria bazowa ściany '{wall.id}': {exc}",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        p_anchor = vertex_map[operation.anchor_vertex_id]
        p_moving = vertex_map[primary_moving_id]
        o_start = vertex_map[opp_seg.start_vertex_id]
        o_end = vertex_map[opp_seg.end_vertex_id]

        len1 = math.hypot(p_moving.x - p_anchor.x, p_moving.y - p_anchor.y)
        len2 = math.hypot(o_end.x - o_start.x, o_end.y - o_start.y)
        if len1 <= LENGTH_EPSILON or len2 <= LENGTH_EPSILON:
            conflicts.append(
                EditConflict(
                    code="DEGENERATE_SEGMENT",
                    affected_element_id=wall.id,
                    message_pl=f"Jedno z lic ściany '{wall.id}' ma zerową długość.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        u1 = ((p_moving.x - p_anchor.x) / len1, (p_moving.y - p_anchor.y) / len1)
        u2_raw = ((o_end.x - o_start.x) / len2, (o_end.y - o_start.y) / len2)
        dot_u = u1[0] * u2_raw[0] + u1[1] * u2_raw[1]
        if dot_u >= 0.0:
            o_anchor_id, o_moving_id = opp_seg.start_vertex_id, opp_seg.end_vertex_id
            u2 = u2_raw
        else:
            o_anchor_id, o_moving_id = opp_seg.end_vertex_id, opp_seg.start_vertex_id
            u2 = (-u2_raw[0], -u2_raw[1])

        # Condition 1: faces must be parallel (no tapered/wedge wall silent thickness change)
        cross_u = abs(u1[0] * u2[1] - u1[1] * u2[0])
        if cross_u > COUPLED_PARALLEL_CROSS_TOL:
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_COUPLED_WALL_FACES",
                    affected_element_id=wall.id,
                    message_pl=(
                        f"Lica '{primary_seg.id}' i '{opp_seg.id}' ściany '{wall.id}' nie są równoległe "
                        f"(ściana klinowa) – korekta powiązanych końców zmieniłaby grubość ściany. "
                        f"Użyj jawnej edycji narożników."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        o_anchor = vertex_map[o_anchor_id]
        o_moving = vertex_map[o_moving_id]

        # Condition 2: moving ends must be aligned across wall thickness (no overhanging corner)
        longitudinal_offset = (
            (o_moving.x - p_moving.x) * u1[0] + (o_moving.y - p_moving.y) * u1[1]
        )
        if abs(longitudinal_offset) > WALL_THICKNESS_TOLERANCE_M:
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_COUPLED_WALL_FACES",
                    affected_element_id=wall.id,
                    message_pl=(
                        f"Ruchome końce lic '{primary_seg.id}' ('{primary_moving_id}') i "
                        f"'{opp_seg.id}' ('{o_moving_id}') nie są wyrównane względem osi ściany "
                        f"(przesunięcie wzdłużne {format_pl_number(abs(longitudinal_offset) * 1000.0, 1)} mm > 10,0 mm). "
                        f"Brak jednoznacznego powiązania 1:1 – użyj jawnej edycji pojedynczego lica."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        delta_len = operation.new_length_m - len1
        shift_x = delta_len * u1[0]
        shift_y = delta_len * u1[1]

        new_p_x = p_moving.x + shift_x
        new_p_y = p_moving.y + shift_y
        new_o_x = o_moving.x + shift_x
        new_o_y = o_moving.y + shift_y

        # Verify opposite face does not collapse or invert
        proj_opp_after = (new_o_x - o_anchor.x) * u1[0] + (new_o_y - o_anchor.y) * u1[1]
        if proj_opp_after <= LENGTH_EPSILON:
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_COUPLED_WALL_FACES",
                    affected_element_id=opp_seg.id,
                    message_pl=(
                        f"Żądana długość ({format_pl_number(operation.new_length_m)} m) spowodowałaby "
                        f"odwrócenie lub wyzerowanie przeciwległego lica '{opp_seg.id}'."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        changed = abs(delta_len) > COORD_CHANGE_EPSILON
        new_p_v = p_moving.model_copy(
            update={
                "x": new_p_x if changed else p_moving.x,
                "y": new_p_y if changed else p_moving.y,
                "status": _downgrade_calculated_status(p_moving.status, changed),
            }
        )
        new_o_v = o_moving.model_copy(
            update={
                "x": new_o_x if changed else o_moving.x,
                "y": new_o_y if changed else o_moving.y,
                "status": _downgrade_calculated_status(o_moving.status, changed),
            }
        )
        new_primary_seg = primary_seg.model_copy(
            update={
                "source": operation.source if operation.source is not None else primary_seg.source,
                "status": (
                    operation.status
                    if operation.status is not None
                    else _downgrade_calculated_status(primary_seg.status, changed)
                ),
            }
        )
        new_opp_seg = opp_seg.model_copy(
            update={
                "status": _downgrade_calculated_status(opp_seg.status, changed),
            }
        )

        if changed:
            moved_origins[primary_moving_id] = "calculated"
            moved_origins[o_moving_id] = "calculated"
            _warn_structural(f"ściana '{wall.id}'", wall.structural_type)
            for s_item in apartment.boundary_segments:
                if (
                    s_item.start_vertex_id in moved_origins
                    or s_item.end_vertex_id in moved_origins
                ):
                    _warn_for_segment_and_walls(s_item.id)

        vert_updates = {primary_moving_id: new_p_v, o_moving_id: new_o_v}
        seg_updates = {primary_seg.id: new_primary_seg, opp_seg.id: new_opp_seg}
        new_vertices = tuple(vert_updates.get(v.id, v) for v in apartment.vertices)
        new_segments = tuple(seg_updates.get(s.id, s) for s in apartment.boundary_segments)
        new_walls = _clear_stale_explicit_wall_axes(apartment, set(moved_origins))
        candidate = apartment.model_copy(
            update={"vertices": new_vertices, "boundary_segments": new_segments, "walls": new_walls}
        )
        candidate = _downgrade_affected_segments_and_walls(
            candidate,
            set(moved_origins),
            explicit_segment_ids={primary_seg.id} if operation.status is not None else set(),
        )
        if changed:
            conflicts.extend(
                _check_other_walls_distortion(
                    apartment,
                    candidate,
                    exclude_wall_id=wall.id,
                    moved_vertex_ids=set(moved_origins),
                    source_wall_id=wall.id,
                )
            )
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 4. TranslateWallRigidOperation
    if isinstance(operation, TranslateWallRigidOperation):
        direct_targets.add(("wall", operation.wall_id))
        wall = wall_map.get(operation.wall_id)
        if wall is None:
            summary = f"Sztywne przesunięcie ściany '{operation.wall_id}'"
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.wall_id,
                    message_pl=f"Nie znaleziono ściany o identyfikatorze '{operation.wall_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        try:
            before_wgeom = build_wall_geometry(apartment, wall)
        except GeometryError as exc:
            summary = f"Sztywne przesunięcie ściany '{wall.id}'"
            conflicts.append(
                EditConflict(
                    code="AMBIGUOUS_WALL_GEOMETRY",
                    affected_element_id=wall.id,
                    message_pl=f"Nie można sztywno przesunąć ściany '{wall.id}' o niejednoznacznej geometrii: {exc}",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        seg_to_rooms = map_segments_to_rooms(apartment)
        if len(wall.face_segment_ids) == 2:
            s_a, s_b = segment_map[wall.face_segment_ids[0]], segment_map[wall.face_segment_ids[1]]
            if {s_a.start_vertex_id, s_a.end_vertex_id} & {s_b.start_vertex_id, s_b.end_vertex_id}:
                conflicts.append(
                    EditConflict(
                        code="AMBIGUOUS_WALL_GEOMETRY",
                        affected_element_id=wall.id,
                        message_pl=f"Lica ściany '{wall.id}' współdzielą narożnik – nie można wykonać sztywnego przesunięcia.",
                    )
                )
                return apartment, conflicts, moved_origins, f"Sztywne przesunięcie ściany '{wall.id}'", direct_targets, safety_warnings
            rooms_a = {r.id for r in seg_to_rooms.get(s_a.id, [])}
            rooms_b = {r.id for r in seg_to_rooms.get(s_b.id, [])}
            if len(rooms_a) != 1 or len(rooms_b) != 1 or rooms_a == rooms_b:
                conflicts.append(
                    EditConflict(
                        code="AMBIGUOUS_WALL_GEOMETRY",
                        affected_element_id=wall.id,
                        message_pl=f"Lica ściany '{wall.id}' nie rozdzielają jednoznacznie dwóch pomieszczeń.",
                    )
                )
                return apartment, conflicts, moved_origins, f"Sztywne przesunięcie ściany '{wall.id}'", direct_targets, safety_warnings

        if operation.normal_offset_m is not None:
            if len(wall.face_segment_ids) == 2:
                s_a = segment_map[wall.face_segment_ids[0]]
                s_b = segment_map[wall.face_segment_ids[1]]
                va1, vb1 = vertex_map[s_a.start_vertex_id], vertex_map[s_a.end_vertex_id]
                va2, vb2 = vertex_map[s_b.start_vertex_id], vertex_map[s_b.end_vertex_id]
                l1 = math.hypot(vb1.x - va1.x, vb1.y - va1.y)
                l2 = math.hypot(vb2.x - va2.x, vb2.y - va2.y)
                if l1 > LENGTH_EPSILON and l2 > LENGTH_EPSILON:
                    u1 = ((vb1.x - va1.x) / l1, (vb1.y - va1.y) / l1)
                    u2 = ((vb2.x - va2.x) / l2, (vb2.y - va2.y) / l2)
                    if abs(u1[0] * u2[1] - u1[1] * u2[0]) > COUPLED_PARALLEL_CROSS_TOL:
                        conflicts.append(
                            EditConflict(
                                code="AMBIGUOUS_WALL_NORMAL",
                                affected_element_id=wall.id,
                                message_pl=(
                                    f"Lica ściany '{wall.id}' nie są równoległe (ściana klinowa) – "
                                    f"normalna ściany jest niejednoznaczna. Użyj jawnego wektora (dx_m, dy_m)."
                                ),
                            )
                        )
                        return (
                            apartment,
                            conflicts,
                            moved_origins,
                            f"Sztywne przesunięcie ściany '{wall.id}'",
                            direct_targets,
                            safety_warnings,
                        )

            ref_seg = segment_map[wall.face_segment_ids[0]]
            ref_rooms = seg_to_rooms.get(ref_seg.id, [])
            if len(ref_rooms) != 1:
                conflicts.append(
                    EditConflict(
                        code="AMBIGUOUS_WALL_GEOMETRY",
                        affected_element_id=wall.id,
                        message_pl=f"Nie można wyznaczyć jednoznacznej normalnej dla ściany '{wall.id}'.",
                    )
                )
                return apartment, conflicts, moved_origins, f"Sztywne przesunięcie ściany '{wall.id}'", direct_targets, safety_warnings
            try:
                room_poly = build_room_polygon(ref_rooms[0], vertex_map)
                va, vb = vertex_map[ref_seg.start_vertex_id], vertex_map[ref_seg.end_vertex_id]
                out_nx, out_ny = compute_segment_outward_normal(room_poly, (va.x, va.y), (vb.x, vb.y))
            except GeometryError as exc:
                conflicts.append(
                    EditConflict(
                        code="AMBIGUOUS_WALL_GEOMETRY",
                        affected_element_id=wall.id,
                        message_pl=f"Błąd wyznaczenia normalnej ściany '{wall.id}': {exc}",
                    )
                )
                return apartment, conflicts, moved_origins, f"Sztywne przesunięcie ściany '{wall.id}'", direct_targets, safety_warnings
            dx = out_nx * operation.normal_offset_m
            dy = out_ny * operation.normal_offset_m
            summary = (
                f"Sztywne przesunięcie ściany '{wall.id}' wzdłuż normalnej o "
                f"{format_pl_number(operation.normal_offset_m)} m"
            )
        else:
            assert operation.dx_m is not None and operation.dy_m is not None
            dx, dy = operation.dx_m, operation.dy_m
            summary = (
                f"Sztywne przesunięcie ściany '{wall.id}' o wektor "
                f"({format_pl_number(dx)} m, {format_pl_number(dy)} m)"
            )

        wall_vertex_ids: set[str] = set()
        for sid in wall.face_segment_ids:
            seg = segment_map[sid]
            wall_vertex_ids.add(seg.start_vertex_id)
            wall_vertex_ids.add(seg.end_vertex_id)

        moved = math.hypot(dx, dy) > COORD_CHANGE_EPSILON
        new_vertices_list: list[Vertex] = []
        for v in apartment.vertices:
            if v.id in wall_vertex_ids:
                new_vertices_list.append(
                    v.model_copy(
                        update={
                            "x": v.x + dx if moved else v.x,
                            "y": v.y + dy if moved else v.y,
                            "status": _downgrade_calculated_status(v.status, moved),
                        }
                    )
                )
                if moved:
                    moved_origins[v.id] = "calculated"
            else:
                new_vertices_list.append(v)

        updated_wall = wall.model_copy(
            update={
                "source": operation.source if operation.source is not None else wall.source,
                "status": (
                    operation.status
                    if operation.status is not None
                    else _downgrade_calculated_status(wall.status, moved)
                ),
                "axis_start": (
                    Point2D(x=wall.axis_start.x + dx, y=wall.axis_start.y + dy)
                    if wall.axis_start is not None and moved
                    else wall.axis_start
                ),
                "axis_end": (
                    Point2D(x=wall.axis_end.x + dx, y=wall.axis_end.y + dy)
                    if wall.axis_end is not None and moved
                    else wall.axis_end
                ),
            }
        )
        base_walls = tuple(updated_wall if w.id == wall.id else w for w in apartment.walls)
        temp_apt = apartment.model_copy(
            update={"vertices": tuple(new_vertices_list), "walls": base_walls}
        )
        new_walls = _clear_stale_explicit_wall_axes(
            temp_apt, set(moved_origins), preserved_wall_ids={wall.id}
        )
        candidate = temp_apt.model_copy(update={"walls": new_walls})
        candidate = _downgrade_affected_segments_and_walls(
            candidate,
            set(moved_origins),
            explicit_wall_ids={wall.id} if operation.status is not None else set(),
        )

        if moved:
            _warn_structural(f"ściana '{wall.id}'", wall.structural_type)
            for s_item in apartment.boundary_segments:
                if (
                    s_item.start_vertex_id in moved_origins
                    or s_item.end_vertex_id in moved_origins
                ):
                    _warn_for_segment_and_walls(s_item.id)
            conflicts.extend(
                _check_other_walls_distortion(
                    apartment,
                    candidate,
                    exclude_wall_id=wall.id,
                    moved_vertex_ids=wall_vertex_ids,
                    source_wall_id=wall.id,
                )
            )

            # Sanity invariant: translated wall's own gap stays unchanged
            try:
                after_wgeom = build_wall_geometry(candidate, updated_wall)
                if (
                    before_wgeom.measured_gap_m is not None
                    and after_wgeom.measured_gap_m is not None
                    and abs(after_wgeom.measured_gap_m - before_wgeom.measured_gap_m) > 1e-6
                ):
                    conflicts.append(
                        EditConflict(
                            code="WALL_RIGIDITY_VIOLATED",
                            affected_element_id=wall.id,
                            message_pl=f"Przesunięcie naruszyło sztywność ściany '{wall.id}'.",
                        )
                    )
            except GeometryError as exc:
                conflicts.append(
                    EditConflict(
                        code="AMBIGUOUS_WALL_GEOMETRY",
                        affected_element_id=wall.id,
                        message_pl=f"Ściana '{wall.id}' utraciła poprawną geometrię: {exc}",
                    )
                )

        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 5. UpdateRoomOperation
    if isinstance(operation, UpdateRoomOperation):
        summary = f"Aktualizacja właściwości pomieszczenia '{operation.room_id}'"
        room = room_map.get(operation.room_id)
        if room is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.room_id,
                    message_pl=f"Nie znaleziono pomieszczenia o identyfikatorze '{operation.room_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        touches_height = (
            operation.clear_height
            or operation.height_m is not None
            or operation.height_source is not None
            or operation.height_status is not None
            or operation.height_uncertainty_m is not None
            or operation.clear_height_uncertainty
        )
        if touches_height:
            direct_targets.add(("room_height", room.id))

        updates: dict[str, object] = {}
        if operation.name is not None:
            updates["name"] = operation.name
        if operation.clear_height:
            updates["height_m"] = None
            updates["height_source"] = None
            updates["height_status"] = VerificationStatus.UNVERIFIED
            updates["height_uncertainty_m"] = None
        else:
            effective_height_m = (
                operation.height_m if operation.height_m is not None else room.height_m
            )
            if (
                effective_height_m is None
                and operation.height_status in _VERIFIED_HEIGHT_STATUSES
            ):
                conflicts.append(
                    EditConflict(
                        code="CANNOT_VERIFY_MISSING_VALUE",
                        affected_element_id=room.id,
                        message_pl=(
                            f"Nie można nadać statusu '{operation.height_status.value}' "
                            f"nieznanej (null) wysokości pomieszczenia '{room.id}'."
                        ),
                    )
                )
            if operation.height_m is not None:
                updates["height_m"] = operation.height_m
                if operation.height_status is None and operation.height_m != room.height_m:
                    updates["height_status"] = _downgrade_calculated_status(room.height_status, True)
            if operation.height_source is not None:
                updates["height_source"] = operation.height_source
            if operation.height_status is not None:
                updates["height_status"] = operation.height_status
            if operation.clear_height_uncertainty:
                updates["height_uncertainty_m"] = None
            elif operation.height_uncertainty_m is not None:
                updates["height_uncertainty_m"] = operation.height_uncertainty_m

        new_room = room.model_copy(update=updates)
        new_rooms = tuple(new_room if r.id == room.id else r for r in apartment.rooms)
        candidate = apartment.model_copy(update={"rooms": new_rooms})
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 6. UpdateSegmentOperation
    if isinstance(operation, UpdateSegmentOperation):
        direct_targets.add(("segment", operation.segment_id))
        summary = f"Aktualizacja właściwości odcinka '{operation.segment_id}'"
        seg = segment_map.get(operation.segment_id)
        if seg is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.segment_id,
                    message_pl=f"Nie znaleziono odcinka o identyfikatorze '{operation.segment_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        updates = {}
        if operation.structural_type is not None:
            updates["structural_type"] = operation.structural_type
            _warn_structural(f"odcinek '{seg.id}'", operation.structural_type)
        if operation.clear_thickness:
            updates["thickness_m"] = None
        elif operation.thickness_m is not None:
            updates["thickness_m"] = operation.thickness_m
            # Check consistency if segment belongs to a 2-face wall
            for w in apartment.walls:
                if len(w.face_segment_ids) == 2 and seg.id in w.face_segment_ids:
                    try:
                        wgeom = build_wall_geometry(apartment, w)
                    except GeometryError:
                        wgeom = None
                    if (
                        wgeom is not None
                        and wgeom.measured_gap_m is not None
                        and abs(wgeom.measured_gap_m - operation.thickness_m) > WALL_THICKNESS_TOLERANCE_M
                    ):
                        conflicts.append(
                            EditConflict(
                                code="WALL_THICKNESS_GEOMETRY_CONFLICT",
                                affected_element_id=seg.id,
                                message_pl=(
                                    f"Deklarowana grubość {format_pl_number(operation.thickness_m)} m "
                                    f"dla odcinka '{seg.id}' jest sprzeczna z rzeczywistym rozstawem lic "
                                    f"ściany '{w.id}' ({format_pl_number(wgeom.measured_gap_m)} m). "
                                    f"Zmiana grubości wymaga jawnego przesunięcia lica."
                                ),
                            )
                        )
        if operation.source is not None:
            updates["source"] = operation.source
        if operation.status is not None:
            updates["status"] = operation.status
        if operation.clear_uncertainty:
            updates["uncertainty_m"] = None
        elif operation.uncertainty_m is not None:
            updates["uncertainty_m"] = operation.uncertainty_m

        new_seg = seg.model_copy(update=updates)
        new_segments = tuple(new_seg if s.id == seg.id else s for s in apartment.boundary_segments)
        candidate = apartment.model_copy(update={"boundary_segments": new_segments})
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 7. UpdateWallOperation
    if isinstance(operation, UpdateWallOperation):
        direct_targets.add(("wall", operation.wall_id))
        summary = f"Aktualizacja właściwości ściany '{operation.wall_id}'"
        wall = wall_map.get(operation.wall_id)
        if wall is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.wall_id,
                    message_pl=f"Nie znaleziono ściany o identyfikatorze '{operation.wall_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        updates = {}
        if operation.structural_type is not None:
            updates["structural_type"] = operation.structural_type
            _warn_structural(f"ściana '{wall.id}'", operation.structural_type)
        if operation.clear_thickness:
            updates["thickness_m"] = None
            if len(wall.face_segment_ids) == 1:
                updates["axis_start"] = None
                updates["axis_end"] = None
        elif operation.thickness_m is not None:
            updates["thickness_m"] = operation.thickness_m
            if len(wall.face_segment_ids) == 1 and operation.thickness_m != wall.thickness_m:
                updates["axis_start"] = None
                updates["axis_end"] = None
            if len(wall.face_segment_ids) == 2:
                try:
                    wgeom = build_wall_geometry(apartment, wall)
                except GeometryError:
                    wgeom = None
                if (
                    wgeom is not None
                    and wgeom.measured_gap_m is not None
                    and abs(wgeom.measured_gap_m - operation.thickness_m) > WALL_THICKNESS_TOLERANCE_M
                ):
                    conflicts.append(
                        EditConflict(
                            code="WALL_THICKNESS_GEOMETRY_CONFLICT",
                            affected_element_id=wall.id,
                            message_pl=(
                                f"Deklarowana grubość {format_pl_number(operation.thickness_m)} m "
                                f"ściany 2-licowej '{wall.id}' koliduje z rzeczywistą odległością lic "
                                f"({format_pl_number(wgeom.measured_gap_m)} m). Zmiana grubości wymaga "
                                f"jawnej operacji geometrycznej przesunięcia lica."
                            ),
                        )
                    )
        if operation.source is not None:
            updates["source"] = operation.source
        if operation.status is not None:
            updates["status"] = operation.status
        if operation.clear_uncertainty:
            updates["uncertainty_m"] = None
        elif operation.uncertainty_m is not None:
            updates["uncertainty_m"] = operation.uncertainty_m

        new_wall = wall.model_copy(update=updates)
        new_walls = tuple(new_wall if w.id == wall.id else w for w in apartment.walls)
        candidate = apartment.model_copy(update={"walls": new_walls})
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 8. AddOpeningOperation
    if isinstance(operation, AddOpeningOperation):
        direct_targets.add(("opening", operation.opening_id))
        summary = (
            f"Dodanie otworu '{operation.opening_id}' ({operation.opening_type.value}) "
            f"na odcinku '{operation.segment_id}'"
        )
        new_opening = Opening(
            id=operation.opening_id,
            opening_type=operation.opening_type,
            segment_id=operation.segment_id,
            reference_vertex_id=operation.reference_vertex_id,
            distance_from_ref_m=operation.distance_from_ref_m,
            width_m=operation.width_m,
            height_m=operation.height_m,
            sill_height_m=operation.sill_height_m,
            swing_direction=operation.swing_direction,
            wall_id=operation.wall_id,
            connects_room_ids=operation.connects_room_ids,
            source=operation.source,
            status=operation.status,
            uncertainty_m=operation.uncertainty_m,
        )
        _warn_for_segment_and_walls(operation.segment_id, operation.wall_id)
        candidate = apartment.model_copy(update={"openings": (*apartment.openings, new_opening)})
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 9. UpdateOpeningOperation
    if isinstance(operation, UpdateOpeningOperation):
        direct_targets.add(("opening", operation.opening_id))
        summary = f"Aktualizacja otworu '{operation.opening_id}'"
        op_obj = opening_map.get(operation.opening_id)
        if op_obj is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.opening_id,
                    message_pl=f"Nie znaleziono otworu o identyfikatorze '{operation.opening_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings

        updates = {}
        for field_name in (
            "opening_type",
            "segment_id",
            "reference_vertex_id",
            "distance_from_ref_m",
            "width_m",
            "swing_direction",
            "connects_room_ids",
            "source",
            "status",
        ):
            val = getattr(operation, field_name)
            if val is not None:
                updates[field_name] = val
        if operation.clear_height:
            updates["height_m"] = None
        elif operation.height_m is not None:
            updates["height_m"] = operation.height_m
        if operation.clear_sill_height:
            updates["sill_height_m"] = None
        elif operation.sill_height_m is not None:
            updates["sill_height_m"] = operation.sill_height_m
        if operation.clear_wall_id:
            updates["wall_id"] = None
        elif operation.wall_id is not None:
            updates["wall_id"] = operation.wall_id
        if operation.clear_uncertainty:
            updates["uncertainty_m"] = None
        elif operation.uncertainty_m is not None:
            updates["uncertainty_m"] = operation.uncertainty_m

        new_op_obj = op_obj.model_copy(update=updates)
        _warn_for_segment_and_walls(op_obj.segment_id, op_obj.wall_id)
        if new_op_obj.segment_id != op_obj.segment_id or new_op_obj.wall_id != op_obj.wall_id:
            _warn_for_segment_and_walls(new_op_obj.segment_id, new_op_obj.wall_id)
        new_openings = tuple(new_op_obj if o.id == op_obj.id else o for o in apartment.openings)
        candidate = apartment.model_copy(update={"openings": new_openings})
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 10. DeleteOpeningOperation
    if isinstance(operation, DeleteOpeningOperation):
        direct_targets.add(("opening", operation.opening_id))
        summary = f"Usunięcie otworu '{operation.opening_id}'"
        op_to_del = opening_map.get(operation.opening_id)
        if op_to_del is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=operation.opening_id,
                    message_pl=f"Nie znaleziono otworu o identyfikatorze '{operation.opening_id}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
        _warn_for_segment_and_walls(op_to_del.segment_id, op_to_del.wall_id)
        new_openings = tuple(o for o in apartment.openings if o.id != operation.opening_id)
        candidate = apartment.model_copy(update={"openings": new_openings})
        return candidate, conflicts, moved_origins, summary, direct_targets, safety_warnings

    # 11. SetVerificationStatusOperation
    if isinstance(operation, SetVerificationStatusOperation):
        kind = operation.target_kind
        tid = operation.target_id
        action_word = (
            "Zatwierdzenie"
            if operation.new_status == VerificationStatus.APPROVED
            else f"Zmiana statusu na '{operation.new_status.value}'"
        )
        summary = f"{action_word} ({kind}: '{tid}')"
        if kind == "vertex":
            v = vertex_map.get(tid)
            if v is None:
                conflicts.append(
                    EditConflict(
                        code="ELEMENT_NOT_FOUND",
                        affected_element_id=tid,
                        message_pl=f"Nie znaleziono narożnika '{tid}'.",
                    )
                )
                return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
            if v.status == VerificationStatus.APPROVED and operation.new_status != VerificationStatus.APPROVED:
                summary = f"Odblokowanie zatwierdzonego narożnika '{tid}' → '{operation.new_status.value}'"
            new_vertices = tuple(
                item.model_copy(update={"status": operation.new_status}) if item.id == tid else item
                for item in apartment.vertices
            )
            return apartment.model_copy(update={"vertices": new_vertices}), conflicts, moved_origins, summary, direct_targets, safety_warnings

        if kind == "segment":
            s = segment_map.get(tid)
            if s is None:
                conflicts.append(
                    EditConflict(
                        code="ELEMENT_NOT_FOUND",
                        affected_element_id=tid,
                        message_pl=f"Nie znaleziono odcinka '{tid}'.",
                    )
                )
                return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
            if s.status == VerificationStatus.APPROVED and operation.new_status != VerificationStatus.APPROVED:
                summary = f"Odblokowanie zatwierdzonego odcinka '{tid}' → '{operation.new_status.value}'"
            new_segs = tuple(
                item.model_copy(update={"status": operation.new_status}) if item.id == tid else item
                for item in apartment.boundary_segments
            )
            return apartment.model_copy(update={"boundary_segments": new_segs}), conflicts, moved_origins, summary, direct_targets, safety_warnings

        if kind == "wall":
            w = wall_map.get(tid)
            if w is None:
                conflicts.append(
                    EditConflict(
                        code="ELEMENT_NOT_FOUND",
                        affected_element_id=tid,
                        message_pl=f"Nie znaleziono ściany '{tid}'.",
                    )
                )
                return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
            if w.status == VerificationStatus.APPROVED and operation.new_status != VerificationStatus.APPROVED:
                summary = f"Odblokowanie zatwierdzonej ściany '{tid}' → '{operation.new_status.value}'"
            new_walls = tuple(
                item.model_copy(update={"status": operation.new_status}) if item.id == tid else item
                for item in apartment.walls
            )
            return apartment.model_copy(update={"walls": new_walls}), conflicts, moved_origins, summary, direct_targets, safety_warnings

        if kind == "opening":
            o = opening_map.get(tid)
            if o is None:
                conflicts.append(
                    EditConflict(
                        code="ELEMENT_NOT_FOUND",
                        affected_element_id=tid,
                        message_pl=f"Nie znaleziono otworu '{tid}'.",
                    )
                )
                return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
            if o.status == VerificationStatus.APPROVED and operation.new_status != VerificationStatus.APPROVED:
                summary = f"Odblokowanie zatwierdzonego otworu '{tid}' → '{operation.new_status.value}'"
            new_ops = tuple(
                item.model_copy(update={"status": operation.new_status}) if item.id == tid else item
                for item in apartment.openings
            )
            return apartment.model_copy(update={"openings": new_ops}), conflicts, moved_origins, summary, direct_targets, safety_warnings

        # room_height
        r = room_map.get(tid)
        if r is None:
            conflicts.append(
                EditConflict(
                    code="ELEMENT_NOT_FOUND",
                    affected_element_id=tid,
                    message_pl=f"Nie znaleziono pomieszczenia '{tid}'.",
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
        if operation.new_status in _VERIFIED_HEIGHT_STATUSES and r.height_m is None:
            code = (
                "CANNOT_APPROVE_MISSING_VALUE"
                if operation.new_status == VerificationStatus.APPROVED
                else "CANNOT_VERIFY_MISSING_VALUE"
            )
            conflicts.append(
                EditConflict(
                    code=code,
                    affected_element_id=tid,
                    message_pl=(
                        f"Nie można nadać statusu '{operation.new_status.value}' "
                        f"nieznanej (null) wysokości pomieszczenia '{tid}'."
                    ),
                )
            )
            return apartment, conflicts, moved_origins, summary, direct_targets, safety_warnings
        if r.height_status == VerificationStatus.APPROVED and operation.new_status != VerificationStatus.APPROVED:
            summary = f"Odblokowanie zatwierdzonej wysokości pomieszczenia '{tid}' → '{operation.new_status.value}'"
        new_rooms = tuple(
            item.model_copy(update={"height_status": operation.new_status}) if item.id == tid else item
            for item in apartment.rooms
        )
        return apartment.model_copy(update={"rooms": new_rooms}), conflicts, moved_origins, summary, direct_targets, safety_warnings

    raise EditBlockedError(f"Nieobsługiwany typ operacji: {operation!r}")


def _compute_deltas(
    before: Apartment,
    after: Apartment,
    before_metrics: ApartmentMetrics | None,
    after_metrics: ApartmentMetrics | None,
    moved_origins: dict[str, str],
    after_validation_error_ids: set[str],
) -> tuple[
    tuple[str, ...],
    tuple[VertexDelta, ...],
    tuple[SegmentDelta, ...],
    tuple[RoomMetricsDelta, ...],
    tuple[OpeningImpact, ...],
]:
    changed_ids: list[str] = []

    def _mark(elem_id: str) -> None:
        if elem_id not in changed_ids:
            changed_ids.append(elem_id)

    before_verts = {v.id: v for v in before.vertices}
    after_verts = {v.id: v for v in after.vertices}

    vertex_deltas: list[VertexDelta] = []
    moved_ids: set[str] = set()
    for vid, bv in before_verts.items():
        av = after_verts.get(vid)
        if av is None:
            _mark(vid)
            continue
        if av != bv:
            _mark(vid)
        dx = av.x - bv.x
        dy = av.y - bv.y
        disp = math.hypot(dx, dy)
        if disp > COORD_CHANGE_EPSILON:
            moved_ids.add(vid)
            origin = moved_origins.get(vid, "calculated")
            vertex_deltas.append(
                VertexDelta(
                    vertex_id=vid,
                    old_x=bv.x,
                    old_y=bv.y,
                    new_x=av.x,
                    new_y=av.y,
                    dx_m=dx,
                    dy_m=dy,
                    displacement_m=disp,
                    coordinate_origin="user_input" if origin == "user_input" else "calculated",
                )
            )

    # Segment deltas
    before_segs = {s.id: s for s in before.boundary_segments}
    after_segs = {s.id: s for s in after.boundary_segments}
    segment_deltas: list[SegmentDelta] = []
    for sid, bs in before_segs.items():
        as_ = after_segs.get(sid)
        if as_ is None:
            _mark(sid)
            continue
        if as_ != bs:
            _mark(sid)
        b_s = before_verts.get(bs.start_vertex_id)
        b_e = before_verts.get(bs.end_vertex_id)
        a_s = after_verts.get(as_.start_vertex_id)
        a_e = after_verts.get(as_.end_vertex_id)
        if b_s and b_e and a_s and a_e:
            old_len = math.hypot(b_e.x - b_s.x, b_e.y - b_s.y)
            new_len = math.hypot(a_e.x - a_s.x, a_e.y - a_s.y)
            old_ang = _segment_angle_deg(b_s.x, b_s.y, b_e.x, b_e.y)
            new_ang = _segment_angle_deg(a_s.x, a_s.y, a_e.x, a_e.y)
            ang_delta = _shortest_angle_delta_deg(old_ang, new_ang)
            len_delta = new_len - old_len
            if (
                abs(len_delta) > COORD_CHANGE_EPSILON
                or abs(ang_delta) > 1e-9
                or bs.start_vertex_id in moved_ids
                or bs.end_vertex_id in moved_ids
            ):
                _mark(sid)
                segment_deltas.append(
                    SegmentDelta(
                        segment_id=sid,
                        old_length_m=old_len,
                        new_length_m=new_len,
                        delta_length_m=len_delta,
                        old_angle_deg=old_ang,
                        new_angle_deg=new_ang,
                        delta_angle_deg=ang_delta,
                    )
                )

    # Walls changed
    before_walls = {w.id: w for w in before.walls}
    after_walls = {w.id: w for w in after.walls}
    for wid, bw in before_walls.items():
        aw = after_walls.get(wid)
        if aw != bw or any(
            before_segs[sid].start_vertex_id in moved_ids or before_segs[sid].end_vertex_id in moved_ids
            for sid in bw.face_segment_ids
            if sid in before_segs
        ):
            _mark(wid)

    # Room metrics deltas
    bm_map = {r.room_id: r for r in before_metrics.rooms} if before_metrics is not None else {}
    am_map = {r.room_id: r for r in after_metrics.rooms} if after_metrics is not None else {}
    before_rooms = {r.id: r for r in before.rooms}
    room_deltas: list[RoomMetricsDelta] = []

    def _opt_delta(old_v: float | None, new_v: float | None) -> float | None:
        if old_v is None or new_v is None:
            return None
        return new_v - old_v

    for room in after.rooms:
        br = before_rooms.get(room.id)
        bm = bm_map.get(room.id)
        am = am_map.get(room.id)
        if br != room or any(vid in moved_ids for vid in room.vertex_ids):
            _mark(room.id)
        elif bm is not None and am is not None and (
            abs(am.area_m2 - bm.area_m2) > COORD_CHANGE_EPSILON
            or am.net_wall_surface_m2 != bm.net_wall_surface_m2
        ):
            _mark(room.id)

        room_deltas.append(
            RoomMetricsDelta(
                room_id=room.id,
                room_name=room.name,
                old_area_m2=bm.area_m2 if bm else None,
                new_area_m2=am.area_m2 if am else None,
                delta_area_m2=_opt_delta(bm.area_m2 if bm else None, am.area_m2 if am else None),
                old_perimeter_m=bm.perimeter_m if bm else None,
                new_perimeter_m=am.perimeter_m if am else None,
                delta_perimeter_m=_opt_delta(
                    bm.perimeter_m if bm else None, am.perimeter_m if am else None
                ),
                old_volume_m3=bm.volume_m3 if bm else None,
                new_volume_m3=am.volume_m3 if am else None,
                delta_volume_m3=_opt_delta(bm.volume_m3 if bm else None, am.volume_m3 if am else None),
                old_gross_wall_surface_m2=bm.gross_wall_surface_m2 if bm else None,
                new_gross_wall_surface_m2=am.gross_wall_surface_m2 if am else None,
                delta_gross_wall_surface_m2=_opt_delta(
                    bm.gross_wall_surface_m2 if bm else None,
                    am.gross_wall_surface_m2 if am else None,
                ),
                old_net_wall_surface_m2=bm.net_wall_surface_m2 if bm else None,
                new_net_wall_surface_m2=am.net_wall_surface_m2 if am else None,
                delta_net_wall_surface_m2=_opt_delta(
                    bm.net_wall_surface_m2 if bm else None,
                    am.net_wall_surface_m2 if am else None,
                ),
            )
        )

    # Opening impacts
    before_ops = {o.id: o for o in before.openings}
    after_ops = {o.id: o for o in after.openings}
    opening_impacts: list[OpeningImpact] = []

    for oid, aop in after_ops.items():
        valid_after = oid not in after_validation_error_ids
        if oid not in before_ops:
            _mark(oid)
            opening_impacts.append(
                OpeningImpact(
                    opening_id=oid,
                    segment_id=aop.segment_id,
                    change_kind="added",
                    valid_after=valid_after,
                    message_pl=(
                        f"Dodano otwór '{oid}' na odcinku '{aop.segment_id}'."
                        if valid_after
                        else f"Dodany otwór '{oid}' zawiera błędy walidacji."
                    ),
                )
            )
        elif aop != before_ops[oid]:
            _mark(oid)
            opening_impacts.append(
                OpeningImpact(
                    opening_id=oid,
                    segment_id=aop.segment_id,
                    change_kind="updated" if valid_after else "invalidated",
                    valid_after=valid_after,
                    message_pl=(
                        f"Zaktualizowano otwór '{oid}'."
                        if valid_after
                        else f"Zaktualizowany otwór '{oid}' nie mieści się lub koliduje z geometrią."
                    ),
                )
            )
        else:
            host_seg = after_segs.get(aop.segment_id)
            touched = host_seg is not None and (
                host_seg.start_vertex_id in moved_ids or host_seg.end_vertex_id in moved_ids
            )
            if not touched:
                shared_w = get_shared_wall_for_opening(after, aop)
                if shared_w is not None:
                    touched = any(
                        after_segs[sid].start_vertex_id in moved_ids
                        or after_segs[sid].end_vertex_id in moved_ids
                        for sid in shared_w.face_segment_ids
                        if sid in after_segs
                    )
            if touched or not valid_after:
                _mark(oid)
                opening_impacts.append(
                    OpeningImpact(
                        opening_id=oid,
                        segment_id=aop.segment_id,
                        change_kind="shifted" if valid_after else "invalidated",
                        valid_after=valid_after,
                        message_pl=(
                            f"Położenie otworu '{oid}' zostało przeliczone po zmianie ściany."
                            if valid_after
                            else f"Otwór '{oid}' wykracza poza zmieniony odcinek lub koliduje po edycji."
                        ),
                    )
                )

    for oid, bop in before_ops.items():
        if oid not in after_ops:
            _mark(oid)
            opening_impacts.append(
                OpeningImpact(
                    opening_id=oid,
                    segment_id=bop.segment_id,
                    change_kind="deleted",
                    valid_after=True,
                    message_pl=f"Usunięto otwór '{oid}' z odcinka '{bop.segment_id}'.",
                )
            )

    return (
        tuple(changed_ids),
        tuple(vertex_deltas),
        tuple(segment_deltas),
        tuple(room_deltas),
        tuple(opening_impacts),
    )


def _preview_with_candidate(
    apartment: Apartment,
    operation: EditOperation,
    *,
    base_revision: int = 0,
    expected_revision: int | None = None,
    include_proposed_scene: bool = True,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> tuple[EditImpactPreview, Apartment]:
    """Internal worker returning both the typed preview and the pure candidate Apartment."""
    preview_id = f"prev_{uuid.uuid4().hex[:12]}"
    stale_expected: int | None = None
    if operation.expected_revision is not None and operation.expected_revision != base_revision:
        stale_expected = operation.expected_revision
    elif expected_revision is not None and expected_revision != base_revision:
        stale_expected = expected_revision

    if stale_expected is not None:
        base_report = validate_apartment(apartment)
        stale_msg = (
            f"Nieaktualna rewizja modelu: operacja oczekuje rewizji {stale_expected}, "
            f"a bieżąca rewizja to {base_revision}. Wymagane ponowne przeliczenie podglądu."
        )
        preview = EditImpactPreview(
            preview_id=preview_id,
            base_revision=base_revision,
            operation_type=operation.operation,
            operation_summary_pl=f"Odrzucona operacja '{operation.operation}' (nieaktualna rewizja)",
            stale_revision=True,
            conflicts=(
                EditConflict(
                    code="STALE_REVISION",
                    affected_element_id=None,
                    message_pl=stale_msg,
                ),
            ),
            validation=base_report,
            can_apply=False,
            blocking_reasons_pl=(stale_msg,),
            proposed_scene=None,
        )
        return preview, apartment

    candidate, conflicts, moved_origins, summary_pl, direct_targets, safety_warnings = _build_candidate(
        apartment, operation
    )
    approved_violations = _find_approved_violations(apartment, candidate, operation, direct_targets)

    # Validate candidate deterministically without mutating anything
    cand_report = validate_apartment(candidate)

    before_metrics: ApartmentMetrics | None = None
    try:
        if validate_apartment(apartment).is_valid:
            before_metrics = calculate_apartment_metrics(apartment)
    except GeometryError:
        before_metrics = None

    # NEVER compute room metrics on invalid polygons or overlapping rooms
    after_metrics: ApartmentMetrics | None = None
    if cand_report.is_valid:
        try:
            after_metrics = calculate_apartment_metrics(candidate)
        except GeometryError:
            after_metrics = None

    error_element_ids: set[str] = set()
    for issue in cand_report.issues:
        if issue.severity != ValidationSeverity.ERROR:
            continue
        if issue.affected_element_id:
            error_element_ids.add(issue.affected_element_id)
        if issue.code == "OVERLAPPING_OPENINGS":
            for op_obj in candidate.openings:
                if f"'{op_obj.id}'" in issue.message:
                    error_element_ids.add(op_obj.id)

    changed_ids, v_deltas, s_deltas, r_deltas, op_impacts = _compute_deltas(
        before=apartment,
        after=candidate,
        before_metrics=before_metrics,
        after_metrics=after_metrics,
        moved_origins=moved_origins,
        after_validation_error_ids=error_element_ids,
    )

    blocking: list[str] = []
    for c in conflicts:
        blocking.append(c.message_pl)
    for av in approved_violations:
        blocking.append(av.message_pl)
    for issue in cand_report.issues:
        if issue.severity == ValidationSeverity.ERROR:
            blocking.append(issue.message)

    can_apply = (
        len(conflicts) == 0
        and len(approved_violations) == 0
        and cand_report.is_valid
    )

    proposed_scene = None
    if include_proposed_scene:
        try:
            proposed_scene = build_scene(
                candidate,
                revision=base_revision + 1 if can_apply else base_revision,
                validation_report=cand_report,
                allow_invalid=True,
                underlay_base_dir=underlay_base_dir,
                allowed_root=allowed_root,
            )
        except (GeometryError, ValueError):
            proposed_scene = None

    # Deduplicate safety warnings preserving order
    unique_safety = tuple(dict.fromkeys(safety_warnings))

    preview = EditImpactPreview(
        preview_id=preview_id,
        base_revision=base_revision,
        operation_type=operation.operation,
        operation_summary_pl=summary_pl,
        stale_revision=False,
        changed_element_ids=changed_ids,
        moved_vertices=v_deltas,
        segment_deltas=s_deltas,
        room_deltas=r_deltas,
        opening_impacts=op_impacts,
        conflicts=tuple(conflicts),
        approved_violations=tuple(approved_violations),
        safety_warnings=unique_safety,
        validation=cand_report,
        can_apply=can_apply,
        blocking_reasons_pl=tuple(blocking),
        proposed_scene=proposed_scene,
    )
    return preview, candidate


def preview_operation(
    apartment: Apartment,
    operation: EditOperation,
    *,
    base_revision: int = 0,
    expected_revision: int | None = None,
    include_proposed_scene: bool = True,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> EditImpactPreview:
    """Compute a pure dry-run EditImpactPreview without mutating input data or revision."""
    preview, _ = _preview_with_candidate(
        apartment,
        operation,
        base_revision=base_revision,
        expected_revision=expected_revision,
        include_proposed_scene=include_proposed_scene,
        underlay_base_dir=underlay_base_dir,
        allowed_root=allowed_root,
    )
    return preview


def apply_operation(
    apartment: Apartment,
    operation: EditOperation,
    *,
    base_revision: int = 0,
    expected_revision: int | None = None,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> EditApplyResult:
    """Validate and apply an EditOperation purely, returning a new Apartment and revision + 1.

    Raises:
        StaleRevisionError: if expected_revision != base_revision.
        ApprovedElementProtectedError: if any APPROVED element is modified directly/indirectly.
        EditBlockedError: if any geometric conflict or validation ERROR occurs.
    """
    preview, candidate = _preview_with_candidate(
        apartment,
        operation,
        base_revision=base_revision,
        expected_revision=expected_revision,
        include_proposed_scene=True,
        underlay_base_dir=underlay_base_dir,
        allowed_root=allowed_root,
    )
    if preview.stale_revision:
        raise StaleRevisionError(
            "; ".join(preview.blocking_reasons_pl) or "Nieaktualna rewizja modelu.",
            preview=preview,
        )
    if preview.approved_violations:
        raise ApprovedElementProtectedError(
            "; ".join(v.message_pl for v in preview.approved_violations),
            preview=preview,
        )
    if not preview.can_apply:
        raise EditBlockedError(
            "; ".join(preview.blocking_reasons_pl) or "Operacja została zablokowana przez walidację.",
            preview=preview,
        )

    new_revision = base_revision + 1
    scene = (
        preview.proposed_scene
        if preview.proposed_scene is not None and preview.proposed_scene.revision == new_revision
        else build_scene(
            candidate,
            revision=new_revision,
            validation_report=preview.validation,
            underlay_base_dir=underlay_base_dir,
            allowed_root=allowed_root,
        )
    )
    return EditApplyResult(
        apartment=candidate,
        previous_revision=base_revision,
        new_revision=new_revision,
        preview=preview,
        scene=scene,
    )
