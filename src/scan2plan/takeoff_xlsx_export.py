"""Quantity Takeoff exporters: optional `[docs]` XLSX (5 sheets) plus core CSV/JSON (v0.9 – TASK 009B).

Safety guarantees:
- ``JSON`` and ``CSV`` (UTF-8 BOM, ``;`` delimiter, Polish comma decimals) require zero optional
  dependencies.
- ``XLSX`` imports ``openpyxl`` lazily; missing package raises ``DocsDependencyError`` before
  touching disk or temp files.
- Canonical ``DRAFT_DOCUMENT_NOTICE`` and all three disclaimers (flat ceiling 2.5D, height norm
  informational note, structural disclaimer) appear in XLSX ``Podsumowanie``, CSV row 1, and JSON.
- Missing measurements (``None``) are always written as literal ``brak danych``, never ``0``.
- Pure quantity takeoff: manual unit-price columns are strictly empty.
- All text cells go through ``sanitize_excel_text``; XLSX enforces an exact formula allow-list
  requiring ``cell.data_type == "f"``, full row/value/warning parity, and footer checks.
- Strict atomic writes: write temp -> fsync -> verify temp -> ``os.replace(tmp, out)``, preserving
  any pre-existing valid output file on failure.
"""

from __future__ import annotations

import csv
import io
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from scan2plan.diff_svg_export import DIFF_CHANGE_LABELS_PL, DIFF_OPENING_LABELS_PL
from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    MISSING_VALUE_LABEL,
    STATE_LABELS_PL,
    STRUCTURAL_TYPE_LABELS_PL,
    is_formula_injection_risk,
    sanitize_excel_text,
)
from scan2plan.geometry import format_pl_number
from scan2plan.takeoff_models import TakeoffReport
from scan2plan.xlsx_export import (
    _NUM_FMT_M,
    _NUM_FMT_M2,
    _NUM_FMT_M3,
    _require_openpyxl,
    _set_numeric_or_missing,
    _set_text,
)

REQUIRED_TAKEOFF_XLSX_SHEETS: tuple[str, ...] = (
    "Podsumowanie",
    "Pomieszczenia",
    "Zestawienie materiałów",
    "Rozbiórki i nowe",
    "Braki i ostrzeżenia",
)

EXPECTED_CSV_HEADERS: list[str] = [
    "ID pozycji",
    "Kategoria",
    "Pozycja",
    "Jednostka",
    "Ilość netto",
    "Zapas [%]",
    "Ilość brutto",
    "Kompletność",
    "Brakujące pokoje",
    "Cena jedn. [PLN] (ręcznie)",
    "Uwagi",
]

FLOOR_FINISH_LABELS_PL: dict[str, str] = {
    "none": "Brak (nieprzypisane)",
    "panels": "Panele",
    "parquet": "Parkiet",
    "tiles": "Płytki",
    "screed": "Wylewka / posadzka",
    "carpet": "Wykładzina",
    "other": "Inne",
}

WALL_FINISH_LABELS_PL: dict[str, str] = {
    "none": "Brak (nieprzypisane)",
    "paint": "Malowanie",
    "plaster": "Tynk",
    "tiles": "Płytki",
    "wallpaper": "Tapeta",
    "other": "Inne",
}

CEILING_FINISH_LABELS_PL: dict[str, str] = {
    "none": "Brak (nieprzypisane)",
    "paint": "Malowanie",
    "plaster": "Tynk",
    "suspended_flat": "Sufit podwieszany płaski",
    "other": "Inne",
}

MATERIAL_CATEGORY_LABELS_PL: dict[str, str] = {
    "flooring": "Okładzina podłogowa",
    "floor_tiles": "Płytki podłogowe",
    "ceiling": "Sufit płaski (2.5D)",
    "wall_plaster": "Tynk ścienny",
    "wall_paint": "Malowanie ścian",
    "wall_tiles": "Płytki ścienne",
    "baseboard": "Listwa przypodłogowa",
    "demolition_wall": "Rozbiórka ściany",
    "new_wall": "Nowa ściana",
    "bricked_up_opening": "Zamurowanie otworu",
    "pierced_opening": "Wykucie otworu",
}

UNIT_LABELS_PL: dict[str, str] = {
    "m2": "m²",
    "m": "m",
    "m3": "m³",
    "pcs": "szt.",
}

WARNING_SEVERITY_LABELS_PL: dict[str, str] = {
    "INFO": "Informacja",
    "WARNING": "Ostrzeżenie",
    "CRITICAL": "Krytyczne",
}

_NUM_FMT_PCT = "0.0"
_NUM_FMT_PCS = "0"


class TakeoffExportVerificationError(RuntimeError):
    """Raised when a generated Takeoff XLSX, CSV, or JSON artifact fails read-back audit."""

    def __init__(self, message: str, failure_reasons: tuple[str, ...]) -> None:
        self.failure_reasons = failure_reasons
        super().__init__(f"{message}: " + "; ".join(failure_reasons))


@dataclass(frozen=True, slots=True)
class TakeoffXlsxVerificationResult:
    path: Path
    sheet_names: tuple[str, ...]
    room_row_count: int
    material_row_count: int
    demolition_row_count: int
    warning_row_count: int
    formula_count: int
    all_sheets_have_draft_notice: bool
    has_required_disclaimers: bool
    unexpected_formulas: tuple[str, ...]
    unsafe_text_cells: tuple[str, ...]
    non_empty_price_cells: tuple[str, ...]
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


@dataclass(frozen=True, slots=True)
class TakeoffCsvVerificationResult:
    path: Path
    has_utf8_bom: bool
    has_draft_notice: bool
    material_row_count: int
    unsafe_cells: tuple[str, ...]
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


