"""Verified offline exporters for Business Pilot reports (v1.0 – TASK 010B).

Supported formats:
- ``JSON``: canonical ``PilotReportPayload`` (cohort summary + per-case evaluations), roundtrip verified.
- ``CSV``: UTF-8 with BOM, ``;`` delimiter, formula-injection neutralized, reopened & audited.
- ``PDF``: core ``reportlab`` A4 report using ``_ensure_unicode_fonts()`` (Polish UTF-8), reopened & audited via ``pypdf``.
- ``XLSX``: optional ``[docs]`` group (``openpyxl``); 5 sheets with draft notice and formula-injection guard,
  reopened & audited. Raises ``DocsDependencyError`` (mapped to HTTP 501) when ``openpyxl`` is missing.
"""

from __future__ import annotations

import csv
import io
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from pydantic import BaseModel, ConfigDict, ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from scan2plan.documentation import (
    is_formula_injection_risk,
    sanitize_excel_text,
    sanitize_xml_text,
)
from scan2plan.pdf_export import _ensure_unicode_fonts, _normalize_whitespace
from scan2plan.pilot_engine import summarize_pilot_cohort
from scan2plan.pilot_models import (
    PILOT_DISCLAIMER_PL,
    PILOT_DRAFT_NOTICE_PL,
    PilotCaseEvaluation,
    PilotCohortSummary,
)
from scan2plan.xlsx_export import _require_openpyxl

MISSING_PL: str = "brak danych"

PILOT_XLSX_SHEETS: tuple[str, ...] = (
    "Podsumowanie",
    "Dokladnosc_pokoi",
    "Probki_kontrolne",
    "Czasy",
    "Checklista_i_uwagi",
)

_PHASE_LABELS_PL: dict[str, str] = {
    "field_measurement": "Pomiar w terenie",
    "underlay_calibration": "Kalibracja podkładu",
    "vectorization_editing": "Wektoryzacja i edycja",
    "documentation_photos": "Dokumentacja i zdjęcia",
    "takeoff_export": "Przedmiar i eksport",
    "review_qa": "Przegląd i kontrola jakości",
    "other": "Inne",
}

_ROLE_LABELS_PL: dict[str, str] = {
    "operator": "Operator",
    "architect": "Architekt",
    "inspector": "Inspektor",
    "owner": "Właściciel",
    "other": "Inny",
}

_CHECKLIST_LABELS_PL: dict[str, str] = {
    "pending": "Do wykonania",
    "passed": "Zaliczone",
    "failed": "Niezaliczone",
    "not_applicable": "Nie dotyczy",
}

_STATUS_LABELS_PL: dict[str, str] = {
    "draft": "Szkic",
    "in_progress": "W toku",
    "completed": "Zakończony",
    "archived": "Zarchiwizowany",
}

_EQUIPMENT_LABELS_PL: dict[str, str] = {
    "laser_rangefinder": "Dalmierz laserowy",
    "tape_measure": "Taśma stalowa",
    "android_camera": "Aparat Android",
    "ios_lidar": "iOS LiDAR",
    "archival_underlay": "Podkład archiwalny",
    "voice_recorder": "Nagranie głosowe",
    "other": "Inny",
}

_METHOD_LABELS_PL: dict[str, str] = {
    "triangulation": "Triangulacja (dalmierz)",
    "underlay_vectorization": "Wektoryzacja podkładu",
    "editor_manual": "Ręcznie w edytorze",
    "imported_scan": "Import skanu",
    "mixed": "Mieszana",
}

_MATCH_LABELS_PL: dict[str, str] = {
    "id": "ID",
    "geometry": "Geometria",
    "none": "Brak pary",
}

_SOURCE_LABELS_PL: dict[str, str] = {
    "manual_measurement": "Pomiar ręczny",
    "laser_measurement": "Dalmierz laserowy",
    "roomplan": "Apple RoomPlan",
    "arkit": "ARKit",
    "arcore": "ARCore",
    "imported_pdf": "Importowany PDF",
    "imported_dxf": "Importowany DXF",
    "archived_document": "Dokument archiwalny",
    "user_statement": "Deklaracja użytkownika",
    "video_estimation": "Estymacja z filmu",
    "ai_estimation": "Propozycja AI",
    "calculated": "Wyliczone przez program",
}


