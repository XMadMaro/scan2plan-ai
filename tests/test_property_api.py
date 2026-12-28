"""TASK 008C tests: /api/catalog FastAPI router, documents, offline/opt-in geoportal, and security."""

from __future__ import annotations

import base64
import io
import json
import shutil
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from scan2plan.api import _decode_base64_upload, create_app
from scan2plan.geoportal import (
    GeoportalError,
    GeoportalNetworkDisabledError,
    GeoportalResponseError,
    GeoportalSecurityError,
)
from scan2plan.property_api import create_property_router
from scan2plan.property_models import (
    GEOPORTAL_DISCLAIMER_PL,
    PropertyCatalogError,
    PropertyConflictError,
    PropertyNotFoundError,
    PropertySecurityError,
)
from scan2plan.workspace import WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
JSON_HEADERS = {"Content-Type": "application/json", "X-Scan2Plan-Client": "test"}


class _FakeResp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._buf = io.BytesIO(body)

    def getheader(self, _name: str) -> str | None:
        return None

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)


class _FakeConn:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp

    def request(self, _method: str, _target: str, headers: dict[str, str] | None = None) -> None:
        return None

    def getresponse(self) -> _FakeResp:
        return self._resp

    def close(self) -> None:
        return None


def _make_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 100, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _make_pdf() -> bytes:
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _setup_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "salon.json")
    return ws


