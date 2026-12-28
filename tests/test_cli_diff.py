"""TASK 007C tests: CLI clone-state and diff commands."""

from __future__ import annotations

import builtins
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scan2plan.cli import main
from scan2plan.models import Apartment
from scan2plan.workspace import WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
FIXTURES_DIFF = Path(__file__).resolve().parent / "fixtures" / "diff"


def test_cli_clone_state_standalone_and_with_workspace(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = FIXTURES_DIFF / "renovation_baseline.json"
    out = tmp_path / "proposed.json"

    assert main(["clone-state", str(src), "--state", "proposed", "--output", str(out), "--name", "Projekt X"]) == 0
    cloned = Apartment.model_validate_json(out.read_text(encoding="utf-8"))
    assert cloned.state.value == "proposed"
    assert cloned.name == "Projekt X"
    assert cloned.project_id == "DIFF-DEMO-001"
    load_wall = next(w for w in cloned.walls if w.id == "wall_load_south_s")
    assert load_wall.status.value == "approved"

    # Refuses overwrite without --overwrite.
    assert main(["clone-state", str(src), "--state", "as_built", "--output", str(out)]) == 1
    assert Apartment.model_validate_json(out.read_text(encoding="utf-8")).state.value == "proposed"

    # Invalid model blocked (exit 1, no output created).
    bad_out = tmp_path / "bad_out.json"
    assert main(["clone-state", str(EXAMPLES_DIR / "apartment_invalid.json"), "--state", "proposed", "--output", str(bad_out)]) == 1
    assert not bad_out.exists()

    # With --workspace writes sidecar history/ lineage.
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(src, ws / "obs.json")
    rc = main(
        [
            "clone-state",
            "obs.json",
            "--state",
            "proposed",
            "--output",
            "prop.json",
            "--workspace",
            str(ws),
            "--note",
            "Z CLI",
        ]
    )
    assert rc == 0
    log = WorkspaceStore(ws).read_change_log("prop.json")
    assert log is not None
    assert log.lineage is not None
    assert log.lineage.parent_relative_path == "obs.json"
    assert log.lineage.note == "Z CLI"
    capsys.readouterr()


def test_cli_diff_all_json_zip_and_error_blocking(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = FIXTURES_DIFF / "renovation_baseline.json"
    tgt = FIXTURES_DIFF / "renovation_target.json"

    # --format all --no-docs
    out_dir = tmp_path / "all_core"
    assert main(["diff", str(base), str(tgt), "--output", str(out_dir), "--format", "all", "--no-docs"]) == 0
    for fname in (
        "diff.json",
        "raport_roznic.pdf",
        "rzut_wyburzen.svg",
        "rzut_wyburzen.dxf",
        "rzut_wyburzen.pdf",
        "rzut_nowych_elementow.svg",
        "rzut_nowych_elementow.dxf",
        "rzut_nowych_elementow.pdf",
        "porownanie_laczne.svg",
        "porownanie_laczne.dxf",
        "porownanie_laczne.pdf",
    ):
        assert (out_dir / fname).is_file(), f"Missing {fname}"
    assert not (out_dir / "raport_roznic.xlsx").exists()
    assert not (out_dir / "raport_roznic.docx").exists()

    # --format json with id_only
    json_out = tmp_path / "diff_id.json"
    assert main(["diff", str(base), str(tgt), "--output", str(json_out), "--format", "json", "--mode", "id_only"]) == 0
    parsed = json.loads(json_out.read_text(encoding="utf-8"))
    assert parsed["summary"]["geometry_matched_count"] == 0

    # --format zip --no-docs
    zip_out = tmp_path / "diff.zip"
    assert main(["diff", str(base), str(tgt), "--output", str(zip_out), "--format", "zip", "--no-docs", "--scale", "1:50"]) == 0
    with zipfile.ZipFile(zip_out) as zf:
        assert "manifest.json" in zf.namelist()
        assert not any(n.endswith((".xlsx", ".docx")) for n in zf.namelist())

    # Invalid input blocked without creating or clobbering existing file.
    keep = tmp_path / "keep.json"
    keep.write_text("KEEP", encoding="utf-8")
    assert main(["diff", str(EXAMPLES_DIR / "apartment_invalid.json"), str(tgt), "--output", str(keep), "--format", "json"]) == 1
    assert keep.read_text(encoding="utf-8") == "KEEP"
    capsys.readouterr()


def test_cli_diff_missing_docs_exits_1_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = FIXTURES_DIFF / "renovation_baseline.json"
    tgt = FIXTURES_DIFF / "renovation_target.json"
    real_import = builtins.__import__

    def _block_docs(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("openpyxl", "docx") or name.startswith(("openpyxl.", "docx.")):
            raise ImportError(f"Simulated missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_docs)

    out_xlsx = tmp_path / "nope.xlsx"
    assert main(["diff", str(base), str(tgt), "--output", str(out_xlsx), "--format", "xlsx"]) == 1
    assert not out_xlsx.exists()

    out_docx = tmp_path / "nope.docx"
    assert main(["diff", str(base), str(tgt), "--output", str(out_docx), "--format", "docx"]) == 1
    assert not out_docx.exists()

    out_all = tmp_path / "nope_all"
    assert main(["diff", str(base), str(tgt), "--output", str(out_all), "--format", "all"]) == 1
    assert not out_all.exists()

    out_zip = tmp_path / "nope.zip"
    assert main(["diff", str(base), str(tgt), "--output", str(out_zip), "--format", "zip"]) == 1
    assert not out_zip.exists()

    # Core-only fallback succeeds with --no-docs.
    ok_all = tmp_path / "ok_all_nodocs"
    assert main(["diff", str(base), str(tgt), "--output", str(ok_all), "--format", "all", "--no-docs"]) == 0
    assert (ok_all / "diff.json").is_file()

    ok_zip = tmp_path / "ok_nodocs.zip"
    assert main(["diff", str(base), str(tgt), "--output", str(ok_zip), "--format", "zip", "--no-docs"]) == 0
    assert ok_zip.is_file()


def test_cli_audit_regressions_missing_corrupt_json_and_workspace_traversal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = FIXTURES_DIFF / "renovation_baseline.json"
    tgt = FIXTURES_DIFF / "renovation_target.json"
    missing = tmp_path / "does_not_exist.json"
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")

    # diff and clone-state handle missing and corrupt JSON cleanly (exit 1, no AttributeError).
    for bad in (missing, corrupt):
        out_diff = tmp_path / "bad_diff.json"
        assert main(["diff", str(bad), str(tgt), "--output", str(out_diff), "--format", "json"]) == 1
        assert not out_diff.exists()

        out_tgt = tmp_path / "bad_tgt.json"
        assert main(["diff", str(base), str(bad), "--output", str(out_tgt), "--format", "json"]) == 1
        assert not out_tgt.exists()

        out_clone = tmp_path / "bad_clone.json"
        assert main(["clone-state", str(bad), "--state", "proposed", "--output", str(out_clone)]) == 1
        assert not out_clone.exists()

    # diff --format all refuses an existing regular file as --output without clobbering it.
    existing_file = tmp_path / "not_a_dir.txt"
    existing_file.write_text("PRESERVE", encoding="utf-8")
    assert main(["diff", str(base), str(tgt), "--output", str(existing_file), "--format", "all", "--no-docs"]) == 1
    assert existing_file.read_text(encoding="utf-8") == "PRESERVE"

    # clone-state --workspace rejects absolute and '..' paths in both input_file and --output.
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(base, ws / "obs.json")
    outside_out = tmp_path / "outside.json"
    for bad_in, bad_out in (
        (str(base), "ok.json"),
        ("../outside_in.json", "ok.json"),
        ("obs.json", str(outside_out)),
        ("obs.json", "../escape.json"),
    ):
        assert (
            main(
                [
                    "clone-state",
                    bad_in,
                    "--state",
                    "proposed",
                    "--output",
                    bad_out,
                    "--workspace",
                    str(ws),
                ]
            )
            == 1
        )
    assert not outside_out.exists()
    assert not (tmp_path / "escape.json").exists()
    captured = capsys.readouterr()
    assert "AttributeError" not in captured.err
    assert captured.err.strip() != ""


def test_rollback_double_fault_preserves_primary_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import scan2plan.cli as cli_mod
    import scan2plan.workspace as ws_mod
    from scan2plan.models import ApartmentState
    from scan2plan.workspace import WorkspaceError

    # 1. workspace.clone_project_state rollback catches WorkspaceError from _write_atomic.
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(FIXTURES_DIFF / "renovation_baseline.json", ws / "src.json")
    shutil.copy(FIXTURES_DIFF / "renovation_baseline.json", ws / "dst.json")
    store = WorkspaceStore(ws)

    def _fail_log(_self: WorkspaceStore, _log: Any) -> Path:
        raise RuntimeError("PRIMARY_LOG_ERROR")

    real_write_atomic = ws_mod._write_atomic

    def _fail_atomic_on_rollback(target: Path, data: bytes, msg: str) -> None:
        if "Przywracanie" in msg:
            raise WorkspaceError("IO_ERROR", "ROLLBACK_DISK_FULL")
        real_write_atomic(target, data, msg)

    monkeypatch.setattr(WorkspaceStore, "write_change_log", _fail_log)
    monkeypatch.setattr(ws_mod, "_write_atomic", _fail_atomic_on_rollback)
    with pytest.raises(RuntimeError, match="PRIMARY_LOG_ERROR"):
        store.clone_project_state("src.json", "dst.json", ApartmentState.PROPOSED, overwrite=True)

    # 2. cli.py diff --format all rollback cleans temp files and keeps primary error message.
    out_dir = tmp_path / "batch"
    out_dir.mkdir()
    (out_dir / "diff.json").write_text("OLD", encoding="utf-8")
    replace_calls = 0
    real_replace = cli_mod.os.replace

    def _fail_replace_on_second(src: Any, dst: Any) -> None:
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls >= 2:
            raise OSError("PRIMARY_RENAME_ERROR")
        real_replace(src, dst)

    monkeypatch.setattr(cli_mod.os, "replace", _fail_replace_on_second)
    rc = main(
        [
            "diff",
            str(FIXTURES_DIFF / "renovation_baseline.json"),
            str(FIXTURES_DIFF / "renovation_target.json"),
            "--output",
            str(out_dir),
            "--format",
            "all",
            "--no-docs",
        ]
    )
    assert rc == 1
    err = capsys.readouterr().err
    assert "PRIMARY_RENAME_ERROR" in err
    assert not list(out_dir.glob("tmp*"))
