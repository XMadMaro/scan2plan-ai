"""Native vector SVG export and verification with stable DOM data-*-id attributes (v0.2 & v0.3).

Cartesian model coordinates (X right, Y up) are converted to SVG viewport coordinates
(X right, Y down) with preserved aspect ratio. Every architectural entity carries stable
data-*-id attributes ready for the v0.4 interactive SVG editor.
"""

from __future__ import annotations

import base64
import io
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from scan2plan.calibration import underlay_to_model
from scan2plan.dxf_export import DRAFT_NOTICE, ExportBlockedError
from scan2plan.dxf_import import extract_dxf_segments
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
)
from scan2plan.models import (
    Apartment,
    OpeningType,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
)
from scan2plan.scene import (
    ARCHIVAL_UNDERLAY_NOTICE,
    SCENE_PX_PER_METER,
    compute_apartment_bounds,
    compute_door_swing_svg,
    compute_underlay_svg_matrix,
    readable_text_angle_deg,
)
from scan2plan.underlay_import import MAX_UNDERLAY_PIXELS, _PILLOW_LIMIT_LOCK
from scan2plan.validation import report_with_rejected_errors, validate_apartment

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
PX_PER_METER = SCENE_PX_PER_METER


class SvgVerificationError(RuntimeError):
    """Raised when a generated SVG fails post-export XML or semantic checks."""

    def __init__(self, result: SvgVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik SVG nie przeszedł weryfikacji: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class SvgVerificationResult:
    """Result of parsing and verifying a generated SVG floor plan."""

    path: Path
    xml_valid: bool
    viewbox: tuple[float, float, float, float] | None
    room_ids_found: tuple[str, ...]
    wall_ids_found: tuple[str, ...]
    segment_ids_found: tuple[str, ...]
    door_ids_found: tuple[str, ...]
    window_ids_found: tuple[str, ...]
    passage_ids_found: tuple[str, ...]
    vertex_ids_found: tuple[str, ...]
    has_draft_notice: bool
    y_axis_inverted_ok: bool
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


_compute_apartment_bounds = compute_apartment_bounds
_readable_text_angle_deg = readable_text_angle_deg


_NON_FINITE_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_])(?:nan|inf|-inf|\+inf)(?![A-Za-z0-9_])", re.IGNORECASE)
_GEOM_ATTR_NAMES = frozenset({"x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "width", "height", "points", "d", "transform", "viewBox"})


def _check_svg_non_finite(root: ET.Element, failure_reasons: list[str]) -> None:
    for elem in root.iter():
        for attr_name, attr_val in elem.attrib.items():
            if attr_name in _GEOM_ATTR_NAMES and _NON_FINITE_ATTR_RE.search(attr_val):
                failure_reasons.append(
                    f"Wykryto wartość NaN/Inf w atrybucie SVG '{attr_name}=\"{attr_val[:60]}\"'."
                )
                return


def verify_svg(path: Path, apartment: Apartment) -> SvgVerificationResult:
    """Parse an exported SVG and verify XML validity, viewBox, data-*-id attributes, and Y-inversion."""
    raw = path.read_text(encoding="utf-8")
    failure_reasons: list[str] = []

    try:
        root = ET.fromstring(raw)
        xml_valid = True
    except ET.ParseError as exc:
        return SvgVerificationResult(
            path=path,
            xml_valid=False,
            viewbox=None,
            room_ids_found=(),
            wall_ids_found=(),
            segment_ids_found=(),
            door_ids_found=(),
            window_ids_found=(),
            passage_ids_found=(),
            vertex_ids_found=(),
            has_draft_notice=False,
            y_axis_inverted_ok=False,
            failure_reasons=(f"Niepoprawny plik XML/SVG: {exc}",),
        )

    viewbox_attr = root.attrib.get("viewBox")
    viewbox: tuple[float, float, float, float] | None = None
    if viewbox_attr:
        parts = viewbox_attr.split()
        if len(parts) == 4:
            vb = tuple(float(p) for p in parts)
            viewbox = (vb[0], vb[1], vb[2], vb[3])
    if viewbox is None or viewbox[2] <= 0.0 or viewbox[3] <= 0.0:
        failure_reasons.append(f"Nieprawidłowy atrybut viewBox: {viewbox_attr!r}.")

    room_ids: list[str] = []
    wall_ids: list[str] = []
    segment_ids: list[str] = []
    door_ids: list[str] = []
    window_ids: list[str] = []
    passage_ids: list[str] = []
    vertex_ids: list[str] = []
    vertex_svg_y: dict[str, float] = {}
    all_text_parts: list[str] = []

    for elem in root.iter():
        if elem.text:
            all_text_parts.append(elem.text)
        if "data-room-id" in elem.attrib:
            room_ids.append(elem.attrib["data-room-id"])
        if "data-wall-id" in elem.attrib:
            wall_ids.append(elem.attrib["data-wall-id"])
        if "data-segment-id" in elem.attrib and elem.tag.endswith("line"):
            segment_ids.append(elem.attrib["data-segment-id"])
        if "data-door-id" in elem.attrib:
            door_ids.append(elem.attrib["data-door-id"])
        if "data-window-id" in elem.attrib:
            window_ids.append(elem.attrib["data-window-id"])
        if "data-opening-id" in elem.attrib:
            passage_ids.append(elem.attrib["data-opening-id"])
        if "data-vertex-id" in elem.attrib:
            vid = elem.attrib["data-vertex-id"]
            vertex_ids.append(vid)
            if "cy" in elem.attrib:
                vertex_svg_y[vid] = float(elem.attrib["cy"])

    full_text = " ".join(all_text_parts)
    has_draft_notice = DRAFT_NOTICE in full_text
    if not has_draft_notice:
        failure_reasons.append(f"Brak wymaganego oznaczenia '{DRAFT_NOTICE}' w SVG.")

    _check_svg_non_finite(root, failure_reasons)

    expected_rooms = {r.id for r in apartment.rooms}
    missing_rooms = sorted(expected_rooms - set(room_ids))
    if missing_rooms:
        failure_reasons.append(f"Brak atrybutów data-room-id dla pomieszczeń: {missing_rooms}.")

    expected_used_segments = {
        seg.id for room in apartment.rooms for seg in get_room_boundary_segments(apartment, room)
    }
    missing_segs = sorted(expected_used_segments - set(segment_ids))
    if missing_segs:
        failure_reasons.append(f"Brak atrybutów data-segment-id dla odcinków: {missing_segs}.")

    expected_geom_walls = {
        w.id for w in apartment.walls if build_wall_geometry(apartment, w).polygon_coordinates is not None
    }
    missing_walls = sorted(expected_geom_walls - set(wall_ids))
    if missing_walls:
        failure_reasons.append(f"Brak atrybutów data-wall-id dla ścian: {missing_walls}.")

    expected_doors = {op.id for op in apartment.openings if op.opening_type == OpeningType.DOOR}
    missing_doors = sorted(expected_doors - set(door_ids))
    if missing_doors:
        failure_reasons.append(f"Brak atrybutów data-door-id dla drzwi: {missing_doors}.")

    expected_windows = {op.id for op in apartment.openings if op.opening_type == OpeningType.WINDOW}
    missing_windows = sorted(expected_windows - set(window_ids))
    if missing_windows:
        failure_reasons.append(f"Brak atrybutów data-window-id dla okien: {missing_windows}.")

    expected_passages = {op.id for op in apartment.openings if op.opening_type == OpeningType.PASSAGE}
    missing_passages = sorted(expected_passages - set(passage_ids))
    if missing_passages:
        failure_reasons.append(f"Brak atrybutów data-opening-id dla przejść: {missing_passages}.")

    expected_used_vertices = {vid for room in apartment.rooms for vid in room.vertex_ids}
    missing_vertices = sorted(expected_used_vertices - set(vertex_ids))
    if missing_vertices:
        failure_reasons.append(f"Brak atrybutów data-vertex-id dla narożników: {missing_vertices}.")

    y_axis_inverted_ok = True
    vertex_map = {v.id: v for v in apartment.vertices}
    used_v_list = [vertex_map[vid] for vid in expected_used_vertices if vid in vertex_svg_y]
    if len(used_v_list) >= 2:
        min_v = min(used_v_list, key=lambda v: v.y)
        max_v = max(used_v_list, key=lambda v: v.y)
        if max_v.y > min_v.y + 1e-6:
            y_axis_inverted_ok = vertex_svg_y[max_v.id] < vertex_svg_y[min_v.id]
            if not y_axis_inverted_ok:
                failure_reasons.append("Oś Y w SVG nie została poprawnie odwrócona.")

    return SvgVerificationResult(
        path=path,
        xml_valid=xml_valid,
        viewbox=viewbox,
        room_ids_found=tuple(sorted(set(room_ids))),
        wall_ids_found=tuple(sorted(set(wall_ids))),
        segment_ids_found=tuple(sorted(set(segment_ids))),
        door_ids_found=tuple(sorted(set(door_ids))),
        window_ids_found=tuple(sorted(set(window_ids))),
        passage_ids_found=tuple(sorted(set(passage_ids))),
        vertex_ids_found=tuple(sorted(set(vertex_ids))),
        has_draft_notice=has_draft_notice,
        y_axis_inverted_ok=y_axis_inverted_ok,
        failure_reasons=tuple(failure_reasons),
    )


def _resolve_local_underlay_path(
    raw_path: str,
    base_dir: Path | None,
    *,
    allowed_root: Path | None = None,
) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        chosen = path
    elif base_dir is not None and (base_dir / path).exists():
        chosen = base_dir / path
    elif path.exists():
        chosen = path
    else:
        chosen = (base_dir / path) if base_dir is not None else path

    if allowed_root is not None:
        if not chosen.resolve().is_relative_to(allowed_root.resolve()):
            raise ValueError(
                f"Ścieżka podkładu '{raw_path}' wykracza poza dozwolony katalog '{allowed_root}'."
            )
    return chosen


def _append_underlay_and_calibration_layers(
    svg: ET.Element,
    underlay: UnderlayReference,
    to_svg,
    *,
    base_dir: Path | None,
    allowed_root: Path | None,
    embed_image: bool,
    resolved_underlay_path: Path | None = None,
) -> None:
    cal = underlay.calibration
    if cal is None:
        return

    def _validated_resolved_path(override: Path) -> Path:
        if allowed_root is not None:
            if not override.resolve().is_relative_to(allowed_root.resolve()):
                raise ValueError(
                    f"Ścieżka podkładu wykracza poza dozwolony katalog '{allowed_root}'."
                )
        return override

    underlay_group = ET.SubElement(
        svg,
        f"{{{SVG_NS}}}g",
        {"id": "layer-underlay", "data-underlay-id": underlay.id, "opacity": "0.42"},
    )

    if underlay.source_format == UnderlayFormat.DXF:
        dxf_path = (
            _validated_resolved_path(resolved_underlay_path)
            if resolved_underlay_path is not None
            else _resolve_local_underlay_path(
                underlay.source_path, base_dir, allowed_root=allowed_root
            )
        )
        if not dxf_path.is_file():
            raise FileNotFoundError(
                f"Nie znaleziono pliku podkładu DXF '{dxf_path}' dla overlay SVG."
            )
        segs = extract_dxf_segments(dxf_path, layer_filter=underlay.dxf_layer_filter)
        for seg in segs:
            pm1 = underlay_to_model(seg.start, cal)
            pm2 = underlay_to_model(seg.end, cal)
            p1 = to_svg(pm1.x, pm1.y)
            p2 = to_svg(pm2.x, pm2.y)
            ET.SubElement(
                underlay_group,
                f"{{{SVG_NS}}}line",
                {
                    "x1": f"{p1[0]:.2f}",
                    "y1": f"{p1[1]:.2f}",
                    "x2": f"{p2[0]:.2f}",
                    "y2": f"{p2[1]:.2f}",
                    "stroke": "#64748B",
                    "stroke-width": "1.0",
                    "data-dxf-layer": seg.layer,
                },
            )
    elif cal.coordinate_space == UnderlayCoordinateSpace.IMAGE_PX:
        img_raw_path = underlay.render_image_path or underlay.source_path
        img_path = (
            _validated_resolved_path(resolved_underlay_path)
            if resolved_underlay_path is not None
            else _resolve_local_underlay_path(
                img_raw_path, base_dir, allowed_root=allowed_root
            )
        )
        if not img_path.is_file():
            raise FileNotFoundError(
                f"Nie znaleziono pliku obrazu podkładu '{img_path}' dla overlay SVG."
            )
        a, b, c, d, o_x, o_y = compute_underlay_svg_matrix(underlay, to_svg)
        o_pt = (o_x, o_y)

        if embed_image:
            with _PILLOW_LIMIT_LOCK:
                old_limit = Image.MAX_IMAGE_PIXELS
                Image.MAX_IMAGE_PIXELS = MAX_UNDERLAY_PIXELS
                try:
                    with Image.open(img_path) as im:
                        if im.size[0] * im.size[1] > MAX_UNDERLAY_PIXELS:
                            raise Image.DecompressionBombError(
                                "Obraz podkładu przekracza dopuszczalny limit pikseli."
                            )
                        transposed = ImageOps.exif_transpose(im)
                        if transposed.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                            transposed = transposed.convert("RGB")
                        buf = io.BytesIO()
                        transposed.save(buf, format="PNG")
                finally:
                    Image.MAX_IMAGE_PIXELS = old_limit
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            href = f"data:image/png;base64,{b64}"
        else:
            if underlay.render_image_path is None:
                with _PILLOW_LIMIT_LOCK:
                    old_limit = Image.MAX_IMAGE_PIXELS
                    Image.MAX_IMAGE_PIXELS = MAX_UNDERLAY_PIXELS
                    try:
                        with Image.open(img_path) as im:
                            if im.size[0] * im.size[1] > MAX_UNDERLAY_PIXELS:
                                raise Image.DecompressionBombError(
                                    "Obraz podkładu przekracza dopuszczalny limit pikseli."
                                )
                            exif = im.getexif()
                            exif_orient = int(exif.get(274, 1)) if exif else 1
                    finally:
                        Image.MAX_IMAGE_PIXELS = old_limit
                if exif_orient != 1:
                    raise ValueError(
                        f"Obraz podkładu '{img_path}' posiada orientację EXIF ({exif_orient}) "
                        f"bez znormalizowanej kopii PNG. Użyj embed_image=True lub zaimportuj z --render-png."
                    )
            href = str(img_path)

        ET.SubElement(
            underlay_group,
            f"{{{SVG_NS}}}image",
            {
                "x": "0",
                "y": "0",
                "width": f"{underlay.width_units:.2f}",
                "height": f"{underlay.height_units:.2f}",
                "preserveAspectRatio": "none",
                "transform": f"matrix({a:.6f} {b:.6f} {c:.6f} {d:.6f} {o_pt[0]:.2f} {o_pt[1]:.2f})",
                "href": href,
            },
        )
    else:
        raise ValueError(
            f"Podkład '{underlay.id}' w przestrzeni '{cal.coordinate_space.value}' (PDF_PT) "
            f"nie posiada zrasteryzowanego obrazu PNG. Zaimportuj PDF z --render-png przed generowaniem overlay.svg."
        )

    cal_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-calibration"})
    pa_m = underlay_to_model(cal.reference_point_a, cal)
    pb_m = underlay_to_model(cal.reference_point_b, cal)
    pa = to_svg(pa_m.x, pa_m.y)
    pb = to_svg(pb_m.x, pb_m.y)
    ET.SubElement(
        cal_group,
        f"{{{SVG_NS}}}line",
        {
            "x1": f"{pa[0]:.2f}",
            "y1": f"{pa[1]:.2f}",
            "x2": f"{pb[0]:.2f}",
            "y2": f"{pb[1]:.2f}",
            "stroke": "#2563EB",
            "stroke-width": "1.6",
            "stroke-dasharray": "6 4",
            "data-calibration-ref": "A-B",
        },
    )
    for label, pt in (("A", pa), ("B", pb)):
        ET.SubElement(
            cal_group,
            f"{{{SVG_NS}}}circle",
            {"cx": f"{pt[0]:.2f}", "cy": f"{pt[1]:.2f}", "r": "4.0", "fill": "#2563EB"},
        )
        t_el = ET.SubElement(
            cal_group,
            f"{{{SVG_NS}}}text",
            {
                "x": f"{pt[0] + 6.0:.2f}",
                "y": f"{pt[1] - 6.0:.2f}",
                "font-family": "DejaVu Sans, Arial, sans-serif",
                "font-size": "10",
                "font-weight": "bold",
                "fill": "#1D4ED8",
            },
        )
        t_el.text = label

    for chk in cal.control_checks:
        ca_m = underlay_to_model(chk.point_a, cal)
        cb_m = underlay_to_model(chk.point_b, cal)
        ca = to_svg(ca_m.x, ca_m.y)
        cb = to_svg(cb_m.x, cb_m.y)
        color = "#16A34A" if chk.within_tolerance else "#DC2626"
        ET.SubElement(
            cal_group,
            f"{{{SVG_NS}}}line",
            {
                "x1": f"{ca[0]:.2f}",
                "y1": f"{ca[1]:.2f}",
                "x2": f"{cb[0]:.2f}",
                "y2": f"{cb[1]:.2f}",
                "stroke": color,
                "stroke-width": "1.5",
                "stroke-dasharray": "4 3",
                "data-control-check-id": chk.measurement_id,
            },
        )
        lbl = ET.SubElement(
            cal_group,
            f"{{{SVG_NS}}}text",
            {
                "x": f"{(ca[0] + cb[0]) * 0.5 + 4.0:.2f}",
                "y": f"{(ca[1] + cb[1]) * 0.5 - 4.0:.2f}",
                "font-family": "DejaVu Sans, Arial, sans-serif",
                "font-size": "9",
                "fill": color,
            },
        )
        lbl.text = f"{chk.measurement_id}: Δ={format_pl_number(chk.discrepancy_m * 1000.0, 1)} mm"


def export_svg(
    apartment: Apartment,
    output_path: Path,
    *,
    include_underlay: bool = False,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
    embed_underlay_image: bool = True,
    resolved_underlay_path: Path | None = None,
) -> SvgVerificationResult:
    """Export a validated Apartment (v1.0, v1.1 or v1.2) to clean vector SVG and verify it."""
    report = report_with_rejected_errors(validate_apartment(apartment))
    if not report.is_valid:
        raise ExportBlockedError(report)

    metrics = calculate_apartment_metrics(apartment)
    vertex_map = {v.id: v for v in apartment.vertices}
    min_x, min_y, max_x, max_y = _compute_apartment_bounds(apartment)

    span_x = max(max_x - min_x, 0.5)
    span_y = max(max_y - min_y, 0.5)

    margin_x = 125.0
    header_h = 130.0
    footer_h = 115.0
    draw_w = span_x * PX_PER_METER
    draw_h = span_y * PX_PER_METER

    total_w = draw_w + 2.0 * margin_x
    total_h = header_h + draw_h + footer_h

    def to_svg(x_m: float, y_m: float) -> tuple[float, float]:
        sx = margin_x + (x_m - min_x) * PX_PER_METER
        sy = header_h + (max_y - y_m) * PX_PER_METER
        return sx, sy

    ET.register_namespace("", SVG_NS)
    svg = ET.Element(
        f"{{{SVG_NS}}}svg",
        {
            "version": "1.1",
            "width": f"{total_w:.2f}",
            "height": f"{total_h:.2f}",
            "viewBox": f"0 0 {total_w:.2f} {total_h:.2f}",
            "data-project-id": apartment.project_id,
            "data-schema-version": apartment.schema_version,
        },
    )

    ET.SubElement(
        svg,
        f"{{{SVG_NS}}}rect",
        {
            "x": "0",
            "y": "0",
            "width": f"{total_w:.2f}",
            "height": f"{total_h:.2f}",
            "fill": "#FFFFFF",
        },
    )

    # Header
    header_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-header"})
    title_el = ET.SubElement(
        header_group,
        f"{{{SVG_NS}}}text",
        {
            "x": f"{total_w / 2.0:.2f}",
            "y": "32",
            "text-anchor": "middle",
            "font-family": "DejaVu Sans, Arial, sans-serif",
            "font-size": "18",
            "font-weight": "bold",
            "fill": "#111827",
        },
    )
    title_el.text = "SCAN2PLAN AI – Rzut inwentaryzacyjny"

    subtitle_el = ET.SubElement(
        header_group,
        f"{{{SVG_NS}}}text",
        {
            "x": f"{total_w / 2.0:.2f}",
            "y": "54",
            "text-anchor": "middle",
            "font-family": "DejaVu Sans, Arial, sans-serif",
            "font-size": "12",
            "fill": "#374151",
        },
    )
    subtitle_el.text = (
        f"Projekt: {apartment.project_id} | {apartment.name} | "
        f"Powierzchnia geometryczna: {format_pl_number(metrics.total_geometric_floor_area_m2)} m²"
    )

    # Optional archival underlay + calibration overlay (v0.3)
    show_underlay = (
        include_underlay
        and apartment.underlay is not None
        and apartment.underlay.calibration is not None
    )
    if show_underlay and apartment.underlay is not None:
        _append_underlay_and_calibration_layers(
            svg,
            apartment.underlay,
            to_svg,
            base_dir=underlay_base_dir,
            allowed_root=allowed_root,
            embed_image=embed_underlay_image,
            resolved_underlay_path=resolved_underlay_path,
        )

    # Rooms layer
    rooms_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-rooms"})
    room_polygons = {r.id: build_room_polygon(r, vertex_map) for r in apartment.rooms}
    room_metrics_map = {rm.room_id: rm for rm in metrics.rooms}

    for room in apartment.rooms:
        poly = room_polygons[room.id]
        pts_str = " ".join(
            f"{to_svg(x, y)[0]:.2f},{to_svg(x, y)[1]:.2f}" for x, y in poly.coordinates
        )
        room_attrs = {
            "data-room-id": room.id,
            "data-room-name": room.name,
            "points": pts_str,
            "fill": "#DBEAFE" if show_underlay else "#F8FAFC",
            "stroke": "none",
        }
        if show_underlay:
            room_attrs["fill-opacity"] = "0.28"
        ET.SubElement(rooms_group, f"{{{SVG_NS}}}polygon", room_attrs)

    # Physical walls layer
    walls_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-walls"})
    shared_wall_seg_ids: set[str] = set()
    ext_wall_thickness_by_seg: dict[str, float] = {}

    for wall in apartment.walls:
        wgeom = build_wall_geometry(apartment, wall)
        if len(wall.face_segment_ids) == 2:
            shared_wall_seg_ids.update(wall.face_segment_ids)
        elif len(wall.face_segment_ids) == 1 and wall.thickness_m is not None:
            ext_wall_thickness_by_seg[wall.face_segment_ids[0]] = wall.thickness_m

        if wgeom.polygon_coordinates is not None:
            pts_str = " ".join(
                f"{to_svg(x, y)[0]:.2f},{to_svg(x, y)[1]:.2f}" for x, y in wgeom.polygon_coordinates
            )
            ET.SubElement(
                walls_group,
                f"{{{SVG_NS}}}polygon",
                {
                    "data-wall-id": wall.id,
                    "data-structural-type": wall.structural_type.value,
                    "points": pts_str,
                    "fill": "#CBD5E1",
                    "stroke": "#1E293B",
                    "stroke-width": "1.5",
                },
            )

    # Boundary segments (drawn once each)
    segments_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-segments"})
    drawn_seg_ids: set[str] = set()
    for room in apartment.rooms:
        for seg in get_room_boundary_segments(apartment, room):
            if seg.id in drawn_seg_ids:
                continue
            drawn_seg_ids.add(seg.id)
            vs = vertex_map[seg.start_vertex_id]
            ve = vertex_map[seg.end_vertex_id]
            x1, y1 = to_svg(vs.x, vs.y)
            x2, y2 = to_svg(ve.x, ve.y)
            ET.SubElement(
                segments_group,
                f"{{{SVG_NS}}}line",
                {
                    "data-segment-id": seg.id,
                    "x1": f"{x1:.2f}",
                    "y1": f"{y1:.2f}",
                    "x2": f"{x2:.2f}",
                    "y2": f"{y2:.2f}",
                    "stroke": "#0F172A",
                    "stroke-width": "2.4",
                    "stroke-linecap": "round",
                },
            )

    # Openings layer (doors, windows, passages – including through-wall cutouts on 2-face walls)
    openings_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-openings"})
    for op in apartment.openings:
        ogeom = calculate_opening_geometry(apartment, op)
        sx1, sy1 = to_svg(ogeom.start_point.x, ogeom.start_point.y)
        sx2, sy2 = to_svg(ogeom.end_point.x, ogeom.end_point.y)

        seg_dx = sx2 - sx1
        seg_dy = sy2 - sy1
        seg_len_px = math.hypot(seg_dx, seg_dy)
        if seg_len_px <= 1e-6:
            continue
        nx_px = -seg_dy / seg_len_px
        ny_px = seg_dx / seg_len_px

        def _add_through_wall_cutout(parent: ET.Element) -> None:
            if ogeom.opposite_start_point is None or ogeom.opposite_end_point is None:
                return
            ox1, oy1 = to_svg(ogeom.opposite_start_point.x, ogeom.opposite_start_point.y)
            ox2, oy2 = to_svg(ogeom.opposite_end_point.x, ogeom.opposite_end_point.y)
            cut_pts = f"{sx1:.2f},{sy1:.2f} {sx2:.2f},{sy2:.2f} {ox2:.2f},{oy2:.2f} {ox1:.2f},{oy1:.2f}"
            ET.SubElement(
                parent,
                f"{{{SVG_NS}}}polygon",
                {"points": cut_pts, "fill": "#F8FAFC", "stroke": "none"},
            )
            ET.SubElement(
                parent,
                f"{{{SVG_NS}}}line",
                {
                    "x1": f"{ox1:.2f}",
                    "y1": f"{oy1:.2f}",
                    "x2": f"{ox2:.2f}",
                    "y2": f"{oy2:.2f}",
                    "stroke": "#FFFFFF",
                    "stroke-width": "4.2",
                },
            )
            for a_pt, b_pt in (((sx1, sy1), (ox1, oy1)), ((sx2, sy2), (ox2, oy2))):
                ET.SubElement(
                    parent,
                    f"{{{SVG_NS}}}line",
                    {
                        "x1": f"{a_pt[0]:.2f}",
                        "y1": f"{a_pt[1]:.2f}",
                        "x2": f"{b_pt[0]:.2f}",
                        "y2": f"{b_pt[1]:.2f}",
                        "stroke": "#92400E" if op.opening_type == OpeningType.DOOR else "#64748B",
                        "stroke-width": "1.6",
                    },
                )

        if op.opening_type == OpeningType.DOOR:
            g = ET.SubElement(
                openings_group,
                f"{{{SVG_NS}}}g",
                {"data-door-id": op.id, "data-segment-id": op.segment_id},
            )
            _add_through_wall_cutout(g)
            ET.SubElement(
                g,
                f"{{{SVG_NS}}}line",
                {
                    "x1": f"{sx1:.2f}",
                    "y1": f"{sy1:.2f}",
                    "x2": f"{sx2:.2f}",
                    "y2": f"{sy2:.2f}",
                    "stroke": "#FFFFFF",
                    "stroke-width": "4.2",
                },
            )
            for px, py in ((sx1, sy1), (sx2, sy2)):
                ET.SubElement(
                    g,
                    f"{{{SVG_NS}}}line",
                    {
                        "x1": f"{px - nx_px * 4.5:.2f}",
                        "y1": f"{py - ny_px * 4.5:.2f}",
                        "x2": f"{px + nx_px * 4.5:.2f}",
                        "y2": f"{py + ny_px * 4.5:.2f}",
                        "stroke": "#92400E",
                        "stroke-width": "1.6",
                    },
                )

            swing_svg = compute_door_swing_svg(ogeom, to_svg)
            if swing_svg is not None:
                hinge, _, tip, _, arc_path = swing_svg

                ET.SubElement(
                    g,
                    f"{{{SVG_NS}}}line",
                    {
                        "x1": f"{hinge[0]:.2f}",
                        "y1": f"{hinge[1]:.2f}",
                        "x2": f"{tip[0]:.2f}",
                        "y2": f"{tip[1]:.2f}",
                        "stroke": "#92400E",
                        "stroke-width": "1.8",
                    },
                )
                ET.SubElement(
                    g,
                    f"{{{SVG_NS}}}path",
                    {
                        "d": arc_path,
                        "fill": "none",
                        "stroke": "#B45309",
                        "stroke-width": "1.1",
                        "stroke-dasharray": "4 3",
                    },
                )

        elif op.opening_type == OpeningType.WINDOW:
            g = ET.SubElement(
                openings_group,
                f"{{{SVG_NS}}}g",
                {"data-window-id": op.id, "data-segment-id": op.segment_id},
            )
            ET.SubElement(
                g,
                f"{{{SVG_NS}}}line",
                {
                    "x1": f"{sx1:.2f}",
                    "y1": f"{sy1:.2f}",
                    "x2": f"{sx2:.2f}",
                    "y2": f"{sy2:.2f}",
                    "stroke": "#FFFFFF",
                    "stroke-width": "4.8",
                },
            )
            for offset in (-2.2, 2.2):
                ET.SubElement(
                    g,
                    f"{{{SVG_NS}}}line",
                    {
                        "x1": f"{sx1 + nx_px * offset:.2f}",
                        "y1": f"{sy1 + ny_px * offset:.2f}",
                        "x2": f"{sx2 + nx_px * offset:.2f}",
                        "y2": f"{sy2 + ny_px * offset:.2f}",
                        "stroke": "#0284C7",
                        "stroke-width": "1.4",
                    },
                )
            for px, py in ((sx1, sy1), (sx2, sy2)):
                ET.SubElement(
                    g,
                    f"{{{SVG_NS}}}line",
                    {
                        "x1": f"{px - nx_px * 3.5:.2f}",
                        "y1": f"{py - ny_px * 3.5:.2f}",
                        "x2": f"{px + nx_px * 3.5:.2f}",
                        "y2": f"{py + ny_px * 3.5:.2f}",
                        "stroke": "#0284C7",
                        "stroke-width": "1.5",
                    },
                )
        else:
            g = ET.SubElement(
                openings_group,
                f"{{{SVG_NS}}}g",
                {"data-opening-id": op.id, "data-segment-id": op.segment_id},
            )
            _add_through_wall_cutout(g)
            ET.SubElement(
                g,
                f"{{{SVG_NS}}}line",
                {
                    "x1": f"{sx1:.2f}",
                    "y1": f"{sy1:.2f}",
                    "x2": f"{sx2:.2f}",
                    "y2": f"{sy2:.2f}",
                    "stroke": "#FFFFFF",
                    "stroke-width": "4.0",
                },
            )
            ET.SubElement(
                g,
                f"{{{SVG_NS}}}line",
                {
                    "x1": f"{sx1:.2f}",
                    "y1": f"{sy1:.2f}",
                    "x2": f"{sx2:.2f}",
                    "y2": f"{sy2:.2f}",
                    "stroke": "#64748B",
                    "stroke-width": "1.2",
                    "stroke-dasharray": "5 4",
                },
            )

    # Dimensions layer
    dims_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-dimensions"})
    seg_to_rooms = map_segments_to_rooms(apartment)
    dimensioned_segs: set[str] = set()

    for room in apartment.rooms:
        poly = room_polygons[room.id]
        for seg in get_room_boundary_segments(apartment, room):
            if seg.id in dimensioned_segs:
                continue
            dimensioned_segs.add(seg.id)
            vs = vertex_map[seg.start_vertex_id]
            ve = vertex_map[seg.end_vertex_id]
            p1 = (vs.x, vs.y)
            p2 = (ve.x, ve.y)
            seg_len_m = calculate_distance(p1, p2)
            out_nx, out_ny = compute_segment_outward_normal(poly, p1, p2)

            if seg.id in shared_wall_seg_ids or len(seg_to_rooms.get(seg.id, [])) > 1:
                offset_m = -0.18
                draw_ext_lines = False
            else:
                ext_t = ext_wall_thickness_by_seg.get(seg.id, 0.0)
                offset_m = ext_t + 0.32
                draw_ext_lines = True

            d1_m = (p1[0] + out_nx * offset_m, p1[1] + out_ny * offset_m)
            d2_m = (p2[0] + out_nx * offset_m, p2[1] + out_ny * offset_m)
            ds1 = to_svg(d1_m[0], d1_m[1])
            ds2 = to_svg(d2_m[0], d2_m[1])

            if draw_ext_lines:
                ET.SubElement(
                    dims_group,
                    f"{{{SVG_NS}}}line",
                    {
                        "x1": f"{ds1[0]:.2f}",
                        "y1": f"{ds1[1]:.2f}",
                        "x2": f"{ds2[0]:.2f}",
                        "y2": f"{ds2[1]:.2f}",
                        "stroke": "#64748B",
                        "stroke-width": "0.9",
                    },
                )
                for p_base, p_dim in ((p1, d1_m), (p2, d2_m)):
                    b_svg = to_svg(p_base[0], p_base[1])
                    d_svg = to_svg(p_dim[0], p_dim[1])
                    ET.SubElement(
                        dims_group,
                        f"{{{SVG_NS}}}line",
                        {
                            "x1": f"{b_svg[0]:.2f}",
                            "y1": f"{b_svg[1]:.2f}",
                            "x2": f"{d_svg[0]:.2f}",
                            "y2": f"{d_svg[1]:.2f}",
                            "stroke": "#94A3B8",
                            "stroke-width": "0.7",
                            "stroke-dasharray": "2 2",
                        },
                    )

            mid_x = (ds1[0] + ds2[0]) * 0.5
            mid_y = (ds1[1] + ds2[1]) * 0.5
            angle_deg = _readable_text_angle_deg(ds2[0] - ds1[0], ds2[1] - ds1[1])
            dim_text = ET.SubElement(
                dims_group,
                f"{{{SVG_NS}}}text",
                {
                    "x": f"{mid_x:.2f}",
                    "y": f"{mid_y - 4.0:.2f}",
                    "text-anchor": "middle",
                    "transform": f"rotate({angle_deg:.2f} {mid_x:.2f} {mid_y:.2f})",
                    "font-family": "DejaVu Sans, Arial, sans-serif",
                    "font-size": "10",
                    "fill": "#475569",
                },
            )
            dim_text.text = f"{format_pl_number(seg_len_m)} m"

    # Room labels layer
    labels_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-labels"})
    for room in apartment.rooms:
        poly = room_polygons[room.id]
        rm = room_metrics_map[room.id]
        lx, ly = to_svg(poly.label_point.x, poly.label_point.y)
        name_el = ET.SubElement(
            labels_group,
            f"{{{SVG_NS}}}text",
            {
                "x": f"{lx:.2f}",
                "y": f"{ly - 4.0:.2f}",
                "text-anchor": "middle",
                "font-family": "DejaVu Sans, Arial, sans-serif",
                "font-size": "13",
                "font-weight": "bold",
                "fill": "#0F172A",
            },
        )
        name_el.text = room.name

        area_el = ET.SubElement(
            labels_group,
            f"{{{SVG_NS}}}text",
            {
                "x": f"{lx:.2f}",
                "y": f"{ly + 13.0:.2f}",
                "text-anchor": "middle",
                "font-family": "DejaVu Sans, Arial, sans-serif",
                "font-size": "11",
                "fill": "#334155",
            },
        )
        area_el.text = f"{format_pl_number(rm.area_m2)} m²"

    # Vertices layer
    vertices_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-vertices"})
    used_vertex_ids = {vid for room in apartment.rooms for vid in room.vertex_ids}
    for vid in sorted(used_vertex_ids):
        v = vertex_map[vid]
        vx, vy = to_svg(v.x, v.y)
        ET.SubElement(
            vertices_group,
            f"{{{SVG_NS}}}circle",
            {
                "data-vertex-id": v.id,
                "cx": f"{vx:.2f}",
                "cy": f"{vy:.2f}",
                "r": "3.2",
                "fill": "#2563EB",
                "stroke": "#FFFFFF",
                "stroke-width": "1.0",
            },
        )

    # Footer draft status
    footer_group = ET.SubElement(svg, f"{{{SVG_NS}}}g", {"id": "layer-footer"})
    notice_y = total_h - 38.0 if show_underlay else total_h - 28.0
    notice_el = ET.SubElement(
        footer_group,
        f"{{{SVG_NS}}}text",
        {
            "x": f"{total_w / 2.0:.2f}",
            "y": f"{notice_y:.2f}",
            "text-anchor": "middle",
            "font-family": "DejaVu Sans, Arial, sans-serif",
            "font-size": "12",
            "font-weight": "bold",
            "fill": "#991B1B",
        },
    )
    notice_el.text = DRAFT_NOTICE
    if show_underlay:
        arch_el = ET.SubElement(
            footer_group,
            f"{{{SVG_NS}}}text",
            {
                "x": f"{total_w / 2.0:.2f}",
                "y": f"{total_h - 18.0:.2f}",
                "text-anchor": "middle",
                "font-family": "DejaVu Sans, Arial, sans-serif",
                "font-size": "10",
                "font-weight": "bold",
                "fill": "#B45309",
            },
        )
        arch_el.text = ARCHIVAL_UNDERLAY_NOTICE

    # Atomic write + verify
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")
    xml_bytes = ET.tostring(svg, encoding="utf-8", xml_declaration=True)
    try:
        tmp_path.write_bytes(xml_bytes + b"\n")
        verification = verify_svg(tmp_path, apartment)
        if not verification.is_valid:
            raise SvgVerificationError(verification)
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return verify_svg(output_path, apartment)


def export_underlay_overlay_svg(
    apartment: Apartment,
    output_path: Path,
    *,
    base_dir: Path | None = None,
    allowed_root: Path | None = None,
    embed_image: bool = True,
    resolved_underlay_path: Path | None = None,
) -> SvgVerificationResult:
    """Export a verification SVG overlaying vectorized geometry onto its archival underlay."""
    if apartment.underlay is None or apartment.underlay.calibration is None:
        raise ValueError("Model nie zawiera skalibrowanego podkładu archiwalnego do wygenerowania overlay.svg.")
    return export_svg(
        apartment,
        output_path,
        include_underlay=True,
        underlay_base_dir=base_dir,
        allowed_root=allowed_root,
        embed_underlay_image=embed_image,
        resolved_underlay_path=resolved_underlay_path,
    )
