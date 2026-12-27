"""Deterministic DOCX documentation export (card, technical description, protocol) with audit (v0.6 – TASK 006B).

Safety guarantees:
- Optional `[docs]` dependency (`python-docx`) is imported lazily; missing package raises
  ``DocsDependencyError`` with installation instructions without affecting core/editor.
- ``ERROR`` validation issues block export before creating any output/temp file.
- ``DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`` appears in header and footer of every page.
- Missing values (``None``) appear as ``brak danych``, never ``0``.
- Protocol includes blank handwritten signature lines only (zero fake signatures/stamps/licenses).
- Optional embedded 2D preview plan is rasterized deterministically via Pillow from ``SceneDTO``
  (zero external tools like ``pdftoppm`` or Cairo needed).
"""

from __future__ import annotations

import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from scan2plan.documentation import (
    ELEMENT_KIND_LABELS_PL,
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
    missing_text,
    sanitize_xml_text,
)
from scan2plan.geometry import format_pl_number
from scan2plan.models import Apartment
from scan2plan.scene import build_scene

FLOOR_PLAN_PREVIEW_NOTICE = "RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU"
SIGNATURE_LINE = "________________________________________"
_OPENING_DOUBLE_COUNT_NOTE = (
    "Otwory wewnętrzne na ścianach wspólnych liczone są dla każdego przyległego pomieszczenia "
    "(w tabeli otworów każdy otwór fizyczny występuje raz)."
)


def _require_python_docx() -> tuple[Any, Any, Any, Any]:
    try:
        import docx
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt
    except ImportError as exc:
        raise DocsDependencyError(
            "Brak opcjonalnej paczki 'python-docx' wymaganej do eksportu DOCX. "
            "Zainstaluj grupę [docs]: pip install -e '.[docs]'."
        ) from exc
    return docx, WD_ALIGN_PARAGRAPH, Cm, Pt


