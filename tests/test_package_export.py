"""TASK 006C tests: transactional ZIP package export, Zip Slip/symlink/CRC/SHA-256 verification, and CLI."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from scan2plan.cli import main as cli_main
from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    DocumentationDossier,
    DossierMetadata,
    PhotoAttachment,
)
from scan2plan.dxf_export import ExportBlockedError
from scan2plan.models import Apartment
from scan2plan.package_export import (
    export_documentation_package,
    verify_zip_package,
)
from scan2plan.photo_pdf_export import PhotoPdfError
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(name: str) -> Apartment:
    apt, _ = load_and_validate_json(EXAMPLES_DIR / name)
    return apt


def _make_jpeg_with_exif(width: int = 100, height: int = 60) -> bytes:
    im = Image.new("RGB", (width, height), (30, 140, 220))
    exif = im.getexif()
    exif[0x0112] = 6  # Rotate 90 CW
    exif[0x013B] = "Tenant Secret Owner"
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (52.0, 13.0, 47.0)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", exif=exif.tobytes(), quality=88)
    return buf.getvalue()


def test_export_package_full_roundtrip_manifest_and_exif_strip(tmp_path: Path) -> None:
    apt = _load_example("apartment_multi_room.json")
    ws = tmp_path / "ws"
    (ws / "photos").mkdir(parents=True)
    jpg = _make_jpeg_with_exif()
    (ws / "photos" / "salon.jpg").write_bytes(jpg)
    dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="apartment_multi_room.json",
        metadata=DossierMetadata(
            address="ul. Testowa 10",
            city="Wrocław",
            prepared_by="Jan Tester",
        ),
        photos=(
            PhotoAttachment(
                photo_id="ph_salon",
                relative_path="photos/salon.jpg",
                filename="salon.jpg",
                sha256=hashlib.sha256(jpg).hexdigest(),
                caption="Widok ogólny",
                linked_element_kind="room",
                linked_element_id=apt.rooms[0].id,
            ),
        ),
    )

    zip_path = tmp_path / "paczka.zip"
    res = export_documentation_package(
        apt,
        zip_path,
        dossier,
        photo_root=ws,
        revision=5,
        pdf_scale=50,
        paper_size="A4",
    )
    assert res.is_valid, res.failure_reasons
    assert zip_path.is_file()
    assert res.crc_ok is True
    assert res.manifest_verified is True
    assert res.draft_notice_verified is True
    assert res.no_zip_slip_or_symlinks is True
    assert res.photos_stripped_of_exif is True
    assert res.leaked_host_path is False

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        for expected in (
            "01_rzut/inventory.dxf",
            "01_rzut/inventory.pdf",
            "01_rzut/inventory.svg",
            "01_rzut/apartment.json",
            "02_dokumentacja/karta_lokalu.docx",
            "02_dokumentacja/zestawienie.xlsx",
            "02_dokumentacja/dokumentacja_foto.pdf",
            "03_zdjecia/01_ph_salon.jpg",
            "04_raporty/validation.json",
            "README_PACZKI.txt",
            "manifest.json",
        ):
            assert expected in names, f"Missing {expected}"

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["revision"] == 5
        assert DRAFT_DOCUMENT_NOTICE in manifest["draft_notice"]
        assert str(ws) not in json.dumps(manifest)
        assert b"Tenant Secret Owner" not in zf.read("03_zdjecia/01_ph_salon.jpg")
        assert b"Exif\x00\x00" not in zf.read("03_zdjecia/01_ph_salon.jpg")
        # Single snapshot consistency: embedded apartment.json matches revision model
        embedded_apt = json.loads(zf.read("01_rzut/apartment.json").decode("utf-8"))
        assert embedded_apt["project_id"] == apt.project_id


def test_export_package_blocks_invalid_model_and_symlink_photo(tmp_path: Path) -> None:
    existing = tmp_path / "keep.zip"
    existing.write_bytes(b"KEEP-VALID-ZIP")

    bad_apt = _load_example("apartment_invalid.json")
    with pytest.raises(ExportBlockedError):
        export_documentation_package(bad_apt, existing)
    assert existing.read_bytes() == b"KEEP-VALID-ZIP"
    assert not list(tmp_path.glob("*.tmp*"))

    apt = _load_example("apartment_multi_room.json")
    ws = tmp_path / "ws"
    (ws / "photos").mkdir(parents=True)
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(_make_jpeg_with_exif())
    (ws / "photos" / "sym.jpg").symlink_to(outside)
    sym_dossier = DocumentationDossier(
        project_id=apt.project_id,
        linked_relative_path="multi.json",
        photos=(
            PhotoAttachment(
                photo_id="ph_sym",
                relative_path="photos/sym.jpg",
                filename="sym.jpg",
                sha256="a" * 64,
            ),
        ),
    )
    with pytest.raises(PhotoPdfError, match="symlink"):
        export_documentation_package(apt, existing, sym_dossier, photo_root=ws)
    assert existing.read_bytes() == b"KEEP-VALID-ZIP"


def test_verify_zip_package_catches_zip_slip_posix_symlink_and_hash_tampering(tmp_path: Path) -> None:
    # 1. Zip Slip & POSIX symlink
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", b"boom")
        zi = zipfile.ZipInfo("link_to_etc")
        zi.external_attr = 0o120777 << 16  # S_IFLNK
        zf.writestr(zi, b"/etc/passwd")
    r_evil = verify_zip_package(evil_zip)
    assert r_evil.is_valid is False
    assert r_evil.no_zip_slip_or_symlinks is False

    # 2. Tampered file fails SHA-256 manifest verification
    apt = _load_example("apartment_multi_room.json")
    good_zip = tmp_path / "good.zip"
    export_documentation_package(apt, good_zip, include_docx=False, include_xlsx=False, include_photo_pdf=False)
    tampered_zip = tmp_path / "tampered.zip"
    with zipfile.ZipFile(good_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "01_rzut/apartment.json":
                data = data + b" "
            zout.writestr(item, data)
    r_tamp = verify_zip_package(tampered_zip)
    assert r_tamp.is_valid is False
    assert r_tamp.manifest_verified is False

    # 3. Unmanifested extra file rejected
    extra_zip = tmp_path / "extra.zip"
    with zipfile.ZipFile(good_zip, "r") as zin, zipfile.ZipFile(extra_zip, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("sneaky.txt", b"extra")
    r_extra = verify_zip_package(extra_zip)
    assert r_extra.is_valid is False
    assert any("Nieujęte w manifeście" in r for r in r_extra.failure_reasons)


def test_cli_export_docs_and_export_package(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs_out"
    rc1 = cli_main(
        [
            "export-docs",
            str(EXAMPLES_DIR / "apartment_multi_room.json"),
            "--output",
            str(docs_dir),
            "--no-floor-plan",
        ]
    )
    assert rc1 == 0
    assert (docs_dir / "DEMO-MULTI-005_karta_lokalu.docx").is_file()
    assert (docs_dir / "DEMO-MULTI-005_zestawienie.xlsx").is_file()
    assert (docs_dir / "DEMO-MULTI-005_dokumentacja_foto.pdf").is_file()

    pkg_path = tmp_path / "cli_pkg.zip"
    rc2 = cli_main(
        [
            "export-package",
            str(EXAMPLES_DIR / "apartment_multi_room.json"),
            "--output",
            str(pkg_path),
            "--scale",
            "1:50",
            "--paper",
            "A4",
        ]
    )
    assert rc2 == 0
    assert verify_zip_package(pkg_path).is_valid is True

    # Invalid apartment returns non-zero and creates no package
    bad_pkg = tmp_path / "bad_pkg.zip"
    rc3 = cli_main(
        [
            "export-package",
            str(EXAMPLES_DIR / "apartment_invalid.json"),
            "--output",
            str(bad_pkg),
        ]
    )
    assert rc3 != 0
    assert not bad_pkg.exists()


def test_cli_export_docs_sanitizes_project_id_and_is_transactional(tmp_path: Path) -> None:
    apt = _load_example("apartment_multi_room.json")
    evil_apt = apt.model_copy(update={"project_id": "../../evil_escape"})
    apt_file = tmp_path / "evil.json"
    apt_file.write_text(evil_apt.model_dump_json(indent=2), encoding="utf-8")

    out_dir = tmp_path / "sub" / "out"
    rc = cli_main(["export-docs", str(apt_file), "--output", str(out_dir), "--no-floor-plan"])
    assert rc == 0
    # Nothing must escape out_dir
    assert not list(tmp_path.glob("*evil_escape*"))
    assert len(list(out_dir.glob("*.docx"))) == 1
    assert len(list(out_dir.glob("*.xlsx"))) == 1
    assert len(list(out_dir.glob("*.pdf"))) == 1

    # Transactional --format all: missing photo fails PDF photo -> existing DOCX/XLSX stay intact!
    existing_docx = next(out_dir.glob("*.docx"))
    existing_xlsx = next(out_dir.glob("*.xlsx"))
    existing_docx.write_bytes(b"KEEP-EXISTING-DOCX")
    existing_xlsx.write_bytes(b"KEEP-EXISTING-XLSX")
    bad_dossier = DocumentationDossier(
        project_id=evil_apt.project_id,
        linked_relative_path="evil.json",
        photos=(
            PhotoAttachment(
                photo_id="p_miss",
                relative_path="photos/does_not_exist.jpg",
                filename="does_not_exist.jpg",
                sha256="1" * 64,
            ),
        ),
    )
    dos_file = tmp_path / "bad_dossier.json"
    dos_file.write_text(bad_dossier.model_dump_json(), encoding="utf-8")
    rc_fail = cli_main(
        [
            "export-docs",
            str(apt_file),
            "--output",
            str(out_dir),
            "--dossier",
            str(dos_file),
            "--no-floor-plan",
        ]
    )
    assert rc_fail != 0
    assert existing_docx.read_bytes() == b"KEEP-EXISTING-DOCX"
    assert existing_xlsx.read_bytes() == b"KEEP-EXISTING-XLSX"


def test_verify_zip_package_catches_crc_host_leak_and_entry_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scan2plan.package_export as pkg_mod

    # Entry count guard trips before full extraction
    apt = _load_example("apartment_multi_room.json")
    ok_zip = tmp_path / "ok.zip"
    export_documentation_package(apt, ok_zip, include_docx=False, include_xlsx=False, include_photo_pdf=False)
    monkeypatch.setattr(pkg_mod, "MAX_ZIP_ENTRIES", 2)
    r_many = verify_zip_package(ok_zip)
    assert r_many.is_valid is False
    assert any("limit liczby plików" in r for r in r_many.failure_reasons)
    monkeypatch.setattr(pkg_mod, "MAX_ZIP_ENTRIES", 200)

    # Corrupted byte triggers CRC error
    bad_crc_zip = tmp_path / "bad_crc.zip"
    raw = bytearray(ok_zip.read_bytes())
    # Flip a byte inside the first compressed payload (past the 30-byte header + filename)
    raw[65] ^= 0xFF
    bad_crc_zip.write_bytes(bytes(raw))
    try:
        r_crc = verify_zip_package(bad_crc_zip)
        assert r_crc.is_valid is False
        assert r_crc.crc_ok is False
    except zipfile.BadZipFile:
        pass

    # Host path leak inside 01_rzut/apartment.json (with valid recomputed manifest hash) MUST fail
    fake_host = tmp_path / "secret_host_root"
    fake_host.mkdir()
    leak_zip = tmp_path / "leak.zip"
    with zipfile.ZipFile(ok_zip, "r") as zin, zipfile.ZipFile(leak_zip, "w") as zout:
        manifest = json.loads(zin.read("manifest.json").decode("utf-8"))
        new_entries = []
        for item in zin.infolist():
            if item.filename == "manifest.json":
                continue
            data = zin.read(item.filename)
            if item.filename == "01_rzut/apartment.json":
                data = data + f" /* {fake_host.resolve()} */".encode("utf-8")
            sha = hashlib.sha256(data).hexdigest()
            zout.writestr(item, data)
            for e in manifest["entries"]:
                if e["archive_path"] == item.filename:
                    new_entries.append({**e, "size_bytes": len(data), "sha256": sha})
        manifest["entries"] = new_entries
        zout.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
    r_leak = verify_zip_package(leak_zip, forbidden_host_path=fake_host)
    assert r_leak.is_valid is False
    assert r_leak.leaked_host_path is True
    assert r_leak.manifest_verified is True

