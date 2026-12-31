"""Deterministic SE(2) multi-room stitching engine for Android / non-LiDAR captures (v1.2 – TASK 012A).

Design guarantees:
- Pure functions: never mutates input bundles or room specs, zero disk/network I/O.
- Reuses ``reconstruct_polygon_from_measurements()`` from ``triangulation.py`` for non-90° rooms.
- Applies exact rigid ``SE(2)`` transforms (rotation + translation only — zero scaling, zero shear).
- Preserves honest provenance:
  - ``arcore_corners`` ALWAYS uses ``MeasurementSource.ARCORE`` and ``VerificationStatus.UNVERIFIED``.
  - ``triangulation`` only reaches ``CROSS_CHECKED`` when check diagonals exist within tolerance
    AND source is ``laser_measurement`` / ``manual_measurement``.
  - Missing ``height_m`` stays ``None``; missing ``wall_thickness_m`` on a stitch link places rooms
    flush (gap ``0.0 m``) with an explicit ``MISSING_WALL_THICKNESS_GAP_ZERO`` warning (never guesses 0.12 m).
- Never auto-stretches or auto-repairs loop-closure errors or room overlaps.
"""

from __future__ import annotations

import math
from collections import deque

from pydantic import BaseModel, ConfigDict

from scan2plan.geometry import LENGTH_EPSILON
from scan2plan.mobile_capture_models import (
    CapturedRoomInput,
    MobileCaptureBundle,
    MobileCaptureError,
    RoomStitchLink,
)
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Opening,
    Point2D,
    Room,
    StructuralType,
    SwingDirection,
    ValidationReport,
    VerificationStatus,
    Vertex,
)
from scan2plan.triangulation import (
    TriangulationError,
    TriangulationResult,
    reconstruct_polygon_from_measurements,
)
from scan2plan.validation import validate_apartment


class StitchError(MobileCaptureError):
    """Raised when a capture bundle cannot be reconstructed into a stitched polygon layout."""


class LoopClosureDiagnostic(BaseModel):
    """Residual position/angle error when a stitch link closes a cycle in the room graph."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    link_id: str
    from_room_id: str
    to_room_id: str
    position_error_mm: float
    angle_error_deg: float


class RoomStitchSummary(BaseModel):
    """Per-room reconstruction provenance and triangulation diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    room_id: str
    room_name: str
    mode: str
    source: MeasurementSource
    status: VerificationStatus
    vertex_count: int
    translation_m: Point2D
    rotation_deg: float
    disconnected: bool = False
    convexity_unverified: bool = False
    max_diagonal_discrepancy_m: float | None = None


