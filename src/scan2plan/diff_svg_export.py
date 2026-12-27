"""Deterministic SVG export and verification for differential inventory views (v0.7 – TASK 007B).

Design guarantees:
- Consumes ``build_diff_scene()`` directly (single source of truth, single ``svg_y_down`` inversion).
- Color + hatch pattern + dashed stroke + text labels ensure readability in grayscale B&W print
  and for color-blind users.
- Interior polygon holes are preserved via ``fill-rule="evenodd"`` SVG paths.
- Built exclusively via ``xml.etree.ElementTree`` with ``sanitize_xml_text()`` on every dynamic
  string (no malformed XML control chars, no raw string interpolation).
- Atomic write (``BaseException`` temp cleanup) + mandatory ``verify_diff_svg()`` post-export audit
  against canonical ``DRAFT_NOTICE``.
"""

from __future__ import annotations

import os
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from scan2plan.diff_engine import (
    ApartmentDiff,
    ChangeKind,
    DiffViewMode,
    MatchMethod,
    OpeningChangeKind,
    ScenePolygonShape,
    StructuralWarningSeverity,
    build_diff_scene,
)
from scan2plan.documentation import STATE_LABELS_PL, sanitize_xml_text
from scan2plan.dxf_export import DRAFT_NOTICE
from scan2plan.models import Apartment
from scan2plan.svg_export import SVG_NS, _check_svg_non_finite

DIFF_VIEW_LABELS_PL: dict[DiffViewMode, str] = {
    DiffViewMode.DEMOLITION: "RZUT WYBURZEŃ",
    DiffViewMode.NEW_ELEMENTS: "RZUT NOWYCH ELEMENTÓW",
    DiffViewMode.COMBINED: "PORÓWNANIE RÓŻNICOWE (ŁĄCZNE)",
}

DIFF_CHANGE_LABELS_PL: dict[ChangeKind, str] = {
    ChangeKind.UNCHANGED: "Bez zmian",
    ChangeKind.MODIFIED: "Zmodyfikowano",
    ChangeKind.ADDED: "Nowy",
    ChangeKind.REMOVED: "Usunięty / wyburzony",
}

DIFF_OPENING_LABELS_PL: dict[OpeningChangeKind, str] = {
    OpeningChangeKind.UNCHANGED: "Bez zmian",
    OpeningChangeKind.MODIFIED: "Zmodyfikowano",
    OpeningChangeKind.ADDED: "Nowy (w nowej ścianie)",
    OpeningChangeKind.REMOVED: "Usunięty (ze ścianą)",
    OpeningChangeKind.BRICKED_UP: "Zamurowany",
    OpeningChangeKind.PIERCED: "Wykuty (w istniejącej ścianie)",
}

MATCH_METHOD_LABELS_PL: dict[MatchMethod, str] = {
    MatchMethod.ID: "ID",
    MatchMethod.GEOMETRY: "geometria",
    MatchMethod.NONE: "brak pary",
}

DIFF_WARNING_SEVERITY_LABELS_PL: dict[StructuralWarningSeverity, str] = {
    StructuralWarningSeverity.CRITICAL: "KRYTYCZNE",
    StructuralWarningSeverity.WARNING: "OSTRZEŻENIE",
}

_WALL_STYLE_MAP: dict[str, tuple[str, str, str | None]] = {
    "existing": ("#475569", "#cbd5e1", None),
    "demolished": ("#b91c1c", "url(#hatch-diagonal-demo)", "8 4"),
    "added": ("#15803d", "url(#hatch-cross-new)", None),
}

_HATCH_FILL_IDS: dict[str, str] = {
    "none": "#cbd5e1",
    "diagonal_demo": "url(#hatch-diagonal-demo)",
    "cross_new": "url(#hatch-cross-new)",
    "dashed_mod": "url(#hatch-dashed-mod)",
}

