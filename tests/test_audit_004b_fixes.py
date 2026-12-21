"""TDD RED -> GREEN regression tests for all 17 findings from TASK 004B QA/security audit."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from scan2plan.api import create_app
from scan2plan.models import (
    Apartment,
    PointUV,
    UnderlayCalibration,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
)
from scan2plan.workspace import WorkspaceSecurityError, WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"
BASE_URL = "http://127.0.0.1:8000"
JSON_HEADERS = {"Content-Type": "application/json", "X-Scan2Plan-Client": "local-editor"}


def _seed(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy2(EXAMPLES_DIR / "apartment_multi_room.json", ws / "multi.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", ws / "rect.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    (outside / "secret.txt").write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")
    return ws, outside


def test_c1_validation_error_handlers_never_crash_500_on_nan_bool_blank_or_bad_ct(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)
    sid = client.post("/api/sessions", json={"relative_path": "rect.json"}, headers=JSON_HEADERS).json()["session_id"]

    # NaN / Inf / bool / blank NonBlankStr in preview and apply MUST return 422 JSON, never 500
    bad_bodies = [
        '{"operation":"move_vertex","vertex_id":"v1","new_x":NaN,"new_y":0.0,"expected_revision":0}',
        '{"operation":"move_vertex","vertex_id":"v1","new_x":Infinity,"new_y":0.0,"expected_revision":0}',
        '{"operation":"move_vertex","vertex_id":"v1","new_x":true,"new_y":0.0,"expected_revision":0}',
        '{"operation":"move_vertex","vertex_id":"   ","new_x":1.0,"new_y":0.0,"expected_revision":0}',
    ]
    for raw in bad_bodies:
        r_p = client.post(f"/api/sessions/{sid}/preview", content=raw, headers=JSON_HEADERS)
        assert r_p.status_code == 422, r_p.text
        assert r_p.json()["error"]["code"] == "VALIDATION_ERROR"

        r_a = client.post(
            f"/api/sessions/{sid}/apply",
            content=f'{{"operation":{raw}}}',
            headers=JSON_HEADERS,
        )
        assert r_a.status_code == 422, r_a.text

    # Blank relative_path -> 422, not 500
    r_blank = client.post("/api/sessions", json={"relative_path": "   "}, headers=JSON_HEADERS)
    assert r_blank.status_code == 422

    # Malformed Content-Type application/jsonx -> 415, not 500
    r_ct = client.post(
        "/api/sessions",
        content='{"relative_path":"rect.json"}',
        headers={"Content-Type": "application/jsonx"},
    )
    assert r_ct.status_code == 415


def test_h1_spa_blocks_symlink_index_html_escape(tmp_path: Path) -> None:
    ws, outside = _seed(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").symlink_to(outside / "secret.txt")

    client = TestClient(create_app(ws, port=8000, frontend_dist=dist), base_url=BASE_URL)
    r_root = client.get("/")
    assert r_root.status_code in (403, 404)
    assert "TOP_SECRET_OUTSIDE" not in r_root.text
    r_sub = client.get("/missing_route")
    assert r_sub.status_code in (403, 404)
    assert "TOP_SECRET_OUTSIDE" not in r_sub.text


def test_h2_m1_m5_l4_l5_underlay_subdir_export_cmyk_no_host_leak_and_save_as(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    proj_dir = ws / "projects"
    assets_dir = proj_dir / "assets"
    sibling_imgs = ws / "images"
    assets_dir.mkdir(parents=True)
    sibling_imgs.mkdir()

    # Valid PNG inside nested assets/ subdir
    png_file = assets_dir / "plan.png"
    Image.new("RGB", (400, 300), color=(255, 255, 255)).save(png_file, format="PNG")
    # Valid CMYK JPEG inside sibling images/
    cmyk_jpg = sibling_imgs / "cmyk_scan.jpg"
    Image.new("CMYK", (400, 300), color=(0, 0, 0, 0)).save(cmyk_jpg, format="JPEG")
    # Corrupt image
    corrupt_png = assets_dir / "corrupt.png"
    corrupt_png.write_bytes(b"NOT_A_PNG_FILE")

    base_apt = Apartment.model_validate_json((ws / "rect.json").read_text(encoding="utf-8"))
    cal_img = UnderlayCalibration(
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        reference_point_a=PointUV(u=0.0, v=300.0),
        reference_point_b=PointUV(u=400.0, v=300.0),
        known_distance_m=4.0,
        meters_per_unit=0.01,
        origin_underlay=PointUV(u=0.0, v=300.0),
        y_axis_inverted=True,
    )

    # 1. Nested assets/plan.png -> export/svg?include_underlay=true MUST return 200 (H-2)
    apt_nested = base_apt.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="u_nested",
                source_path="assets/plan.png",
                source_format=UnderlayFormat.PNG,
                source_sha256="a" * 64,
                coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
                width_units=400.0,
                height_units=300.0,
                calibration=cal_img,
            ),
        }
    )
    (proj_dir / "nested.json").write_text(apt_nested.model_dump_json(indent=2), encoding="utf-8")

    # 2. Sibling ../images/cmyk_scan.jpg -> works before AND after save-as to root (M-5, L-4)
    apt_cmyk = base_apt.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="u_cmyk",
                source_path="../images/cmyk_scan.jpg",
                source_format=UnderlayFormat.JPG,
                source_sha256="b" * 64,
                coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
                width_units=400.0,
                height_units=300.0,
                calibration=cal_img,
            ),
        }
    )
    (proj_dir / "cmyk.json").write_text(apt_cmyk.model_dump_json(indent=2), encoding="utf-8")

    # 3. Corrupt image -> 422 without leaking host absolute path (H-2, M-1)
    apt_bad = apt_nested.model_copy(
        update={"underlay": apt_nested.underlay.model_copy(update={"source_path": "assets/corrupt.png"})}
    )
    (proj_dir / "corrupt.json").write_text(apt_bad.model_dump_json(indent=2), encoding="utf-8")

    # 4. Uncalibrated PDF without render_image_path -> /underlay/image returns 422 UNDERLAY_NOT_RASTER (M-1)
    #    and export/svg?include_underlay=true returns 200 without 404 (L-5)
    apt_pdf_uncal = base_apt.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="u_pdf_uncal",
                source_path="missing_plan.pdf",
                source_format=UnderlayFormat.PDF,
                source_sha256="c" * 64,
                coordinate_space=UnderlayCoordinateSpace.PDF_PT,
                width_units=595.0,
                height_units=842.0,
                pdf_page=1,
                pdf_page_count=1,
                pdf_page_width_pt=595.0,
                pdf_page_height_pt=842.0,
                calibration=None,
            ),
        }
    )
    (proj_dir / "pdf_uncal.json").write_text(apt_pdf_uncal.model_dump_json(indent=2), encoding="utf-8")

    # 5. Calibrated PDF_PT without render_image_path -> export/svg?include_underlay=true returns 422, not 500 (H-2)
    cal_pt = cal_img.model_copy(update={"coordinate_space": UnderlayCoordinateSpace.PDF_PT})
    apt_pdf_cal = apt_pdf_uncal.model_copy(
        update={"underlay": apt_pdf_uncal.underlay.model_copy(update={"calibration": cal_pt})}
    )
    (proj_dir / "pdf_cal.json").write_text(apt_pdf_cal.model_dump_json(indent=2), encoding="utf-8")

    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)

    s_nested = client.post("/api/sessions", json={"relative_path": "projects/nested.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_svg_n = client.get(f"/api/sessions/{s_nested}/export/svg?include_underlay=true")
    assert r_svg_n.status_code == 200, r_svg_n.text
    assert b"data:image/png;base64," in r_svg_n.content

    s_cmyk = client.post("/api/sessions", json={"relative_path": "projects/cmyk.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_img_c = client.get(f"/api/sessions/{s_cmyk}/underlay/image")
    assert r_img_c.status_code == 200, r_img_c.text
    assert r_img_c.content.startswith(b"\x89PNG")
    # Save-as to workspace root -> relative ../images/cmyk_scan.jpg must still resolve via fallback_base_dir (M-5)
    r_sa = client.post(
        f"/api/sessions/{s_cmyk}/save-as",
        json={"relative_path": "cmyk_at_root.json", "overwrite": False},
        headers=JSON_HEADERS,
    )
    assert r_sa.status_code == 200
    assert client.get(f"/api/sessions/{s_cmyk}/underlay/image").status_code == 200
    assert client.get(f"/api/sessions/{s_cmyk}/export/svg?include_underlay=true").status_code == 200

    s_bad = client.post("/api/sessions", json={"relative_path": "projects/corrupt.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_bad_img = client.get(f"/api/sessions/{s_bad}/underlay/image")
    assert r_bad_img.status_code == 422
    assert str(tmp_path) not in r_bad_img.text
    r_bad_svg = client.get(f"/api/sessions/{s_bad}/export/svg?include_underlay=true")
    assert r_bad_svg.status_code == 422
    assert str(tmp_path) not in r_bad_svg.text

    s_pu = client.post("/api/sessions", json={"relative_path": "projects/pdf_uncal.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_pu_img = client.get(f"/api/sessions/{s_pu}/underlay/image")
    assert r_pu_img.status_code == 422
    assert r_pu_img.json()["error"]["code"] == "UNDERLAY_NOT_RASTER"
    assert client.get(f"/api/sessions/{s_pu}/export/svg?include_underlay=true").status_code == 200

    s_pc = client.post("/api/sessions", json={"relative_path": "projects/pdf_cal.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_pc_svg = client.get(f"/api/sessions/{s_pc}/export/svg?include_underlay=true")
    assert r_pc_svg.status_code == 422
    assert r_pc_svg.json()["error"]["code"] == "UNDERLAY_NOT_RASTER"


def test_h3_h4_m2_m7_strict_projects_apply_revision_transactional_sessions_and_model_invalid_code(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    client = TestClient(create_app(ws, port=8000, max_sessions=2), base_url=BASE_URL, raise_server_exceptions=False)

    rect_raw = Apartment.model_validate_json((ws / "rect.json").read_text(encoding="utf-8")).model_dump(mode="json")

    # H-3: bool coordinate and NaN in underlay.pdf_dpi rejected with 422, no file created
    bad_bool = dict(rect_raw)
    bad_bool["vertices"] = [{**rect_raw["vertices"][0], "x": True}, *rect_raw["vertices"][1:]]
    r_bool = client.post(
        "/api/projects",
        json={"relative_path": "bool_bad.json", "apartment": bad_bool},
        headers=JSON_HEADERS,
    )
    assert r_bool.status_code == 422
    assert not (ws / "bool_bad.json").exists()

    nan_payload = (
        '{"relative_path":"nan_dpi.json","apartment":'
        + Apartment.model_validate(
            {
                **rect_raw,
                "schema_version": "1.2",
                "underlay": {
                    "id": "u1",
                    "source_path": "p.pdf",
                    "source_format": "pdf",
                    "source_sha256": "a" * 64,
                    "coordinate_space": "pdf_pt",
                    "width_units": 595.0,
                    "height_units": 842.0,
                    "pdf_page": 1,
                    "pdf_page_count": 1,
                    "pdf_page_width_pt": 595.0,
                    "pdf_page_height_pt": 842.0,
                },
            }
        )
        .model_dump_json()
        .replace('"pdf_dpi":null', '"pdf_dpi":NaN')
        + "}"
    )
    r_nan = client.post("/api/projects", content=nan_payload, headers=JSON_HEADERS)
    assert r_nan.status_code == 422
    assert not (ws / "nan_dpi.json").exists()

    # H-4: POST /apply without expected_revision AND without preview_id rejected with 422
    s1 = client.post("/api/sessions", json={"relative_path": "rect.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_no_rev = client.post(
        f"/api/sessions/{s1}/apply",
        json={"operation": {"operation": "move_vertex", "vertex_id": "v1", "new_x": 0.1, "new_y": 0.0}},
        headers=JSON_HEADERS,
    )
    assert r_no_rev.status_code == 422

    # M-2: Fill max_sessions=2 with dirty sessions -> POST /api/projects returns 409 WITHOUT writing orphan file
    client.post(
        f"/api/sessions/{s1}/apply",
        json={"operation": {"operation": "move_vertex", "vertex_id": "v1", "new_x": 0.1, "new_y": 0.0, "expected_revision": 0}},
        headers=JSON_HEADERS,
    )
    s2 = client.post("/api/sessions", json={"relative_path": "multi.json"}, headers=JSON_HEADERS).json()["session_id"]
    client.post(
        f"/api/sessions/{s2}/apply",
        json={"operation": {"operation": "update_room", "room_id": "room_salon", "name": "Salon 2", "expected_revision": 0}},
        headers=JSON_HEADERS,
    )
    r_full = client.post(
        "/api/projects",
        json={"relative_path": "orphan_dirty.json", "apartment": rect_raw, "open_session": True},
        headers=JSON_HEADERS,
    )
    assert r_full.status_code == 409
    assert r_full.json()["error"]["code"] == "MAX_SESSIONS_REACHED"
    assert not (ws / "orphan_dirty.json").exists()

    # M-7: invalid model on non-export endpoints returns MODEL_INVALID, not EXPORT_BLOCKED
    client.delete(f"/api/sessions/{s2}", headers=JSON_HEADERS)
    s_inv = client.post("/api/sessions", json={"relative_path": "invalid.json"}, headers=JSON_HEADERS).json()["session_id"]
    r_m = client.get(f"/api/sessions/{s_inv}/metrics")
    assert r_m.status_code == 422
    assert r_m.json()["error"]["code"] == "MODEL_INVALID"
    r_sv = client.post(f"/api/sessions/{s_inv}/save", json={}, headers=JSON_HEADERS)
    assert r_sv.status_code == 422
    assert r_sv.json()["error"]["code"] == "MODEL_INVALID"


def test_m3_m4_m6_l1_l2_l3_host_referer_corp_io_errors_symlinks_and_config(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    # L-3: invalid ports and origins rejected at startup
    for bad_port in (0, -1, 70000, True):
        with pytest.raises(ValueError):
            create_app(ws, port=bad_port)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        create_app(ws, allowed_origins=["http://user:pass@localhost:5173"])
    app_upper = create_app(ws, allowed_origins=["http://LOCALHOST:5173"])
    c_up = TestClient(app_upper, base_url=BASE_URL)
    assert c_up.get("/api/health", headers={"Origin": "http://localhost:5173"}).status_code == 200

    # L-1: internal symlink does not duplicate project in list_projects
    (ws / "alias_rect.json").symlink_to(ws / "rect.json")
    store = WorkspaceStore(ws)
    listed = [p.relative_path for p in store.list_projects()]
    assert listed.count("rect.json") == 1

    # L-2: newline before strip, trailing slash, backslash/drive in underlay
    with pytest.raises(WorkspaceSecurityError):
        store.resolve_workspace_path("rect.json\n", require_json=True)
    with pytest.raises(WorkspaceSecurityError):
        store.resolve_workspace_path("rect.json/", require_json=True)
    with pytest.raises(WorkspaceSecurityError):
        store.resolve_underlay_asset("..\\outside\\secret.png", project_file=ws / "rect.json")
    with pytest.raises(WorkspaceSecurityError):
        store.resolve_underlay_asset("C:\\Windows\\a.png", project_file=ws / "rect.json")

    client = TestClient(create_app(ws, port=8000), base_url=BASE_URL, raise_server_exceptions=False)

    # M-3: malformed loopback Host headers rejected with 403
    for bad_host in ("[::1]evil.com", "127.0.0.1:8000@evil.com", "127.0.0.1:notaport", "localhost:999999"):
        r_h = client.get("/api/health", headers={"Host": bad_host})
        assert r_h.status_code == 403, f"Host {bad_host!r} was not blocked"

    # M-4: foreign Referer blocked on GET /api/* AND Cross-Origin-Resource-Policy set
    r_ok = client.get("/api/projects")
    assert r_ok.status_code == 200
    assert r_ok.headers.get("cross-origin-resource-policy") == "same-site"
    r_ref = client.get("/api/projects", headers={"Referer": "https://evil.example/steal"})
    assert r_ref.status_code == 403
    assert r_ref.json()["error"]["code"] == "FORBIDDEN_REFERER"

    # M-6: parent path is existing file & overly long filename -> controlled 403/422, NEVER 500
    rect_raw = Apartment.model_validate_json((ws / "rect.json").read_text(encoding="utf-8")).model_dump(mode="json")
    r_parent_file = client.post(
        "/api/projects",
        json={"relative_path": "rect.json/child.json", "apartment": rect_raw},
        headers=JSON_HEADERS,
    )
    assert r_parent_file.status_code in (403, 422)
    r_long = client.post(
        "/api/projects",
        json={"relative_path": ("a" * 300) + ".json", "apartment": rect_raw},
        headers=JSON_HEADERS,
    )
    assert r_long.status_code in (403, 422)
    assert str(tmp_path) not in r_long.text


def test_h3_n1_n2_string_nan_symlink_loop_and_origin_path(tmp_path: Path) -> None:
    ws, _ = _seed(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    # N-1: symlink loops inside workspace and frontend_dist must NOT crash 500
    (ws / "wloop_a.json").symlink_to(ws / "wloop_b.json")
    (ws / "wloop_b.json").symlink_to(ws / "wloop_a.json")
    (dist / "loop_a").symlink_to(dist / "loop_b")
    (dist / "loop_b").symlink_to(dist / "loop_a")

    client = TestClient(
        create_app(ws, port=8000, frontend_dist=dist),
        base_url=BASE_URL,
        raise_server_exceptions=False,
    )

    # H-3 string bypass: "NaN", "Infinity", "-Infinity", "1e999" in numeric fields -> 422 VALIDATION_ERROR, no file created
    rect_raw = Apartment.model_validate_json((ws / "rect.json").read_text(encoding="utf-8")).model_dump(mode="json")
    for idx, bad_val in enumerate(("NaN", "Infinity", "-Infinity", "1e999")):
        fname = f"str_nan_{idx}.json"
        apt_with_underlay = {
            **rect_raw,
            "schema_version": "1.2",
            "underlay": {
                "id": "u1",
                "source_path": "p.pdf",
                "render_image_path": "p.png",
                "source_format": "pdf",
                "source_sha256": "a" * 64,
                "coordinate_space": "image_px",
                "width_units": 595.0,
                "height_units": 842.0,
                "pdf_page": 1,
                "pdf_page_count": 1,
                "pdf_page_width_pt": 595.0,
                "pdf_page_height_pt": 842.0,
                "pdf_dpi": bad_val,
            },
        }
        r = client.post(
            "/api/projects",
            json={"relative_path": fname, "apartment": apt_with_underlay},
            headers=JSON_HEADERS,
        )
        assert r.status_code == 422, f"{bad_val!r} unexpectedly returned {r.status_code}: {r.text}"
        assert r.json()["error"]["code"] == "VALIDATION_ERROR", r.text
        assert not (ws / fname).exists()

    # N-1 workspace symlink loop -> 403/422, never 500, no host path leak
    r_wloop = client.post("/api/sessions", json={"relative_path": "wloop_a.json"}, headers=JSON_HEADERS)
    assert r_wloop.status_code in (403, 422), r_wloop.text
    assert str(tmp_path) not in r_wloop.text

    # N-1 frontend_dist symlink loop -> 403, never 500
    r_dloop = client.get("/loop_a")
    assert r_dloop.status_code == 403, r_dloop.text
    assert str(tmp_path) not in r_dloop.text

    # N-2 Origin header with path / query / fragment -> 403 FORBIDDEN_ORIGIN
    for bad_origin in (
        "http://127.0.0.1:8000/evil",
        "http://127.0.0.1:8000?a=1",
        "http://127.0.0.1:8000#frag",
    ):
        r_org = client.get("/api/health", headers={"Origin": bad_origin})
        assert r_org.status_code == 403, f"Origin {bad_origin!r} returned {r_org.status_code}"
        assert r_org.json()["error"]["code"] == "FORBIDDEN_ORIGIN"

    # Referer with path still allowed when origin matches
    r_ref_ok = client.get("/api/health", headers={"Referer": "http://127.0.0.1:8000/editor/1"})
    assert r_ref_ok.status_code == 200
