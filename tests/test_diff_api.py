"""TASK 007C tests: WorkspaceStore sidecar history/snapshots/clone and FastAPI diff_api router."""

from __future__ import annotations

import builtins
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scan2plan.api import create_app
from scan2plan.models import Apartment, UnderlayCoordinateSpace, UnderlayFormat, UnderlayReference
from scan2plan.workspace import MAX_PROJECT_SNAPSHOTS, WorkspaceConflictError, WorkspaceStore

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


def _open_session(client: TestClient, rel_path: str = "baseline.json") -> dict[str, Any]:
    resp = client.post("/api/sessions", json={"relative_path": rel_path}, headers=CLIENT_HEADERS)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_clone_state_lineage_approved_lock_and_open_session(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_base = _open_session(client, "baseline.json")
    sid = s_base["session_id"]

    # Initially no persisted change log.
    r_log0 = client.get(f"/api/sessions/{sid}/change-log")
    assert r_log0.status_code == 200
    assert r_log0.json()["persisted"] is False
    assert r_log0.json()["change_log"]["lineage"] is None

    # Clone into proposed state and auto-open session.
    r_clone = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={
            "target_relative_path": "variants/proposed_a.json",
            "target_state": "proposed",
            "new_name": "Wariant A",
            "note": "Koncepcja przebudowy",
            "open_session": True,
        },
        headers=CLIENT_HEADERS,
    )
    assert r_clone.status_code == 201, r_clone.text
    body = r_clone.json()
    assert body["project"]["state"] == "proposed"
    assert body["project"]["project_id"] == "DIFF-DEMO-001"
    assert body["change_log"]["lineage"]["parent_relative_path"] == "baseline.json"
    assert body["change_log"]["lineage"]["parent_state"] == "observed"
    assert body["change_log"]["entries"][0]["event_kind"] == "cloned_from"
    assert body["session"] is not None

    # APPROVED wall lock preserved in cloned file.
    cloned_apt = Apartment.model_validate_json((ws / "variants/proposed_a.json").read_text(encoding="utf-8"))
    load_wall = next(w for w in cloned_apt.walls if w.id == "wall_load_south_s")
    assert load_wall.status.value == "approved"

    # Duplicate target without overwrite returns 409; self-clone returns 409.
    r_dup = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={"target_relative_path": "variants/proposed_a.json", "target_state": "proposed"},
        headers=CLIENT_HEADERS,
    )
    assert r_dup.status_code == 409
    r_self = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={"target_relative_path": "baseline.json", "target_state": "proposed"},
        headers=CLIENT_HEADERS,
    )
    assert r_self.status_code == 409

    # Invalid model cannot be cloned (422).
    s_inv = _open_session(client, "invalid.json")
    r_inv = client.post(
        f"/api/sessions/{s_inv['session_id']}/clone-state",
        json={"target_relative_path": "bad_clone.json", "target_state": "proposed"},
        headers=CLIENT_HEADERS,
    )
    assert r_inv.status_code == 422
    assert r_inv.json()["error"]["code"] == "MODEL_INVALID"


def test_clone_state_v12_underlay_does_not_crash(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    base = Apartment.model_validate_json((ws / "baseline.json").read_text(encoding="utf-8"))
    v12 = base.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="ul_1",
                source_path="plan.dxf",
                source_format=UnderlayFormat.DXF,
                source_sha256="a" * 64,
                coordinate_space=UnderlayCoordinateSpace.DXF_UNITS,
                width_units=1000.0,
                height_units=800.0,
                dxf_unsupported_entity_counts={"SPLINE": 2},
            ),
        }
    )
    (ws / "v12.json").write_text(v12.model_dump_json(indent=2), encoding="utf-8")
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    sid = _open_session(client, "v12.json")["session_id"]

    resp = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={"target_relative_path": "v12_proposed.json", "target_state": "proposed"},
        headers=CLIENT_HEADERS,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["project"]["schema_version"] == "1.2"


