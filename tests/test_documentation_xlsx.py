"""TASK 006A tests: DocumentationDossier contracts, sanitizers, and audited XLSX export."""

from __future__ import annotations

import builtins
import math
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

import scan2plan.xlsx_export as xlsx_mod
from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    MISSING_VALUE_LABEL,
    DocsDependencyError,
    DocumentationDossier,
    DocumentationError,
    DossierMetadata,
    PhotoAttachment,
    build_documentation_context,
    dossier_filename_for_path,
    is_formula_injection_risk,
    sanitize_excel_text,
    sanitize_xml_text,
)
from scan2plan.dxf_export import ExportBlockedError
from scan2plan.geometry import calculate_apartment_metrics
from scan2plan.models import Apartment, BoundarySegment, Point2D, Room, Vertex
from scan2plan.validation import load_and_validate_json
from scan2plan.xlsx_export import REQUIRED_XLSX_SHEETS, export_xlsx, verify_xlsx

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(name: str) -> Apartment:
    apt, _ = load_and_validate_json(EXAMPLES_DIR / name)
    return apt


def _make_two_room_mixed_heights() -> Apartment:
    """Take multi-room example and clear height on room 2 (+ keep room 1 height)."""
    apt = _load_example("apartment_multi_room.json")
    r0 = apt.rooms[0].model_copy(update={"height_m": 2.75})
    r1 = apt.rooms[1].model_copy(
        update={
            "height_m": None,
            "height_source": None,
            "height_status": apt.rooms[1].height_status.__class__.UNKNOWN,
            "height_uncertainty_m": None,
        }
    )
    return apt.model_copy(update={"rooms": (r0, r1, *apt.rooms[2:])})


def test_dossier_filename_is_collision_free_and_rejects_traversal() -> None:
    f1 = dossier_filename_for_path("mieszkanie.json")
    f2 = dossier_filename_for_path("mieszkanie_kopia.json")
    f3 = dossier_filename_for_path("podfolder/mieszkanie.json")
    assert f1 != f2
    assert f1 != f3
    assert f2 != f3
    assert f1.endswith(".json") and "/" not in f1

    with pytest.raises(DocumentationError):
        dossier_filename_for_path("../escape.json")
    with pytest.raises(DocumentationError):
        dossier_filename_for_path("bad\x00name.json")


def test_sanitizers_strip_xml_controls_and_neutralize_formula_injection() -> None:
    assert sanitize_xml_text("Zażółć gęślą\x00\x0b\x0c\x1f jaźń\x7f\nOK") == "Zażółć gęślą jaźń\nOK"

    risky = [
        "=CMD|' /C calc'!A0",
        "+1+1",
        "-2+3",
        "@SUM(A1:A2)",
        "  =1+2",
        "\tHYPERLINK(\"http://evil\")",
        "\r=1+1",
    ]
    for raw in risky:
        assert is_formula_injection_risk(raw) is True
        cleaned = sanitize_excel_text(raw)
        assert cleaned.startswith("'")
        assert is_formula_injection_risk(cleaned) is False

    assert sanitize_excel_text("Salon 12,80 m²") == "Salon 12,80 m²"


