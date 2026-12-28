"""Tests for Quantity Takeoff XLSX (5 sheets), CSV (UTF-8 BOM), and JSON exports (v0.9 – TASK 009B)."""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import Any

import pytest

from scan2plan.documentation import DRAFT_DOCUMENT_NOTICE, MISSING_VALUE_LABEL, DocsDependencyError
from scan2plan.dxf_export import ExportBlockedError
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Room,
    StructuralType,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.takeoff_engine import calculate_takeoff
from scan2plan.takeoff_models import (
    PRESET_TYPICAL_WASTE,
    RoomFinishSpec,
    TakeoffProfile,
    TakeoffReport,
)
from scan2plan.takeoff_xlsx_export import (
    REQUIRED_TAKEOFF_XLSX_SHEETS,
    TakeoffCsvVerificationResult,
    TakeoffExportVerificationError,
    TakeoffJsonVerificationResult,
    export_takeoff_csv,
    export_takeoff_json,
    export_takeoff_xlsx,
    verify_takeoff_csv,
    verify_takeoff_json,
    verify_takeoff_xlsx,
)


def _make_apt(
    *,
    name: str = "Mieszkanie testowe",
    project_id: str = "TO-09B",
    height_m: float | None = 2.70,
    wall_type: StructuralType = StructuralType.LOAD_BEARING,
    wall_thickness_m: float | None = 0.25,
    status: VerificationStatus = VerificationStatus.MEASURED,
    second_room_height_m: float | None = None,
    with_second_room: bool = False,
) -> Apartment:
    vs = [
        Vertex(id="v1", x=0.0, y=0.0, status=status),
        Vertex(id="v2", x=4.0, y=0.0, status=status),
        Vertex(id="v3", x=4.0, y=3.0, status=status),
        Vertex(id="v4", x=0.0, y=3.0, status=status),
    ]
    segs = [
        BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
        BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
        BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
        BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", source=MeasurementSource.MANUAL_MEASUREMENT, status=status, structural_type=wall_type),
    ]
    walls = [
        Wall(id="w1", face_segment_ids=("s1",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
        Wall(id="w2", face_segment_ids=("s2",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
        Wall(id="w3", face_segment_ids=("s3",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
        Wall(id="w4", face_segment_ids=("s4",), thickness_m=wall_thickness_m, structural_type=wall_type, status=status),
    ]
    rooms = [
        Room(
            id="r1",
            name=name,
            vertex_ids=("v1", "v2", "v3", "v4"),
            height_m=height_m,
            height_source=MeasurementSource.MANUAL_MEASUREMENT if height_m is not None else None,
            height_status=status if height_m is not None else VerificationStatus.UNKNOWN,
        )
    ]
    if with_second_room:
        vs.extend(
            [
                Vertex(id="v5", x=4.30, y=0.0, status=status),
                Vertex(id="v6", x=7.30, y=0.0, status=status),
                Vertex(id="v7", x=7.30, y=3.0, status=status),
                Vertex(id="v8", x=4.30, y=3.0, status=status),
            ]
        )
        segs.extend(
            [
                BoundarySegment(id="s5", start_vertex_id="v5", end_vertex_id="v6", source=MeasurementSource.MANUAL_MEASUREMENT, status=status),
                BoundarySegment(id="s6", start_vertex_id="v6", end_vertex_id="v7", source=MeasurementSource.MANUAL_MEASUREMENT, status=status),
                BoundarySegment(id="s7", start_vertex_id="v7", end_vertex_id="v8", source=MeasurementSource.MANUAL_MEASUREMENT, status=status),
                BoundarySegment(id="s8", start_vertex_id="v8", end_vertex_id="v5", source=MeasurementSource.MANUAL_MEASUREMENT, status=status),
            ]
        )
        rooms.append(
            Room(
                id="r2",
                name="Pokój 2",
                vertex_ids=("v5", "v6", "v7", "v8"),
                height_m=second_room_height_m,
                height_source=MeasurementSource.MANUAL_MEASUREMENT if second_room_height_m is not None else None,
                height_status=status if second_room_height_m is not None else VerificationStatus.UNKNOWN,
            )
        )
    door = Opening(
        id="d1",
        opening_type=OpeningType.DOOR,
        segment_id="s1",
        reference_vertex_id="v1",
        distance_from_ref_m=0.5,
        width_m=0.90,
        height_m=2.00,
    )
    return Apartment(
        schema_version="1.1",
        project_id=project_id,
        name=name,
        state=ApartmentState.OBSERVED,
        vertices=tuple(vs),
        boundary_segments=tuple(segs),
        rooms=tuple(rooms),
        walls=tuple(walls),
        openings=(door,),
    )


def test_takeoff_xlsx_5_sheets_formulas_blank_prices_diff_and_multiroom_guard(tmp_path: Path) -> None:
    base = _make_apt(
        height_m=2.70,
        wall_type=StructuralType.LOAD_BEARING,
        wall_thickness_m=0.25,
        with_second_room=True,
        second_room_height_m=None,
    )
    target = base.model_copy(
        update={
            "state": ApartmentState.PROPOSED,
            "walls": tuple(w for w in base.walls if w.id != "w2"),
        }
    )
    profile = TakeoffProfile(
        waste_rates=PRESET_TYPICAL_WASTE,
        opening_deduction_mode="knr_threshold",
        deduction_threshold_m2=1.0,
        room_finishes=(RoomFinishSpec(room_id="r1", floor_finish="tiles", wall_finish="paint"),),
    )
    rep = calculate_takeoff(target, profile=profile, baseline=base)
    out = tmp_path / "przedmiar.xlsx"
    res = export_takeoff_xlsx(rep, out)

    assert res.is_valid
    assert res.sheet_names == REQUIRED_TAKEOFF_XLSX_SHEETS
    assert res.all_sheets_have_draft_notice is True
    assert res.has_required_disclaimers is True
    assert res.unexpected_formulas == ()
    assert res.unsafe_text_cells == ()
    assert res.non_empty_price_cells == ()
    assert res.room_row_count == 2
    assert res.material_row_count == len(rep.materials)
    assert res.demolition_row_count == len(rep.demolition_and_new)
    assert res.warning_row_count == len(rep.warnings) + len(rep.structural_warnings)

    import openpyxl

    wb = openpyxl.load_workbook(out, data_only=False)
    try:
        ws_sum = wb["Podsumowanie"]
        assert ws_sum["B10"].value == 2
        assert "'Pomieszczenia'!G4:G5" in str(ws_sum["B11"].value)
        assert "'Pomieszczenia'!K4:K5" in str(ws_sum["B13"].value)
        assert ws_sum["B27"].value == pytest.approx(3.0)
        ws_mat = wb["Zestawienie materiałów"]
        assert ws_mat["J4"].value is None
        assert ws_mat["K4"].value is None
        assert ws_mat["G4"].value == '=IF(ISNUMBER(E4),E4*(1+F4/100),"brak danych")'
        ws_demo = wb["Rozbiórki i nowe"]
        assert ws_demo["A4"].value == rep.demolition_and_new[0].diff_id
        ws_warn = wb["Braki i ostrzeżenia"]
        assert ws_warn["B4"].value == rep.warnings[0].code
    finally:
        wb.close()


def test_takeoff_xlsx_tamper_detection_catches_all_audit_vectors(tmp_path: Path) -> None:
    rep = calculate_takeoff(
        _make_apt(height_m=2.70, wall_type=StructuralType.LOAD_BEARING),
        baseline=_make_apt(height_m=2.70, wall_type=StructuralType.LOAD_BEARING),
    )
    rep_with_warn = calculate_takeoff(_make_apt(height_m=None))
    xlsx_path = tmp_path / "base.xlsx"
    assert export_takeoff_xlsx(rep_with_warn, xlsx_path).is_valid

    import openpyxl

    # 1. Deleted formula (B11 = 999.0) + degraded warning + wrong numeric + fake RAZEM + K4 price
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    wb["Podsumowanie"]["B11"].value = 999.0
    wb["Braki i ostrzeżenia"]["C4"].value = "Informacja"
    wb["Pomieszczenia"]["G4"].value = 99.0
    wb["Pomieszczenia"]["A5"].value = "INNE"
    wb["Zestawienie materiałów"]["K4"].value = 123.45
    wb.save(xlsx_path)
    wb.close()

    t1 = verify_takeoff_xlsx(xlsx_path, rep_with_warn)
    assert not t1.is_valid
    joined = " | ".join(t1.failure_reasons)
    assert "wymaganych formuł" in joined
    assert "Braki i ostrzeżenia" in joined
    assert "Pomieszczenia!R4C7" in joined
    assert "RAZEM" in joined
    assert "Zestawienie materiałów!K4" in joined

    # 2. Allowed formula stored as data_type="s" MUST fail
    assert export_takeoff_xlsx(rep, xlsx_path).is_valid
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    c = wb["Podsumowanie"]["B11"]
    formula_txt = str(c.value)
    c.value = formula_txt
    c.data_type = "s"
    wb.save(xlsx_path)
    wb.close()
    t2 = verify_takeoff_xlsx(xlsx_path, rep)
    assert not t2.is_valid
    assert t2.unexpected_formulas

    # 3. Missing sheet MUST fail
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    del wb["Braki i ostrzeżenia"]
    wb.save(xlsx_path)
    wb.close()
    assert not verify_takeoff_xlsx(xlsx_path, rep).is_valid


def test_takeoff_csv_json_injection_disclaimers_and_verifier_errors(tmp_path: Path) -> None:
    apt = _make_apt(project_id="=SUM(A1:A2)", name="@CMD|' /C calc'!A0", height_m=None)
    rep = calculate_takeoff(apt)

    # XLSX injection safety
    xlsx_path = tmp_path / "safe.xlsx"
    xres = export_takeoff_xlsx(rep, xlsx_path)
    assert xres.is_valid and xres.unsafe_text_cells == ()

    import openpyxl

    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        assert wb["Podsumowanie"]["B4"].data_type == "s"
        assert str(wb["Podsumowanie"]["B4"].value).startswith("'")
        assert str(wb["Pomieszczenia"]["B4"].value).startswith("'")
        assert wb["Pomieszczenia"]["J4"].value == MISSING_VALUE_LABEL
        assert wb["Pomieszczenia"]["O4"].value == MISSING_VALUE_LABEL
    finally:
        wb.close()

    # CSV UTF-8 BOM + `;` + ALL 3 disclaimers + Polish commas + blank price
    csv_path = tmp_path / "przedmiar.csv"
    cres = export_takeoff_csv(rep, csv_path)
    assert cres.is_valid
    assert cres.has_utf8_bom and cres.has_draft_notice and cres.unsafe_cells == ()
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert DRAFT_DOCUMENT_NOTICE in text
    assert rep.flat_ceiling_note_pl in text
    assert rep.height_norm_note_pl in text
    assert rep.structural_disclaimer_pl in text
    assert "0,0" in text  # Polish decimal comma

    # Direct verifier error handling (never raises raw UnicodeDecodeError / ValidationError!)
    bad_utf8 = tmp_path / "bad_utf8.csv"
    bad_utf8.write_bytes(b"\xff\xfe\x00bad")
    assert not verify_takeoff_csv(bad_utf8, rep).is_valid

    bad_csv = tmp_path / "tampered.csv"
    lines = text.splitlines()
    lines[1] = "Zły;Nagłówek"
    bad_csv.write_bytes(("\r\n".join(lines)).encode("utf-8-sig"))
    assert not verify_takeoff_csv(bad_csv, rep).is_valid

    bad_price_csv = tmp_path / "price.csv"
    p_lines = text.splitlines()
    p_parts = p_lines[2].split(";")
    p_parts[9] = "50,00"
    p_lines[2] = ";".join(p_parts)
    bad_price_csv.write_bytes(("\r\n".join(p_lines)).encode("utf-8-sig"))
    assert not verify_takeoff_csv(bad_price_csv, rep).is_valid

    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"\xff\xfe")
    assert not verify_takeoff_json(bad_json, rep).is_valid
    bad_json.write_text("{not json", encoding="utf-8")
    assert not verify_takeoff_json(bad_json, rep).is_valid

    # Full JSON equality roundtrip
    json_path = tmp_path / "przedmiar.json"
    assert export_takeoff_json(rep, json_path).is_valid
    assert TakeoffReport.model_validate_json(json_path.read_text(encoding="utf-8")) == rep


def test_takeoff_exports_preserve_existing_file_on_verify_failure_and_block_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rep = calculate_takeoff(_make_apt())

    # REJECTED element hard-blocks takeoff before any export
    with pytest.raises(ExportBlockedError):
        calculate_takeoff(_make_apt(status=VerificationStatus.REJECTED))

    # Pre-existing valid CSV & JSON MUST survive failed verification untouched
    csv_path = tmp_path / "keep.csv"
    json_path = tmp_path / "keep.json"
    csv_path.write_text("ORIGINAL_CSV", encoding="utf-8")
    json_path.write_text("ORIGINAL_JSON", encoding="utf-8")

    monkeypatch.setattr(
        "scan2plan.takeoff_xlsx_export.verify_takeoff_csv",
        lambda p, _r: TakeoffCsvVerificationResult(
            path=p, has_utf8_bom=False, has_draft_notice=False, material_row_count=0, unsafe_cells=(), failure_reasons=("forced fail",)
        ),
    )
    with pytest.raises(TakeoffExportVerificationError):
        export_takeoff_csv(rep, csv_path)
    assert csv_path.read_text(encoding="utf-8") == "ORIGINAL_CSV"

    monkeypatch.setattr(
        "scan2plan.takeoff_xlsx_export.verify_takeoff_json",
        lambda p, _r: TakeoffJsonVerificationResult(
            path=p, has_draft_notice=False, room_count=0, material_count=0, failure_reasons=("forced fail",)
        ),
    )
    with pytest.raises(TakeoffExportVerificationError):
        export_takeoff_json(rep, json_path)
    assert json_path.read_text(encoding="utf-8") == "ORIGINAL_JSON"


def test_missing_openpyxl_blocks_xlsx_without_breaking_csv_or_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rep = calculate_takeoff(_make_apt())
    real_import = builtins.__import__

    def _no_openpyxl(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("mocked missing openpyxl")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_openpyxl)

    xlsx_missing = tmp_path / "blocked_dir" / "blocked.xlsx"
    with pytest.raises(DocsDependencyError):
        export_takeoff_xlsx(rep, xlsx_missing)
    assert not xlsx_missing.parent.exists()

    assert export_takeoff_json(rep, tmp_path / "ok.json").is_valid
    assert export_takeoff_csv(rep, tmp_path / "ok.csv").is_valid