@dataclass(frozen=True, slots=True)
class TakeoffJsonVerificationResult:
    path: Path
    has_draft_notice: bool
    room_count: int
    material_count: int
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _create_temp_path(target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".s2p_takeoff_", suffix=target.suffix, dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def _write_temp_bytes_synced(target: Path, data: bytes) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".s2p_takeoff_", suffix=target.suffix, dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def _fsync_file(path: Path) -> None:
    with open(path, "rb") as fh:
        os.fsync(fh.fileno())


def _guard_sum_formula(sheet: str, col: str, start_row: int, end_row: int) -> str:
    if end_row < start_row:
        return MISSING_VALUE_LABEL
    rng = f"'{sheet}'!{col}{start_row}:{col}{end_row}"
    return f'=IF(COUNT({rng})<COUNTA({rng}),"{MISSING_VALUE_LABEL}",SUM({rng}))'


def _gross_formula(row: int) -> str:
    return f'=IF(ISNUMBER(E{row}),E{row}*(1+F{row}/100),"{MISSING_VALUE_LABEL}")'


def _change_label_pl(element_kind: str, change_kind: str) -> str:
    if element_kind == "opening":
        for k, label in DIFF_OPENING_LABELS_PL.items():
            if k.value == change_kind:
                return label
    for k, label in DIFF_CHANGE_LABELS_PL.items():
        if k.value == change_kind:
            return label
    return change_kind


def _structural_label_pl(stype_value: Any) -> str:
    return STRUCTURAL_TYPE_LABELS_PL.get(stype_value, str(stype_value))


def _expected_warning_rows(report: TakeoffReport) -> list[tuple[str, str, str, str, str]]:
    rows: list[tuple[str, str, str, str, str]] = []
    for w in report.warnings:
        rows.append(
            (
                "Przedmiar",
                w.code,
                WARNING_SEVERITY_LABELS_PL.get(w.severity, w.severity),
                w.affected_element_id or "",
                w.message_pl,
            )
        )
    for sw in report.structural_warnings:
        rows.append(
            (
                "Konstrukcyjne (v0.7)",
                sw.code,
                WARNING_SEVERITY_LABELS_PL.get(sw.severity.value, sw.severity.value),
                sw.element_id,
                sw.message_pl,
            )
        )
    return rows


def _values_match_expected(actual: Any, expected: float | None) -> bool:
    if expected is None:
        return actual == MISSING_VALUE_LABEL
    if isinstance(actual, bool) or not isinstance(actual, (int, float)):
        return False
    return math.isclose(float(actual), float(expected), rel_tol=1e-9, abs_tol=1e-9)


# ---------------------------------------------------------------------------
# XLSX export & read-back verification (optional [docs])
# ---------------------------------------------------------------------------


def _allowed_formulas_for_report(report: TakeoffReport) -> dict[tuple[str, str], str]:
    """Build exact ``(sheet, cell_ref) -> formula`` allow-list matching ``export_takeoff_xlsx``."""
    allowed: dict[tuple[str, str], str] = {}
    r_start = 4
    r_end = r_start + len(report.rooms) - 1

    summary_cols = [
        (11, "G"),
        (12, "H"),
        (13, "K"),
        (14, "L"),
        (15, "M"),
        (16, "N"),
        (17, "O"),
        (18, "P"),
        (19, "Q"),
        (20, "R"),
        (21, "S"),
        (22, "T"),
        (23, "U"),
        (24, "V"),
        (25, "W"),
    ]
    for s_row, col in summary_cols:
        f = _guard_sum_formula("Pomieszczenia", col, r_start, r_end)
        if f.startswith("="):
            allowed[("Podsumowanie", f"B{s_row}")] = f

    if report.rooms:
        footer_row = r_end + 1
        for col in ("G", "H", "K", "L", "M", "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W"):
            f = _guard_sum_formula("Pomieszczenia", col, r_start, r_end)
            if f.startswith("="):
                allowed[("Pomieszczenia", f"{col}{footer_row}")] = f

    for idx in range(len(report.materials)):
        m_row = 4 + idx
        allowed[("Zestawienie materiałów", f"G{m_row}")] = _gross_formula(m_row)

    return allowed


def verify_takeoff_xlsx(path: Path, report: TakeoffReport) -> TakeoffXlsxVerificationResult:
    """Reopen a generated takeoff XLSX workbook and audit structure, formulas, parity, and safety."""
    openpyxl, *_ = _require_openpyxl()
    wb = openpyxl.load_workbook(path, data_only=False, read_only=False)
    try:
        reasons: list[str] = []
        sheet_names = tuple(wb.sheetnames)
        if sheet_names != REQUIRED_TAKEOFF_XLSX_SHEETS:
            reasons.append(
                f"Nieprawidłowa lista arkuszy: {sheet_names} (oczekiwano {REQUIRED_TAKEOFF_XLSX_SHEETS})."
            )

        all_draft = True
        for name in REQUIRED_TAKEOFF_XLSX_SHEETS:
            if name not in wb.sheetnames:
                all_draft = False
                continue
            val = str(wb[name].cell(row=1, column=1).value or "")
            if DRAFT_DOCUMENT_NOTICE not in val:
                all_draft = False
                reasons.append(f"Arkusz '{name}' nie zawiera klauzuli '{DRAFT_DOCUMENT_NOTICE}' w wierszu 1.")

        has_disclaimers = False
        if "Podsumowanie" in wb.sheetnames:
            ws_sum = wb["Podsumowanie"]
            joined = "\n".join(
                str(ws_sum.cell(row=r, column=c).value or "")
                for r in range(1, ws_sum.max_row + 1)
                for c in (1, 2)
            )
            has_disclaimers = (
                report.flat_ceiling_note_pl in joined
                and report.height_norm_note_pl in joined
                and report.structural_disclaimer_pl in joined
            )
            if not has_disclaimers:
                reasons.append("Arkusz 'Podsumowanie' nie zawiera wszystkich wymaganych zastrzeżeń.")
            if not _values_match_expected(ws_sum["B10"].value, report.room_count):
                reasons.append("Niezgodna liczba pomieszczeń w Podsumowanie!B10.")
            if report.has_diff:
                expected_diff_vals = (
                    (27, report.total_demolished_wall_length_m),
                    (28, report.total_demolished_wall_area_footprint_m2),
                    (29, report.total_demolished_wall_volume_m3),
                    (30, report.total_added_wall_length_m),
                    (31, report.total_added_wall_area_footprint_m2),
                    (32, report.total_added_wall_volume_m3),
                )
                for row_idx, exp_val in expected_diff_vals:
                    if not _values_match_expected(ws_sum.cell(row=row_idx, column=2).value, exp_val):
                        reasons.append(f"Niezgodna wartość rozbiórek/nowych w Podsumowanie!B{row_idx}.")

        allowed = _allowed_formulas_for_report(report)
        seen_allowed_formulas: set[tuple[str, str]] = set()
        unexpected_formulas: list[str] = []
        unsafe_cells: list[str] = []
        formula_count = 0

        for sname in wb.sheetnames:
            ws = wb[sname]
            for row in ws.iter_rows():
                for cell in row:
                    val = cell.value
                    coord = f"{sname}!{cell.coordinate}"
                    key = (sname, cell.coordinate)
                    if cell.data_type == "f" or (isinstance(val, str) and val.startswith("=")):
                        formula_count += 1
                        expected_f = allowed.get(key)
                        if expected_f != val or cell.data_type != "f":
                            unexpected_formulas.append(f"{coord}={val!r}(type={cell.data_type})")
                        else:
                            seen_allowed_formulas.add(key)
                    elif cell.data_type == "s" and isinstance(val, str) and is_formula_injection_risk(val):
                        unsafe_cells.append(f"{coord}={val[:40]!r}")

        missing_formulas = sorted(set(allowed.keys()) - seen_allowed_formulas)
        if missing_formulas:
            reasons.append(
                "Brakuje wymaganych formuł (lub zmieniono ich typ): "
                + ", ".join(f"{s}!{c}" for s, c in missing_formulas[:5])
                + "."
            )
        if unexpected_formulas:
            reasons.append(
                f"Wykryto niedozwolone lub niezgodne formuły: {', '.join(unexpected_formulas[:5])}."
            )
        if unsafe_cells:
            reasons.append(
                f"Wykryto niezabezpieczone komórki tekstowe: {', '.join(unsafe_cells[:5])}."
            )

        def _data_rows(sheet_name: str, footer_rows: int = 0) -> int:
            if sheet_name not in wb.sheetnames:
                return 0
            return max(0, wb[sheet_name].max_row - 3 - footer_rows)

        room_rows = _data_rows("Pomieszczenia", footer_rows=1 if report.rooms else 0)
        material_rows = _data_rows("Zestawienie materiałów")
        demo_rows = _data_rows("Rozbiórki i nowe")
        warn_rows = _data_rows("Braki i ostrzeżenia")
        expected_warns = _expected_warning_rows(report)

        if room_rows != len(report.rooms):
            reasons.append(f"Nieprawidłowa liczba wierszy pokoi ({room_rows} != {len(report.rooms)}).")
        if material_rows != len(report.materials):
            reasons.append(
                f"Nieprawidłowa liczba wierszy materiałów ({material_rows} != {len(report.materials)})."
            )
        if demo_rows != len(report.demolition_and_new):
            reasons.append(
                f"Nieprawidłowa liczba wierszy rozbiórek ({demo_rows} != {len(report.demolition_and_new)})."
            )
        if warn_rows != len(expected_warns):
            reasons.append(
                f"Nieprawidłowa liczba wierszy ostrzeżeń ({warn_rows} != {len(expected_warns)})."
            )

        # Row IDs & numeric parity checks
        if "Pomieszczenia" in wb.sheetnames:
            ws_r = wb["Pomieszczenia"]
            for idx, rt in enumerate(report.rooms):
                row_idx = 4 + idx
                if str(ws_r.cell(row=row_idx, column=1).value or "") != sanitize_excel_text(rt.room_id):
                    reasons.append(f"Niezgodne ID pokoju w Pomieszczenia!A{row_idx}.")
                numeric_checks = (
                    (6, rt.finish.tile_height_m),
                    (7, rt.floor_area_m2),
                    (8, rt.ceiling_area_flat_m2),
                    (9, rt.perimeter_m),
                    (10, rt.height_m),
                    (11, rt.volume_m3),
                    (12, rt.gross_wall_surface_m2),
                    (13, rt.openings_area_m2),
                    (14, rt.net_wall_surface_m2),
                    (15, rt.plaster_wall_area_m2),
                    (16, rt.paint_wall_area_m2),
                    (17, rt.tile_wall_area_m2),
                    (18, rt.floor_tiles_area_m2),
                    (19, rt.flooring_area_m2),
                    (20, rt.ceiling_paint_area_m2),
                    (21, rt.baseboard_length_m),
                    (22, rt.norm_indicators.pn_70_b_02365_area_m2),
                    (23, rt.norm_indicators.pn_iso_9836_area_m2),
                )
                for col_idx, exp_val in numeric_checks:
                    if not _values_match_expected(ws_r.cell(row=row_idx, column=col_idx).value, exp_val):
                        reasons.append(f"Niezgodna wartość liczbowa w Pomieszczenia!R{row_idx}C{col_idx}.")
            if report.rooms:
                footer_row = 4 + len(report.rooms)
                if ws_r.cell(row=footer_row, column=1).value != "RAZEM":
                    reasons.append(f"Brak etykiety 'RAZEM' w Pomieszczenia!A{footer_row}.")

        non_empty_prices: list[str] = []
        if "Zestawienie materiałów" in wb.sheetnames:
            ws_mat = wb["Zestawienie materiałów"]
            for idx, m in enumerate(report.materials):
                row_idx = 4 + idx
                if str(ws_mat.cell(row=row_idx, column=1).value or "") != sanitize_excel_text(m.line_id):
                    reasons.append(f"Niezgodne ID pozycji w Zestawienie materiałów!A{row_idx}.")
                if not _values_match_expected(ws_mat.cell(row=row_idx, column=5).value, m.quantity.net):
                    reasons.append(f"Niezgodna ilość netto w Zestawienie materiałów!E{row_idx}.")
                if not _values_match_expected(ws_mat.cell(row=row_idx, column=6).value, m.quantity.waste_pct):
                    reasons.append(f"Niezgodny zapas % w Zestawienie materiałów!F{row_idx}.")
                for col_idx, col_lbl in ((10, "J"), (11, "K")):
                    if ws_mat.cell(row=row_idx, column=col_idx).value is not None:
                        non_empty_prices.append(f"Zestawienie materiałów!{col_lbl}{row_idx}")
        if non_empty_prices:
            reasons.append(
                f"Kolumny ręcznych cen jednostkowych nie są puste: {', '.join(non_empty_prices[:5])}."
            )

        if "Rozbiórki i nowe" in wb.sheetnames:
            ws_d = wb["Rozbiórki i nowe"]
            for idx, d in enumerate(report.demolition_and_new):
                row_idx = 4 + idx
                if str(ws_d.cell(row=row_idx, column=1).value or "") != sanitize_excel_text(d.diff_id):
                    reasons.append(f"Niezgodne diff_id w Rozbiórki i nowe!A{row_idx}.")
                for col_idx, exp_val in (
                    (7, d.length_m),
                    (8, d.thickness_m),
                    (9, d.height_m),
                    (10, d.area_footprint_m2),
                    (11, d.area_elevation_m2),
                    (12, d.volume_m3),
                ):
                    if not _values_match_expected(ws_d.cell(row=row_idx, column=col_idx).value, exp_val):
                        reasons.append(f"Niezgodna wartość liczbowa w Rozbiórki i nowe!R{row_idx}C{col_idx}.")

        if "Braki i ostrzeżenia" in wb.sheetnames:
            ws_w = wb["Braki i ostrzeżenia"]
            for idx, exp_tuple in enumerate(expected_warns):
                row_idx = 4 + idx
                actual_tuple = tuple(
                    str(ws_w.cell(row=row_idx, column=col_idx).value or "") for col_idx in range(1, 6)
                )
                expected_sanitized = tuple(sanitize_excel_text(x) for x in exp_tuple)
                if actual_tuple != expected_sanitized:
                    reasons.append(
                        f"Niezgodny wpis ostrzeżenia w Braki i ostrzeżenia (wiersz {row_idx})."
                    )

        return TakeoffXlsxVerificationResult(
            path=path,
            sheet_names=sheet_names,
            room_row_count=room_rows,
            material_row_count=material_rows,
            demolition_row_count=demo_rows,
            warning_row_count=warn_rows,
            formula_count=formula_count,
            all_sheets_have_draft_notice=all_draft,
            has_required_disclaimers=has_disclaimers,
            unexpected_formulas=tuple(unexpected_formulas),
            unsafe_text_cells=tuple(unsafe_cells),
            non_empty_price_cells=tuple(non_empty_prices),
            failure_reasons=tuple(reasons),
        )
    finally:
        wb.close()


def _set_formula_checked(cell: Any, value: str, num_format: str) -> None:
    if value.startswith("="):
        cell.value = value
        cell.number_format = num_format
    else:
        _set_text(cell, value)


def export_takeoff_xlsx(report: TakeoffReport, output_path: Path | str) -> TakeoffXlsxVerificationResult:
    """Export a 5-sheet Quantity Takeoff XLSX workbook atomically and verify read-back."""
    openpyxl, Alignment, Font, PatternFill, get_column_letter = _require_openpyxl()
    wb = openpyxl.Workbook()
    try:
        title_font = Font(bold=True, size=11, color="991B1B")
        hdr_font = Font(bold=True, size=10, color="0F172A")
        hdr_fill = PatternFill("solid", fgColor="E2E8F0")
        total_fill = PatternFill("solid", fgColor="F1F5F9")
        note_font = Font(italic=True, size=9, color="475569")
        wrap_left = Alignment(vertical="center", horizontal="left", wrap_text=True)

        def _init_sheet(ws: Any, headers: list[str], subtitle: str) -> None:
            _set_text(ws.cell(row=1, column=1), f"{DRAFT_DOCUMENT_NOTICE} — {subtitle}")
            ws.cell(row=1, column=1).font = title_font
            if len(headers) > 1:
                ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
            ws.row_dimensions[1].height = 22
            _set_text(
                ws.cell(row=2, column=1),
                f"Projekt: {report.project_id} ({report.project_name}) · Stan: {STATE_LABELS_PL.get(report.state, report.state.value)} · Profil: {report.profile.profile_name}",
            )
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

        # 1. Podsumowanie
        ws_sum = wb.active
        assert ws_sum is not None
        ws_sum.title = "Podsumowanie"
        _init_sheet(ws_sum, ["Pozycja", "Wartość", "Uwagi"], "Przedmiar ilościowy – podsumowanie")

        mode_label = (
            f"Próg KNR (otwory ≤ {format_pl_number(report.profile.deduction_threshold_m2, 2)} m² nieodliczane)"
            if report.profile.opening_deduction_mode == "knr_threshold"
            else "Dokładna geometria netto (wszystkie otwory odliczone)"
        )
        meta_rows = [
            ("Identyfikator projektu", report.project_id, ""),
            ("Nazwa projektu", report.project_name, ""),
            ("Stan modelu", STATE_LABELS_PL.get(report.state, report.state.value), ""),
            ("Profil przedmiarowy", report.profile.profile_name, ""),
            ("Tryb odliczeń otworów", mode_label, "Płytki ścienne zawsze odliczają otwory dokładnie na przecięciu."),
            (
                "Stan bazowy (rozbiórki)",
                report.baseline_project_id if report.has_diff else MISSING_VALUE_LABEL,
                "Porównanie z v0.7 aktywne" if report.has_diff else "Brak porównania różnicowego",
            ),
        ]
        for idx, (label, val, note) in enumerate(meta_rows, start=4):
            _set_text(ws_sum.cell(row=idx, column=1), label)
            _set_text(ws_sum.cell(row=idx, column=2), val)
            _set_text(ws_sum.cell(row=idx, column=3), note)
        _set_text(ws_sum.cell(row=10, column=1), "Liczba pomieszczeń")
        _set_numeric_or_missing(ws_sum.cell(row=10, column=2), report.room_count, _NUM_FMT_PCS)
        _set_text(ws_sum.cell(row=10, column=3), "")

        r_start = 4
        r_end = r_start + len(report.rooms) - 1
        sum_specs = [
            (11, "Podłogi łącznie [m²]", "G", _NUM_FMT_M2, "Powierzchnia geometryczna podłogi"),
            (12, "Sufity płaskie łącznie [m²]", "H", _NUM_FMT_M2, report.flat_ceiling_note_pl),
            (13, "Kubatura łącznie [m³]", "K", _NUM_FMT_M3, "Wymaga znanej wysokości każdego pokoju"),
            (14, "Ściany brutto [m²]", "L", _NUM_FMT_M2, ""),
            (15, "Otwory łącznie [m²]", "M", _NUM_FMT_M2, ""),
            (16, "Ściany netto [m²]", "N", _NUM_FMT_M2, ""),
            (17, "Tynki ścienne [m²]", "O", _NUM_FMT_M2, ""),
            (18, "Malowanie ścian [m²]", "P", _NUM_FMT_M2, ""),
            (19, "Płytki ścienne [m²]", "Q", _NUM_FMT_M2, ""),
            (20, "Płytki podłogowe [m²]", "R", _NUM_FMT_M2, ""),
            (21, "Okładziny podłogowe [m²]", "S", _NUM_FMT_M2, "Panele / parkiet / inne"),
            (22, "Malowanie sufitów płaskich [m²]", "T", _NUM_FMT_M2, ""),
            (23, "Listwy przypodłogowe [m]", "U", _NUM_FMT_M, "Odejmuje drzwi, przejścia oraz okna z parapetem 0 m"),
            (24, "Wskaźnik PN-70/B-02365 [m²]", "V", _NUM_FMT_M2, "Wyłącznie informacyjny (strop płaski 2.5D)"),
            (25, "Wskaźnik PN-ISO 9836 [m²]", "W", _NUM_FMT_M2, "Wyłącznie informacyjny (strop płaski 2.5D)"),
        ]
        for s_row, label, col, num_fmt, note in sum_specs:
            _set_text(ws_sum.cell(row=s_row, column=1), label)
            _set_formula_checked(
                ws_sum.cell(row=s_row, column=2),
                _guard_sum_formula("Pomieszczenia", col, r_start, r_end),
                num_fmt,
            )
            _set_text(ws_sum.cell(row=s_row, column=3), note)

        cur_row = 27
        if report.has_diff:
            diff_specs = [
                ("Rozbiórki ścian – długość osiowa [m]", report.total_demolished_wall_length_m, _NUM_FMT_M),
                ("Rozbiórki ścian – rzut [m²]", report.total_demolished_wall_area_footprint_m2, _NUM_FMT_M2),
                ("Rozbiórki ścian – objętość [m³]", report.total_demolished_wall_volume_m3, _NUM_FMT_M3),
                ("Nowe ściany – długość osiowa [m]", report.total_added_wall_length_m, _NUM_FMT_M),
                ("Nowe ściany – rzut [m²]", report.total_added_wall_area_footprint_m2, _NUM_FMT_M2),
                ("Nowe ściany – objętość [m³]", report.total_added_wall_volume_m3, _NUM_FMT_M3),
            ]
            for label, val, num_fmt in diff_specs:
                _set_text(ws_sum.cell(row=cur_row, column=1), label)
                _set_numeric_or_missing(ws_sum.cell(row=cur_row, column=2), val, num_fmt)
                _set_text(ws_sum.cell(row=cur_row, column=3), "Z porównania różnicowego v0.7")
                cur_row += 1
            cur_row += 1

        disclaimers = [
            ("Uwaga – sufity 2.5D", report.flat_ceiling_note_pl),
            ("Uwaga – normy powierzchni", report.height_norm_note_pl),
            ("Ostrzeżenie konstrukcyjne", report.structural_disclaimer_pl),
            (
                "Uwaga – ceny jednostkowe",
                "Czysty przedmiar ilościowy: kolumny 'Cena jedn. [PLN] (ręcznie)' i 'Wartość [PLN] (ręcznie)' są celowo puste.",
            ),
        ]
        for title_lbl, note_txt in disclaimers:
            _set_text(ws_sum.cell(row=cur_row, column=1), title_lbl)
            _set_text(ws_sum.cell(row=cur_row, column=2), note_txt)
            ws_sum.cell(row=cur_row, column=2).font = note_font
            ws_sum.merge_cells(start_row=cur_row, start_column=2, end_row=cur_row, end_column=3)
            ws_sum.cell(row=cur_row, column=2).alignment = wrap_left
            cur_row += 1

        ws_sum.column_dimensions["A"].width = 34
        ws_sum.column_dimensions["B"].width = 32
        ws_sum.column_dimensions["C"].width = 58

        # 2. Pomieszczenia
        room_headers = [
            "ID pokoju",
            "Nazwa",
            "Wykończenie podłogi",
            "Wykończenie ścian",
            "Wykończenie sufitu",
            "Wys. płytek [m]",
            "Podłoga [m²]",
            "Sufit płaski [m²]",
            "Obwód [m]",
            "Wysokość [m]",
            "Kubatura [m³]",
            "Ściany brutto [m²]",
            "Otwory [m²]",
            "Ściany netto [m²]",
            "Tynki [m²]",
            "Malowanie ścian [m²]",
            "Płytki ścienne [m²]",
            "Płytki podłogowe [m²]",
            "Okładziny podł. [m²]",
            "Malowanie sufitów [m²]",
            "Listwy [m]",
            "PN-70/B-02365 [m²]",
            "PN-ISO 9836 [m²]",
        ]
        ws_rooms = wb.create_sheet("Pomieszczenia")
        _init_sheet(ws_rooms, room_headers, "Przedmiar według pomieszczeń")
        for idx, rt in enumerate(report.rooms):
            row_idx = 4 + idx
            _set_text(ws_rooms.cell(row=row_idx, column=1), rt.room_id)
            _set_text(ws_rooms.cell(row=row_idx, column=2), rt.room_name)
            _set_text(ws_rooms.cell(row=row_idx, column=3), FLOOR_FINISH_LABELS_PL.get(rt.finish.floor_finish, rt.finish.floor_finish))
            _set_text(ws_rooms.cell(row=row_idx, column=4), WALL_FINISH_LABELS_PL.get(rt.finish.wall_finish, rt.finish.wall_finish))
            _set_text(ws_rooms.cell(row=row_idx, column=5), CEILING_FINISH_LABELS_PL.get(rt.finish.ceiling_finish, rt.finish.ceiling_finish))
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=6), rt.finish.tile_height_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=7), rt.floor_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=8), rt.ceiling_area_flat_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=9), rt.perimeter_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=10), rt.height_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=11), rt.volume_m3, _NUM_FMT_M3)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=12), rt.gross_wall_surface_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=13), rt.openings_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=14), rt.net_wall_surface_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=15), rt.plaster_wall_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=16), rt.paint_wall_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=17), rt.tile_wall_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=18), rt.floor_tiles_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=19), rt.flooring_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=20), rt.ceiling_paint_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=21), rt.baseboard_length_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=22), rt.norm_indicators.pn_70_b_02365_area_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_rooms.cell(row=row_idx, column=23), rt.norm_indicators.pn_iso_9836_area_m2, _NUM_FMT_M2)

        if report.rooms:
            footer_row = r_end + 1
            _set_text(ws_rooms.cell(row=footer_row, column=1), "RAZEM")
            ws_rooms.cell(row=footer_row, column=1).font = hdr_font
            for c_idx in range(1, 24):
                ws_rooms.cell(row=footer_row, column=c_idx).fill = total_fill
            sum_col_fmts = {
                7: ("G", _NUM_FMT_M2),
                8: ("H", _NUM_FMT_M2),
                11: ("K", _NUM_FMT_M3),
                12: ("L", _NUM_FMT_M2),
                13: ("M", _NUM_FMT_M2),
                14: ("N", _NUM_FMT_M2),
                15: ("O", _NUM_FMT_M2),
                16: ("P", _NUM_FMT_M2),
                17: ("Q", _NUM_FMT_M2),
                18: ("R", _NUM_FMT_M2),
                19: ("S", _NUM_FMT_M2),
                20: ("T", _NUM_FMT_M2),
                21: ("U", _NUM_FMT_M),
                22: ("V", _NUM_FMT_M2),
                23: ("W", _NUM_FMT_M2),
            }
            for c_idx, (col_letter, num_fmt) in sum_col_fmts.items():
                c = ws_rooms.cell(row=footer_row, column=c_idx)
                _set_formula_checked(c, _guard_sum_formula("Pomieszczenia", col_letter, r_start, r_end), num_fmt)
                c.font = hdr_font

        for c_idx in range(1, 24):
            ws_rooms.column_dimensions[get_column_letter(c_idx)].width = 16 if c_idx > 2 else 22

        # 3. Zestawienie materiałów (manual unit-price columns J, K strictly empty)
        mat_headers = [
            "ID pozycji",
            "Kategoria",
            "Pozycja",
            "Jednostka",
            "Ilość netto",
            "Zapas [%]",
            "Ilość brutto (do zamówienia)",
            "Kompletność",
            "Brakujące pokoje",
            "Cena jedn. [PLN] (ręcznie)",
            "Wartość [PLN] (ręcznie)",
            "Uwagi",
        ]
        ws_mat = wb.create_sheet("Zestawienie materiałów")
        _init_sheet(ws_mat, mat_headers, "Zestawienie materiałów i robót (ilościowe)")
        for idx, m in enumerate(report.materials):
            row_idx = 4 + idx
            _set_text(ws_mat.cell(row=row_idx, column=1), m.line_id)
            _set_text(ws_mat.cell(row=row_idx, column=2), MATERIAL_CATEGORY_LABELS_PL.get(m.category, m.category))
            _set_text(ws_mat.cell(row=row_idx, column=3), m.label_pl)
            _set_text(ws_mat.cell(row=row_idx, column=4), UNIT_LABELS_PL.get(m.unit, m.unit))
            num_fmt = _NUM_FMT_PCS if m.unit == "pcs" else (_NUM_FMT_M if m.unit == "m" else (_NUM_FMT_M3 if m.unit == "m3" else _NUM_FMT_M2))
            _set_numeric_or_missing(ws_mat.cell(row=row_idx, column=5), m.quantity.net, num_fmt)
            _set_numeric_or_missing(ws_mat.cell(row=row_idx, column=6), m.quantity.waste_pct, _NUM_FMT_PCT)
            _set_formula_checked(ws_mat.cell(row=row_idx, column=7), _gross_formula(row_idx), num_fmt)
            _set_text(ws_mat.cell(row=row_idx, column=8), "Kompletne" if m.is_complete else "Niekompletne")
            _set_text(ws_mat.cell(row=row_idx, column=9), ", ".join(m.missing_room_ids) if m.missing_room_ids else "")
            _set_text(ws_mat.cell(row=row_idx, column=12), m.note_pl or "")
        for c_idx, width in enumerate((22, 22, 36, 10, 14, 11, 20, 14, 20, 20, 20, 42), start=1):
            ws_mat.column_dimensions[get_column_letter(c_idx)].width = width

        # 4. Rozbiórki i nowe
        demo_headers = [
            "diff_id",
            "Element",
            "Zmiana",
            "ID baza",
            "ID cel",
            "Typ konstrukcyjny",
            "Długość / szer. [m]",
            "Grubość [m]",
            "Wysokość [m]",
            "Pow. rzutu [m²]",
            "Pow. pionowa [m²]",
            "Objętość [m³]",
            "Poziom ostrzeżenia",
            "Kody ostrzeżeń",
        ]
        ws_demo = wb.create_sheet("Rozbiórki i nowe")
        _init_sheet(ws_demo, demo_headers, "Rozbiórki, nowe ściany, zamurowania i wykucia")
        for idx, d in enumerate(report.demolition_and_new):
            row_idx = 4 + idx
            _set_text(ws_demo.cell(row=row_idx, column=1), d.diff_id)
            _set_text(ws_demo.cell(row=row_idx, column=2), "Ściana" if d.element_kind == "wall" else "Otwór")
            _set_text(ws_demo.cell(row=row_idx, column=3), _change_label_pl(d.element_kind, d.change_kind))
            _set_text(ws_demo.cell(row=row_idx, column=4), d.baseline_id or "")
            _set_text(ws_demo.cell(row=row_idx, column=5), d.target_id or "")
            _set_text(ws_demo.cell(row=row_idx, column=6), _structural_label_pl(d.structural_type))
            _set_numeric_or_missing(ws_demo.cell(row=row_idx, column=7), d.length_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_demo.cell(row=row_idx, column=8), d.thickness_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_demo.cell(row=row_idx, column=9), d.height_m, _NUM_FMT_M)
            _set_numeric_or_missing(ws_demo.cell(row=row_idx, column=10), d.area_footprint_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_demo.cell(row=row_idx, column=11), d.area_elevation_m2, _NUM_FMT_M2)
            _set_numeric_or_missing(ws_demo.cell(row=row_idx, column=12), d.volume_m3, _NUM_FMT_M3)
            _set_text(
                ws_demo.cell(row=row_idx, column=13),
                WARNING_SEVERITY_LABELS_PL.get(d.warning_severity, d.warning_severity) if d.warning_severity else "",
            )
            _set_text(ws_demo.cell(row=row_idx, column=14), ", ".join(d.warning_codes))
        for c_idx in range(1, 15):
            ws_demo.column_dimensions[get_column_letter(c_idx)].width = 20 if c_idx in (1, 6, 14) else 15

        # 5. Braki i ostrzeżenia
        warn_headers = ["Źródło", "Kod", "Poziom", "ID elementu", "Opis"]
        ws_warn = wb.create_sheet("Braki i ostrzeżenia")
        _init_sheet(ws_warn, warn_headers, "Braki pomiarów i ostrzeżenia bezpieczeństwa")
        for idx, (src, code, sev, eid, msg) in enumerate(_expected_warning_rows(report)):
            row_idx = 4 + idx
            _set_text(ws_warn.cell(row=row_idx, column=1), src)
            _set_text(ws_warn.cell(row=row_idx, column=2), code)
            _set_text(ws_warn.cell(row=row_idx, column=3), sev)
            _set_text(ws_warn.cell(row=row_idx, column=4), eid)
            _set_text(ws_warn.cell(row=row_idx, column=5), msg)
            ws_warn.cell(row=row_idx, column=5).alignment = wrap_left
        for c_idx, width in enumerate((22, 30, 16, 20, 72), start=1):
            ws_warn.column_dimensions[get_column_letter(c_idx)].width = width

        out_path = Path(output_path)
        tmp_path = _create_temp_path(out_path)
        try:
            wb.save(tmp_path)
            _fsync_file(tmp_path)
            result = verify_takeoff_xlsx(tmp_path, report)
            if not result.is_valid:
                raise TakeoffExportVerificationError(
                    "Wygenerowany plik XLSX przedmiaru nie przeszedł kontroli integralności",
                    result.failure_reasons,
                )
            os.replace(tmp_path, out_path)
            return TakeoffXlsxVerificationResult(
                path=out_path,
                sheet_names=result.sheet_names,
                room_row_count=result.room_row_count,
                material_row_count=result.material_row_count,
                demolition_row_count=result.demolition_row_count,
                warning_row_count=result.warning_row_count,
                formula_count=result.formula_count,
                all_sheets_have_draft_notice=result.all_sheets_have_draft_notice,
                has_required_disclaimers=result.has_required_disclaimers,
                unexpected_formulas=result.unexpected_formulas,
                unsafe_text_cells=result.unsafe_text_cells,
                non_empty_price_cells=result.non_empty_price_cells,
                failure_reasons=result.failure_reasons,
            )
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# Core CSV (UTF-8 BOM, `;`) & JSON exports (zero optional dependencies)
# ---------------------------------------------------------------------------


