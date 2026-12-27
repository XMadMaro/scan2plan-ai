"""TASK 006C tests: FastAPI docs_api router (dossier, sanitized photos, DOCX/XLSX/photo-PDF/ZIP export)."""

from __future__ import annotations

import base64
import io
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import scan2plan.docs_api as docs_api_mod
from scan2plan.api import create_app
from scan2plan.documentation import DocsDependencyError
from scan2plan.package_export import verify_zip_package

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
CLIENT_HEADERS = {"X-Scan2Plan-Client": "local-editor"}


def _setup_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "multi.json")
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "multi_copy.json")
    shutil.copy(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    return ws


def _open_session(client: TestClient, rel_path: str = "multi.json") -> dict[str, Any]:
    resp = client.post("/api/sessions", json={"relative_path": rel_path}, headers=CLIENT_HEADERS)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _make_exif_jpeg_b64() -> str:
    im = Image.new("RGB", (90, 60), (15, 110, 200))
    exif = im.getexif()
    exif[0x0112] = 6  # Rotate 90 CW -> 60x90 after transpose
    exif[0x013B] = "Owner Secret Tag"
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (52.0, 13.0, 47.0)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", exif=exif.tobytes(), quality=90)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_dossier_save_as_isolation_and_photo_lifecycle_with_exif_strip(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    sid1 = _open_session(client, "multi.json")["session_id"]
    sid2 = _open_session(client, "multi_copy.json")["session_id"]

    # Update dossier on multi.json -> multi_copy.json MUST stay isolated despite same project_id!
    r_put = client.put(
        f"/api/sessions/{sid1}/dossier",
        json={
            "metadata": {
                "address": "ul. Główna 1",
                "city": "Poznań",
                "prepared_by": "Jan Kowalski",
            }
        },
        headers=CLIENT_HEADERS,
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["persisted"] is True
    assert r_put.json()["dossier"]["metadata"]["city"] == "Poznań"

    r_get2 = client.get(f"/api/sessions/{sid2}/dossier")
    assert r_get2.status_code == 200, r_get2.text
    assert r_get2.json()["persisted"] is False
    assert r_get2.json()["dossier"]["metadata"]["city"] is None

    # Upload EXIF/GPS JPEG -> stripped BEFORE persisting on disk!
    r_up = client.post(
        f"/api/sessions/{sid1}/photos",
        json={
            "filename": "salon_gps.jpg",
            "data_base64": _make_exif_jpeg_b64(),
            "caption": "Ściana wschodnia",
            "linked_element_kind": "room",
            "linked_element_id": "room_salon",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_up.status_code == 201, r_up.text
    up_data = r_up.json()
    assert up_data["had_exif_stripped"] is True
    photo = up_data["photo"]
    assert (photo["width_px"], photo["height_px"]) == (60, 90)
    assert photo["content_type"] == "image/jpeg"
    stored_file = ws / photo["relative_path"]
    assert stored_file.is_file()
    assert b"Owner Secret Tag" not in stored_file.read_bytes()
    assert b"Exif\x00\x00" not in stored_file.read_bytes()

    # Fetch image preview endpoint
    r_img = client.get(f"/api/sessions/{sid1}/photos/{photo['photo_id']}/image")
    assert r_img.status_code == 200
    assert r_img.headers["content-type"] == "image/jpeg"
    assert b"Owner Secret Tag" not in r_img.content

    # Edit photo metadata to reference a deleted/non-existent wall -> reported in orphaned_photos
    r_upd = client.put(
        f"/api/sessions/{sid1}/photos/{photo['photo_id']}",
        json={
            "caption": "Poprawiony podpis",
            "linked_element_kind": "wall",
            "linked_element_id": "wall_missing_99",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["photos"][0]["caption"] == "Poprawiony podpis"
    assert len(r_upd.json()["orphaned_photos"]) == 1

    # Export all 4 documentation formats (DOCX, XLSX, photo PDF, ZIP)
    for fmt, expected_magic in (
        ("xlsx", b"PK\x03\x04"),
        ("docx", b"PK\x03\x04"),
        ("photos_pdf", b"%PDF-"),
        ("zip", b"PK\x03\x04"),
    ):
        r_exp = client.post(
            f"/api/sessions/{sid1}/export-docs",
            json={"format": fmt, "scale": 50 if fmt == "zip" else None, "paper": "A4"},
            headers=CLIENT_HEADERS,
        )
        assert r_exp.status_code == 200, f"{fmt}: {r_exp.text}"
        assert r_exp.content.startswith(expected_magic)
        assert "attachment" in r_exp.headers.get("content-disposition", "")
        if fmt == "zip":
            zpath = tmp_path / "api_export.zip"
            zpath.write_bytes(r_exp.content)
            assert verify_zip_package(zpath, forbidden_host_path=ws).is_valid is True
            with zipfile.ZipFile(zpath, "r") as zf:
                assert "02_dokumentacja/karta_lokalu.docx" in zf.namelist()
                assert "02_dokumentacja/zestawienie.xlsx" in zf.namelist()
                assert "02_dokumentacja/dokumentacja_foto.pdf" in zf.namelist()

    # Delete photo removes record AND cleans unreferenced file from disk
    r_del = client.delete(
        f"/api/sessions/{sid1}/photos/{photo['photo_id']}", headers=CLIENT_HEADERS
    )
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["photos"] == []
    assert not stored_file.exists()


def test_delete_photo_keeps_file_referenced_by_another_dossier(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    sid1 = _open_session(client, "multi.json")["session_id"]
    sid2 = _open_session(client, "multi_copy.json")["session_id"]

    b64 = _make_exif_jpeg_b64()
    p1 = client.post(
        f"/api/sessions/{sid1}/photos",
        json={"filename": "shared.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    ).json()["photo"]
    p2 = client.post(
        f"/api/sessions/{sid2}/photos",
        json={"filename": "shared.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    ).json()["photo"]
    assert p1["relative_path"] == p2["relative_path"]
    shared_path = ws / p1["relative_path"]
    assert shared_path.is_file()

    assert (
        client.delete(f"/api/sessions/{sid1}/photos/{p1['photo_id']}", headers=CLIENT_HEADERS).status_code
        == 200
    )
    # Must STAY on disk because multi_copy.json dossier still references it!
    assert shared_path.is_file()

    assert (
        client.delete(f"/api/sessions/{sid2}/photos/{p2['photo_id']}", headers=CLIENT_HEADERS).status_code
        == 200
    )
    assert not shared_path.exists()


def test_export_docs_blocks_invalid_model_and_maps_missing_docs_dep_to_501(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    sid_bad = _open_session(client, "invalid.json")["session_id"]
    r_bad = client.post(
        f"/api/sessions/{sid_bad}/export-docs",
        json={"format": "zip"},
        headers=CLIENT_HEADERS,
    )
    assert r_bad.status_code == 422, r_bad.text
    assert r_bad.json()["error"]["code"] == "EXPORT_BLOCKED"

    # Cross-origin CSRF rejected on mutating docs endpoints
    sid_ok = _open_session(client, "multi.json")["session_id"]
    r_csrf = client.put(
        f"/api/sessions/{sid_ok}/dossier",
        json={"metadata": {"city": "X"}},
        headers={**CLIENT_HEADERS, "Origin": "https://evil.example"},
    )
    assert r_csrf.status_code == 403

    # Missing [docs] package maps cleanly to 501 DOCS_DEPENDENCY_MISSING
    monkeypatch.setattr(
        docs_api_mod,
        "export_xlsx",
        lambda *_a, **_kw: (_ for _ in ()).throw(DocsDependencyError("pip install -e '.[docs]'")),
    )
    r_501 = client.post(
        f"/api/sessions/{sid_ok}/export-docs",
        json={"format": "xlsx"},
        headers=CLIENT_HEADERS,
    )
    assert r_501.status_code == 501, r_501.text
    assert r_501.json()["error"]["code"] == "DOCS_DEPENDENCY_MISSING"
    assert ".[docs]" in r_501.text


def test_docs_api_upload_rollback_filename_guards_missing_ids_and_corrupt_dossier_failsafe(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    sid = _open_session(client, "multi.json")["session_id"]
    b64 = _make_exif_jpeg_b64()

    # 1. Invalid linked_element_kind/id MUST return 422 and leave ZERO orphaned files in workspace/photos/
    r_bad_link = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "orphan.jpg", "data_base64": b64, "linked_element_kind": "room"},
        headers=CLIENT_HEADERS,
    )
    assert r_bad_link.status_code == 422, r_bad_link.text
    photos_dir = ws / "photos"
    assert not photos_dir.exists() or list(photos_dir.iterdir()) == []

    # 2. Traversal filename & unsupported extension rejected with 403/422
    r_trav = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "/etc/passwd.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    )
    assert r_trav.status_code in (403, 422), r_trav.text
    r_ext = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "bad.exe", "data_base64": b64},
        headers=CLIENT_HEADERS,
    )
    assert r_ext.status_code == 422, r_ext.text

    # 3. Missing photo_id returns 404 on GET/PUT/DELETE
    assert client.get(f"/api/sessions/{sid}/photos/ph_missing/image").status_code == 404
    assert (
        client.put(
            f"/api/sessions/{sid}/photos/ph_missing",
            json={"caption": "x"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/sessions/{sid}/photos/ph_missing", headers=CLIENT_HEADERS).status_code
        == 404
    )

    # 4. Corrupt dossier in workspace/dossiers/ forces fail-safe keep on DELETE (never deletes photo!)
    uploaded = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "keep_safe.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    ).json()["photo"]
    stored = ws / uploaded["relative_path"]
    assert stored.is_file()
    (ws / "dossiers" / "corrupt_00000000.json").write_text("{broken-json", encoding="utf-8")

    r_del = client.delete(
        f"/api/sessions/{sid}/photos/{uploaded['photo_id']}", headers=CLIENT_HEADERS
    )
    assert r_del.status_code == 200, r_del.text
    assert stored.is_file()


def test_docs_api_enforces_max_photos_and_max_bytes_without_disk_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    sid = _open_session(client, "multi.json")["session_id"]
    b64 = _make_exif_jpeg_b64()

    # 1. Limit MAX_DOSSIER_PHOTOS=1 -> 2nd photo returns 409 MAX_PHOTOS_REACHED, zero extra disk file
    monkeypatch.setattr(docs_api_mod, "MAX_DOSSIER_PHOTOS", 1)
    r1 = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "first.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    )
    assert r1.status_code == 201, r1.text
    files_before = set((ws / "photos").iterdir())
    r2 = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "second.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "MAX_PHOTOS_REACHED"
    assert set((ws / "photos").iterdir()) == files_before

    # 2. Oversized payload (> MAX_PHOTO_UPLOAD_BYTES) returns 403 FILE_TOO_LARGE (project upload convention) without creating file
    monkeypatch.setattr(docs_api_mod, "MAX_PHOTO_UPLOAD_BYTES", 64)
    r_big = client.post(
        f"/api/sessions/{sid}/photos",
        json={"filename": "huge.jpg", "data_base64": b64},
        headers=CLIENT_HEADERS,
    )
    assert r_big.status_code == 403, r_big.text
    assert r_big.json()["error"]["code"] == "FILE_TOO_LARGE"
    assert set((ws / "photos").iterdir()) == files_before