class DocxVerificationError(RuntimeError):
    """Raised when a generated DOCX fails post-export integrity checks."""

    def __init__(self, result: DocxVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowany plik DOCX nie przeszedł kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


@dataclass(frozen=True, slots=True)
class DocxVerificationResult:
    """Result of reopening and auditing a generated DOCX file."""

    path: Path
    has_header_draft_notice: bool
    has_footer_draft_notice: bool
    has_project_id: bool
    has_geometric_area_label: bool
    has_norm_disclaimer: bool
    has_blank_signature_line: bool
    has_floor_plan_image: bool
    room_row_count: int
    wall_row_count: int
    opening_row_count: int
    photo_row_count: int
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _fmt_num(value: float | int | None, unit: str, decimals: int = 2) -> str:
    if value is None:
        return MISSING_VALUE_LABEL
    return f"{format_pl_number(float(value), decimals)} {unit}"


def _render_floor_plan_png(apartment: Apartment, *, revision: int, width_px: int = 1200) -> bytes:
    """Render a clean deterministic 2D preview PNG from SceneDTO using Pillow only."""
    scene = build_scene(apartment, revision=revision, allow_invalid=False)
    vb = scene.viewbox
    vb_w = max(vb.width, 1.0)
    vb_h = max(vb.height, 1.0)
    scale = width_px / vb_w
    height_px = max(320, min(1400, int(round(vb_h * scale))))
    if vb_h * scale > 1400:
        scale = 1400 / vb_h
        width_px = max(320, int(round(vb_w * scale)))

    def _pt(x_svg: float, y_svg: float) -> tuple[float, float]:
        return ((x_svg - vb.x) * scale, (y_svg - vb.y) * scale)

    img = Image.new("RGB", (width_px, height_px), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Rooms fill
    for room in scene.rooms:
        pts = [_pt(p.x, p.y) for p in room.polygon_svg]
        if len(pts) >= 3:
            draw.polygon(pts, fill=(241, 245, 249), outline=(51, 65, 85))

    # Physical walls
    for wall in scene.walls:
        if wall.polygon_svg and len(wall.polygon_svg) >= 3:
            pts = [_pt(p.x, p.y) for p in wall.polygon_svg]
            draw.polygon(pts, fill=(148, 163, 184), outline=(30, 41, 59))

    # Segments (wall faces)
    for seg in scene.segments:
        a = _pt(seg.start_svg.x, seg.start_svg.y)
        b = _pt(seg.end_svg.x, seg.end_svg.y)
        draw.line([a, b], fill=(15, 23, 42), width=2)

    # Openings
    for op in scene.openings:
        if op.cutout_polygon_svg and len(op.cutout_polygon_svg) >= 3:
            pts = [_pt(p.x, p.y) for p in op.cutout_polygon_svg]
            fill_col = (255, 255, 255)
            out_col = (2, 132, 199) if op.opening_type.value == "window" else (180, 83, 9)
            draw.polygon(pts, fill=fill_col, outline=out_col)
        elif op.start_svg and op.end_svg:
            draw.line(
                [_pt(op.start_svg.x, op.start_svg.y), _pt(op.end_svg.x, op.end_svg.y)],
                fill=(180, 83, 9),
                width=4,
            )

    # Room markers (use safe ASCII fallback inside Pillow default bitmap font if no TTF needed)
    for room in scene.rooms:
        if room.label_point_svg is not None:
            cx, cy = _pt(room.label_point_svg.x, room.label_point_svg.y)
            draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=(37, 99, 235))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _add_table(doc: Any, headers: list[str], rows: list[list[str]]) -> Any:
    table = doc.add_table(rows=1, cols=len(headers))
    try:
        table.style = "Table Grid"
    except KeyError:
        pass
    hdr_cells = table.rows[0].cells
    for idx, text in enumerate(headers):
        hdr_cells[idx].text = sanitize_xml_text(text)
        for p in hdr_cells[idx].paragraphs:
            for run in p.runs:
                run.bold = True
    for rdata in rows:
        cells = table.add_row().cells
        for idx, text in enumerate(rdata):
            cells[idx].text = sanitize_xml_text(text)
    return table


def _set_cell_text(paragraph_or_run_parent: Any, text: str) -> None:
    paragraph_or_run_parent.text = sanitize_xml_text(text)


def verify_docx(
    path: Path,
    ctx: DocumentationContext,
    *,
    expect_floor_plan: bool = False,
) -> DocxVerificationResult:
    """Re-open an exported DOCX file and verify clauses, tables, identifiers, and safety rules."""
    docx, *_ = _require_python_docx()
    document = docx.Document(str(path))
    reasons: list[str] = []

    header_texts = ["\n".join(p.text for p in s.header.paragraphs) for s in document.sections]
    footer_texts = ["\n".join(p.text for p in s.footer.paragraphs) for s in document.sections]
    has_header_notice = bool(header_texts) and all(ctx.draft_notice in h for h in header_texts)
    has_footer_notice = bool(footer_texts) and all(ctx.draft_notice in f for f in footer_texts)
    if not has_header_notice:
        reasons.append("Nagłówek jednej lub więcej sekcji DOCX nie zawiera klauzuli roboczej.")
    if not has_footer_notice:
        reasons.append("Stopka jednej lub więcej sekcji DOCX nie zawiera klauzuli roboczej.")

    all_paragraphs = "\n".join(p.text for p in document.paragraphs)
    all_table_text = "\n".join(
        cell.text for table in document.tables for row in table.rows for cell in row.cells
    )
    full_text = f"{'\n'.join(header_texts)}\n{all_paragraphs}\n{all_table_text}\n{'\n'.join(footer_texts)}"

    has_project_id = sanitize_xml_text(ctx.apartment.project_id) in full_text
    if not has_project_id:
        reasons.append("Brak identyfikatora projektu w treści DOCX.")

    has_geom_label = "Powierzchnia geometryczna podłogi [m²]" in full_text
    if not has_geom_label:
        reasons.append("Brak jawnej etykiety 'Powierzchnia geometryczna podłogi [m²]'.")

    has_norm_disclaimer = "PN-ISO 9836" in full_text and "PN-70/B-02365" in full_text
    if not has_norm_disclaimer:
        reasons.append("Brak zastrzeżenia o normach PN-ISO 9836 / PN-70/B-02365.")

    if sanitize_xml_text(WALL_STRUCTURAL_DISCLAIMER) not in all_paragraphs:
        reasons.append("Brak ostrzeżenia konstrukcyjnego dotyczącego ścian o typie 'nieznany'.")

    if sanitize_xml_text(_OPENING_DOUBLE_COUNT_NOTE) not in all_paragraphs:
        reasons.append("Brak notatki wyjaśniającej liczenie otworów wewnętrznych dla obu pomieszczeń.")

    has_blank_sig = SIGNATURE_LINE in full_text
    if not has_blank_sig:
        reasons.append("Brak pustej linii podpisu w protokole pomiarowym.")

    has_floor_plan_image = len(document.inline_shapes) > 0
    if expect_floor_plan and not has_floor_plan_image:
        reasons.append("Oczekiwano osadzonego rzutu poglądowego 2D w pliku DOCX.")

    def _find_table_by_header(marker: str) -> Any | None:
        for table in document.tables:
            if table.rows and table.rows[0].cells[0].text.strip() == marker:
                return table
        return None

    def _verify_table_ids(marker: str, empty_marker: str, expected_ids: list[str], label: str) -> int:
        tbl = _find_table_by_header(marker)
        if tbl is None:
            reasons.append(f"Brak tabeli '{label}' w pliku DOCX.")
            return 0
        data_rows = tbl.rows[1:]
        if not expected_ids:
            if len(data_rows) == 1 and empty_marker in data_rows[0].cells[0].text:
                return 0
            reasons.append(f"Nieprawidłowa pusta tabela '{label}' w pliku DOCX.")
            return len(data_rows)
        actual_ids = [r.cells[0].text.strip() for r in data_rows]
        if actual_ids != [sanitize_xml_text(eid) for eid in expected_ids]:
            reasons.append(f"Niezgodne identyfikatory wierszy w tabeli '{label}' w pliku DOCX.")
        return len(actual_ids)

    room_row_count = _verify_table_ids(
        "ID pomieszczenia", "Brak pomieszczeń", [r.id for r in ctx.apartment.rooms], "Pomieszczenia"
    )
    wall_row_count = _verify_table_ids(
        "ID ściany", "Brak zdefiniowanych ścian", [w.id for w in ctx.apartment.walls], "Ściany"
    )
    opening_row_count = _verify_table_ids(
        "ID otworu", "Brak zdefiniowanych otworów", [o.id for o in ctx.apartment.openings], "Otwory"
    )
    photo_row_count = _verify_table_ids(
        "ID zdjęcia", "Brak załączonych zdjęć", [p.photo_id for p in ctx.dossier.photos], "Zdjęcia"
    )

    # Verify summary metric cells explicitly show 'brak danych' when Python value is None (not fooled by empty address).
    summary_tbl = _find_table_by_header("Parametr")
    if summary_tbl is None:
        reasons.append("Brak tabeli zestawienia zbiorczego ('Parametr') w DOCX.")
    else:
        kv = {r.cells[0].text.strip(): r.cells[1].text.strip() for r in summary_tbl.rows[1:]}
        for metric_label, expected_val in (
            ("Kubatura łączna [m³]", ctx.metrics.total_volume_m3),
            ("Powierzchnia ścian brutto [m²]", ctx.metrics.total_gross_wall_surface_m2),
            ("Powierzchnia otworów [m²]", ctx.metrics.total_openings_area_m2),
            ("Powierzchnia ścian netto [m²]", ctx.metrics.total_net_wall_surface_m2),
        ):
            actual_str = kv.get(metric_label)
            if expected_val is None and actual_str != MISSING_VALUE_LABEL:
                reasons.append(
                    f"Pole '{metric_label}' w DOCX powinno mieć wartość '{MISSING_VALUE_LABEL}', otrzymano {actual_str!r}."
                )

    return DocxVerificationResult(
        path=path,
        has_header_draft_notice=has_header_notice,
        has_footer_draft_notice=has_footer_notice,
        has_project_id=has_project_id,
        has_geometric_area_label=has_geom_label,
        has_norm_disclaimer=has_norm_disclaimer,
        has_blank_signature_line=has_blank_sig,
        has_floor_plan_image=has_floor_plan_image,
        room_row_count=max(0, room_row_count),
        wall_row_count=max(0, wall_row_count),
        opening_row_count=max(0, opening_row_count),
        photo_row_count=max(0, photo_row_count),
        failure_reasons=tuple(reasons),
    )


def export_docx(
    apartment: Apartment,
    output_path: Path,
    dossier: DocumentationDossier | None = None,
    *,
    linked_relative_path: str | None = None,
    revision: int = 0,
    generated_at_utc: str | None = None,
    include_floor_plan: bool = True,
) -> DocxVerificationResult:
    """Export a validated ``Apartment`` + optional ``DocumentationDossier`` to an audited DOCX file.

    Raises:
        DocsDependencyError: when optional `python-docx` is not installed.
        ExportBlockedError: when the apartment model has validation errors.
        DocxVerificationError: when post-export verification fails.
    """
    docx, WD_ALIGN_PARAGRAPH, Cm, Pt = _require_python_docx()
    ctx = build_documentation_context(
        apartment,
        dossier,
        linked_relative_path=linked_relative_path,
        revision=revision,
        generated_at_utc=generated_at_utc,
    )
    meta = ctx.dossier.metadata

    document = docx.Document()
    for section in document.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.left_margin = Cm(1.8)
        section.right_margin = Cm(1.8)
        section.top_margin = Cm(1.8)
        section.bottom_margin = Cm(1.8)
        section.different_first_page_header_footer = False

        hp = section.header.paragraphs[0]
        _set_cell_text(
            hp,
            f"{ctx.draft_notice}  |  {ctx.apartment.project_id}  |  rewizja r{ctx.revision}",
        )
        hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in hp.runs:
            run.bold = True
            run.font.size = Pt(8)

        fp = section.footer.paragraphs[0]
        _set_cell_text(
            fp,
            f"{ctx.draft_notice} — nie stanowi formalnego projektu budowlanego ani uprawnień.  "
            f"Wygenerowano (UTC): {ctx.generated_at_utc}",
        )
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in fp.runs:
            run.font.size = Pt(8)

    normal_style = document.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(9.5)

    # 1. Title & Karta lokalu
    title = document.add_heading(sanitize_xml_text(f"Karta lokalu i opis techniczny – {ctx.apartment.name}"), level=1)
    title.alignment = WD_ALIGN_PARAGRAPH.LEFT
    notice_p = document.add_paragraph()
    notice_run = notice_p.add_run(sanitize_xml_text(ctx.draft_notice))
    notice_run.bold = True
    document.add_paragraph(sanitize_xml_text(ctx.geometric_area_note))

    card_rows = [
        ["Identyfikator projektu", ctx.apartment.project_id],
        ["Nazwa lokalu / projektu", ctx.apartment.name],
        ["Stan modelu", STATE_LABELS_PL[ctx.apartment.state]],
        ["Wersja schematu / rewizja", f"{ctx.apartment.schema_version} / r{ctx.revision}"],
        [
            "Status walidacji",
            f"{ctx.validation.status.polish_label} (błędy: {ctx.validation.error_count}, ostrzeżenia: {ctx.validation.warning_count})",
        ],
        ["Adres", missing_text(meta.address)],
        ["Miasto / kod pocztowy", f"{missing_text(meta.city)} / {missing_text(meta.postal_code)}"],
        ["Piętro / numer lokalu", f"{missing_text(meta.floor_label)} / {missing_text(meta.apartment_number)}"],
        ["Rok budowy", missing_text(meta.building_year)],
        ["Zleceniodawca / właściciel", missing_text(meta.client_name)],
        ["Sporządził (dane robocze)", missing_text(meta.prepared_by)],
        ["Data pomiaru", missing_text(meta.inspection_date)],
        ["Wygenerowano (UTC)", ctx.generated_at_utc],
    ]
    _add_table(doc=document, headers=["Pole karty lokalu", "Wartość"], rows=card_rows)

    # 2. Optional 2D preview floor plan (capped on BOTH width and height so skinny plans fit A4)
    if include_floor_plan:
        document.add_heading("Rzut poglądowy lokalu", level=2)
        png_bytes = _render_floor_plan_png(ctx.apartment, revision=ctx.revision)
        with Image.open(io.BytesIO(png_bytes)) as dim_im:
            px_w, px_h = dim_im.size
        max_w_cm = 16.0
        max_h_cm = 10.5
        aspect = px_w / float(max(px_h, 1))
        draw_w_cm = max_w_cm
        draw_h_cm = draw_w_cm / aspect
        if draw_h_cm > max_h_cm:
            draw_h_cm = max_h_cm
            draw_w_cm = draw_h_cm * aspect
        pic_p = document.add_paragraph()
        pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pic_p.add_run().add_picture(
            io.BytesIO(png_bytes), width=Cm(draw_w_cm), height=Cm(draw_h_cm)
        )
        cap = document.add_paragraph(sanitize_xml_text(FLOOR_PLAN_PREVIEW_NOTICE))
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # 3. Technical description & totals
    document.add_heading("1. Opis techniczny i zestawienie zbiorcze", level=2)
    summary_rows = [
        ["Liczba pomieszczeń", str(ctx.metrics.room_count)],
        ["Liczba ścian fizycznych", str(ctx.metrics.wall_count)],
        ["Liczba otworów", str(ctx.metrics.opening_count)],
        ["Liczba załączonych zdjęć", str(len(ctx.dossier.photos))],
        ["Powierzchnia geometryczna podłogi [m²]", _fmt_num(ctx.metrics.total_geometric_floor_area_m2, "m²")],
        ["Kubatura łączna [m³]", _fmt_num(ctx.metrics.total_volume_m3, "m³")],
        ["Powierzchnia ścian brutto [m²]", _fmt_num(ctx.metrics.total_gross_wall_surface_m2, "m²")],
        ["Powierzchnia otworów [m²]", _fmt_num(ctx.metrics.total_openings_area_m2, "m²")],
        ["Powierzchnia ścian netto [m²]", _fmt_num(ctx.metrics.total_net_wall_surface_m2, "m²")],
    ]
    _add_table(doc=document, headers=["Parametr", "Wartość"], rows=summary_rows)
    document.add_paragraph(sanitize_xml_text(_OPENING_DOUBLE_COUNT_NOTE))
    if meta.building_notes and meta.building_notes.strip():
        document.add_paragraph(sanitize_xml_text(f"Uwagi o budynku: {meta.building_notes.strip()}"))
    if meta.general_notes and meta.general_notes.strip():
        document.add_paragraph(sanitize_xml_text(f"Uwagi ogólne: {meta.general_notes.strip()}"))

    # 4. Rooms table
    document.add_heading("2. Zestawienie pomieszczeń", level=2)
    room_map = {r.id: r for r in ctx.apartment.rooms}
    room_rows = [
        [
            rm.room_id,
            rm.room_name,
            _fmt_num(rm.area_m2, "m²"),
            _fmt_num(rm.perimeter_m, "m"),
            _fmt_num(rm.height_m, "m"),
            _fmt_num(rm.volume_m3, "m³"),
            _fmt_num(rm.net_wall_surface_m2, "m²"),
            STATUS_LABELS_PL[room_map[rm.room_id].height_status],
        ]
        for rm in ctx.metrics.rooms
    ]
    _add_table(
        doc=document,
        headers=[
            "ID pomieszczenia",
            "Nazwa",
            "Pow. geom. [m²]",
            "Obwód [m]",
            "Wys. [m]",
            "Kubatura [m³]",
            "Ściany netto [m²]",
            "Status wys.",
        ],
        rows=room_rows,
    )

    # 5. Walls table
    document.add_heading("3. Ściany fizyczne", level=2)
    document.add_paragraph(sanitize_xml_text(WALL_STRUCTURAL_DISCLAIMER))
    wall_map = {w.id: w for w in ctx.apartment.walls}
    if not ctx.metrics.walls:
        wall_rows = [["Brak zdefiniowanych ścian fizycznych w modelu.", "—", "—", "—", "—", "—"]]
    else:
        wall_rows = [
            [
                wm.wall_id,
                ", ".join(wm.face_segment_ids),
                STRUCTURAL_TYPE_LABELS_PL[wm.structural_type],
                _fmt_num(wm.declared_thickness_m, "m"),
                _fmt_num(wm.measured_gap_m, "m"),
                STATUS_LABELS_PL[wall_map[wm.wall_id].status],
            ]
            for wm in ctx.metrics.walls
        ]
    _add_table(
        doc=document,
        headers=["ID ściany", "Odcinki (lico)", "Typ konstrukcyjny", "Grubość dekl.", "Szczelina zmierz.", "Status"],
        rows=wall_rows,
    )

    # 6. Openings table
    document.add_heading("4. Otwory (drzwi, okna, przejścia)", level=2)
    if not ctx.apartment.openings:
        opening_rows = [["Brak zdefiniowanych otworów w modelu.", "—", "—", "—", "—", "—"]]
    else:
        opening_rows = [
            [
                op.id,
                OPENING_TYPE_LABELS_PL[op.opening_type],
                _fmt_num(op.width_m, "m"),
                _fmt_num(op.height_m, "m"),
                SWING_LABELS_PL[op.swing_direction],
                f"{SOURCE_LABELS_PL[op.source]} / {STATUS_LABELS_PL[op.status]}",
            ]
            for op in ctx.apartment.openings
        ]
    _add_table(
        doc=document,
        headers=["ID otworu", "Typ", "Szerokość", "Wysokość", "Kierunek", "Źródło / status"],
        rows=opening_rows,
    )

    # 7. Validation, missing items & orphan photos
    document.add_heading("5. Walidacja, braki pomiarowe i ostrzeżenia", level=2)
    if ctx.validation.issues:
        val_rows = [
            [
                SEVERITY_LABELS_PL[i.severity],
                i.code,
                missing_text(i.affected_element_id),
                i.message,
            ]
            for i in ctx.validation.issues
        ]
        _add_table(doc=document, headers=["Poziom", "Kod", "Element", "Komunikat"], rows=val_rows)
    else:
        document.add_paragraph("Brak błędów i ostrzeżeń walidacji.")

    if ctx.missing_items:
        miss_rows = [[m.category, m.element_id, m.field, m.message_pl] for m in ctx.missing_items]
        _add_table(doc=document, headers=["Kategoria", "Element", "Pole", "Brakujące dane"], rows=miss_rows)

    if ctx.orphaned_photos:
        for orphan in ctx.orphaned_photos:
            document.add_paragraph(sanitize_xml_text(f"Ostrzeżenie: {orphan.message_pl}"))

    # 8. Photos index
    document.add_heading("6. Wykaz zdjęć", level=2)
    orphan_ids = {o.photo_id for o in ctx.orphaned_photos}
    if not ctx.dossier.photos:
        photo_rows = [["Brak załączonych zdjęć.", "—", "—", "—"]]
    else:
        photo_rows = [
            [
                p.photo_id,
                p.filename,
                missing_text(p.caption),
                (
                    f"{ELEMENT_KIND_LABELS_PL[p.linked_element_kind]}: {p.linked_element_id} (brak w bieżącej rewizji)"
                    if p.photo_id in orphan_ids and p.linked_element_id
                    else (
                        f"{ELEMENT_KIND_LABELS_PL[p.linked_element_kind]}: {p.linked_element_id}"
                        if p.linked_element_id
                        else ELEMENT_KIND_LABELS_PL[p.linked_element_kind]
                    )
                ),
            ]
            for p in ctx.dossier.photos
        ]
    _add_table(
        doc=document,
        headers=["ID zdjęcia", "Plik", "Opis", "Powiązanie z elementem"],
        rows=photo_rows,
    )

    # 9. Measurement protocol (strictly blank handwritten signature lines)
    document.add_heading("7. Protokół pomiarowy (roboczy)", level=2)
    document.add_paragraph(
        "Niniejszy protokół ma charakter wyłącznie roboczy i wymaga niezależnej weryfikacji "
        "pomiarowej. Dokument nie zawiera wygenerowanych podpisów, pieczątek ani numerów uprawnień."
    )
    document.add_paragraph(f"Miejscowość i data: {missing_text(meta.city)}, ______________________")
    document.add_paragraph(f"Dane osoby sporządzającej (opcjonalnie): {missing_text(meta.prepared_by)}")
    document.add_paragraph(f"Podpis osoby sporządzającej: {SIGNATURE_LINE}")
    document.add_paragraph(f"Weryfikacja / odbiorca (podpis odręczny): {SIGNATURE_LINE}")

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.stem}.tmp.", suffix=".docx")
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        document.save(str(tmp_path))
        result = verify_docx(tmp_path, ctx, expect_floor_plan=include_floor_plan)
        if not result.is_valid:
            raise DocxVerificationError(result)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return DocxVerificationResult(
        path=target,
        has_header_draft_notice=result.has_header_draft_notice,
        has_footer_draft_notice=result.has_footer_draft_notice,
        has_project_id=result.has_project_id,
        has_geometric_area_label=result.has_geometric_area_label,
        has_norm_disclaimer=result.has_norm_disclaimer,
        has_blank_signature_line=result.has_blank_signature_line,
        has_floor_plan_image=result.has_floor_plan_image,
        room_row_count=result.room_row_count,
        wall_row_count=result.wall_row_count,
        opening_row_count=result.opening_row_count,
        photo_row_count=result.photo_row_count,
        failure_reasons=result.failure_reasons,
    )