def test_catalog_crud_search_link_documents_backup_and_cascade(tmp_path: Path) -> None:
    ws = _setup_ws(tmp_path)
    app = create_app(ws)
    client = TestClient(app, base_url="http://127.0.0.1:8000")

    # 1. Create building & unit + preserve None fields
    rb = client.post(
        "/api/catalog/buildings",
        json={"building_id": "bld_1", "name": "Kamienica Łódź", "city": "Łódź"},
        headers=JSON_HEADERS,
    )
    assert rb.status_code == 201, rb.text
    assert rb.json()["year_built"] is None

    ru = client.post(
        "/api/catalog/units",
        json={"unit_id": "u_1", "building_id": "bld_1", "label": "Lokal żółty 4", "tags": ["kamienica"]},
        headers=JSON_HEADERS,
    )
    assert ru.status_code == 201, ru.text

    # Update building & unit
    assert client.patch("/api/catalog/buildings/bld_1", json={"floors_count": 4}, headers=JSON_HEADERS).status_code == 200
    assert client.patch("/api/catalog/units/u_1", json={"unit_number": "4A"}, headers=JSON_HEADERS).status_code == 200

    # 2. Reindex & link inventory file
    rr = client.post("/api/catalog/reindex", headers=JSON_HEADERS)
    assert rr.status_code == 200
    assert rr.json()["inventory_file_count"] == 1
    assert client.post(
        "/api/catalog/inventory-files/link",
        json={"relative_path": "salon.json", "unit_id": "u_1"},
        headers=JSON_HEADERS,
    ).status_code == 200
    assert len(client.get("/api/catalog/inventory-files?unit_id=u_1").json()) == 1

    # 3. Polish diacritic search (`lodz`, `zolty`)
    sr = client.get("/api/catalog/search?q=lodz")
    assert sr.status_code == 200
    assert any(i["entity_id"] == "bld_1" for i in sr.json()["items"])
    sr2 = client.get("/api/catalog/search?q=zolty&kind=unit")
    assert sr2.status_code == 200
    assert any(i["entity_id"] == "u_1" for i in sr2.json()["items"])

    # 4. Document upload, list, download (nosniff + attachment), and bad owner 404
    pdf_b64 = base64.b64encode(_make_pdf()).decode("ascii")
    rd = client.post(
        "/api/catalog/documents",
        json={
            "owner_kind": "unit",
            "owner_id": "u_1",
            "title": "Protokół zdawczy",
            "category": "protocol",
            "filename": "protokol.pdf",
            "data_base64": pdf_b64,
        },
        headers=JSON_HEADERS,
    )
    assert rd.status_code == 201, rd.text
    doc_id = rd.json()["document_id"]
    dl = client.get(f"/api/catalog/documents/{doc_id}/file")
    assert dl.status_code == 200
    assert dl.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in dl.headers["content-disposition"]
    assert dl.content.startswith(b"%PDF-")

    assert client.post(
        "/api/catalog/documents",
        json={
            "owner_kind": "unit",
            "owner_id": "missing_u",
            "title": "Bad",
            "filename": "a.pdf",
            "data_base64": pdf_b64,
        },
        headers=JSON_HEADERS,
    ).status_code == 404

    # 5. Offline context import (GeoJSON EPSG:2180), north angle update, asset download
    gj = {
        "type": "Polygon",
        "crs": {"type": "name", "properties": {"name": "EPSG:2180"}},
        "coordinates": [[[637400, 485900], [637420, 485900], [637420, 485920], [637400, 485920], [637400, 485900]]],
    }
    rc = client.post(
        "/api/catalog/contexts/import",
        json={
            "owner_kind": "building",
            "owner_id": "bld_1",
            "filename": "dzialka.geojson",
            "data_base64": base64.b64encode(json.dumps(gj).encode("utf-8")).decode("ascii"),
            "parcel_teryt_id": "146501_1.0001.1/2",
        },
        headers=JSON_HEADERS,
    )
    assert rc.status_code == 201, rc.text
    ctx_id = rc.json()["context_id"]
    assert rc.json()["verification_status"] == "unverified"
    assert rc.json()["disclaimer_pl"] == GEOPORTAL_DISCLAIMER_PL

    rn = client.patch(
        f"/api/catalog/contexts/{ctx_id}/north-angle",
        json={"north_angle_deg": 12.5},
        headers=JSON_HEADERS,
    )
    assert rn.status_code == 200
    assert rn.json()["north_angle_deg"] == 12.5

    asset = client.get(f"/api/catalog/contexts/{ctx_id}/asset")
    assert asset.status_code == 200
    assert asset.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in asset.headers["content-disposition"]

    # 6. Backup export & import into fresh workspace
    bk = client.get("/api/catalog/backup")
    assert bk.status_code == 200
    assert bk.headers["x-content-type-options"] == "nosniff"
    bk_json = bk.json()

    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    c2 = TestClient(create_app(ws2), base_url="http://127.0.0.1:8000")
    ri = c2.post(
        "/api/catalog/backup/import",
        json={"payload": bk_json, "overwrite_existing": False},
        headers=JSON_HEADERS,
    )
    assert ri.status_code == 200, ri.text
    assert ri.json()["building_count"] == 1
    assert ri.json()["unit_count"] == 1
    assert ri.json()["site_context_count"] == 1

    # 7. Delete building blocked without force=true, succeeds with force=true and removes files
    assert client.delete("/api/catalog/buildings/bld_1", headers=JSON_HEADERS).status_code == 409
    assert client.delete("/api/catalog/buildings/bld_1?force=true", headers=JSON_HEADERS).status_code == 200
    assert client.get("/api/catalog/buildings/bld_1").status_code == 404
    assert client.get(f"/api/catalog/documents/{doc_id}").status_code == 404


def test_catalog_security_network_disabled_and_host_csrf(tmp_path: Path) -> None:
    ws = _setup_ws(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    client.post("/api/catalog/buildings", json={"building_id": "b1", "name": "Test"}, headers=JSON_HEADERS)

    # Default allow_network=False MUST return 403 NETWORK_DISABLED on both fetch endpoints.
    ru = client.post(
        "/api/catalog/contexts/fetch-uldk",
        json={"owner_kind": "building", "owner_id": "b1", "mode": "by_id", "teryt_id": "146501_1.0001.1/2"},
        headers=JSON_HEADERS,
    )
    assert ru.status_code == 403
    assert ru.json()["error"]["code"] == "NETWORK_DISABLED"

    ro = client.post(
        "/api/catalog/contexts/fetch-orthophoto",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "bbox_epsg2180": [637400.0, 485900.0, 637500.0, 486000.0],
        },
        headers=JSON_HEADERS,
    )
    assert ro.status_code == 403
    assert ro.json()["error"]["code"] == "NETWORK_DISABLED"

    # Spoofed PNG magic bytes rejected with 403 INVALID_MAGIC_BYTES
    rb = client.post(
        "/api/catalog/contexts/import",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "filename": "spoof.png",
            "data_base64": base64.b64encode(b"not a png").decode("ascii"),
        },
        headers=JSON_HEADERS,
    )
    assert rb.status_code == 403

    # Foreign Host header blocked by middleware
    assert client.get("/api/catalog/stats", headers={"Host": "evil.example.com"}).status_code == 403

    # Unlink / list_projects never shows catalog/documents/context files
    assert [p["relative_path"] for p in client.get("/api/projects").json()["projects"]] == ["salon.json"]