def _csv_num_or_missing(value: float | None, decimals: int = 2) -> str:
    if value is None:
        return MISSING_VALUE_LABEL
    return format_pl_number(value, decimals)


def verify_takeoff_csv(path: Path, report: TakeoffReport) -> TakeoffCsvVerificationResult:
    """Read back a UTF-8 BOM CSV takeoff export and verify notices, headers, IDs, prices, and safety."""
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    reasons: list[str] = []
    if not has_bom:
        reasons.append("Plik CSV nie zawiera nagłówka UTF-8 BOM.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        reasons.append(f"Nieprawidłowe kodowanie UTF-8 w pliku CSV: {exc}.")
        return TakeoffCsvVerificationResult(
            path=path,
            has_utf8_bom=has_bom,
            has_draft_notice=False,
            material_row_count=0,
            unsafe_cells=(),
            failure_reasons=tuple(reasons),
        )
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=";"))
    except csv.Error as exc:
        reasons.append(f"Błąd składni CSV: {exc}.")
        return TakeoffCsvVerificationResult(
            path=path,
            has_utf8_bom=has_bom,
            has_draft_notice=False,
            material_row_count=0,
            unsafe_cells=(),
            failure_reasons=tuple(reasons),
        )

    banner = rows[0][0] if rows and rows[0] else ""
    has_draft = DRAFT_DOCUMENT_NOTICE in banner
    if not has_draft:
        reasons.append(f"Brak klauzuli '{DRAFT_DOCUMENT_NOTICE}' w pierwszym wierszu CSV.")
    for required_note in (
        report.flat_ceiling_note_pl,
        report.height_norm_note_pl,
        report.structural_disclaimer_pl,
    ):
        if required_note not in banner:
            reasons.append(f"Brak wymaganego zastrzeżenia w wierszu 1 CSV: '{required_note[:40]}...'.")

    if len(rows) < 2 or rows[1] != EXPECTED_CSV_HEADERS:
        reasons.append("Nieprawidłowy wiersz nagłówkowy w pliku CSV.")

    data_rows = rows[2:] if len(rows) >= 2 else []
    if len(data_rows) != len(report.materials):
        reasons.append(
            f"Nieprawidłowa liczba wierszy materiałów w CSV ({len(data_rows)} != {len(report.materials)})."
        )
    else:
        for idx, (row, m) in enumerate(zip(data_rows, report.materials, strict=True), start=3):
            if len(row) != len(EXPECTED_CSV_HEADERS):
                reasons.append(f"Nieprawidłowa liczba kolumn w wierszu {idx} CSV.")
                continue
            if row[0] != sanitize_excel_text(m.line_id):
                reasons.append(f"Niezgodne ID pozycji w wierszu {idx} CSV.")
            if row[9] != "":
                reasons.append(f"Kolumna ręcznej ceny jednostkowej w wierszu {idx} CSV nie jest pusta.")

    unsafe: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, cell in enumerate(row, start=1):
            if is_formula_injection_risk(cell):
                unsafe.append(f"R{r_idx}C{c_idx}={cell[:40]!r}")
    if unsafe:
        reasons.append(f"Wykryto niezabezpieczone komórki CSV: {', '.join(unsafe[:5])}.")
    return TakeoffCsvVerificationResult(
        path=path,
        has_utf8_bom=has_bom,
        has_draft_notice=has_draft,
        material_row_count=len(data_rows),
        unsafe_cells=tuple(unsafe),
        failure_reasons=tuple(reasons),
    )


