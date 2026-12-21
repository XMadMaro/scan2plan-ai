"""End-to-end API and security tests for TASK 004B – Local FastAPI Backend."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from scan2plan.api import create_app
from scan2plan.dxf_export import verify_dxf
from scan2plan.models import Apartment
from scan2plan.pdf_export import verify_pdf
from scan2plan.svg_export import verify_svg

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"
BASE_URL = "http://127.0.0.1:8000"
JSON_HEADERS = {"Content-Type": "application/json", "X-Scan2Plan-Client": "local-editor"}


def _build_test_workspace(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy2(EXAMPLES_DIR / "apartment_multi_room.json", ws / "multi.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", ws / "rect.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    (outside / "secret.json").write_text(
        (EXAMPLES_DIR / "apartment_rectangle.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    # Copy synthetic v0.3 archival underlay demo inside workspace
    arch_json = OUTPUT_DIR / "underlay_demo" / "apartment_archival_demo.json"
    arch_png = EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.png"
    if arch_json.is_file() and arch_png.is_file():
        udir = ws / "underlay_case"
        udir.mkdir()
        shutil.copy2(arch_png, udir / "archival_kamienica_demo.png")
        apt_arch = Apartment.model_validate_json(arch_json.read_text(encoding="utf-8"))
        assert apt_arch.underlay is not None
        fixed_und = apt_arch.underlay.model_copy(
            update={"source_path": "archival_kamienica_demo.png", "render_image_path": None}
        )
        (udir / "archival.json").write_text(
            apt_arch.model_copy(update={"underlay": fixed_und}).model_dump_json(indent=2),
            encoding="utf-8",
        )
    return ws, outside


def test_api_full_session_lifecycle_preview_apply_undo_redo_save_and_export(tmp_path: Path) -> None:
    ws, _ = _build_test_workspace(tmp_path)
    app = create_app(ws, port=8000)
    client = TestClient(app, base_url=BASE_URL)

    # Health
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["mode"] == "local_offline"

    # List projects
    r_list = client.get("/api/projects")
    assert r_list.status_code == 200
    paths = {p["relative_path"] for p in r_list.json()["projects"]}
    assert {"multi.json", "rect.json", "invalid.json"}.issubset(paths)

    # Open session
    r_open = client.post("/api/sessions", json={"relative_path": "multi.json"}, headers=JSON_HEADERS)
    assert r_open.status_code == 201
    sess = r_open.json()
    sid = sess["session_id"]
    assert sess["summary"]["current_revision"] == 0
    assert sess["summary"]["is_dirty"] is False

    # Scene, metrics, validation endpoints
    assert client.get(f"/api/sessions/{sid}/scene").status_code == 200
    r_metrics = client.get(f"/api/sessions/{sid}/metrics")
    assert r_metrics.status_code == 200
    assert r_metrics.json()["room_count"] == 2
    assert client.get(f"/api/sessions/{sid}/validation").json()["is_valid"] is True

    # Preview translate_wall_rigid (dry run: revision stays 0)
    op = {
        "operation": "translate_wall_rigid",
        "wall_id": "wall_shared_001",
        "dx_m": 0.25,
        "dy_m": 0.0,
        "expected_revision": 0,
    }
    r_prev = client.post(f"/api/sessions/{sid}/preview", json=op, headers=JSON_HEADERS)
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["can_apply"] is True
    preview_id = prev["preview_id"]
    assert client.get(f"/api/sessions/{sid}").json()["summary"]["current_revision"] == 0

    # Apply via preview_id
    r_apply = client.post(
        f"/api/sessions/{sid}/apply",
        json={"preview_id": preview_id},
        headers=JSON_HEADERS,
    )
    assert r_apply.status_code == 200
    assert r_apply.json()["result"]["new_revision"] == 1
    assert r_apply.json()["summary"]["is_dirty"] is True

    # Stale preview_id rejected with 409
    r_stale = client.post(
        f"/api/sessions/{sid}/apply",
        json={"preview_id": preview_id},
        headers=JSON_HEADERS,
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "STALE_REVISION"

    # Undo & Redo (monotonic revisions: 2 -> 3)
    r_undo = client.post(f"/api/sessions/{sid}/undo", headers=JSON_HEADERS)
    assert r_undo.status_code == 200
    assert r_undo.json()["transition"]["new_revision"] == 2
    assert r_undo.json()["summary"]["is_dirty"] is False

    r_redo = client.post(f"/api/sessions/{sid}/redo", headers=JSON_HEADERS)
    assert r_redo.status_code == 200
    assert r_redo.json()["transition"]["new_revision"] == 3
    assert r_redo.json()["summary"]["is_dirty"] is True

    # Save-as refuses overwriting existing file without overwrite=True
    r_save_exists = client.post(
        f"/api/sessions/{sid}/save-as",
        json={"relative_path": "rect.json", "overwrite": False},
        headers=JSON_HEADERS,
    )
    assert r_save_exists.status_code == 409
    assert r_save_exists.json()["error"]["code"] == "FILE_ALREADY_EXISTS"

    # Save-as to new file succeeds atomically
    r_save_as = client.post(
        f"/api/sessions/{sid}/save-as",
        json={"relative_path": "edited/multi_v2.json", "overwrite": False},
        headers=JSON_HEADERS,
    )
    assert r_save_as.status_code == 200
    assert r_save_as.json()["is_dirty"] is False
    assert (ws / "edited" / "multi_v2.json").is_file()

    # External file modification conflict detection on Save
    (ws / "edited" / "multi_v2.json").write_text(
        (ws / "edited" / "multi_v2.json").read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    assert client.get(f"/api/sessions/{sid}").json()["external_change_detected"] is True
    r_save_conflict = client.post(
        f"/api/sessions/{sid}/save",
        json={"force_overwrite": False},
        headers=JSON_HEADERS,
    )
    assert r_save_conflict.status_code == 409
    assert r_save_conflict.json()["error"]["code"] == "EXTERNAL_FILE_CONFLICT"

    # Force save resolves conflict
    r_save_force = client.post(
        f"/api/sessions/{sid}/save",
        json={"force_overwrite": True},
        headers=JSON_HEADERS,
    )
    assert r_save_force.status_code == 200
    assert client.get(f"/api/sessions/{sid}").json()["external_change_detected"] is False

    # Export verified DXF, PDF (1:50 A4), SVG, JSON downloads
    current_apt = Apartment.model_validate(client.get(f"/api/sessions/{sid}").json()["apartment"])

    r_dxf = client.get(f"/api/sessions/{sid}/export/dxf")
    assert r_dxf.status_code == 200
    dxf_out = tmp_path / "dl.dxf"
    dxf_out.write_bytes(r_dxf.content)
    assert verify_dxf(dxf_out, current_apt).is_valid

    r_pdf = client.get(f"/api/sessions/{sid}/export/pdf?scale=50&paper=A4")
    assert r_pdf.status_code == 200
    pdf_out = tmp_path / "dl.pdf"
    pdf_out.write_bytes(r_pdf.content)
    assert verify_pdf(
        pdf_out,
        [r.name for r in current_apt.rooms],
        current_apt.project_id,
        expected_scale=50,
        expected_paper_size="A4",
        apartment=current_apt,
    ).is_valid

    r_svg = client.get(f"/api/sessions/{sid}/export/svg")
    assert r_svg.status_code == 200
    svg_out = tmp_path / "dl.svg"
    svg_out.write_bytes(r_svg.content)
    assert verify_svg(svg_out, current_apt).is_valid

    r_json = client.get(f"/api/sessions/{sid}/export/json")
    assert r_json.status_code == 200
    assert Apartment.model_validate_json(r_json.text).project_id == current_apt.project_id


def test_api_create_project_approved_lock_and_invalid_export_blocked(tmp_path: Path) -> None:
    ws, _ = _build_test_workspace(tmp_path)
    app = create_app(ws, port=8000)
    client = TestClient(app, base_url=BASE_URL)

    rect_data = Apartment.model_validate_json((ws / "rect.json").read_text(encoding="utf-8")).model_dump(
        mode="json"
    )
    # Create new project
    r_create = client.post(
        "/api/projects",
        json={"relative_path": "new_flat.json", "apartment": rect_data, "overwrite": False},
        headers=JSON_HEADERS,
    )
    assert r_create.status_code == 201
    sid = r_create.json()["session"]["session_id"]

    # Approve segment_001 -> modifying it without unlock returns 409 APPROVED_ELEMENT_PROTECTED
    r_appr = client.post(
        f"/api/sessions/{sid}/apply",
        json={
            "operation": {
                "operation": "set_verification_status",
                "target_kind": "segment",
                "target_id": "segment_001",
                "new_status": "approved",
                "expected_revision": 0,
            }
        },
        headers=JSON_HEADERS,
    )
    assert r_appr.status_code == 200

    r_locked = client.post(
        f"/api/sessions/{sid}/apply",
        json={
            "operation": {
                "operation": "resize_segment",
                "segment_id": "segment_001",
                "anchor_vertex_id": "v1",
                "new_length_m": 4.5,
                "expected_revision": 1,
            }
        },
        headers=JSON_HEADERS,
    )
    assert r_locked.status_code == 409
    assert r_locked.json()["error"]["code"] == "APPROVED_ELEMENT_PROTECTED"

    # Opening invalid project allows inspection/validation, but blocks export & save with 422
    r_inv = client.post("/api/sessions", json={"relative_path": "invalid.json"}, headers=JSON_HEADERS)
    assert r_inv.status_code == 201
    inv_sid = r_inv.json()["session_id"]
    assert client.get(f"/api/sessions/{inv_sid}/validation").json()["is_valid"] is False
    assert client.get(f"/api/sessions/{inv_sid}/export/dxf").status_code == 422
    assert (
        client.post(f"/api/sessions/{inv_sid}/save", json={}, headers=JSON_HEADERS).status_code
        == 422
    )


def test_api_security_host_origin_cors_csrf_and_underlay_jail(tmp_path: Path) -> None:
    ws, outside = _build_test_workspace(tmp_path)
    app = create_app(ws, port=8000)
    client = TestClient(app, base_url=BASE_URL)

    # 1. Wildcard CORS forbidden at app creation
    with pytest.raises(ValueError):
        create_app(ws, allowed_origins=["*"])
    with pytest.raises(ValueError):
        create_app(ws, allowed_origins=["https://evil.example"])

    # 2. DNS rebinding / foreign Host header blocked with 403
    r_host = client.get("/api/health", headers={"Host": "evil.example:8000"})
    assert r_host.status_code == 403
    assert r_host.json()["error"]["code"] == "FORBIDDEN_HOST"

    # 3. Foreign Origin blocked with 403 and no wildcard Access-Control-Allow-Origin
    r_orig = client.post(
        "/api/sessions",
        json={"relative_path": "rect.json"},
        headers={**JSON_HEADERS, "Origin": "https://attacker.example"},
    )
    assert r_orig.status_code == 403
    assert r_orig.headers.get("access-control-allow-origin") != "*"

    # 4. Cross-site Sec-Fetch-Site blocked with 403
    r_sfs = client.get("/api/projects", headers={"Sec-Fetch-Site": "cross-site"})
    assert r_sfs.status_code == 403

    # 5. Simple form / text/plain CSRF POST without JSON Content-Type or custom header blocked
    r_csrf = client.post(
        "/api/sessions",
        content="relative_path=rect.json",
        headers={"Content-Type": "text/plain"},
    )
    assert r_csrf.status_code in (403, 415)

    # 6. Path traversal via API blocked with 403
    r_trav = client.post(
        "/api/sessions",
        json={"relative_path": "../outside/secret.json"},
        headers=JSON_HEADERS,
    )
    assert r_trav.status_code == 403
    assert r_trav.json()["error"]["code"] == "PATH_TRAVERSAL"

    # 7. Valid underlay inside workspace serves PNG; underlay pointing outside workspace returns 403
    if (ws / "underlay_case" / "archival.json").is_file():
        r_u = client.post(
            "/api/sessions",
            json={"relative_path": "underlay_case/archival.json"},
            headers=JSON_HEADERS,
        )
        assert r_u.status_code == 201
        u_sid = r_u.json()["session_id"]
        r_img = client.get(f"/api/sessions/{u_sid}/underlay/image")
        assert r_img.status_code == 200
        assert r_img.headers["content-type"].startswith("image/png")
        assert r_img.content.startswith(b"\x89PNG")

        # Tamper underlay path to escape workspace -> must be blocked with 403
        apt_arch = Apartment.model_validate_json(
            (ws / "underlay_case" / "archival.json").read_text(encoding="utf-8")
        )
        assert apt_arch.underlay is not None
        (outside / "escape.png").write_bytes(r_img.content)
        evil_und = apt_arch.underlay.model_copy(update={"source_path": str(outside / "escape.png")})
        (ws / "underlay_case" / "evil_underlay.json").write_text(
            apt_arch.model_copy(update={"underlay": evil_und}).model_dump_json(indent=2),
            encoding="utf-8",
        )
        r_eu = client.post(
            "/api/sessions",
            json={"relative_path": "underlay_case/evil_underlay.json"},
            headers=JSON_HEADERS,
        )
        eu_sid = r_eu.json()["session_id"]
        r_eimg = client.get(f"/api/sessions/{eu_sid}/underlay/image")
        assert r_eimg.status_code == 403


def test_cli_serve_rejects_non_loopback_host_and_missing_workspace(tmp_path: Path) -> None:
    res_bad_host = subprocess.run(
        [
            sys.executable,
            "-m",
            "scan2plan",
            "serve",
            "--workspace",
            str(tmp_path),
            "--host",
            "0.0.0.0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad_host.returncode != 0
    assert "127.0.0.1" in (res_bad_host.stderr + res_bad_host.stdout)

    res_missing = subprocess.run(
        [
            sys.executable,
            "-m",
            "scan2plan",
            "serve",
            "--workspace",
            str(tmp_path / "no_such_dir"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_missing.returncode != 0