def test_catalog_fetch_uldk_and_ortho_with_injected_transport(tmp_path: Path) -> None:
    ws = _setup_ws(tmp_path)
    store = WorkspaceStore(ws)
    app = FastAPI()

    from fastapi.responses import JSONResponse

    for cls, status in (
        (PropertyNotFoundError, 404),
        (PropertyConflictError, 409),
        (PropertySecurityError, 403),
        (PropertyCatalogError, 422),
        (GeoportalNetworkDisabledError, 403),
        (GeoportalSecurityError, 403),
        (GeoportalResponseError, 502),
        (GeoportalError, 422),
    ):
        app.add_exception_handler(
            cls,
            lambda _r, exc, s=status: JSONResponse(status_code=s, content={"error": {"code": exc.code, "message": str(exc)}}),
        )

    uldk_body = b"0\n146501_1.0001.1/2|SRID=2180;POLYGON((637400 485900, 637420 485900, 637420 485920, 637400 485900))\n"
    png_body = _make_png()
    queue = [_FakeResp(200, uldk_body), _FakeResp(200, png_body)]

    def _fake_conn(_h: str, _ip: str, _t: float) -> Any:
        return _FakeConn(queue.pop(0))

    app.include_router(
        create_property_router(
            store=store,
            lock=threading.RLock(),
            decode_base64_upload=_decode_base64_upload,
            geoportal_resolver=lambda _h, _p: "91.223.135.1",
            geoportal_connector=_fake_conn,
        )
    )
    c = TestClient(app)
    assert c.post("/api/catalog/buildings", json={"building_id": "b1", "name": "Test"}).status_code == 201

    ru = c.post(
        "/api/catalog/contexts/fetch-uldk",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "mode": "by_id",
            "teryt_id": "146501_1.0001.1/2",
            "allow_network": True,
        },
    )
    assert ru.status_code == 201, ru.text
    assert ru.json()["verification_status"] == "unverified"
    assert ru.json()["source_kind"] == "uldk"

    ro = c.post(
        "/api/catalog/contexts/fetch-orthophoto",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "bbox_epsg2180": [637400.0, 485900.0, 637500.0, 486000.0],
            "width_px": 64,
            "height_px": 64,
            "allow_network": True,
        },
    )
    assert ro.status_code == 201, ro.text
    ctx_id = ro.json()["context_id"]
    img = c.get(f"/api/catalog/contexts/{ctx_id}/asset")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"
    assert img.headers["x-content-type-options"] == "nosniff"


