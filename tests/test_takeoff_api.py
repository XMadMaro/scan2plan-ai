"""TASK 009C tests: WorkspaceStore `takeoffs/` sidecars, property_db reservation, and `takeoff_api` router."""

from __future__ import annotations

import builtins
import io
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scan2plan.api import create_app
from scan2plan.models import Apartment, VerificationStatus
from scan2plan.property_db import PropertyCatalogDB
from scan2plan.property_models import (
    BuildingCreate,
    CatalogBackupPayload,
    CatalogInventoryLink,
    PropertySecurityError,
    UnitCreate,
)
from scan2plan.takeoff_models import PRESET_TYPICAL_WASTE, TakeoffProfile, TakeoffReport
from scan2plan.takeoff_xlsx_export import (
    REQUIRED_TAKEOFF_XLSX_SHEETS,
    TakeoffExportVerificationError,
    verify_takeoff_csv,
    verify_takeoff_xlsx,
)
from scan2plan.workspace import (
    TakeoffProfileSidecar,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceSecurityError,
    WorkspaceStore,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
FIXTURES_DIFF = Path(__file__).resolve().parent / "fixtures" / "diff"
CLIENT_HEADERS = {"X-Scan2Plan-Client": "local-editor"}


def _setup_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(FIXTURES_DIFF / "renovation_baseline.json", ws / "baseline.json")
    shutil.copy(FIXTURES_DIFF / "renovation_target.json", ws / "target.json")
    shutil.copy(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    return ws


def _open_session(client: TestClient, rel_path: str = "target.json") -> dict[str, Any]:
    resp = client.post("/api/sessions", json={"relative_path": rel_path}, headers=CLIENT_HEADERS)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_workspace_takeoff_sidecar_isolation_symlink_and_mismatch(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    store = WorkspaceStore(ws)

    apt = Apartment.model_validate_json((ws / "target.json").read_text(encoding="utf-8"))
    prof = TakeoffProfile(profile_name="Łazienka", waste_rates=PRESET_TYPICAL_WASTE)
    saved_path, sidecar = store.write_takeoff_profile("target.json", apt.project_id, prof)
    assert saved_path.parent == ws / "takeoffs"
    assert sidecar.linked_relative_path == "target.json"

    # Sidecar directory must stay hidden from project listing and blocked from project writes.
    listed = {p.relative_path for p in store.list_projects()}
    assert "baseline.json" in listed and "target.json" in listed
    assert not any(p.startswith("takeoffs/") for p in listed)
    with pytest.raises(WorkspaceSecurityError) as exc_res:
        store.write_apartment_atomic("takeoffs/evil.json", apt)
    assert exc_res.value.code == "RESERVED_DIRECTORY"

    # Property catalog backup import must reject inventory links into `takeoffs/`.
    db = PropertyCatalogDB(ws)
    bld = db.create_building(BuildingCreate(name="Kamienica 1"))
    unit = db.create_unit(UnitCreate(building_id=bld.building_id, label="Lokal 1"))
    backup = CatalogBackupPayload(
        exported_at_utc="2026-12-28T04:00:00+00:00",
        buildings=(bld,),
        units=(unit,),
        inventory_links=(CatalogInventoryLink(relative_path="takeoffs/evil.json", unit_id=unit.unit_id),),
    )
    with pytest.raises(PropertySecurityError) as exc_sec:
        db.import_backup(backup, overwrite_existing=True)
    assert exc_sec.value.code == "RESERVED_DIRECTORY"

    # Read back verifies project_id and linked_relative_path.
    loaded = store.read_takeoff_profile("target.json", expected_project_id=apt.project_id)
    assert loaded is not None and loaded.profile == prof
    with pytest.raises(WorkspaceConflictError) as exc_pid:
        store.read_takeoff_profile("target.json", expected_project_id="OTHER-ID")
    assert exc_pid.value.code == "PROJECT_ID_MISMATCH"

    wrong_path_sidecar = TakeoffProfileSidecar(
        schema_version="1.0",
        project_id=apt.project_id,
        linked_relative_path="baseline.json",
        profile=prof,
        updated_at_utc="2026-12-28T04:00:00+00:00",
    )
    saved_path.write_text(wrong_path_sidecar.model_dump_json(indent=2), encoding="utf-8")
    with pytest.raises(WorkspaceError) as exc_path:
        store.read_takeoff_profile("target.json", expected_project_id=apt.project_id)
    assert exc_path.value.code == "INVALID_TAKEOFF_PROFILE_JSON"

    # Symlink defense: symlinked sidecar file or symlinked `takeoffs/` dir rejected.
    saved_path.unlink()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    saved_path.symlink_to(outside)
    with pytest.raises(WorkspaceSecurityError):
        store.read_takeoff_profile("target.json")
    with pytest.raises(WorkspaceSecurityError):
        store.write_takeoff_profile("target.json", apt.project_id, prof)

    shutil.rmtree(ws / "takeoffs")
    ext_dir = tmp_path / "ext_takeoffs"
    ext_dir.mkdir()
    (ws / "takeoffs").symlink_to(ext_dir)
    with pytest.raises(WorkspaceSecurityError):
        store.takeoff_profile_path("target.json")

    # In-workspace symlink for `takeoffs/` and regular file named `takeoffs` rejected too.
    internal_dir = ws / "other_takeoffs"
    internal_dir.mkdir()
    (ws / "takeoffs").unlink()
    (ws / "takeoffs").symlink_to(internal_dir)
    with pytest.raises(WorkspaceSecurityError):
        store.takeoff_profile_path("target.json")
    (ws / "takeoffs").unlink()
    (ws / "takeoffs").write_text("not a dir", encoding="utf-8")
    with pytest.raises(WorkspaceSecurityError):
        store.takeoff_profile_path("target.json")


def test_takeoff_api_profile_calculate_and_security(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_tgt = _open_session(client, "target.json")
    sid = s_tgt["session_id"]

    # Default profile is pure geometry (0% waste), not persisted.
    r_get0 = client.get(f"/api/sessions/{sid}/takeoff-profile")
    assert r_get0.status_code == 200
    d0 = r_get0.json()
    assert d0["persisted"] is False
    assert d0["profile"]["waste_rates"]["tiles_pct"] == 0.0
    assert d0["preset_typical_waste"]["tiles_pct"] == 10.0

    # CSRF protection enforced on PUT.
    r_csrf = client.put(
        f"/api/sessions/{sid}/takeoff-profile",
        content=b"{}",
        headers={"Content-Type": "text/plain"},
    )
    assert r_csrf.status_code == 415

    # Reject bool in numeric waste field.
    r_bool = client.put(
        f"/api/sessions/{sid}/takeoff-profile",
        json={"profile": {"waste_rates": {"tiles_pct": True}}},
        headers=CLIENT_HEADERS,
    )
    assert r_bool.status_code == 422

    # Persist profile with preset waste + KNR threshold.
    r_put = client.put(
        f"/api/sessions/{sid}/takeoff-profile",
        json={
            "profile": {
                "profile_name": "Standard + zapasy",
                "waste_rates": PRESET_TYPICAL_WASTE.model_dump(),
                "opening_deduction_mode": "knr_threshold",
                "deduction_threshold_m2": 1.0,
            }
        },
        headers=CLIENT_HEADERS,
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["persisted"] is True

    # Reload confirms persistence.
    r_get1 = client.get(f"/api/sessions/{sid}/takeoff-profile")
    assert r_get1.json()["persisted"] is True
    assert r_get1.json()["profile"]["profile_name"] == "Standard + zapasy"
    assert r_get1.json()["profile"]["waste_rates"]["flooring_pct"] == 7.0

    # Calculate using persisted profile + baseline file -> includes demolition/new items.
    r_calc = client.post(
        f"/api/sessions/{sid}/takeoff/calculate",
        json={"baseline": {"kind": "file", "relative_path": "baseline.json"}},
        headers=CLIENT_HEADERS,
    )
    assert r_calc.status_code == 200, r_calc.text
    rep = TakeoffReport.model_validate(r_calc.json())
    assert rep.has_diff is True
    assert rep.profile.waste_rates == PRESET_TYPICAL_WASTE
    assert len(rep.demolition_and_new) > 0

    # Path traversal in baseline rejected (403).
    r_trav = client.post(
        f"/api/sessions/{sid}/takeoff/calculate",
        json={"baseline": {"kind": "file", "relative_path": "../secret.json"}},
        headers=CLIENT_HEADERS,
    )
    assert r_trav.status_code == 403

    # Inline profile override + diff_options do not mutate persisted sidecar.
    r_inline = client.post(
        f"/api/sessions/{sid}/takeoff/calculate",
        json={
            "profile": {"profile_name": "Jednorazowy", "waste_rates": {"tiles_pct": 0.0}},
            "baseline": {"kind": "file", "relative_path": "baseline.json"},
            "diff_options": {"mode": "id_only", "tolerance_m": 0.05},
        },
        headers=CLIENT_HEADERS,
    )
    assert r_inline.status_code == 200, r_inline.text
    assert r_inline.json()["profile"]["profile_name"] == "Jednorazowy"
    assert client.get(f"/api/sessions/{sid}/takeoff-profile").json()["profile"]["profile_name"] == "Standard + zapasy"

    # Reject non-finite float in diff_options and missing CSRF on calculate/export.
    r_nan = client.post(
        f"/api/sessions/{sid}/takeoff/calculate",
        content=b'{"diff_options":{"tolerance_m":NaN}}',
        headers={"Content-Type": "application/json", **CLIENT_HEADERS},
    )
    assert r_nan.status_code == 422
    r_csrf_calc = client.post(
        f"/api/sessions/{sid}/takeoff/calculate",
        content=b"{}",
        headers={"Content-Type": "text/plain"},
    )
    assert r_csrf_calc.status_code == 415

    # REJECTED element in target OR baseline hard-blocks takeoff calculation (422 EXPORT_BLOCKED).
    base_apt = Apartment.model_validate_json((ws / "target.json").read_text(encoding="utf-8"))
    rej_walls = (base_apt.walls[0].model_copy(update={"status": VerificationStatus.REJECTED}), *base_apt.walls[1:])
    (ws / "rejected.json").write_text(base_apt.model_copy(update={"walls": rej_walls}).model_dump_json(indent=2), encoding="utf-8")
    r_rej_base = client.post(
        f"/api/sessions/{sid}/takeoff/calculate",
        json={"baseline": {"kind": "file", "relative_path": "rejected.json"}},
        headers=CLIENT_HEADERS,
    )
    assert r_rej_base.status_code == 422
    assert r_rej_base.json()["error"]["code"] == "EXPORT_BLOCKED"
    s_rej = _open_session(client, "rejected.json")
    r_rej = client.post(
        f"/api/sessions/{s_rej['session_id']}/takeoff/calculate",
        json={},
        headers=CLIENT_HEADERS,
    )
    assert r_rej.status_code == 422
    assert r_rej.json()["error"]["code"] == "EXPORT_BLOCKED"


def test_takeoff_api_export_formats_headers_and_optional_openpyxl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_tgt = _open_session(client, "target.json")
    sid = s_tgt["session_id"]

    # JSON export.
    r_json = client.post(
        f"/api/sessions/{sid}/takeoff/export",
        json={"format": "json", "baseline": {"kind": "file", "relative_path": "baseline.json"}},
        headers=CLIENT_HEADERS,
    )
    assert r_json.status_code == 200, r_json.text
    assert r_json.headers["x-content-type-options"] == "nosniff"
    assert r_json.headers["cache-control"] == "no-store"
    assert "filename*=UTF-8''" in r_json.headers["content-disposition"]
    rep = TakeoffReport.model_validate_json(r_json.content)
    assert rep.has_diff is True

    # CSV export (UTF-8 BOM, `;`, verified against report).
    r_csv = client.post(
        f"/api/sessions/{sid}/takeoff/export",
        json={"format": "csv", "baseline": {"kind": "file", "relative_path": "baseline.json"}},
        headers=CLIENT_HEADERS,
    )
    assert r_csv.status_code == 200, r_csv.text
    csv_file = tmp_path / "out.csv"
    csv_file.write_bytes(r_csv.content)
    assert verify_takeoff_csv(csv_file, rep).is_valid

    # XLSX export (5 sheets verified).
    r_xlsx = client.post(
        f"/api/sessions/{sid}/takeoff/export",
        json={"format": "xlsx", "baseline": {"kind": "file", "relative_path": "baseline.json"}},
        headers=CLIENT_HEADERS,
    )
    assert r_xlsx.status_code == 200, r_xlsx.text
    xlsx_file = tmp_path / "out.xlsx"
    xlsx_file.write_bytes(r_xlsx.content)
    v_xlsx = verify_takeoff_xlsx(xlsx_file, rep)
    assert v_xlsx.is_valid
    assert v_xlsx.sheet_names == REQUIRED_TAKEOFF_XLSX_SHEETS
    assert io.BytesIO(r_xlsx.content).getvalue()[:2] == b"PK"

    # Simulate missing openpyxl -> HTTP 501 DOCS_DEPENDENCY_MISSING for xlsx; csv/json still work.
    real_import = builtins.__import__

    def _block_openpyxl(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("No module named 'openpyxl'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_openpyxl)
    r_501 = client.post(
        f"/api/sessions/{sid}/takeoff/export",
        json={"format": "xlsx"},
        headers=CLIENT_HEADERS,
    )
    assert r_501.status_code == 501
    assert r_501.json()["error"]["code"] == "DOCS_DEPENDENCY_MISSING"

    r_csv_ok = client.post(
        f"/api/sessions/{sid}/takeoff/export",
        json={"format": "csv"},
        headers=CLIENT_HEADERS,
    )
    assert r_csv_ok.status_code == 200

    # Verification failure maps to HTTP 500 and masks host paths in both message and details.
    monkeypatch.setattr(
        "scan2plan.takeoff_api.export_takeoff_csv",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            TakeoffExportVerificationError(
                "Błąd testowy",
                (f"OSError w {ws}/tajny.csv", "/tmp/scan2plan_takeoff_api_xyz/plik.csv"),
            )
        ),
    )
    r_500 = client.post(
        f"/api/sessions/{sid}/takeoff/export",
        json={"format": "csv"},
        headers=CLIENT_HEADERS,
    )
    assert r_500.status_code == 500
    err_body = r_500.json()["error"]
    assert err_body["code"] == "TAKEOFF_EXPORT_VERIFICATION_FAILED"
    assert str(ws) not in err_body["message"]
    assert all(str(ws) not in d and "/tmp/scan2plan_takeoff_api_xyz" not in d for d in err_body["details"])
