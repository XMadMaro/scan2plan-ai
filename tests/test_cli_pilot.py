"""CLI end-to-end tests for ``scan2plan pilot`` (v1.0 – TASK 010C)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scan2plan.cli import main

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def test_cli_pilot_full_roundtrip_and_reports(tmp_path: Path, capsys) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", ws / "apt.json")

    assert (
        main(
            [
                "pilot",
                "init",
                "--workspace",
                str(ws),
                "--case-id",
                "lokal_1",
                "--title",
                "Mieszkanie próbne",
                "--project",
                "apt.json",
                "--reference",
                "apt.json",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "pilot",
                "add-sample",
                "--workspace",
                str(ws),
                "--case-id",
                "lokal_1",
                "--sample-id",
                "p1",
                "--label",
                "Szerokość",
                "--reference-m",
                "4.00",
                "--measured-m",
                "4.01",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "pilot",
                "log-time",
                "--workspace",
                str(ws),
                "--case-id",
                "lokal_1",
                "--entry-id",
                "t1",
                "--phase",
                "field_measurement",
                "--minutes",
                "20",
                "--baseline-minutes",
                "40",
                "--baseline-source",
                "Ręcznie",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "pilot",
                "check",
                "--workspace",
                str(ws),
                "--case-id",
                "lokal_1",
                "--item-id",
                "field_perimeter",
                "--status",
                "passed",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "pilot",
                "feedback",
                "--workspace",
                str(ws),
                "--case-id",
                "lokal_1",
                "--feedback-id",
                "f1",
                "--role",
                "architect",
                "--severity",
                "PRAISE",
                "--area",
                "PDF",
                "--message",
                "Czytelny rzut.",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["pilot", "evaluate", "--workspace", str(ws), "--case-id", "lokal_1"]) == 0
    ev = json.loads(capsys.readouterr().out)
    assert ev["control_accuracy"]["mae_mm"] == pytest.approx(10.0, abs=1e-9)
    assert ev["model_accuracy"]["area_mae_m2"] == pytest.approx(0.0, abs=1e-9)
    assert ev["time_summary"]["total_saved_pct"] == pytest.approx(50.0, abs=1e-9)

    pdf_out = tmp_path / "raport.pdf"
    csv_out = tmp_path / "raport.csv"
    json_out = tmp_path / "raport.json"
    assert main(["pilot", "report", "--workspace", str(ws), "--format", "pdf", "-o", str(pdf_out)]) == 0
    assert main(["pilot", "report", "--workspace", str(ws), "--format", "csv", "-o", str(csv_out)]) == 0
    assert main(["pilot", "report", "--workspace", str(ws), "--format", "json", "-o", str(json_out)]) == 0
    assert pdf_out.is_file() and pdf_out.stat().st_size > 200
    assert csv_out.is_file() and csv_out.read_bytes().startswith(b"\xef\xbb\xbf")
    assert json_out.is_file()