def test_save_and_save_as_record_change_log_without_duplicate_ops(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_base = _open_session(client, "baseline.json")
    sid = s_base["session_id"]
    rev = s_base["summary"]["current_revision"]

    # Apply one rename operation.
    r_app = client.post(
        f"/api/sessions/{sid}/apply",
        json={"operation": {"operation": "update_room", "room_id": "room_salon", "name": "Salon Duży", "expected_revision": rev}},
        headers=CLIENT_HEADERS,
    )
    assert r_app.status_code == 200, r_app.text

    # Save 1 records update_room.
    r_s1 = client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS)
    assert r_s1.status_code == 200, r_s1.text
    # Save 2 with no new edits records zero duplicate operation_types.
    r_s2 = client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS)
    assert r_s2.status_code == 200, r_s2.text

    # Save-as creates history entry on destination file.
    r_sa = client.post(
        f"/api/sessions/{sid}/save-as",
        json={"relative_path": "copy_salon.json"},
        headers=CLIENT_HEADERS,
    )
    assert r_sa.status_code == 200, r_sa.text

    store = WorkspaceStore(ws)
    log_orig = store.read_change_log("baseline.json")
    assert log_orig is not None
    assert len(log_orig.entries) == 2
    assert log_orig.entries[0].event_kind == "saved"
    assert log_orig.entries[0].operation_types == ("update_room",)
    assert log_orig.entries[1].operation_types == ()

    log_copy = store.read_change_log("copy_salon.json")
    assert log_copy is not None
    assert log_copy.entries[-1].event_kind == "saved_as"