def test_catalog_audit_regressions_security_cors_and_conflicts(tmp_path: Path) -> None:
    ws = _setup_ws(tmp_path)
    app = create_app(ws)
    client = TestClient(app, base_url="http://127.0.0.1:8000")

    assert client.post(
        "/api/catalog/buildings",
        json={"building_id": "b1", "name": "Kamienica Test"},
        headers=JSON_HEADERS,
    ).status_code == 201

    # 1. CORS preflight allows PATCH
    preflight = client.options(
        "/api/catalog/buildings/b1",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "PATCH",
        },
    )
    assert preflight.status_code == 200, preflight.text
    assert "PATCH" in preflight.headers.get("access-control-allow-methods", "")

    # 2. Duplicate upload 409 MUST preserve existing document bytes on disk
    pdf1 = _make_pdf()
    pdf1_b64 = base64.b64encode(pdf1).decode("ascii")
    r_doc = client.post(
        "/api/catalog/documents",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "title": "Protokół źródłowy",
            "filename": "protokół;test.pdf",
            "content_type": "text/html",  # client spoofed MIME must be ignored
            "data_base64": pdf1_b64,
        },
        headers=JSON_HEADERS,
    )
    assert r_doc.status_code == 201, r_doc.text
    doc_data = r_doc.json()
    assert doc_data["content_type"] == "application/pdf"
    doc_path = ws / doc_data["relative_path"]
    assert doc_path.read_bytes() == pdf1

    # Download RFC 5987 Content-Disposition for Polish filename containing `;`
    dl = client.get(f"/api/catalog/documents/{doc_data['document_id']}/file")
    assert dl.status_code == 200
    cd = dl.headers["content-disposition"]
    assert "filename*=UTF-8''" in cd
    assert "protok%C3%B3%C5%82_test.pdf" in cd
    ascii_part = cd.split('filename="', 1)[1].split('"', 1)[0]
    assert ";" not in ascii_part

    # Second upload with same filename and DIFFERENT bytes -> 201 under distinct hash-prefixed path, original intact!
    pdf2 = _make_pdf() + b"\n% second revision\n"
    r_v2 = client.post(
        "/api/catalog/documents",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "title": "Wersja 2",
            "filename": "protokół;test.pdf",
            "data_base64": base64.b64encode(pdf2).decode("ascii"),
        },
        headers=JSON_HEADERS,
    )
    assert r_v2.status_code == 201, r_v2.text
    assert r_v2.json()["relative_path"] != doc_data["relative_path"]
    assert doc_path.read_bytes() == pdf1
    assert (ws / r_v2.json()["relative_path"]).read_bytes() == pdf2

    # 3. Duplicate upload with same filename and IDENTICAL bytes -> real 409 DOCUMENT_CONFLICT, existing file kept!
    r_dup = client.post(
        "/api/catalog/documents",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "title": "Ten sam plik",
            "filename": "protokół;test.pdf",
            "data_base64": pdf1_b64,
        },
        headers=JSON_HEADERS,
    )
    assert r_dup.status_code == 409, r_dup.text
    assert r_dup.json()["error"]["code"] == "DOCUMENT_CONFLICT"
    assert doc_path.exists() and doc_path.read_bytes() == pdf1
    store = WorkspaceStore(ws)

    # 4. Upload rejects dangerous extensions (.html, .svg)
    for bad_name in ("xss.html", "vector.svg"):
        r_bad = client.post(
            "/api/catalog/documents",
            json={
                "owner_kind": "building",
                "owner_id": "b1",
                "title": "Niebezpieczny",
                "filename": bad_name,
                "data_base64": base64.b64encode(b"<script>alert(1)</script>").decode("ascii"),
            },
            headers=JSON_HEADERS,
        )
        assert r_bad.status_code == 403, (bad_name, r_bad.text)

    # 5. Offline context import rejects spoofed source_kind="uldk"
    r_uldk_spoof = client.post(
        "/api/catalog/contexts/import",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "filename": "parcel.geojson",
            "source_kind": "uldk",
            "data_base64": base64.b64encode(b'{"type":"Point","coordinates":[0,0]}').decode("ascii"),
        },
        headers=JSON_HEADERS,
    )
    assert r_uldk_spoof.status_code == 422, r_uldk_spoof.text

    # 6. Strict bool/timeout validation & allow_network=False before owner lookup
    assert client.post(
        "/api/catalog/contexts/fetch-uldk",
        json={
            "owner_kind": "building",
            "owner_id": "missing_owner",
            "mode": "by_id",
            "teryt_id": "146501_1.0001.1/2",
            "allow_network": False,
        },
        headers=JSON_HEADERS,
    ).status_code == 403
    for bad_payload in (
        {"owner_kind": "building", "owner_id": "b1", "mode": "by_id", "teryt_id": "1", "allow_network": 1},
        {"owner_kind": "building", "owner_id": "b1", "mode": "by_id", "teryt_id": "1", "allow_network": "true"},
        {"owner_kind": "building", "owner_id": "b1", "mode": "by_id", "teryt_id": "1", "timeout_s": True},
    ):
        assert client.post(
            "/api/catalog/contexts/fetch-uldk", json=bad_payload, headers=JSON_HEADERS
        ).status_code == 422, bad_payload

    assert client.delete("/api/catalog/buildings/b1?force=yes", headers=JSON_HEADERS).status_code == 422

    # 7. Linking reserved directory file rejected with 403 RESERVED_DIRECTORY
    (ws / "dossiers").mkdir(exist_ok=True)
    (ws / "dossiers" / "fake.json").write_text("{}", encoding="utf-8")
    r_link = client.post(
        "/api/catalog/inventory-files/link",
        json={"relative_path": "dossiers/fake.json", "unit_id": "u_none"},
        headers=JSON_HEADERS,
    )
    assert r_link.status_code == 403, r_link.text
    assert r_link.json()["error"]["code"] == "RESERVED_DIRECTORY"

    # 8. Backup import rejects reserved inventory_links and document paths pointing outside documents/
    bk = client.get("/api/catalog/backup").json()
    bad_bk_doc = json.loads(json.dumps(bk))
    bad_bk_doc["documents"][0]["relative_path"] = "catalog/scan2plan.sqlite3"
    r_bk1 = client.post(
        "/api/catalog/backup/import",
        json={"payload": bad_bk_doc, "overwrite_existing": True},
        headers=JSON_HEADERS,
    )
    assert r_bk1.status_code == 403, r_bk1.text

    bad_bk_lnk = json.loads(json.dumps(bk))
    assert client.post(
        "/api/catalog/units",
        json={"unit_id": "u1", "building_id": "b1", "label": "L1"},
        headers=JSON_HEADERS,
    ).status_code == 201
    bad_bk_lnk["units"] = client.get("/api/catalog/units").json()
    bad_bk_lnk["inventory_links"] = [{"relative_path": "dossiers/fake.json", "unit_id": "u1"}]
    r_bk2 = client.post(
        "/api/catalog/backup/import",
        json={"payload": bad_bk_lnk, "overwrite_existing": True},
        headers=JSON_HEADERS,
    )
    assert r_bk2.status_code == 403, r_bk2.text
    assert store.catalog_db_path().is_file()


