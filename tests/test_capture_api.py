"""API, ZIP security, EXIF-strip, and workspace import tests for v1.2 captures (TASK 012B)."""

from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scan2plan.api import create_app
from scan2plan.capture_io import (
    CaptureBundleError,
    pack_capture_zip,
    read_and_verify_capture_zip,
)
from scan2plan.mobile_capture_models import (
    CapturedPhotoRef,
    CapturedRoomInput,
    DeviceMetadata,
    MobileCaptureBundle,
    RoomStitchLink,
)

CLIENT_HEADERS = {"X-Scan2Plan-Client": "local-editor"}


def _make_jpeg_with_exif() -> bytes:
    im = Image.new("RGB", (64, 48), (120, 160, 200))
    exif = im.getexif()
    exif[271] = "Xiaomi"
    exif[272] = "Redmi Note 15"
    buf = io.BytesIO()
    im.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _sample_bundle_with_photo() -> tuple[MobileCaptureBundle, dict[str, bytes]]:
    img_bytes = _make_jpeg_with_exif()
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    bundle = MobileCaptureBundle(
        project_id="MOB-01",
        apartment_name="Mieszkanie Redmi",
        device=DeviceMetadata(
            platform="android",
            device_model="Redmi Note 15",
            arcore_available=False,
            has_lidar=False,
            rangefinder_model="Parkside PLEM 50",
            rangefinder_has_bluetooth=False,
        ),
        rooms=(
            CapturedRoomInput(room_id="salon", room_name="Salon", mode="rectangle", width_m=4.0, length_m=3.0, height_m=2.7),
            CapturedRoomInput(room_id="kuchnia", room_name="Kuchnia", mode="rectangle", width_m=3.0, length_m=3.0, height_m=None),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="l1",
                from_room_id="salon",
                from_segment_index=1,
                to_room_id="kuchnia",
                to_segment_index=3,
                wall_thickness_m=0.15,
            ),
        ),
        photos=(
            CapturedPhotoRef(
                archive_path="photos/salon_01.jpg",
                sha256=img_sha,
                element_kind="room",
                element_id="salon",
                caption="Widok na okno",
            ),
        ),
    )
    return bundle, {"photos/salon_01.jpg": img_bytes}