class PilotReportPayload(BaseModel):
    """Canonical JSON bundle exported for a pilot cohort (1 or more apartments)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: str = "1.0"
    draft_notice: str = PILOT_DRAFT_NOTICE_PL
    disclaimer_pl: str = PILOT_DISCLAIMER_PL
    cohort: PilotCohortSummary
    cases: tuple[PilotCaseEvaluation, ...]


@dataclass(frozen=True, slots=True)
class PilotExportVerification:
    """Post-export verification receipt for JSON / CSV / PDF / XLSX pilot reports."""

    format: str
    path: Path
    size_bytes: int
    case_count: int
    page_count: int | None = None
    sheet_names: tuple[str, ...] = ()
    failure_reasons: tuple[str, ...] = ()

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


class PilotExportVerificationError(RuntimeError):
    """Raised when a generated pilot export fails integrity checks."""

    def __init__(self, result: PilotExportVerification) -> None:
        self.result = result
        super().__init__(
            f"Raport pilotażowy ({result.format}) nie przeszedł weryfikacji: "
            + "; ".join(result.failure_reasons)
        )


def build_pilot_report_payload(evaluations: Sequence[PilotCaseEvaluation]) -> PilotReportPayload:
    """Build a canonical cohort report payload from evaluated pilot cases."""
    cohort = summarize_pilot_cohort(evaluations)
    return PilotReportPayload(
        cohort=cohort,
        cases=tuple(evaluations),
    )


def _fmt_num(value: float | None, decimals: int = 2, suffix: str = "") -> str:
    if value is None:
        return MISSING_PL
    text = f"{value:.{decimals}f}".replace(".", ",")
    return f"{text}{suffix}" if suffix else text


def _safe_csv_cell(value: str | None) -> str:
    if value is None:
        return MISSING_PL
    return sanitize_excel_text(value)


def _safe_pdf_text(value: str | None) -> str:
    if value is None:
        return MISSING_PL
    cleaned = sanitize_xml_text(value)
    if not cleaned.strip():
        return MISSING_PL
    return xml_escape(cleaned)


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def verify_pilot_json(path: Path, expected_cases: int) -> PilotExportVerification:
    reasons: list[str] = []
    if not path.is_file():
        return PilotExportVerification("json", path, 0, 0, failure_reasons=("Brak pliku JSON.",))
    raw = path.read_bytes()
    try:
        parsed = PilotReportPayload.model_validate_json(raw)
    except (ValidationError, ValueError) as exc:
        return PilotExportVerification(
            "json", path, len(raw), 0, failure_reasons=(f"Niepoprawny JSON: {exc}",)
        )
    if len(parsed.cases) != expected_cases:
        reasons.append(f"Oczekiwano {expected_cases} przypadków, odczytano {len(parsed.cases)}.")
    if parsed.draft_notice != PILOT_DRAFT_NOTICE_PL:
        reasons.append("Brak wymaganego oznaczenia roboczego.")
    if parsed.disclaimer_pl != PILOT_DISCLAIMER_PL:
        reasons.append("Brak wymaganego zastrzeżenia pilotażowego.")
    return PilotExportVerification("json", path, len(raw), len(parsed.cases), failure_reasons=tuple(reasons))


def export_pilot_json(
    evaluations: Sequence[PilotCaseEvaluation],
    output_path: Path | str,
) -> PilotExportVerification:
    payload = build_pilot_report_payload(evaluations)
    raw = (payload.model_dump_json(indent=2) + "\n").encode("utf-8")
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        check = verify_pilot_json(tmp_path, expected_cases=len(evaluations))
        if not check.is_valid:
            raise PilotExportVerificationError(check)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return PilotExportVerification("json", target, len(raw), len(evaluations))


# ---------------------------------------------------------------------------
# CSV (UTF-8 BOM, semicolon delimiter)
# ---------------------------------------------------------------------------


def _build_pilot_csv_bytes(payload: PilotReportPayload) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow([PILOT_DRAFT_NOTICE_PL])
    writer.writerow([PILOT_DISCLAIMER_PL])
    writer.writerow(
        [
            "case_id",
            "title",
            "status",
            "ready_for_rollout_review",
            "checklist_completion_pct",
            "control_samples",
            "control_mae_mm",
            "control_max_abs_mm",
            "area_mae_m2",
            "area_max_abs_pct",
            "actual_minutes",
            "baseline_coverage",
            "paired_baseline_minutes",
            "paired_saved_minutes",
            "paired_saved_pct",
            "blockers",
            "high_findings",
            "notes",
        ]
    )
    for ev in payload.cases:
        c = ev.case
        t = ev.time_summary
        m = ev.model_accuracy
        writer.writerow(
            [
                _safe_csv_cell(c.case_id),
                _safe_csv_cell(c.title),
                _safe_csv_cell(_STATUS_LABELS_PL.get(c.status, c.status)),
                "TAK" if ev.ready_for_rollout_review else "NIE",
                _fmt_num(ev.checklist_summary.completion_pct, 1),
                str(ev.control_accuracy.sample_count),
                _fmt_num(ev.control_accuracy.mae_mm, 1),
                _fmt_num(ev.control_accuracy.max_abs_error_mm, 1),
                _fmt_num(m.area_mae_m2 if m else None, 3),
                _fmt_num(m.area_max_abs_pct if m else None, 2),
                _fmt_num(t.total_actual_minutes, 1),
                f"{t.baseline_coverage_count}/{t.total_entry_count}",
                _fmt_num(t.total_baseline_minutes, 1),
                _fmt_num(t.total_saved_minutes, 1),
                _fmt_num(t.total_saved_pct, 1),
                str(ev.feedback_summary.blocker_count),
                str(ev.feedback_summary.high_count),
                _safe_csv_cell(c.notes),
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def verify_pilot_csv(path: Path, expected_cases: int) -> PilotExportVerification:
    if not path.is_file():
        return PilotExportVerification("csv", path, 0, 0, failure_reasons=("Brak pliku CSV.",))
    raw = path.read_bytes()
    reasons: list[str] = []
    if not raw.startswith(b"\xef\xbb\xbf"):
        reasons.append("Brak znacznika UTF-8 BOM.")
    text = raw.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    if len(rows) < 3:
        reasons.append("Niekompletny nagłówek CSV.")
    else:
        if not rows[0] or rows[0][0] != PILOT_DRAFT_NOTICE_PL:
            reasons.append("Brak wymaganego oznaczenia roboczego w CSV.")
        if not rows[1] or rows[1][0] != PILOT_DISCLAIMER_PL:
            reasons.append("Brak wymaganego zastrzeżenia pilotażowego w CSV.")
    data_rows = max(0, len(rows) - 3)
    if data_rows != expected_cases:
        reasons.append(f"Oczekiwano {expected_cases} wierszy przypadków, odczytano {data_rows}.")
    return PilotExportVerification("csv", path, len(raw), data_rows, failure_reasons=tuple(reasons))


def export_pilot_csv(
    evaluations: Sequence[PilotCaseEvaluation],
    output_path: Path | str,
) -> PilotExportVerification:
    payload = build_pilot_report_payload(evaluations)
    raw = _build_pilot_csv_bytes(payload)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        check = verify_pilot_csv(tmp_path, expected_cases=len(evaluations))
        if not check.is_valid:
            raise PilotExportVerificationError(check)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return PilotExportVerification("csv", target, len(raw), len(evaluations))


# ---------------------------------------------------------------------------
# PDF (core reportlab + pypdf verification)
# ---------------------------------------------------------------------------


def _build_pilot_pdf_bytes(payload: PilotReportPayload) -> bytes:
    font_reg, font_bold = _ensure_unicode_fonts()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="Raport pilotażowy Scan2Plan AI",
    )

    s_title = ParagraphStyle("title", fontName=font_bold, fontSize=14, leading=18, textColor=colors.HexColor("#0f172a"))
    s_notice = ParagraphStyle("notice", fontName=font_bold, fontSize=8.5, leading=11, textColor=colors.HexColor("#991b1b"))
    s_h2 = ParagraphStyle("h2", fontName=font_bold, fontSize=10.5, leading=14, spaceBefore=8, spaceAfter=3, textColor=colors.HexColor("#1e293b"))
    s_body = ParagraphStyle("body", fontName=font_reg, fontSize=8.5, leading=11, textColor=colors.HexColor("#1e293b"))
    s_small = ParagraphStyle("small", fontName=font_reg, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#475569"))

    story: list[Any] = [
        Paragraph(_safe_pdf_text(PILOT_DRAFT_NOTICE_PL), s_notice),
        Spacer(1, 2 * mm),
        Paragraph("Raport pilotażowy Scan2Plan AI (v1.0 – Business Pilot)", s_title),
        Paragraph(_safe_pdf_text(PILOT_DISCLAIMER_PL), s_small),
        Spacer(1, 4 * mm),
    ]

    co = payload.cohort
    story.append(Paragraph("1. Podsumowanie zbiorcze pilotażu", s_h2))
    cohort_rows = [
        ["Wskaźnik", "Wartość"],
        ["Liczba mieszkań (przypadków)", str(co.case_count)],
        ["Zakończone / gotowe do przeglądu (informacyjnie)", f"{co.completed_case_count} / {co.ready_for_rollout_review_count}"],
        ["Próbki kontrolne łącznie", str(co.total_control_samples)],
        ["Ważone MAE / max błąd długości", f"{_fmt_num(co.control_mae_mm, 1, ' mm')} / {_fmt_num(co.control_max_abs_mm, 1, ' mm')}"],
        ["Mieszkania porównane z modelem referencyjnym", str(co.model_compared_case_count)],
        ["Średnie MAE powierzchni / max błąd (%)", f"{_fmt_num(co.mean_area_mae_m2, 3, ' m²')} / {_fmt_num(co.max_area_abs_pct, 2, '%')}"],
        ["Łączny czas pracy", _fmt_num(co.total_actual_minutes, 1, " min")],
        ["Pokrycie czasem bazowym (wpisy)", f"{co.total_baseline_coverage_count}/{co.total_time_entries}"],
        [
            "Oszczędność czasu (tylko wpisy z bazą)",
            f"{_fmt_num(co.paired_saved_minutes, 1, ' min')} ({_fmt_num(co.paired_saved_pct, 1, '%')})",
        ],
        ["Uwagi BLOCKER / HIGH", f"{co.total_blocker_count} / {co.total_high_count}"],
    ]
    tbl = Table(cohort_rows, colWidths=[95 * mm, 82 * mm], repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), font_bold),
                ("FONTNAME", (0, 1), (-1, -1), font_reg),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(tbl)
    story.append(Spacer(1, 3 * mm))

    if not payload.cases:
        story.append(Paragraph("Brak zapisanych przypadków pilotażowych.", s_body))

    for idx, ev in enumerate(payload.cases, start=1):
        c = ev.case
        story.append(Paragraph(f"{idx + 1}. {_safe_pdf_text(c.title)} ({_safe_pdf_text(c.case_id)})", s_h2))
        eq_pl = ", ".join(_EQUIPMENT_LABELS_PL.get(e, e) for e in c.equipment) if c.equipment else MISSING_PL
        method_pl = _METHOD_LABELS_PL.get(c.capture_method, c.capture_method)
        meta = (
            f"Status: {_STATUS_LABELS_PL.get(c.status, c.status)} | "
            f"Metoda: {method_pl} | "
            f"Sprzęt: {eq_pl} | "
            f"Checklista: {_fmt_num(ev.checklist_summary.completion_pct, 1, '%')} "
            f"(zaliczone {ev.checklist_summary.passed_count}/{ev.checklist_summary.total_count})"
        )
        story.append(Paragraph(_safe_pdf_text(meta), s_small))
        if ev.readiness_blockers_pl:
            story.append(
                Paragraph(
                    "Ograniczenia gotowości: " + _safe_pdf_text("; ".join(ev.readiness_blockers_pl)),
                    s_notice,
                )
            )
        story.append(Spacer(1, 1.5 * mm))

        case_rows = [
            ["Obszar", "Wynik"],
            [
                f"Próbki kontrolne (tol. ±{_fmt_num(ev.control_accuracy.tolerance_mm, 1, ' mm')})",
                (
                    f"n={ev.control_accuracy.sample_count}, "
                    f"MAE={_fmt_num(ev.control_accuracy.mae_mm, 1, ' mm')}, "
                    f"max={_fmt_num(ev.control_accuracy.max_abs_error_mm, 1, ' mm')}"
                ),
            ],
            [
                "Porównanie z modelem referencyjnym",
                (
                    f"pokoje={ev.model_accuracy.matched_room_count}, "
                    f"MAE={_fmt_num(ev.model_accuracy.area_mae_m2, 3, ' m²')}, "
                    f"max={_fmt_num(ev.model_accuracy.area_max_abs_pct, 2, '%')}"
                    if ev.model_accuracy
                    else MISSING_PL
                ),
            ],
            [
                "Czas pracy i oszczędność (parowane)",
                (
                    f"łącznie={_fmt_num(ev.time_summary.total_actual_minutes, 1, ' min')}, "
                    f"baza={ev.time_summary.baseline_coverage_count}/{ev.time_summary.total_entry_count}, "
                    f"oszcz.={_fmt_num(ev.time_summary.total_saved_minutes, 1, ' min')} "
                    f"({_fmt_num(ev.time_summary.total_saved_pct, 1, '%')})"
                ),
            ],
        ]
        ctbl = Table(case_rows, colWidths=[68 * mm, 109 * mm], repeatRows=1)
        ctbl.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, 0), font_bold),
                    ("FONTNAME", (0, 1), (-1, -1), font_reg),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.8),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]
            )
        )
        story.append(ctbl)

        if c.feedback:
            story.append(Spacer(1, 1.5 * mm))
            story.append(Paragraph("Uwagi uczestników:", s_body))
            for fb in c.feedback[:12]:
                role_pl = _ROLE_LABELS_PL.get(fb.actor_role, fb.actor_role)
                line = f"• [{fb.severity}] ({role_pl}, {fb.area}): {fb.message_pl}"
                story.append(Paragraph(_safe_pdf_text(line), s_small))
            if len(c.feedback) > 12:
                story.append(Paragraph(f"… oraz {len(c.feedback) - 12} kolejnych uwag (pełna lista w JSON/XLSX).", s_small))
        story.append(Spacer(1, 3 * mm))

    doc.build(story)
    return buf.getvalue()


def verify_pilot_pdf(path: Path, expected_cases: int) -> PilotExportVerification:
    if not path.is_file():
        return PilotExportVerification("pdf", path, 0, 0, failure_reasons=("Brak pliku PDF.",))
    raw = path.read_bytes()
    reasons: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(raw))
        pages = len(reader.pages)
        text = _normalize_whitespace(" ".join((p.extract_text() or "") for p in reader.pages))
    except (PdfReadError, ValueError, OSError) as exc:
        return PilotExportVerification(
            "pdf", path, len(raw), 0, failure_reasons=(f"Nie udało się otworzyć PDF: {exc}",)
        )
    if pages < 1:
        reasons.append("PDF nie zawiera żadnych stron.")
    if _normalize_whitespace(PILOT_DRAFT_NOTICE_PL) not in text:
        reasons.append("Brak wymaganego oznaczenia roboczego w PDF.")
    if "RAPORT PILOTAŻOWY" not in text:
        reasons.append("Brak wymaganego zastrzeżenia pilotażowego w PDF.")
    expected_count_marker = _normalize_whitespace(f"Liczba mieszkań (przypadków) {expected_cases}")
    if expected_count_marker not in text:
        reasons.append(f"Nie zgodna liczba mieszkań w nagłówku PDF (oczekiwano {expected_cases}).")
    return PilotExportVerification(
        "pdf", path, len(raw), expected_cases, page_count=pages, failure_reasons=tuple(reasons)
    )


def export_pilot_pdf(
    evaluations: Sequence[PilotCaseEvaluation],
    output_path: Path | str,
) -> PilotExportVerification:
    payload = build_pilot_report_payload(evaluations)
    raw = _build_pilot_pdf_bytes(payload)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        check = verify_pilot_pdf(tmp_path, expected_cases=len(evaluations))
        if not check.is_valid:
            raise PilotExportVerificationError(check)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return PilotExportVerification("pdf", target, len(raw), len(evaluations), page_count=check.page_count)


# ---------------------------------------------------------------------------
# Optional XLSX ([docs] openpyxl)
# ---------------------------------------------------------------------------


def _set_cell_text(cell: Any, value: str | None) -> None:
    cell.value = sanitize_excel_text(value) if value is not None else MISSING_PL
    cell.data_type = "s"


def _set_cell_num(cell: Any, value: float | None, num_format: str) -> None:
    if value is None:
        cell.value = MISSING_PL
    else:
        cell.value = value
        cell.number_format = num_format


def verify_pilot_xlsx(path: Path, expected_cases: int) -> PilotExportVerification:
    openpyxl, _alignment, _font, _fill, _get_col = _require_openpyxl()
    if not path.is_file():
        return PilotExportVerification("xlsx", path, 0, 0, failure_reasons=("Brak pliku XLSX.",))
    raw = path.read_bytes()
    reasons: list[str] = []
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
    try:
        sheets = tuple(wb.sheetnames)
        if sheets != PILOT_XLSX_SHEETS:
            reasons.append(f"Nieoczekiwane arkusze XLSX: {sheets}.")
        for sname in sheets:
            ws = wb[sname]
            if str(ws.cell(row=1, column=1).value or "") != PILOT_DRAFT_NOTICE_PL:
                reasons.append(f"Arkusz '{sname}' nie ma wymaganego oznaczenia roboczego.")
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str) and is_formula_injection_risk(val):
                        reasons.append(f"Niebezpieczna zawartość formuły w arkuszu '{sname}': {val[:40]}.")
                        break
    finally:
        wb.close()
    return PilotExportVerification(
        "xlsx", path, len(raw), expected_cases, sheet_names=sheets, failure_reasons=tuple(reasons)
    )


def export_pilot_xlsx(
    evaluations: Sequence[PilotCaseEvaluation],
    output_path: Path | str,
) -> PilotExportVerification:
    openpyxl, alignment_cls, font_cls, fill_cls, get_col = _require_openpyxl()
    payload = build_pilot_report_payload(evaluations)
    wb = openpyxl.Workbook()
    notice_fill = fill_cls("solid", fgColor="FEE2E2")
    hdr_fill = fill_cls("solid", fgColor="E2E8F0")
    bold_font = font_cls(bold=True)

    def _init_sheet(ws: Any, headers: list[str]) -> None:
        ws.cell(row=1, column=1, value=PILOT_DRAFT_NOTICE_PL)
        ws.cell(row=1, column=1).fill = notice_fill
        ws.cell(row=1, column=1).font = bold_font
        ws.cell(row=2, column=1, value=PILOT_DISCLAIMER_PL)
        for col_idx, text in enumerate(headers, start=1):
            c = ws.cell(row=3, column=col_idx, value=sanitize_excel_text(text))
            c.font = bold_font
            c.fill = hdr_fill
            c.alignment = alignment_cls(wrap_text=True, vertical="center")
            ws.column_dimensions[get_col(col_idx)].width = max(16, min(42, len(text) + 6))

    ws_sum = wb.active
    ws_sum.title = PILOT_XLSX_SHEETS[0]
    _init_sheet(
        ws_sum,
        [
            "ID przypadku",
            "Tytuł",
            "Status",
            "Gotowość (informacyjna)",
            "Checklista [%]",
            "Próbki (n)",
            "MAE długości [mm]",
            "Max błąd długości [mm]",
            "MAE pow. [m²]",
            "Max błąd pow. [%]",
            "Czas rzeczywisty [min]",
            "Pokrycie bazą",
            "Oszczędność [min]",
            "Oszczędność [%]",
            "BLOCKER",
            "HIGH",
        ],
    )
    for r_idx, ev in enumerate(payload.cases, start=4):
        c, t, m = ev.case, ev.time_summary, ev.model_accuracy
        _set_cell_text(ws_sum.cell(r_idx, 1), c.case_id)
        _set_cell_text(ws_sum.cell(r_idx, 2), c.title)
        _set_cell_text(ws_sum.cell(r_idx, 3), _STATUS_LABELS_PL.get(c.status, c.status))
        _set_cell_text(ws_sum.cell(r_idx, 4), "TAK" if ev.ready_for_rollout_review else "NIE")
        _set_cell_num(ws_sum.cell(r_idx, 5), ev.checklist_summary.completion_pct, "0.0")
        _set_cell_num(ws_sum.cell(r_idx, 6), ev.control_accuracy.sample_count, "0")
        _set_cell_num(ws_sum.cell(r_idx, 7), ev.control_accuracy.mae_mm, "0.0")
        _set_cell_num(ws_sum.cell(r_idx, 8), ev.control_accuracy.max_abs_error_mm, "0.0")
        _set_cell_num(ws_sum.cell(r_idx, 9), m.area_mae_m2 if m else None, "0.000")
        _set_cell_num(ws_sum.cell(r_idx, 10), m.area_max_abs_pct if m else None, "0.00")
        _set_cell_num(ws_sum.cell(r_idx, 11), t.total_actual_minutes, "0.0")
        _set_cell_text(ws_sum.cell(r_idx, 12), f"{t.baseline_coverage_count}/{t.total_entry_count}")
        _set_cell_num(ws_sum.cell(r_idx, 13), t.total_saved_minutes, "0.0")
        _set_cell_num(ws_sum.cell(r_idx, 14), t.total_saved_pct, "0.0")
        _set_cell_num(ws_sum.cell(r_idx, 15), ev.feedback_summary.blocker_count, "0")
        _set_cell_num(ws_sum.cell(r_idx, 16), ev.feedback_summary.high_count, "0")

    ws_rooms = wb.create_sheet(PILOT_XLSX_SHEETS[1])
    _init_sheet(
        ws_rooms,
        [
            "ID przypadku",
            "Pomieszczenie",
            "Parowanie",
            "Pow. ref [m²]",
            "Pow. pilot [m²]",
            "Δ pow. [m²]",
            "Δ pow. [%]",
            "W tolerancji",
            "Wys. ref [m]",
            "Wys. pilot [m]",
            "Δ wys. [mm]",
        ],
    )
    rr = 4
    for ev in payload.cases:
        if not ev.model_accuracy:
            continue
        for rm in ev.model_accuracy.rooms:
            _set_cell_text(ws_rooms.cell(rr, 1), ev.case.case_id)
            _set_cell_text(ws_rooms.cell(rr, 2), rm.room_name)
            _set_cell_text(ws_rooms.cell(rr, 3), _MATCH_LABELS_PL.get(rm.matched_by, str(rm.matched_by)))
            _set_cell_num(ws_rooms.cell(rr, 4), rm.ref_area_m2, "0.000")
            _set_cell_num(ws_rooms.cell(rr, 5), rm.pilot_area_m2, "0.000")
            _set_cell_num(ws_rooms.cell(rr, 6), rm.delta_area_m2, "0.000")
            _set_cell_num(ws_rooms.cell(rr, 7), rm.delta_area_pct, "0.00")
            tol_txt = MISSING_PL if rm.within_area_tolerance is None else ("TAK" if rm.within_area_tolerance else "NIE")
            _set_cell_text(ws_rooms.cell(rr, 8), tol_txt)
            _set_cell_num(ws_rooms.cell(rr, 9), rm.ref_height_m, "0.000")
            _set_cell_num(ws_rooms.cell(rr, 10), rm.pilot_height_m, "0.000")
            _set_cell_num(ws_rooms.cell(rr, 11), rm.delta_height_mm, "0.0")
            rr += 1

    ws_ctrl = wb.create_sheet(PILOT_XLSX_SHEETS[2])
    _init_sheet(
        ws_ctrl,
        [
            "ID przypadku",
            "ID próbki",
            "Opis",
            "ID elementu",
            "Ref [m]",
            "Pomiar [m]",
            "Błąd [mm]",
            "|Błąd| [mm]",
            "W tolerancji",
            "Źródło",
        ],
    )
    cr = 4
    for ev in payload.cases:
        for s in ev.control_accuracy.samples:
            _set_cell_text(ws_ctrl.cell(cr, 1), ev.case.case_id)
            _set_cell_text(ws_ctrl.cell(cr, 2), s.sample_id)
            _set_cell_text(ws_ctrl.cell(cr, 3), s.label)
            _set_cell_text(ws_ctrl.cell(cr, 4), s.element_id)
            _set_cell_num(ws_ctrl.cell(cr, 5), s.reference_m, "0.000")
            _set_cell_num(ws_ctrl.cell(cr, 6), s.measured_m, "0.000")
            _set_cell_num(ws_ctrl.cell(cr, 7), s.error_mm, "0.0")
            _set_cell_num(ws_ctrl.cell(cr, 8), s.abs_error_mm, "0.0")
            _set_cell_text(ws_ctrl.cell(cr, 9), "TAK" if s.within_tolerance else "NIE")
            src_val = s.source.value if hasattr(s.source, "value") else str(s.source)
            _set_cell_text(ws_ctrl.cell(cr, 10), _SOURCE_LABELS_PL.get(src_val, src_val))
            cr += 1

    ws_time = wb.create_sheet(PILOT_XLSX_SHEETS[3])
    _init_sheet(
        ws_time,
        [
            "ID przypadku",
            "ID wpisu",
            "Faza",
            "Rola",
            "Czas rzeczywisty [min]",
            "Czas bazowy [min]",
            "Źródło czasu bazowego",
            "Uwagi",
        ],
    )
    tr = 4
    for ev in payload.cases:
        for te in ev.case.time_entries:
            _set_cell_text(ws_time.cell(tr, 1), ev.case.case_id)
            _set_cell_text(ws_time.cell(tr, 2), te.entry_id)
            _set_cell_text(ws_time.cell(tr, 3), _PHASE_LABELS_PL.get(te.phase, te.phase))
            _set_cell_text(ws_time.cell(tr, 4), _ROLE_LABELS_PL.get(te.actor_role, te.actor_role))
            _set_cell_num(ws_time.cell(tr, 5), te.actual_minutes, "0.0")
            _set_cell_num(ws_time.cell(tr, 6), te.baseline_minutes, "0.0")
            _set_cell_text(ws_time.cell(tr, 7), te.baseline_source)
            _set_cell_text(ws_time.cell(tr, 8), te.note)
            tr += 1

    ws_chk = wb.create_sheet(PILOT_XLSX_SHEETS[4])
    _init_sheet(
        ws_chk,
        ["ID przypadku", "Typ", "Kategoria / Obszar", "Rola / Ważność", "Treść", "Status", "Notatka"],
    )
    kr = 4
    for ev in payload.cases:
        for ci in ev.case.checklist:
            _set_cell_text(ws_chk.cell(kr, 1), ev.case.case_id)
            _set_cell_text(ws_chk.cell(kr, 2), "Checklista")
            _set_cell_text(ws_chk.cell(kr, 3), ci.category)
            _set_cell_text(ws_chk.cell(kr, 4), ci.item_id)
            _set_cell_text(ws_chk.cell(kr, 5), ci.label_pl)
            _set_cell_text(ws_chk.cell(kr, 6), _CHECKLIST_LABELS_PL.get(ci.status, ci.status))
            _set_cell_text(ws_chk.cell(kr, 7), ci.note)
            kr += 1
        for fb in ev.case.feedback:
            _set_cell_text(ws_chk.cell(kr, 1), ev.case.case_id)
            _set_cell_text(ws_chk.cell(kr, 2), "Uwaga")
            _set_cell_text(ws_chk.cell(kr, 3), fb.area)
            _set_cell_text(ws_chk.cell(kr, 4), f"{_ROLE_LABELS_PL.get(fb.actor_role, fb.actor_role)} / {fb.severity}")
            _set_cell_text(ws_chk.cell(kr, 5), fb.message_pl)
            _set_cell_text(ws_chk.cell(kr, 6), fb.severity)
            _set_cell_text(ws_chk.cell(kr, 7), fb.element_id)
            kr += 1

    stream = io.BytesIO()
    wb.save(stream)
    wb.close()
    raw = stream.getvalue()

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        check = verify_pilot_xlsx(tmp_path, expected_cases=len(evaluations))
        if not check.is_valid:
            raise PilotExportVerificationError(check)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return PilotExportVerification("xlsx", target, len(raw), len(evaluations), sheet_names=check.sheet_names)
