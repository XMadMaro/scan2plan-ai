"""Vector preview and true-scale (1:20 / 1:50 / 1:100) PDF export + pypdf verification."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A3, A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from scan2plan.dxf_export import ExportBlockedError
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
    resolve_door_hinge_and_latch,
)
from scan2plan.models import Apartment, OpeningType
from scan2plan.scene import door_swing_cardinal_points
from scan2plan.validation import report_with_rejected_errors, validate_apartment

DRAFT_DOCUMENT_NOTICE = "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI"
PREVIEW_SCALE_NOTICE = "RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU"

SUPPORTED_PDF_SCALES: tuple[int, ...] = (20, 50, 100)
PAPER_SIZES_PT: dict[str, tuple[float, float]] = {
    "A4": A4,
    "A3": A3,
}

FONT_REGULAR_NAME = "Scan2PlanSans"
FONT_BOLD_NAME = "Scan2PlanSansBold"

_PDF_NUM = r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_PDF_OP_RE = re.compile(
    rf"({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+cm\b"
    rf"|({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+({_PDF_NUM})\s+re\b"
    rf"|({_PDF_NUM})\s+({_PDF_NUM})\s+(m|l)\b"
    r"|\b(h|q|Q)\b"
)


def _mul_pdf_matrix(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    """Multiply PDF row-vector matrices m1 @ m2 (applying m1 first, then CTM m2)."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _apply_pdf_ctm(
    ctm: tuple[float, float, float, float, float, float],
    x: float,
    y: float,
) -> tuple[float, float]:
    a, b, c, d, e, f = ctm
    return (a * x + c * y + e, b * x + d * y + f)


def _extract_pdf_line_lengths_mm(stream_str: str) -> list[float]:
    """Walk PDF graphics state (q/Q/cm/m/l/h/re) and return drawn segment lengths in millimeters."""
    stack: list[tuple[float, float, float, float, float, float]] = [(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)]
    cur_pt: tuple[float, float] | None = None
    subpath_start: tuple[float, float] | None = None
    lengths_mm: list[float] = []
    for match in _PDF_OP_RE.finditer(stream_str):
        if match.group(1) is not None:
            new_m = tuple(float(match.group(i)) for i in range(1, 7))
            stack[-1] = _mul_pdf_matrix(new_m, stack[-1])  # type: ignore[arg-type]
        elif match.group(7) is not None:
            rx, ry, rw, rh = (float(match.group(i)) for i in range(7, 11))
            ctm = stack[-1]
            p0 = _apply_pdf_ctm(ctm, rx, ry)
            p1 = _apply_pdf_ctm(ctm, rx + rw, ry)
            p2 = _apply_pdf_ctm(ctm, rx + rw, ry + rh)
            p3 = _apply_pdf_ctm(ctm, rx, ry + rh)
            for pa, pb in ((p0, p1), (p1, p2), (p2, p3), (p3, p0)):
                lengths_mm.append(math.hypot(pb[0] - pa[0], pb[1] - pa[1]) / mm)
            cur_pt = p0
            subpath_start = p0
        elif match.group(11) is not None:
            x = float(match.group(11))
            y = float(match.group(12))
            op = match.group(13)
            pt = _apply_pdf_ctm(stack[-1], x, y)
            if op == "m":
                subpath_start = pt
            elif op == "l" and cur_pt is not None:
                lengths_mm.append(math.hypot(pt[0] - cur_pt[0], pt[1] - cur_pt[1]) / mm)
            cur_pt = pt
        elif match.group(14) == "h":
            if cur_pt is not None and subpath_start is not None:
                dist_mm = math.hypot(subpath_start[0] - cur_pt[0], subpath_start[1] - cur_pt[1]) / mm
                if dist_mm > 1e-6:
                    lengths_mm.append(dist_mm)
                cur_pt = subpath_start
        elif match.group(14) == "q":
            stack.append(stack[-1])
        elif match.group(14) == "Q" and len(stack) > 1:
            stack.pop()
    return lengths_mm


class PdfFontError(RuntimeError):
    """Raised when no Unicode TrueType font supporting Polish diacritics is found."""


class PdfScaleOverflowError(ValueError):
    """Raised when a drawing at the requested true scale does not fit on the paper sheet."""


