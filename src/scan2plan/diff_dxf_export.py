"""Differential inventory DXF export (R2010, millimeters) and ezdxf audit (v0.7 – TASK 007B).

Design guarantees:
- Reuses ``ApartmentDiff`` polygons and axes directly (zero duplicate diff geometry).
- DXF R2010, ``$INSUNITS=4`` (millimeters).
- Explicit layers: ``A-EXIST-WALL``, ``A-EXIST-OPENING``, ``A-DEMO-WALL``, ``A-DEMO-OPENING``,
  ``A-DEMO-HATCH``, ``A-NEW-WALL``, ``A-NEW-OPENING``, ``A-NEW-HATCH``, ``A-DIFF-TEXT``,
  ``A-DIFF-LEGEND``.
- Atomic write + mandatory reopen, layer/unit/hatch/draft-notice check, and ``ezdxf`` audit.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from ezdxf import units as dxf_units

from scan2plan.diff_engine import (
    ApartmentDiff,
    ChangeKind,
    DiffViewMode,
    OpeningChangeKind,
    PolygonShape2D,
)
from scan2plan.diff_svg_export import (
    DIFF_OPENING_LABELS_PL,
    DIFF_VIEW_LABELS_PL,
    validate_diff_matches_apartments,
)
from scan2plan.documentation import STATE_LABELS_PL, sanitize_xml_text
from scan2plan.dxf_export import DRAFT_NOTICE
from scan2plan.geometry import meters_to_millimeters
from scan2plan.models import Apartment, Point2D

REQUIRED_DIFF_DXF_LAYERS: tuple[str, ...] = (
    "A-EXIST-WALL",
    "A-EXIST-OPENING",
    "A-DEMO-WALL",
    "A-DEMO-OPENING",
    "A-DEMO-HATCH",
    "A-NEW-WALL",
    "A-NEW-OPENING",
    "A-NEW-HATCH",
    "A-DIFF-TEXT",
    "A-DIFF-LEGEND",
)

_DIFF_LAYER_SPECS: dict[str, tuple[int, str]] = {
    "A-EXIST-WALL": (8, "Continuous"),
    "A-EXIST-OPENING": (8, "Continuous"),
    "A-DEMO-WALL": (1, "DASHED"),
    "A-DEMO-OPENING": (1, "DASHED"),
    "A-DEMO-HATCH": (1, "Continuous"),
    "A-NEW-WALL": (3, "Continuous"),
    "A-NEW-OPENING": (3, "Continuous"),
    "A-NEW-HATCH": (3, "Continuous"),
    "A-DIFF-TEXT": (7, "Continuous"),
    "A-DIFF-LEGEND": (7, "Continuous"),
}


class DiffDxfVerificationError(RuntimeError):
    """Raised when a generated differential DXF fails post-export audit checks."""

    def __init__(self, result: DiffDxfVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik DXF różnicowy nie przeszedł kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DiffDxfVerificationResult:
    """Result of reopening and auditing a generated differential DXF file."""

    path: Path
    view_mode: DiffViewMode
    units_code: int
    units_valid: bool
    missing_layers: tuple[str, ...]
    wall_entity_count: int
    opening_entity_count: int
    hatch_count: int
    has_draft_notice: bool
    audit_error_count: int
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _dxf_text_safe(value: str) -> str:
    return sanitize_xml_text(value).replace("\r", " ").replace("\n", " ").strip()


def _pts_mm(pts: tuple[Point2D, ...]) -> list[tuple[float, float]]:
    return [(meters_to_millimeters(p.x), meters_to_millimeters(p.y)) for p in pts]


def _add_polygon_and_hatch(
    msp: ezdxf.layouts.Modelspace,
    shape: PolygonShape2D,
    *,
    outline_layer: str,
    hatch_layer: str | None = None,
    pattern_name: str | None = None,
    pattern_scale: float = 20.0,
) -> None:
    ext_mm = _pts_mm(shape.exterior)
    msp.add_lwpolyline(ext_mm, close=True, dxfattribs={"layer": outline_layer})
    for hole in shape.holes:
        msp.add_lwpolyline(_pts_mm(hole), close=True, dxfattribs={"layer": outline_layer})

    if hatch_layer and pattern_name:
        hatch = msp.add_hatch(dxfattribs={"layer": hatch_layer})
        hatch.set_pattern_fill(pattern_name, scale=pattern_scale)
        hatch.paths.add_polyline_path(ext_mm, is_closed=True, flags=ezdxf.const.BOUNDARY_PATH_EXTERNAL)
        for hole in shape.holes:
            hatch.paths.add_polyline_path(
                _pts_mm(hole), is_closed=True, flags=ezdxf.const.BOUNDARY_PATH_DEFAULT
            )


def _compute_text_anchor_mm(diff: ApartmentDiff) -> tuple[float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for wd in diff.walls:
        for pt in (
            wd.baseline_axis_start_m,
            wd.baseline_axis_end_m,
            wd.target_axis_start_m,
            wd.target_axis_end_m,
        ):
            if pt is not None:
                xs.append(meters_to_millimeters(pt.x))
                ys.append(meters_to_millimeters(pt.y))
        for shape in (
            *wd.geometry_diff.retained_polygons_m,
            *wd.geometry_diff.demolished_polygons_m,
            *wd.geometry_diff.added_polygons_m,
        ):
            for pt in shape.exterior:
                xs.append(meters_to_millimeters(pt.x))
                ys.append(meters_to_millimeters(pt.y))
    for rd in diff.rooms:
        for shape in (rd.baseline_polygon_m, rd.target_polygon_m):
            if shape is not None:
                for pt in shape.exterior:
                    xs.append(meters_to_millimeters(pt.x))
                    ys.append(meters_to_millimeters(pt.y))
    if not xs or not ys:
        return 0.0, 0.0, 0.0
    return min(xs), max(ys), min(ys)


def verify_diff_dxf(
    path: Path,
    diff: ApartmentDiff,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
) -> DiffDxfVerificationResult:
    """Reopen and audit a differential DXF document."""
    reasons: list[str] = []
    doc = ezdxf.readfile(str(path))
    if doc.dxfversion != "AC1024":
        reasons.append(f"Nieprawidłowa wersja DXF ({doc.dxfversion}, oczekiwano AC1024 / R2010).")
    units_code = int(doc.header.get("$INSUNITS", 0))
    units_valid = units_code == dxf_units.MM
    if not units_valid:
        reasons.append(f"Nieprawidłowe jednostki DXF ($INSUNITS={units_code}, oczekiwano 4 = mm).")

    existing_layers = {layer.dxf.name for layer in doc.layers}
    missing_layers = tuple(lyr for lyr in REQUIRED_DIFF_DXF_LAYERS if lyr not in existing_layers)
    if missing_layers:
        reasons.append(f"Brak wymaganych warstw DXF: {', '.join(missing_layers)}.")
    for demo_layer in ("A-DEMO-WALL", "A-DEMO-OPENING"):
        if demo_layer in existing_layers and doc.layers.get(demo_layer).dxf.linetype.upper() != "DASHED":
            reasons.append(f"Warstwa '{demo_layer}' musi używać linii przerywanej DASHED.")

    msp = doc.modelspace()
    wall_count = 0
    opening_count = 0
    hatch_count = 0
    texts: list[str] = []

    for ent in msp:
        layer = ent.dxf.layer
        etype = ent.dxftype()
        if layer in ("A-EXIST-WALL", "A-DEMO-WALL", "A-NEW-WALL") and etype in ("LWPOLYLINE", "LINE"):
            wall_count += 1
        elif layer in ("A-EXIST-OPENING", "A-DEMO-OPENING", "A-NEW-OPENING") and etype == "LINE":
            opening_count += 1
        elif etype == "HATCH":
            hatch_count += 1
            expected_pat = "ANSI31" if layer == "A-DEMO-HATCH" else ("ANSI37" if layer == "A-NEW-HATCH" else None)
            if expected_pat and ent.dxf.pattern_name.upper() != expected_pat:
                reasons.append(
                    f"Nieprawidłowy wzór szrafury HATCH na warstwie '{layer}' "
                    f"({ent.dxf.pattern_name}, oczekiwano {expected_pat})."
                )
            for bpath in ent.paths:
                if hasattr(bpath, "vertices"):
                    for vx, vy, *_ in bpath.vertices:
                        if not (math.isfinite(vx) and math.isfinite(vy)):
                            reasons.append(f"Wykryto niefinityjne współrzędne HATCH na warstwie '{layer}'.")
                            break
        elif etype == "TEXT":
            texts.append(ent.dxf.text)
        elif etype == "MTEXT":
            texts.append(ent.text)

        if etype == "LINE":
            for pt in (ent.dxf.start, ent.dxf.end):
                if not (math.isfinite(pt.x) and math.isfinite(pt.y)):
                    reasons.append(f"Wykryto niefinityjne współrzędne na warstwie '{layer}'.")
                    break
        elif etype == "LWPOLYLINE":
            for x, y, *_ in ent.get_points("xy"):
                if not (math.isfinite(x) and math.isfinite(y)):
                    reasons.append(f"Wykryto niefinityjne współrzędne LWPOLYLINE na warstwie '{layer}'.")
                    break

    combined_texts = " ".join(texts)
    has_draft = DRAFT_NOTICE in combined_texts
    if not has_draft:
        reasons.append(f"Brak klauzuli '{DRAFT_NOTICE}' w tekście DXF.")
    if _dxf_text_safe(diff.baseline_project_id) not in combined_texts or _dxf_text_safe(diff.target_project_id) not in combined_texts:
        reasons.append("Brak identyfikatora projektu bazowego lub docelowego w tekście DXF.")

    auditor = doc.audit()
    audit_errors = len(auditor.errors)
    if audit_errors > 0:
        reasons.append(f"Audyt ezdxf wykrył {audit_errors} błędów strukturalnych.")

    return DiffDxfVerificationResult(
        path=path,
        view_mode=view_mode,
        units_code=units_code,
        units_valid=units_valid,
        missing_layers=missing_layers,
        wall_entity_count=wall_count,
        opening_entity_count=opening_count,
        hatch_count=hatch_count,
        has_draft_notice=has_draft,
        audit_error_count=audit_errors,
        failure_reasons=tuple(reasons),
    )


def export_diff_dxf(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    output_path: Path | str,
    *,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
) -> DiffDxfVerificationResult:
    """Export differential inventory geometry to DXF R2010 (mm) and verify atomically."""
    validate_diff_matches_apartments(diff, baseline, target)
    doc = ezdxf.new("R2010")
    doc.units = dxf_units.MM
    doc.header["$INSUNITS"] = dxf_units.MM

    if "DASHED" not in doc.linetypes:
        doc.linetypes.add("DASHED", pattern=[150.0, 100.0, -50.0])

    for layer_name in REQUIRED_DIFF_DXF_LAYERS:
        color, ltype = _DIFF_LAYER_SPECS[layer_name]
        if layer_name not in doc.layers:
            doc.layers.add(layer_name, color=color, linetype=ltype)

    msp = doc.modelspace()

    for wd in diff.walls:
        gd = wd.geometry_diff
        for shape in gd.retained_polygons_m:
            _add_polygon_and_hatch(msp, shape, outline_layer="A-EXIST-WALL")

        if view_mode in (DiffViewMode.DEMOLITION, DiffViewMode.COMBINED):
            for shape in gd.demolished_polygons_m:
                _add_polygon_and_hatch(
                    msp,
                    shape,
                    outline_layer="A-DEMO-WALL",
                    hatch_layer="A-DEMO-HATCH",
                    pattern_name="ANSI31",
                    pattern_scale=35.0,
                )

        if view_mode in (DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED):
            for shape in gd.added_polygons_m:
                _add_polygon_and_hatch(
                    msp,
                    shape,
                    outline_layer="A-NEW-WALL",
                    hatch_layer="A-NEW-HATCH",
                    pattern_name="ANSI37",
                    pattern_scale=35.0,
                )

        # Fallback for thickness_m=None walls (no polygons — draw honest axis centerline only).
        if not gd.retained_polygons_m and not gd.demolished_polygons_m and not gd.added_polygons_m:
            if (
                wd.change_kind == ChangeKind.REMOVED
                and view_mode in (DiffViewMode.DEMOLITION, DiffViewMode.COMBINED)
                and wd.baseline_axis_start_m
                and wd.baseline_axis_end_m
            ):
                msp.add_line(
                    (meters_to_millimeters(wd.baseline_axis_start_m.x), meters_to_millimeters(wd.baseline_axis_start_m.y)),
                    (meters_to_millimeters(wd.baseline_axis_end_m.x), meters_to_millimeters(wd.baseline_axis_end_m.y)),
                    dxfattribs={"layer": "A-DEMO-WALL"},
                )
            elif (
                wd.change_kind == ChangeKind.ADDED
                and view_mode in (DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED)
                and wd.target_axis_start_m
                and wd.target_axis_end_m
            ):
                msp.add_line(
                    (meters_to_millimeters(wd.target_axis_start_m.x), meters_to_millimeters(wd.target_axis_start_m.y)),
                    (meters_to_millimeters(wd.target_axis_end_m.x), meters_to_millimeters(wd.target_axis_end_m.y)),
                    dxfattribs={"layer": "A-NEW-WALL"},
                )
            elif wd.change_kind in (ChangeKind.UNCHANGED, ChangeKind.MODIFIED):
                as_pt = wd.baseline_axis_start_m if view_mode == DiffViewMode.DEMOLITION else wd.target_axis_start_m
                ae_pt = wd.baseline_axis_end_m if view_mode == DiffViewMode.DEMOLITION else wd.target_axis_end_m
                if as_pt and ae_pt:
                    msp.add_line(
                        (meters_to_millimeters(as_pt.x), meters_to_millimeters(as_pt.y)),
                        (meters_to_millimeters(ae_pt.x), meters_to_millimeters(ae_pt.y)),
                        dxfattribs={"layer": "A-EXIST-WALL"},
                    )

    # Openings
    for od in diff.openings:
        if view_mode == DiffViewMode.DEMOLITION and od.change_kind in (
            OpeningChangeKind.ADDED,
            OpeningChangeKind.PIERCED,
        ):
            continue
        if view_mode == DiffViewMode.NEW_ELEMENTS and od.change_kind in (
            OpeningChangeKind.REMOVED,
            OpeningChangeKind.BRICKED_UP,
        ):
            continue
        use_baseline = view_mode == DiffViewMode.DEMOLITION or od.target_start_m is None
        s_pt = od.baseline_start_m if use_baseline else od.target_start_m
        e_pt = od.baseline_end_m if use_baseline else od.target_end_m
        if s_pt is None or e_pt is None:
            continue
        if od.change_kind in (OpeningChangeKind.REMOVED, OpeningChangeKind.BRICKED_UP):
            layer = "A-DEMO-OPENING"
        elif od.change_kind in (OpeningChangeKind.ADDED, OpeningChangeKind.PIERCED):
            layer = "A-NEW-OPENING"
        else:
            layer = "A-EXIST-OPENING"

        line_attribs: dict[str, object] = {"layer": layer}
        if od.change_kind == OpeningChangeKind.MODIFIED:
            line_attribs["color"] = 40
            line_attribs["linetype"] = "DASHED"
        s_mm = (meters_to_millimeters(s_pt.x), meters_to_millimeters(s_pt.y))
        e_mm = (meters_to_millimeters(e_pt.x), meters_to_millimeters(e_pt.y))
        msp.add_line(s_mm, e_mm, dxfattribs=line_attribs)
        mid_mm = (0.5 * (s_mm[0] + e_mm[0]), 0.5 * (s_mm[1] + e_mm[1]))
        elem_id = od.baseline_id if use_baseline else od.target_id
        label = _dxf_text_safe(f"{elem_id or od.diff_id} [{DIFF_OPENING_LABELS_PL[od.change_kind]}]")
        msp.add_text(
            label,
            height=90.0,
            dxfattribs={"layer": "A-DIFF-TEXT", "insert": mid_mm},
        )

    # Room labels
    for rd in diff.rooms:
        if view_mode == DiffViewMode.DEMOLITION and rd.change_kind == ChangeKind.ADDED:
            continue
        if view_mode == DiffViewMode.NEW_ELEMENTS and rd.change_kind == ChangeKind.REMOVED:
            continue
        use_b = view_mode == DiffViewMode.DEMOLITION or rd.target_label_point_m is None
        lp = rd.baseline_label_point_m if use_b else rd.target_label_point_m
        rname = rd.baseline_name if use_b else rd.target_name
        if lp is not None and rname:
            msp.add_text(
                _dxf_text_safe(rname),
                height=140.0,
                dxfattribs={
                    "layer": "A-DIFF-TEXT",
                    "insert": (meters_to_millimeters(lp.x), meters_to_millimeters(lp.y)),
                },
            )

    # Title & Legend block
    min_x, max_y, min_y = _compute_text_anchor_mm(diff)
    b_state_pl = STATE_LABELS_PL.get(diff.baseline_state, diff.baseline_state.value)
    t_state_pl = STATE_LABELS_PL.get(diff.target_state, diff.target_state.value)
    msp.add_text(
        _dxf_text_safe(f"{DIFF_VIEW_LABELS_PL[view_mode]} | {DRAFT_NOTICE}"),
        height=180.0,
        dxfattribs={"layer": "A-DIFF-LEGEND", "insert": (min_x, max_y + 900.0)},
    )
    msp.add_text(
        _dxf_text_safe(
            f"Baza: {diff.baseline_project_id} ({b_state_pl}) -> Cel: {diff.target_project_id} ({t_state_pl})"
        ),
        height=120.0,
        dxfattribs={"layer": "A-DIFF-LEGEND", "insert": (min_x, max_y + 680.0)},
    )
    legend_lines = [
        "LEGENDA WARSTW: A-EXIST-* = zachowane | A-DEMO-* (ANSI31, linia przerywana) = wyburzenia/zamurowania | A-NEW-* (ANSI37) = nowe/przebicia",
        f"Ostrzeżenia konstrukcyjne: {diff.summary.structural_warning_count} (krytyczne: {diff.summary.critical_warning_count}) | Typ 'nieznany' nie oznacza ściany działowej.",
    ]
    if diff.coordinate_frame_warning:
        legend_lines.append(_dxf_text_safe(diff.coordinate_frame_warning))
    for idx, text in enumerate(legend_lines):
        msp.add_text(
            _dxf_text_safe(text),
            height=100.0,
            dxfattribs={"layer": "A-DIFF-LEGEND", "insert": (min_x, min_y - 750.0 - idx * 220.0)},
        )

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_", suffix=".dxf", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        doc.saveas(str(tmp_path))
        result = verify_diff_dxf(tmp_path, diff, view_mode)
        if not result.is_valid:
            raise DiffDxfVerificationError(result)
        os.replace(tmp_path, out)
        return DiffDxfVerificationResult(
            path=out,
            view_mode=result.view_mode,
            units_code=result.units_code,
            units_valid=result.units_valid,
            missing_layers=result.missing_layers,
            wall_entity_count=result.wall_entity_count,
            opening_entity_count=result.opening_entity_count,
            hatch_count=result.hatch_count,
            has_draft_notice=result.has_draft_notice,
            audit_error_count=result.audit_error_count,
            failure_reasons=(),
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
