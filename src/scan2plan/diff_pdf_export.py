"""Differential inventory PDF plan and multi-page report exporter + pypdf audit (v0.7 – TASK 007B).

Design guarantees:
- Reuses ``ApartmentDiff`` polygons/axes and ``_ensure_unicode_fonts()`` (Polish diacritics).
- True-scale drawings (1:20 / 1:50 / 1:100 on A4/A3) verify exact sheet fit (``PdfScaleOverflowError``)
  and draw a linear metric scale bar.
- Preview drawings (``scale=None``) carry BOTH ``DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`` and
  ``RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU``.
- Multi-page diff report displays ``brak danych`` for ``None`` (never ``0``), highlights
  ``CRITICAL``/``WARNING`` structural warnings, and contains zero fake signatures or stamps.
- Atomic write + mandatory ``verify_diff_pdf()`` post-export audit with ``pypdf``.
"""

from __future__ import annotations

import math
import os
import tempfile
import textwrap
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from scan2plan.diff_engine import (
    ApartmentDiff,
    ChangeKind,
    DiffViewMode,
    OpeningChangeKind,
    PolygonShape2D,
    StructuralWarningSeverity,
)
from scan2plan.diff_svg_export import (
    DIFF_CHANGE_LABELS_PL,
    DIFF_OPENING_LABELS_PL,
    DIFF_VIEW_LABELS_PL,
    DIFF_WARNING_SEVERITY_LABELS_PL,
    MATCH_METHOD_LABELS_PL,
    validate_diff_matches_apartments,
)
from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    GEOMETRIC_AREA_NOTE,
    MISSING_VALUE_LABEL,
    STATE_LABELS_PL,
    STRUCTURAL_TYPE_LABELS_PL,
    WALL_STRUCTURAL_DISCLAIMER,
    sanitize_xml_text,
)
from scan2plan.geometry import format_pl_number
from scan2plan.models import Apartment, Point2D
from scan2plan.pdf_export import (
    PAPER_SIZES_PT,
    PREVIEW_SCALE_NOTICE,
    SUPPORTED_PDF_SCALES,
    PdfScaleOverflowError,
    _ensure_unicode_fonts,
    _extract_pdf_line_lengths_mm,
    _normalize_whitespace,
)