_OPENING_STYLE_MAP: dict[OpeningChangeKind, tuple[str, str | None]] = {
    OpeningChangeKind.UNCHANGED: ("#475569", None),
    OpeningChangeKind.MODIFIED: ("#b45309", "4 3"),
    OpeningChangeKind.REMOVED: ("#b91c1c", "6 3"),
    OpeningChangeKind.BRICKED_UP: ("#991b1b", "3 2"),
    OpeningChangeKind.ADDED: ("#15803d", None),
    OpeningChangeKind.PIERCED: ("#166534", "10 2"),
}

_MIN_SVG_WIDTH_PX: float = 860.0


class DiffSvgVerificationError(RuntimeError):
    """Raised when a generated diff SVG fails post-export XML or semantic checks."""

    def __init__(self, result: DiffSvgVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik SVG różnicowy nie przeszedł weryfikacji: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DiffSvgVerificationResult:
    """Result of parsing and auditing a generated differential SVG drawing."""

    path: Path
    xml_valid: bool
    view_mode: DiffViewMode
    viewbox: tuple[float, float, float, float] | None
    room_count: int
    wall_count: int
    opening_count: int
    has_draft_notice: bool
    has_legend: bool
    has_patterns: bool
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def validate_diff_matches_apartments(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
) -> None:
    """Ensure ``diff`` corresponds to the provided ``baseline`` and ``target`` models."""
    if diff.baseline_project_id != baseline.project_id or diff.baseline_state != baseline.state:
        raise ValueError(
            "Obiekt ApartmentDiff nie odpowiada modelowi bazowemu (niezgodny project_id lub state)."
        )
    if diff.target_project_id != target.project_id or diff.target_state != target.state:
        raise ValueError(
            "Obiekt ApartmentDiff nie odpowiada modelowi docelowemu (niezgodny project_id lub state)."
        )


def _xml_safe(value: str | None) -> str:
    return sanitize_xml_text(value)


def _shape_to_svg_path(shape: ScenePolygonShape) -> str:
    segments: list[str] = []
    for ring in (shape.exterior, *shape.holes):
        if len(ring) < 3:
            continue
        cmds = [f"M {ring[0].x:.2f} {ring[0].y:.2f}"]
        for pt in ring[1:]:
            cmds.append(f"L {pt.x:.2f} {pt.y:.2f}")
        cmds.append("Z")
        segments.append(" ".join(cmds))
    return " ".join(segments)


def _add_hatch_defs(root: ET.Element) -> None:
    defs = ET.SubElement(root, "defs")

    p_demo = ET.SubElement(
        defs,
        "pattern",
        id="hatch-diagonal-demo",
        width="10",
        height="10",
        patternUnits="userSpaceOnUse",
        patternTransform="rotate(45)",
    )
    ET.SubElement(p_demo, "rect", x="0", y="0", width="10", height="10", fill="#fee2e2")
    ET.SubElement(
        p_demo, "line", x1="0", y1="0", x2="0", y2="10", stroke="#b91c1c", **{"stroke-width": "2"}
    )

    p_new = ET.SubElement(
        defs,
        "pattern",
        id="hatch-cross-new",
        width="10",
        height="10",
        patternUnits="userSpaceOnUse",
    )
    ET.SubElement(p_new, "rect", x="0", y="0", width="10", height="10", fill="#dcfce7")
    ET.SubElement(
        p_new, "line", x1="0", y1="0", x2="10", y2="10", stroke="#15803d", **{"stroke-width": "1.2"}
    )
    ET.SubElement(
        p_new, "line", x1="10", y1="0", x2="0", y2="10", stroke="#15803d", **{"stroke-width": "1.2"}
    )

    p_mod = ET.SubElement(
        defs,
        "pattern",
        id="hatch-dashed-mod",
        width="8",
        height="8",
        patternUnits="userSpaceOnUse",
    )
    ET.SubElement(p_mod, "rect", x="0", y="0", width="8", height="8", fill="#fef3c7")
    ET.SubElement(
        p_mod,
        "line",
        x1="0",
        y1="4",
        x2="8",
        y2="4",
        stroke="#b45309",
        **{"stroke-width": "1.5", "stroke-dasharray": "4 2"},
    )


def verify_diff_svg(
    path: Path,
    diff: ApartmentDiff,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
) -> DiffSvgVerificationResult:
    """Parse and verify a generated differential SVG file against canonical DRAFT_NOTICE."""
    raw = path.read_text(encoding="utf-8")
    reasons: list[str] = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return DiffSvgVerificationResult(
            path=path,
            xml_valid=False,
            view_mode=view_mode,
            viewbox=None,
            room_count=0,
            wall_count=0,
            opening_count=0,
            has_draft_notice=False,
            has_legend=False,
            has_patterns=False,
            failure_reasons=(f"Nieprawidłowy XML SVG: {exc}",),
        )

    vb_str = root.attrib.get("viewBox", "")
    viewbox: tuple[float, float, float, float] | None = None
    try:
        parts = [float(p) for p in vb_str.split()]
        if len(parts) == 4 and parts[2] > 0.0 and parts[3] > 0.0:
            viewbox = (parts[0], parts[1], parts[2], parts[3])
        else:
            reasons.append(f"Nieprawidłowy atrybut viewBox: '{vb_str}'.")
    except ValueError:
        reasons.append(f"Nieprawidłowy atrybut viewBox: '{vb_str}'.")

    _check_svg_non_finite(root, reasons)

    if root.attrib.get("data-diff-view-mode") != view_mode.value:
        reasons.append("Brak lub niezgodny atrybut data-diff-view-mode.")

    room_count = 0
    wall_count = 0
    opening_count = 0
    pattern_ids: set[str] = set()
    has_legend = False
    all_text_parts: list[str] = []

    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1]
        if tag == "pattern" and "id" in elem.attrib:
            pattern_ids.add(elem.attrib["id"])
        if elem.attrib.get("id") == "diff-legend":
            has_legend = True
        dk = elem.attrib.get("data-diff-kind")
        if dk == "room":
            room_count += 1
        elif dk == "wall":
            wall_count += 1
        elif dk == "opening":
            opening_count += 1
        if elem.text:
            all_text_parts.append(elem.text)

    combined_text = " ".join(all_text_parts)
    has_draft = DRAFT_NOTICE in combined_text
    if not has_draft:
        reasons.append(f"Brak wymaganej klauzuli '{DRAFT_NOTICE}'.")
    if not has_legend:
        reasons.append("Brak legendy wzorców różnicowych (id='diff-legend').")
    has_patterns = {"hatch-diagonal-demo", "hatch-cross-new", "hatch-dashed-mod"}.issubset(pattern_ids)
    if not has_patterns:
        reasons.append("Brak definicji wzorców szrafowania SVG (<pattern>).")
    b_pid = _xml_safe(diff.baseline_project_id)
    t_pid = _xml_safe(diff.target_project_id)
    if b_pid not in combined_text or t_pid not in combined_text:
        reasons.append("Brak identyfikatora projektu bazowego lub docelowego w nagłówku rysunku SVG.")

    expected_rooms = sum(
        1
        for r in diff.rooms
        if not (view_mode == DiffViewMode.DEMOLITION and r.change_kind == ChangeKind.ADDED)
        and not (view_mode == DiffViewMode.NEW_ELEMENTS and r.change_kind == ChangeKind.REMOVED)
    )
    if room_count != expected_rooms:
        reasons.append(f"Niezgodna liczba pomieszczeń w SVG ({room_count} != {expected_rooms}).")

    return DiffSvgVerificationResult(
        path=path,
        xml_valid=True,
        view_mode=view_mode,
        viewbox=viewbox,
        room_count=room_count,
        wall_count=wall_count,
        opening_count=opening_count,
        has_draft_notice=has_draft,
        has_legend=has_legend,
        has_patterns=has_patterns,
        failure_reasons=tuple(reasons),
    )


