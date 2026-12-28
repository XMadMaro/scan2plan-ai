"""Tests for verified v1.0 Business Pilot exports: JSON, CSV, PDF, and optional XLSX (TASK 010B)."""

from __future__ import annotations

import builtins
import csv
import io
from pathlib import Path

import pytest
from pypdf import PdfReader

from scan2plan.documentation import DocsDependencyError
from scan2plan.pilot_engine import evaluate_pilot_case
from scan2plan.pilot_export import (
    PILOT_XLSX_SHEETS,
    export_pilot_csv,
    export_pilot_json,
    export_pilot_pdf,
    export_pilot_xlsx,
    verify_pilot_csv,
    verify_pilot_json,
    verify_pilot_pdf,
    verify_pilot_xlsx,
)
from scan2plan.pilot_models import (
    PILOT_DISCLAIMER_PL,
    PILOT_DRAFT_NOTICE_PL,
    ControlCheckSample,
    PilotCase,
    PilotFeedbackItem,
    TimeEntry,
)


def _sample_evaluation() -> list:
    case = PilotCase(
        case_id="pilot_lodz_01",
        title="Kamienica Łódź – żółty lokal ąęćłńóśźż",
        status="in_progress",
        notes="=SUM(A1:A2) test formuły <tag>&ok",
        control_samples=(
            ControlCheckSample(
                sample_id="s1",
                label="Przekątna salonu",
                element_id="seg_1",
                reference_m=5.120,
                measured_m=5.132,
            ),
        ),
        time_entries=(
            TimeEntry(
                entry_id="t1",
                phase="field_measurement",
                actor_role="operator",
                actual_minutes=28.0,
                baseline_minutes=55.0,
                baseline_source="Pomiar taśmą",
            ),
            TimeEntry(
                entry_id="t2",
                phase="review_qa",
                actor_role="architect",
                actual_minutes=14.0,
            ),
        ),
        feedback=(
            PilotFeedbackItem(
                feedback_id="f1",
                actor_role="architect",
                severity="MEDIUM",
                area="TopBar",
                message_pl="+CMD(1) Świetny eksport DXF, brakuje szybszego filtra & <ok>.",
            ),
        ),
    )
    return [evaluate_pilot_case(case)]


def test_export_json_roundtrip_and_verification(tmp_path: Path) -> None:
    evs = _sample_evaluation()
    out = tmp_path / "pilot.json"
    receipt = export_pilot_json(evs, out)
    assert receipt.is_valid
    assert receipt.case_count == 1
    check = verify_pilot_json(out, expected_cases=1)
    assert check.is_valid


def test_export_csv_bom_and_formula_injection_defense(tmp_path: Path) -> None:
    evs = _sample_evaluation()
    out = tmp_path / "pilot.csv"
    receipt = export_pilot_csv(evs, out)
    assert receipt.is_valid
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows[0][0] == PILOT_DRAFT_NOTICE_PL
    assert rows[1][0] == PILOT_DISCLAIMER_PL
    # Note starting with '=' must be neutralized with leading apostrophe.
    assert rows[3][-1].startswith("'=SUM(A1:A2)")
    assert verify_pilot_csv(out, expected_cases=1).is_valid


def test_export_pdf_polish_utf8_and_disclaimers(tmp_path: Path) -> None:
    evs = _sample_evaluation()
    out = tmp_path / "pilot.pdf"
    receipt = export_pilot_pdf(evs, out)
    assert receipt.is_valid
    assert receipt.page_count is not None and receipt.page_count >= 1
    reader = PdfReader(str(out))
    text = " ".join((p.extract_text() or "") for p in reader.pages)
    assert "DOKUMENTACJA ROBOCZA" in text
    assert "RAPORT PILOTAŻOWY" in text
    assert "Kamienica Łódź" in text
    assert verify_pilot_pdf(out, expected_cases=1).is_valid


def test_export_xlsx_and_missing_openpyxl_behavior(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evs = _sample_evaluation()
    out = tmp_path / "pilot.xlsx"
    try:
        receipt = export_pilot_xlsx(evs, out)
        assert receipt.is_valid
        assert receipt.sheet_names == PILOT_XLSX_SHEETS
        assert verify_pilot_xlsx(out, expected_cases=1).is_valid
    except DocsDependencyError:
        pytest.skip("Opcjonalna grupa [docs] (openpyxl) niezainstalowana.")

    real_import = builtins.__import__

    def _block_openpyxl(name: str, *args, **kwargs):
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_openpyxl)
    with pytest.raises(DocsDependencyError):
        export_pilot_xlsx(evs, tmp_path / "missing.xlsx")