def test_capture_zip_roundtrip_strips_exif_and_api_preview_import(tmp_path: Path) -> None:
    bundle, photos = _sample_bundle_with_photo()
    zip_bytes = pack_capture_zip(bundle, photos_bytes=photos)
    parsed = read_and_verify_capture_zip(zip_bytes)
    assert parsed.exif_stripped_paths == ("photos/salon_01.jpg",)
    with Image.open(io.BytesIO(parsed.photos_bytes["photos/salon_01.jpg"])) as clean_im:
        assert not clean_im.getexif()

    ws = tmp_path / "ws"
    ws.mkdir()
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    r_prof = client.get("/api/captures/ble-profiles", headers=CLIENT_HEADERS)
    assert r_prof.status_code == 200
    assert "Parkside" in r_prof.json()["parkside_note_pl"]

    r_ble = client.post(
        "/api/captures/parse-ble",
        json={"profile": "generic_ascii", "text_ascii": "3,45 m"},
        headers=CLIENT_HEADERS,
    )
    assert r_ble.status_code == 200
    assert r_ble.json()["distance_m"] == pytest.approx(3.45, abs=1e-9)

    b64 = base64.b64encode(zip_bytes).decode("ascii")
    r_prev = client.post(
        "/api/captures/preview",
        json={"format": "zip_base64", "content_base64": b64},
        headers=CLIENT_HEADERS,
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["validation"]["is_valid"] is True
    assert prev["photo_count"] == 1
    assert prev["exif_stripped_count"] == 1
    # Preview must NOT write files into workspace.
    assert not (ws / "mob_01.json").exists()

    r_imp = client.post(
        "/api/captures/import",
        json={
            "format": "zip_base64",
            "content_base64": b64,
            "target_relative_path": "mob_01.json",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_imp.status_code == 201
    imp = r_imp.json()
    assert imp["imported_photos"] == 1
    assert imp["exif_stripped_count"] == 1
    assert (ws / "mob_01.json").is_file()
    assert (ws / "dossiers").is_dir()


def test_capture_zip_rejects_zip_slip_symlink_and_tampered_sha() -> None:
    # Zip Slip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", b"boom")
        zf.writestr("capture.json", b"{}")
        zf.writestr("manifest.json", b"{}")
    with pytest.raises(CaptureBundleError, match="Zip Slip"):
        read_and_verify_capture_zip(buf.getvalue())

    # POSIX symlink
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        zi = zipfile.ZipInfo("link.json")
        zi.external_attr = 0o120777 << 16
        zf.writestr(zi, b"/etc/passwd")
    with pytest.raises(CaptureBundleError, match="dowiązanie"):
        read_and_verify_capture_zip(buf2.getvalue())

    # Tampered SHA-256
    bundle, photos = _sample_bundle_with_photo()
    good = pack_capture_zip(bundle, photos_bytes=photos)
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good), "r") as zin, zipfile.ZipFile(tampered_buf, "w") as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "photos/salon_01.jpg":
                raw = raw + b"X"
            zout.writestr(info, raw)
    with pytest.raises(CaptureBundleError, match="SHA-256"):
        read_and_verify_capture_zip(tampered_buf.getvalue())


def test_capture_rejects_duplicate_manifest_and_json_missing_photo_bytes(tmp_path: Path) -> None:
    bundle, photos = _sample_bundle_with_photo()
    good = pack_capture_zip(bundle, photos_bytes=photos)
    dup_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good), "r") as zin, zipfile.ZipFile(dup_buf, "w") as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename == "manifest.json":
                import json

                m = json.loads(raw.decode("utf-8"))
                m["entries"].append(m["entries"][0])
                raw = json.dumps(m).encode("utf-8")
            zout.writestr(info, raw)
    with pytest.raises(CaptureBundleError, match="zduplikowane"):
        read_and_verify_capture_zip(dup_buf.getvalue())

    ws = tmp_path / "ws"
    ws.mkdir()
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    r_miss = client.post(
        "/api/captures/import",
        json={
            "format": "json",
            "bundle": bundle.model_dump(mode="json"),
            "target_relative_path": "missing_photo.json",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_miss.status_code == 422
    assert r_miss.json()["error"]["code"] == "CAPTURE_ERROR"
    assert not (ws / "missing_photo.json").exists()

    # Invalid self-intersecting ARCore room must block import via ValidationReport ERROR.
    bad_bundle = MobileCaptureBundle(
        project_id="BAD-GEO",
        rooms=(
            CapturedRoomInput(
                room_id="bowtie",
                room_name="Bowtie",
                mode="arcore_corners",
                corners_m=(
                    {"x": 0.0, "y": 0.0},
                    {"x": 4.0, "y": 4.0},
                    {"x": 4.0, "y": 0.0},
                    {"x": 0.0, "y": 4.0},
                ),
            ),
        ),
    )
    r_bad = client.post(
        "/api/captures/import",
        json={
            "format": "json",
            "bundle": bad_bundle.model_dump(mode="json"),
            "target_relative_path": "bowtie.json",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_bad.status_code == 422
    assert not (ws / "bowtie.json").exists()


def test_capture_zip_hardening_and_overwrite_rollback(tmp_path: Path) -> None:
    from scan2plan.capture_io import import_capture_into_workspace
    from scan2plan.workspace import WorkspaceStore

    # 1. >100 entries rejected BEFORE decompression.
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w") as zf:
        for i in range(105):
            zf.writestr(f"f_{i}.txt", b"x")
    with pytest.raises(CaptureBundleError, match="zbyt wiele"):
        read_and_verify_capture_zip(many_buf.getvalue())

    # 2. Case-insensitive duplicate path rejected.
    dup_ci = io.BytesIO()
    with zipfile.ZipFile(dup_ci, "w") as zf:
        zf.writestr("photos/A.jpg", b"1")
        zf.writestr("photos/a.jpg", b"2")
    with pytest.raises(CaptureBundleError, match="Zduplikowana"):
        read_and_verify_capture_zip(dup_ci.getvalue())

    # 3. Corrupted CRC-32 caught during streaming read (without testzip()).
    bundle, photos = _sample_bundle_with_photo()
    good = bytearray(pack_capture_zip(bundle, photos_bytes=photos))
    cd_pos0 = good.find(b"PK\x01\x02")
    assert cd_pos0 != -1
    corrupt = bytearray(good)
    corrupt[cd_pos0 + 16] ^= 0xFF
    with pytest.raises(CaptureBundleError, match="CRC|uszkodzony|odczytać"):
        read_and_verify_capture_zip(bytes(corrupt))

    # 4. Encrypted ZIP header (general purpose bit 0x1) returns CaptureBundleError (not raw RuntimeError).
    raw_zf = zipfile.ZipFile(io.BytesIO(bytes(good)), "r")
    info0 = raw_zf.infolist()[0]
    raw_zf.close()
    enc = bytearray(good)
    enc[info0.header_offset + 6] |= 0x01
    cd_pos = enc.find(b"PK\x01\x02")
    if cd_pos != -1:
        enc[cd_pos + 8] |= 0x01
    with pytest.raises(CaptureBundleError):
        read_and_verify_capture_zip(bytes(enc))

    # 5. Overwrite rollback when post_commit_hook fails restores previous file content verbatim.
    ws = tmp_path / "ws_rb"
    ws.mkdir()
    target = ws / "existing.json"
    sentinel = '{"keep": "original"}\n'
    target.write_text(sentinel, encoding="utf-8")
    store = WorkspaceStore(ws)
    parsed = read_and_verify_capture_zip(bytes(good))

    def _fail_hook(_rel: str) -> None:
        raise RuntimeError("boom register_session")

    with pytest.raises(RuntimeError, match="boom"):
        import_capture_into_workspace(
            parsed,
            store,
            "existing.json",
            allow_overwrite=True,
            post_commit_hook=_fail_hook,
        )
    assert target.read_text(encoding="utf-8") == sentinel
    assert not (ws / "dossiers" / "existing.dossier.json").exists()

    # 6. Disallowed recording extension rejected BEFORE touching disk.
    bad_rec_bundle = MobileCaptureBundle(
        project_id="BAD-REC",
        rooms=(CapturedRoomInput(room_id="r1", room_name="R1", mode="rectangle", width_m=3.0, length_m=3.0),),
        recordings=({"archive_path": "recordings/evil.txt", "sha256": "b" * 64},),  # type: ignore[arg-type]
    )
    from scan2plan.capture_io import ParsedCaptureBundle

    bad_parsed = ParsedCaptureBundle(
        bundle=bad_rec_bundle,
        photos_bytes={},
        photo_dims={},
        recordings_bytes={"recordings/evil.txt": b"nope"},
        exif_stripped_paths=(),
        manifest=None,
    )
    with pytest.raises(CaptureBundleError, match="rozszerzenie"):
        import_capture_into_workspace(bad_parsed, store, "existing.json", allow_overwrite=True)
    assert target.read_text(encoding="utf-8") == sentinel

    # 7. Cross-origin Origin -> 403; non-JSON without X-Scan2Plan-Client -> 415 CSRF_HEADER_REQUIRED.
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    r_origin = client.post(
        "/api/captures/preview",
        json={"format": "json", "bundle": bundle.model_dump(mode="json")},
        headers={"Origin": "https://evil.example"},
    )
    assert r_origin.status_code == 403
    r_csrf = client.post(
        "/api/captures/preview",
        content="{}",
        headers={"Content-Type": "text/plain"},
    )
    assert r_csrf.status_code == 415
    assert r_csrf.json()["error"]["code"] == "CSRF_HEADER_REQUIRED"
