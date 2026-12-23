"""API boundaries not covered elsewhere: origins, static files, uploads with rollback, exports."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import ezdxf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from test_api import BASE_URL, JSON_HEADERS, _build_test_workspace

from scan2plan import api
from scan2plan.api import create_app
from scan2plan.svg_export import verify_svg
from scan2plan.models import Apartment


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return _build_test_workspace(tmp_path)[0]


@pytest.fixture
def client(workspace: Path) -> TestClient:
    return TestClient(create_app(workspace, port=8000), base_url=BASE_URL)


def _open(client: TestClient, path: str = "rect.json") -> str:
    response = client.post("/api/sessions", json={"relative_path": path}, headers=JSON_HEADERS)
    assert response.status_code == 201, response.text
    return str(response.json()["session_id"])


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 20), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _import(client: TestClient, **body: Any) -> Any:
    return client.post("/api/underlays/import", json=body, headers=JSON_HEADERS)


# ---------------------------------------------------------------------------
# Origins and hosts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "origin",
    [
        "",
        "ftp://localhost",
        "http://user:pw@localhost:5173",
        "http://localhost:5173/path",
        "http://localhost:5173?x=1",
        "http://localhost:0",
        "http://localhost:99999",
        "http://localhost.evil.example",
        "http://192.168.1.10:5173",
    ],
)
def test_custom_origin_must_be_a_plain_loopback_address(workspace: Path, origin: str) -> None:
    with pytest.raises(ValueError):
        create_app(workspace, allowed_origins=[origin])


def test_custom_origins_replace_the_defaults(workspace: Path) -> None:
    with pytest.raises(ValueError):
        create_app(workspace, allowed_origins=[])
    app = create_app(workspace, port=8000, allowed_origins=["http://[::1]:9000/", "http://localhost"])
    client = TestClient(app, base_url=BASE_URL)
    for origin, status in (("http://[::1]:9000", 200), ("http://localhost", 200), ("http://localhost:5173", 403)):
        assert client.get("/api/projects", headers={"Origin": origin}).status_code == status


@pytest.mark.parametrize("host", ["127.0.0.1:0", "127.0.0.1:08000", "127.0.0.1:70000", "127.0.0.1.evil.example"])
def test_malformed_host_header_is_refused(client: TestClient, host: str) -> None:
    assert client.get("/api/health", headers={"Host": host}).status_code == 403


@pytest.mark.parametrize("origin", ["null", "http://localhost:abc", "http://a@127.0.0.1:8000", "file:///x"])
def test_malformed_origin_header_is_refused(client: TestClient, origin: str) -> None:
    assert client.get("/api/projects", headers={"Origin": origin}).status_code == 403


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def test_history_and_apply_conflicts(client: TestClient) -> None:
    sid = _open(client)
    for action in ("undo", "redo"):
        assert client.post(f"/api/sessions/{sid}/{action}", headers=JSON_HEADERS).status_code == 409
    empty = client.post(f"/api/sessions/{sid}/apply", json={}, headers=JSON_HEADERS)
    assert 400 <= empty.status_code < 500 and "preview_id" in empty.text
    assert client.get(f"/api/sessions/{sid}").json()["summary"]["current_revision"] == 0


def test_project_with_a_dangling_wall_face_opens_for_inspection(client: TestClient, workspace: Path) -> None:
    source = Path(__file__).resolve().parent.parent / "examples" / "apartment_multi_room.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    next(w for w in data["walls"] if w["id"] == "wall_shared_001")["face_segment_ids"][1] = "ghost"
    (workspace / "damaged.json").write_text(json.dumps(data), encoding="utf-8")
    sid = _open(client, "damaged.json")
    report = client.get(f"/api/sessions/{sid}/validation").json()
    assert report["is_valid"] is False
    assert "MISSING_SEGMENT_REFERENCE" in {issue["code"] for issue in report["issues"]}


def test_closed_session_is_gone(client: TestClient) -> None:
    sid = _open(client)
    assert client.delete(f"/api/sessions/{sid}", headers=JSON_HEADERS).status_code == 204
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert client.delete(f"/api/sessions/{sid}", headers=JSON_HEADERS).status_code == 404


def test_invalid_model_cannot_be_saved_as_a_new_file(client: TestClient, workspace: Path) -> None:
    sid = _open(client, "invalid.json")
    before = _files(workspace)
    response = client.post(f"/api/sessions/{sid}/save-as", json={"relative_path": "copy.json"}, headers=JSON_HEADERS)
    assert response.status_code == 422 and _files(workspace) == before


def test_export_by_post_and_bad_scale(client: TestClient, workspace: Path, tmp_path: Path) -> None:
    sid = _open(client)
    url = f"/api/sessions/{sid}/export"
    response = client.post(url, json={"format": "svg"}, headers=JSON_HEADERS)
    assert response.status_code == 200 and "attachment" in response.headers["content-disposition"]
    exported = tmp_path / "plan.svg"
    exported.write_bytes(response.content)
    apartment = Apartment.model_validate_json((workspace / "rect.json").read_text(encoding="utf-8"))
    assert verify_svg(exported, apartment).is_valid

    assert client.post(url, json={"format": "pdf", "scale": 75}, headers=JSON_HEADERS).status_code == 422
    bad = client.get(f"{url}/pdf", params={"scale": 75})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "INVALID_PDF_SCALE"


# ---------------------------------------------------------------------------
# Underlays
# ---------------------------------------------------------------------------

def test_rejected_import_leaves_no_files(client: TestClient, workspace: Path) -> None:
    (workspace / "plan.txt").write_text("x", encoding="utf-8")
    (workspace / "plan.dwg").write_bytes(b"AC1032")
    before = _files(workspace)
    encoded = base64.b64encode(_png()).decode()
    for body in (
        {"relative_path": "plan.txt"},
        {"relative_path": "plan.dwg"},
        {"relative_path": "missing.png"},
        {"relative_path": "plan.txt", "filename": "a.png", "data_base64": encoded},
        {"filename": "a.png"},
        {"filename": "a.png", "data_base64": "%%%"},
        {"filename": "a.png", "data_base64": base64.b64encode(b"not an image").decode()},
        {"filename": "a.pdf", "data_base64": base64.b64encode(b"%PDF-1.4 broken").decode()},
        {},
    ):
        response = _import(client, **body)
        assert 400 <= response.status_code < 500, (body, response.text)
        assert str(workspace) not in response.text
        assert _files(workspace) == before, body


def test_failed_repeat_import_keeps_the_existing_upload(client: TestClient, workspace: Path) -> None:
    encoded = base64.b64encode(_png()).decode()
    first = _import(client, filename="plan.png", data_base64=encoded)
    assert first.status_code == 200
    source = first.json()["underlay"]["source_path"]
    failed = _import(client, filename="plan.png", data_base64=encoded, underlay_id="x", dxf_units="parsec", pdf_page=0)
    assert failed.status_code == 422
    assert (workspace / source).read_bytes() == _png()


def test_long_dxf_preview_is_cut_and_marked(
    client: TestClient, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    for y in range(5):
        doc.modelspace().add_line((0, y * 100), (1000, y * 100))
    doc.saveas(workspace / "plan.dxf")
    monkeypatch.setattr(api, "MAX_DXF_PREVIEW_SEGMENTS", 3)
    body = _import(client, relative_path="plan.dxf").json()
    assert (len(body["dxf_segments"]), body["dxf_segment_count"], body["dxf_segments_truncated"]) == (3, 5, True)


def test_preview_serves_only_raster_images(client: TestClient, workspace: Path) -> None:
    (workspace / "plan.png").write_bytes(_png())
    ok = client.get("/api/underlays/preview", params={"path": "plan.png"})
    assert ok.status_code == 200 and ok.content.startswith(b"\x89PNG")
    denied = client.get("/api/underlays/preview", params={"path": "rect.json"})
    assert denied.status_code == 422 and denied.json()["error"]["code"] == "UNDERLAY_NOT_RASTER"


def test_session_without_underlay_has_no_image(client: TestClient) -> None:
    response = client.get(f"/api/sessions/{_open(client)}/underlay/image")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Built interface
# ---------------------------------------------------------------------------

def test_built_interface_is_served_without_leaving_its_folder(workspace: Path, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<title>Scan2Plan</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (dist / "leak.txt").symlink_to(workspace / "rect.json")
    client = TestClient(create_app(workspace, port=8000, frontend_dist=dist), base_url=BASE_URL)

    assert client.get("/assets/app.js").text == "console.log(1)"
    for route in ("/", "/projekt/1", "/assets"):  # client-side routes fall back to index.html
        assert "Scan2Plan" in client.get(route).text
    unknown = client.get("/api/unknown")
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "NOT_FOUND"
    for route in ("/leak.txt", "/%2e%2e/secret", "/a%5Cb"):
        response = client.get(route)
        assert response.status_code == 403, route
        assert "project_id" not in response.text


def test_missing_built_interface(workspace: Path, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    client = TestClient(create_app(workspace, port=8000, frontend_dist=dist), base_url=BASE_URL)
    response = client.get("/")
    assert response.status_code == 404 and response.json()["error"]["code"] == "FRONTEND_NOT_BUILT"


def test_numbers_cannot_be_booleans(client: TestClient) -> None:
    sid = _open(client)
    operation = {"operation": "move_vertex", "vertex_id": "v1", "new_x": True, "new_y": 0}
    response = client.post(f"/api/sessions/{sid}/apply", content=json.dumps({"operation": operation}), headers=JSON_HEADERS)
    assert response.status_code == 422
