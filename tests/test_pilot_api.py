"""API & workspace storage tests for v1.0 Business Pilot (TASK 010C)."""

from __future__ import annotations

import builtins
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scan2plan.api import create_app
from scan2plan.property_db import PropertyCatalogDB
from scan2plan.workspace import WorkspaceSecurityError, WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
CLIENT_HEADERS = {"X-Scan2Plan-Client": "local-editor"}


def _seed_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", ws / "ref.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", ws / "pilot.json")
    return ws


def test_pilot_api_crud_evaluate_export_and_exclusions(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    app = create_app(ws)
    client = TestClient(app, base_url="http://127.0.0.1:8000")

    # Create pilot case linked to workspace JSON files.
    payload = {
        "case_id": "mieszkanie_01",
        "title": "Testowy lokal pilotażowy",
        "project_relative_path": "pilot.json",
        "reference_relative_path": "ref.json",
        "equipment": ["laser_rangefinder", "android_camera"],
        "capture_method": "triangulation",
        "control_samples": [
            {"sample_id": "s1", "label": "Ściana A", "reference_m": 4.0, "measured_m": 4.012}
        ],
        "time_entries": [
            {
                "entry_id": "t1",
                "phase": "field_measurement",
                "actor_role": "operator",
                "actual_minutes": 25.0,
                "baseline_minutes": 50.0,
                "baseline_source": "Taśma + ręcznie",
            }
        ],
    }
    r_create = client.post("/api/pilots", json=payload, headers=CLIENT_HEADERS)
    assert r_create.status_code == 201
    created = r_create.json()
    assert created["case"]["case_id"] == "mieszkanie_01"
    assert created["model_accuracy"]["area_mae_m2"] == pytest.approx(0.0, abs=1e-9)
    assert created["time_summary"]["total_saved_pct"] == pytest.approx(50.0, abs=1e-9)

    # Duplicate create returns 409.
    r_dup = client.post("/api/pilots", json=payload, headers=CLIENT_HEADERS)
    assert r_dup.status_code == 409

    # pilots/ MUST be excluded from /api/projects and SQLite catalog index.
    r_projects = client.get("/api/projects", headers=CLIENT_HEADERS)
    assert r_projects.status_code == 200
    assert all("pilots/" not in p["relative_path"] for p in r_projects.json()["projects"])
    store = WorkspaceStore(ws)
    db = PropertyCatalogDB(store.root)
    db.reindex_workspace(store)
    assert all("pilots/" not in f.relative_path for f in db.list_inventory_files())

    # Update & evaluate explicitly.
    payload["notes"] = "Zaktualizowano w pilocie."
    r_upd = client.put("/api/pilots/mieszkanie_01", json=payload, headers=CLIENT_HEADERS)
    assert r_upd.status_code == 200
    assert r_upd.json()["case"]["notes"] == "Zaktualizowano w pilocie."

    r_mismatch = client.put(
        "/api/pilots/mieszkanie_01",
        json={**payload, "case_id": "other_id"},
        headers=CLIENT_HEADERS,
    )
    assert r_mismatch.status_code == 422

    r_eval = client.post("/api/pilots/mieszkanie_01/evaluate", json={}, headers=CLIENT_HEADERS)
    assert r_eval.status_code == 200
    assert r_eval.json()["model_accuracy"]["matched_room_count"] == 1

    # Export JSON, CSV, PDF (and XLSX if installed).
    for fmt, ctype in (
        ("json", "application/json"),
        ("csv", "text/csv"),
        ("pdf", "application/pdf"),
    ):
        r_exp = client.post("/api/pilots/export", json={"format": fmt}, headers=CLIENT_HEADERS)
        assert r_exp.status_code == 200
        assert ctype in r_exp.headers["content-type"]
        assert "attachment;" in r_exp.headers["content-disposition"]
        assert len(r_exp.content) > 50

    r_del = client.delete("/api/pilots/mieszkanie_01", headers=CLIENT_HEADERS)
    assert r_del.status_code == 204
    # Apartment files remain untouched.
    assert (ws / "pilot.json").is_file()
    assert (ws / "ref.json").is_file()


def test_pilot_api_xlsx_501_without_openpyxl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _seed_workspace(tmp_path)
    app = create_app(ws)
    client = TestClient(app, base_url="http://127.0.0.1:8000")

    real_import = builtins.__import__

    def _block_openpyxl(name: str, *args, **kwargs):
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("blocked")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_openpyxl)
    r = client.post("/api/pilots/export", json={"format": "xlsx"}, headers=CLIENT_HEADERS)
    assert r.status_code == 501
    assert r.json()["error"]["code"] == "DOCS_DEPENDENCY_MISSING"


def test_pilot_workspace_symlink_and_traversal_defense(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    store = WorkspaceStore(ws)
    with pytest.raises(WorkspaceSecurityError):
        store.pilot_case_path("../outside")
    with pytest.raises(WorkspaceSecurityError):
        store.pilot_case_path("bad/slash")

    pilots_dir = ws / "pilots"
    pilots_dir.mkdir()
    outside = tmp_path / "secret.json"
    outside.write_text("{}", encoding="utf-8")
    (pilots_dir / "sym.json").symlink_to(outside)
    with pytest.raises(WorkspaceSecurityError):
        store.read_pilot_case("sym")
    with pytest.raises(WorkspaceSecurityError):
        store.list_pilot_cases()

    # Windows reserved stem rejected; uppercase .JSON does not crash list_pilot_cases().
    with pytest.raises(WorkspaceSecurityError):
        store.pilot_case_path("CON")
    (pilots_dir / "sym.json").unlink()
    (pilots_dir / "IGNORED.JSON").write_text("{}", encoding="utf-8")
    assert store.list_pilot_cases() == []
