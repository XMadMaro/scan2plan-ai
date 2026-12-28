"""DXF export and programmatic post-export verification (ezdxf R2010, millimeters)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from ezdxf import units as dxf_units

from scan2plan.geometry import (
    build_room_polygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_distance,
    calculate_opening_geometry,
    compute_segment_outward_normal,
    format_pl_number,
    get_room_boundary_segments,
    map_segments_to_rooms,
    meters_to_millimeters,
    resolve_door_hinge_and_latch,
)
from scan2plan.models import Apartment, OpeningType, ValidationReport
from scan2plan.validation import report_with_rejected_errors, validate_apartment

REQUIRED_DXF_LAYERS: tuple[str, ...] = (
    "A-WALL-EXISTING",
    "A-ROOM",
    "A-TEXT",
    "A-WARNINGS",
    "A-DOOR",
    "A-WINDOW",
    "A-DIMENSIONS",
)

LAYER_COLORS: dict[str, int] = {
    "A-WALL-EXISTING": 7,  # white/black
    "A-ROOM": 3,           # green
    "A-TEXT": 7,           # white/black
    "A-WARNINGS": 1,       # red
    "A-DOOR": 30,          # orange/brown
    "A-WINDOW": 4,         # cyan
    "A-DIMENSIONS": 8,     # gray
}

DRAFT_NOTICE = "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI"
DXF_LENGTH_TOLERANCE_MM = 1e-3
DXF_BOUNDS_TOLERANCE_MM = 1e-3


class ExportBlockedError(RuntimeError):
    """Raised when export is blocked by validation errors."""

    def __init__(self, report: ValidationReport, message: str | None = None) -> None:
        self.report = report
        super().__init__(
            message
            or f"Eksport zablokowany z powodu {report.error_count} błędów walidacji."
        )


class DxfVerificationError(RuntimeError):
    """Raised when a generated DXF fails post-export integrity checks."""

    def __init__(self, result: DxfVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik DXF nie przeszedł kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DxfVerificationResult:
    """Result of reopening and verifying a generated DXF document."""

    path: Path
    units_code: int
    units_valid: bool
    required_layers_present: bool
    missing_layers: tuple[str, ...]
    line_count: int
    expected_line_count: int
    segment_lengths_valid: bool
    max_length_error_mm: float
    bounds_mm: tuple[float, float, float, float] | None
    expected_bounds_mm: tuple[float, float, float, float]
    bounds_valid: bool
    door_entity_count: int
    window_entity_count: int
    dimension_entity_count: int
    audit_error_count: int
    audit_fix_count: int
    audit_messages: tuple[str, ...]
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _canonical_edge_key_mm(
    p1: tuple[float, float],
    p2: tuple[float, float],
) -> tuple[tuple[int, int], tuple[int, int]]:
    q1 = (round(p1[0] * 1000), round(p1[1] * 1000))
    q2 = (round(p2[0] * 1000), round(p2[1] * 1000))
    return (q1, q2) if q1 <= q2 else (q2, q1)


def _edge_lies_on_any_boundary_mm(
    p1: tuple[float, float],
    p2: tuple[float, float],
    boundary_edges_mm: list[tuple[tuple[float, float], tuple[float, float], float]],
) -> bool:
    """Check if edge (p1, p2) is a sub-segment of an existing boundary face line."""
    for b1, b2, blen in boundary_edges_mm:
        if blen <= 1e-6:
            continue
        ux = (b2[0] - b1[0]) / blen
        uy = (b2[1] - b1[1]) / blen
        d1 = abs((p1[0] - b1[0]) * (-uy) + (p1[1] - b1[1]) * ux)
        d2 = abs((p2[0] - b1[0]) * (-uy) + (p2[1] - b1[1]) * ux)
        if d1 <= 1e-3 and d2 <= 1e-3:
            t1 = (p1[0] - b1[0]) * ux + (p1[1] - b1[1]) * uy
            t2 = (p2[0] - b1[0]) * ux + (p2[1] - b1[1]) * uy
            if min(t1, t2) >= -1e-3 and max(t1, t2) <= blen + 1e-3:
                return True
    return False


def _collect_expected_wall_edges_mm(
    apartment: Apartment,
) -> tuple[
    list[tuple[tuple[float, float], tuple[float, float], float]],
    list[tuple[tuple[float, float], tuple[float, float], float]],
]:
    """Collect unique room boundary edges and non-overlapping physical wall closure edges in mm."""
    vertex_map = {v.id: v for v in apartment.vertices}
    seen_keys: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    boundary_edges_mm: list[tuple[tuple[float, float], tuple[float, float], float]] = []

    for room in apartment.rooms:
        for seg in get_room_boundary_segments(apartment, room):
            vs = vertex_map[seg.start_vertex_id]
            ve = vertex_map[seg.end_vertex_id]
            p1 = (meters_to_millimeters(vs.x), meters_to_millimeters(vs.y))
            p2 = (meters_to_millimeters(ve.x), meters_to_millimeters(ve.y))
            key = _canonical_edge_key_mm(p1, p2)
            if key not in seen_keys:
                seen_keys.add(key)
                boundary_edges_mm.append((p1, p2, math.hypot(p2[0] - p1[0], p2[1] - p1[1])))

    extra_wall_edges_mm: list[tuple[tuple[float, float], tuple[float, float], float]] = []
    for wall in apartment.walls:
        wgeom = build_wall_geometry(apartment, wall)
        if wgeom.polygon_coordinates is None:
            continue
        coords = wgeom.polygon_coordinates
        n = len(coords)
        for i in range(n):
            a = coords[i]
            b = coords[(i + 1) % n]
            p1 = (meters_to_millimeters(a[0]), meters_to_millimeters(a[1]))
            p2 = (meters_to_millimeters(b[0]), meters_to_millimeters(b[1]))
            key = _canonical_edge_key_mm(p1, p2)
            if key not in seen_keys and not _edge_lies_on_any_boundary_mm(p1, p2, boundary_edges_mm):
                seen_keys.add(key)
                extra_wall_edges_mm.append((p1, p2, math.hypot(p2[0] - p1[0], p2[1] - p1[1])))

    return boundary_edges_mm, extra_wall_edges_mm


def verify_dxf(path: Path, apartment: Apartment) -> DxfVerificationResult:
    """Reopen a DXF file and verify units, layers, segment count/lengths, openings, bounds, and audit."""
    doc = ezdxf.readfile(str(path))
    auditor = doc.audit()

    audit_messages: list[str] = []
    for err in auditor.errors:
        audit_messages.append(f"ERROR: {err.message}")
    for fix in auditor.fixes:
        audit_messages.append(f"FIX: {fix.message}")

    units_code = int(doc.header.get("$INSUNITS", 0))
    units_valid = units_code == int(dxf_units.MM) and doc.units == dxf_units.MM

    existing_layers = {layer.dxf.name for layer in doc.layers}
    missing_layers = tuple(layer for layer in REQUIRED_DXF_LAYERS if layer not in existing_layers)
    required_layers_present = len(missing_layers) == 0

    boundary_edges_mm, extra_wall_edges_mm = _collect_expected_wall_edges_mm(apartment)
    expected_all_edges_mm = boundary_edges_mm + extra_wall_edges_mm
    expected_line_count = len(expected_all_edges_mm)

    exp_xs = [pt[0] for p1, p2, _ in expected_all_edges_mm for pt in (p1, p2)]
    exp_ys = [pt[1] for p1, p2, _ in expected_all_edges_mm for pt in (p1, p2)]
    expected_bounds_mm = (min(exp_xs), min(exp_ys), max(exp_xs), max(exp_ys))

    msp = doc.modelspace()
    wall_lines = [
        entity
        for entity in msp.query("LINE")
        if entity.dxf.layer == "A-WALL-EXISTING"
    ]
    line_count = len(wall_lines)

    actual_segments_mm: list[tuple[tuple[float, float], tuple[float, float], float]] = []
    xs: list[float] = []
    ys: list[float] = []
    for line in wall_lines:
        start = line.dxf.start
        end = line.dxf.end
        p1 = (float(start.x), float(start.y))
        p2 = (float(end.x), float(end.y))
        xs.extend((p1[0], p2[0]))
        ys.extend((p1[1], p2[1]))
        actual_segments_mm.append((p1, p2, math.hypot(p2[0] - p1[0], p2[1] - p1[1])))

    bounds_mm: tuple[float, float, float, float] | None = None
    bounds_valid = False
    if xs and ys:
        bounds_mm = (min(xs), min(ys), max(xs), max(ys))
        bounds_valid = all(
            abs(actual - expected) <= DXF_BOUNDS_TOLERANCE_MM
            for actual, expected in zip(bounds_mm, expected_bounds_mm, strict=True)
        )

    max_length_error_mm = 0.0
    segment_lengths_valid = line_count == expected_line_count
    if segment_lengths_valid:
        remaining = list(actual_segments_mm)
        for exp_p1, exp_p2, exp_len in expected_all_edges_mm:
            best_idx: int | None = None
            best_endpoint_err = float("inf")
            for idx, (act_p1, act_p2, _act_len) in enumerate(remaining):
                direct_err = max(
                    math.hypot(act_p1[0] - exp_p1[0], act_p1[1] - exp_p1[1]),
                    math.hypot(act_p2[0] - exp_p2[0], act_p2[1] - exp_p2[1]),
                )
                reverse_err = max(
                    math.hypot(act_p1[0] - exp_p2[0], act_p1[1] - exp_p2[1]),
                    math.hypot(act_p2[0] - exp_p1[0], act_p2[1] - exp_p1[1]),
                )
                err = min(direct_err, reverse_err)
                if err < best_endpoint_err:
                    best_endpoint_err = err
                    best_idx = idx
            if best_idx is None or best_endpoint_err > DXF_LENGTH_TOLERANCE_MM:
                segment_lengths_valid = False
                max_length_error_mm = max(max_length_error_mm, best_endpoint_err)
            else:
                _, _, act_len = remaining.pop(best_idx)
                len_err = abs(act_len - exp_len)
                max_length_error_mm = max(max_length_error_mm, len_err)
                if len_err > DXF_LENGTH_TOLERANCE_MM:
                    segment_lengths_valid = False

    door_entity_count = sum(1 for e in msp if e.dxf.layer == "A-DOOR")
    window_entity_count = sum(1 for e in msp if e.dxf.layer == "A-WINDOW")
    dimension_entity_count = sum(1 for e in msp if e.dxf.layer == "A-DIMENSIONS")

    expected_door_entity_count = 0
    expected_window_entity_count = 0
    opening_errors: list[str] = []
    for op in apartment.openings:
        try:
            ogeom = calculate_opening_geometry(apartment, op)
        except Exception as exc:
            opening_errors.append(f"Błąd geometrii otworu '{op.id}' podczas weryfikacji DXF: {exc}")
            continue
        w_mm = math.hypot(
            meters_to_millimeters(ogeom.end_point.x) - meters_to_millimeters(ogeom.start_point.x),
            meters_to_millimeters(ogeom.end_point.y) - meters_to_millimeters(ogeom.start_point.y),
        )
        if w_mm <= 1e-6:
            continue
        has_opp = ogeom.opposite_start_point is not None and ogeom.opposite_end_point is not None
        if op.opening_type == OpeningType.DOOR:
            expected_door_entity_count += 3 + (3 if has_opp else 0)
            if resolve_door_hinge_and_latch(ogeom) is not None:
                expected_door_entity_count += 2
        elif op.opening_type == OpeningType.PASSAGE:
            expected_door_entity_count += 3 + (3 if has_opp else 0)
        elif op.opening_type == OpeningType.WINDOW:
            expected_window_entity_count += 4

    has_draft_notice = any(
        ent.dxf.layer == "A-WARNINGS"
        and DRAFT_NOTICE in (ent.dxf.text if ent.dxftype() == "TEXT" else ent.text)
        for ent in msp.query("TEXT MTEXT")
    )

    failure_reasons: list[str] = list(opening_errors)
    if not has_draft_notice:
        failure_reasons.append(f"Brak wymaganej klauzuli roboczej '{DRAFT_NOTICE}' na warstwie A-WARNINGS.")
    if not units_valid:
        failure_reasons.append(
            f"Nieprawidłowe jednostki DXF ($INSUNITS={units_code}, oczekiwano {int(dxf_units.MM)} – mm)."
        )
    if not required_layers_present:
        failure_reasons.append(f"Brak wymaganych warstw DXF: {', '.join(missing_layers)}.")
    if line_count != expected_line_count:
        failure_reasons.append(
            f"Nieprawidłowa liczba odcinków na A-WALL-EXISTING: {line_count} "
            f"(oczekiwano {expected_line_count})."
        )
    if not segment_lengths_valid:
        failure_reasons.append(
            f"Niezgodność współrzędnych lub długości odcinków (maks. błąd: {max_length_error_mm:.6f} mm)."
        )
    if not bounds_valid:
        failure_reasons.append(
            f"Niezgodność zakresu współrzędnych: {bounds_mm} vs oczekiwane {expected_bounds_mm}."
        )
    if door_entity_count != expected_door_entity_count:
        failure_reasons.append(
            f"Nieprawidłowa liczba encji drzwi/przejść na warstwie A-DOOR: "
            f"{door_entity_count} (oczekiwano {expected_door_entity_count})."
        )
    if window_entity_count != expected_window_entity_count:
        failure_reasons.append(
            f"Nieprawidłowa liczba encji okien na warstwie A-WINDOW: "
            f"{window_entity_count} (oczekiwano {expected_window_entity_count})."
        )
    if dimension_entity_count == 0:
        failure_reasons.append("Brak encji wymiarowania na warstwie A-DIMENSIONS.")
    if len(auditor.errors) > 0:
        failure_reasons.append(
            f"Audyt ezdxf wykrył {len(auditor.errors)} nierozwiązanych błędów."
        )

    return DxfVerificationResult(
        path=path,
        units_code=units_code,
        units_valid=units_valid,
        required_layers_present=required_layers_present,
        missing_layers=missing_layers,
        line_count=line_count,
        expected_line_count=expected_line_count,
        segment_lengths_valid=segment_lengths_valid,
        max_length_error_mm=max_length_error_mm,
        bounds_mm=bounds_mm,
        expected_bounds_mm=expected_bounds_mm,
        bounds_valid=bounds_valid,
        door_entity_count=door_entity_count,
        window_entity_count=window_entity_count,
        dimension_entity_count=dimension_entity_count,
        audit_error_count=len(auditor.errors),
        audit_fix_count=len(auditor.fixes),
        audit_messages=tuple(audit_messages),
        failure_reasons=tuple(failure_reasons),
    )


def export_dxf(apartment: Apartment, output_path: Path) -> DxfVerificationResult:
    """Export a validated single- or multi-room Apartment to R2010 DXF (mm) and verify it."""
    report = report_with_rejected_errors(validate_apartment(apartment))
    if not report.is_valid:
        raise ExportBlockedError(report)

    metrics = calculate_apartment_metrics(apartment)
    vertex_map = {v.id: v for v in apartment.vertices}
    room_polygons = {r.id: build_room_polygon(r, vertex_map) for r in apartment.rooms}
    room_metrics_map = {rm.room_id: rm for rm in metrics.rooms}

    doc = ezdxf.new("R2010", setup=True)
    doc.units = dxf_units.MM
    doc.header["$MEASUREMENT"] = 1

    for layer_name in REQUIRED_DXF_LAYERS:
        if layer_name not in doc.layers:
            doc.layers.add(layer_name, color=LAYER_COLORS[layer_name])
        else:
            doc.layers.get(layer_name).color = LAYER_COLORS[layer_name]

    msp = doc.modelspace()

    # 1. Wall boundary lines & non-overlapping physical wall closure edges
    boundary_edges_mm, extra_wall_edges_mm = _collect_expected_wall_edges_mm(apartment)
    all_edges_mm = boundary_edges_mm + extra_wall_edges_mm
    for p1, p2, _ in all_edges_mm:
        msp.add_line(
            start=p1,
            end=p2,
            dxfattribs={"layer": "A-WALL-EXISTING"},
        )

    xs = [pt[0] for p1, p2, _ in all_edges_mm for pt in (p1, p2)]
    ys = [pt[1] for p1, p2, _ in all_edges_mm for pt in (p1, p2)]
    min_x_mm, max_x_mm = min(xs), max(xs)
    min_y_mm, max_y_mm = min(ys), max(ys)

    width_mm = max_x_mm - min_x_mm
    height_mm = max_y_mm - min_y_mm
    ref_span_mm = min(width_mm, height_mm)

    room_text_height_mm = max(70.0, min(200.0, ref_span_mm * 0.05))
    dim_text_height_mm = max(55.0, min(140.0, ref_span_mm * 0.035))
    meta_text_height_mm = max(60.0, min(180.0, ref_span_mm * 0.045))
    margin_mm = max(450.0, ref_span_mm * 0.16)
    center_x_mm = (min_x_mm + max_x_mm) / 2.0

    # 2. Room labels strictly inside each room polygon on A-ROOM
    for room in apartment.rooms:
        poly = room_polygons[room.id]
        rm = room_metrics_map[room.id]
        label_x_mm = meters_to_millimeters(poly.label_point.x)
        label_y_mm = meters_to_millimeters(poly.label_point.y)
        room_label_text = f"{room.name}\\P{format_pl_number(rm.area_m2)} m²"
        msp.add_mtext(
            room_label_text,
            dxfattribs={
                "layer": "A-ROOM",
                "char_height": room_text_height_mm,
                "attachment_point": 5,  # MIDDLE_CENTER
                "insert": (label_x_mm, label_y_mm),
            },
        )

    # 3. Openings CAD symbols on A-DOOR (doors & passages) and A-WINDOW
    for op in apartment.openings:
        ogeom = calculate_opening_geometry(apartment, op)
        p1 = (
            meters_to_millimeters(ogeom.start_point.x),
            meters_to_millimeters(ogeom.start_point.y),
        )
        p2 = (
            meters_to_millimeters(ogeom.end_point.x),
            meters_to_millimeters(ogeom.end_point.y),
        )
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        w_mm = math.hypot(dx, dy)
        if w_mm <= 1e-6:
            continue
        nx = -dy / w_mm
        ny = dx / w_mm

        def _add_opposite_jambs(layer: str) -> None:
            if ogeom.opposite_start_point is None or ogeom.opposite_end_point is None:
                return
            op1 = (
                meters_to_millimeters(ogeom.opposite_start_point.x),
                meters_to_millimeters(ogeom.opposite_start_point.y),
            )
            op2 = (
                meters_to_millimeters(ogeom.opposite_end_point.x),
                meters_to_millimeters(ogeom.opposite_end_point.y),
            )
            msp.add_line(start=p1, end=op1, dxfattribs={"layer": layer})
            msp.add_line(start=p2, end=op2, dxfattribs={"layer": layer})
            msp.add_line(start=op1, end=op2, dxfattribs={"layer": layer})

        if op.opening_type == OpeningType.DOOR:
            for pt in (p1, p2):
                msp.add_line(
                    start=(pt[0] - nx * 40.0, pt[1] - ny * 40.0),
                    end=(pt[0] + nx * 40.0, pt[1] + ny * 40.0),
                    dxfattribs={"layer": "A-DOOR"},
                )
            msp.add_line(start=p1, end=p2, dxfattribs={"layer": "A-DOOR"})
            _add_opposite_jambs("A-DOOR")

            hinge_info = resolve_door_hinge_and_latch(ogeom)
            if hinge_info is not None:
                hinge_m, latch_m, swing_n = hinge_info
                hinge = (meters_to_millimeters(hinge_m.x), meters_to_millimeters(hinge_m.y))
                latch = (meters_to_millimeters(latch_m.x), meters_to_millimeters(latch_m.y))
                tip = (
                    hinge[0] + swing_n[0] * w_mm,
                    hinge[1] + swing_n[1] * w_mm,
                )
                msp.add_line(start=hinge, end=tip, dxfattribs={"layer": "A-DOOR"})

                a_latch = math.degrees(math.atan2(latch[1] - hinge[1], latch[0] - hinge[0])) % 360.0
                a_tip = math.degrees(math.atan2(tip[1] - hinge[1], tip[0] - hinge[0])) % 360.0
                ccw_span = (a_tip - a_latch) % 360.0
                start_angle, end_angle = (a_latch, a_tip) if ccw_span <= 180.0 else (a_tip, a_latch)
                msp.add_arc(
                    center=hinge,
                    radius=w_mm,
                    start_angle=start_angle,
                    end_angle=end_angle,
                    dxfattribs={"layer": "A-DOOR"},
                )

        elif op.opening_type == OpeningType.PASSAGE:
            for pt in (p1, p2):
                msp.add_line(
                    start=(pt[0] - nx * 40.0, pt[1] - ny * 40.0),
                    end=(pt[0] + nx * 40.0, pt[1] + ny * 40.0),
                    dxfattribs={"layer": "A-DOOR"},
                )
            msp.add_line(start=p1, end=p2, dxfattribs={"layer": "A-DOOR", "linetype": "DASHED"})
            _add_opposite_jambs("A-DOOR")

        elif op.opening_type == OpeningType.WINDOW:
            for offset_mm in (-25.0, 25.0):
                msp.add_line(
                    start=(p1[0] + nx * offset_mm, p1[1] + ny * offset_mm),
                    end=(p2[0] + nx * offset_mm, p2[1] + ny * offset_mm),
                    dxfattribs={"layer": "A-WINDOW"},
                )
            for pt in (p1, p2):
                msp.add_line(
                    start=(pt[0] - nx * 40.0, pt[1] - ny * 40.0),
                    end=(pt[0] + nx * 40.0, pt[1] + ny * 40.0),
                    dxfattribs={"layer": "A-WINDOW"},
                )

    # 4. Clean vector dimensions on A-DIMENSIONS
    shared_wall_seg_ids = {
        sid
        for wall in apartment.walls
        if len(wall.face_segment_ids) == 2
        for sid in wall.face_segment_ids
    }
    ext_wall_thickness = {
        wall.face_segment_ids[0]: wall.thickness_m
        for wall in apartment.walls
        if len(wall.face_segment_ids) == 1 and wall.thickness_m is not None
    }
    seg_to_rooms = map_segments_to_rooms(apartment)
    dimensioned: set[str] = set()

    for room in apartment.rooms:
        poly = room_polygons[room.id]
        for seg in get_room_boundary_segments(apartment, room):
            if seg.id in dimensioned:
                continue
            dimensioned.add(seg.id)
            vs = vertex_map[seg.start_vertex_id]
            ve = vertex_map[seg.end_vertex_id]
            p1_m = (vs.x, vs.y)
            p2_m = (ve.x, ve.y)
            length_m = calculate_distance(p1_m, p2_m)
            out_nx, out_ny = compute_segment_outward_normal(poly, p1_m, p2_m)

            if seg.id in shared_wall_seg_ids or len(seg_to_rooms.get(seg.id, [])) > 1:
                offset_mm = -160.0
                draw_dim_line = False
            else:
                ext_t_mm = meters_to_millimeters(ext_wall_thickness.get(seg.id, 0.0))
                offset_mm = ext_t_mm + 260.0
                draw_dim_line = True

            s1 = (meters_to_millimeters(p1_m[0]), meters_to_millimeters(p1_m[1]))
            s2 = (meters_to_millimeters(p2_m[0]), meters_to_millimeters(p2_m[1]))
            d1 = (s1[0] + out_nx * offset_mm, s1[1] + out_ny * offset_mm)
            d2 = (s2[0] + out_nx * offset_mm, s2[1] + out_ny * offset_mm)

            if draw_dim_line:
                msp.add_line(start=d1, end=d2, dxfattribs={"layer": "A-DIMENSIONS"})
                msp.add_line(start=s1, end=d1, dxfattribs={"layer": "A-DIMENSIONS"})
                msp.add_line(start=s2, end=d2, dxfattribs={"layer": "A-DIMENSIONS"})

            mid = ((d1[0] + d2[0]) * 0.5, (d1[1] + d2[1]) * 0.5)
            angle = math.degrees(math.atan2(d2[1] - d1[1], d2[0] - d1[0]))
            if angle > 90.0:
                angle -= 180.0
            elif angle <= -90.0:
                angle += 180.0

            text_shift = 65.0 if draw_dim_line else 0.0
            msp.add_mtext(
                f"{format_pl_number(length_m)} m",
                dxfattribs={
                    "layer": "A-DIMENSIONS",
                    "char_height": dim_text_height_mm,
                    "attachment_point": 5,
                    "insert": (mid[0] + out_nx * text_shift, mid[1] + out_ny * text_shift),
                    "rotation": angle,
                },
            )

    # 5. Header metadata above the plan on A-TEXT
    header_lines = [
        "SCAN2PLAN AI – Inwentaryzacja lokalu",
        f"Projekt: {apartment.project_id} ({apartment.name})",
    ]
    if len(apartment.rooms) > 1:
        header_lines.append(
            f"Łączna powierzchnia geometryczna ({len(apartment.rooms)} pom.): "
            f"{format_pl_number(metrics.total_geometric_floor_area_m2)} m²"
        )
    msp.add_mtext(
        "\\P".join(header_lines),
        dxfattribs={
            "layer": "A-TEXT",
            "char_height": meta_text_height_mm,
            "attachment_point": 8,  # BOTTOM_CENTER
            "insert": (center_x_mm, max_y_mm + margin_mm),
        },
    )

    # 6. Draft status notice below the plan on A-WARNINGS
    warning_lines = [DRAFT_NOTICE]
    if report.warning_count > 0:
        warning_lines.append(
            f"Walidacja: {report.status.polish_label} (ostrzeżenia: {report.warning_count})"
        )
    msp.add_mtext(
        "\\P".join(warning_lines),
        dxfattribs={
            "layer": "A-WARNINGS",
            "char_height": meta_text_height_mm,
            "attachment_point": 2,  # TOP_CENTER
            "insert": (center_x_mm, min_y_mm - margin_mm),
        },
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")
    try:
        doc.saveas(str(tmp_path), encoding="utf-8")
        verification = verify_dxf(tmp_path, apartment)
        if not verification.is_valid:
            raise DxfVerificationError(verification)
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return verify_dxf(output_path, apartment)
