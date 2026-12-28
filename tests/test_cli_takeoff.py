"""TASK 009C tests: `scan2plan takeoff` CLI subcommand (json/csv/xlsx, baseline, profile, guards)."""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from typing import Any

import pytest

from scan2plan.cli import main
from scan2plan.models import Apartment, VerificationStatus
from scan2plan.takeoff_models import PRESET_TYPICAL_WASTE, TakeoffProfile, TakeoffReport
from scan2plan.takeoff_xlsx_export import (
    REQUIRED_TAKEOFF_XLSX_SHEETS,
    verify_takeoff_csv,
    verify_takeoff_xlsx,
)

FIXTURES_DIFF = Path(__file__).resolve().parent / "fixtures" / "diff"


def test_cli_takeoff_json_stdout_file_csv_xlsx_and_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base_file = FIXTURES_DIFF / "renovation_baseline.json"
    tgt_file = FIXTURES_DIFF / "renovation_target.json"

    # JSON to stdout with preset waste + KNR threshold + baseline diff.
    rc = main(
        [
            "takeoff",
            str(tgt_file),
            "--baseline",
            str(base_file),
            "--preset-waste",
            "--deduction-mode",
            "knr_threshold",
            "--deduction-threshold",
            "1.0",
            "--format",
            "json",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    rep = TakeoffReport.model_validate_json(captured.out)
    assert rep.has_diff is True
    assert rep.profile.waste_rates == PRESET_TYPICAL_WASTE
    assert rep.profile.opening_deduction_mode == "knr_threshold"
    assert "Ostrzeżenia" in captured.err

    # JSON to file.
    out_json = tmp_path / "out" / "przedmiar.json"
    assert main(["takeoff", str(tgt_file), "--baseline", str(base_file), "--preset-waste", "--deduction-mode", "knr_threshold", "--format", "json", "-o", str(out_json)]) == 0
    assert TakeoffReport.model_validate_json(out_json.read_text(encoding="utf-8")).has_diff is True

    # CSV to file.
    out_csv = tmp_path / "out" / "przedmiar.csv"
    assert main(["takeoff", str(tgt_file), "--baseline", str(base_file), "--preset-waste", "--deduction-mode", "knr_threshold", "--format", "csv", "-o", str(out_csv)]) == 0
    assert verify_takeoff_csv(out_csv, rep).is_valid

    # XLSX to file (5 sheets verified).
    out_xlsx = tmp_path / "out" / "przedmiar.xlsx"
    assert main(["takeoff", str(tgt_file), "--baseline", str(base_file), "--preset-waste", "--deduction-mode", "knr_threshold", "--format", "xlsx", "-o", str(out_xlsx)]) == 0
    v_xlsx = verify_takeoff_xlsx(out_xlsx, rep)
    assert v_xlsx.is_valid
    assert v_xlsx.sheet_names == REQUIRED_TAKEOFF_XLSX_SHEETS


def test_cli_takeoff_profile_conflicts_symlink_rejected_and_missing_openpyxl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tgt_file = FIXTURES_DIFF / "renovation_target.json"

    # Explicit profile JSON works.
    prof = TakeoffProfile(profile_name="Custom profil", waste_rates=PRESET_TYPICAL_WASTE)
    prof_path = tmp_path / "profile.json"
    prof_path.write_text(prof.model_dump_json(indent=2), encoding="utf-8")
    out_json = tmp_path / "from_profile.json"
    assert main(["takeoff", str(tgt_file), "--profile", str(prof_path), "-o", str(out_json)]) == 0
    assert json.loads(out_json.read_text(encoding="utf-8"))["profile"]["profile_name"] == "Custom profil"

    # Conflicting/empty/invalid flags rejected.
    assert main(["takeoff", str(tgt_file), "--profile", str(prof_path), "--preset-waste"]) == 1
    assert main(["takeoff", str(tgt_file), "--deduction-threshold", "1.5"]) == 1
    assert main(["takeoff", str(tgt_file), "-o", ""]) == 1
    assert main(["takeoff", str(tgt_file), "--profile", ""]) == 1
    assert main(["takeoff", str(tgt_file), "--baseline", ""]) == 1
    assert main(["takeoff", str(tgt_file), "--tolerance", "-1"]) == 1

    # Corrupt profile JSON rejected.
    bad_prof = tmp_path / "bad_profile.json"
    bad_prof.write_text('{"waste_rates": {"tiles_pct": true}}', encoding="utf-8")
    assert main(["takeoff", str(tgt_file), "--profile", str(bad_prof)]) == 1

    # Output omitted for csv/xlsx rejected; directory output rejected.
    assert main(["takeoff", str(tgt_file), "--format", "csv"]) == 1
    assert main(["takeoff", str(tgt_file), "--format", "xlsx"]) == 1
    assert main(["takeoff", str(tgt_file), "--format", "json", "-o", str(tmp_path)]) == 1

    # Symlink profile rejected.
    sym_prof = tmp_path / "sym_profile.json"
    sym_prof.symlink_to(prof_path)
    assert main(["takeoff", str(tgt_file), "--profile", str(sym_prof)]) == 1
    assert "link symboliczny" in capsys.readouterr().err

    # REJECTED element in target OR baseline blocks export and preserves pre-existing valid file.
    apt = Apartment.model_validate_json(tgt_file.read_text(encoding="utf-8"))
    rej_walls = (apt.walls[0].model_copy(update={"status": VerificationStatus.REJECTED}), *apt.walls[1:])
    rej_file = tmp_path / "rejected.json"
    rej_file.write_text(apt.model_copy(update={"walls": rej_walls}).model_dump_json(indent=2), encoding="utf-8")
    keep = tmp_path / "keep.csv"
    keep.write_text("KEEP", encoding="utf-8")
    assert main(["takeoff", str(rej_file), "--format", "csv", "-o", str(keep)]) == 1
    assert main(["takeoff", str(tgt_file), "--baseline", str(rej_file), "--format", "csv", "-o", str(keep)]) == 1
    assert keep.read_text(encoding="utf-8") == "KEEP"

    # Missing openpyxl blocks xlsx without creating target dir or clobbering existing xlsx; csv still succeeds.
    real_import = builtins.__import__

    def _block_openpyxl(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("No module named 'openpyxl'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_openpyxl)
    missing_dir = tmp_path / "no_docs_dir"
    assert main(["takeoff", str(tgt_file), "--format", "xlsx", "-o", str(missing_dir / "t.xlsx")]) == 1
    assert not missing_dir.exists()
    keep_xlsx = tmp_path / "keep.xlsx"
    keep_xlsx.write_bytes(b"KEEP_XLSX")
    assert main(["takeoff", str(tgt_file), "--format", "xlsx", "-o", str(keep_xlsx)]) == 1
    assert keep_xlsx.read_bytes() == b"KEEP_XLSX"
    assert main(["takeoff", str(tgt_file), "--format", "csv", "-o", str(tmp_path / "ok.csv")]) == 0