def test_dossier_validation_and_orphaned_photo_detection() -> None:
    apt = _load_example("apartment_multi_room.json")
    photo_ok = PhotoAttachment(
        photo_id="p1",
        relative_path="photos/salon.jpg",
        filename="salon.jpg",
        sha256="a" * 64,
        caption="Widok na okno",
        linked_element_kind="room",
        linked_element_id=apt.rooms[0].id,
        width_px=1200,
        height_px=900,
        content_type="image/jpeg",
    )
    photo_orphan = PhotoAttachment(
        photo_id="p2",
        relative_path="photos/stare_drzwi.jpg",
        filename="stare_drzwi.jpg",
        sha256="b" * 64,
        caption="Usunięty otwór",
        linked_element_kind="opening",
        linked_element_id="door_deleted_999",
        content_type="image/jpeg",
    )
    dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="apartment_multi_room.json",
        photos=(photo_ok, photo_orphan),
    )
    ctx = build_documentation_context(apt, dossier, revision=3)
    assert len(ctx.orphaned_photos) == 1
    assert ctx.orphaned_photos[0].photo_id == "p2"
    assert ctx.orphaned_photos[0].linked_element_id == "door_deleted_999"

    with pytest.raises(ValidationError):
        PhotoAttachment(
            photo_id="bad_path",
            relative_path="../secret.jpg",
            filename="secret.jpg",
            sha256="c" * 64,
        )
    with pytest.raises(ValidationError):
        PhotoAttachment(
            photo_id="bad_link",
            relative_path="photos/a.jpg",
            filename="a.jpg",
            sha256="c" * 64,
            linked_element_kind="general",
            linked_element_id="room_1",
        )
    with pytest.raises(ValidationError):
        DocumentationDossier(
            project_id="P1",
            linked_relative_path="p1.json",
            photos=(photo_ok, photo_ok),
        )


def test_export_xlsx_multi_room_and_irregular_parity_and_clauses(tmp_path: Path) -> None:
    apt = _load_example("apartment_multi_room.json")
    metrics = calculate_apartment_metrics(apt)
    dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="apartment_multi_room.json",
        metadata=DossierMetadata(
            address="ul. Przykładowa 12/4",
            city="Kraków",
            prepared_by="Jan Kowalski",
        ),
        photos=(
            PhotoAttachment(
                photo_id="ph_1",
                relative_path="photos/salon.jpg",
                filename="salon.jpg",
                sha256="d" * 64,
                caption="Narożnik zachodni",
                linked_element_kind="room",
                linked_element_id=apt.rooms[0].id,
                width_px=800,
                height_px=600,
            ),
            PhotoAttachment(
                photo_id="ph_orphan",
                relative_path="photos/missing.jpg",
                filename="missing.jpg",
                sha256="e" * 64,
                caption="Stara ściana",
                linked_element_kind="wall",
                linked_element_id="wall_nonexistent",
            ),
        ),
    )

    out_path = tmp_path / "zestawienie.xlsx"
    res = export_xlsx(apt, out_path, dossier, revision=2)
    assert res.is_valid, res.failure_reasons
    assert out_path.is_file()
    assert res.sheet_names == REQUIRED_XLSX_SHEETS
    assert res.all_sheets_have_draft_notice is True
    assert res.has_geometric_area_label is True
    assert res.room_row_count == len(apt.rooms)
    assert res.wall_row_count == len(apt.walls)
    assert res.opening_row_count == len(apt.openings)
    assert res.photo_row_count == 2
    assert res.unexpected_formulas == ()
    assert res.unsafe_text_cells == ()

    wb = openpyxl.load_workbook(out_path, data_only=False)
    try:
        for sname in REQUIRED_XLSX_SHEETS:
            assert DRAFT_DOCUMENT_NOTICE in str(wb[sname].cell(1, 1).value)

        ws_r = wb["Pomieszczenia"]
        assert "geometryczna" in str(ws_r.cell(4, 3).value).lower()
        assert "PN-ISO 9836" in str(ws_r.cell(2, 1).value)
        for idx, rm in enumerate(metrics.rooms):
            assert float(ws_r.cell(5 + idx, 3).value) == pytest.approx(rm.area_m2, abs=1e-9)
            assert float(ws_r.cell(5 + idx, 4).value) == pytest.approx(rm.perimeter_m, abs=1e-9)
            assert str(ws_r.cell(5 + idx, 6).value).startswith("=IF(ISNUMBER(")

        total_row = 5 + len(metrics.rooms)
        assert "COUNT(" in str(ws_r.cell(total_row, 6).value)
        assert MISSING_VALUE_LABEL in str(ws_r.cell(total_row, 6).value)

        # Orphan photo warning appears on Walidacja i braki and Zdjęcia sheets
        val_text = "\n".join(
            str(c.value) for row in wb["Walidacja i braki"].iter_rows() for c in row if c.value is not None
        )
        assert "wall_nonexistent" in val_text
        assert "brak w bieżącej rewizji" in str(wb["Zdjęcia"].cell(6, 5).value)
    finally:
        wb.close()

    # Non-rectangular old tenement room (83 deg corner)
    irr = _load_example("apartment_irregular.json")
    irr_out = tmp_path / "irregular.xlsx"
    irr_res = export_xlsx(irr, irr_out)
    assert irr_res.is_valid, irr_res.failure_reasons


