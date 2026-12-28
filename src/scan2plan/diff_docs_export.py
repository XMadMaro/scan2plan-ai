"""Optional `[docs]` XLSX and DOCX differential inventory report exporters (v0.7 – TASK 007B).

Safety guarantees:
- Optional dependencies (``openpyxl``, ``python-docx``) imported lazily; missing package raises
  ``DocsDependencyError`` before creating any file or temp file.
- Canonical ``DRAFT_DOCUMENT_NOTICE`` on every XLSX worksheet row 1 (repeated on printed pages
  via ``print_title_rows = "1:3"``) and in every DOCX header & footer.
- Missing measurements (``None``) written as literal ``brak danych`` (never ``0``); summary Excel
  formulas match ``diff.summary`` semantics via explicit completeness guards and an exact
  formula allow-list checked by ``verify_diff_xlsx()``.
- Explicit ``is_formula`` flag guarantees data fields (e.g. ``baseline_project_id="=1+1"``) NEVER
  become spreadsheet formulas; all text cells go through ``sanitize_excel_text`` + ``data_type="s"``.
- DOCX carries structural types/warnings, embedded hatched 2D Pillow previews readable in B&W print
  (with holes & draft notice), and blank handwritten signature lines only.
- Atomic writes (``BaseException`` temp cleanup) + mandatory post-export audits.
"""

from __future__ import annotations

import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from scan2plan.diff_engine import (
    ApartmentDiff,
    ChangeKind,
    DiffViewMode,
    build_diff_scene,
)
from scan2plan.diff_svg_export import (
    DIFF_CHANGE_LABELS_PL,
    DIFF_OPENING_LABELS_PL,
    DIFF_WARNING_SEVERITY_LABELS_PL,
    MATCH_METHOD_LABELS_PL,
    validate_diff_matches_apartments,
)
from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    ELEMENT_KIND_LABELS_PL,
    GEOMETRIC_AREA_NOTE,
    MISSING_VALUE_LABEL,
    OPENING_TYPE_LABELS_PL,
    STATE_LABELS_PL,
    STRUCTURAL_TYPE_LABELS_PL,
    WALL_STRUCTURAL_DISCLAIMER,
    is_formula_injection_risk,
    sanitize_xml_text,
)
from scan2plan.docx_export import FLOOR_PLAN_PREVIEW_NOTICE, SIGNATURE_LINE, _require_python_docx
from scan2plan.geometry import format_pl_number
from scan2plan.models import Apartment
from scan2plan.pdf_export import _candidate_font_pairs
from scan2plan.xlsx_export import (
    _NUM_FMT_INT,
    _NUM_FMT_M,
    _NUM_FMT_M2,
    _require_openpyxl,
    _set_numeric_or_missing,
    _set_text,
)

REQUIRED_DIFF_XLSX_SHEETS: tuple[str, ...] = (
    "Podsumowanie",
    "Pomieszczenia",
    "Ściany",
    "Otwory",
    "Ostrzeżenia",
)