class StitchDiagnostics(BaseModel):
    """Complete diagnostics returned alongside the stitched ``Apartment`` model."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    rooms: tuple[RoomStitchSummary, ...]
    loop_closures: tuple[LoopClosureDiagnostic, ...] = ()
    disconnected_room_ids: tuple[str, ...] = ()
    control_measurement_count: int = 0
    warnings_pl: tuple[str, ...] = ()


def _signed_area(pts: tuple[Point2D, ...]) -> float:
    n = len(pts)
    return 0.5 * sum(
        pts[i].x * pts[(i + 1) % n].y - pts[(i + 1) % n].x * pts[i].y
        for i in range(n)
    )


def _apply_se2(pt: Point2D, theta_rad: float, tx: float, ty: float) -> Point2D:
    c = math.cos(theta_rad)
    s = math.sin(theta_rad)
    return Point2D(x=pt.x * c - pt.y * s + tx, y=pt.x * s + pt.y * c + ty)


def _normalize_angle_deg(rad: float) -> float:
    deg = math.degrees(math.atan2(math.sin(rad), math.cos(rad)))
    return deg


def _reconstruct_local_room(
    spec: CapturedRoomInput,
) -> tuple[tuple[Point2D, ...], MeasurementSource, VerificationStatus, TriangulationResult | None]:
    tri_res: TriangulationResult | None = None

    if spec.mode == "rectangle":
        assert spec.width_m is not None and spec.length_m is not None
        pts = (
            Point2D(x=0.0, y=0.0),
            Point2D(x=spec.width_m, y=0.0),
            Point2D(x=spec.width_m, y=spec.length_m),
            Point2D(x=0.0, y=spec.length_m),
        )
        effective_source = spec.source
        if effective_source in {MeasurementSource.LASER_MEASUREMENT, MeasurementSource.MANUAL_MEASUREMENT}:
            status = VerificationStatus.MEASURED
        else:
            status = VerificationStatus.UNVERIFIED
        return pts, effective_source, status, None

    if spec.mode == "triangulation":
        try:
            tri_res = reconstruct_polygon_from_measurements(
                side_lengths_m=spec.side_lengths_m,
                diagonals=spec.diagonals,
                triangle_orientations=spec.triangle_orientations,
                check_tolerance_m=spec.check_tolerance_m,
            )
        except TriangulationError as exc:
            raise StitchError(f"Błąd triangulacji pokoju '{spec.room_id}': {exc}") from exc
        pts = tri_res.coordinates
        effective_source = spec.source
        if (
            tri_res.check_discrepancies_m
            and tri_res.within_tolerance
            and not tri_res.convexity_unverified
            and effective_source in {MeasurementSource.LASER_MEASUREMENT, MeasurementSource.MANUAL_MEASUREMENT}
        ):
            status = VerificationStatus.CROSS_CHECKED
        else:
            status = VerificationStatus.UNVERIFIED
        return pts, effective_source, status, tri_res

    # arcore_corners: strictly forced to ARCORE + UNVERIFIED (never trusted without checks)
    pts = spec.corners_m
    if abs(_signed_area(pts)) <= 1e-6:
        raise StitchError(f"Narożniki ARCore pokoju '{spec.room_id}' mają zerową powierzchnię.")
    return pts, MeasurementSource.ARCORE, VerificationStatus.UNVERIFIED, None


def _segment_frame(
    pts: tuple[Point2D, ...],
    seg_index: int,
    room_id: str,
) -> tuple[Point2D, Point2D, float, float, float, float, float]:
    """Return ``(p0, p1, ux, uy, nx_out, ny_out, length)`` for segment ``seg_index``."""
    n = len(pts)
    if seg_index < 0 or seg_index >= n:
        raise StitchError(
            f"Nieprawidłowy indeks odcinka {seg_index} dla pokoju '{room_id}' (liczba odcinków: {n})."
        )
    p0 = pts[seg_index]
    p1 = pts[(seg_index + 1) % n]
    dx = p1.x - p0.x
    dy = p1.y - p0.y
    length = math.hypot(dx, dy)
    if length <= LENGTH_EPSILON:
        raise StitchError(f"Zerowa długość odcinka {seg_index} w pokoju '{room_id}'.")
    ux, uy = dx / length, dy / length
    ccw = _signed_area(pts) >= 0.0
    if ccw:
        nx_out, ny_out = uy, -ux
    else:
        nx_out, ny_out = -uy, ux
    return p0, p1, ux, uy, nx_out, ny_out, length


def _compute_se2_for_link(
    src_pts_world: tuple[Point2D, ...],
    dst_pts_local: tuple[Point2D, ...],
    link: RoomStitchLink,
    *,
    reverse: bool,
) -> tuple[float, float, float, Point2D]:
    """Compute rigid SE(2) ``(theta_rad, tx, ty, expected_dst_p0)`` placing dst against src.

    Handles both matching orientations (CCW/CCW or CW/CW) and mixed CW/CCW polygons (e.g.
    ``arcore_corners`` entered clockwise joined to a CCW rectangle) without overlap.
    """
    src_room = link.to_room_id if reverse else link.from_room_id
    src_idx = link.to_segment_index if reverse else link.from_segment_index
    dst_room = link.from_room_id if reverse else link.to_room_id
    dst_idx = link.from_segment_index if reverse else link.to_segment_index
    gap = link.wall_thickness_m if link.wall_thickness_m is not None else 0.0

    s0, s1, sux, suy, snx, sny, slen = _segment_frame(src_pts_world, src_idx, src_room)
    d0, _d1, dux, duy, _dnx, _dny, dlen = _segment_frame(dst_pts_local, dst_idx, dst_room)

    same_orientation = (_signed_area(src_pts_world) >= 0.0) == (_signed_area(dst_pts_local) >= 0.0)
    if same_orientation:
        # Collinear opposite directions -> outward normals point at each other.
        theta_target = math.atan2(-suy, -sux)
        theta_src = math.atan2(duy, dux)
        theta = theta_target - theta_src
        effective_offset = (link.offset_along_m + slen - dlen) if reverse else link.offset_along_m
        expected_d0 = Point2D(
            x=s1.x + snx * gap + (-sux) * effective_offset,
            y=s1.y + sny * gap + (-suy) * effective_offset,
        )
    else:
        # Opposite CW/CCW winding -> parallel edge directions give opposite outward normals.
        theta_target = math.atan2(suy, sux)
        theta_src = math.atan2(duy, dux)
        theta = theta_target - theta_src
        if reverse:
            expected_d0 = Point2D(
                x=s0.x + snx * gap - sux * link.offset_along_m,
                y=s0.y + sny * gap - suy * link.offset_along_m,
            )
        else:
            expected_d0 = Point2D(
                x=s0.x + snx * gap + sux * link.offset_along_m,
                y=s0.y + sny * gap + suy * link.offset_along_m,
            )
    rot_d0 = _apply_se2(d0, theta, 0.0, 0.0)
    tx = expected_d0.x - rot_d0.x
    ty = expected_d0.y - rot_d0.y
    return theta, tx, ty, expected_d0


def stitch_capture_bundle(bundle: MobileCaptureBundle) -> tuple[Apartment, StitchDiagnostics, ValidationReport]:
    """Deterministically reconstruct and rigidly stitch rooms from a ``MobileCaptureBundle``."""
    warnings: list[str] = []
    local_data: dict[
        str,
        tuple[
            CapturedRoomInput,
            tuple[Point2D, ...],
            MeasurementSource,
            VerificationStatus,
            TriangulationResult | None,
        ],
    ] = {}

    for r in bundle.rooms:
        pts, src, status, tri_res = _reconstruct_local_room(r)
        local_data[r.room_id] = (r, pts, src, status, tri_res)
        if r.mode == "arcore_corners":
            warnings.append(
                f"Pokój '{r.room_id}' pochodzi z ARCore — oznaczony jako UNVERIFIED (wymaga pomiaru kontrolnego)."
            )
        if tri_res is not None and tri_res.convexity_unverified:
            warnings.append(
                f"Pokój '{r.room_id}': niezweryfikowana wypukłość (dodaj przekątną kontrolną)."
            )
        if tri_res is not None and tri_res.check_discrepancies_m and not tri_res.within_tolerance:
            warnings.append(
                f"Pokój '{r.room_id}': przekątna kontrolna przekracza tolerancję "
                f"(odchyłka maks. {tri_res.max_discrepancy_m * 1000.0:.1f} mm > "
                f"{r.check_tolerance_m * 1000.0:.1f} mm) — status UNVERIFIED."
            )

    # Validate stitch link segment indices early and warn on missing wall thickness.
    adjacency: dict[str, list[tuple[str, RoomStitchLink, bool]]] = {r.room_id: [] for r in bundle.rooms}
    for lk in bundle.stitch_links:
        if lk.wall_thickness_m is None:
            warnings.append(
                f"MISSING_WALL_THICKNESS_GAP_ZERO: połączenie '{lk.link_id}' nie ma grubości ściany — "
                "pokoje złożone na styk (0,0 m) tylko do podglądu; przed importem wpisz zmierzoną grubość ściany "
                "(walidator blokuje wspólną krawędź bez ściany, nie zgadujemy grubości)."
            )
        src_pts = local_data[lk.from_room_id][1]
        dst_pts = local_data[lk.to_room_id][1]
        _segment_frame(src_pts, lk.from_segment_index, lk.from_room_id)
        _segment_frame(dst_pts, lk.to_segment_index, lk.to_room_id)
        adjacency[lk.from_room_id].append((lk.to_room_id, lk, False))
        adjacency[lk.to_room_id].append((lk.from_room_id, lk, True))

    placed_world: dict[str, tuple[Point2D, ...]] = {}
    placed_xform: dict[str, tuple[float, float, float]] = {}
    disconnected_ids: list[str] = []
    loop_closures: list[LoopClosureDiagnostic] = []
    seen_closure_links: set[str] = set()

    anchor_id = bundle.rooms[0].room_id
    placed_world[anchor_id] = local_data[anchor_id][1]
    placed_xform[anchor_id] = (0.0, 0.0, 0.0)
    queue: deque[str] = deque([anchor_id])

    while True:
        while queue:
            curr_id = queue.popleft()
            curr_world = placed_world[curr_id]
            for nxt_id, lk, is_rev in adjacency[curr_id]:
                _spec, nxt_local, _src, _st, _tri = local_data[nxt_id]
                if nxt_id not in placed_world:
                    seen_closure_links.add(lk.link_id)
                    theta, tx, ty, _exp = _compute_se2_for_link(curr_world, nxt_local, lk, reverse=is_rev)
                    placed_xform[nxt_id] = (theta, tx, ty)
                    placed_world[nxt_id] = tuple(_apply_se2(p, theta, tx, ty) for p in nxt_local)
                    queue.append(nxt_id)
                elif lk.link_id not in seen_closure_links:
                    seen_closure_links.add(lk.link_id)
                    theta_exp, _tx_exp, _ty_exp, exp_d0 = _compute_se2_for_link(
                        curr_world, nxt_local, lk, reverse=is_rev
                    )
                    dst_idx = lk.from_segment_index if is_rev else lk.to_segment_index
                    actual_d0 = placed_world[nxt_id][dst_idx]
                    pos_err_mm = math.hypot(actual_d0.x - exp_d0.x, actual_d0.y - exp_d0.y) * 1000.0
                    actual_theta = placed_xform[nxt_id][0]
                    ang_err_deg = abs(_normalize_angle_deg(actual_theta - theta_exp))
                    loop_closures.append(
                        LoopClosureDiagnostic(
                            link_id=lk.link_id,
                            from_room_id=lk.from_room_id,
                            to_room_id=lk.to_room_id,
                            position_error_mm=pos_err_mm,
                            angle_error_deg=ang_err_deg,
                        )
                    )
                    if pos_err_mm > 1.0 or ang_err_deg > 0.1:
                        warnings.append(
                            f"Błąd domknięcia pętli na '{lk.link_id}': {pos_err_mm:.1f} mm / {ang_err_deg:.2f}°."
                        )

        remaining = [r.room_id for r in bundle.rooms if r.room_id not in placed_world]
        if not remaining:
            break
        nxt_root = remaining[0]
        disconnected_ids.append(nxt_root)
        max_x = max(p.x for pts in placed_world.values() for p in pts)
        root_local = local_data[nxt_root][1]
        min_local_x = min(p.x for p in root_local)
        tx = (max_x + 1.0) - min_local_x
        placed_xform[nxt_root] = (0.0, tx, 0.0)
        placed_world[nxt_root] = tuple(_apply_se2(p, 0.0, tx, 0.0) for p in root_local)
        warnings.append(
            f"DISCONNECTED_ROOM: pokój '{nxt_root}' nie ma połączenia — ustawiony z odstępem podglądowym 1,0 m."
        )
        queue.append(nxt_root)

    # Build deterministic Apartment JSON (schema 1.1) preserving unknown structural type & null thickness.
    all_vertices: list[Vertex] = []
    all_segments: list[BoundarySegment] = []
    all_openings: list[Opening] = []
    all_rooms: list[Room] = []
    room_summaries: list[RoomStitchSummary] = []

    seen_opening_ids: set[str] = set()
    for r in bundle.rooms:
        spec, _local, eff_source, status, tri_res = local_data[r.room_id]
        world_pts = placed_world[r.room_id]
        was_reversed = _signed_area(world_pts) < 0.0
        if was_reversed:
            world_pts = tuple(reversed(world_pts))
        v_ids: list[str] = []
        for idx, pt in enumerate(world_pts, start=1):
            vid = f"{r.room_id}_v{idx}"
            v_ids.append(vid)
            all_vertices.append(
                Vertex(id=vid, x=pt.x, y=pt.y, source=eff_source, status=status)
            )
        n = len(v_ids)
        for idx in range(n):
            all_segments.append(
                BoundarySegment(
                    id=f"{r.room_id}_s{idx + 1}",
                    start_vertex_id=v_ids[idx],
                    end_vertex_id=v_ids[(idx + 1) % n],
                    structural_type=StructuralType.UNKNOWN,
                    thickness_m=None,
                    source=eff_source,
                    status=status,
                )
            )
        for op in spec.openings:
            if op.segment_index < 0 or op.segment_index >= n:
                raise StitchError(
                    f"Otwór '{op.opening_id}' w pokoju '{r.room_id}' wskazuje nieprawidłowy odcinek {op.segment_index} (liczba odcinków: {n})."
                )
            if was_reversed:
                mapped_idx = (n - 2 - op.segment_index) % n
                ref_vid = v_ids[(mapped_idx + 1) % n]
            else:
                mapped_idx = op.segment_index
                ref_vid = v_ids[mapped_idx]
            opening_uid = f"{r.room_id}_{op.opening_id}"
            if opening_uid in seen_opening_ids:
                raise StitchError(
                    f"Kolizja wygenerowanego identyfikatora otworu '{opening_uid}' między pomieszczeniami."
                )
            seen_opening_ids.add(opening_uid)
            all_openings.append(
                Opening(
                    id=opening_uid,
                    opening_type=op.opening_type,
                    segment_id=f"{r.room_id}_s{mapped_idx + 1}",
                    reference_vertex_id=ref_vid,
                    distance_from_ref_m=op.distance_from_start_m,
                    width_m=op.width_m,
                    height_m=op.height_m,
                    sill_height_m=op.sill_height_m,
                    swing_direction=SwingDirection.UNKNOWN,
                    source=eff_source,
                    status=status,
                )
            )
        if spec.height_m is None:
            h_status = VerificationStatus.UNKNOWN
        elif eff_source in {MeasurementSource.LASER_MEASUREMENT, MeasurementSource.MANUAL_MEASUREMENT}:
            h_status = VerificationStatus.MEASURED
        else:
            h_status = VerificationStatus.UNVERIFIED
        all_rooms.append(
            Room(
                id=r.room_id,
                name=r.room_name,
                vertex_ids=tuple(v_ids),
                height_m=spec.height_m,
                height_source=eff_source if spec.height_m is not None else None,
                height_status=h_status,
            )
        )
        theta, tx, ty = placed_xform[r.room_id]
        room_summaries.append(
            RoomStitchSummary(
                room_id=r.room_id,
                room_name=r.room_name,
                mode=spec.mode,
                source=eff_source,
                status=status,
                vertex_count=n,
                translation_m=Point2D(x=tx, y=ty),
                rotation_deg=_normalize_angle_deg(theta),
                disconnected=r.room_id in disconnected_ids,
                convexity_unverified=(tri_res.convexity_unverified if tri_res is not None else False),
                max_diagonal_discrepancy_m=(
                    tri_res.max_discrepancy_m if (tri_res is not None and tri_res.check_discrepancies_m) else None
                ),
            )
        )

    apartment = Apartment(
        schema_version="1.1",
        project_id=bundle.project_id,
        name=bundle.apartment_name,
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=tuple(all_vertices),
        boundary_segments=tuple(all_segments),
        openings=tuple(all_openings),
        rooms=tuple(all_rooms),
    )
    report = validate_apartment(apartment)
    diagnostics = StitchDiagnostics(
        rooms=tuple(room_summaries),
        loop_closures=tuple(loop_closures),
        disconnected_room_ids=tuple(disconnected_ids),
        control_measurement_count=len(bundle.control_measurements),
        warnings_pl=tuple(warnings),
    )
    return apartment, diagnostics, report
