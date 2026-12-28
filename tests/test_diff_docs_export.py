"""Tests for optional `[docs]` differential XLSX/DOCX and full ZIP exports (TASK 007B)."""

from __future__ import annotations

import builtins
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scan2plan.diff_docs_export import export_diff_docx, export_diff_xlsx
from scan2plan.diff_engine import compare_apartments
from scan2plan.documentation import DocsDependencyError
from scan2plan.models import Apartment
from scan2plan.package_export import export_diff_package

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "diff"


def _load(name: str) -> Apartment:
    return Apartment.model_validate_json((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_export_diff_xlsx_formulas_missing_and_formula_injection(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    # Inject formula-like room name + missing height on one room.
    tgt = tgt.model_copy(
        update={
            "rooms": tuple(
                r.model_copy(update={"name": "=cmd|' /C calc'!A0", "height_m": None, "height_source": None})
                if r.id == "room_gabinet"
                else r
                for r in tgt.rooms
            )
        }
    )
    diff = compare_apartments(base, tgt)
    out = tmp_path / "diff.xlsx"
    res = export_diff_xlsx(diff, out)
    assert res.is_valid
    assert res.all_sheets_have_draft_notice
    assert res.formula_count >= 5
    assert res.unsafe_text_cells == ()
    assert res.room_row_count == len(diff.rooms)
    assert res.wall_row_count == len(diff.walls)
    assert res.opening_row_count == len(diff.openings)
    assert res.warning_row_count == len(diff.structural_warnings)

    wb = openpyxl.load_workbook(str(out), data_only=False)
    try:
        ws_sum = wb["Podsumowanie"]
        formula_vals = [str(ws_sum.cell(r, 2).value or "") for r in range(4, ws_sum.max_row + 1)]
        assert any('IF(COUNT(' in v and '"brak danych"' in v for v in formula_vals)
        ws_rooms = wb["Pomieszczenia"]
        names = [ws_rooms.cell(r, 5).value for r in range(4, ws_rooms.max_row + 1)]
        assert any(isinstance(n, str) and n.startswith("'=cmd|") for n in names)
    finally:
        wb.close()


def test_export_diff_docx_and_full_zip_with_docs(tmp_path: Path) -> None:
    pytest.importorskip("docx")
    pytest.importorskip("openpyxl")
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)

    docx_out = tmp_path / "diff.docx"
    d_res = export_diff_docx(diff, base, tgt, docx_out)
    assert d_res.is_valid
    assert d_res.has_header_draft_notice
    assert d_res.has_footer_draft_notice
    assert d_res.has_geometric_area_label
    assert d_res.has_norm_disclaimer
    assert d_res.has_blank_signature_line
    assert d_res.image_count >= 2

    zip_out = tmp_path / "diff_full.zip"
    z_res = export_diff_package(diff, base, tgt, zip_out, include_docs=True, scale=50, paper="A4")
    assert z_res.is_valid
    with zipfile.ZipFile(zip_out) as zf:
        names = set(zf.namelist())
        assert "02_zestawienia/raport_roznic.xlsx" in names
        assert "02_zestawienia/raport_roznic.docx" in names


def test_missing_optional_docs_dependency_fails_cleanly_without_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)

    real_import = builtins.__import__

    def _block_docs(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("openpyxl", "docx") or name.startswith(("openpyxl.", "docx.")):
            raise ImportError(f"Simulated missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_docs)

    xlsx_out = tmp_path / "should_not_exist.xlsx"
    with pytest.raises(DocsDependencyError):
        export_diff_xlsx(diff, xlsx_out)
    assert not xlsx_out.exists()

    docx_out = tmp_path / "should_not_exist.docx"
    with pytest.raises(DocsDependencyError):
        export_diff_docx(diff, base, tgt, docx_out)
    assert not docx_out.exists()

    zip_out = tmp_path / "should_not_exist.zip"
    with pytest.raises(DocsDependencyError):
        export_diff_package(diff, base, tgt, zip_out, include_docs=True)
    assert not zip_out.exists()

    # Core-only ZIP (include_docs=False) MUST succeed without [docs] installed.
    core_zip = tmp_path / "core_ok.zip"
    c_res = export_diff_package(diff, base, tgt, core_zip, include_docs=False)
    assert c_res.is_valid


def test_xlsx_project_id_formula_injection_blocked_and_tampered_formula_rejected(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from scan2plan.diff_docs_export import verify_diff_xlsx

    base = _load("renovation_baseline.json").model_copy(update={"project_id": "=1+1"})
    tgt = _load("renovation_target.json").model_copy(update={"project_id": "@SUM(A1:A2)"})
    diff = compare_apartments(base, tgt)
    out = tmp_path / "pid_inj.xlsx"
    res = export_diff_xlsx(diff, out)
    assert res.is_valid
    assert res.unexpected_formulas == ()
    assert res.unsafe_text_cells == ()

    wb = openpyxl.load_workbook(str(out), data_only=False)
    try:
        ws = wb["Podsumowanie"]
        assert ws.cell(4, 2).data_type == "s"
        assert ws.cell(4, 2).value == "'=1+1"
        assert ws.cell(5, 2).data_type == "s"
        assert ws.cell(5, 2).value == "'@SUM(A1:A2)"
        # Tamper workbook with an unauthorized formula -> verifier must reject it!
        ws.cell(4, 4).value = "=2+2"
        tampered = tmp_path / "tampered.xlsx"
        wb.save(str(tampered))
    finally:
        wb.close()

    t_res = verify_diff_xlsx(tampered, diff)
    assert not t_res.is_valid
    assert "Podsumowanie!D4" in t_res.unexpected_formulas


def test_xlsx_print_titles_and_volume_formula_matches_summary(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)
    out = tmp_path / "vol_formula.xlsx"
    res = export_diff_xlsx(diff, out)
    assert res.is_valid
    wb = openpyxl.load_workbook(str(out), data_only=False)
    try:
        for sname in wb.sheetnames:
            assert wb[sname].print_title_rows in ("1:3", "$1:$3")
            assert wb[sname].freeze_panes == "A4"
        ws_sum = wb["Podsumowanie"]
        vol_formula = str(ws_sum.cell(10, 2).value or "")
        assert "COUNTIFS(" in vol_formula and "SUM(" in vol_formula
        assert ws_sum.cell(10, 3).value == pytest.approx(diff.summary.total_volume_m3.delta, abs=1e-6)
        assert ws_sum.cell(18, 2).number_format == "0"
    finally:
        wb.close()


def test_docx_preview_banner_uses_unicode_ttf_for_polish_diacritics() -> None:
    from PIL import ImageFont

    from scan2plan.diff_docs_export import _load_preview_font, _render_diff_preview_png
    from scan2plan.diff_engine import DiffViewMode

    font = _load_preview_font(size=12)
    assert isinstance(font, ImageFont.FreeTypeFont)
    # Polish diacritics must produce distinct glyph bitmaps rather than identical .notdef boxes.
    masks = [bytes(font.getmask(ch)) for ch in ("ą", "ę", "ł", "ó", "ż")]
    assert all(len(m) > 0 for m in masks)
    assert len(set(masks)) == 5

    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)
    png_bytes = _render_diff_preview_png(diff, base, tgt, DiffViewMode.DEMOLITION)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