def test_catalog_corrupt_sqlite_returns_sanitized_500_json(tmp_path: Path) -> None:
    ws = _setup_ws(tmp_path)
    cat_dir = ws / "catalog"
    cat_dir.mkdir()
    (cat_dir / "scan2plan.sqlite3").write_bytes(b"not a valid sqlite database file" * 8)

    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    resp = client.get("/api/catalog/stats")
    assert resp.status_code == 500, resp.text
    body = resp.json()
    assert body["error"]["code"] == "CATALOG_DB_ERROR"
    assert str(ws) not in resp.text


def test_catalog_delete_cleanup_warning_does_not_leak_host_path(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ws = _setup_ws(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    assert client.post(
        "/api/catalog/buildings",
        json={"building_id": "b1", "name": "Kamienica"},
        headers=JSON_HEADERS,
    ).status_code == 201
    r_doc = client.post(
        "/api/catalog/documents",
        json={
            "owner_kind": "building",
            "owner_id": "b1",
            "title": "Protokół",
            "filename": "protokol.pdf",
            "data_base64": base64.b64encode(_make_pdf()).decode("ascii"),
        },
        headers=JSON_HEADERS,
    )
    assert r_doc.status_code == 201, r_doc.text
    doc_id = r_doc.json()["document_id"]
    target_path = (ws / r_doc.json()["relative_path"]).resolve()

    orig_unlink = Path.unlink

    def _deny_doc_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.resolve() == target_path:
            raise PermissionError(13, "Permission denied", str(target_path))
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _deny_doc_unlink)
    r_del = client.delete(f"/api/catalog/documents/{doc_id}", headers=JSON_HEADERS)
    assert r_del.status_code == 200, r_del.text
    warnings = r_del.json()["cleanup_warnings"]
    assert len(warnings) == 1
    assert doc_id in warnings[0]
    assert "Permission denied" in warnings[0]
    assert str(ws) not in warnings[0]
    assert str(tmp_path) not in warnings[0]

    # Boundary safety: /tmp/ws must NOT match /tmp/ws2 prefix
    from scan2plan.property_api import _sanitize_cleanup_detail

    san = _sanitize_cleanup_detail(ValueError("err in /srv/custom_ws and /srv/custom_ws2/file"), Path("/srv/custom_ws"))
    assert "<workspace>" in san
    assert "<workspace>2" not in san
