"""RED -> GREEN regression tests for the independent TASK 004D QA audit (H-1, H-2, M-1, M-4)."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from scan2plan.api import create_app

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
BASE_URL = "http://127.0.0.1:8000"
JSON_HEADERS = {"Content-Type": "application/json", "X-Scan2Plan-Client": "local-editor"}


def _client(tmp_path: Path) -> tuple[TestClient, Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy2(EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.png", ws / "plan.png")
    shutil.copy2(EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.pdf", ws / "plan.pdf")
    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)
    return client, ws


def _calibrated_underlay(client: TestClient) -> dict[str, Any]:
    imp = client.post("/api/underlays/import", json={"relative_path": "plan.png"}, headers=JSON_HEADERS)
    assert imp.status_code == 200, imp.text
    cal = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": imp.json()["underlay"],
            "point_a": {"u": 120.0, "v": 500.0},
            "point_b": {"u": 520.0, "v": 500.0},
            "known_distance_m": 4.0,
        },
        headers=JSON_HEADERS,
    )
    assert cal.status_code == 200, cal.text
    return cal.json()["underlay"]


def _vec_payload(underlay: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "project_id": "AUD-1",
        "name": "Audit",
        "underlay": underlay,
        "vertices": [
            {"id": "v1", "u": 120.0, "v": 500.0},
            {"id": "v2", "u": 520.0, "v": 500.0},
            {"id": "v3", "u": 520.0, "v": 200.0},
            {"id": "v4", "u": 120.0, "v": 200.0},
        ],
        "boundary_segments": [
            {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2"},
            {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3"},
            {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4"},
            {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1"},
        ],
        "rooms": [{"id": "r1", "name": "Salon", "vertex_ids": ["v1", "v2", "v3", "v4"]}],
    }
    payload.update(overrides)
    return payload


def test_h1_vectorize_and_calibrate_reject_approved_and_non_archival_state(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    und = _calibrated_underlay(client)

    # calibrate: known_distance_status=approved must be refused
    r_cal = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": client.post(
                "/api/underlays/import", json={"relative_path": "plan.png"}, headers=JSON_HEADERS
            ).json()["underlay"],
            "point_a": {"u": 0.0, "v": 0.0},
            "point_b": {"u": 100.0, "v": 0.0},
            "known_distance_m": 1.0,
            "known_distance_status": "approved",
        },
        headers=JSON_HEADERS,
    )
    assert r_cal.status_code == 422, r_cal.text

    # vectorize: state != archival refused
    r_state = client.post(
        "/api/draft/preview/vectorize", json=_vec_payload(und, state="observed"), headers=JSON_HEADERS
    )
    assert r_state.status_code == 422, r_state.text

    # vectorize: room height_status=approved refused
    payload_room = _vec_payload(und)
    payload_room["rooms"][0].update({"height_m": 2.8, "height_source": "manual_measurement", "height_status": "approved"})
    r_room = client.post("/api/draft/preview/vectorize", json=payload_room, headers=JSON_HEADERS)
    assert r_room.status_code == 422, r_room.text

    # vectorize: forged calibration.status=approved refused
    forged = dict(und)
    forged["calibration"] = {**und["calibration"], "status": "approved"}
    r_forged = client.post("/api/draft/preview/vectorize", json=_vec_payload(forged), headers=JSON_HEADERS)
    assert r_forged.status_code == 422, r_forged.text

    forged2 = dict(und)
    forged2["calibration"] = {**und["calibration"], "known_distance_status": "approved"}
    r_forged2 = client.post("/api/draft/preview/vectorize", json=_vec_payload(forged2), headers=JSON_HEADERS)
    assert r_forged2.status_code == 422, r_forged2.text

    # Control: honest payload still passes
    r_ok = client.post("/api/draft/preview/vectorize", json=_vec_payload(und), headers=JSON_HEADERS)
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["apartment"]["state"] == "archival"


def test_h2_failed_upload_leaves_no_orphans_and_mkdir_conflict_is_not_500(tmp_path: Path) -> None:
    client, ws = _client(tmp_path)

    bad_uploads = {
        "fake_malicious.png": b"<html>not an image</html>",
        "fake.pdf": b"%PDF-not-really",
        "bad.dxf": b"this is not a dxf",
    }
    for name, data in bad_uploads.items():
        r = client.post(
            "/api/underlays/import",
            json={"filename": name, "data_base64": base64.b64encode(data).decode("ascii")},
            headers=JSON_HEADERS,
        )
        assert r.status_code == 422, f"{name}: {r.status_code} {r.text}"

    # Valid PDF with impossible page number -> 422, upload + render must be cleaned up
    good_pdf = (ws / "plan.pdf").read_bytes()
    r_page = client.post(
        "/api/underlays/import",
        json={
            "filename": "good.pdf",
            "data_base64": base64.b64encode(good_pdf).decode("ascii"),
            "pdf_page": 999,
        },
        headers=JSON_HEADERS,
    )
    assert r_page.status_code == 422, r_page.text

    underlays_dir = ws / "underlays"
    leftovers = sorted(p.name for p in underlays_dir.iterdir()) if underlays_dir.exists() else []
    assert leftovers == [], f"orphans left: {leftovers}"

    # Pre-existing identical file must NOT be deleted when a later import of it fails
    good_png = (ws / "plan.png").read_bytes()
    r_good = client.post(
        "/api/underlays/import",
        json={"filename": "keep.png", "data_base64": base64.b64encode(good_png).decode("ascii")},
        headers=JSON_HEADERS,
    )
    assert r_good.status_code == 200, r_good.text
    kept = sorted(p.name for p in underlays_dir.iterdir())
    assert len(kept) == 1

    # underlays is a regular file -> PDF render mkdir conflict must not 500
    shutil.rmtree(underlays_dir)
    underlays_dir.write_bytes(b"i am a file")
    r_conflict = client.post(
        "/api/underlays/import",
        json={"relative_path": "plan.pdf"},
        headers=JSON_HEADERS,
    )
    assert r_conflict.status_code in (403, 422), r_conflict.text


def test_m1_bool_in_triangle_orientations_rejected(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    r = client.post(
        "/api/draft/preview/triangulate",
        json={
            "project_id": "M1",
            "side_lengths_m": [4.0, 3.0, 4.0, 3.0],
            "diagonals": [{"from_vertex_index": 0, "to_vertex_index": 2, "length_m": 5.0}],
            "triangle_orientations": [True, True],
        },
        headers=JSON_HEADERS,
    )
    assert r.status_code == 422, r.text


def test_m4_drive_letter_filename_and_whitespace_bomb_rejected(tmp_path: Path) -> None:
    client, ws = _client(tmp_path)
    b64 = base64.b64encode((ws / "plan.png").read_bytes()).decode("ascii")

    r_drive = client.post(
        "/api/underlays/import",
        json={"filename": "C:a.png", "data_base64": b64},
        headers=JSON_HEADERS,
    )
    assert r_drive.status_code == 403, r_drive.text

    # Huge whitespace-only padding must be rejected BEFORE regex compaction
    padded = " " * (72 * 1024 * 1024) + b64
    r_ws = client.post(
        "/api/underlays/import",
        json={"filename": "ws.png", "data_base64": padded},
        headers=JSON_HEADERS,
    )
    assert r_ws.status_code == 403, r_ws.text


def test_reaudit_h1_control_approved_forged_cross_checked_and_rect_approved(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    imp = client.post("/api/underlays/import", json={"relative_path": "plan.png"}, headers=JSON_HEADERS)
    assert imp.status_code == 200, imp.text
    raw_u = imp.json()["underlay"]

    # Default known_distance_status must be unverified (not measured)
    r_def = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": raw_u,
            "point_a": {"u": 0.0, "v": 0.0},
            "point_b": {"u": 400.0, "v": 0.0},
            "known_distance_m": 4.0,
        },
        headers=JSON_HEADERS,
    )
    assert r_def.status_code == 200, r_def.text
    assert r_def.json()["underlay"]["calibration"]["known_distance_status"] == "unverified"

    # Control measurement with status=approved must be rejected (422)
    r_ctrl_app = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": raw_u,
            "point_a": {"u": 0.0, "v": 0.0},
            "point_b": {"u": 400.0, "v": 0.0},
            "known_distance_m": 4.0,
            "control_measurements": [
                {
                    "id": "ctrl_1",
                    "label": "Test",
                    "point_a": {"u": 0.0, "v": 0.0},
                    "point_b": {"u": 0.0, "v": 200.0},
                    "expected_distance_m": 2.0,
                    "status": "approved",
                }
            ],
        },
        headers=JSON_HEADERS,
    )
    assert r_ctrl_app.status_code == 422, r_ctrl_app.text

    # Non-measurement source cannot claim status=measured
    r_calc_meas = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": raw_u,
            "point_a": {"u": 0.0, "v": 0.0},
            "point_b": {"u": 400.0, "v": 0.0},
            "known_distance_m": 4.0,
            "known_distance_source": "calculated",
            "known_distance_status": "measured",
        },
        headers=JSON_HEADERS,
    )
    assert r_calc_meas.status_code == 422, r_calc_meas.text

    # Forged calibration.status=cross_checked with empty control_checks must be rejected
    und = _calibrated_underlay(client)
    forged_cc = dict(und)
    forged_cc["calibration"] = {**und["calibration"], "status": "cross_checked", "control_checks": []}
    r_cc = client.post("/api/draft/preview/vectorize", json=_vec_payload(forged_cc), headers=JSON_HEADERS)
    assert r_cc.status_code == 422, r_cc.text

    # rectangle and irregular must explicitly reject status=approved (422) instead of silent downgrade
    r_rect = client.post(
        "/api/draft/preview/rectangle",
        json={
            "project_id": "R-APP",
            "width_m": 4.0,
            "length_m": 3.0,
            "status": "approved",
        },
        headers=JSON_HEADERS,
    )
    assert r_rect.status_code == 422, r_rect.text

    r_irr = client.post(
        "/api/draft/preview/irregular",
        json={
            "project_id": "I-APP",
            "vertices": [{"x": 0.0, "y": 0.0}, {"x": 4.0, "y": 0.0}, {"x": 4.0, "y": 3.0}],
            "status": "approved",
        },
        headers=JSON_HEADERS,
    )
    assert r_irr.status_code == 422, r_irr.text


def test_reaudit_h2_dxf_rollback_dedup_preserve_dpi_tag_and_mkdir_403(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scan2plan.api as api_mod
    from scan2plan.dxf_import import DxfImportError

    client, ws = _client(tmp_path)
    shutil.copy2(EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.dxf", ws / "good.dxf")
    underlays_dir = ws / "underlays"

    # 1. Pre-existing identical PDF must survive a failed re-import (pdf_page=999)
    good_pdf = (ws / "plan.pdf").read_bytes()
    r_pdf_ok = client.post(
        "/api/underlays/import",
        json={"filename": "keep.pdf", "data_base64": base64.b64encode(good_pdf).decode("ascii")},
        headers=JSON_HEADERS,
    )
    assert r_pdf_ok.status_code == 200, r_pdf_ok.text
    kept_src = ws / r_pdf_ok.json()["underlay"]["source_path"]
    assert kept_src.is_file()

    r_pdf_bad = client.post(
        "/api/underlays/import",
        json={
            "filename": "keep.pdf",
            "data_base64": base64.b64encode(good_pdf).decode("ascii"),
            "pdf_page": 999,
        },
        headers=JSON_HEADERS,
    )
    assert r_pdf_bad.status_code == 422, r_pdf_bad.text
    assert kept_src.is_file()

    # 2. Fractional pdf_dpi must NOT collide on the same PNG filename
    r_150 = client.post(
        "/api/underlays/import",
        json={"relative_path": "plan.pdf", "pdf_page": 1, "pdf_dpi": 150.0},
        headers=JSON_HEADERS,
    )
    r_150_4 = client.post(
        "/api/underlays/import",
        json={"relative_path": "plan.pdf", "pdf_page": 1, "pdf_dpi": 150.4},
        headers=JSON_HEADERS,
    )
    assert r_150.status_code == 200 and r_150_4.status_code == 200
    assert r_150.json()["preview_image_path"] != r_150_4.json()["preview_image_path"]

    # 3. Failure in extract_dxf_segments MUST roll back newly uploaded DXF file
    dxf_bytes = (ws / "good.dxf").read_bytes()
    before_files = set(p.name for p in underlays_dir.iterdir())

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise DxfImportError("boom")

    monkeypatch.setattr(api_mod, "extract_dxf_segments", _boom)
    r_dxf_boom = client.post(
        "/api/underlays/import",
        json={"filename": "boom.dxf", "data_base64": base64.b64encode(dxf_bytes).decode("ascii")},
        headers=JSON_HEADERS,
    )
    assert r_dxf_boom.status_code == 422, r_dxf_boom.text
    after_files = set(p.name for p in underlays_dir.iterdir())
    assert after_files == before_files, f"orphan DXF leaked: {after_files - before_files}"

    # 4. Upload when `underlays` is a regular file must return 403 INVALID_FILE_TYPE (matching PDF)
    shutil.rmtree(underlays_dir)
    underlays_dir.write_bytes(b"not a directory")
    png_b64 = base64.b64encode((ws / "plan.png").read_bytes()).decode("ascii")
    r_upl_conflict = client.post(
        "/api/underlays/import",
        json={"filename": "x.png", "data_base64": png_b64},
        headers=JSON_HEADERS,
    )
    assert r_upl_conflict.status_code == 403, r_upl_conflict.text


def test_reaudit_overflow_and_union_container_bool_rejected(tmp_path: Path) -> None:
    from typing import Union

    import pytest

    from scan2plan.api import _reject_bool_for_annotation

    client, _ = _client(tmp_path)

    # Overflow in vectorize (1e308 * 10 -> inf) must return 422 (no null coordinates)
    und = _calibrated_underlay(client)
    huge_cal = dict(und)
    huge_cal["calibration"] = {**und["calibration"], "meters_per_unit": 1e308}
    r_vec_ovf = client.post("/api/draft/preview/vectorize", json=_vec_payload(huge_cal), headers=JSON_HEADERS)
    assert r_vec_ovf.status_code == 422, r_vec_ovf.text

    # Overflow in rectangle (1e308 x 1e308 -> Shapely overflow) must NOT return is_valid=True, metrics=None
    r_rect_ovf = client.post(
        "/api/draft/preview/rectangle",
        json={"project_id": "OVF", "width_m": 1e308, "length_m": 1e308},
        headers=JSON_HEADERS,
    )
    assert r_rect_ovf.status_code == 422, r_rect_ovf.text

    # Latent bypass in _reject_bool_for_annotation for Union of containers
    with pytest.raises(ValueError):
        _reject_bool_for_annotation(Union[list[str], list[int]], [True], "u_list")
    with pytest.raises(ValueError):
        _reject_bool_for_annotation(Union[dict[str, str], dict[str, int]], {"a": True}, "u_dict")