def test_export_xlsx_missing_and_mixed_heights_never_emit_zero(tmp_path: Path) -> None:
    apt = _make_two_room_mixed_heights()
    out_path = tmp_path / "mixed.xlsx"
    res = export_xlsx(apt, out_path)
    assert res.is_valid, res.failure_reasons

    wb = openpyxl.load_workbook(out_path, data_only=False)
    try:
        ws_r = wb["Pomieszczenia"]
        # Row 5: Salon (height 2.75 m), Row 6: Sypialnia (height None -> "brak danych")
        assert float(ws_r.cell(5, 5).value) == pytest.approx(2.75)
        assert ws_r.cell(6, 5).value == MISSING_VALUE_LABEL
        assert ws_r.cell(6, 5).data_type == "s"
        # Volume formula checks ISNUMBER and returns "brak danych" instead of 0
        assert 'ISNUMBER(E6)' in str(ws_r.cell(6, 6).value)
        assert f'"{MISSING_VALUE_LABEL}"' in str(ws_r.cell(6, 6).value)
        # RAZEM guards completeness: 1/2 rooms have height -> must show "brak danych"
        total_vol_formula = str(ws_r.cell(7, 6).value)
        assert "COUNT(F5:F6)<COUNTA(A5:A6)" in total_vol_formula
        assert MISSING_VALUE_LABEL in total_vol_formula

        # Summary sheet also guards completeness across sheets
        sum_formulas = [
            str(c.value)
            for row in wb["Podsumowanie"].iter_rows()
            for c in row
            if c.data_type == "f"
        ]
        assert any("COUNT('Pomieszczenia'!F5:F6)<COUNTA('Pomieszczenia'!A5:A6)" in f for f in sum_formulas)
    finally:
        wb.close()


def test_export_xlsx_defends_against_formula_injection_and_xml_controls(tmp_path: Path) -> None:
    apt = _load_example("apartment_multi_room.json")
    evil_room = apt.rooms[0].model_copy(update={"name": "=CMD|' /C calc'!A0\x00\x0b"})
    apt_evil = apt.model_copy(update={"rooms": (evil_room, *apt.rooms[1:])})

    dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="multi.json",
        metadata=DossierMetadata(
            address="+1+1",
            city="  @SUM(A1)",
            prepared_by="\tHYPERLINK(\"http://evil\")",
            general_notes="-2+3\x0c\x1f",
        ),
        photos=(
            PhotoAttachment(
                photo_id="p_evil",
                relative_path="photos/x.jpg",
                filename="x.jpg",
                sha256="f" * 64,
                caption="=1+1\x00",
            ),
        ),
    )

    out_path = tmp_path / "safe.xlsx"
    res = export_xlsx(apt_evil, out_path, dossier)
    assert res.is_valid, res.failure_reasons
    assert res.unexpected_formulas == ()
    assert res.unsafe_text_cells == ()

    wb = openpyxl.load_workbook(out_path, data_only=False)
    try:
        room_cell = wb["Pomieszczenia"].cell(5, 2)
        assert room_cell.data_type == "s"
        assert str(room_cell.value).startswith("'=CMD")
        assert "\x00" not in str(room_cell.value) and "\x0b" not in str(room_cell.value)

        photo_caption = wb["Zdjęcia"].cell(5, 3)
        assert photo_caption.data_type == "s"
        assert str(photo_caption.value).startswith("'=1+1")
    finally:
        wb.close()


