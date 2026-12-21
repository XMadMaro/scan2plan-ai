"""TDD RED -> GREEN tests for TASK 004D draft creation, underlay upload/import, calibration, and tracing API."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from scan2plan.api import create_app
from scan2plan.models import ApartmentState, MeasurementSource, VerificationStatus

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
BASE_URL = "http://127.0.0.1:8000"
JSON_HEADERS = {"Content-Type": "application/json", "X-Scan2Plan-Client": "local-editor"}


def _seed(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy2(EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.png", ws / "plan.png")
    shutil.copy2(EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.dxf", ws / "plan.dxf")
    shutil.copy2(EXAMPLES_DIR / "underlay_demo" / "archival_kamienica_demo.pdf", ws / "plan.pdf")
    (outside / "secret.png").write_bytes((ws / "plan.png").read_bytes())
    return ws, outside


def test_draft_rectangle_irregular_and_triangulate_previews(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)

    # 1. Rectangle with missing height -> honest null volume & gross wall surface
    r_rect = client.post(
        "/api/draft/preview/rectangle",
        json={
            "project_id": "WIZ-RECT-1",
            "apartment_name": "Nowy prostokąt",
            "room_id": "room_001",
            "room_name": "Pokój",
            "width_m": 4.0,
            "length_m": 3.0,
            "height_m": None,
            "source": "manual_measurement",
            "status": "unverified",
        },
        headers=JSON_HEADERS,
    )
    assert r_rect.status_code == 200, r_rect.text
    d_rect = r_rect.json()
    assert d_rect["validation"]["is_valid"] is True
    assert d_rect["metrics"]["total_geometric_floor_area_m2"] == pytest.approx(12.0)
    assert d_rect["metrics"]["total_volume_m3"] is None
    assert d_rect["apartment"]["boundary_segments"][0]["structural_type"] == "unknown"

    # Reject NaN / bool / negative dims
    for bad in (
        {"width_m": True, "length_m": 3.0},
        {"width_m": -2.0, "length_m": 3.0},
    ):
        r_bad = client.post(
            "/api/draft/preview/rectangle",
            json={"project_id": "BAD", **bad},
            headers=JSON_HEADERS,
        )
        assert r_bad.status_code == 422

    r_nan = client.post(
        "/api/draft/preview/rectangle",
        content='{"project_id":"BAD","width_m":NaN,"length_m":3.0}',
        headers=JSON_HEADERS,
    )
    assert r_nan.status_code == 422

    # 2. Irregular polygon self-intersection -> returns preview with is_valid=False (no silent fix)
    r_irr_bad = client.post(
        "/api/draft/preview/irregular",
        json={
            "project_id": "WIZ-IRR-BAD",
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 4.0},
                {"x": 4.0, "y": 0.0},
                {"x": 0.0, "y": 4.0},
            ],
        },
        headers=JSON_HEADERS,
    )
    assert r_irr_bad.status_code == 200, r_irr_bad.text
    assert r_irr_bad.json()["validation"]["is_valid"] is False
    assert r_irr_bad.json()["metrics"] is None

    # 3. Laser rangefinder triangulation reusing existing triangulation.py (83° kamienica)
    meas_json = (EXAMPLES_DIR / "measurements_kamienica.json").read_text(encoding="utf-8")
    r_tri = client.post("/api/draft/preview/triangulate", content=meas_json, headers=JSON_HEADERS)
    assert r_tri.status_code == 200, r_tri.text
    d_tri = r_tri.json()
    assert d_tri["validation"]["is_valid"] is True
    assert d_tri["triangulation"] is not None
    assert any(abs(a - 83.0) < 0.2 for a in d_tri["triangulation"]["interior_angles_deg"])


def test_underlay_list_import_upload_calibrate_and_vectorize_honest_provenance(tmp_path: Path) -> None:
    ws, outside = _seed(tmp_path)
    (ws / "evil_link.png").symlink_to(outside / "secret.png")
    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)

    # List underlays skips symlinks outside workspace
    r_list = client.get("/api/underlays")
    assert r_list.status_code == 200
    listed_paths = {item["relative_path"] for item in r_list.json()["underlays"]}
    assert {"plan.png", "plan.dxf", "plan.pdf"}.issubset(listed_paths)
    assert "evil_link.png" not in listed_paths

    # Security: DWG rejected, path traversal & symlink escape rejected
    r_dwg = client.post(
        "/api/underlays/import",
        json={"filename": "drawing.dwg", "data_base64": base64.b64encode(b"AC1032").decode("ascii")},
        headers=JSON_HEADERS,
    )
    assert r_dwg.status_code == 422

    r_trav = client.post(
        "/api/underlays/import",
        json={"relative_path": "../outside/secret.png"},
        headers=JSON_HEADERS,
    )
    assert r_trav.status_code == 403

    r_sym = client.post(
        "/api/underlays/import",
        json={"relative_path": "evil_link.png"},
        headers=JSON_HEADERS,
    )
    assert r_sym.status_code == 403

    # Upload PNG via base64 JSON (no python-multipart needed)
    raw_png = (ws / "plan.png").read_bytes()
    r_up = client.post(
        "/api/underlays/import",
        json={
            "filename": "scan_upload.png",
            "data_base64": base64.b64encode(raw_png).decode("ascii"),
        },
        headers=JSON_HEADERS,
    )
    assert r_up.status_code == 200, r_up.text
    up_data = r_up.json()
    underlay = up_data["underlay"]
    assert underlay["source_format"] == "png"
    assert underlay["source_path"].startswith("underlays/")
    assert underlay["calibration"] is None

    # Fetch preview image safely (and block path traversal)
    r_img = client.get(f"/api/underlays/preview?path={up_data['preview_image_path']}")
    assert r_img.status_code == 200
    assert r_img.content.startswith(b"\x89PNG")
    assert client.get("/api/underlays/preview?path=../outside/secret.png").status_code == 403

    # Calibrate 2-point + independent control measurement (matching 0.01 m/px)
    r_cal = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": underlay,
            "point_a": {"u": 120.0, "v": 500.0},
            "point_b": {"u": 520.0, "v": 500.0},
            "known_distance_m": 4.0,
            "control_measurements": [
                {
                    "id": "chk_1",
                    "label": "Kuchnia",
                    "point_a": {"u": 535.0, "v": 500.0},
                    "point_b": {"u": 835.0, "v": 500.0},
                    "expected_distance_m": 3.0,
                }
            ],
        },
        headers=JSON_HEADERS,
    )
    assert r_cal.status_code == 200, r_cal.text
    cal_underlay = r_cal.json()["underlay"]
    assert cal_underlay["calibration"]["meters_per_unit"] == pytest.approx(0.01)
    assert cal_underlay["calibration"]["status"] == VerificationStatus.CROSS_CHECKED.value

    # Vectorize traced room -> MUST default to state=archival, source=archived_document, status=unverified
    r_vec = client.post(
        "/api/draft/preview/vectorize",
        json={
            "project_id": "WIZ-ARCH-1",
            "name": "Z podkładu",
            "underlay": cal_underlay,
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
            "rooms": [
                {"id": "r1", "name": "Salon", "vertex_ids": ["v1", "v2", "v3", "v4"]},
            ],
        },
        headers=JSON_HEADERS,
    )
    assert r_vec.status_code == 200, r_vec.text
    vec_data = r_vec.json()
    apt = vec_data["apartment"]
    assert apt["state"] == ApartmentState.ARCHIVAL.value
    assert apt["schema_version"] == "1.2"
    assert all(v["source"] == MeasurementSource.ARCHIVED_DOCUMENT.value for v in apt["vertices"])
    assert all(v["status"] == VerificationStatus.UNVERIFIED.value for v in apt["vertices"])
    assert vec_data["metrics"]["total_geometric_floor_area_m2"] == pytest.approx(12.0)

    # Roundtrip: save via POST /api/projects and confirm session opens
    r_save = client.post(
        "/api/projects",
        json={"relative_path": "from_wizard.json", "apartment": apt, "open_session": True},
        headers=JSON_HEADERS,
    )
    assert r_save.status_code == 201, r_save.text
    assert (ws / "from_wizard.json").is_file()

    # DXF import returns segments for interactive calibration canvas
    r_dxf = client.post(
        "/api/underlays/import",
        json={"relative_path": "plan.dxf"},
        headers=JSON_HEADERS,
    )
    assert r_dxf.status_code == 200, r_dxf.text
    assert r_dxf.json()["underlay"]["source_format"] == "dxf"
    assert len(r_dxf.json()["dxf_segments"]) > 0

    # Escape attempt inside vectorize underlay.source_path rejected with 403
    evil_u = dict(cal_underlay)
    evil_u["source_path"] = "../outside/secret.png"
    r_evil = client.post(
        "/api/draft/preview/vectorize",
        json={
            "project_id": "EVIL",
            "name": "Evil",
            "underlay": evil_u,
            "vertices": [
                {"id": "v1", "u": 0.0, "v": 0.0},
                {"id": "v2", "u": 100.0, "v": 0.0},
                {"id": "v3", "u": 100.0, "v": 100.0},
            ],
            "boundary_segments": [
                {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2"},
                {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3"},
                {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v1"},
            ],
            "rooms": [{"id": "r1", "name": "R", "vertex_ids": ["v1", "v2", "v3"]}],
        },
        headers=JSON_HEADERS,
    )
    assert r_evil.status_code == 403


def test_pdf_import_relative_paths_and_anisotropy_warning(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)

    # Import PDF from workspace -> rasterized PNG stored under underlays/, zero absolute paths leaked
    r_pdf = client.post(
        "/api/underlays/import",
        json={"relative_path": "plan.pdf", "pdf_page": 1, "pdf_dpi": 100.0},
        headers=JSON_HEADERS,
    )
    assert r_pdf.status_code == 200, r_pdf.text
    d_pdf = r_pdf.json()
    und = d_pdf["underlay"]
    assert und["source_format"] == "pdf"
    assert und["source_path"] == "plan.pdf"
    assert str(ws) not in und["source_path"]
    assert und["render_image_path"] is not None
    assert und["render_image_path"].startswith("underlays/")
    assert str(ws) not in und["render_image_path"]
    assert d_pdf["preview_image_path"] == und["render_image_path"]

    # Raster preview endpoint serves rendered PNG
    r_img = client.get(f"/api/underlays/preview?path={d_pdf['preview_image_path']}")
    assert r_img.status_code == 200
    assert r_img.content.startswith(b"\x89PNG")

    # DXF & PDF raw cannot be requested via raster preview endpoint
    assert client.get("/api/underlays/preview?path=plan.dxf").status_code == 422
    assert client.get("/api/underlays/preview?path=plan.pdf").status_code == 422

    # Vectorize from PDF underlay -> honest source=imported_pdf, status=unverified, state=archival
    r_cal = client.post(
        "/api/underlays/calibrate",
        json={
            "underlay": und,
            "point_a": {"u": 0.0, "v": 0.0},
            "point_b": {"u": 200.0, "v": 0.0},
            "known_distance_m": 4.0,
            "control_measurements": [
                {
                    "id": "ctrl_perp",
                    "label": "Pion",
                    "point_a": {"u": 0.0, "v": 0.0},
                    "point_b": {"u": 0.0, "v": 200.0},
                    "expected_distance_m": 4.6,  # intentional anisotropic stretch
                }
            ],
        },
        headers=JSON_HEADERS,
    )
    assert r_cal.status_code == 200, r_cal.text
    cal_u = r_cal.json()["underlay"]
    assert cal_u["calibration"]["anisotropy_suspected"] is True

    r_vec = client.post(
        "/api/draft/preview/vectorize",
        json={
            "project_id": "PDF-ARCH-1",
            "name": "Z PDF",
            "underlay": cal_u,
            "vertices": [
                {"id": "v1", "u": 0.0, "v": 200.0},
                {"id": "v2", "u": 200.0, "v": 200.0},
                {"id": "v3", "u": 200.0, "v": 0.0},
                {"id": "v4", "u": 0.0, "v": 0.0},
            ],
            "boundary_segments": [
                {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2"},
                {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3"},
                {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4"},
                {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1"},
            ],
            "rooms": [{"id": "r1", "name": "Salon", "vertex_ids": ["v1", "v2", "v3", "v4"]}],
        },
        headers=JSON_HEADERS,
    )
    assert r_vec.status_code == 200, r_vec.text
    apt = r_vec.json()["apartment"]
    assert apt["state"] == ApartmentState.ARCHIVAL.value
    assert all(v["source"] == MeasurementSource.IMPORTED_PDF.value for v in apt["vertices"])
    assert all(v["status"] == VerificationStatus.UNVERIFIED.value for v in apt["vertices"])


def test_wizard_adversarial_inputs_and_dxf_multi_room_vectorize(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)

    # Reject data: URI, invalid base64, empty, missing both, specifying both
    for payload, expected in (
        ({"filename": "x.png", "data_base64": "data:image/png;base64,AAAA"}, 422),
        ({"filename": "x.png", "data_base64": "!!!not-base64!!!"}, 422),
        ({"filename": "x.png", "data_base64": "   "}, 422),
        ({"relative_path": "plan.png", "filename": "x.png", "data_base64": "AAAA"}, 422),
        ({}, 422),
        ({"filename": "../evil.png", "data_base64": base64.b64encode(b"x").decode("ascii")}, 403),
        ({"filename": "x.png", "data_base64": base64.b64encode(b"x").decode("ascii"), "pdf_dpi": True}, 422),
    ):
        r = client.post("/api/underlays/import", json=payload, headers=JSON_HEADERS)
        assert r.status_code == expected, f"payload={payload!r} got {r.status_code}: {r.text}"

    # Reject string NaN / bool in triangulate and calibrate
    r_tri_nan = client.post(
        "/api/draft/preview/triangulate",
        json={
            "project_id": "BAD-TRI",
            "side_lengths_m": ["NaN", 3.0, 4.0],
        },
        headers=JSON_HEADERS,
    )
    assert r_tri_nan.status_code == 422

    r_tri_bool = client.post(
        "/api/draft/preview/triangulate",
        json={
            "project_id": "BAD-TRI-B",
            "side_lengths_m": [True, 3.0, 4.0],
        },
        headers=JSON_HEADERS,
    )
    assert r_tri_bool.status_code == 422

    # DXF import -> calibrate -> multi-room vectorize (source=imported_dxf)
    r_dxf = client.post(
        "/api/underlays/import",
        json={"relative_path": "plan.dxf"},
        headers=JSON_HEADERS,
    )
    assert r_dxf.status_code == 200, r_dxf.text
    dxf_u = r_dxf.json()["underlay"]
    if dxf_u["calibration"] is None:
        r_cal = client.post(
            "/api/underlays/calibrate",
            json={
                "underlay": dxf_u,
                "point_a": {"u": 0.0, "v": 0.0},
                "point_b": {"u": 4000.0, "v": 0.0},
                "known_distance_m": 4.0,
            },
            headers=JSON_HEADERS,
        )
        assert r_cal.status_code == 200, r_cal.text
        dxf_u = r_cal.json()["underlay"]

    # Reject path escape in calibrate
    bad_dxf = dict(dxf_u)
    bad_dxf["source_path"] = "../outside/secret.png"
    assert (
        client.post(
            "/api/underlays/calibrate",
            json={
                "underlay": bad_dxf,
                "point_a": {"u": 0.0, "v": 0.0},
                "point_b": {"u": 100.0, "v": 0.0},
                "known_distance_m": 1.0,
            },
            headers=JSON_HEADERS,
        ).status_code
        == 403
    )

    # Reject uncalibrated & underlay_path vectorize
    uncal_dxf = dict(dxf_u)
    uncal_dxf["calibration"] = None
    for vec_payload in (
        {
            "project_id": "V1",
            "name": "N",
            "underlay_path": "underlay.json",
            "vertices": [],
            "boundary_segments": [],
            "rooms": [],
        },
        {
            "project_id": "V2",
            "name": "N",
            "underlay": uncal_dxf,
            "vertices": [{"id": "v1", "u": 0.0, "v": 0.0}],
            "boundary_segments": [],
            "rooms": [],
        },
    ):
        assert (
            client.post("/api/draft/preview/vectorize", json=vec_payload, headers=JSON_HEADERS).status_code
            == 422
        )

    # Multi-room DXF vectorization (two separated rooms with wall gap)
    r_multi = client.post(
        "/api/draft/preview/vectorize",
        json={
            "project_id": "DXF-MULTI",
            "name": "Dwa pokoje DXF",
            "underlay": dxf_u,
            "vertices": [
                {"id": "v1", "u": 0.0, "v": 0.0},
                {"id": "v2", "u": 4000.0, "v": 0.0},
                {"id": "v3", "u": 4000.0, "v": 3000.0},
                {"id": "v4", "u": 0.0, "v": 3000.0},
                {"id": "v5", "u": 4150.0, "v": 0.0},
                {"id": "v6", "u": 7150.0, "v": 0.0},
                {"id": "v7", "u": 7150.0, "v": 3000.0},
                {"id": "v8", "u": 4150.0, "v": 3000.0},
            ],
            "boundary_segments": [
                {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2"},
                {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3"},
                {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4"},
                {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1"},
                {"id": "s5", "start_vertex_id": "v5", "end_vertex_id": "v6"},
                {"id": "s6", "start_vertex_id": "v6", "end_vertex_id": "v7"},
                {"id": "s7", "start_vertex_id": "v7", "end_vertex_id": "v8"},
                {"id": "s8", "start_vertex_id": "v8", "end_vertex_id": "v5"},
            ],
            "rooms": [
                {"id": "r1", "name": "Salon", "vertex_ids": ["v1", "v2", "v3", "v4"]},
                {"id": "r2", "name": "Kuchnia", "vertex_ids": ["v5", "v6", "v7", "v8"]},
            ],
        },
        headers=JSON_HEADERS,
    )
    assert r_multi.status_code == 200, r_multi.text
    apt_multi = r_multi.json()["apartment"]
    assert len(apt_multi["rooms"]) == 2
    assert apt_multi["state"] == ApartmentState.ARCHIVAL.value
    assert all(v["source"] == MeasurementSource.IMPORTED_DXF.value for v in apt_multi["vertices"])
    assert all(v["status"] == VerificationStatus.UNVERIFIED.value for v in apt_multi["vertices"])

    # Also confirm zero host path leak on missing file / import error
    r_miss = client.post(
        "/api/underlays/import",
        json={"relative_path": "does_not_exist.png"},
        headers=JSON_HEADERS,
    )
    assert r_miss.status_code == 404
    assert str(ws) not in r_miss.text

    # Oversize base64 guard triggers 413/403 before decode
    huge_b64 = "A" * (((25 * 1024 * 1024 + 2) // 3) * 4 + 16)
    r_huge = client.post(
        "/api/underlays/import",
        json={"filename": "huge.png", "data_base64": huge_b64},
        headers=JSON_HEADERS,
    )
    assert r_huge.status_code == 403