def test_snapshots_excluded_from_list_projects_tamper_detection_and_compare(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_base = _open_session(client, "baseline.json")
    sid = s_base["session_id"]

    # Create snapshot before edit.
    r_snap = client.post(
        f"/api/sessions/{sid}/snapshots",
        json={"label": "Przed zmianą", "note": "Bazowy pomiar", "snapshot_id": "snap_01"},
        headers=CLIENT_HEADERS,
    )
    assert r_snap.status_code == 201, r_snap.text
    snap = r_snap.json()["snapshot"]
    assert snap["snapshot_id"] == "snap_01"

    # Snapshots and history MUST NOT appear in /api/projects.
    proj_paths = [p["relative_path"] for p in client.get("/api/projects").json()["projects"]]
    assert not any(p.startswith(("snapshots/", "history/")) for p in proj_paths)

    # Apply room rename in memory, then compare session vs snapshot.
    rev = s_base["summary"]["current_revision"]
    r_app = client.post(
        f"/api/sessions/{sid}/apply",
        json={"operation": {"operation": "update_room", "room_id": "room_salon", "name": "Pokój Dzienny", "expected_revision": rev}},
        headers=CLIENT_HEADERS,
    )
    assert r_app.status_code == 200

    r_cmp = client.post(
        "/api/diff/compare",
        json={
            "baseline": {"kind": "snapshot", "session_id": sid, "snapshot_id": "snap_01"},
            "target": {"kind": "session", "session_id": sid},
            "include_scene": True,
            "view_mode": "combined",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_cmp.status_code == 200, r_cmp.text
    data = r_cmp.json()
    assert data["diff"]["summary"]["rooms_modified"] == 1
    assert data["scene"]["coordinate_system"] == "svg_y_down"
    assert str(ws) not in r_cmp.text

    # Tampering snapshot file on disk triggers integrity error (403).
    snap_file = ws / snap["relative_path"]
    tampered = snap_file.read_text(encoding="utf-8").replace("Salon", "FAŁSZ")
    snap_file.write_text(tampered, encoding="utf-8")
    r_tamp = client.post(
        "/api/diff/compare",
        json={
            "baseline": {"kind": "snapshot", "session_id": sid, "snapshot_id": "snap_01"},
            "target": {"kind": "session", "session_id": sid},
        },
        headers=CLIENT_HEADERS,
    )
    assert r_tamp.status_code == 403
    assert r_tamp.json()["error"]["code"] == "SNAPSHOT_INTEGRITY_ERROR"


def test_diff_compare_and_export_all_formats_plus_501_without_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    base_ref = {"kind": "file", "relative_path": "baseline.json"}
    tgt_ref = {"kind": "file", "relative_path": "target.json"}

    # Compare file vs file: id_and_geometry vs id_only.
    r_g = client.post(
        "/api/diff/compare",
        json={"baseline": base_ref, "target": tgt_ref, "options": {"mode": "id_and_geometry"}},
        headers=CLIENT_HEADERS,
    )
    assert r_g.status_code == 200, r_g.text
    assert r_g.json()["diff"]["summary"]["geometry_matched_count"] == 1

    # Invalid file blocked with 422 DIFF_BLOCKED.
    r_blk = client.post(
        "/api/diff/compare",
        json={"baseline": {"kind": "file", "relative_path": "invalid.json"}, "target": tgt_ref},
        headers=CLIENT_HEADERS,
    )
    assert r_blk.status_code == 422
    assert r_blk.json()["error"]["code"] == "DIFF_BLOCKED"

    # All export formats work with [docs] installed.
    for fmt, ctype_part in (
        ("json", "application/json"),
        ("svg", "image/svg+xml"),
        ("dxf", "application/dxf"),
        ("pdf", "application/pdf"),
        ("report_pdf", "application/pdf"),
        ("xlsx", "spreadsheetml"),
        ("docx", "wordprocessingml"),
        ("zip", "application/zip"),
    ):
        r_exp = client.post(
            "/api/diff/export",
            json={"baseline": base_ref, "target": tgt_ref, "format": fmt, "scale": 50 if fmt == "pdf" else None},
            headers=CLIENT_HEADERS,
        )
        assert r_exp.status_code == 200, f"{fmt}: {r_exp.status_code} {r_exp.text[:200]}"
        assert ctype_part in r_exp.headers["content-type"]
        assert r_exp.headers["cache-control"] == "no-store"
        if fmt == "zip":
            with zipfile.ZipFile(tmp_path / "chk.zip", "w"):
                pass
            (tmp_path / "chk.zip").write_bytes(r_exp.content)
            with zipfile.ZipFile(tmp_path / "chk.zip") as zf:
                assert "manifest.json" in zf.namelist()
                assert "02_zestawienia/raport_roznic.xlsx" in zf.namelist()

    # PDF scale overflow returns 422.
    r_ov = client.post(
        "/api/diff/export",
        json={"baseline": base_ref, "target": tgt_ref, "format": "pdf", "scale": 20, "paper": "A4"},
        headers=CLIENT_HEADERS,
    )
    assert r_ov.status_code == 422
    assert r_ov.json()["error"]["code"] == "PDF_SCALE_OVERFLOW"

    # Missing [docs] returns 501 for xlsx/docx/zip(include_docs=True), 200 for core zip.
    real_import = builtins.__import__

    def _block_docs(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("openpyxl", "docx") or name.startswith(("openpyxl.", "docx.")):
            raise ImportError(f"Simulated missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_docs)
    for fmt in ("xlsx", "docx"):
        r_501 = client.post(
            "/api/diff/export",
            json={"baseline": base_ref, "target": tgt_ref, "format": fmt},
            headers=CLIENT_HEADERS,
        )
        assert r_501.status_code == 501
        assert r_501.json()["error"]["code"] == "DOCS_DEPENDENCY_MISSING"

    r_zip_core = client.post(
        "/api/diff/export",
        json={"baseline": base_ref, "target": tgt_ref, "format": "zip", "include_docs": False},
        headers=CLIENT_HEADERS,
    )
    assert r_zip_core.status_code == 200


def test_security_csrf_symlink_escape_and_snapshot_limit(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    sid = _open_session(client, "baseline.json")["session_id"]

    # Missing X-Scan2Plan-Client with non-JSON Content-Type -> CSRF 415; foreign Origin -> 403.
    r_csrf = client.post(
        "/api/diff/compare",
        content=b"{}",
        headers={"Content-Type": "text/plain"},
    )
    assert r_csrf.status_code == 415
    r_origin = client.post(
        "/api/diff/compare",
        json={},
        headers={**CLIENT_HEADERS, "Origin": "https://evil.example"},
    )
    assert r_origin.status_code == 403

    # Path traversal rejected with 403.
    r_trav = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={"target_relative_path": "../escape.json", "target_state": "proposed"},
        headers=CLIENT_HEADERS,
    )
    assert r_trav.status_code == 403

    # Symlinked history/ dir blocks save cleanly BEFORE touching baseline.json.
    (ws / "history").symlink_to(outside)
    r_sym = client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS)
    assert r_sym.status_code == 403
    assert r_sym.json()["error"]["code"] == "SYMLINK_ESCAPE"
    (ws / "history").unlink()

    # Invalid snapshot_id with trailing newline rejected (422).
    r_nl = client.post(
        f"/api/sessions/{sid}/snapshots",
        json={"label": "Test", "snapshot_id": "bad\n"},
        headers=CLIENT_HEADERS,
    )
    assert r_nl.status_code == 422

    # Enforce MAX_PROJECT_SNAPSHOTS without leaving orphan files.
    store = WorkspaceStore(ws)
    _, apt, _ = store.read_apartment("baseline.json")
    for idx in range(MAX_PROJECT_SNAPSHOTS):
        store.create_snapshot(apt, "baseline.json", revision=idx, label=f"S{idx}", snapshot_id=f"s_{idx:03d}")
    with pytest.raises(WorkspaceConflictError):
        store.create_snapshot(
            apt,
            "baseline.json",
            revision=MAX_PROJECT_SNAPSHOTS,
            label="Overflow",
            snapshot_id="s_overflow",
        )
    assert not any(p.name == "s_overflow.json" for p in (ws / "snapshots").rglob("*.json"))


def test_audit_regressions_corrupt_history_regular_file_and_in_workspace_symlinks(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    store = WorkspaceStore(ws)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_base = _open_session(client, "baseline.json")
    sid = s_base["session_id"]
    rev = s_base["summary"]["current_revision"]
    orig_bytes = (ws / "baseline.json").read_bytes()

    # Apply one in-memory change so session is dirty.
    r_app = client.post(
        f"/api/sessions/{sid}/apply",
        json={"operation": {"operation": "update_room", "room_id": "room_salon", "name": "Salon X", "expected_revision": rev}},
        headers=CLIENT_HEADERS,
    )
    assert r_app.status_code == 200

    # 1. Corrupt history JSON blocks save AND save-as(overwrite=True) without mutating disk or session.
    hist_path = store.change_log_path("baseline.json")
    hist_path.parent.mkdir(parents=True, exist_ok=True)
    hist_path.write_text("{corrupt json", encoding="utf-8")
    r_save_corrupt = client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS)
    assert r_save_corrupt.status_code == 422
    assert r_save_corrupt.json()["error"]["code"] == "INVALID_CHANGE_LOG_JSON"
    assert (ws / "baseline.json").read_bytes() == orig_bytes
    assert client.get(f"/api/sessions/{sid}").json()["summary"]["is_dirty"] is True

    existing_dest = ws / "existing_dest.json"
    existing_dest.write_bytes(orig_bytes)
    dest_hist = store.change_log_path("existing_dest.json")
    dest_hist.write_text("{corrupt", encoding="utf-8")
    r_sa_corrupt = client.post(
        f"/api/sessions/{sid}/save-as",
        json={"relative_path": "existing_dest.json", "overwrite": True},
        headers=CLIENT_HEADERS,
    )
    assert r_sa_corrupt.status_code == 422
    assert r_sa_corrupt.json()["error"]["code"] == "INVALID_CHANGE_LOG_JSON"
    assert existing_dest.read_bytes() == orig_bytes
    assert client.get(f"/api/sessions/{sid}").json()["summary"]["is_dirty"] is True
    hist_path.unlink()
    dest_hist.unlink()

    # 2. Regular file named `history` blocks save cleanly without touching baseline.json.
    shutil.rmtree(ws / "history")
    (ws / "history").write_text("not a dir", encoding="utf-8")
    r_reg = client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS)
    assert r_reg.status_code == 403
    assert r_reg.json()["error"]["code"] == "INVALID_FILE_TYPE"
    assert (ws / "baseline.json").read_bytes() == orig_bytes
    (ws / "history").unlink()

    # 3. In-workspace symlinks history/, snapshots/, and snapshots/<key>/ are all rejected with 403 SYMLINK_ESCAPE.
    real_hist = ws / "real_hist"
    real_hist.mkdir()
    (ws / "history").symlink_to(real_hist)
    r_sym_h = client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS)
    assert r_sym_h.status_code == 403
    assert r_sym_h.json()["error"]["code"] == "SYMLINK_ESCAPE"
    (ws / "history").unlink()

    listed_snaps = ws / "listed_snaps"
    listed_snaps.mkdir()
    (ws / "snapshots").symlink_to(listed_snaps)
    r_sym_s = client.post(
        f"/api/sessions/{sid}/snapshots",
        json={"label": "Sym", "snapshot_id": "sym_1"},
        headers=CLIENT_HEADERS,
    )
    assert r_sym_s.status_code == 403
    assert r_sym_s.json()["error"]["code"] == "SYMLINK_ESCAPE"
    (ws / "snapshots").unlink()

    from scan2plan.change_history import snapshot_dir_name_for_path

    skey = snapshot_dir_name_for_path("baseline.json")
    alt_snaps = ws / "alt_snaps"
    alt_snaps.mkdir()
    (ws / "snapshots").mkdir()
    (ws / "snapshots" / skey).symlink_to(alt_snaps)
    r_sym_k = client.post(
        f"/api/sessions/{sid}/snapshots",
        json={"label": "SymKey", "snapshot_id": "sym_2"},
        headers=CLIENT_HEADERS,
    )
    assert r_sym_k.status_code == 403
    assert r_sym_k.json()["error"]["code"] == "SYMLINK_ESCAPE"


def test_audit_regressions_project_id_mismatch_bool_rejection_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scan2plan.workspace as workspace_mod

    ws = _setup_workspace(tmp_path)
    store = WorkspaceStore(ws)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    s_base = _open_session(client, "baseline.json")
    sid = s_base["session_id"]

    # Create valid snapshot, then tamper change-log project_id and snapshot JSON project_id -> 409 PROJECT_ID_MISMATCH.
    r_snap = client.post(
        f"/api/sessions/{sid}/snapshots",
        json={"label": "Oryg", "snapshot_id": "snap_pid"},
        headers=CLIENT_HEADERS,
    )
    assert r_snap.status_code == 201
    snap_rel = r_snap.json()["snapshot"]["relative_path"]
    snap_file = ws / snap_rel
    snap_orig = snap_file.read_text(encoding="utf-8")
    snap_file.write_text(snap_orig.replace("DIFF-DEMO-001", "OTHER-PID-999"), encoding="utf-8")
    r_pid_json = client.post(
        "/api/diff/compare",
        json={
            "baseline": {"kind": "snapshot", "session_id": sid, "snapshot_id": "snap_pid"},
            "target": {"kind": "session", "session_id": sid},
        },
        headers=CLIENT_HEADERS,
    )
    assert r_pid_json.status_code == 409
    assert r_pid_json.json()["error"]["code"] == "PROJECT_ID_MISMATCH"
    snap_file.write_text(snap_orig, encoding="utf-8")

    hist_path = store.change_log_path("baseline.json")
    hist_orig = hist_path.read_text(encoding="utf-8")
    hist_path.write_text(hist_orig.replace("DIFF-DEMO-001", "OTHER-PID-999"), encoding="utf-8")
    r_pid_log = client.post(
        "/api/diff/compare",
        json={
            "baseline": {"kind": "snapshot", "session_id": sid, "snapshot_id": "snap_pid"},
            "target": {"kind": "session", "session_id": sid},
        },
        headers=CLIENT_HEADERS,
    )
    assert r_pid_log.status_code == 409
    assert r_pid_log.json()["error"]["code"] == "PROJECT_ID_MISMATCH"

    # record_change_event rejects PROJECT_ID_MISMATCH instead of overwriting log.project_id.
    _, apt, _ = store.read_apartment("baseline.json")
    with pytest.raises(WorkspaceConflictError) as exc_info:
        store.record_change_event(
            apt, "baseline.json", event_kind="saved", revision=1, summary_pl="Niezgodne ID"
        )
    assert exc_info.value.code == "PROJECT_ID_MISMATCH"
    hist_path.write_text(hist_orig, encoding="utf-8")

    # Bool rejection in DiffOptions float field and DiffExportRequest.scale.
    r_bool_tol = client.post(
        "/api/diff/compare",
        json={
            "baseline": {"kind": "file", "relative_path": "baseline.json"},
            "target": {"kind": "file", "relative_path": "target.json"},
            "options": {"tolerance_m": True},
        },
        headers=CLIENT_HEADERS,
    )
    assert r_bool_tol.status_code == 422

    r_bool_scale = client.post(
        "/api/diff/export",
        json={
            "baseline": {"kind": "file", "relative_path": "baseline.json"},
            "target": {"kind": "file", "relative_path": "target.json"},
            "format": "pdf",
            "scale": True,
        },
        headers=CLIENT_HEADERS,
    )
    assert r_bool_scale.status_code == 422

    # Empty snapshot_id rejected (422) instead of silently generating a UUID.
    r_empty_sid = client.post(
        f"/api/sessions/{sid}/snapshots",
        json={"label": "Empty ID", "snapshot_id": ""},
        headers=CLIENT_HEADERS,
    )
    assert r_empty_sid.status_code == 422

    # write_change_log rejects payloads exceeding MAX_CHANGE_LOG_JSON_BYTES.
    log = store.read_change_log("baseline.json")
    assert log is not None
    monkeypatch.setattr(workspace_mod, "MAX_CHANGE_LOG_JSON_BYTES", 128)
    from scan2plan.workspace import WorkspaceSecurityError

    with pytest.raises(WorkspaceSecurityError) as exc_size:
        store.write_change_log(log)
    assert exc_size.value.code == "FILE_TOO_LARGE"


def test_audit_regressions_clone_capacity_overwrite_reserved_undo_long_id_and_zip_501(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    # max_sessions=1 so dirty session blocks clone-state(open_session=True) BEFORE creating orphan file.
    client = TestClient(create_app(ws, max_sessions=1), base_url="http://127.0.0.1:8000")
    s_base = _open_session(client, "baseline.json")
    sid = s_base["session_id"]
    rev = s_base["summary"]["current_revision"]

    r_app = client.post(
        f"/api/sessions/{sid}/apply",
        json={"operation": {"operation": "update_room", "room_id": "room_salon", "name": "Salon A", "expected_revision": rev}},
        headers=CLIENT_HEADERS,
    )
    assert r_app.status_code == 200

    # clone-state at max_sessions with open_session=True returns 409 and leaves zero orphan files.
    r_cap = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={"target_relative_path": "orphan_nope.json", "target_state": "proposed", "open_session": True},
        headers=CLIENT_HEADERS,
    )
    assert r_cap.status_code == 409
    assert r_cap.json()["error"]["code"] == "MAX_SESSIONS_REACHED"
    assert not (ws / "orphan_nope.json").exists()

    # clone-state(overwrite=True) with invalid note preserves existing target file byte-for-byte.
    keep_target = ws / "keep_target.json"
    keep_target.write_text('{"keep": true}\n', encoding="utf-8")
    r_bad_note = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={
            "target_relative_path": "keep_target.json",
            "target_state": "proposed",
            "note": "bad\x00note",
            "overwrite": True,
        },
        headers=CLIENT_HEADERS,
    )
    assert r_bad_note.status_code == 422
    assert keep_target.read_text(encoding="utf-8") == '{"keep": true}\n'

    # clone-state into reserved top-level dir returns 403 RESERVED_DIRECTORY.
    r_res = client.post(
        f"/api/sessions/{sid}/clone-state",
        json={"target_relative_path": "history/evil.json", "target_state": "proposed"},
        headers=CLIENT_HEADERS,
    )
    assert r_res.status_code == 403
    assert r_res.json()["error"]["code"] == "RESERVED_DIRECTORY"
    assert not (ws / "history" / "evil.json").exists()

    # save -> undo -> save logs undo/redo state note.
    assert client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS).status_code == 200
    assert client.post(f"/api/sessions/{sid}/undo", json={}, headers=CLIENT_HEADERS).status_code == 200
    assert client.post(f"/api/sessions/{sid}/save", json={}, headers=CLIENT_HEADERS).status_code == 200
    log = WorkspaceStore(ws).read_change_log("baseline.json")
    assert log is not None
    assert "cofnięciu/ponowieniu" in log.entries[-1].summary_pl

    # 250-char project_id exports SVG cleanly with capped Content-Disposition filename stem.
    base = Apartment.model_validate_json((ws / "baseline.json").read_text(encoding="utf-8"))
    long_id = "P" * 250
    long_apt = base.model_copy(update={"project_id": long_id})
    (ws / "long_id.json").write_text(long_apt.model_dump_json(indent=2), encoding="utf-8")
    r_long_svg = client.post(
        "/api/diff/export",
        json={
            "baseline": {"kind": "file", "relative_path": "long_id.json"},
            "target": {"kind": "file", "relative_path": "long_id.json"},
            "format": "svg",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_long_svg.status_code == 200, r_long_svg.text
    disp = r_long_svg.headers["content-disposition"]
    assert "P" * 80 in disp and "P" * 81 not in disp

    # format="zip" with include_docs=True returns 501 DOCS_DEPENDENCY_MISSING when [docs] is missing.
    real_import = builtins.__import__

    def _block_docs(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("openpyxl", "docx") or name.startswith(("openpyxl.", "docx.")):
            raise ImportError(f"Simulated missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_docs)
    r_zip_501 = client.post(
        "/api/diff/export",
        json={
            "baseline": {"kind": "file", "relative_path": "baseline.json"},
            "target": {"kind": "file", "relative_path": "target.json"},
            "format": "zip",
            "include_docs": True,
        },
        headers=CLIENT_HEADERS,
    )
    assert r_zip_501.status_code == 501
    assert r_zip_501.json()["error"]["code"] == "DOCS_DEPENDENCY_MISSING"