def test_export_xlsx_blocked_on_invalid_model_and_preserves_existing_file(tmp_path: Path) -> None:
    bad_apt = _load_example("apartment_invalid.json")
    out_path = tmp_path / "existing.xlsx"
    out_path.write_bytes(b"KEEP-EXISTING-VALID-BYTES")

    with pytest.raises(ExportBlockedError):
        export_xlsx(bad_apt, out_path)

    assert out_path.read_bytes() == b"KEEP-EXISTING-VALID-BYTES"
    assert not list(tmp_path.glob("*.tmp"))


def test_verify_xlsx_catches_tampered_notice_and_injected_formula(tmp_path: Path) -> None:
    apt = _load_example("apartment_multi_room.json")
    out_path = tmp_path / "orig.xlsx"
    export_xlsx(apt, out_path)

    wb = openpyxl.load_workbook(out_path)
    wb["Ściany"].cell(1, 1).value = "BRAK KLAUZULI"
    wb["Ściany"].cell(10, 1).value = "=1+1"
    wb.save(out_path)
    wb.close()

    ctx = build_documentation_context(apt)
    bad_res = verify_xlsx(out_path, ctx, allowed_formula_cells=set())
    assert bad_res.is_valid is False
    assert bad_res.all_sheets_have_draft_notice is False
    assert "Ściany!A10" in bad_res.unexpected_formulas