def export_diff_svg(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    output_path: Path | str,
    *,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
) -> DiffSvgVerificationResult:
    """Export a differential inventory floor plan to SVG and audit it atomically."""
    validate_diff_matches_apartments(diff, baseline, target)
    scene = build_diff_scene(diff, baseline, target, view_mode=view_mode)
    vb = scene.viewbox
    eff_w = max(vb.width, _MIN_SVG_WIDTH_PX)
    x_offset = 0.5 * (eff_w - vb.width)
    # Extra height when legend wraps to 2 rows or coordinate_frame_warning appears.
    eff_h = vb.height

    root = ET.Element(
        "svg",
        xmlns=SVG_NS,
        viewBox=f"{vb.x:.2f} {vb.y:.2f} {eff_w:.2f} {eff_h:.2f}",
        width=f"{eff_w:.2f}",
        height=f"{eff_h:.2f}",
        **{
            "data-coordinate-system": scene.coordinate_system,
            "data-diff-view-mode": view_mode.value,
            "data-baseline-state": scene.baseline_state.value,
            "data-target-state": scene.target_state.value,
        },
    )
    _add_hatch_defs(root)

    ET.SubElement(
        root,
        "rect",
        x=f"{vb.x:.2f}",
        y=f"{vb.y:.2f}",
        width=f"{eff_w:.2f}",
        height=f"{eff_h:.2f}",
        fill="#ffffff",
    )

    # Header block
    header = ET.SubElement(root, "g", id="diff-header")
    title = ET.SubElement(
        header,
        "text",
        x="24",
        y="30",
        fill="#0f172a",
        **{"font-family": "DejaVu Sans, Arial, sans-serif", "font-size": "17", "font-weight": "bold"},
    )
    title.text = _xml_safe(f"{DIFF_VIEW_LABELS_PL[view_mode]} — {DRAFT_NOTICE}")

    b_state_pl = STATE_LABELS_PL.get(diff.baseline_state, diff.baseline_state.value)
    t_state_pl = STATE_LABELS_PL.get(diff.target_state, diff.target_state.value)
    sub = ET.SubElement(
        header,
        "text",
        x="24",
        y="52",
        fill="#334155",
        **{"font-family": "DejaVu Sans, Arial, sans-serif", "font-size": "11.5"},
    )
    sub.text = _xml_safe(
        f"Baza: {diff.baseline_project_id} ({b_state_pl}) → "
        f"Cel: {diff.target_project_id} ({t_state_pl}) | "
        f"Tryb: {diff.options.mode.value} | "
        f"Ostrzeżenia: {diff.summary.structural_warning_count} "
        f"(krytyczne: {diff.summary.critical_warning_count})"
    )

    if diff.coordinate_frame_warning:
        cw = ET.SubElement(
            header,
            "text",
            x="24",
            y="72",
            fill="#b91c1c",
            **{"font-family": "DejaVu Sans, Arial, sans-serif", "font-size": "10.5", "font-weight": "bold"},
        )
        cw.text = _xml_safe(diff.coordinate_frame_warning)

    plan_g = ET.SubElement(root, "g", id="diff-plan", transform=f"translate({x_offset:.2f} 0)")

    # Rooms layer
    rooms_g = ET.SubElement(plan_g, "g", id="diff-rooms")
    for room in scene.rooms:
        fill = "#f8fafc"
        stroke = "#64748b"
        dash: str | None = None
        if room.change_kind == ChangeKind.REMOVED:
            fill, stroke, dash = "#fef2f2", "#b91c1c", "6 3"
        elif room.change_kind == ChangeKind.ADDED:
            fill, stroke, dash = "#f0fdf4", "#15803d", None
        elif room.change_kind == ChangeKind.MODIFIED:
            fill, stroke, dash = "#fffbeb", "#b45309", "4 3"
        attrs: dict[str, str] = {
            "d": _shape_to_svg_path(room.polygon_svg),
            "fill": fill,
            "fill-rule": "evenodd",
            "stroke": stroke,
            "stroke-width": "1.2",
            "data-diff-kind": "room",
            "data-diff-id": _xml_safe(room.diff_id),
            "data-element-id": _xml_safe(room.element_id),
            "data-change-kind": room.change_kind.value,
            "data-matched-by": room.matched_by.value,
        }
        if dash:
            attrs["stroke-dasharray"] = dash
        ET.SubElement(rooms_g, "path", **attrs)
        if room.label_point_svg is not None:
            txt = ET.SubElement(
                rooms_g,
                "text",
                x=f"{room.label_point_svg.x:.2f}",
                y=f"{room.label_point_svg.y:.2f}",
                fill="#0f172a",
                **{
                    "font-family": "DejaVu Sans, Arial, sans-serif",
                    "font-size": "11",
                    "text-anchor": "middle",
                    "dominant-baseline": "central",
                },
            )
            txt.text = _xml_safe(room.label_pl)

    # Walls layer
    walls_g = ET.SubElement(plan_g, "g", id="diff-walls")
    layer_order = {"existing": 0, "demolished": 1, "added": 2}
    ordered_walls = sorted(scene.walls, key=lambda w: layer_order.get(w.layer_kind, 0))
    for wall in ordered_walls:
        stroke, default_fill, dash = _WALL_STYLE_MAP[wall.layer_kind]
        fill = _HATCH_FILL_IDS.get(wall.hatch_pattern, default_fill)
        if wall.layer_kind == "existing" and wall.hatch_pattern == "dashed_mod":
            stroke = "#b45309"
            dash = "4 3"
        base_attrs: dict[str, str] = {
            "data-diff-kind": "wall",
            "data-diff-id": _xml_safe(wall.diff_id),
            "data-element-id": _xml_safe(wall.element_id),
            "data-change-kind": wall.change_kind.value,
            "data-layer-kind": wall.layer_kind,
            "data-matched-by": wall.matched_by.value,
            "data-warning": "true" if wall.has_warning else "false",
        }
        if wall.polygon_svg is not None:
            attrs = {
                **base_attrs,
                "d": _shape_to_svg_path(wall.polygon_svg),
                "fill": fill,
                "fill-rule": "evenodd",
                "stroke": stroke,
                "stroke-width": "2.2" if wall.has_warning else "1.6",
            }
            if dash:
                attrs["stroke-dasharray"] = dash
            ET.SubElement(walls_g, "path", **attrs)
        elif wall.axis_start_svg is not None and wall.axis_end_svg is not None:
            attrs = {
                **base_attrs,
                "x1": f"{wall.axis_start_svg.x:.2f}",
                "y1": f"{wall.axis_start_svg.y:.2f}",
                "x2": f"{wall.axis_end_svg.x:.2f}",
                "y2": f"{wall.axis_end_svg.y:.2f}",
                "stroke": stroke,
                "stroke-width": "3.0",
            }
            if dash:
                attrs["stroke-dasharray"] = dash
            ET.SubElement(walls_g, "line", **attrs)

    # Openings layer
    ops_g = ET.SubElement(plan_g, "g", id="diff-openings")
    for op in scene.openings:
        stroke, dash = _OPENING_STYLE_MAP[op.change_kind]
        attrs = {
            "x1": f"{op.start_svg.x:.2f}",
            "y1": f"{op.start_svg.y:.2f}",
            "x2": f"{op.end_svg.x:.2f}",
            "y2": f"{op.end_svg.y:.2f}",
            "stroke": stroke,
            "stroke-width": "5.0",
            "stroke-linecap": "butt",
            "data-diff-kind": "opening",
            "data-diff-id": _xml_safe(op.diff_id),
            "data-element-id": _xml_safe(op.element_id),
            "data-change-kind": op.change_kind.value,
            "data-matched-by": op.matched_by.value,
            "data-warning": "true" if op.has_warning else "false",
        }
        if dash:
            attrs["stroke-dasharray"] = dash
        ET.SubElement(ops_g, "line", **attrs)
        lbl = ET.SubElement(
            ops_g,
            "text",
            x=f"{op.label_svg.x:.2f}",
            y=f"{op.label_svg.y - 8.0:.2f}",
            fill=stroke,
            **{
                "font-family": "DejaVu Sans, Arial, sans-serif",
                "font-size": "9.5",
                "font-weight": "bold" if op.has_warning else "normal",
                "text-anchor": "middle",
            },
        )
        lbl.text = _xml_safe(op.label_pl)

    # Legend bar in footer (strictly fits within eff_w)
    legend_g = ET.SubElement(root, "g", id="diff-legend")
    leg_y = eff_h - 96.0
    ET.SubElement(
        legend_g,
        "rect",
        x="24",
        y=f"{leg_y:.2f}",
        width=f"{eff_w - 48.0:.2f}",
        height="72",
        fill="#f8fafc",
        stroke="#cbd5e1",
        **{"stroke-width": "1"},
    )
    ET.SubElement(
        legend_g,
        "text",
        x="38",
        y=f"{leg_y + 18:.2f}",
        fill="#0f172a",
        **{"font-family": "DejaVu Sans, Arial, sans-serif", "font-size": "11", "font-weight": "bold"},
    ).text = "Legenda (kolor + wzór linii/szrafury — czytelne w druku czarno-białym):"

    usable_w = eff_w - 76.0
    step_x = usable_w / max(len(scene.legend_items), 1)
    item_x = 38.0
    for item in scene.legend_items:
        sw_attrs = {
            "x": f"{item_x:.2f}",
            "y": f"{leg_y + 30:.2f}",
            "width": "26",
            "height": "14",
            "fill": _HATCH_FILL_IDS.get(item.hatch_pattern, item.fill_hex),
            "stroke": item.stroke_hex,
            "stroke-width": "1.6",
        }
        if item.stroke_dasharray:
            sw_attrs["stroke-dasharray"] = item.stroke_dasharray
        ET.SubElement(legend_g, "rect", **sw_attrs)
        it_lbl = ET.SubElement(
            legend_g,
            "text",
            x=f"{item_x + 32:.2f}",
            y=f"{leg_y + 41:.2f}",
            fill="#1e293b",
            **{"font-family": "DejaVu Sans, Arial, sans-serif", "font-size": "10.0"},
        )
        it_lbl.text = _xml_safe(item.label_pl)
        item_x += step_x

    notice_txt = ET.SubElement(
        legend_g,
        "text",
        x="38",
        y=f"{leg_y + 62:.2f}",
        fill="#475569",
        **{"font-family": "DejaVu Sans, Arial, sans-serif", "font-size": "9.5"},
    )
    notice_txt.text = _xml_safe(
        f"{DRAFT_NOTICE} | Typ 'nieznany' nie oznacza ściany działowej. "
        "Rzut wektorowy nie zawiera podpisów ani pieczątek."
    )

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_", suffix=".svg", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(xml_bytes)
        result = verify_diff_svg(tmp_path, diff, view_mode)
        if not result.is_valid:
            raise DiffSvgVerificationError(result)
        os.replace(tmp_path, out)
        return DiffSvgVerificationResult(
            path=out,
            xml_valid=result.xml_valid,
            view_mode=result.view_mode,
            viewbox=result.viewbox,
            room_count=result.room_count,
            wall_count=result.wall_count,
            opening_count=result.opening_count,
            has_draft_notice=result.has_draft_notice,
            has_legend=result.has_legend,
            has_patterns=result.has_patterns,
            failure_reasons=(),
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