class DiffXlsxVerificationError(RuntimeError):
    """Raised when a generated differential XLSX workbook fails audit."""

    def __init__(self, result: DiffXlsxVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik XLSX różnicowy nie przeszedł kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DiffXlsxVerificationResult:
    path: Path
    sheet_names: tuple[str, ...]
    room_row_count: int
    wall_row_count: int
    opening_row_count: int
    warning_row_count: int
    formula_count: int
    all_sheets_have_draft_notice: bool
    unexpected_formulas: tuple[str, ...]
    unsafe_text_cells: tuple[str, ...]
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


class DiffDocxVerificationError(RuntimeError):
    """Raised when a generated differential DOCX document fails audit."""

    def __init__(self, result: DiffDocxVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik DOCX różnicowy nie przeszedł kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DiffDocxVerificationResult:
    path: Path
    has_header_draft_notice: bool
    has_footer_draft_notice: bool
    has_project_id: bool
    has_geometric_area_label: bool
    has_norm_disclaimer: bool
    has_blank_signature_line: bool
    image_count: int
    room_row_count: int
    wall_row_count: int
    opening_row_count: int
    warning_row_count: int
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _fmt_num(value: float | None, unit: str = "", decimals: int = 2) -> str:
    if value is None:
        return MISSING_VALUE_LABEL
    return f"{format_pl_number(value, decimals)} {unit}".strip()


def _fmt_signed(value: float | None, unit: str = "", decimals: int = 2) -> str:
    if value is None:
        return MISSING_VALUE_LABEL
    prefix = "+" if value > 1e-12 else ""
    return f"{prefix}{format_pl_number(value, decimals)} {unit}".strip()


def _guard_sum_formula(sheet: str, col: str, start_row: int, end_row: int) -> str | float:
    """Return completeness-guarded SUM formula (or 0.0 when 0 rows exist, matching DiffSummary)."""
    if end_row < start_row:
        return 0.0
    rng = f"'{sheet}'!{col}{start_row}:{col}{end_row}"
    return f'=IF(COUNT({rng})<COUNTA({rng}),"{MISSING_VALUE_LABEL}",SUM({rng}))'


def _guard_volume_delta_formula(start_row: int, end_row: int) -> str | float:
    """Match ``diff.summary.total_volume_m3.delta`` using per-state completeness checks."""
    if end_row < start_row:
        return 0.0
    st_rng = f"'Pomieszczenia'!F{start_row}:F{end_row}"
    b_rng = f"'Pomieszczenia'!K{start_row}:K{end_row}"
    t_rng = f"'Pomieszczenia'!L{start_row}:L{end_row}"
    added_lbl = DIFF_CHANGE_LABELS_PL[ChangeKind.ADDED]
    removed_lbl = DIFF_CHANGE_LABELS_PL[ChangeKind.REMOVED]
    return (
        f'=IF(OR('
        f'COUNTIFS({st_rng},"<>{added_lbl}",{b_rng},">=0")<COUNTIF({st_rng},"<>{added_lbl}"),'
        f'COUNTIFS({st_rng},"<>{removed_lbl}",{t_rng},">=0")<COUNTIF({st_rng},"<>{removed_lbl}")'
        f'),"{MISSING_VALUE_LABEL}",SUM({t_rng})-SUM({b_rng}))'
    )


def _expected_formula_map(diff: ApartmentDiff) -> dict[str, str]:
    """Exact allow-list of intentional Excel formula cells in ``Podsumowanie``."""
    expected: dict[str, str] = {}
    wall_end = 3 + len(diff.walls)
    room_end = 3 + len(diff.rooms)
    # Row positions match summary_entries in export_diff_xlsx (starting at row 4).
    # 4: baza, 5: cel, 6: tryb, 7: floor area base/tgt, 8: floor area delta,
    # 9: vol base/tgt, 10: vol delta (formula), 11: gross wall, 12: openings area, 13: net wall,
    # 14: demo area (formula), 15: added area (formula), 16: demo len (formula), 17: added len (formula)
    vol_f = _guard_volume_delta_formula(4, room_end)
    if isinstance(vol_f, str):
        expected["Podsumowanie!B10"] = vol_f
    for row_num, col in ((14, "L"), (15, "M"), (16, "N"), (17, "O")):
        f = _guard_sum_formula("Ściany", col, 4, wall_end)
        if isinstance(f, str):
            expected[f"Podsumowanie!B{row_num}"] = f
    return expected


def verify_diff_xlsx(path: Path, diff: ApartmentDiff) -> DiffXlsxVerificationResult:
    """Reopen and audit a differential XLSX workbook against canonical notice and formula allow-list."""
    openpyxl, _, _, _, _ = _require_openpyxl()
    wb = openpyxl.load_workbook(str(path), data_only=False)
    try:
        reasons: list[str] = []
        sheet_names = tuple(wb.sheetnames)
        missing_sheets = [s for s in REQUIRED_DIFF_XLSX_SHEETS if s not in sheet_names]
        if missing_sheets:
            reasons.append(f"Brak wymaganych arkuszy XLSX: {', '.join(missing_sheets)}.")

        expected_formulas = _expected_formula_map(diff)
        all_draft = True
        formula_count = 0
        unexpected_formulas: list[str] = []
        unsafe_cells: list[str] = []
        for sname in sheet_names:
            ws = wb[sname]
            r1 = str(ws.cell(row=1, column=1).value or "")
            if DRAFT_DOCUMENT_NOTICE not in r1:
                all_draft = False
                reasons.append(f"Arkusz '{sname}' nie zawiera klauzuli '{DRAFT_DOCUMENT_NOTICE}' w wierszu 1.")
            for row in ws.iter_rows():
                for cell in row:
                    val = cell.value
                    coord = f"{sname}!{cell.coordinate}"
                    if cell.data_type == "f" or (isinstance(val, str) and val.startswith("=")):
                        formula_count += 1
                        if expected_formulas.get(coord) != val:
                            unexpected_formulas.append(coord)
                    elif isinstance(val, str) and cell.data_type == "s" and is_formula_injection_risk(val):
                        unsafe_cells.append(coord)

        if unexpected_formulas:
            reasons.append(f"Wykryto nieautoryzowane formuły XLSX: {', '.join(unexpected_formulas[:5])}.")
        if unsafe_cells:
            reasons.append(f"Wykryto niezabezpieczone komórki tekstowe: {', '.join(unsafe_cells[:5])}.")

        def _count_rows(sheet_name: str, footer_rows: int = 0) -> int:
            if sheet_name not in wb.sheetnames:
                return 0
            ws = wb[sheet_name]
            return max(0, ws.max_row - 3 - footer_rows)

        room_rows = _count_rows("Pomieszczenia", footer_rows=1)
        wall_rows = _count_rows("Ściany")
        opening_rows = _count_rows("Otwory")
        warning_rows = _count_rows("Ostrzeżenia")

        if room_rows != len(diff.rooms):
            reasons.append(f"Nieprawidłowa liczba wierszy pokoi ({room_rows} != {len(diff.rooms)}).")
        if wall_rows != len(diff.walls):
            reasons.append(f"Nieprawidłowa liczba wierszy ścian ({wall_rows} != {len(diff.walls)}).")
        if opening_rows != len(diff.openings):
            reasons.append(f"Nieprawidłowa liczba wierszy otworów ({opening_rows} != {len(diff.openings)}).")
        if warning_rows != len(diff.structural_warnings):
            reasons.append(
                f"Nieprawidłowa liczba wierszy ostrzeżeń ({warning_rows} != {len(diff.structural_warnings)})."
            )

        for sheet_name, expected_ids in (
            ("Pomieszczenia", [r.diff_id for r in diff.rooms]),
            ("Ściany", [w.diff_id for w in diff.walls]),
            ("Otwory", [o.diff_id for o in diff.openings]),
        ):
            if sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                actual_ids = [
                    str(ws.cell(row=4 + i, column=1).value or "")
                    for i in range(len(expected_ids))
                ]
                if actual_ids != expected_ids:
                    reasons.append(
                        f"Niezgodne identyfikatory wierszy w arkuszu '{sheet_name}' względem ApartmentDiff."
                    )

        if "Ostrzeżenia" in wb.sheetnames:
            ws_w = wb["Ostrzeżenia"]
            expected_warn_keys = [(w.code, w.element_id) for w in diff.structural_warnings]
            actual_warn_keys = [
                (
                    str(ws_w.cell(row=4 + i, column=1).value or ""),
                    str(ws_w.cell(row=4 + i, column=4).value or ""),
                )
                for i in range(len(expected_warn_keys))
            ]
            if actual_warn_keys != expected_warn_keys:
                reasons.append("Niezgodne wpisy w arkuszu 'Ostrzeżenia' względem ApartmentDiff.")

        return DiffXlsxVerificationResult(
            path=path,
            sheet_names=sheet_names,
            room_row_count=room_rows,
            wall_row_count=wall_rows,
            opening_row_count=opening_rows,
            warning_row_count=warning_rows,
            formula_count=formula_count,
            all_sheets_have_draft_notice=all_draft,
            unexpected_formulas=tuple(unexpected_formulas),
            unsafe_text_cells=tuple(unsafe_cells),
            failure_reasons=tuple(reasons),
        )
    finally:
        wb.close()


def export_diff_xlsx(diff: ApartmentDiff, output_path: Path | str) -> DiffXlsxVerificationResult:
    """Export a 5-sheet differential inventory XLSX workbook and verify atomically."""
    openpyxl, Alignment, Font, PatternFill, get_column_letter = _require_openpyxl()
    wb = openpyxl.Workbook()

    title_font = Font(bold=True, size=11, color="991B1B")
    hdr_font = Font(bold=True, size=10, color="0F172A")
    hdr_fill = PatternFill("solid", fgColor="E2E8F0")
    note_font = Font(italic=True, size=9, color="475569")
    wrap_left = Alignment(vertical="center", horizontal="left", wrap_text=True)

    def _init_sheet(ws: Any, headers: list[str], subtitle: str) -> None:
        _set_text(ws.cell(row=1, column=1), f"{DRAFT_DOCUMENT_NOTICE} — {subtitle}")
        ws.cell(row=1, column=1).font = title_font
        if len(headers) > 1:
            ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        ws.row_dimensions[1].height = 22
        _set_text(ws.cell(row=2, column=1), f"Baza: {diff.baseline_project_id} → Cel: {diff.target_project_id}")
        if len(headers) > 1:
            ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
        for col_idx, text in enumerate(headers, start=1):
            c = ws.cell(row=3, column=col_idx)
            _set_text(c, text)
            c.font = hdr_font
            c.fill = hdr_fill
            c.alignment = wrap_left
        ws.freeze_panes = "A4"
        ws.print_title_rows = "1:3"
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0

    def _auto_widths(ws: Any, widths: list[int]) -> None:
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w

    ws_sum = wb.active
    ws_sum.title = "Podsumowanie"
    ws_rooms = wb.create_sheet("Pomieszczenia")
    ws_walls = wb.create_sheet("Ściany")
    ws_ops = wb.create_sheet("Otwory")
    ws_warns = wb.create_sheet("Ostrzeżenia")

    # Pomieszczenia (columns K=Kub. baza, L=Kub. cel, M=Δ kub. — used by guarded formula)
    room_headers = [
        "ID diff",
        "ID baza",
        "ID cel",
        "Nazwa baza",
        "Nazwa cel",
        "Status zmiany",
        "Dopasowanie",
        "Pow. geom. baza [m²]",
        "Pow. geom. cel [m²]",
        "Δ pow. [m²]",
        "Kub. baza [m³]",
        "Kub. cel [m³]",
        "Δ kub. [m³]",
        "Wys. baza [m]",
        "Wys. cel [m]",
        "Zmienione pola",
    ]
    _init_sheet(ws_rooms, room_headers, "Pomieszczenia")
    for idx, rd in enumerate(diff.rooms, start=4):
        _set_text(ws_rooms.cell(idx, 1), rd.diff_id)
        _set_text(ws_rooms.cell(idx, 2), rd.baseline_id or MISSING_VALUE_LABEL)
        _set_text(ws_rooms.cell(idx, 3), rd.target_id or MISSING_VALUE_LABEL)
        _set_text(ws_rooms.cell(idx, 4), rd.baseline_name or MISSING_VALUE_LABEL)
        _set_text(ws_rooms.cell(idx, 5), rd.target_name or MISSING_VALUE_LABEL)
        _set_text(ws_rooms.cell(idx, 6), DIFF_CHANGE_LABELS_PL[rd.change_kind])
        _set_text(ws_rooms.cell(idx, 7), MATCH_METHOD_LABELS_PL[rd.matched_by])
        _set_numeric_or_missing(ws_rooms.cell(idx, 8), rd.area_m2.baseline, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_rooms.cell(idx, 9), rd.area_m2.target, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_rooms.cell(idx, 10), rd.area_m2.delta, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_rooms.cell(idx, 11), rd.volume_m3.baseline, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_rooms.cell(idx, 12), rd.volume_m3.target, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_rooms.cell(idx, 13), rd.volume_m3.delta, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_rooms.cell(idx, 14), rd.height_m.baseline, _NUM_FMT_M)
        _set_numeric_or_missing(ws_rooms.cell(idx, 15), rd.height_m.target, _NUM_FMT_M)
        _set_text(ws_rooms.cell(idx, 16), ", ".join(rd.changed_fields) if rd.changed_fields else "—")
    note_row = 4 + len(diff.rooms)
    _set_text(ws_rooms.cell(note_row, 1), GEOMETRIC_AREA_NOTE)
    ws_rooms.cell(note_row, 1).font = note_font
    ws_rooms.merge_cells(start_row=note_row, start_column=1, end_row=note_row, end_column=len(room_headers))
    _auto_widths(ws_rooms, [24, 15, 15, 20, 20, 20, 14, 16, 16, 13, 14, 14, 13, 13, 13, 24])

    # Ściany
    _init_sheet(
        ws_walls,
        [
            "ID diff",
            "ID baza",
            "ID cel",
            "Status zmiany",
            "Dopasowanie",
            "Typ baza",
            "Typ cel",
            "Grub. dekl. baza [m]",
            "Grub. dekl. cel [m]",
            "Szczelina geom. baza [m]",
            "Szczelina geom. cel [m]",
            "Wyburzono [m²]",
            "Nowe [m²]",
            "Wyburzono [m]",
            "Nowe [m]",
            "Ostrzeżenia",
        ],
        "Ściany",
    )
    for idx, wd in enumerate(diff.walls, start=4):
        b_st = STRUCTURAL_TYPE_LABELS_PL[wd.baseline_structural_type] if wd.baseline_structural_type else MISSING_VALUE_LABEL
        t_st = STRUCTURAL_TYPE_LABELS_PL[wd.target_structural_type] if wd.target_structural_type else MISSING_VALUE_LABEL
        _set_text(ws_walls.cell(idx, 1), wd.diff_id)
        _set_text(ws_walls.cell(idx, 2), wd.baseline_id or MISSING_VALUE_LABEL)
        _set_text(ws_walls.cell(idx, 3), wd.target_id or MISSING_VALUE_LABEL)
        _set_text(ws_walls.cell(idx, 4), DIFF_CHANGE_LABELS_PL[wd.change_kind])
        _set_text(ws_walls.cell(idx, 5), MATCH_METHOD_LABELS_PL[wd.matched_by])
        _set_text(ws_walls.cell(idx, 6), b_st)
        _set_text(ws_walls.cell(idx, 7), t_st)
        _set_numeric_or_missing(ws_walls.cell(idx, 8), wd.thickness_m.baseline, _NUM_FMT_M)
        _set_numeric_or_missing(ws_walls.cell(idx, 9), wd.thickness_m.target, _NUM_FMT_M)
        _set_numeric_or_missing(ws_walls.cell(idx, 10), wd.measured_gap_m.baseline, _NUM_FMT_M)
        _set_numeric_or_missing(ws_walls.cell(idx, 11), wd.measured_gap_m.target, _NUM_FMT_M)
        _set_numeric_or_missing(ws_walls.cell(idx, 12), wd.geometry_diff.demolished_area_m2, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_walls.cell(idx, 13), wd.geometry_diff.added_area_m2, _NUM_FMT_M2)
        _set_numeric_or_missing(ws_walls.cell(idx, 14), wd.geometry_diff.demolished_length_m, _NUM_FMT_M)
        _set_numeric_or_missing(ws_walls.cell(idx, 15), wd.geometry_diff.added_length_m, _NUM_FMT_M)
        _set_text(ws_walls.cell(idx, 16), ", ".join(wd.structural_warning_codes) if wd.structural_warning_codes else "—")
    _auto_widths(ws_walls, [24, 18, 18, 18, 14, 22, 22, 16, 16, 18, 18, 14, 14, 14, 14, 28])

    # Otwory
    _init_sheet(
        ws_ops,
        [
            "ID diff",
            "ID baza",
            "ID cel",
            "Status zmiany",
            "Dopasowanie",
            "Typ baza",
            "Typ cel",
            "Szer. baza [m]",
            "Szer. cel [m]",
            "Wys. baza [m]",
            "Wys. cel [m]",
            "Ostrzeżenia",
        ],
        "Otwory",
    )
    for idx, od in enumerate(diff.openings, start=4):
        b_ot = OPENING_TYPE_LABELS_PL[od.baseline_opening_type] if od.baseline_opening_type else MISSING_VALUE_LABEL
        t_ot = OPENING_TYPE_LABELS_PL[od.target_opening_type] if od.target_opening_type else MISSING_VALUE_LABEL
        _set_text(ws_ops.cell(idx, 1), od.diff_id)
        _set_text(ws_ops.cell(idx, 2), od.baseline_id or MISSING_VALUE_LABEL)
        _set_text(ws_ops.cell(idx, 3), od.target_id or MISSING_VALUE_LABEL)
        _set_text(ws_ops.cell(idx, 4), DIFF_OPENING_LABELS_PL[od.change_kind])
        _set_text(ws_ops.cell(idx, 5), MATCH_METHOD_LABELS_PL[od.matched_by])
        _set_text(ws_ops.cell(idx, 6), b_ot)
        _set_text(ws_ops.cell(idx, 7), t_ot)
        _set_numeric_or_missing(ws_ops.cell(idx, 8), od.width_m.baseline, _NUM_FMT_M)
        _set_numeric_or_missing(ws_ops.cell(idx, 9), od.width_m.target, _NUM_FMT_M)
        _set_numeric_or_missing(ws_ops.cell(idx, 10), od.height_m.baseline, _NUM_FMT_M)
        _set_numeric_or_missing(ws_ops.cell(idx, 11), od.height_m.target, _NUM_FMT_M)
        _set_text(ws_ops.cell(idx, 12), ", ".join(od.structural_warning_codes) if od.structural_warning_codes else "—")
    _auto_widths(ws_ops, [24, 18, 18, 22, 14, 14, 14, 14, 14, 14, 14, 28])

    # Ostrzeżenia
    _init_sheet(
        ws_warns,
        ["Kod", "Poziom", "Rodzaj elementu", "ID elementu", "Typ konstrukcyjny", "Komunikat"],
        "Ostrzeżenia konstrukcyjne",
    )
    for idx, warn in enumerate(diff.structural_warnings, start=4):
        _set_text(ws_warns.cell(idx, 1), warn.code)
        _set_text(ws_warns.cell(idx, 2), DIFF_WARNING_SEVERITY_LABELS_PL[warn.severity])
        _set_text(ws_warns.cell(idx, 3), ELEMENT_KIND_LABELS_PL.get(warn.element_kind, warn.element_kind))
        _set_text(ws_warns.cell(idx, 4), warn.element_id)
        _set_text(ws_warns.cell(idx, 5), STRUCTURAL_TYPE_LABELS_PL[warn.structural_type])
        _set_text(ws_warns.cell(idx, 6), warn.message_pl)
    _auto_widths(ws_warns, [28, 14, 16, 20, 22, 64])

    # Podsumowanie — explicit is_formula flag, exact column semantics, integer formats
    _init_sheet(
        ws_sum,
        ["Parametr", "Wartość / Formuła (Baza)", "Wartość referencyjna (Cel)", "Uwagi"],
        "Raport różnic — Podsumowanie",
    )
    b_state_pl = STATE_LABELS_PL.get(diff.baseline_state, diff.baseline_state.value)
    t_state_pl = STATE_LABELS_PL.get(diff.target_state, diff.target_state.value)
    wall_end = 3 + len(diff.walls)
    room_end = 3 + len(diff.rooms)
    s = diff.summary
    expected_formulas = _expected_formula_map(diff)

    # Tuple: (label, col_b, col_c, note, fmt_b, fmt_c, b_is_formula)
    summary_rows: list[tuple[str, Any, Any, str, str | None, str | None, bool]] = [
        ("Projekt bazowy", diff.baseline_project_id, b_state_pl, diff.baseline_name, None, None, False),
        ("Projekt docelowy", diff.target_project_id, t_state_pl, diff.target_name, None, None, False),
        ("Tryb dopasowania", diff.options.mode.value, f"tol. {format_pl_number(diff.options.tolerance_m, 3)} m", f"Sparowano geometrycznie: {s.geometry_matched_count}", None, None, False),
        ("Powierzchnia geometryczna podłogi [m²]", s.total_floor_area_m2.baseline, s.total_floor_area_m2.target, GEOMETRIC_AREA_NOTE, _NUM_FMT_M2, _NUM_FMT_M2, False),
        ("Δ powierzchni geometrycznej podłogi [m²]", s.total_floor_area_m2.delta, s.total_floor_area_m2.delta_pct, "col C: zmiana [%]", _NUM_FMT_M2, _NUM_FMT_M2, False),
        ("Kubatura pomieszczeń [m³] (baza / cel)", s.total_volume_m3.baseline, s.total_volume_m3.target, "brak wysokości -> brak danych", _NUM_FMT_M2, _NUM_FMT_M2, False),
        ("Δ kubatury [m³] (formuła / wartość)", expected_formulas.get("Podsumowanie!B10", _guard_volume_delta_formula(4, room_end)), s.total_volume_m3.delta, "kontrola kompletności per stan", _NUM_FMT_M2, _NUM_FMT_M2, isinstance(_guard_volume_delta_formula(4, room_end), str)),
        ("Powierzchnia ścian brutto [m²] (baza / cel)", s.total_gross_wall_surface_m2.baseline, s.total_gross_wall_surface_m2.target, "Δ zapisana w Pomieszczenia", _NUM_FMT_M2, _NUM_FMT_M2, False),
        ("Powierzchnia otworów [m²] (baza / cel)", s.total_openings_area_m2.baseline, s.total_openings_area_m2.target, "otwory wspólne per pokój", _NUM_FMT_M2, _NUM_FMT_M2, False),
        ("Powierzchnia ścian netto [m²] (baza / cel)", s.total_net_wall_surface_m2.baseline, s.total_net_wall_surface_m2.target, "po odjęciu otworów", _NUM_FMT_M2, _NUM_FMT_M2, False),
        ("Suma wyburzeń ścian [m²] (formuła / wartość)", expected_formulas.get("Podsumowanie!B14", _guard_sum_formula("Ściany", "L", 4, wall_end)), s.total_demolished_wall_area_m2, "IF(COUNT<COUNTA -> brak danych)", _NUM_FMT_M2, _NUM_FMT_M2, isinstance(_guard_sum_formula("Ściany", "L", 4, wall_end), str)),
        ("Suma nowych ścian [m²] (formuła / wartość)", expected_formulas.get("Podsumowanie!B15", _guard_sum_formula("Ściany", "M", 4, wall_end)), s.total_added_wall_area_m2, "IF(COUNT<COUNTA -> brak danych)", _NUM_FMT_M2, _NUM_FMT_M2, isinstance(_guard_sum_formula("Ściany", "M", 4, wall_end), str)),
        ("Suma wyburzeń ścian [m] (formuła / wartość)", expected_formulas.get("Podsumowanie!B16", _guard_sum_formula("Ściany", "N", 4, wall_end)), s.total_demolished_wall_length_m, "IF(COUNT<COUNTA -> brak danych)", _NUM_FMT_M, _NUM_FMT_M, isinstance(_guard_sum_formula("Ściany", "N", 4, wall_end), str)),
        ("Suma nowych ścian [m] (formuła / wartość)", expected_formulas.get("Podsumowanie!B17", _guard_sum_formula("Ściany", "O", 4, wall_end)), s.total_added_wall_length_m, "IF(COUNT<COUNTA -> brak danych)", _NUM_FMT_M, _NUM_FMT_M, isinstance(_guard_sum_formula("Ściany", "O", 4, wall_end), str)),
        ("Ostrzeżenia konstrukcyjne (łącznie / krytyczne)", s.structural_warning_count, s.critical_warning_count, WALL_STRUCTURAL_DISCLAIMER, _NUM_FMT_INT, _NUM_FMT_INT, False),
    ]
    for offset, (label, v1, v2, note, fmt_b, fmt_c, b_is_formula) in enumerate(summary_rows):
        row_i = 4 + offset
        _set_text(ws_sum.cell(row_i, 1), label)
        if b_is_formula:
            ws_sum.cell(row_i, 2).value = v1
            ws_sum.cell(row_i, 2).number_format = fmt_b or _NUM_FMT_M2
        elif fmt_b is not None:
            _set_numeric_or_missing(ws_sum.cell(row_i, 2), v1, fmt_b)
        else:
            _set_text(ws_sum.cell(row_i, 2), str(v1))
        if fmt_c is not None:
            _set_numeric_or_missing(ws_sum.cell(row_i, 3), v2, fmt_c)
        else:
            _set_text(ws_sum.cell(row_i, 3), str(v2))
        _set_text(ws_sum.cell(row_i, 4), note)

    if diff.coordinate_frame_warning:
        warn_row = 4 + len(summary_rows)
        _set_text(ws_sum.cell(warn_row, 1), "Ostrzeżenie układu współrzędnych")
        _set_text(ws_sum.cell(warn_row, 2), diff.coordinate_frame_warning)
    _auto_widths(ws_sum, [44, 24, 24, 56])

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_", suffix=".xlsx", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        wb.save(str(tmp_path))
        wb.close()
        result = verify_diff_xlsx(tmp_path, diff)
        if not result.is_valid:
            raise DiffXlsxVerificationError(result)
        os.replace(tmp_path, out)
        return DiffXlsxVerificationResult(
            path=out,
            sheet_names=result.sheet_names,
            room_row_count=result.room_row_count,
            wall_row_count=result.wall_row_count,
            opening_row_count=result.opening_row_count,
            warning_row_count=result.warning_row_count,
            formula_count=result.formula_count,
            all_sheets_have_draft_notice=result.all_sheets_have_draft_notice,
            unexpected_formulas=result.unexpected_formulas,
            unsafe_text_cells=result.unsafe_text_cells,
            failure_reasons=(),
        )
    except BaseException:
        wb.close()
        tmp_path.unlink(missing_ok=True)
        raise


def _draw_hatched_polygon(
    img: Image.Image,
    ext_pts: list[tuple[float, float]],
    holes_pts: list[list[tuple[float, float]]],
    *,
    fill: tuple[int, int, int],
    outline: tuple[int, int, int],
    hatch: str = "none",
    width: int = 2,
) -> None:
    """Composite a polygon with optional interior holes and B&W-readable hatch pattern."""
    mask = Image.new("L", img.size, 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.polygon(ext_pts, fill=255)
    for hpts in holes_pts:
        if len(hpts) >= 3:
            mdraw.polygon(hpts, fill=0)

    overlay = Image.new("RGB", img.size, fill)
    odraw = ImageDraw.Draw(overlay)
    if hatch in ("diagonal", "cross"):
        w, h = img.size
        step = 10
        for offset in range(-h, w + h, step):
            odraw.line([(offset, 0), (offset + h, h)], fill=outline, width=1)
        if hatch == "cross":
            for offset in range(-h, w + h, step):
                odraw.line([(offset, h), (offset + h, 0)], fill=outline, width=1)

    img.paste(overlay, (0, 0), mask)
    draw = ImageDraw.Draw(img)
    if hatch == "diagonal":
        # Dashed outline segments for demolished elements (visible in B&W print).
        for i in range(len(ext_pts)):
            a = ext_pts[i]
            b = ext_pts[(i + 1) % len(ext_pts)]
            dist = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
            steps = max(1, int(dist // 10))
            for s in range(0, steps, 2):
                t0 = s / steps
                t1 = min(1.0, (s + 1) / steps)
                p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
                p1 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
                draw.line([p0, p1], fill=outline, width=width)
    else:
        draw.line([*ext_pts, ext_pts[0]], fill=outline, width=width)
    for hpts in holes_pts:
        if len(hpts) >= 3:
            draw.line([*hpts, hpts[0]], fill=outline, width=max(1, width - 1))


def _load_preview_font(size: int = 12) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a Unicode TTF font supporting Polish diacritics for Pillow preview banners."""
    for regular, bold in _candidate_font_pairs():
        for candidate in (bold, regular):
            if candidate is not None and candidate.is_file():
                try:
                    return ImageFont.truetype(str(candidate), size=size)
                except OSError:
                    continue
    return ImageFont.load_default()


def _render_diff_preview_png(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    view_mode: DiffViewMode,
    width_px: int = 1000,
) -> bytes:
    """Render a deterministic B&W-readable 2D preview PNG from DiffSceneDTO using Pillow only."""
    scene = build_diff_scene(diff, baseline, target, view_mode=view_mode)
    vb = scene.viewbox
    vb_w = max(vb.width, 1.0)
    vb_h = max(vb.height, 1.0)
    scale = width_px / vb_w
    height_px = max(280, min(1100, round(vb_h * scale)))
    if vb_h * scale > 1100:
        scale = 1100 / vb_h
        width_px = max(280, round(vb_w * scale))

    banner_h = 34

    def _pt(x_svg: float, y_svg: float) -> tuple[float, float]:
        return ((x_svg - vb.x) * scale, banner_h + (y_svg - vb.y) * scale)

    img = Image.new("RGB", (width_px, height_px + banner_h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    mode_label = "WYBURZENIA" if view_mode == DiffViewMode.DEMOLITION else "NOWE ELEMENTY"
    banner_font = _load_preview_font(size=12)
    draw.rectangle([0, 0, width_px, banner_h], fill=(241, 245, 249), outline=(203, 213, 225))
    draw.text(
        (10, 9),
        f"{mode_label} | {DRAFT_DOCUMENT_NOTICE} | {FLOOR_PLAN_PREVIEW_NOTICE}",
        fill=(15, 23, 42),
        font=banner_font,
    )

    for room in scene.rooms:
        ext_pts = [_pt(p.x, p.y) for p in room.polygon_svg.exterior]
        holes_pts = [[_pt(p.x, p.y) for p in h] for h in room.polygon_svg.holes]
        if len(ext_pts) >= 3:
            fill = (248, 250, 252)
            if room.change_kind == ChangeKind.REMOVED:
                fill = (254, 242, 242)
            elif room.change_kind == ChangeKind.ADDED:
                fill = (240, 253, 244)
            elif room.change_kind == ChangeKind.MODIFIED:
                fill = (255, 251, 235)
            _draw_hatched_polygon(img, ext_pts, holes_pts, fill=fill, outline=(100, 116, 139), width=1)

    for wall in scene.walls:
        if wall.layer_kind == "demolished":
            fill, outline, hatch = (254, 202, 202), (185, 28, 28), "diagonal"
        elif wall.layer_kind == "added":
            fill, outline, hatch = (187, 247, 208), (21, 128, 61), "cross"
        else:
            fill, outline, hatch = (203, 213, 225), (71, 85, 105), "none"
        if wall.polygon_svg is not None and len(wall.polygon_svg.exterior) >= 3:
            ext_pts = [_pt(p.x, p.y) for p in wall.polygon_svg.exterior]
            holes_pts = [[_pt(p.x, p.y) for p in h] for h in wall.polygon_svg.holes]
            _draw_hatched_polygon(img, ext_pts, holes_pts, fill=fill, outline=outline, hatch=hatch, width=2)
        elif wall.axis_start_svg is not None and wall.axis_end_svg is not None:
            draw.line(
                [_pt(wall.axis_start_svg.x, wall.axis_start_svg.y), _pt(wall.axis_end_svg.x, wall.axis_end_svg.y)],
                fill=outline,
                width=4,
            )

    draw = ImageDraw.Draw(img)
    for op in scene.openings:
        col = (71, 85, 105)
        if op.change_kind.value in ("removed", "bricked_up"):
            col = (185, 28, 28)
        elif op.change_kind.value in ("added", "pierced"):
            col = (21, 128, 61)
        elif op.change_kind.value == "modified":
            col = (180, 83, 9)
        draw.line([_pt(op.start_svg.x, op.start_svg.y), _pt(op.end_svg.x, op.end_svg.y)], fill=col, width=5)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def verify_diff_docx(path: Path, diff: ApartmentDiff) -> DiffDocxVerificationResult:
    """Reopen and audit a differential DOCX document against canonical notice and row counts."""
    docx, _, _, _ = _require_python_docx()
    document = docx.Document(str(path))
    reasons: list[str] = []

    hdr_text = " ".join(p.text for s in document.sections for p in s.header.paragraphs)
    ftr_text = " ".join(p.text for s in document.sections for p in s.footer.paragraphs)
    body_text = "\n".join(p.text for p in document.paragraphs)
    table_text = "\n".join(
        cell.text for tbl in document.tables for row in tbl.rows for cell in row.cells
    )
    all_text = f"{body_text}\n{table_text}"

    has_hdr = DRAFT_DOCUMENT_NOTICE in hdr_text
    has_ftr = DRAFT_DOCUMENT_NOTICE in ftr_text
    b_pid = sanitize_xml_text(diff.baseline_project_id)
    t_pid = sanitize_xml_text(diff.target_project_id)
    has_pid = (b_pid in all_text) and (t_pid in all_text)
    has_geo = "Powierzchnia geometryczna podłogi [m²]" in all_text
    has_norm = "PN-ISO 9836" in all_text and "PN-70/B-02365" in all_text
    has_sig = SIGNATURE_LINE in all_text
    image_count = len(document.inline_shapes)

    if not has_hdr:
        reasons.append("Brak klauzuli roboczej w nagłówku DOCX.")
    if not has_ftr:
        reasons.append("Brak klauzuli roboczej w stopce DOCX.")
    if not has_pid:
        reasons.append("Brak identyfikatora projektu bazowego lub docelowego w treści DOCX.")
    if not has_geo:
        reasons.append("Brak jawnej etykiety 'Powierzchnia geometryczna podłogi [m²]'.")
    if not has_norm:
        reasons.append("Brak przypisu o normach PN-ISO 9836 / PN-70/B-02365.")
    if not has_sig:
        reasons.append("Brak pustych linii na odręczny podpis w protokole DOCX.")
    if image_count < 2:
        reasons.append(f"Brak osadzonych rzutów poglądowych wyburzeń/nowych elementów (znaleziono {image_count}).")

    def _tbl_data_rows(idx: int) -> int:
        if len(document.tables) <= idx:
            return 0
        return max(0, len(document.tables[idx].rows) - 1)

    warn_rows = _tbl_data_rows(1)
    room_rows = _tbl_data_rows(2)
    wall_rows = _tbl_data_rows(3)
    op_rows = _tbl_data_rows(4)

    if warn_rows != len(diff.structural_warnings):
        reasons.append(f"Niezgodna liczba ostrzeżeń w tabeli DOCX ({warn_rows} != {len(diff.structural_warnings)}).")
    if room_rows != len(diff.rooms):
        reasons.append(f"Niezgodna liczba pokoi w tabeli DOCX ({room_rows} != {len(diff.rooms)}).")
    if wall_rows != len(diff.walls):
        reasons.append(f"Niezgodna liczba ścian w tabeli DOCX ({wall_rows} != {len(diff.walls)}).")
    if op_rows != len(diff.openings):
        reasons.append(f"Niezgodna liczba otworów w tabeli DOCX ({op_rows} != {len(diff.openings)}).")

    return DiffDocxVerificationResult(
        path=path,
        has_header_draft_notice=has_hdr,
        has_footer_draft_notice=has_ftr,
        has_project_id=has_pid,
        has_geometric_area_label=has_geo,
        has_norm_disclaimer=has_norm,
        has_blank_signature_line=has_sig,
        image_count=image_count,
        room_row_count=room_rows,
        wall_row_count=wall_rows,
        opening_row_count=op_rows,
        warning_row_count=warn_rows,
        failure_reasons=tuple(reasons),
    )


def export_diff_docx(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    output_path: Path | str,
) -> DiffDocxVerificationResult:
    """Export a differential inventory DOCX report with embedded B&W-readable previews and audit."""
    validate_diff_matches_apartments(diff, baseline, target)
    docx, WD_ALIGN_PARAGRAPH, Cm, Pt = _require_python_docx()
    document = docx.Document()

    for section in document.sections:
        hp = section.header.paragraphs[0]
        hp.text = sanitize_xml_text(DRAFT_DOCUMENT_NOTICE)
        hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fp = section.footer.paragraphs[0]
        fp.text = sanitize_xml_text(f"{DRAFT_DOCUMENT_NOTICE} | Dokument roboczy – bez podpisów i pieczątek")
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER

    document.add_heading("Raport różnic inwentaryzacyjnych", level=1)
    p_notice = document.add_paragraph(sanitize_xml_text(DRAFT_DOCUMENT_NOTICE))
    if p_notice.runs:
        p_notice.runs[0].bold = True

    b_state_pl = STATE_LABELS_PL.get(diff.baseline_state, diff.baseline_state.value)
    t_state_pl = STATE_LABELS_PL.get(diff.target_state, diff.target_state.value)
    document.add_paragraph(
        sanitize_xml_text(
            f"Stan bazowy: {diff.baseline_project_id} ({b_state_pl}) — {diff.baseline_name}\n"
            f"Stan docelowy: {diff.target_project_id} ({t_state_pl}) — {diff.target_name}\n"
            f"Tryb dopasowania: {diff.options.mode.value} | "
            f"Tolerancja: {format_pl_number(diff.options.tolerance_m, 3)} m | "
            f"Sparowano geometrycznie: {diff.summary.geometry_matched_count}"
        )
    )
    if diff.coordinate_frame_warning:
        wp = document.add_paragraph(sanitize_xml_text(diff.coordinate_frame_warning))
        if wp.runs:
            wp.runs[0].bold = True

    # Table 0: Summary metrics
    document.add_heading("Podsumowanie metryk", level=2)
    s = diff.summary
    t_sum = document.add_table(rows=1, cols=4)
    for i, h in enumerate(("Metryka", "Baza", "Cel", "Różnica")):
        t_sum.rows[0].cells[i].text = h
    for label, vb, vt, vd in (
        ("Powierzchnia geometryczna podłogi [m²]", _fmt_num(s.total_floor_area_m2.baseline, "m²"), _fmt_num(s.total_floor_area_m2.target, "m²"), _fmt_signed(s.total_floor_area_m2.delta, "m²")),
        ("Kubatura pomieszczeń [m³]", _fmt_num(s.total_volume_m3.baseline, "m³"), _fmt_num(s.total_volume_m3.target, "m³"), _fmt_signed(s.total_volume_m3.delta, "m³")),
        ("Powierzchnia ścian brutto [m²]", _fmt_num(s.total_gross_wall_surface_m2.baseline, "m²"), _fmt_num(s.total_gross_wall_surface_m2.target, "m²"), _fmt_signed(s.total_gross_wall_surface_m2.delta, "m²")),
        ("Powierzchnia otworów [m²]", _fmt_num(s.total_openings_area_m2.baseline, "m²"), _fmt_num(s.total_openings_area_m2.target, "m²"), _fmt_signed(s.total_openings_area_m2.delta, "m²")),
        ("Powierzchnia ścian netto [m²]", _fmt_num(s.total_net_wall_surface_m2.baseline, "m²"), _fmt_num(s.total_net_wall_surface_m2.target, "m²"), _fmt_signed(s.total_net_wall_surface_m2.delta, "m²")),
        ("Wyburzenia ścian (pow. / dł.)", "—", "—", f"{_fmt_num(s.total_demolished_wall_area_m2, 'm²')} / {_fmt_num(s.total_demolished_wall_length_m, 'm')}"),
        ("Nowe ściany (pow. / dł.)", "—", "—", f"{_fmt_num(s.total_added_wall_area_m2, 'm²')} / {_fmt_num(s.total_added_wall_length_m, 'm')}"),
    ):
        row = t_sum.add_row().cells
        row[0].text, row[1].text, row[2].text, row[3].text = (sanitize_xml_text(x) for x in (label, vb, vt, vd))
    document.add_paragraph(sanitize_xml_text(GEOMETRIC_AREA_NOTE))

    # Table 1: Structural warnings
    document.add_heading("Ryzyka i ostrzeżenia konstrukcyjne", level=2)
    document.add_paragraph(sanitize_xml_text(WALL_STRUCTURAL_DISCLAIMER))
    t_warn = document.add_table(rows=1, cols=4)
    for i, h in enumerate(("Poziom", "Kod", "Element", "Komunikat")):
        t_warn.rows[0].cells[i].text = h
    for warn in diff.structural_warnings:
        row = t_warn.add_row().cells
        row[0].text = sanitize_xml_text(DIFF_WARNING_SEVERITY_LABELS_PL[warn.severity])
        row[1].text = sanitize_xml_text(warn.code)
        row[2].text = sanitize_xml_text(warn.element_id)
        row[3].text = sanitize_xml_text(warn.message_pl)

    # Table 2: Rooms (shows rename baseline -> target)
    document.add_heading("Zmiany pomieszczeń", level=2)
    t_rooms = document.add_table(rows=1, cols=5)
    for i, h in enumerate(("Pomieszczenie", "Status", "Dopasowanie", "Pow. baza → cel", "Δ pow.")):
        t_rooms.rows[0].cells[i].text = h
    for rd in diff.rooms:
        row = t_rooms.add_row().cells
        if rd.baseline_name and rd.target_name and rd.baseline_name != rd.target_name:
            rname = f"{rd.baseline_name} → {rd.target_name}"
        else:
            rname = rd.target_name or rd.baseline_name or rd.diff_id
        row[0].text = sanitize_xml_text(rname)
        row[1].text = DIFF_CHANGE_LABELS_PL[rd.change_kind]
        row[2].text = MATCH_METHOD_LABELS_PL[rd.matched_by]
        row[3].text = f"{_fmt_num(rd.area_m2.baseline, 'm²')} → {_fmt_num(rd.area_m2.target, 'm²')}"
        row[4].text = _fmt_signed(rd.area_m2.delta, "m²")

    # Table 3: Walls (includes structural_type baseline -> target and warning codes)
    document.add_heading("Zmiany ścian", level=2)
    t_walls = document.add_table(rows=1, cols=7)
    for i, h in enumerate(("Ściana", "Status", "Dopas.", "Typ konstrukcyjny", "Grub. / szczelina", "Wyb. / Nowe [m²]", "Ostrzeżenia")):
        t_walls.rows[0].cells[i].text = h
    for wd in diff.walls:
        row = t_walls.add_row().cells
        if (
            wd.baseline_structural_type
            and wd.target_structural_type
            and wd.baseline_structural_type != wd.target_structural_type
        ):
            st_txt = (
                f"{STRUCTURAL_TYPE_LABELS_PL[wd.baseline_structural_type]}"
                f" → {STRUCTURAL_TYPE_LABELS_PL[wd.target_structural_type]}"
            )
        else:
            st = wd.target_structural_type or wd.baseline_structural_type
            st_txt = STRUCTURAL_TYPE_LABELS_PL[st] if st else MISSING_VALUE_LABEL
        row[0].text = sanitize_xml_text(wd.target_id or wd.baseline_id or wd.diff_id)
        row[1].text = DIFF_CHANGE_LABELS_PL[wd.change_kind]
        row[2].text = MATCH_METHOD_LABELS_PL[wd.matched_by]
        row[3].text = sanitize_xml_text(st_txt)
        row[4].text = f"{_fmt_num(wd.thickness_m.baseline)}→{_fmt_num(wd.thickness_m.target)} m (geom: {_fmt_num(wd.measured_gap_m.baseline)}→{_fmt_num(wd.measured_gap_m.target)})"
        row[5].text = f"{_fmt_num(wd.geometry_diff.demolished_area_m2)} / {_fmt_num(wd.geometry_diff.added_area_m2)}"
        row[6].text = sanitize_xml_text(", ".join(wd.structural_warning_codes) if wd.structural_warning_codes else "—")

    # Table 4: Openings
    document.add_heading("Zmiany otworów", level=2)
    t_ops = document.add_table(rows=1, cols=4)
    for i, h in enumerate(("Otwór", "Status", "Dopasowanie", "Szer. baza → cel")):
        t_ops.rows[0].cells[i].text = h
    for od in diff.openings:
        row = t_ops.add_row().cells
        row[0].text = sanitize_xml_text(od.target_id or od.baseline_id or od.diff_id)
        row[1].text = DIFF_OPENING_LABELS_PL[od.change_kind]
        row[2].text = MATCH_METHOD_LABELS_PL[od.matched_by]
        row[3].text = f"{_fmt_num(od.width_m.baseline, 'm')} → {_fmt_num(od.width_m.target, 'm')}"

    # Embedded 2D preview plans (hatched + B&W readable + draft notice)
    document.add_heading("Rzuty poglądowe", level=2)
    for mode, caption in (
        (DiffViewMode.DEMOLITION, f"Rzut wyburzeń ({FLOOR_PLAN_PREVIEW_NOTICE})"),
        (DiffViewMode.NEW_ELEMENTS, f"Rzut nowych elementów ({FLOOR_PLAN_PREVIEW_NOTICE})"),
    ):
        document.add_paragraph(caption)
        png_bytes = _render_diff_preview_png(diff, baseline, target, mode)
        document.add_picture(io.BytesIO(png_bytes), width=Cm(15.5))

    # Blank signature lines only (zero fake signatures/stamps/licenses)
    document.add_heading("Potwierdzenie weryfikacji (do wypełnienia ręcznie)", level=2)
    p_sig = document.add_paragraph(
        f"Data: {SIGNATURE_LINE}\n\n"
        f"Osoba sporządzająca (podpis): {SIGNATURE_LINE}\n\n"
        f"Weryfikacja konstrukcyjna (podpis): {SIGNATURE_LINE}"
    )
    for run in p_sig.runs:
        run.font.size = Pt(9)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_", suffix=".docx", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        document.save(str(tmp_path))
        result = verify_diff_docx(tmp_path, diff)
        if not result.is_valid:
            raise DiffDocxVerificationError(result)
        os.replace(tmp_path, out)
        return DiffDocxVerificationResult(
            path=out,
            has_header_draft_notice=result.has_header_draft_notice,
            has_footer_draft_notice=result.has_footer_draft_notice,
            has_project_id=result.has_project_id,
            has_geometric_area_label=result.has_geometric_area_label,
            has_norm_disclaimer=result.has_norm_disclaimer,
            has_blank_signature_line=result.has_blank_signature_line,
            image_count=result.image_count,
            room_row_count=result.room_row_count,
            wall_row_count=result.wall_row_count,
            opening_row_count=result.opening_row_count,
            warning_row_count=result.warning_row_count,
            failure_reasons=(),
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