def test_missing_openpyxl_raises_docs_dependency_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_import = builtins.__import__

    def _block_openpyxl(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("No module named 'openpyxl'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_openpyxl)
    apt = _load_example("apartment_multi_room.json")
    with pytest.raises(DocsDependencyError, match=r"\.\[docs\]"):
        xlsx_mod.export_xlsx(apt, tmp_path / "blocked.xlsx")


@settings(max_examples=12, deadline=None)
@given(
    scale=st.floats(min_value=0.5, max_value=4.0, allow_nan=False, allow_infinity=False),
)
def test_property_xlsx_geometric_area_scales_with_k_squared(
    tmp_path_factory: pytest.TempPathFactory, scale: float
) -> None:
    base = _load_example("apartment_irregular.json")
    scaled_verts = tuple(
        v.model_copy(update={"x": v.x * scale, "y": v.y * scale}) for v in base.vertices
    )
    scaled_apt = base.model_copy(update={"vertices": scaled_verts})
    base_metrics = calculate_apartment_metrics(base)
    out = tmp_path_factory.mktemp("xlsx_prop") / "scaled.xlsx"
    res = export_xlsx(scaled_apt, out)
    assert res.is_valid

    wb = openpyxl.load_workbook(out, data_only=False)
    try:
        area_val = float(wb["Pomieszczenia"].cell(5, 3).value)
        perim_val = float(wb["Pomieszczenia"].cell(5, 4).value)
        assert math.isclose(
            area_val,
            base_metrics.total_geometric_floor_area_m2 * (scale ** 2),
            rel_tol=1e-9,
            abs_tol=1e-6,
        )
        assert math.isclose(
            perim_val,
            base_metrics.rooms[0].perimeter_m * scale,
            rel_tol=1e-9,
            abs_tol=1e-6,
        )
    finally:
        wb.close()


@settings(max_examples=40, deadline=None)
@given(raw=st.text(max_size=120))
def test_property_sanitize_excel_text_never_leaves_formula_risk(raw: str) -> None:
    cleaned = sanitize_excel_text(raw)
    assert is_formula_injection_risk(cleaned) is False
    for ch in cleaned:
        code = ord(ch)
        assert not (
            code <= 0x08
            or code in (0x0B, 0x0C, 0x0D, 0x7F, 0xFFFE, 0xFFFF)
            or 0x0E <= code <= 0x1F
            or 0xD800 <= code <= 0xDFFF
        ), f"Illegal XML/CR char U+{code:04X} survived sanitizer"


def test_dossier_rejects_absolute_and_windows_paths_and_project_mismatch() -> None:
    with pytest.raises(DocumentationError):
        dossier_filename_for_path("/a.json")
    with pytest.raises(DocumentationError):
        dossier_filename_for_path("C:\\secret\\a.json")
    with pytest.raises(DocumentationError):
        dossier_filename_for_path("C:/secret/a.json")
    with pytest.raises(DocumentationError):
        dossier_filename_for_path("file:///etc/passwd")

    with pytest.raises(ValidationError):
        DocumentationDossier(project_id="P1", linked_relative_path="/abs.json")
    with pytest.raises(ValidationError):
        PhotoAttachment(
            photo_id="p_win",
            relative_path="C:/windows/secret.jpg",
            filename="secret.jpg",
            sha256="a" * 64,
        )

    assert "\ufffe" not in sanitize_xml_text("a\ufffeb\uffffc")
    assert "\uffff" not in sanitize_xml_text("a\ufffeb\uffffc")

    apt = _load_example("apartment_multi_room.json")
    wrong_dossier = DocumentationDossier(
        project_id="OTHER-PROJECT-ID",
        linked_relative_path="other.json",
    )
    with pytest.raises(DocumentationError):
        build_documentation_context(apt, wrong_dossier)

    matching_id_wrong_path = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="copy.json",
    )
    with pytest.raises(DocumentationError):
        build_documentation_context(apt, matching_id_wrong_path, linked_relative_path="orig.json")


def test_export_xlsx_edge_cases_dash_room_id_empty_walls_and_missing_opening_height(
    tmp_path: Path,
) -> None:
    # 1. Valid room.id starting with '-' must export AND verify cleanly
    apt = _load_example("apartment_multi_room.json")
    old_rid = apt.rooms[0].id
    dash_rid = f"-{old_rid}"
    rooms_dash = (apt.rooms[0].model_copy(update={"id": dash_rid}), *apt.rooms[1:])
    openings_dash = tuple(
        o.model_copy(
            update={
                "connects_room_ids": tuple(
                    dash_rid if rid == old_rid else rid for rid in o.connects_room_ids
                )
            }
        )
        for o in apt.openings
    )
    apt_dash = apt.model_copy(update={"rooms": rooms_dash, "openings": openings_dash})
    dash_out = tmp_path / "dash_id.xlsx"
    dash_res = export_xlsx(apt_dash, dash_out)
    assert dash_res.is_valid, dash_res.failure_reasons

    # 2. Opening with missing height_m + wall with missing thickness_m
    op_missing_h = apt.openings[0].model_copy(update={"height_m": None})
    wall_missing_t = apt.walls[0].model_copy(update={"thickness_m": None})
    apt_missing = apt.model_copy(
        update={
            "openings": (op_missing_h, *apt.openings[1:]),
            "walls": (wall_missing_t, *apt.walls[1:]),
        }
    )
    miss_ctx = build_documentation_context(apt_missing)
    assert any(m.element_id == op_missing_h.id and m.field == "height_m" for m in miss_ctx.missing_items)
    assert any(m.element_id == wall_missing_t.id and m.field == "thickness_m" for m in miss_ctx.missing_items)

    miss_out = tmp_path / "missing_opening_wall.xlsx"
    miss_res = export_xlsx(apt_missing, miss_out)
    assert miss_res.is_valid, miss_res.failure_reasons

    wb = openpyxl.load_workbook(miss_out, data_only=False)
    try:
        assert wb["Ściany"].cell(5, 4).value == MISSING_VALUE_LABEL
        assert "nieznany" in str(wb["Ściany"].cell(2, 1).value).lower()
        assert wb["Otwory"].cell(5, 8).value == MISSING_VALUE_LABEL
        assert "brak danych" in str(wb["Otwory"].cell(5, 10).value)
        assert "otwory wewnętrzne" in str(wb["Podsumowanie"].cell(27, 3).value).lower() or any(
            "otwory wewnętrzne" in str(c.value).lower()
            for row in wb["Podsumowanie"].iter_rows()
            for c in row
            if isinstance(c.value, str)
        )
        assert wb["Pomieszczenia"].print_title_rows is not None
    finally:
        wb.close()

    # 3. Irregular room with 0 walls and 0 openings must show informative rows (no SUM(J5:J4))
    irr = _load_example("apartment_irregular.json")
    irr_out = tmp_path / "irr_empty.xlsx"
    assert export_xlsx(irr, irr_out).is_valid
    wb_irr = openpyxl.load_workbook(irr_out, data_only=False)
    try:
        assert "Brak zdefiniowanych ścian" in str(wb_irr["Ściany"].cell(5, 1).value)
        assert "Brak zdefiniowanych otworów" in str(wb_irr["Otwory"].cell(5, 1).value)
        for sname in ("Ściany", "Otwory"):
            for row in wb_irr[sname].iter_rows():
                for cell in row:
                    assert "5:4" not in str(cell.value or "")
    finally:
        wb_irr.close()


def test_verify_xlsx_default_args_catches_formula_metric_and_extra_row_tampering(
    tmp_path: Path,
) -> None:
    apt = _load_example("apartment_multi_room.json")
    ctx = build_documentation_context(apt)

    def _tamper(fn: Any) -> Any:
        p = tmp_path / f"tamper_{abs(hash(fn))}.xlsx"
        export_xlsx(apt, p)
        wb = openpyxl.load_workbook(p)
        fn(wb)
        wb.save(p)
        wb.close()
        return verify_xlsx(p, ctx)  # default allowed_formula_cells=None!

    # Unauthorized formula injection
    r1 = _tamper(lambda wb: wb["Ściany"].cell(10, 1).__setattr__("value", "=1+1"))
    assert r1.is_valid is False and "Ściany!A10" in r1.unexpected_formulas

    # Tampered RAZEM / summary formula content
    r2 = _tamper(lambda wb: wb["Pomieszczenia"].cell(7, 3).__setattr__("value", "=IF(1,0,0)"))
    assert r2.is_valid is False

    r3 = _tamper(
        lambda wb: wb["Pomieszczenia"].cell(7, 6).__setattr__(
            "value", '=IF(1,COUNT(A1:A1),"brak danych")'
        )
    )
    assert r3.is_valid is False

    r4 = _tamper(lambda wb: wb["Otwory"].cell(5 + len(apt.openings), 10).__setattr__("value", "=0"))
    assert r4.is_valid is False

    # Tampered numeric parity on perimeter and wall thickness
    r5 = _tamper(lambda wb: wb["Pomieszczenia"].cell(5, 4).__setattr__("value", 999.0))
    assert r5.is_valid is False

    r6 = _tamper(lambda wb: wb["Ściany"].cell(5, 4).__setattr__("value", 999.0))
    assert r6.is_valid is False

    # Extra row appended below expected table
    r7 = _tamper(lambda wb: wb["Ściany"].cell(5 + len(apt.walls), 1).__setattr__("value", "wall_fake"))
    assert r7.is_valid is False

    # Missing geometric area label + unsafe literal text cell
    def _strip_label_and_unsafe(wb: Any) -> None:
        wb["Pomieszczenia"].cell(4, 3).value = "Powierzchnia użytkowa [m²]"
        c = wb["Ściany"].cell(12, 2)
        c.value = "=CMD()"
        c.data_type = "s"

    r8 = _tamper(_strip_label_and_unsafe)
    assert r8.is_valid is False
    assert r8.has_geometric_area_label is False
    assert "Ściany!B12" in r8.unsafe_text_cells