def export_takeoff_csv(report: TakeoffReport, output_path: Path | str) -> TakeoffCsvVerificationResult:
    """Export the quantity takeoff material summary atomically as Polish-Excel CSV (UTF-8 BOM, ``;``)."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            sanitize_excel_text(
                " | ".join(
                    (
                        DRAFT_DOCUMENT_NOTICE,
                        f"Projekt: {report.project_id} ({report.project_name})",
                        report.flat_ceiling_note_pl,
                        report.height_norm_note_pl,
                        report.structural_disclaimer_pl,
                    )
                )
            )
        ]
    )
    writer.writerow(EXPECTED_CSV_HEADERS)
    for m in report.materials:
        decimals = 0 if m.unit == "pcs" else 2
        writer.writerow(
            [
                sanitize_excel_text(m.line_id),
                sanitize_excel_text(MATERIAL_CATEGORY_LABELS_PL.get(m.category, m.category)),
                sanitize_excel_text(m.label_pl),
                sanitize_excel_text(UNIT_LABELS_PL.get(m.unit, m.unit)),
                sanitize_excel_text(_csv_num_or_missing(m.quantity.net, decimals)),
                sanitize_excel_text(format_pl_number(m.quantity.waste_pct, 1)),
                sanitize_excel_text(_csv_num_or_missing(m.quantity.gross, decimals)),
                sanitize_excel_text("Kompletne" if m.is_complete else "Niekompletne"),
                sanitize_excel_text(", ".join(m.missing_room_ids)),
                "",
                sanitize_excel_text(m.note_pl or ""),
            ]
        )

    out_path = Path(output_path)
    data = buf.getvalue().encode("utf-8-sig")
    tmp_path = _write_temp_bytes_synced(out_path, data)
    try:
        result = verify_takeoff_csv(tmp_path, report)
        if not result.is_valid:
            raise TakeoffExportVerificationError(
                "Wygenerowany plik CSV przedmiaru nie przeszedł kontroli integralności",
                result.failure_reasons,
            )
        os.replace(tmp_path, out_path)
        return TakeoffCsvVerificationResult(
            path=out_path,
            has_utf8_bom=result.has_utf8_bom,
            has_draft_notice=result.has_draft_notice,
            material_row_count=result.material_row_count,
            unsafe_cells=result.unsafe_cells,
            failure_reasons=result.failure_reasons,
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def verify_takeoff_json(path: Path, report: TakeoffReport) -> TakeoffJsonVerificationResult:
    """Read back and validate a serialized ``TakeoffReport`` JSON export."""
    reasons: list[str] = []
    try:
        raw = path.read_text(encoding="utf-8")
        loaded = TakeoffReport.model_validate_json(raw)
    except (UnicodeDecodeError, ValidationError, ValueError, OSError) as exc:
        reasons.append(f"Nieprawidłowy plik JSON przedmiaru: {exc}.")
        return TakeoffJsonVerificationResult(
            path=path,
            has_draft_notice=False,
            room_count=0,
            material_count=0,
            failure_reasons=tuple(reasons),
        )
    has_draft = loaded.draft_notice == DRAFT_DOCUMENT_NOTICE
    if not has_draft:
        reasons.append(f"Nieprawidłowa klauzula robocza w JSON: {loaded.draft_notice!r}.")
    if loaded != report:
        reasons.append("Odczytany JSON przedmiaru różni się od modelu źródłowego.")
    return TakeoffJsonVerificationResult(
        path=path,
        has_draft_notice=has_draft,
        room_count=len(loaded.rooms),
        material_count=len(loaded.materials),
        failure_reasons=tuple(reasons),
    )


def export_takeoff_json(report: TakeoffReport, output_path: Path | str) -> TakeoffJsonVerificationResult:
    """Export ``TakeoffReport`` as formatted UTF-8 JSON atomically and verify round-trip."""
    out_path = Path(output_path)
    data = (report.model_dump_json(indent=2) + "\n").encode("utf-8")
    tmp_path = _write_temp_bytes_synced(out_path, data)
    try:
        result = verify_takeoff_json(tmp_path, report)
        if not result.is_valid:
            raise TakeoffExportVerificationError(
                "Wygenerowany plik JSON przedmiaru nie przeszedł kontroli integralności",
                result.failure_reasons,
            )
        os.replace(tmp_path, out_path)
        return TakeoffJsonVerificationResult(
            path=out_path,
            has_draft_notice=result.has_draft_notice,
            room_count=result.room_count,
            material_count=result.material_count,
            failure_reasons=result.failure_reasons,
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
