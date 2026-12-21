"""End-to-end CLI execution tests covering TEST 17."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scan2plan", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_17_cli_validate_valid_and_invalid(tmp_path: Path) -> None:
    report_ok = tmp_path / "report_ok.json"
    res_ok = _run_cli(
        "validate",
        str(EXAMPLES_DIR / "apartment_rectangle.json"),
        "--report",
        str(report_ok),
    )
    assert res_ok.returncode == 0
    assert "POPRAWNA Z OSTRZEŻENIAMI" in res_ok.stdout
    assert report_ok.is_file()
    parsed_ok = json.loads(report_ok.read_text(encoding="utf-8"))
    assert parsed_ok["is_valid"] is True

    report_bad = tmp_path / "report_bad.json"
    res_bad = _run_cli(
        "validate",
        str(EXAMPLES_DIR / "apartment_invalid.json"),
        "--report",
        str(report_bad),
    )
    assert res_bad.returncode != 0
    assert "NIEPOPRAWNA" in res_bad.stderr
    assert report_bad.is_file()
    parsed_bad = json.loads(report_bad.read_text(encoding="utf-8"))
    assert parsed_bad["is_valid"] is False
    assert parsed_bad["error_count"] >= 1


def test_17_cli_inspect_valid_and_invalid() -> None:
    res_ok = _run_cli("inspect", str(EXAMPLES_DIR / "apartment_rectangle.json"))
    assert res_ok.returncode == 0
    assert "Projekt: TEST-001" in res_ok.stdout
    assert "Pomieszczenie: Salon" in res_ok.stdout
    assert "Powierzchnia geometryczna: 12,00 m²" in res_ok.stdout
    assert "Obwód: 14,00 m" in res_ok.stdout
    assert "Wysokość: 2,80 m" in res_ok.stdout
    assert "Kubatura: 33,60 m³" in res_ok.stdout
    assert "Powierzchnia ścian brutto: 39,20 m²" in res_ok.stdout
    assert "Walidacja: POPRAWNA Z OSTRZEŻENIAMI" in res_ok.stdout

    res_bad = _run_cli("inspect", str(EXAMPLES_DIR / "apartment_invalid.json"))
    assert res_bad.returncode != 0
    assert "NIEPOPRAWNA" in res_bad.stderr


def test_17_cli_export_valid_and_protection_against_invalid(tmp_path: Path) -> None:
    out_dir = tmp_path / "valid_export"
    res_ok = _run_cli(
        "export",
        str(EXAMPLES_DIR / "apartment_rectangle.json"),
        "--output",
        str(out_dir),
    )
    assert res_ok.returncode == 0

    dxf_path = out_dir / "inventory.dxf"
    pdf_path = out_dir / "inventory.pdf"
    val_path = out_dir / "validation.json"
    assert dxf_path.is_file()
    assert pdf_path.is_file()
    assert val_path.is_file()

    orig_dxf = dxf_path.read_bytes()
    orig_pdf = pdf_path.read_bytes()
    orig_val = val_path.read_bytes()

    # Running export with invalid data onto the same output dir must fail AND preserve existing valid files
    err_report_path = tmp_path / "error_validation.json"
    res_bad_overwrite = _run_cli(
        "export",
        str(EXAMPLES_DIR / "apartment_invalid.json"),
        "--output",
        str(out_dir),
        "--report",
        str(err_report_path),
    )
    assert res_bad_overwrite.returncode != 0
    assert dxf_path.read_bytes() == orig_dxf
    assert pdf_path.read_bytes() == orig_pdf
    assert val_path.read_bytes() == orig_val
    assert err_report_path.is_file()
    assert json.loads(err_report_path.read_text(encoding="utf-8"))["is_valid"] is False

    # Running export with invalid data onto a fresh empty dir must NOT create DXF/PDF, but writes validation.json
    empty_out = tmp_path / "invalid_export"
    res_bad_fresh = _run_cli(
        "export",
        str(EXAMPLES_DIR / "apartment_invalid.json"),
        "--output",
        str(empty_out),
    )
    assert res_bad_fresh.returncode != 0
    assert not (empty_out / "inventory.dxf").exists()
    assert not (empty_out / "inventory.pdf").exists()
    assert (empty_out / "validation.json").is_file()
    assert json.loads((empty_out / "validation.json").read_text(encoding="utf-8"))["is_valid"] is False