class DiffPdfVerificationError(RuntimeError):
    """Raised when a generated differential PDF fails pypdf verification."""

    def __init__(self, result: DiffPdfVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik PDF różnicowy nie przeszedł weryfikacji pypdf: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DiffPdfVerificationResult:
    """Result of reopening and verifying a differential PDF document via pypdf."""

    path: Path
    page_count: int
    page_size_mm: tuple[float, float] | None
    has_draft_notice: bool
    has_preview_scale_notice: bool
    has_true_scale_notice: bool
    has_project_id: bool
    scale: int | None
    is_report: bool
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _fmt_opt(value: float | None, unit: str = "", decimals: int = 2) -> str:
    if value is None:
        return MISSING_VALUE_LABEL
    text = format_pl_number(value, decimals)
    return f"{text} {unit}".strip()


def _fmt_signed_opt(value: float | None, unit: str = "", decimals: int = 2) -> str:
    if value is None:
        return MISSING_VALUE_LABEL
    prefix = "+" if value > 1e-12 else ""
    text = f"{prefix}{format_pl_number(value, decimals)}"
    return f"{text} {unit}".strip()


def _clip_and_wrap(text: str, max_chars: int) -> str:
    clean = sanitize_xml_text(text).replace("\n", " ").strip()
    if len(clean) <= max_chars:
        return clean
    return clean[: max_chars - 1] + "…"


def _diff_bounds_m(diff: ApartmentDiff, view_mode: DiffViewMode) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for rd in diff.rooms:
        if view_mode == DiffViewMode.DEMOLITION and rd.change_kind == ChangeKind.ADDED:
            continue
        if view_mode == DiffViewMode.NEW_ELEMENTS and rd.change_kind == ChangeKind.REMOVED:
            continue
        for shape in (rd.baseline_polygon_m, rd.target_polygon_m):
            if shape is not None:
                for p in shape.exterior:
                    xs.append(p.x)
                    ys.append(p.y)
    for wd in diff.walls:
        for p in (
            wd.baseline_axis_start_m,
            wd.baseline_axis_end_m,
            wd.target_axis_start_m,
            wd.target_axis_end_m,
        ):
            if p is not None:
                xs.append(p.x)
                ys.append(p.y)
        for shape in (
            *wd.geometry_diff.retained_polygons_m,
            *wd.geometry_diff.demolished_polygons_m,
            *wd.geometry_diff.added_polygons_m,
        ):
            for p in shape.exterior:
                xs.append(p.x)
                ys.append(p.y)
    if not xs or not ys:
        return 0.0, 0.0, 1.0, 1.0
    return min(xs), min(ys), max(xs), max(ys)


def _draw_polygon_with_hatch(
    c: canvas.Canvas,
    shape: PolygonShape2D,
    to_pt: Callable[[Point2D], tuple[float, float]],
    *,
    fill_color: colors.Color,
    stroke_color: colors.Color,
    stroke_width: float = 1.0,
    dash: tuple[float, float] | None = None,
    hatch: Literal["none", "diagonal", "cross", "dashed"] = "none",
) -> None:
    def _build_path() -> object:
        p = c.beginPath()
        for ring in (shape.exterior, *shape.holes):
            if len(ring) < 3:
                continue
            sx, sy = to_pt(ring[0])
            p.moveTo(sx, sy)
            for pt in ring[1:]:
                px, py = to_pt(pt)
                p.lineTo(px, py)
            p.close()
        return p

    # Base fill (even-odd preserves holes)
    c.saveState()
    c.setFillColor(fill_color)
    c.setStrokeColor(stroke_color)
    c.setLineWidth(stroke_width)
    if dash:
        c.setDash(dash[0], dash[1])
    else:
        c.setDash()
    p = _build_path()
    c.drawPath(p, fill=1, stroke=0, fillMode=0)  # type: ignore[arg-type]

    # Clipped vector hatch lines (survives B&W print cleanly)
    if hatch != "none":
        pts = [to_pt(pt) for pt in shape.exterior]
        min_x = min(x for x, _ in pts)
        max_x = max(x for x, _ in pts)
        min_y = min(y for _, y in pts)
        max_y = max(y for _, y in pts)
        c.clipPath(p, stroke=0, fill=0)  # type: ignore[arg-type]
        c.setStrokeColor(stroke_color)
        c.setLineWidth(0.55)
        step = 5.0
        span = (max_x - min_x) + (max_y - min_y) + step
        if hatch in ("diagonal", "cross"):
            c.setDash()
            offset = -span
            while offset <= span:
                c.line(min_x + offset, min_y, min_x + offset + (max_y - min_y), max_y)
                offset += step
        if hatch == "cross":
            offset = -span
            while offset <= span:
                c.line(min_x + offset, max_y, min_x + offset + (max_y - min_y), min_y)
                offset += step
        if hatch == "dashed":
            c.setDash(3, 2)
            y = min_y
            while y <= max_y:
                c.line(min_x, y, max_x, y)
                y += step
    c.restoreState()

    # Crisp outline drawn above hatch
    c.saveState()
    c.setStrokeColor(stroke_color)
    c.setLineWidth(stroke_width)
    if dash:
        c.setDash(dash[0], dash[1])
    else:
        c.setDash()
    c.drawPath(_build_path(), fill=0, stroke=1)  # type: ignore[arg-type]
    c.restoreState()


def _draw_diff_plan_in_box(
    c: canvas.Canvas,
    diff: ApartmentDiff,
    view_mode: DiffViewMode,
    box: tuple[float, float, float, float],
    *,
    font_reg: str,
    font_bold: str,
    pt_per_meter: float | None = None,
) -> float:
    """Draw a differential plan inside ``box = (x, y, w, h)``; return actual ``pt_per_meter``."""
    bx, by, bw, bh = box
    min_x, min_y, max_x, max_y = _diff_bounds_m(diff, view_mode)
    span_x = max(max_x - min_x, 0.2)
    span_y = max(max_y - min_y, 0.2)

    if pt_per_meter is None:
        fit_x = (bw - 20.0) / span_x
        fit_y = (bh - 20.0) / span_y
        ppm = max(1.0, min(fit_x, fit_y))
    else:
        ppm = pt_per_meter

    draw_w = span_x * ppm
    draw_h = span_y * ppm
    ox = bx + 0.5 * (bw - draw_w)
    oy = by + 0.5 * (bh - draw_h)

    def to_pt(pt: Point2D) -> tuple[float, float]:
        return (ox + (pt.x - min_x) * ppm, oy + (pt.y - min_y) * ppm)

    # Rooms
    for rd in diff.rooms:
        if view_mode == DiffViewMode.DEMOLITION and rd.change_kind == ChangeKind.ADDED:
            continue
        if view_mode == DiffViewMode.NEW_ELEMENTS and rd.change_kind == ChangeKind.REMOVED:
            continue
        use_b = view_mode == DiffViewMode.DEMOLITION or rd.target_polygon_m is None
        shape = rd.baseline_polygon_m if use_b else rd.target_polygon_m
        if shape is None:
            continue
        if rd.change_kind == ChangeKind.REMOVED:
            fill, stroke, dash = colors.HexColor("#fef2f2"), colors.HexColor("#b91c1c"), (4.0, 2.0)
        elif rd.change_kind == ChangeKind.ADDED:
            fill, stroke, dash = colors.HexColor("#f0fdf4"), colors.HexColor("#15803d"), None
        elif rd.change_kind == ChangeKind.MODIFIED:
            fill, stroke, dash = colors.HexColor("#fffbeb"), colors.HexColor("#b45309"), (3.0, 2.0)
        else:
            fill, stroke, dash = colors.HexColor("#f8fafc"), colors.HexColor("#64748b"), None
        _draw_polygon_with_hatch(
            c, shape, to_pt, fill_color=fill, stroke_color=stroke, stroke_width=0.7, dash=dash
        )
        lp = rd.baseline_label_point_m if use_b else rd.target_label_point_m
        name = rd.baseline_name if use_b else rd.target_name
        if lp is not None and name:
            px, py = to_pt(lp)
            c.saveState()
            c.setFont(font_bold, 6.8)
            c.setFillColor(colors.HexColor("#0f172a"))
            c.drawCentredString(px, py, _clip_and_wrap(name, 26))
            c.restoreState()

    # Walls
    for wd in diff.walls:
        gd = wd.geometry_diff
        mod_meta = wd.change_kind == ChangeKind.MODIFIED and not gd.demolished_polygons_m and not gd.added_polygons_m
        for shape in gd.retained_polygons_m:
            _draw_polygon_with_hatch(
                c,
                shape,
                to_pt,
                fill_color=colors.HexColor("#fef3c7" if mod_meta else "#cbd5e1"),
                stroke_color=colors.HexColor("#b45309" if mod_meta else "#475569"),
                stroke_width=1.0,
                dash=(3.0, 2.0) if mod_meta else None,
                hatch="dashed" if mod_meta else "none",
            )
        if view_mode in (DiffViewMode.DEMOLITION, DiffViewMode.COMBINED):
            for shape in gd.demolished_polygons_m:
                _draw_polygon_with_hatch(
                    c,
                    shape,
                    to_pt,
                    fill_color=colors.HexColor("#fee2e2"),
                    stroke_color=colors.HexColor("#b91c1c"),
                    stroke_width=1.1,
                    dash=(4.0, 2.0),
                    hatch="diagonal",
                )
        if view_mode in (DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED):
            for shape in gd.added_polygons_m:
                _draw_polygon_with_hatch(
                    c,
                    shape,
                    to_pt,
                    fill_color=colors.HexColor("#dcfce7"),
                    stroke_color=colors.HexColor("#15803d"),
                    stroke_width=1.1,
                    hatch="cross",
                )
        # Fallback for thickness=None walls (no fake polygon)
        if not gd.retained_polygons_m and not gd.demolished_polygons_m and not gd.added_polygons_m:
            use_b = view_mode == DiffViewMode.DEMOLITION or wd.target_axis_start_m is None
            p1 = wd.baseline_axis_start_m if use_b else wd.target_axis_start_m
            p2 = wd.baseline_axis_end_m if use_b else wd.target_axis_end_m
            if p1 is not None and p2 is not None:
                c.saveState()
                if wd.change_kind == ChangeKind.REMOVED and view_mode in (DiffViewMode.DEMOLITION, DiffViewMode.COMBINED):
                    c.setStrokeColor(colors.HexColor("#b91c1c"))
                    c.setDash(4.0, 2.0)
                elif wd.change_kind == ChangeKind.ADDED and view_mode in (DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED):
                    c.setStrokeColor(colors.HexColor("#15803d"))
                    c.setDash()
                else:
                    c.setStrokeColor(colors.HexColor("#475569"))
                    c.setDash()
                c.setLineWidth(1.5)
                ax, ay = to_pt(p1)
                bx2, by2 = to_pt(p2)
                c.line(ax, ay, bx2, by2)
                c.restoreState()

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
        use_b = view_mode == DiffViewMode.DEMOLITION or od.target_start_m is None
        s_pt = od.baseline_start_m if use_b else od.target_start_m
        e_pt = od.baseline_end_m if use_b else od.target_end_m
        if s_pt is None or e_pt is None:
            continue
        c.saveState()
        if od.change_kind in (OpeningChangeKind.REMOVED, OpeningChangeKind.BRICKED_UP):
            c.setStrokeColor(colors.HexColor("#991b1b"))
            c.setDash(2.5, 1.5)
        elif od.change_kind in (OpeningChangeKind.ADDED, OpeningChangeKind.PIERCED):
            c.setStrokeColor(colors.HexColor("#15803d"))
            c.setDash()
        elif od.change_kind == OpeningChangeKind.MODIFIED:
            c.setStrokeColor(colors.HexColor("#b45309"))
            c.setDash(2.5, 1.5)
        else:
            c.setStrokeColor(colors.HexColor("#475569"))
            c.setDash()
        c.setLineWidth(2.6)
        x1, y1 = to_pt(s_pt)
        x2, y2 = to_pt(e_pt)
        c.line(x1, y1, x2, y2)
        c.restoreState()

    # Scale bar reserved below plan_box (never overlaps true-scale walls)
    if pt_per_meter is not None:
        bar_m = 1.0 if (1.0 * ppm <= 140.0) else 0.5
        bar_pt = bar_m * ppm
        sb_x = bx
        sb_y = by - 5.5
        c.saveState()
        c.setStrokeColor(colors.black)
        c.setLineWidth(1.0)
        c.line(sb_x, sb_y, sb_x + bar_pt, sb_y)
        c.line(sb_x, sb_y - 3.0, sb_x, sb_y + 3.0)
        c.line(sb_x + bar_pt, sb_y - 3.0, sb_x + bar_pt, sb_y + 3.0)
        c.setFont(font_reg, 7.0)
        c.setFillColor(colors.black)
        c.drawString(sb_x + bar_pt + 4.0, sb_y - 2.5, f"{format_pl_number(bar_m, 1)} m")
        c.restoreState()

    return ppm


def _draw_legend_strip(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    *,
    font_reg: str,
    font_bold: str,
) -> None:
    items = [
        ("Zachowane", "#cbd5e1", "#475569", None, "none"),
        ("Wyburzenia / zamurowania", "#fee2e2", "#b91c1c", (4.0, 2.0), "diagonal"),
        ("Nowe / przebicia", "#dcfce7", "#15803d", None, "cross"),
        ("Zmodyfikowane", "#fef3c7", "#b45309", (3.0, 2.0), "dashed"),
    ]
    c.saveState()
    c.setFont(font_bold, 7.5)
    c.setFillColor(colors.HexColor("#0f172a"))
    c.drawString(x, y + 11.0, "Legenda (kolor + wzór/szrafura — czytelne w druku czarno-białym):")
    step = width / len(items)
    cur_x = x
    for label, fill_hex, stroke_hex, dash, hatch in items:
        rect_shape = PolygonShape2D(
            exterior=(
                Point2D(x=cur_x, y=y - 4.0),
                Point2D(x=cur_x + 18.0, y=y - 4.0),
                Point2D(x=cur_x + 18.0, y=y + 5.0),
                Point2D(x=cur_x, y=y + 5.0),
            )
        )
        _draw_polygon_with_hatch(
            c,
            rect_shape,
            lambda pt: (pt.x, pt.y),
            fill_color=colors.HexColor(fill_hex),
            stroke_color=colors.HexColor(stroke_hex),
            stroke_width=0.9,
            dash=dash,
            hatch=hatch,  # type: ignore[arg-type]
        )
        c.setFont(font_reg, 7.2)
        c.setFillColor(colors.HexColor("#1e293b"))
        c.drawString(cur_x + 22.0, y - 2.0, label)
        cur_x += step
    c.restoreState()


def verify_diff_pdf(
    path: Path,
    diff: ApartmentDiff,
    *,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
    expected_scale: int | None = None,
    expected_paper: str | None = None,
    expected_orientation: Literal["landscape", "portrait"] | None = None,
    is_report: bool = False,
) -> DiffPdfVerificationResult:
    """Reopen and audit a differential PDF drawing or report using pypdf."""
    reasons: list[str] = []
    reader = PdfReader(str(path))
    page_count = len(reader.pages)
    if page_count < 1:
        reasons.append("PDF nie zawiera żadnej strony.")
        return DiffPdfVerificationResult(
            path=path,
            page_count=0,
            page_size_mm=None,
            has_draft_notice=False,
            has_preview_scale_notice=False,
            has_true_scale_notice=False,
            has_project_id=False,
            scale=expected_scale,
            is_report=is_report,
            failure_reasons=tuple(reasons),
        )

    box = reader.pages[0].mediabox
    page_size_mm = (float(box.width) * 25.4 / 72.0, float(box.height) * 25.4 / 72.0)
    if expected_paper is not None and expected_paper in PAPER_SIZES_PT:
        bw, bh = PAPER_SIZES_PT[expected_paper]
        if expected_orientation == "landscape":
            bw, bh = landscape((bw, bh))
        exp_w_mm = bw * 25.4 / 72.0
        exp_h_mm = bh * 25.4 / 72.0
        if abs(page_size_mm[0] - exp_w_mm) > 2.0 or abs(page_size_mm[1] - exp_h_mm) > 2.0:
            reasons.append(
                f"Nieprawidłowy rozmiar strony PDF ({page_size_mm[0]:.1f}×{page_size_mm[1]:.1f} mm "
                f"vs {exp_w_mm:.1f}×{exp_h_mm:.1f} mm)."
            )

    page_texts = [_normalize_whitespace(p.extract_text() or "") for p in reader.pages]
    norm_text = " ".join(page_texts)

    has_draft = all(DRAFT_DOCUMENT_NOTICE in pt for pt in page_texts)
    if not has_draft:
        reasons.append(f"Brak wymaganej klauzuli '{DRAFT_DOCUMENT_NOTICE}' na każdej stronie PDF.")

    b_pid = sanitize_xml_text(diff.baseline_project_id)
    t_pid = sanitize_xml_text(diff.target_project_id)
    has_project_id = (b_pid in norm_text) and (t_pid in norm_text)
    if not has_project_id:
        reasons.append("Brak identyfikatora projektu bazowego lub docelowego w treści PDF.")

    has_preview_notice = PREVIEW_SCALE_NOTICE in norm_text
    has_true_scale_notice = False
    if expected_scale is not None:
        has_true_scale_notice = f"Skala rzeczywista 1:{expected_scale}" in norm_text
        if not has_true_scale_notice:
            reasons.append(f"Brak jawnego oznaczenia 'Skala rzeczywista 1:{expected_scale}' w PDF.")
        if not is_report:
            contents = reader.pages[0].get_contents()
            if contents is None:
                reasons.append(
                    f"Brak strumienia wektorowego na stronie 1 PDF dla skali 1:{expected_scale}."
                )
            else:
                stream_str = contents.get_data().decode("latin-1", errors="ignore")
                drawn_mm = _extract_pdf_line_lengths_mm(stream_str)
                expected_edges_mm: list[float] = []
                for rd in diff.rooms:
                    if view_mode == DiffViewMode.DEMOLITION and rd.change_kind == ChangeKind.ADDED:
                        continue
                    if view_mode == DiffViewMode.NEW_ELEMENTS and rd.change_kind == ChangeKind.REMOVED:
                        continue
                    use_b = view_mode == DiffViewMode.DEMOLITION or rd.target_polygon_m is None
                    shape = rd.baseline_polygon_m if use_b else rd.target_polygon_m
                    if shape is None or len(shape.exterior) < 2:
                        continue
                    pts = shape.exterior
                    for i in range(len(pts)):
                        a = pts[i]
                        b = pts[(i + 1) % len(pts)]
                        seg_m = math.hypot(b.x - a.x, b.y - a.y)
                        if seg_m > 1e-6:
                            expected_edges_mm.append(seg_m * (1000.0 / expected_scale))
                if expected_edges_mm:
                    remaining = list(drawn_mm)
                    all_matched = bool(remaining)
                    for exp in expected_edges_mm:
                        hit_idx = next(
                            (i for i, actual in enumerate(remaining) if abs(actual - exp) < 0.08),
                            None,
                        )
                        if hit_idx is None:
                            all_matched = False
                            break
                        remaining.pop(hit_idx)
                    if not all_matched:
                        reasons.append(
                            f"Wektorowe długości odcinków w PDF różnicowym nie odpowiadają skali 1:{expected_scale}."
                        )
    elif not is_report and not has_preview_notice:
        reasons.append(f"Brak klauzuli '{PREVIEW_SCALE_NOTICE}' na rzucie poglądowym.")

    return DiffPdfVerificationResult(
        path=path,
        page_count=page_count,
        page_size_mm=page_size_mm,
        has_draft_notice=has_draft,
        has_preview_scale_notice=has_preview_notice,
        has_true_scale_notice=has_true_scale_notice,
        has_project_id=has_project_id,
        scale=expected_scale,
        is_report=is_report,
        failure_reasons=tuple(reasons),
    )


def export_diff_pdf(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    output_path: Path | str,
    *,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
    scale: int | None = None,
    paper: str = "A4",
    orientation: Literal["landscape", "portrait"] = "landscape",
) -> DiffPdfVerificationResult:
    """Export a vector differential floor plan PDF (preview or true scale 1:20/1:50/1:100)."""
    validate_diff_matches_apartments(diff, baseline, target)
    if paper not in PAPER_SIZES_PT:
        raise ValueError(f"Nieobsługiwany format arkusza: '{paper}'. Dozwolone: {', '.join(PAPER_SIZES_PT)}.")
    if orientation not in ("landscape", "portrait"):
        raise ValueError(f"Nieobsługiwana orientacja arkusza: '{orientation}'. Dozwolone: landscape, portrait.")
    if scale is not None and scale not in SUPPORTED_PDF_SCALES:
        raise ValueError(
            f"Nieobsługiwana skala: 1:{scale}. Dozwolone: {', '.join(f'1:{s}' for s in SUPPORTED_PDF_SCALES)}."
        )

    font_reg, font_bold = _ensure_unicode_fonts()
    base_size = PAPER_SIZES_PT[paper]
    page_w, page_h = landscape(base_size) if orientation == "landscape" else base_size
    margin = 14.0 * mm
    header_h = 26.0 * mm if diff.coordinate_frame_warning else 22.0 * mm
    footer_h = 30.0 * mm if scale is not None else 24.0 * mm
    plan_box = (margin, margin + footer_h, page_w - 2.0 * margin, page_h - 2.0 * margin - header_h - footer_h)

    pt_per_meter: float | None = None
    if scale is not None:
        pt_per_meter = (1000.0 / float(scale)) * mm
        min_x, min_y, max_x, max_y = _diff_bounds_m(diff, view_mode)
        req_w = (max_x - min_x) * pt_per_meter
        req_h = (max_y - min_y) * pt_per_meter
        if req_w > plan_box[2] - 8.0 or req_h > plan_box[3] - 8.0:
            raise PdfScaleOverflowError(
                f"Rzut różnicowy w skali 1:{scale} ({req_w / mm:.0f}×{req_h / mm:.0f} mm) "
                f"nie mieści się na arkuszu {paper} ({plan_box[2] / mm:.0f}×{plan_box[3] / mm:.0f} mm). "
                "Wybierz większy arkusz (A3) lub mniejszą skalę (np. 1:100)."
            )

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_", suffix=".pdf", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        c = canvas.Canvas(str(tmp_path), pagesize=(page_w, page_h))
        c.setTitle(sanitize_xml_text(f"{DIFF_VIEW_LABELS_PL[view_mode]} - {diff.baseline_project_id}"))

        c.setFont(font_bold, 12.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(margin, page_h - margin - 4.0 * mm, f"{DIFF_VIEW_LABELS_PL[view_mode]} — {DRAFT_DOCUMENT_NOTICE}")

        b_state_pl = STATE_LABELS_PL.get(diff.baseline_state, diff.baseline_state.value)
        t_state_pl = STATE_LABELS_PL.get(diff.target_state, diff.target_state.value)
        scale_label = f"Skala rzeczywista 1:{scale}" if scale is not None else PREVIEW_SCALE_NOTICE
        c.setFont(font_reg, 8.2)
        c.setFillColor(colors.HexColor("#334155"))
        c.drawString(
            margin,
            page_h - margin - 10.0 * mm,
            _clip_and_wrap(
                f"Baza: {diff.baseline_project_id} ({b_state_pl}) → Cel: {diff.target_project_id} ({t_state_pl}) | {scale_label}",
                135,
            ),
        )
        c.drawString(
            margin,
            page_h - margin - 15.0 * mm,
            f"Dopasowanie: {diff.options.mode.value} | Ostrzeżenia konstrukcyjne: "
            f"{diff.summary.structural_warning_count} (krytyczne: {diff.summary.critical_warning_count})",
        )
        if diff.coordinate_frame_warning:
            c.setFont(font_bold, 7.6)
            c.setFillColor(colors.HexColor("#b91c1c"))
            c.drawString(margin, page_h - margin - 20.0 * mm, _clip_and_wrap(diff.coordinate_frame_warning, 145))

        c.setStrokeColor(colors.HexColor("#cbd5e1"))
        c.setLineWidth(0.7)
        c.rect(plan_box[0], plan_box[1], plan_box[2], plan_box[3], stroke=1, fill=0)

        _draw_diff_plan_in_box(
            c, diff, view_mode, plan_box, font_reg=font_reg, font_bold=font_bold, pt_per_meter=pt_per_meter
        )

        _draw_legend_strip(c, margin, margin + 10.0 * mm, page_w - 2.0 * margin, font_reg=font_reg, font_bold=font_bold)
        c.setFont(font_reg, 6.8)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawString(
            margin,
            margin + 1.0 * mm,
            f"{DRAFT_DOCUMENT_NOTICE} | {WALL_STRUCTURAL_DISCLAIMER}",
        )
        c.save()

        result = verify_diff_pdf(
            tmp_path,
            diff,
            view_mode=view_mode,
            expected_scale=scale,
            expected_paper=paper,
            expected_orientation=orientation,
            is_report=False,
        )
        if not result.is_valid:
            raise DiffPdfVerificationError(result)
        os.replace(tmp_path, out)
        return DiffPdfVerificationResult(
            path=out,
            page_count=result.page_count,
            page_size_mm=result.page_size_mm,
            has_draft_notice=result.has_draft_notice,
            has_preview_scale_notice=result.has_preview_scale_notice,
            has_true_scale_notice=result.has_true_scale_notice,
            has_project_id=result.has_project_id,
            scale=result.scale,
            is_report=False,
            failure_reasons=(),
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def export_diff_report_pdf(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    output_path: Path | str,
    *,
    paper: str = "A4",
) -> DiffPdfVerificationResult:
    """Export a paginated multi-page differential inventory report PDF and verify with pypdf."""
    validate_diff_matches_apartments(diff, baseline, target)
    if paper not in PAPER_SIZES_PT:
        raise ValueError(f"Nieobsługiwany format arkusza: '{paper}'.")

    font_reg, font_bold = _ensure_unicode_fonts()
    page_w, page_h = PAPER_SIZES_PT[paper]
    margin = 16.0 * mm
    content_w = page_w - 2.0 * margin
    y = page_h - margin

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_rep_", suffix=".pdf", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        c = canvas.Canvas(str(tmp_path), pagesize=(page_w, page_h))
        c.setTitle(sanitize_xml_text(f"Raport różnic - {diff.baseline_project_id}"))

        def _draw_footer(page_num: int) -> None:
            c.setFont(font_reg, 7.0)
            c.setFillColor(colors.HexColor("#475569"))
            c.drawString(margin, 9.0 * mm, f"{DRAFT_DOCUMENT_NOTICE} | Strona {page_num}")

        page_num = 1

        def _new_page() -> float:
            nonlocal page_num
            _draw_footer(page_num)
            c.showPage()
            page_num += 1
            c.setFont(font_bold, 9.0)
            c.setFillColor(colors.HexColor("#0f172a"))
            c.drawString(margin, page_h - margin, f"RAPORT RÓŻNIC — {DRAFT_DOCUMENT_NOTICE}")
            return page_h - margin - 8.0 * mm

        def _ensure_space(cur_y: float, needed: float) -> float:
            if cur_y - needed < 18.0 * mm:
                return _new_page()
            return cur_y

        def _draw_wrapped(cur_y: float, text: str, width_chars: int, line_h: float) -> float:
            for part in textwrap.wrap(sanitize_xml_text(text).replace("\n", " "), width=width_chars) or [""]:
                cur_y = _ensure_space(cur_y, line_h)
                c.drawString(margin, cur_y, part)
                cur_y -= line_h
            return cur_y

        c.setFont(font_bold, 14.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(margin, y - 4.0 * mm, "RAPORT RÓŻNIC INWENTARYZACYJNYCH")
        y -= 10.0 * mm
        c.setFont(font_bold, 9.5)
        c.setFillColor(colors.HexColor("#b91c1c"))
        c.drawString(margin, y, DRAFT_DOCUMENT_NOTICE)
        y -= 7.0 * mm

        b_state_pl = STATE_LABELS_PL.get(diff.baseline_state, diff.baseline_state.value)
        t_state_pl = STATE_LABELS_PL.get(diff.target_state, diff.target_state.value)
        c.setFont(font_reg, 8.5)
        c.setFillColor(colors.HexColor("#334155"))
        y = _draw_wrapped(
            y, f"Stan bazowy: {diff.baseline_project_id} ({b_state_pl}) — {diff.baseline_name}", 96, 4.8 * mm
        )
        y = _draw_wrapped(
            y, f"Stan docelowy: {diff.target_project_id} ({t_state_pl}) — {diff.target_name}", 96, 4.8 * mm
        )
        c.drawString(
            margin,
            y,
            f"Tryb parowania: {diff.options.mode.value} | Tolerancja: {format_pl_number(diff.options.tolerance_m, 3)} m | "
            f"Sparowano geometrycznie: {diff.summary.geometry_matched_count}",
        )
        y -= 5.5 * mm

        if diff.coordinate_frame_warning:
            c.setFont(font_bold, 7.8)
            c.setFillColor(colors.HexColor("#b91c1c"))
            y = _draw_wrapped(y, diff.coordinate_frame_warning, 102, 4.2 * mm)
            y -= 1.5 * mm

        # Summary metrics table
        s = diff.summary
        summary_rows = [
            ("Powierzchnia geometryczna podłogi [m²]", _fmt_opt(s.total_floor_area_m2.baseline, "m²"), _fmt_opt(s.total_floor_area_m2.target, "m²"), _fmt_signed_opt(s.total_floor_area_m2.delta, "m²")),
            ("Kubatura pomieszczeń [m³]", _fmt_opt(s.total_volume_m3.baseline, "m³"), _fmt_opt(s.total_volume_m3.target, "m³"), _fmt_signed_opt(s.total_volume_m3.delta, "m³")),
            ("Powierzchnia ścian brutto [m²]", _fmt_opt(s.total_gross_wall_surface_m2.baseline, "m²"), _fmt_opt(s.total_gross_wall_surface_m2.target, "m²"), _fmt_signed_opt(s.total_gross_wall_surface_m2.delta, "m²")),
            ("Powierzchnia otworów [m²]", _fmt_opt(s.total_openings_area_m2.baseline, "m²"), _fmt_opt(s.total_openings_area_m2.target, "m²"), _fmt_signed_opt(s.total_openings_area_m2.delta, "m²")),
            ("Powierzchnia ścian netto [m²]", _fmt_opt(s.total_net_wall_surface_m2.baseline, "m²"), _fmt_opt(s.total_net_wall_surface_m2.target, "m²"), _fmt_signed_opt(s.total_net_wall_surface_m2.delta, "m²")),
            ("Wyburzone ściany (pow. / dł.)", "—", "—", f"{_fmt_opt(s.total_demolished_wall_area_m2, 'm²')} / {_fmt_opt(s.total_demolished_wall_length_m, 'm')}"),
            ("Nowe ściany (pow. / dł.)", "—", "—", f"{_fmt_opt(s.total_added_wall_area_m2, 'm²')} / {_fmt_opt(s.total_added_wall_length_m, 'm')}"),
        ]
        col_x = [margin, margin + 76 * mm, margin + 108 * mm, margin + 140 * mm]
        c.setFont(font_bold, 8.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(col_x[0], y, "Metryka")
        c.drawString(col_x[1], y, "Baza")
        c.drawString(col_x[2], y, "Cel")
        c.drawString(col_x[3], y, "Różnica")
        y -= 1.8 * mm
        c.setStrokeColor(colors.HexColor("#94a3b8"))
        c.line(margin, y, margin + content_w, y)
        y -= 4.2 * mm
        c.setFont(font_reg, 7.6)
        for label, vb, vt, vd in summary_rows:
            c.drawString(col_x[0], y, label)
            c.drawString(col_x[1], y, vb)
            c.drawString(col_x[2], y, vt)
            c.drawString(col_x[3], y, vd)
            y -= 4.5 * mm

        c.setFont(font_reg, 6.8)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawString(margin, y, _clip_and_wrap(GEOMETRIC_AREA_NOTE, 120))
        y -= 7.0 * mm

        # Mini combined preview map
        map_h = 68.0 * mm
        y = _ensure_space(y, map_h + 16.0 * mm)
        c.setStrokeColor(colors.HexColor("#cbd5e1"))
        c.rect(margin, y - map_h, content_w, map_h, stroke=1, fill=0)
        _draw_diff_plan_in_box(
            c, diff, DiffViewMode.COMBINED, (margin + 2 * mm, y - map_h + 2 * mm, content_w - 4 * mm, map_h - 4 * mm),
            font_reg=font_reg, font_bold=font_bold, pt_per_meter=None,
        )
        y -= map_h + 9.0 * mm
        _draw_legend_strip(c, margin, y, content_w, font_reg=font_reg, font_bold=font_bold)
        y -= 8.0 * mm
        c.setFont(font_reg, 6.8)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawString(margin, y, PREVIEW_SCALE_NOTICE)
        y -= 8.0 * mm

        # Structural warnings (wrapped cleanly — never truncated!)
        y = _ensure_space(y, 16.0 * mm)
        c.setFont(font_bold, 10.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(margin, y, f"Ostrzeżenia konstrukcyjne ({len(diff.structural_warnings)})")
        y -= 5.0 * mm
        c.setFont(font_reg, 7.0)
        c.setFillColor(colors.HexColor("#475569"))
        y = _draw_wrapped(y, WALL_STRUCTURAL_DISCLAIMER, 114, 4.0 * mm)
        y -= 1.0 * mm
        if not diff.structural_warnings:
            c.drawString(margin, y, "Brak ostrzeżeń konstrukcyjnych dla tego porównania.")
            y -= 5.0 * mm
        else:
            for warn in diff.structural_warnings:
                sev_pl = DIFF_WARNING_SEVERITY_LABELS_PL[warn.severity]
                c.setFont(font_bold, 7.2)
                c.setFillColor(
                    colors.HexColor("#b91c1c")
                    if warn.severity == StructuralWarningSeverity.CRITICAL
                    else colors.HexColor("#b45309")
                )
                y = _draw_wrapped(y, f"[{sev_pl} | {warn.code}] {warn.message_pl}", 108, 4.2 * mm)

        # Rooms table
        y -= 4.0 * mm
        y = _ensure_space(y, 14.0 * mm)
        c.setFont(font_bold, 10.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(margin, y, f"Pomieszczenia ({len(diff.rooms)})")
        y -= 5.0 * mm
        c.setFont(font_reg, 7.2)
        for rd in diff.rooms:
            if rd.baseline_name and rd.target_name and rd.baseline_name != rd.target_name:
                rlabel = f"{rd.baseline_name} → {rd.target_name}"
            else:
                rlabel = rd.target_name or rd.baseline_name or rd.diff_id
            line = (
                f"{rlabel} | {DIFF_CHANGE_LABELS_PL[rd.change_kind]} "
                f"({MATCH_METHOD_LABELS_PL[rd.matched_by]}) | "
                f"Pow.: {_fmt_opt(rd.area_m2.baseline)} → {_fmt_opt(rd.area_m2.target)} "
                f"({_fmt_signed_opt(rd.area_m2.delta, 'm²')}) | "
                f"Wys.: {_fmt_opt(rd.height_m.baseline)} → {_fmt_opt(rd.height_m.target)}"
            )
            y = _draw_wrapped(y, line, 114, 4.2 * mm)

        # Walls table (explicit baseline -> target structural type, measured_gap_m, and warning codes)
        y -= 4.0 * mm
        y = _ensure_space(y, 14.0 * mm)
        c.setFont(font_bold, 10.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(margin, y, f"Ściany ({len(diff.walls)})")
        y -= 5.0 * mm
        c.setFont(font_reg, 6.9)
        for wd in diff.walls:
            wid = wd.target_id or wd.baseline_id or wd.diff_id
            if (
                wd.baseline_structural_type
                and wd.target_structural_type
                and wd.baseline_structural_type != wd.target_structural_type
            ):
                stype_pl = (
                    f"{STRUCTURAL_TYPE_LABELS_PL[wd.baseline_structural_type]}"
                    f"→{STRUCTURAL_TYPE_LABELS_PL[wd.target_structural_type]}"
                )
            else:
                st = wd.target_structural_type or wd.baseline_structural_type
                stype_pl = STRUCTURAL_TYPE_LABELS_PL[st] if st else MISSING_VALUE_LABEL
            warn_txt = f" | Ostrz.: {','.join(wd.structural_warning_codes)}" if wd.structural_warning_codes else ""
            line = (
                f"{wid} | {DIFF_CHANGE_LABELS_PL[wd.change_kind]} ({MATCH_METHOD_LABELS_PL[wd.matched_by]}) | "
                f"{stype_pl} | Grub. dekl.: {_fmt_opt(wd.thickness_m.baseline)}→{_fmt_opt(wd.thickness_m.target)} m "
                f"(geom.: {_fmt_opt(wd.measured_gap_m.baseline)}→{_fmt_opt(wd.measured_gap_m.target)}) | "
                f"Wyb.: {_fmt_opt(wd.geometry_diff.demolished_area_m2, 'm²')} | "
                f"Nowe: {_fmt_opt(wd.geometry_diff.added_area_m2, 'm²')}{warn_txt}"
            )
            y = _draw_wrapped(y, line, 118, 4.1 * mm)

        # Openings table
        y -= 4.0 * mm
        y = _ensure_space(y, 14.0 * mm)
        c.setFont(font_bold, 10.0)
        c.setFillColor(colors.HexColor("#0f172a"))
        c.drawString(margin, y, f"Otwory ({len(diff.openings)})")
        y -= 5.0 * mm
        c.setFont(font_reg, 7.0)
        for od in diff.openings:
            oid = od.target_id or od.baseline_id or od.diff_id
            line = (
                f"{oid} | {DIFF_OPENING_LABELS_PL[od.change_kind]} ({MATCH_METHOD_LABELS_PL[od.matched_by]}) | "
                f"Szer.: {_fmt_opt(od.width_m.baseline)}→{_fmt_opt(od.width_m.target)} m | "
                f"Wys.: {_fmt_opt(od.height_m.baseline)}→{_fmt_opt(od.height_m.target)} m"
            )
            y = _draw_wrapped(y, line, 116, 4.1 * mm)

        _draw_footer(page_num)
        c.save()

        result = verify_diff_pdf(
            tmp_path, diff, expected_scale=None, expected_paper=paper, is_report=True
        )
        if not result.is_valid:
            raise DiffPdfVerificationError(result)
        os.replace(tmp_path, out)
        return DiffPdfVerificationResult(
            path=out,
            page_count=result.page_count,
            page_size_mm=result.page_size_mm,
            has_draft_notice=result.has_draft_notice,
            has_preview_scale_notice=result.has_preview_scale_notice,
            has_true_scale_notice=result.has_true_scale_notice,
            has_project_id=result.has_project_id,
            scale=None,
            is_report=True,
            failure_reasons=(),
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
