"""Deterministic XLSX documentation export with completeness-guarded formulas and verification (v0.6 – TASK 006A).

Safety guarantees:
- Optional `[docs]` dependency (`openpyxl`) is imported lazily; missing package raises
  ``DocsDependencyError`` with installation instructions without breaking core/editor startup.
- Every worksheet carries ``DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`` on row 1 (survives single-sheet printing).
- Missing values (``None``) are written as literal ``brak danych``, never ``0``.
- Summary formulas guard completeness with ``IF(COUNT(...)<COUNTA(...),"brak danych",SUM(...))``
  so Excel never presents zeros or partial sums as complete totals.
- Every text cell passes through ``sanitize_excel_text`` and sets ``data_type="s"`` to prevent
  spreadsheet formula injection and illegal XML control characters.
- Atomic write + mandatory ``verify_xlsx()`` post-export audit.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scan2plan.documentation import (
    ELEMENT_KIND_LABELS_PL,
    GEOMETRIC_AREA_NOTE,
    MISSING_VALUE_LABEL,
    OPENING_TYPE_LABELS_PL,
    SEVERITY_LABELS_PL,
    SOURCE_LABELS_PL,
    STATE_LABELS_PL,
    STATUS_LABELS_PL,
    STRUCTURAL_TYPE_LABELS_PL,
    SWING_LABELS_PL,
    WALL_STRUCTURAL_DISCLAIMER,
    DocsDependencyError,
    DocumentationContext,
    DocumentationDossier,
    build_documentation_context,
    is_formula_injection_risk,
    missing_text,
    sanitize_excel_text,
)
from scan2plan.models import Apartment, RoomMetrics, WallMetrics

REQUIRED_XLSX_SHEETS: tuple[str, ...] = (
    "Podsumowanie",
    "Pomieszczenia",
    "Ściany",
    "Otwory",
    "Walidacja i braki",
    "Zdjęcia",
)

_NUM_FMT_M2 = "0.00"
_NUM_FMT_M = "0.00"
_NUM_FMT_M3 = "0.00"
_NUM_FMT_INT = "0"


def _require_openpyxl() -> tuple[Any, Any, Any, Any, Any]:
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError as exc:
        raise DocsDependencyError(
            "Brak opcjonalnej paczki 'openpyxl' wymaganej do eksportu XLSX. "
            "Zainstaluj grupę [docs]: pip install -e '.[docs]'."
        ) from exc
    return openpyxl, Alignment, Font, PatternFill, openpyxl.utils.get_column_letter


class XlsxVerificationError(RuntimeError):
    """Raised when a generated XLSX workbook fails post-export integrity checks."""

    def __init__(self, result: XlsxVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik XLSX nie przeszedł kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class XlsxVerificationResult:
    """Result of reopening and auditing a generated XLSX workbook."""

    path: Path
    sheet_names: tuple[str, ...]
    room_row_count: int
    wall_row_count: int
    opening_row_count: int
    photo_row_count: int
    formula_count: int
    all_sheets_have_draft_notice: bool
    has_geometric_area_label: bool
    unexpected_formulas: tuple[str, ...]
    unsafe_text_cells: tuple[str, ...]
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _set_text(cell: Any, value: str | None) -> None:
    safe = sanitize_excel_text(value)
    cell.value = safe
    cell.data_type = "s"
    if safe.startswith("'"):
        cell.number_format = "@"


def _set_numeric_or_missing(cell: Any, value: float | int | None, num_format: str) -> None:
    if value is None:
        _set_text(cell, MISSING_VALUE_LABEL)
        return
    if isinstance(value, bool):
        raise ValueError("Wartość logiczna nie może być zapisana jako liczba pomiarowa.")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Wartość liczbowa musi być skończona.")
    cell.value = value
    cell.number_format = num_format


def _set_formula(
    cell: Any,
    formula: str,
    num_format: str | None = None,
    *,
    registry: set[tuple[str, str]] | None = None,
) -> None:
    cell.value = formula
    if num_format is not None:
        cell.number_format = num_format
    if registry is not None:
        registry.add((cell.parent.title, cell.coordinate))


def _style_notice_banner(ws: Any, notice: str, max_col: int, styles: dict[str, Any]) -> None:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    cell = ws.cell(row=1, column=1)
    _set_text(cell, notice)
    cell.font = styles["banner_font"]
    cell.fill = styles["banner_fill"]
    cell.alignment = styles["left_center"]
    ws.row_dimensions[1].height = 22


def _style_note_row(ws: Any, text: str, max_col: int, styles: dict[str, Any], row: int = 2) -> None:
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=max_col)
    cell = ws.cell(row=row, column=1)
    _set_text(cell, text)
    cell.font = styles["note_font"]
    cell.alignment = styles["left_wrap"]
    ws.row_dimensions[row].height = 20


def _write_header_row(ws: Any, row: int, headers: list[str], styles: dict[str, Any]) -> None:
    for col_idx, title in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col_idx)
        _set_text(cell, title)
        cell.font = styles["header_font"]
        cell.fill = styles["header_fill"]
        cell.alignment = styles["header_align"]
    ws.row_dimensions[row].height = 26


def _apply_column_widths(ws: Any, widths: list[float], get_column_letter: Any) -> None:
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width


def _configure_print(ws: Any, *, title_rows: str = "1:4") -> None:
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = title_rows


_SUMMARY_INFO_ROW_COUNT: int = 18
_OPENING_DOUBLE_COUNT_NOTE: str = (
    "Uwaga: otwory wewnętrzne na ścianach wspólnych liczone są dla każdego przyległego "
    "pomieszczenia (w arkuszu 'Otwory' każdy otwór fizyczny występuje raz)."
)


def _expected_formula_map(ctx: DocumentationContext) -> dict[tuple[str, str], str]:
    """Deterministically build the complete allow-list of authorized formula cells and expressions."""
    expected: dict[tuple[str, str], str] = {}
    rooms_first = 5
    rooms_last = rooms_first + len(ctx.metrics.rooms) - 1
    for offset in range(len(ctx.metrics.rooms)):
        r = rooms_first + offset
        expected[("Pomieszczenia", f"F{r}")] = f'=IF(ISNUMBER(E{r}),C{r}*E{r},"{MISSING_VALUE_LABEL}")'
        expected[("Pomieszczenia", f"G{r}")] = f'=IF(ISNUMBER(E{r}),D{r}*E{r},"{MISSING_VALUE_LABEL}")'
        expected[("Pomieszczenia", f"I{r}")] = (
            f'=IF(AND(ISNUMBER(G{r}),ISNUMBER(H{r})),G{r}-H{r},"{MISSING_VALUE_LABEL}")'
        )
    r_total = rooms_last + 1
    expected[("Pomieszczenia", f"C{r_total}")] = _area_sum_formula("", "A", "C", rooms_first, rooms_last)
    expected[("Pomieszczenia", f"D{r_total}")] = _area_sum_formula("", "A", "D", rooms_first, rooms_last)
    expected[("Pomieszczenia", f"F{r_total}")] = _completeness_sum_formula("", "A", "F", rooms_first, rooms_last)
    expected[("Pomieszczenia", f"G{r_total}")] = _completeness_sum_formula("", "A", "G", rooms_first, rooms_last)
    expected[("Pomieszczenia", f"H{r_total}")] = _completeness_sum_formula("", "A", "H", rooms_first, rooms_last)
    expected[("Pomieszczenia", f"I{r_total}")] = _completeness_sum_formula("", "A", "I", rooms_first, rooms_last)
    if rooms_last >= rooms_first:
        expected[("Pomieszczenia", f"J{r_total}")] = f"=SUM(J{rooms_first}:J{rooms_last})"

    if ctx.apartment.openings:
        op_first = 5
        op_last = op_first + len(ctx.apartment.openings) - 1
        for offset in range(len(ctx.apartment.openings)):
            r = op_first + offset
            expected[("Otwory", f"J{r}")] = f'=IF(ISNUMBER(H{r}),G{r}*H{r},"{MISSING_VALUE_LABEL}")'
        expected[("Otwory", f"J{op_last + 1}")] = _completeness_sum_formula("", "A", "J", op_first, op_last)

    sum_start = 5 + _SUMMARY_INFO_ROW_COUNT + 2  # blank row + header row
    expected[("Podsumowanie", f"B{sum_start}")] = (
        f"=COUNTA('Pomieszczenia'!A{rooms_first}:A{rooms_last})" if rooms_last >= rooms_first else "=0"
    )
    expected[("Podsumowanie", f"B{sum_start + 4}")] = _area_sum_formula(
        "'Pomieszczenia'!", "A", "C", rooms_first, rooms_last
    )
    expected[("Podsumowanie", f"B{sum_start + 5}")] = _completeness_sum_formula(
        "'Pomieszczenia'!", "A", "F", rooms_first, rooms_last
    )
    expected[("Podsumowanie", f"B{sum_start + 6}")] = _completeness_sum_formula(
        "'Pomieszczenia'!", "A", "G", rooms_first, rooms_last
    )
    expected[("Podsumowanie", f"B{sum_start + 7}")] = _completeness_sum_formula(
        "'Pomieszczenia'!", "A", "H", rooms_first, rooms_last
    )
    expected[("Podsumowanie", f"B{sum_start + 8}")] = _completeness_sum_formula(
        "'Pomieszczenia'!", "A", "I", rooms_first, rooms_last
    )
    return expected


def _completeness_sum_formula(
    sheet_prefix: str,
    key_col: str,
    val_col: str,
    first_row: int,
    last_row: int,
) -> str:
    if last_row < first_row:
        return f'="{MISSING_VALUE_LABEL}"'
    return (
        f'=IF(OR(COUNTA({sheet_prefix}{key_col}{first_row}:{key_col}{last_row})=0,'
        f'COUNT({sheet_prefix}{val_col}{first_row}:{val_col}{last_row})<'
        f'COUNTA({sheet_prefix}{key_col}{first_row}:{key_col}{last_row})),'
        f'"{MISSING_VALUE_LABEL}",SUM({sheet_prefix}{val_col}{first_row}:{val_col}{last_row}))'
    )


def _area_sum_formula(
    sheet_prefix: str,
    key_col: str,
    val_col: str,
    first_row: int,
    last_row: int,
) -> str:
    if last_row < first_row:
        return f'="{MISSING_VALUE_LABEL}"'
    return (
        f'=IF(COUNTA({sheet_prefix}{key_col}{first_row}:{key_col}{last_row})=0,'
        f'"{MISSING_VALUE_LABEL}",SUM({sheet_prefix}{val_col}{first_row}:{val_col}{last_row}))'
    )


def _build_rooms_sheet(
    ws: Any,
    ctx: DocumentationContext,
    styles: dict[str, Any],
    get_column_letter: Any,
    formula_cells: set[tuple[str, str]],
) -> tuple[int, int]:
    headers = [
        "ID pomieszczenia",
        "Nazwa pomieszczenia",
        "Powierzchnia geometryczna podłogi [m²]",
        "Obwód [m]",
        "Wysokość [m]",
        "Kubatura [m³]",
        "Pow. ścian brutto [m²]",
        "Pow. otworów [m²]",
        "Pow. ścian netto [m²]",
        "Liczba otworów",
        "Liczba wierzchołków",
        "Źródło wysokości",
        "Status wysokości",
        "Niepewność wys. [m]",
    ]
    _style_notice_banner(ws, ctx.draft_notice, len(headers), styles)
    _style_note_row(
        ws,
        f"{ctx.geometric_area_note} {_OPENING_DOUBLE_COUNT_NOTE}",
        len(headers),
        styles,
        row=2,
    )
    ws.row_dimensions[2].height = 28
    _write_header_row(ws, 4, headers, styles)
    ws.freeze_panes = "A5"

    room_map = {r.id: r for r in ctx.apartment.rooms}
    first_row = 5
    row = first_row
    for rm in ctx.metrics.rooms:
        assert isinstance(rm, RoomMetrics)
        room = room_map[rm.room_id]
        _set_text(ws.cell(row=row, column=1), rm.room_id)
        _set_text(ws.cell(row=row, column=2), rm.room_name)
        _set_numeric_or_missing(ws.cell(row=row, column=3), rm.area_m2, _NUM_FMT_M2)
        _set_numeric_or_missing(ws.cell(row=row, column=4), rm.perimeter_m, _NUM_FMT_M)
        _set_numeric_or_missing(ws.cell(row=row, column=5), rm.height_m, _NUM_FMT_M)
        _set_formula(
            ws.cell(row=row, column=6),
            f'=IF(ISNUMBER(E{row}),C{row}*E{row},"{MISSING_VALUE_LABEL}")',
            _NUM_FMT_M3,
            registry=formula_cells,
        )
        _set_formula(
            ws.cell(row=row, column=7),
            f'=IF(ISNUMBER(E{row}),D{row}*E{row},"{MISSING_VALUE_LABEL}")',
            _NUM_FMT_M2,
            registry=formula_cells,
        )
        _set_numeric_or_missing(ws.cell(row=row, column=8), rm.openings_area_m2, _NUM_FMT_M2)
        _set_formula(
            ws.cell(row=row, column=9),
            f'=IF(AND(ISNUMBER(G{row}),ISNUMBER(H{row})),G{row}-H{row},"{MISSING_VALUE_LABEL}")',
            _NUM_FMT_M2,
            registry=formula_cells,
        )
        _set_numeric_or_missing(ws.cell(row=row, column=10), rm.opening_count, _NUM_FMT_INT)
        _set_numeric_or_missing(ws.cell(row=row, column=11), rm.vertex_count, _NUM_FMT_INT)
        height_src = SOURCE_LABELS_PL[room.height_source] if room.height_source is not None else MISSING_VALUE_LABEL
        _set_text(ws.cell(row=row, column=12), height_src)
        _set_text(ws.cell(row=row, column=13), STATUS_LABELS_PL[room.height_status])
        _set_numeric_or_missing(ws.cell(row=row, column=14), room.height_uncertainty_m, _NUM_FMT_M)
        row += 1

    last_row = row - 1
    total_row = row
    _set_text(ws.cell(row=total_row, column=1), "RAZEM")
    _set_text(ws.cell(row=total_row, column=2), f"Pomieszczeń: {len(ctx.metrics.rooms)}")
    _set_formula(
        ws.cell(row=total_row, column=3),
        _area_sum_formula("", "A", "C", first_row, last_row),
        _NUM_FMT_M2,
        registry=formula_cells,
    )
    _set_formula(
        ws.cell(row=total_row, column=4),
        _area_sum_formula("", "A", "D", first_row, last_row),
        _NUM_FMT_M,
        registry=formula_cells,
    )
    _set_text(ws.cell(row=total_row, column=5), "—")
    _set_formula(
        ws.cell(row=total_row, column=6),
        _completeness_sum_formula("", "A", "F", first_row, last_row),
        _NUM_FMT_M3,
        registry=formula_cells,
    )
    _set_formula(
        ws.cell(row=total_row, column=7),
        _completeness_sum_formula("", "A", "G", first_row, last_row),
        _NUM_FMT_M2,
        registry=formula_cells,
    )
    _set_formula(
        ws.cell(row=total_row, column=8),
        _completeness_sum_formula("", "A", "H", first_row, last_row),
        _NUM_FMT_M2,
        registry=formula_cells,
    )
    _set_formula(
        ws.cell(row=total_row, column=9),
        _completeness_sum_formula("", "A", "I", first_row, last_row),
        _NUM_FMT_M2,
        registry=formula_cells,
    )
    if last_row >= first_row:
        _set_formula(
            ws.cell(row=total_row, column=10),
            f"=SUM(J{first_row}:J{last_row})",
            _NUM_FMT_INT,
            registry=formula_cells,
        )
    else:
        _set_numeric_or_missing(ws.cell(row=total_row, column=10), 0, _NUM_FMT_INT)

    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=total_row, column=col_idx)
        c.font = styles["total_font"]
        c.fill = styles["total_fill"]

    _apply_column_widths(ws, [20, 24, 24, 13, 14, 14, 18, 17, 18, 14, 14, 22, 22, 16], get_column_letter)
    _configure_print(ws)
    return first_row, last_row


def _build_walls_sheet(
    ws: Any,
    ctx: DocumentationContext,
    styles: dict[str, Any],
    get_column_letter: Any,
) -> None:
    headers = [
        "ID ściany",
        "Odcinki (lico)",
        "Typ konstrukcyjny",
        "Grubość deklarowana [m]",
        "Zmierzona szczelina [m]",
        "Min szczelina [m]",
        "Maks szczelina [m]",
        "Długość osi [m]",
        "Pow. rzutu [m²]",
        "Wspólna",
        "Źródło",
        "Status",
    ]
    _style_notice_banner(ws, ctx.draft_notice, len(headers), styles)
    _style_note_row(ws, WALL_STRUCTURAL_DISCLAIMER, len(headers), styles, row=2)
    _write_header_row(ws, 4, headers, styles)
    ws.freeze_panes = "A5"

    wall_map = {w.id: w for w in ctx.apartment.walls}
    if not ctx.metrics.walls:
        _set_text(ws.cell(row=5, column=1), "Brak zdefiniowanych ścian fizycznych w modelu.")
    else:
        for offset, wm in enumerate(ctx.metrics.walls):
            assert isinstance(wm, WallMetrics)
            row = 5 + offset
            wall = wall_map[wm.wall_id]
            _set_text(ws.cell(row=row, column=1), wm.wall_id)
            _set_text(ws.cell(row=row, column=2), ", ".join(wm.face_segment_ids))
            _set_text(ws.cell(row=row, column=3), STRUCTURAL_TYPE_LABELS_PL[wm.structural_type])
            _set_numeric_or_missing(ws.cell(row=row, column=4), wm.declared_thickness_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=5), wm.measured_gap_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=6), wm.min_gap_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=7), wm.max_gap_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=8), wm.axis_length_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=9), wm.footprint_area_m2, _NUM_FMT_M2)
            _set_text(ws.cell(row=row, column=10), "Tak" if wm.is_shared_wall else "Nie")
            _set_text(ws.cell(row=row, column=11), SOURCE_LABELS_PL[wall.source])
            _set_text(ws.cell(row=row, column=12), STATUS_LABELS_PL[wall.status])

    _apply_column_widths(ws, [22, 28, 26, 18, 18, 15, 15, 14, 15, 10, 22, 22], get_column_letter)
    _configure_print(ws)


def _build_openings_sheet(
    ws: Any,
    ctx: DocumentationContext,
    styles: dict[str, Any],
    get_column_letter: Any,
    formula_cells: set[tuple[str, str]],
) -> None:
    headers = [
        "ID otworu",
        "Typ",
        "Odcinek",
        "Ściana",
        "Narożnik ref.",
        "Odległość od ref. [m]",
        "Szerokość [m]",
        "Wysokość [m]",
        "Parapet [m]",
        "Pow. otworu [m²]",
        "Kierunek otwierania",
        "Źródło",
        "Status",
    ]
    _style_notice_banner(ws, ctx.draft_notice, len(headers), styles)
    _style_note_row(
        ws,
        f"Brak wysokości otworu zapisywany jest jako „{MISSING_VALUE_LABEL}” i blokuje obliczenie powierzchni ścian netto.",
        len(headers),
        styles,
        row=2,
    )
    _write_header_row(ws, 4, headers, styles)
    ws.freeze_panes = "A5"

    if not ctx.apartment.openings:
        _set_text(ws.cell(row=5, column=1), "Brak zdefiniowanych otworów w modelu.")
    else:
        first_row = 5
        for offset, op in enumerate(ctx.apartment.openings):
            row = first_row + offset
            _set_text(ws.cell(row=row, column=1), op.id)
            _set_text(ws.cell(row=row, column=2), OPENING_TYPE_LABELS_PL[op.opening_type])
            _set_text(ws.cell(row=row, column=3), op.segment_id)
            _set_text(ws.cell(row=row, column=4), missing_text(op.wall_id))
            _set_text(ws.cell(row=row, column=5), op.reference_vertex_id)
            _set_numeric_or_missing(ws.cell(row=row, column=6), op.distance_from_ref_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=7), op.width_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=8), op.height_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws.cell(row=row, column=9), op.sill_height_m, _NUM_FMT_M)
            _set_formula(
                ws.cell(row=row, column=10),
                f'=IF(ISNUMBER(H{row}),G{row}*H{row},"{MISSING_VALUE_LABEL}")',
                _NUM_FMT_M2,
                registry=formula_cells,
            )
            _set_text(ws.cell(row=row, column=11), SWING_LABELS_PL[op.swing_direction])
            _set_text(ws.cell(row=row, column=12), SOURCE_LABELS_PL[op.source])
            _set_text(ws.cell(row=row, column=13), STATUS_LABELS_PL[op.status])

        last_row = first_row + len(ctx.apartment.openings) - 1
        total_row = last_row + 1
        _set_text(ws.cell(row=total_row, column=1), "RAZEM")
        _set_text(ws.cell(row=total_row, column=2), f"Otworów: {len(ctx.apartment.openings)}")
        _set_formula(
            ws.cell(row=total_row, column=10),
            _completeness_sum_formula("", "A", "J", first_row, last_row),
            _NUM_FMT_M2,
            registry=formula_cells,
        )
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=total_row, column=col_idx)
            c.font = styles["total_font"]
            c.fill = styles["total_fill"]

    _apply_column_widths(ws, [18, 12, 18, 18, 14, 17, 14, 14, 13, 16, 22, 22, 22], get_column_letter)
    _configure_print(ws)


def _build_validation_sheet(
    ws: Any,
    ctx: DocumentationContext,
    styles: dict[str, Any],
    get_column_letter: Any,
) -> None:
    _style_notice_banner(ws, ctx.draft_notice, 4, styles)
    _style_note_row(
        ws,
        (
            f"Status walidacji: {ctx.validation.status.polish_label} | "
            f"Błędy: {ctx.validation.error_count}, ostrzeżenia: {ctx.validation.warning_count}, "
            f"informacje: {ctx.validation.info_count}."
        ),
        4,
        styles,
        row=2,
    )
    row = 4
    _write_header_row(ws, row, ["Poziom", "Kod", "Element", "Komunikat walidacji"], styles)
    row += 1
    if not ctx.validation.issues:
        _set_text(ws.cell(row=row, column=1), "OK")
        _set_text(ws.cell(row=row, column=4), "Brak błędów i ostrzeżeń walidacji.")
        row += 1
    else:
        for issue in ctx.validation.issues:
            _set_text(ws.cell(row=row, column=1), SEVERITY_LABELS_PL[issue.severity])
            _set_text(ws.cell(row=row, column=2), issue.code)
            _set_text(ws.cell(row=row, column=3), missing_text(issue.affected_element_id))
            _set_text(ws.cell(row=row, column=4), issue.message)
            row += 1

    row += 1
    _write_header_row(ws, row, ["Kategoria", "ID elementu", "Pole", "Brakujące / niezweryfikowane dane"], styles)
    row += 1
    if not ctx.missing_items:
        _set_text(ws.cell(row=row, column=1), "—")
        _set_text(ws.cell(row=row, column=4), "Brak wykrytych braków pomiarowych.")
        row += 1
    else:
        for item in ctx.missing_items:
            _set_text(ws.cell(row=row, column=1), item.category)
            _set_text(ws.cell(row=row, column=2), item.element_id)
            _set_text(ws.cell(row=row, column=3), item.field)
            _set_text(ws.cell(row=row, column=4), item.message_pl)
            row += 1

    if ctx.orphaned_photos:
        row += 1
        _write_header_row(ws, row, ["ID zdjęcia", "Rodzaj", "Nieistniejące ID", "Ostrzeżenie"], styles)
        row += 1
        for orphan in ctx.orphaned_photos:
            _set_text(ws.cell(row=row, column=1), orphan.photo_id)
            _set_text(ws.cell(row=row, column=2), ELEMENT_KIND_LABELS_PL[orphan.linked_element_kind])
            _set_text(ws.cell(row=row, column=3), orphan.linked_element_id)
            _set_text(ws.cell(row=row, column=4), orphan.message_pl)
            row += 1

    _apply_column_widths(ws, [22, 26, 22, 64], get_column_letter)
    _configure_print(ws, title_rows="1:1")


def _build_photos_sheet(
    ws: Any,
    ctx: DocumentationContext,
    styles: dict[str, Any],
    get_column_letter: Any,
) -> None:
    headers = [
        "ID zdjęcia",
        "Nazwa pliku",
        "Opis",
        "Rodzaj powiązania",
        "ID elementu",
        "Data wykonania",
        "Wymiary [px]",
        "SHA-256",
    ]
    _style_notice_banner(ws, ctx.draft_notice, len(headers), styles)
    _style_note_row(
        ws,
        "Metadane zdjęć załączonych do karty lokalu (obrazy w foto PDF i ZIP podlegają czyszczeniu EXIF/XMP/IPTC).",
        len(headers),
        styles,
        row=2,
    )
    _write_header_row(ws, 4, headers, styles)
    ws.freeze_panes = "A5"

    if not ctx.dossier.photos:
        _set_text(ws.cell(row=5, column=1), "Brak załączonych zdjęć.")
    else:
        orphan_ids = {o.photo_id for o in ctx.orphaned_photos}
        for offset, photo in enumerate(ctx.dossier.photos):
            row = 5 + offset
            dims = (
                f"{photo.width_px}x{photo.height_px}"
                if photo.width_px is not None and photo.height_px is not None
                else MISSING_VALUE_LABEL
            )
            elem_label = missing_text(photo.linked_element_id)
            if photo.photo_id in orphan_ids and photo.linked_element_id is not None:
                elem_label = f"{photo.linked_element_id} (brak w bieżącej rewizji)"
            _set_text(ws.cell(row=row, column=1), photo.photo_id)
            _set_text(ws.cell(row=row, column=2), photo.filename)
            _set_text(ws.cell(row=row, column=3), missing_text(photo.caption))
            _set_text(ws.cell(row=row, column=4), ELEMENT_KIND_LABELS_PL[photo.linked_element_kind])
            _set_text(ws.cell(row=row, column=5), elem_label)
            _set_text(ws.cell(row=row, column=6), missing_text(photo.taken_at))
            _set_text(ws.cell(row=row, column=7), dims)
            _set_text(ws.cell(row=row, column=8), photo.sha256)

    _apply_column_widths(ws, [20, 26, 36, 18, 26, 18, 14, 24], get_column_letter)
    _configure_print(ws)


def _build_summary_sheet(
    ws: Any,
    ctx: DocumentationContext,
    rooms_first: int,
    rooms_last: int,
    styles: dict[str, Any],
    get_column_letter: Any,
    formula_cells: set[tuple[str, str]],
) -> None:
    meta = ctx.dossier.metadata
    _style_notice_banner(ws, ctx.draft_notice, 3, styles)
    _style_note_row(ws, ctx.geometric_area_note, 3, styles, row=2)

    _write_header_row(ws, 4, ["Pole / Metryka", "Wartość", "Uwagi"], styles)
    info_rows: list[tuple[str, str, str]] = [
        ("Identyfikator projektu", ctx.apartment.project_id, ""),
        ("Nazwa lokalu / projektu", ctx.apartment.name, ""),
        ("Stan modelu", STATE_LABELS_PL[ctx.apartment.state], ""),
        ("Wersja schematu JSON", ctx.apartment.schema_version, "Model Apartment bez modyfikacji"),
        ("Rewizja modelu", f"r{ctx.revision}", ""),
        ("Wygenerowano (UTC)", ctx.generated_at_utc, ""),
        ("Status walidacji", ctx.validation.status.polish_label, f"Błędy: {ctx.validation.error_count}, ostrzeżenia: {ctx.validation.warning_count}"),
        ("Adres", missing_text(meta.address), ""),
        ("Miasto", missing_text(meta.city), ""),
        ("Kod pocztowy", missing_text(meta.postal_code), ""),
        ("Piętro / kondygnacja", missing_text(meta.floor_label), ""),
        ("Numer lokalu", missing_text(meta.apartment_number), ""),
        ("Rok budowy", missing_text(meta.building_year), ""),
        ("Zleceniodawca / właściciel", missing_text(meta.client_name), ""),
        ("Sporządził (dane robocze)", missing_text(meta.prepared_by), "Nie stanowi podpisu ani uprawnień budowlanych"),
        ("Data pomiaru", missing_text(meta.inspection_date), ""),
        ("Uwagi o budynku", missing_text(meta.building_notes), ""),
        ("Uwagi ogólne", missing_text(meta.general_notes), ""),
    ]

    row = 5
    for label, val, note in info_rows:
        _set_text(ws.cell(row=row, column=1), label)
        ws.cell(row=row, column=1).font = styles["label_font"]
        _set_text(ws.cell(row=row, column=2), val)
        _set_text(ws.cell(row=row, column=3), note)
        row += 1

    row += 1
    _write_header_row(ws, row, ["Zestawienie zbiorcze", "Wartość", "Zasada obliczeń"], styles)
    row += 1

    summary_formulas: list[tuple[str, str, str, str]] = [
        ("Liczba pomieszczeń", f"=COUNTA('Pomieszczenia'!A{rooms_first}:A{rooms_last})" if rooms_last >= rooms_first else "=0", _NUM_FMT_INT, "Z arkusza Pomieszczenia"),
        ("Liczba ścian fizycznych", str(ctx.metrics.wall_count), _NUM_FMT_INT, "Z modelu Apartment"),
        ("Liczba otworów", str(ctx.metrics.opening_count), _NUM_FMT_INT, "Z modelu Apartment"),
        ("Liczba załączonych zdjęć", str(len(ctx.dossier.photos)), _NUM_FMT_INT, "Z pliku dossier"),
        (
            "Powierzchnia geometryczna podłogi [m²]",
            _area_sum_formula("'Pomieszczenia'!", "A", "C", rooms_first, rooms_last),
            _NUM_FMT_M2,
            "Suma geometryczna (bez norm redukcji skosów)",
        ),
        (
            "Kubatura łączna [m³]",
            _completeness_sum_formula("'Pomieszczenia'!", "A", "F", rooms_first, rooms_last),
            _NUM_FMT_M3,
            f"Gdy brakuje choć jednej wysokości -> {MISSING_VALUE_LABEL}",
        ),
        (
            "Powierzchnia ścian brutto [m²]",
            _completeness_sum_formula("'Pomieszczenia'!", "A", "G", rooms_first, rooms_last),
            _NUM_FMT_M2,
            f"Gdy brakuje choć jednej wysokości -> {MISSING_VALUE_LABEL}",
        ),
        (
            "Powierzchnia otworów [m²]",
            _completeness_sum_formula("'Pomieszczenia'!", "A", "H", rooms_first, rooms_last),
            _NUM_FMT_M2,
            f"Gdy brakuje wysokości otworu -> {MISSING_VALUE_LABEL}. {_OPENING_DOUBLE_COUNT_NOTE}",
        ),
        (
            "Powierzchnia ścian netto [m²]",
            _completeness_sum_formula("'Pomieszczenia'!", "A", "I", rooms_first, rooms_last),
            _NUM_FMT_M2,
            f"Gdy brakuje wysokości pokoju lub otworu -> {MISSING_VALUE_LABEL}",
        ),
    ]

    for label, expr, fmt, note in summary_formulas:
        _set_text(ws.cell(row=row, column=1), label)
        ws.cell(row=row, column=1).font = styles["label_font"]
        cell = ws.cell(row=row, column=2)
        if expr.startswith("="):
            _set_formula(cell, expr, fmt, registry=formula_cells)
        else:
            _set_numeric_or_missing(cell, int(expr), fmt)
        _set_text(ws.cell(row=row, column=3), note)
        row += 1

    _apply_column_widths(ws, [36, 36, 52], get_column_letter)
    _configure_print(ws, title_rows="1:1")


def _check_numeric_parity(
    reasons: list[str],
    label: str,
    actual: Any,
    expected: float | int | None,
) -> None:
    if expected is None:
        if actual != MISSING_VALUE_LABEL:
            reasons.append(f"Oczekiwano '{MISSING_VALUE_LABEL}' w polu {label}, otrzymano {actual!r}.")
        return
    if not isinstance(actual, (int, float)) or isinstance(actual, bool) or not math.isclose(
        float(actual), float(expected), abs_tol=1e-6, rel_tol=1e-9
    ):
        reasons.append(f"Niezgodna wartość liczbowa w polu {label}: {actual!r} != {expected!r}.")


def _has_extra_rows(ws: Any, first_extra_row: int) -> bool:
    for row_num in range(first_extra_row, ws.max_row + 1):
        for cell in ws[row_num]:
            if cell.value is not None:
                return True
    return False


def verify_xlsx(
    path: Path,
    ctx: DocumentationContext,
    *,
    allowed_formula_cells: set[tuple[str, str]] | None = None,
) -> XlsxVerificationResult:
    """Re-open an exported XLSX file and audit sheets, clauses, formulas, and numeric parity."""
    openpyxl, *_ = _require_openpyxl()
    wb = openpyxl.load_workbook(path, data_only=False)
    try:
        reasons: list[str] = []
        sheet_names = tuple(wb.sheetnames)
        missing_sheets = [s for s in REQUIRED_XLSX_SHEETS if s not in sheet_names]
        if missing_sheets:
            reasons.append(f"Brak wymaganych arkuszy: {', '.join(missing_sheets)}.")

        all_have_notice = True
        for name in REQUIRED_XLSX_SHEETS:
            if name not in wb.sheetnames:
                all_have_notice = False
                continue
            banner = str(wb[name].cell(row=1, column=1).value or "")
            if ctx.draft_notice not in banner:
                all_have_notice = False
                reasons.append(f"Arkusz '{name}' nie zawiera klauzuli roboczej w wierszu 1.")

        has_geom_label = False
        if "Pomieszczenia" in wb.sheetnames:
            ws_r = wb["Pomieszczenia"]
            header_c = str(ws_r.cell(row=4, column=3).value or "")
            note_row = str(ws_r.cell(row=2, column=1).value or "")
            has_geom_label = "geometryczna" in header_c.lower() and "geometryczna" in note_row.lower()
            if not has_geom_label:
                reasons.append("Arkusz 'Pomieszczenia' nie zawiera jawnego oznaczenia powierzchni geometrycznej.")

        expected_formulas = _expected_formula_map(ctx)
        effective_allowed = (
            set(expected_formulas.keys())
            if allowed_formula_cells is None
            else allowed_formula_cells
        )

        formula_count = 0
        unexpected_formulas: list[str] = []
        unsafe_text_cells: list[str] = []
        for sname in wb.sheetnames:
            ws = wb[sname]
            for row_cells in ws.iter_rows():
                for cell in row_cells:
                    if cell.data_type == "f":
                        formula_count += 1
                        key = (sname, cell.coordinate)
                        if key not in effective_allowed:
                            unexpected_formulas.append(f"{sname}!{cell.coordinate}")
                    elif isinstance(cell.value, str) and cell.data_type == "s":
                        if is_formula_injection_risk(cell.value):
                            unsafe_text_cells.append(f"{sname}!{cell.coordinate}")

        if unexpected_formulas:
            reasons.append(
                f"Wykryto nieoczekiwane formuły (ryzyko formula injection): {', '.join(unexpected_formulas[:5])}."
            )
        if unsafe_text_cells:
            reasons.append(
                f"Wykryto niezabezpieczony tekst zaczynający się od znaku formuły: {', '.join(unsafe_text_cells[:5])}."
            )

        # Verify exact content of every expected formula across Pomieszczenia, Otwory, Podsumowanie.
        for (sname, coord), expected_expr in expected_formulas.items():
            if sname not in wb.sheetnames:
                continue
            actual_val = wb[sname][coord].value
            if actual_val != expected_expr:
                reasons.append(
                    f"Niezgodna formuła w {sname}!{coord}: otrzymano {actual_val!r}."
                )

        # Verify rooms sheet rows, sanitized IDs, metric parity, and no extra rows.
        room_row_count = 0
        if "Pomieszczenia" in wb.sheetnames:
            ws_r = wb["Pomieszczenia"]
            for idx, rm in enumerate(ctx.metrics.rooms):
                rnum = 5 + idx
                rid = ws_r.cell(row=rnum, column=1).value
                expected_rid = sanitize_excel_text(rm.room_id)
                if rid != expected_rid:
                    reasons.append(f"Niezgodne ID pomieszczenia w wierszu {rnum}: '{rid}' != '{expected_rid}'.")
                _check_numeric_parity(reasons, f"Pomieszczenia!C{rnum}", ws_r.cell(row=rnum, column=3).value, rm.area_m2)
                _check_numeric_parity(reasons, f"Pomieszczenia!D{rnum}", ws_r.cell(row=rnum, column=4).value, rm.perimeter_m)
                _check_numeric_parity(reasons, f"Pomieszczenia!E{rnum}", ws_r.cell(row=rnum, column=5).value, rm.height_m)
                _check_numeric_parity(reasons, f"Pomieszczenia!H{rnum}", ws_r.cell(row=rnum, column=8).value, rm.openings_area_m2)
                room_row_count += 1
            total_row = 5 + len(ctx.metrics.rooms)
            if ws_r.cell(row=total_row, column=1).value != "RAZEM":
                reasons.append("Brak wiersza 'RAZEM' w arkuszu 'Pomieszczenia'.")
            if _has_extra_rows(ws_r, total_row + 1):
                reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Pomieszczenia'.")

        # Verify walls sheet rows, sanitized IDs, metric parity, and no extra rows.
        wall_row_count = 0
        if "Ściany" in wb.sheetnames:
            ws_w = wb["Ściany"]
            if not ctx.metrics.walls:
                if "Brak zdefiniowanych ścian" not in str(ws_w.cell(row=5, column=1).value or ""):
                    reasons.append("Brak informacji o braku ścian w arkuszu 'Ściany'.")
                if _has_extra_rows(ws_w, 6):
                    reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Ściany'.")
            else:
                for idx, wm in enumerate(ctx.metrics.walls):
                    rnum = 5 + idx
                    wid = ws_w.cell(row=rnum, column=1).value
                    expected_wid = sanitize_excel_text(wm.wall_id)
                    if wid != expected_wid:
                        reasons.append(f"Niezgodne ID ściany w wierszu {rnum}: '{wid}' != '{expected_wid}'.")
                    _check_numeric_parity(reasons, f"Ściany!D{rnum}", ws_w.cell(row=rnum, column=4).value, wm.declared_thickness_m)
                    _check_numeric_parity(reasons, f"Ściany!E{rnum}", ws_w.cell(row=rnum, column=5).value, wm.measured_gap_m)
                    _check_numeric_parity(reasons, f"Ściany!H{rnum}", ws_w.cell(row=rnum, column=8).value, wm.axis_length_m)
                    _check_numeric_parity(reasons, f"Ściany!I{rnum}", ws_w.cell(row=rnum, column=9).value, wm.footprint_area_m2)
                    wall_row_count += 1
                if _has_extra_rows(ws_w, 5 + len(ctx.metrics.walls)):
                    reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Ściany'.")

        # Verify openings sheet rows, sanitized IDs, metric parity, and no extra rows.
        opening_row_count = 0
        if "Otwory" in wb.sheetnames:
            ws_o = wb["Otwory"]
            if not ctx.apartment.openings:
                if "Brak zdefiniowanych otworów" not in str(ws_o.cell(row=5, column=1).value or ""):
                    reasons.append("Brak informacji o braku otworów w arkuszu 'Otwory'.")
                if _has_extra_rows(ws_o, 6):
                    reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Otwory'.")
            else:
                for idx, op in enumerate(ctx.apartment.openings):
                    rnum = 5 + idx
                    oid = ws_o.cell(row=rnum, column=1).value
                    expected_oid = sanitize_excel_text(op.id)
                    if oid != expected_oid:
                        reasons.append(f"Niezgodne ID otworu w wierszu {rnum}: '{oid}' != '{expected_oid}'.")
                    _check_numeric_parity(reasons, f"Otwory!G{rnum}", ws_o.cell(row=rnum, column=7).value, op.width_m)
                    _check_numeric_parity(reasons, f"Otwory!H{rnum}", ws_o.cell(row=rnum, column=8).value, op.height_m)
                    opening_row_count += 1
                total_row = 5 + len(ctx.apartment.openings)
                if ws_o.cell(row=total_row, column=1).value != "RAZEM":
                    reasons.append("Brak wiersza 'RAZEM' w arkuszu 'Otwory'.")
                if _has_extra_rows(ws_o, total_row + 1):
                    reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Otwory'.")

        # Verify photos sheet rows, sanitized IDs, SHA-256 parity, and no extra rows.
        photo_row_count = 0
        if "Zdjęcia" in wb.sheetnames:
            ws_p = wb["Zdjęcia"]
            if not ctx.dossier.photos:
                if "Brak załączonych zdjęć" not in str(ws_p.cell(row=5, column=1).value or ""):
                    reasons.append("Brak informacji o braku zdjęć w arkuszu 'Zdjęcia'.")
                if _has_extra_rows(ws_p, 6):
                    reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Zdjęcia'.")
            else:
                for idx, photo in enumerate(ctx.dossier.photos):
                    rnum = 5 + idx
                    pid = ws_p.cell(row=rnum, column=1).value
                    expected_pid = sanitize_excel_text(photo.photo_id)
                    if pid != expected_pid:
                        reasons.append(f"Niezgodne ID zdjęcia w wierszu {rnum}: '{pid}' != '{expected_pid}'.")
                    if ws_p.cell(row=rnum, column=8).value != photo.sha256:
                        reasons.append(f"Niezgodny skrót SHA-256 zdjęcia w wierszu {rnum}.")
                    photo_row_count += 1
                if _has_extra_rows(ws_p, 5 + len(ctx.dossier.photos)):
                    reasons.append("Wykryto nadmiarowe wiersze w arkuszu 'Zdjęcia'.")

        return XlsxVerificationResult(
            path=path,
            sheet_names=sheet_names,
            room_row_count=room_row_count,
            wall_row_count=wall_row_count,
            opening_row_count=opening_row_count,
            photo_row_count=photo_row_count,
            formula_count=formula_count,
            all_sheets_have_draft_notice=all_have_notice,
            has_geometric_area_label=has_geom_label,
            unexpected_formulas=tuple(unexpected_formulas),
            unsafe_text_cells=tuple(unsafe_text_cells),
            failure_reasons=tuple(reasons),
        )
    finally:
        wb.close()


def export_xlsx(
    apartment: Apartment,
    output_path: Path,
    dossier: DocumentationDossier | None = None,
    *,
    linked_relative_path: str | None = None,
    revision: int = 0,
    generated_at_utc: str | None = None,
) -> XlsxVerificationResult:
    """Export a validated ``Apartment`` + optional ``DocumentationDossier`` to an audited XLSX file.

    Raises:
        DocsDependencyError: when optional `openpyxl` is not installed.
        ExportBlockedError: when the apartment model has validation errors.
        XlsxVerificationError: when post-export verification fails.
    """
    openpyxl, Alignment, Font, PatternFill, get_column_letter = _require_openpyxl()
    ctx = build_documentation_context(
        apartment,
        dossier,
        linked_relative_path=linked_relative_path,
        revision=revision,
        generated_at_utc=generated_at_utc,
    )

    styles: dict[str, Any] = {
        "banner_font": Font(name="Calibri", size=11, bold=True, color="7C2D12"),
        "banner_fill": PatternFill(fill_type="solid", start_color="FEF3C7", end_color="FEF3C7"),
        "note_font": Font(name="Calibri", size=9, italic=True, color="475569"),
        "header_font": Font(name="Calibri", size=10, bold=True, color="FFFFFF"),
        "header_fill": PatternFill(fill_type="solid", start_color="1E293B", end_color="1E293B"),
        "total_font": Font(name="Calibri", size=10, bold=True, color="0F172A"),
        "total_fill": PatternFill(fill_type="solid", start_color="E2E8F0", end_color="E2E8F0"),
        "label_font": Font(name="Calibri", size=10, bold=True, color="0F172A"),
        "left_center": Alignment(horizontal="left", vertical="center"),
        "left_wrap": Alignment(horizontal="left", vertical="center", wrap_text=True),
        "header_align": Alignment(horizontal="center", vertical="center", wrap_text=True),
    }

    wb = openpyxl.Workbook()
    ws_summary = wb.active
    ws_summary.title = "Podsumowanie"
    ws_rooms = wb.create_sheet("Pomieszczenia")
    ws_walls = wb.create_sheet("Ściany")
    ws_openings = wb.create_sheet("Otwory")
    ws_validation = wb.create_sheet("Walidacja i braki")
    ws_photos = wb.create_sheet("Zdjęcia")

    formula_cells: set[tuple[str, str]] = set()
    rooms_first, rooms_last = _build_rooms_sheet(ws_rooms, ctx, styles, get_column_letter, formula_cells)
    _build_walls_sheet(ws_walls, ctx, styles, get_column_letter)
    _build_openings_sheet(ws_openings, ctx, styles, get_column_letter, formula_cells)
    _build_validation_sheet(ws_validation, ctx, styles, get_column_letter)
    _build_photos_sheet(ws_photos, ctx, styles, get_column_letter)
    _build_summary_sheet(
        ws_summary, ctx, rooms_first, rooms_last, styles, get_column_letter, formula_cells
    )

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.stem}.tmp.", suffix=".xlsx")
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        wb.save(tmp_path)
        result = verify_xlsx(tmp_path, ctx, allowed_formula_cells=formula_cells)
        if not result.is_valid:
            raise XlsxVerificationError(result)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        wb.close()

    return XlsxVerificationResult(
        path=target,
        sheet_names=result.sheet_names,
        room_row_count=result.room_row_count,
        wall_row_count=result.wall_row_count,
        opening_row_count=result.opening_row_count,
        photo_row_count=result.photo_row_count,
        formula_count=result.formula_count,
        all_sheets_have_draft_notice=result.all_sheets_have_draft_notice,
        has_geometric_area_label=result.has_geometric_area_label,
        unexpected_formulas=result.unexpected_formulas,
        unsafe_text_cells=result.unsafe_text_cells,
        failure_reasons=result.failure_reasons,
    )