class PdfVerificationError(RuntimeError):
    """Raised when a generated PDF fails pypdf verification."""

    def __init__(self, result: PdfVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik PDF nie przeszedł weryfikacji pypdf: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class PdfVerificationResult:
    """Result of inspecting a generated PDF file with pypdf."""

    path: Path
    page_count: int
    page_size_mm: tuple[float, float] | None
    extracted_text: str
    has_non_empty_text: bool
    has_room_name: bool
    has_project_id: bool
    has_draft_notice: bool
    has_preview_scale_notice: bool
    has_true_scale_notice: bool
    scale: int | None
    vector_scale_verified: bool | None
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _candidate_font_pairs() -> list[tuple[Path, Path | None]]:
    pairs: list[tuple[Path, Path | None]] = []

    env_regular = os.environ.get("SCAN2PLAN_PDF_FONT")
    env_bold = os.environ.get("SCAN2PLAN_PDF_FONT_BOLD")
    if env_regular:
        pairs.append((Path(env_regular), Path(env_bold) if env_bold else None))

    pairs.extend(
        [
            (
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            ),
            (
                Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
                Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
            ),
            (
                Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
                Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
            ),
            (
                Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
                Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
            ),
        ]
    )

    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    win_fonts = windir / "Fonts"
    pairs.extend(
        [
            (win_fonts / "arial.ttf", win_fonts / "arialbd.ttf"),
            (win_fonts / "segoeui.ttf", win_fonts / "segoeuib.ttf"),
            (win_fonts / "calibri.ttf", win_fonts / "calibrib.ttf"),
            (win_fonts / "DejaVuSans.ttf", win_fonts / "DejaVuSans-Bold.ttf"),
        ]
    )

    pairs.extend(
        [
            (
                Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
                Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
            ),
            (
                Path("/Library/Fonts/Arial.ttf"),
                Path("/Library/Fonts/Arial Bold.ttf"),
            ),
        ]
    )

    return pairs


def _ensure_unicode_fonts() -> tuple[str, str]:
    registered = set(pdfmetrics.getRegisteredFontNames())
    if FONT_REGULAR_NAME in registered and FONT_BOLD_NAME in registered:
        return FONT_REGULAR_NAME, FONT_BOLD_NAME

    for regular_path, bold_path in _candidate_font_pairs():
        if regular_path.is_file():
            effective_bold = bold_path if (bold_path and bold_path.is_file()) else regular_path
            if FONT_REGULAR_NAME not in registered:
                pdfmetrics.registerFont(TTFont(FONT_REGULAR_NAME, str(regular_path)))
            if FONT_BOLD_NAME not in registered:
                pdfmetrics.registerFont(TTFont(FONT_BOLD_NAME, str(effective_bold)))
            return FONT_REGULAR_NAME, FONT_BOLD_NAME

    raise PdfFontError(
        "Nie znaleziono systemowej czcionki TrueType (TTF) obsługującej polskie znaki. "
        "Zainstaluj DejaVuSans/LiberationSans/NotoSans lub ustaw zmienną SCAN2PLAN_PDF_FONT."
    )


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _compute_plan_bounds_m(apartment: Apartment) -> tuple[float, float, float, float]:
    """Compute bounds including rooms, physical walls, and outward door swings."""
    xs: list[float] = []
    ys: list[float] = []
    vertex_map = {v.id: v for v in apartment.vertices}
    for room in apartment.rooms:
        for vid in room.vertex_ids:
            v = vertex_map[vid]
            xs.append(v.x)
            ys.append(v.y)
    for wall in apartment.walls:
        wgeom = build_wall_geometry(apartment, wall)
        if wgeom.polygon_coordinates:
            for x, y in wgeom.polygon_coordinates:
                xs.append(x)
                ys.append(y)
    for op in apartment.openings:
        if op.opening_type == OpeningType.DOOR:
            ogeom = calculate_opening_geometry(apartment, op)
            hinge_info = resolve_door_hinge_and_latch(ogeom)
            if hinge_info is not None:
                hinge, latch, swing_n = hinge_info
                for px, py in door_swing_cardinal_points(hinge, latch, swing_n, ogeom.width_m):
                    xs.append(px)
                    ys.append(py)
    return min(xs), min(ys), max(xs), max(ys)


def verify_pdf(
    path: Path,
    expected_room_name: str | Sequence[str],
    expected_project_id: str,
    *,
    expected_scale: int | None = None,
    expected_paper_size: Literal["A4", "A3"] | None = None,
    apartment: Apartment | None = None,
) -> PdfVerificationResult:
    """Verify PDF readability, non-empty content, room name(s), notices, paper size, and scale vectors."""
    reader = PdfReader(str(path))
    page_count = len(reader.pages)
    extracted_parts = [page.extract_text() or "" for page in reader.pages]
    extracted_text = "\n".join(extracted_parts).strip()
    normalized = _normalize_whitespace(extracted_text)

    page_size_mm: tuple[float, float] | None = None
    if page_count >= 1:
        box = reader.pages[0].mediabox
        w_mm = float(box.width) / mm
        h_mm = float(box.height) / mm
        page_size_mm = (w_mm, h_mm)

    room_names = (
        [expected_room_name]
        if isinstance(expected_room_name, str)
        else list(expected_room_name)
    )
    has_non_empty_text = len(normalized) > 0
    has_room_name = bool(room_names) and all(
        bool(_normalize_whitespace(name)) and _normalize_whitespace(name) in normalized
        for name in room_names
    )
    norm_pid = _normalize_whitespace(expected_project_id)
    has_project_id = bool(norm_pid) and norm_pid in normalized
    has_draft_notice = _normalize_whitespace(DRAFT_DOCUMENT_NOTICE) in normalized
    has_preview_scale_notice = _normalize_whitespace(PREVIEW_SCALE_NOTICE) in normalized

    true_scale_marker = f"SKALA 1:{expected_scale}" if expected_scale is not None else ""
    has_true_scale_notice = bool(true_scale_marker and true_scale_marker in normalized)

    failure_reasons: list[str] = []
    if page_count < 1:
        failure_reasons.append("Plik PDF nie zawiera żadnej strony.")
    if not has_non_empty_text:
        failure_reasons.append("Strona PDF nie zawiera odczytywalnego tekstu.")
    if not has_room_name:
        failure_reasons.append(
            f"W tekście PDF nie znaleziono wszystkich nazw pomieszczeń: {room_names}."
        )
    if not has_project_id:
        failure_reasons.append(
            f"W tekście PDF nie znaleziono identyfikatora projektu '{expected_project_id}'."
        )
    if not has_draft_notice:
        failure_reasons.append(
            f"W tekście PDF brak wymaganego oznaczenia '{DRAFT_DOCUMENT_NOTICE}'."
        )

    if expected_scale is None:
        if not has_preview_scale_notice:
            failure_reasons.append(
                f"W tekście poglądowego PDF brak wymaganego oznaczenia '{PREVIEW_SCALE_NOTICE}'."
            )
    else:
        if not has_true_scale_notice:
            failure_reasons.append(
                f"W tekście skalowanego PDF brak wymaganego oznaczenia '{true_scale_marker}'."
            )
        if has_preview_scale_notice:
            failure_reasons.append(
                "Skalowany PDF nie powinien zawierać etykiety braku gwarantowanej skali."
            )

    if expected_paper_size is not None and page_size_mm is not None:
        ref_w, ref_h = PAPER_SIZES_PT[expected_paper_size]
        ref_pair = sorted((ref_w / mm, ref_h / mm))
        act_pair = sorted(page_size_mm)
        if abs(act_pair[0] - ref_pair[0]) > 1.0 or abs(act_pair[1] - ref_pair[1]) > 1.0:
            failure_reasons.append(
                f"Rozmiar arkusza PDF ({page_size_mm[0]:.1f}x{page_size_mm[1]:.1f} mm) "
                f"nie odpowiada formatowi {expected_paper_size}."
            )

    # Check page text bounds never spill below bottom margin (< 10 mm) in true page coordinates
    for page_idx, page in enumerate(reader.pages):
        min_text_y_mm: list[float] = []

        def _visit_text(
            text: str,
            cm: list[float],
            tm: list[float],
            _font_dict: object,
            _font_size: float,
        ) -> None:
            if not text or not text.strip():
                return
            tx, ty = float(tm[4]), float(tm[5])
            page_y = float(cm[1]) * tx + float(cm[3]) * ty + float(cm[5])
            min_text_y_mm.append(page_y / mm)

        page.extract_text(visitor_text=_visit_text)
        if min_text_y_mm:
            lowest_y = min(min_text_y_mm)
            if lowest_y < 10.0:
                failure_reasons.append(
                    f"Tekst na stronie {page_idx + 1} PDF wyszedł poniżej marginesu dolnego "
                    f"(y={lowest_y:.1f} mm)."
                )

    # Optional vector scale verification against apartment boundary segment lengths
    vector_scale_verified: bool | None = None
    if expected_scale is not None and apartment is not None and page_count >= 1:
        contents = reader.pages[0].get_contents()
        if contents is None:
            vector_scale_verified = False
            failure_reasons.append(
                f"Brak strumienia wektorowego na stronie 1 PDF dla skali 1:{expected_scale}."
            )
        else:
            stream_str = contents.get_data().decode("latin-1", errors="ignore")
            drawn_mm = _extract_pdf_line_lengths_mm(stream_str)
            vertex_map = {v.id: v for v in apartment.vertices}
            expected_seg_lens_mm = [
                calculate_distance(
                    vertex_map[seg.start_vertex_id], vertex_map[seg.end_vertex_id]
                )
                * (1000.0 / expected_scale)
                for room in apartment.rooms
                for seg in get_room_boundary_segments(apartment, room)
            ]
            # Check multiplicity (exact matched segments, not reusing a single matching edge).
            remaining = list(drawn_mm)
            all_matched = bool(expected_seg_lens_mm) and bool(remaining)
            for exp in expected_seg_lens_mm:
                hit_idx = next((i for i, actual in enumerate(remaining) if abs(actual - exp) < 0.05), None)
                if hit_idx is None:
                    all_matched = False
                    break
                remaining.pop(hit_idx)
            vector_scale_verified = all_matched
            if not vector_scale_verified:
                failure_reasons.append(
                    f"Wektorowe długości odcinków w PDF nie odpowiadają deklarowanej skali 1:{expected_scale}."
                )

    return PdfVerificationResult(
        path=path,
        page_count=page_count,
        page_size_mm=page_size_mm,
        extracted_text=extracted_text,
        has_non_empty_text=has_non_empty_text,
        has_room_name=has_room_name,
        has_project_id=has_project_id,
        has_draft_notice=has_draft_notice,
        has_preview_scale_notice=has_preview_scale_notice,
        has_true_scale_notice=has_true_scale_notice,
        scale=expected_scale,
        vector_scale_verified=vector_scale_verified,
        failure_reasons=tuple(failure_reasons),
    )


def _draw_footer_box(
    c: canvas.Canvas,
    font_regular: str,
    font_bold: str,
    page_w: float,
    margin: float,
    scale: int | None,
    paper_size: str,
) -> None:
    footer_box_bottom = margin
    footer_box_height = 14.5 * mm
    c.setStrokeColor(colors.HexColor("#991B1B"))
    c.setFillColor(colors.HexColor("#FEF2F2"))
    c.setLineWidth(0.9)
    c.rect(
        margin,
        footer_box_bottom,
        page_w - 2 * margin,
        footer_box_height,
        stroke=1,
        fill=1,
    )
    c.setFillColor(colors.HexColor("#991B1B"))
    c.setFont(font_bold, 9.5)
    c.drawCentredString(
        page_w / 2.0,
        footer_box_bottom + 8.6 * mm,
        DRAFT_DOCUMENT_NOTICE,
    )
    c.setFont(font_regular, 8.2)
    c.setFillColor(colors.HexColor("#7F1D1D"))
    second_notice = (
        f"SKALA 1:{scale} (FORMAT {paper_size} – WYDRUK 100% BEZ SKALOWANIA)"
        if scale is not None
        else PREVIEW_SCALE_NOTICE
    )
    c.drawCentredString(page_w / 2.0, footer_box_bottom + 3.4 * mm, second_notice)


def _draw_scale_bar(
    c: canvas.Canvas,
    font_regular: str,
    font_bold: str,
    x_left: float,
    y_bottom: float,
    scale_denom: int,
    max_width_pt: float,
) -> None:
    """Draw a physically accurate graphic scale bar in meters for print verification."""
    pt_per_m = (1000.0 / scale_denom) * mm
    total_m = 2
    if total_m * pt_per_m > max_width_pt:
        total_m = 1
    elif 5 * pt_per_m <= max_width_pt and scale_denom >= 100:
        total_m = 5

    bar_h = 2.8 * mm
    step_m = 1
    c.setLineWidth(0.7)
    for idx in range(total_m):
        seg_x = x_left + idx * step_m * pt_per_m
        seg_w = step_m * pt_per_m
        fill_color = colors.black if idx % 2 == 0 else colors.white
        c.setFillColor(fill_color)
        c.setStrokeColor(colors.black)
        c.rect(seg_x, y_bottom, seg_w, bar_h, stroke=1, fill=1)

    c.setFillColor(colors.black)
    c.setFont(font_regular, 7.5)
    for idx in range(total_m + 1):
        tick_x = x_left + idx * step_m * pt_per_m
        c.drawCentredString(tick_x, y_bottom - 3.3 * mm, f"{idx} m")

    c.setFont(font_bold, 8.0)
    c.drawString(x_left, y_bottom + bar_h + 1.8 * mm, f"Podziałka liniowa (1:{scale_denom})")


def export_pdf(
    apartment: Apartment,
    output_path: Path,
    *,
    scale: int | None = None,
    paper_size: Literal["A4", "A3"] = "A4",
) -> PdfVerificationResult:
    """Generate a vector preview or true-scale (1:20 / 1:50 / 1:100) PDF and verify via pypdf."""
    if paper_size not in PAPER_SIZES_PT:
        raise ValueError(
            f"Nieobsługiwany format papieru: '{paper_size}'. Dozwolone: A4, A3."
        )
    if scale is not None and scale not in SUPPORTED_PDF_SCALES:
        raise ValueError(
            f"Nieobsługiwana skala wydruku: 1:{scale}. "
            f"Dozwolone skale: {', '.join(f'1:{s}' for s in SUPPORTED_PDF_SCALES)}."
        )

    report = report_with_rejected_errors(validate_apartment(apartment))
    if not report.is_valid:
        raise ExportBlockedError(report)

    font_regular, font_bold = _ensure_unicode_fonts()

    metrics = calculate_apartment_metrics(apartment)
    vertex_map = {v.id: v for v in apartment.vertices}
    room_polygons = {r.id: build_room_polygon(r, vertex_map) for r in apartment.rooms}
    room_metrics_map = {rm.room_id: rm for rm in metrics.rooms}

    min_x, min_y, max_x, max_y = _compute_plan_bounds_m(apartment)
    span_x = max(max_x - min_x, 1e-6)
    span_y = max(max_y - min_y, 1e-6)

    margin = 12 * mm
    header_reserved = 20 * mm
    footer_reserved = 15 * mm
    is_single_room = len(apartment.rooms) == 1
    needed_multi_table_h = (18.5 + 4.8 * len(apartment.rooms)) * mm
    max_inline_multi_h = 46 * mm
    paginate_room_table = (not is_single_room) and (needed_multi_table_h > max_inline_multi_h)
    params_reserved = (
        46 * mm
        if is_single_room
        else (22 * mm if paginate_room_table else needed_multi_table_h)
    )
    base_page = PAPER_SIZES_PT[paper_size]

    def _layout_for(
        pagesize: tuple[float, float],
    ) -> tuple[float, float, float, float, bool]:
        pw, ph = pagesize
        is_landscape = pw > ph
        extra_scalebar_h = 0.0 if (scale is None or is_landscape) else 13 * mm
        bottom_res = margin + footer_reserved + params_reserved + extra_scalebar_h
        top_res = margin + header_reserved
        left = margin + 5 * mm
        right = pw - margin - 5 * mm
        bottom = bottom_res + 4 * mm
        top = ph - top_res - 5 * mm
        return left, bottom, right, top, is_landscape

    if scale is None:
        chosen_pagesize = base_page
        draw_left, draw_bottom, draw_right, draw_top, is_landscape_layout = _layout_for(
            chosen_pagesize
        )
        draw_w = draw_right - draw_left
        draw_h = draw_top - draw_bottom
        scale_pt_per_m = min(draw_w / span_x, draw_h / span_y)
    else:
        scale_pt_per_m = (1000.0 / scale) * mm
        # Reserve 16 mm (8 mm per side) for external dimension annotations
        req_w = span_x * scale_pt_per_m + 16 * mm
        req_h = span_y * scale_pt_per_m + 16 * mm

        candidates = (
            [landscape(base_page), base_page]
            if span_x > span_y
            else [base_page, landscape(base_page)]
        )
        chosen_pagesize = None
        is_landscape_layout = False
        for cand in candidates:
            vl, vb, vr, vt, cand_landscape = _layout_for(cand)
            if (vr - vl) >= req_w and (vt - vb) >= req_h:
                chosen_pagesize = cand
                draw_left, draw_bottom, draw_right, draw_top = vl, vb, vr, vt
                is_landscape_layout = cand_landscape
                break

        if chosen_pagesize is None:
            plan_w_mm = span_x * (1000.0 / scale)
            plan_h_mm = span_y * (1000.0 / scale)
            smaller_scales = [f"1:{s}" for s in SUPPORTED_PDF_SCALES if s > scale]
            hint_parts = []
            if paper_size == "A4":
                hint_parts.append("większy format (A3)")
            if smaller_scales:
                hint_parts.append(f"mniejszą skalę ({' lub '.join(smaller_scales)})")
            hint = " lub ".join(hint_parts) if hint_parts else "większy format arkusza"
            raise PdfScaleOverflowError(
                f"Rzut o wymiarach {span_x:.2f} × {span_y:.2f} m w skali 1:{scale} "
                f"({plan_w_mm:.1f} × {plan_h_mm:.1f} mm na arkuszu) nie mieści się na formacie "
                f"{paper_size}. Wybierz {hint}."
            )

    page_w, page_h = chosen_pagesize
    room_cx = (min_x + max_x) / 2.0
    room_cy = (min_y + max_y) / 2.0
    box_cx = (draw_left + draw_right) / 2.0
    box_cy = (draw_bottom + draw_top) / 2.0

    def to_page(x_m: float, y_m: float) -> tuple[float, float]:
        return (
            box_cx + (x_m - room_cx) * scale_pt_per_m,
            box_cy + (y_m - room_cy) * scale_pt_per_m,
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")

    try:
        c = canvas.Canvas(str(tmp_path), pagesize=chosen_pagesize)
        room_names_str = ", ".join(r.name for r in apartment.rooms)
        c.setTitle(f"Scan2Plan AI – {apartment.project_id} – {room_names_str}")
        c.setAuthor("Scan2Plan AI (v0.2)")
        c.setSubject(
            f"Rzut inwentaryzacyjny 1:{scale}"
            if scale is not None
            else "Rzut poglądowy inwentaryzacji lokalu"
        )

        # Page 1 background & header
        c.setFillColor(colors.white)
        c.rect(0, 0, page_w, page_h, stroke=0, fill=1)

        c.setFillColor(colors.HexColor("#111827"))
        c.setFont(font_bold, 14)
        c.drawCentredString(page_w / 2.0, page_h - margin - 4 * mm, "SCAN2PLAN AI")

        c.setFont(font_regular, 10)
        c.setFillColor(colors.HexColor("#374151"))
        subtitle = (
            f"Inwentaryzacja lokalu – SKALA 1:{scale} ({paper_size})"
            if scale is not None
            else "Inwentaryzacja lokalu"
        )
        c.drawCentredString(page_w / 2.0, page_h - margin - 9.5 * mm, subtitle)

        c.setFont(font_regular, 8.8)
        c.setFillColor(colors.HexColor("#111827"))
        c.drawCentredString(
            page_w / 2.0,
            page_h - margin - 14.8 * mm,
            f"Projekt: {apartment.project_id}  |  {apartment.name}",
        )

        header_line_y = page_h - margin - 18.5 * mm
        c.setStrokeColor(colors.HexColor("#D1D5DB"))
        c.setLineWidth(0.75)
        c.line(margin, header_line_y, page_w - margin, header_line_y)

        # 1. Fill physical wall polygons
        shared_wall_seg_ids: set[str] = set()
        ext_wall_thickness: dict[str, float] = {}
        for wall in apartment.walls:
            if len(wall.face_segment_ids) == 2:
                shared_wall_seg_ids.update(wall.face_segment_ids)
            elif len(wall.face_segment_ids) == 1 and wall.thickness_m is not None:
                ext_wall_thickness[wall.face_segment_ids[0]] = wall.thickness_m

            wgeom = build_wall_geometry(apartment, wall)
            if wgeom.polygon_coordinates is not None:
                path_obj = c.beginPath()
                first_x, first_y = to_page(*wgeom.polygon_coordinates[0])
                path_obj.moveTo(first_x, first_y)
                for wx, wy in wgeom.polygon_coordinates[1:]:
                    px, py = to_page(wx, wy)
                    path_obj.lineTo(px, py)
                path_obj.close()
                c.setFillColor(colors.HexColor("#CBD5E1"))
                c.setStrokeColor(colors.HexColor("#1E293B"))
                c.setLineWidth(1.0)
                c.drawPath(path_obj, stroke=1, fill=1)

        # 2. Draw room boundary black lines (each segment once)
        c.setStrokeColor(colors.black)
        c.setLineWidth(1.6)
        c.setLineCap(1)
        c.setLineJoin(1)
        drawn_segs: set[str] = set()
        for room in apartment.rooms:
            for seg in get_room_boundary_segments(apartment, room):
                if seg.id in drawn_segs:
                    continue
                drawn_segs.add(seg.id)
                vs = vertex_map[seg.start_vertex_id]
                ve = vertex_map[seg.end_vertex_id]
                x1, y1 = to_page(vs.x, vs.y)
                x2, y2 = to_page(ve.x, ve.y)
                c.line(x1, y1, x2, y2)

        # 3. Draw openings (including through-wall cutouts and geometrically invariant door hinges)
        for op in apartment.openings:
            ogeom = calculate_opening_geometry(apartment, op)
            x1, y1 = to_page(ogeom.start_point.x, ogeom.start_point.y)
            x2, y2 = to_page(ogeom.end_point.x, ogeom.end_point.y)
            dx, dy = x2 - x1, y2 - y1
            w_pt = math.hypot(dx, dy)
            if w_pt <= 1e-6:
                continue
            nx, ny = -dy / w_pt, dx / w_pt

            def _draw_through_cutout(jamb_color: colors.Color) -> None:
                if ogeom.opposite_start_point is None or ogeom.opposite_end_point is None:
                    return
                ox1, oy1 = to_page(ogeom.opposite_start_point.x, ogeom.opposite_start_point.y)
                ox2, oy2 = to_page(ogeom.opposite_end_point.x, ogeom.opposite_end_point.y)
                cut_path = c.beginPath()
                cut_path.moveTo(x1, y1)
                cut_path.lineTo(x2, y2)
                cut_path.lineTo(ox2, oy2)
                cut_path.lineTo(ox1, oy1)
                cut_path.close()
                c.setFillColor(colors.white)
                c.drawPath(cut_path, stroke=0, fill=1)
                c.setStrokeColor(colors.white)
                c.setLineWidth(2.6)
                c.line(ox1, oy1, ox2, oy2)
                c.setStrokeColor(jamb_color)
                c.setLineWidth(1.0)
                c.line(x1, y1, ox1, oy1)
                c.line(x2, y2, ox2, oy2)

            if op.opening_type == OpeningType.DOOR:
                _draw_through_cutout(colors.HexColor("#92400E"))
                c.setStrokeColor(colors.white)
                c.setLineWidth(2.6)
                c.line(x1, y1, x2, y2)

                c.setStrokeColor(colors.HexColor("#92400E"))
                c.setLineWidth(1.0)
                for px, py in ((x1, y1), (x2, y2)):
                    c.line(px - nx * 2.5, py - ny * 2.5, px + nx * 2.5, py + ny * 2.5)

                hinge_info = resolve_door_hinge_and_latch(ogeom)
                if hinge_info is not None:
                    hinge_m, latch_m, swing_n = hinge_info
                    hinge = to_page(hinge_m.x, hinge_m.y)
                    latch = to_page(latch_m.x, latch_m.y)
                    tip = to_page(
                        hinge_m.x + swing_n[0] * ogeom.width_m,
                        hinge_m.y + swing_n[1] * ogeom.width_m,
                    )
                    c.setStrokeColor(colors.HexColor("#92400E"))
                    c.setLineWidth(1.1)
                    c.line(hinge[0], hinge[1], tip[0], tip[1])

                    a_latch = math.degrees(math.atan2(latch[1] - hinge[1], latch[0] - hinge[0])) % 360.0
                    a_tip = math.degrees(math.atan2(tip[1] - hinge[1], tip[0] - hinge[0])) % 360.0
                    ccw_span = (a_tip - a_latch) % 360.0
                    start_ang, extent = (
                        (a_latch, ccw_span) if ccw_span <= 180.0 else (a_tip, 360.0 - ccw_span)
                    )
                    c.saveState()
                    c.setDash(2, 2)
                    c.setLineWidth(0.7)
                    c.arc(
                        hinge[0] - w_pt,
                        hinge[1] - w_pt,
                        hinge[0] + w_pt,
                        hinge[1] + w_pt,
                        startAng=start_ang,
                        extent=extent,
                    )
                    c.restoreState()

            elif op.opening_type == OpeningType.WINDOW:
                c.setStrokeColor(colors.white)
                c.setLineWidth(3.0)
                c.line(x1, y1, x2, y2)
                c.setStrokeColor(colors.HexColor("#0284C7"))
                c.setLineWidth(0.9)
                for off in (-1.3, 1.3):
                    c.line(x1 + nx * off, y1 + ny * off, x2 + nx * off, y2 + ny * off)
                for px, py in ((x1, y1), (x2, y2)):
                    c.line(px - nx * 2.2, py - ny * 2.2, px + nx * 2.2, py + ny * 2.2)

            else:
                _draw_through_cutout(colors.HexColor("#64748B"))
                c.setStrokeColor(colors.white)
                c.setLineWidth(2.6)
                c.line(x1, y1, x2, y2)
                c.saveState()
                c.setStrokeColor(colors.HexColor("#64748B"))
                c.setLineWidth(0.8)
                c.setDash(3, 2)
                c.line(x1, y1, x2, y2)
                c.restoreState()

        # 4. Dimension annotations
        if scale is not None or len(apartment.rooms) > 1 or apartment.openings or apartment.walls:
            seg_to_rooms = map_segments_to_rooms(apartment)
            dimmed: set[str] = set()
            for room in apartment.rooms:
                poly = room_polygons[room.id]
                for seg in get_room_boundary_segments(apartment, room):
                    if seg.id in dimmed:
                        continue
                    dimmed.add(seg.id)
                    vs = vertex_map[seg.start_vertex_id]
                    ve = vertex_map[seg.end_vertex_id]
                    p1_m, p2_m = (vs.x, vs.y), (ve.x, ve.y)
                    seg_len = calculate_distance(p1_m, p2_m)
                    out_nx, out_ny = compute_segment_outward_normal(poly, p1_m, p2_m)

                    is_internal = (
                        seg.id in shared_wall_seg_ids or len(seg_to_rooms.get(seg.id, [])) > 1
                    )
                    if is_internal:
                        off_pt = -3.8 * mm
                    else:
                        ext_pt = ext_wall_thickness.get(seg.id, 0.0) * scale_pt_per_m
                        off_pt = ext_pt + 4.2 * mm

                    s1 = to_page(*p1_m)
                    s2 = to_page(*p2_m)
                    d1 = (s1[0] + out_nx * off_pt, s1[1] + out_ny * off_pt)
                    d2 = (s2[0] + out_nx * off_pt, s2[1] + out_ny * off_pt)

                    if not is_internal:
                        c.setStrokeColor(colors.HexColor("#64748B"))
                        c.setLineWidth(0.45)
                        c.line(d1[0], d1[1], d2[0], d2[1])

                    mid_x = (d1[0] + d2[0]) * 0.5
                    mid_y = (d1[1] + d2[1]) * 0.5
                    ang = math.degrees(math.atan2(d2[1] - d1[1], d2[0] - d1[0]))
                    if ang > 90.0:
                        ang -= 180.0
                    elif ang <= -90.0:
                        ang += 180.0

                    c.saveState()
                    c.translate(mid_x, mid_y)
                    c.rotate(ang)
                    c.setFillColor(colors.HexColor("#475569"))
                    c.setFont(font_regular, 6.8)
                    c.drawCentredString(0, 1.5, f"{format_pl_number(seg_len)} m")
                    c.restoreState()

        # 5. Room labels strictly inside each room polygon
        for room in apartment.rooms:
            poly = room_polygons[room.id]
            rm = room_metrics_map[room.id]
            lx, ly = to_page(poly.label_point.x, poly.label_point.y)
            c.setFillColor(colors.black)
            c.setFont(font_bold, 10.0 if is_single_room else 8.2)
            c.drawCentredString(lx, ly + 2.5, room.name)
            c.setFont(font_regular, 9.0 if is_single_room else 7.4)
            c.drawCentredString(lx, ly - 8.0, f"{format_pl_number(rm.area_m2)} m²")

        # 6. Scale bar (only in true-scale mode)
        footer_box_bottom = margin
        footer_box_height = 14.5 * mm
        params_bottom_limit = footer_box_bottom + footer_box_height + 2.5 * mm
        sb_x_limit = page_w - margin - 2 * mm
        if scale is not None:
            if is_landscape_layout:
                sb_width_max = (page_w - 2 * margin) * 0.28
                sb_x = page_w - margin - sb_width_max
                sb_x_limit = sb_x - 10 * mm
                _draw_scale_bar(
                    c,
                    font_regular,
                    font_bold,
                    x_left=sb_x,
                    y_bottom=params_bottom_limit + 7.5 * mm,
                    scale_denom=scale,
                    max_width_pt=sb_width_max,
                )
            else:
                _draw_scale_bar(
                    c,
                    font_regular,
                    font_bold,
                    x_left=margin + 2 * mm,
                    y_bottom=params_bottom_limit + 3.5 * mm,
                    scale_denom=scale,
                    max_width_pt=(page_w - 2 * margin) * 0.45,
                )
                params_bottom_limit += 13 * mm

        # 7. Parameters / room summary block
        params_top_y = params_bottom_limit + params_reserved - 3 * mm
        c.setStrokeColor(colors.HexColor("#D1D5DB"))
        c.setLineWidth(0.75)
        c.line(margin, params_top_y + 2.5 * mm, page_w - margin, params_top_y + 2.5 * mm)

        if is_single_room:
            rm = metrics.rooms[0]
            height_str = f"{format_pl_number(rm.height_m)} m" if rm.height_m is not None else "brak danych"
            volume_str = f"{format_pl_number(rm.volume_m3)} m³" if rm.volume_m3 is not None else "brak danych"
            gross_str = (
                f"{format_pl_number(rm.gross_wall_surface_m2)} m²"
                if rm.gross_wall_surface_m2 is not None
                else "brak danych"
            )
            rows = [
                ("Pomieszczenie:", f"{rm.room_name} ({rm.room_id})"),
                ("Powierzchnia geometryczna:", f"{format_pl_number(rm.area_m2)} m²"),
                ("Obwód:", f"{format_pl_number(rm.perimeter_m)} m"),
                ("Wysokość:", height_str),
                ("Kubatura:", volume_str),
                ("Powierzchnia ścian brutto:", gross_str),
            ]
            if rm.opening_count > 0:
                net_str = (
                    f"{format_pl_number(rm.net_wall_surface_m2)} m²"
                    if rm.net_wall_surface_m2 is not None
                    else "brak danych"
                )
                rows.append(("Powierzchnia ścian netto:", net_str))
            rows.append(("Walidacja:", report.status.polish_label))

            y_cursor = params_top_y - 2 * mm
            label_x = margin + 4 * mm
            value_x = margin + 62 * mm
            step_y = 5.2 * mm
            for label, value in rows:
                c.setFont(font_bold, 8.8)
                c.setFillColor(colors.HexColor("#374151"))
                c.drawString(label_x, y_cursor, label)
                c.setFont(font_regular, 8.8)
                c.setFillColor(colors.black)
                c.drawString(value_x, y_cursor, value)
                y_cursor -= step_y
        elif paginate_room_table:
            # Compact totals on Page 1; full room table placed cleanly on Page 2+
            y_cursor = params_top_y - 2 * mm
            c.setFont(font_bold, 8.6)
            c.setFillColor(colors.black)
            c.drawString(
                margin + 2 * mm,
                y_cursor,
                f"SUMA ({metrics.room_count} pom.): {format_pl_number(metrics.total_geometric_floor_area_m2)} m² "
                f"| Ściany brutto: "
                f"{format_pl_number(metrics.total_gross_wall_surface_m2) + ' m²' if metrics.total_gross_wall_surface_m2 is not None else 'brak'} "
                f"| Ściany netto: "
                f"{format_pl_number(metrics.total_net_wall_surface_m2) + ' m²' if metrics.total_net_wall_surface_m2 is not None else 'brak'}",
            )
            c.setFont(font_regular, 8.0)
            c.setFillColor(colors.HexColor("#374151"))
            c.drawString(
                margin + 2 * mm,
                y_cursor - 5.5 * mm,
                f"Walidacja: {report.status.polish_label} | Ściany fizyczne: {metrics.wall_count} | Otwory: {metrics.opening_count}",
            )
            c.drawString(
                margin + 2 * mm,
                y_cursor - 10.5 * mm,
                "Szczegółowe zestawienie pomieszczeń znajduje się na stronie 2.",
            )
        else:
            col_xs = [
                margin + 2 * mm,
                margin + 48 * mm,
                margin + 72 * mm,
                margin + 94 * mm,
                margin + 116 * mm,
                margin + 142 * mm,
            ]
            headers = ["Pomieszczenie", "Pow. geom.", "Obwód", "Wys.", "Ściany brutto", "Ściany netto"]
            y_cursor = params_top_y - 2 * mm
            c.setFont(font_bold, 8.0)
            c.setFillColor(colors.HexColor("#374151"))
            for x_pos, title in zip(col_xs, headers, strict=True):
                c.drawString(x_pos, y_cursor, title)
            y_cursor -= 4.8 * mm

            c.setFont(font_regular, 8.0)
            c.setFillColor(colors.black)
            for rm in metrics.rooms:
                vals = [
                    rm.room_name[:22],
                    f"{format_pl_number(rm.area_m2)} m²",
                    f"{format_pl_number(rm.perimeter_m)} m",
                    f"{format_pl_number(rm.height_m)} m" if rm.height_m is not None else "brak",
                    f"{format_pl_number(rm.gross_wall_surface_m2)} m²"
                    if rm.gross_wall_surface_m2 is not None
                    else "brak",
                    f"{format_pl_number(rm.net_wall_surface_m2)} m²"
                    if rm.net_wall_surface_m2 is not None
                    else "brak",
                ]
                for x_pos, val in zip(col_xs, vals, strict=True):
                    c.drawString(x_pos, y_cursor, val)
                y_cursor -= 4.6 * mm

            c.setStrokeColor(colors.HexColor("#9CA3AF"))
            c.setLineWidth(0.5)
            # Stop separator line left of the landscape scale bar to prevent any visual collision
            c.line(margin + 2 * mm, y_cursor + 2.5 * mm, sb_x_limit, y_cursor + 2.5 * mm)
            c.setFont(font_bold, 8.2)
            c.drawString(col_xs[0], y_cursor - 1.5 * mm, f"SUMA ({metrics.room_count} pom.)")
            c.drawString(
                col_xs[1],
                y_cursor - 1.5 * mm,
                f"{format_pl_number(metrics.total_geometric_floor_area_m2)} m²",
            )
            c.drawString(
                col_xs[4],
                y_cursor - 1.5 * mm,
                f"{format_pl_number(metrics.total_gross_wall_surface_m2)} m²"
                if metrics.total_gross_wall_surface_m2 is not None
                else "brak",
            )
            c.drawString(
                col_xs[5],
                y_cursor - 1.5 * mm,
                f"{format_pl_number(metrics.total_net_wall_surface_m2)} m²"
                if metrics.total_net_wall_surface_m2 is not None
                else "brak",
            )
            c.setFont(font_regular, 7.8)
            c.setFillColor(colors.HexColor("#374151"))
            c.drawString(
                col_xs[0],
                y_cursor - 6.8 * mm,
                f"Walidacja: {report.status.polish_label} | Ściany fizyczne: {metrics.wall_count} | Otwory: {metrics.opening_count}",
            )

        _draw_footer_box(c, font_regular, font_bold, page_w, margin, scale, paper_size)
        c.showPage()

        # Page 2+ for full room schedule when many rooms exist
        if paginate_room_table:
            col_xs = [
                margin + 2 * mm,
                margin + 52 * mm,
                margin + 78 * mm,
                margin + 100 * mm,
                margin + 124 * mm,
                margin + 152 * mm,
            ]
            headers = ["Pomieszczenie", "Pow. geom.", "Obwód", "Wys.", "Ściany brutto", "Ściany netto"]
            min_table_y = margin + footer_reserved + 10 * mm

            def _start_schedule_page(page_num: int) -> float:
                c.setFillColor(colors.white)
                c.rect(0, 0, page_w, page_h, stroke=0, fill=1)
                c.setFillColor(colors.HexColor("#111827"))
                c.setFont(font_bold, 12.5)
                c.drawString(
                    margin,
                    page_h - margin - 6 * mm,
                    f"SCAN2PLAN AI – Zestawienie pomieszczeń (Projekt: {apartment.project_id}, str. {page_num})",
                )
                c.setStrokeColor(colors.HexColor("#D1D5DB"))
                c.setLineWidth(0.75)
                c.line(margin, page_h - margin - 10 * mm, page_w - margin, page_h - margin - 10 * mm)
                y_start = page_h - margin - 16 * mm
                c.setFont(font_bold, 8.5)
                c.setFillColor(colors.HexColor("#374151"))
                for x_pos, title in zip(col_xs, headers, strict=True):
                    c.drawString(x_pos, y_start, title)
                return y_start - 5.5 * mm

            cur_page = 2
            y_row = _start_schedule_page(cur_page)
            c.setFont(font_regular, 8.4)
            c.setFillColor(colors.black)
            for rm in metrics.rooms:
                if y_row < min_table_y:
                    _draw_footer_box(c, font_regular, font_bold, page_w, margin, scale, paper_size)
                    c.showPage()
                    cur_page += 1
                    y_row = _start_schedule_page(cur_page)
                    c.setFont(font_regular, 8.4)
                    c.setFillColor(colors.black)
                vals = [
                    f"{rm.room_name} ({rm.room_id})"[:28],
                    f"{format_pl_number(rm.area_m2)} m²",
                    f"{format_pl_number(rm.perimeter_m)} m",
                    f"{format_pl_number(rm.height_m)} m" if rm.height_m is not None else "brak",
                    f"{format_pl_number(rm.gross_wall_surface_m2)} m²"
                    if rm.gross_wall_surface_m2 is not None
                    else "brak",
                    f"{format_pl_number(rm.net_wall_surface_m2)} m²"
                    if rm.net_wall_surface_m2 is not None
                    else "brak",
                ]
                for x_pos, val in zip(col_xs, vals, strict=True):
                    c.drawString(x_pos, y_row, val)
                y_row -= 5.2 * mm

            c.setStrokeColor(colors.HexColor("#9CA3AF"))
            c.setLineWidth(0.6)
            c.line(margin + 2 * mm, y_row + 2.5 * mm, page_w - margin - 2 * mm, y_row + 2.5 * mm)
            c.setFont(font_bold, 8.8)
            c.drawString(col_xs[0], y_row - 2.0 * mm, f"SUMA ({metrics.room_count} pom.)")
            c.drawString(
                col_xs[1],
                y_row - 2.0 * mm,
                f"{format_pl_number(metrics.total_geometric_floor_area_m2)} m²",
            )
            c.drawString(
                col_xs[4],
                y_row - 2.0 * mm,
                f"{format_pl_number(metrics.total_gross_wall_surface_m2)} m²"
                if metrics.total_gross_wall_surface_m2 is not None
                else "brak",
            )
            c.drawString(
                col_xs[5],
                y_row - 2.0 * mm,
                f"{format_pl_number(metrics.total_net_wall_surface_m2)} m²"
                if metrics.total_net_wall_surface_m2 is not None
                else "brak",
            )
            _draw_footer_box(c, font_regular, font_bold, page_w, margin, scale, paper_size)
            c.showPage()

        c.save()

        expected_names = [r.name for r in apartment.rooms]
        verification = verify_pdf(
            tmp_path,
            expected_room_name=expected_names,
            expected_project_id=apartment.project_id,
            expected_scale=scale,
            expected_paper_size=paper_size,
            apartment=apartment,
        )
        if not verification.is_valid:
            raise PdfVerificationError(verification)

        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return verify_pdf(
        output_path,
        expected_room_name=[r.name for r in apartment.rooms],
        expected_project_id=apartment.project_id,
        expected_scale=scale,
        expected_paper_size=paper_size,
        apartment=apartment,
    )
