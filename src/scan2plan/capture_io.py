"""Safe packing, verification, and workspace import for ``.s2p-capture.zip`` bundles (v1.2 – TASK 012B).

Security guarantees:
- Strict defenses against Zip Slip, POSIX symlinks, Zip Bombs (entry count, total uncompressed bytes,
  bounded streaming decompression, compression-ratio guard), duplicate case-insensitive paths, and
  SHA-256 manifest tampering.
- Reuses ``sanitize_photo_bytes()`` from ``photo_pdf_export.py`` so every imported photo is
  EXIF-transposed and stripped of ALL EXIF/GPS/XMP/IPTC/ICC metadata.
- Blocks import on ``ValidationReport`` ``ERROR`` issues (never auto-repairs invalid geometry).
"""

from __future__ import annotations

import hashlib
import io
import os
import posixpath
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scan2plan.documentation import DocumentationDossier, PhotoAttachment
from scan2plan.mobile_capture_models import (
    ArchiveRelPath,
    MobileCaptureBundle,
    MobileCaptureError,
)
from scan2plan.models import Apartment, ValidationReport
from scan2plan.photo_pdf_export import PhotoPdfError, sanitize_photo_bytes
from scan2plan.room_stitching import StitchDiagnostics, stitch_capture_bundle
from scan2plan.workspace import (
    ALLOWED_RECORDING_EXTENSIONS,
    MAX_RECORDING_UPLOAD_BYTES,
    WorkspaceStore,
    _write_atomic,
)

MAX_CAPTURE_ZIP_ENTRIES: int = 100
MAX_CAPTURE_ZIP_COMPRESSED_BYTES: int = 50 * 1024 * 1024  # 50 MB
MAX_CAPTURE_ZIP_UNCOMPRESSED_BYTES: int = 200 * 1024 * 1024  # 200 MB
MAX_CAPTURE_COMPRESSION_RATIO: float = 50.0
MAX_CAPTURE_JSON_COMPRESSION_RATIO: float = 500.0
MAX_CAPTURE_JSON_BYTES: int = 5 * 1024 * 1024  # 5 MB
MAX_CAPTURE_MANIFEST_BYTES: int = 1 * 1024 * 1024  # 1 MB
_READ_CHUNK_BYTES: int = 64 * 1024


class CaptureBundleError(MobileCaptureError):
    """Raised when a capture ZIP bundle fails security, integrity, or validation checks."""


class CaptureManifestEntry(BaseModel):
    """SHA-256 entry inside ``manifest.json`` of a ``.s2p-capture.zip`` bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    archive_path: ArchiveRelPath
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)


class CaptureBundleManifest(BaseModel):
    """Self-describing manifest stored at ``manifest.json`` (zero host paths)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    bundle_type: Literal["scan2plan_mobile_capture"] = "scan2plan_mobile_capture"
    schema_version: Literal["1.0"] = "1.0"
    entries: tuple[CaptureManifestEntry, ...]


@dataclass(frozen=True, slots=True)
class ParsedCaptureBundle:
    """Verified capture bundle loaded in memory (photos already metadata-stripped)."""

    bundle: MobileCaptureBundle
    photos_bytes: dict[str, bytes]
    photo_dims: dict[str, tuple[int, int]]
    recordings_bytes: dict[str, bytes]
    exif_stripped_paths: tuple[str, ...]
    manifest: CaptureBundleManifest | None


@dataclass(frozen=True, slots=True)
class CaptureImportResult:
    """Receipt produced after atomically importing a verified capture bundle into a workspace."""

    relative_path: str
    apartment: Apartment
    diagnostics: StitchDiagnostics
    validation: ValidationReport
    imported_photos: int
    imported_recordings: int
    exif_stripped_count: int
    hook_result: Any = None


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_posix_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _check_safe_member_name(name: str) -> str:
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        raise CaptureBundleError(f"Niedozwolona nazwa pliku w ZIP: '{name}'.")
    if len(name) >= 2 and name[1] == ":" and name[0].isalpha():
        raise CaptureBundleError(f"Bezwzględna ścieżka dysku w ZIP: '{name}'.")
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise CaptureBundleError(f"Niedozwolony segment ścieżki (Zip Slip) w ZIP: '{name}'.")
    norm = posixpath.normpath(name)
    if norm != name:
        raise CaptureBundleError(f"Nieznormalizowana ścieżka w ZIP: '{name}'.")
    return norm


def _read_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    budget: int,
    *,
    max_ratio: float = MAX_CAPTURE_COMPRESSION_RATIO,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        with zf.open(info, "r") as fh:
            while True:
                chunk = fh.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > budget:
                    raise CaptureBundleError(
                        "Paczka ZIP przekracza dozwolony limit rozmiaru po rozpakowaniu (ochrona Zip Bomb)."
                    )
                if total > 0 and (info.compress_size <= 0 or (total / info.compress_size) > max_ratio):
                    raise CaptureBundleError(
                        f"Podejrzany współczynnik kompresji pliku '{info.filename}' (ochrona Zip Bomb)."
                    )
                chunks.append(chunk)
    except CaptureBundleError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError) as exc:
        raise CaptureBundleError(
            f"Nie udało się odczytać pliku '{info.filename}' z paczki ZIP (szyfrowany lub uszkodzony): {exc}"
        ) from exc
    return b"".join(chunks)


def pack_capture_zip(
    bundle: MobileCaptureBundle,
    *,
    photos_bytes: Mapping[str, bytes] | None = None,
    recordings_bytes: Mapping[str, bytes] | None = None,
    output_path: Path | str | None = None,
) -> bytes:
    """Pack a ``MobileCaptureBundle`` and optional assets into a verified ``.s2p-capture.zip``."""
    photos_map = dict(photos_bytes) if photos_bytes else {}
    recs_map = dict(recordings_bytes) if recordings_bytes else {}

    capture_bytes = (bundle.model_dump_json(indent=2) + "\n").encode("utf-8")
    entries: list[CaptureManifestEntry] = [
        CaptureManifestEntry(
            archive_path="capture.json",
            sha256=_sha256_hex(capture_bytes),
            size_bytes=len(capture_bytes),
        )
    ]
    files_to_write: list[tuple[str, bytes]] = [("capture.json", capture_bytes)]

    for pref in bundle.photos:
        data = photos_map.get(pref.archive_path)
        if data is None:
            raise CaptureBundleError(f"Brak bajtów zdjęcia '{pref.archive_path}' podczas pakowania ZIP.")
        digest = _sha256_hex(data)
        if digest != pref.sha256:
            raise CaptureBundleError(f"Niezgodny skrót SHA-256 zdjęcia '{pref.archive_path}'.")
        entries.append(
            CaptureManifestEntry(archive_path=pref.archive_path, sha256=digest, size_bytes=len(data))
        )
        files_to_write.append((pref.archive_path, data))

    for rref in bundle.recordings:
        data = recs_map.get(rref.archive_path)
        if data is None:
            raise CaptureBundleError(f"Brak bajtów nagrania '{rref.archive_path}' podczas pakowania ZIP.")
        digest = _sha256_hex(data)
        if digest != rref.sha256:
            raise CaptureBundleError(f"Niezgodny skrót SHA-256 nagrania '{rref.archive_path}'.")
        entries.append(
            CaptureManifestEntry(archive_path=rref.archive_path, sha256=digest, size_bytes=len(data))
        )
        files_to_write.append((rref.archive_path, data))

    manifest = CaptureBundleManifest(entries=tuple(entries))
    manifest_bytes = (manifest.model_dump_json(indent=2) + "\n").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        for arc_name, raw in files_to_write:
            zf.writestr(arc_name, raw)
    zip_bytes = buf.getvalue()

    if output_path is not None:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(zip_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            read_and_verify_capture_zip(zip_bytes)
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    return zip_bytes


def read_and_verify_capture_zip(raw_zip_bytes: bytes) -> ParsedCaptureBundle:
    """Safely validate a ``.s2p-capture.zip``, verify SHA-256 manifest, and strip EXIF from photos."""
    if not raw_zip_bytes:
        raise CaptureBundleError("Paczka ZIP jest pusta (0 B).")
    if len(raw_zip_bytes) > MAX_CAPTURE_ZIP_COMPRESSED_BYTES:
        raise CaptureBundleError("Paczka ZIP przekracza maksymalny limit rozmiaru (50 MB).")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise CaptureBundleError(f"Nieprawidłowy plik ZIP: {exc}") from exc

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_CAPTURE_ZIP_ENTRIES:
            raise CaptureBundleError(
                f"Paczka ZIP zawiera zbyt wiele plików ({len(infos)} > {MAX_CAPTURE_ZIP_ENTRIES})."
            )

        seen_lower: set[str] = set()
        contents: dict[str, bytes] = {}
        remaining = MAX_CAPTURE_ZIP_UNCOMPRESSED_BYTES
        for info in infos:
            if _is_posix_symlink(info):
                raise CaptureBundleError(
                    f"Wykryto niedozwolone dowiązanie symboliczne w ZIP: '{info.filename}'."
                )
            norm = _check_safe_member_name(info.filename)
            low = norm.lower()
            if low in seen_lower:
                raise CaptureBundleError(f"Zduplikowana ścieżka w paczce ZIP: '{norm}'.")
            seen_lower.add(low)
            if norm == "capture.json":
                budget = min(remaining, MAX_CAPTURE_JSON_BYTES)
                max_ratio = MAX_CAPTURE_JSON_COMPRESSION_RATIO
            elif norm == "manifest.json":
                budget = min(remaining, MAX_CAPTURE_MANIFEST_BYTES)
                max_ratio = MAX_CAPTURE_JSON_COMPRESSION_RATIO
            else:
                budget = remaining
                max_ratio = MAX_CAPTURE_COMPRESSION_RATIO
            data = _read_member_bounded(zf, info, budget, max_ratio=max_ratio)
            remaining -= len(data)
            contents[norm] = data

    if "capture.json" not in contents:
        raise CaptureBundleError("Brak wymaganego pliku 'capture.json' w paczce ZIP.")
    if "manifest.json" not in contents:
        raise CaptureBundleError("Brak wymaganego pliku 'manifest.json' w paczce ZIP.")
    if len(contents["capture.json"]) > MAX_CAPTURE_JSON_BYTES:
        raise CaptureBundleError("Plik 'capture.json' przekracza limit 5 MB.")

    try:
        manifest = CaptureBundleManifest.model_validate_json(contents["manifest.json"])
    except (ValidationError, ValueError) as exc:
        raise CaptureBundleError(f"Niepoprawny manifest.json w paczce ZIP: {exc}") from exc

    manifest_map = {e.archive_path: e for e in manifest.entries}
    if len(manifest_map) != len(manifest.entries):
        raise CaptureBundleError("Manifest SHA-256 zawiera zduplikowane ścieżki plików.")
    non_manifest_files = set(contents.keys()) - {"manifest.json"}
    if set(manifest_map.keys()) != non_manifest_files:
        raise CaptureBundleError("Manifest SHA-256 nie pokrywa dokładnie wszystkich plików w paczce ZIP.")
    for path_key, entry in manifest_map.items():
        data = contents[path_key]
        if len(data) != entry.size_bytes or _sha256_hex(data) != entry.sha256:
            raise CaptureBundleError(f"Niezgodny skrót SHA-256 lub rozmiar pliku '{path_key}'.")

    try:
        bundle = MobileCaptureBundle.model_validate_json(contents["capture.json"])
    except (ValidationError, ValueError) as exc:
        raise CaptureBundleError(f"Niepoprawny schemat capture.json: {exc}") from exc

    photos_bytes: dict[str, bytes] = {}
    photo_dims: dict[str, tuple[int, int]] = {}
    exif_stripped: list[str] = []
    for pref in bundle.photos:
        if pref.archive_path not in contents:
            raise CaptureBundleError(f"Brak zadeklarowanego zdjęcia '{pref.archive_path}' w paczce ZIP.")
        raw_img = contents[pref.archive_path]
        if _sha256_hex(raw_img) != pref.sha256:
            raise CaptureBundleError(f"Niezgodny skrót SHA-256 zdjęcia '{pref.archive_path}'.")
        try:
            sanitized = sanitize_photo_bytes(raw_img)
        except PhotoPdfError as exc:
            raise CaptureBundleError(f"Nieprawidłowe zdjęcie '{pref.archive_path}': {exc}") from exc
        photos_bytes[pref.archive_path] = sanitized.data
        photo_dims[pref.archive_path] = (sanitized.width_px, sanitized.height_px)
        if sanitized.had_exif:
            exif_stripped.append(pref.archive_path)

    recordings_bytes: dict[str, bytes] = {}
    for rref in bundle.recordings:
        if rref.archive_path not in contents:
            raise CaptureBundleError(f"Brak zadeklarowanego nagrania '{rref.archive_path}' w paczce ZIP.")
        raw_rec = contents[rref.archive_path]
        if len(raw_rec) > MAX_RECORDING_UPLOAD_BYTES:
            raise CaptureBundleError(f"Nagranie '{rref.archive_path}' przekracza limit rozmiaru.")
        if _sha256_hex(raw_rec) != rref.sha256:
            raise CaptureBundleError(f"Niezgodny skrót SHA-256 nagrania '{rref.archive_path}'.")
        recordings_bytes[rref.archive_path] = raw_rec

    return ParsedCaptureBundle(
        bundle=bundle,
        photos_bytes=photos_bytes,
        photo_dims=photo_dims,
        recordings_bytes=recordings_bytes,
        exif_stripped_paths=tuple(exif_stripped),
        manifest=manifest,
    )


def import_capture_into_workspace(
    parsed: ParsedCaptureBundle,
    store: WorkspaceStore,
    target_relative_path: str,
    *,
    allow_overwrite: bool = False,
    post_commit_hook: Callable[[str], Any] | None = None,
) -> CaptureImportResult:
    """Stitch, validate, and atomically import a verified capture bundle into ``store``."""
    apt, diag, report = stitch_capture_bundle(parsed.bundle)
    if not report.is_valid:
        errors = "; ".join(i.message for i in report.issues if i.severity.value == "ERROR")
        raise CaptureBundleError(f"Import zablokowany przez błędy walidacji modelu: {errors}")

    # Pre-validate all binary payloads, extensions, and photo attachments BEFORE writing anything.
    for pref in parsed.bundle.photos:
        if pref.archive_path not in parsed.photos_bytes or pref.archive_path not in parsed.photo_dims:
            raise CaptureBundleError(
                f"Brak danych binarnych zdjęcia '{pref.archive_path}' — użyj paczki .s2p-capture.zip."
            )
        el_id = pref.element_id if pref.element_kind != "general" else None
        if pref.element_kind != "general" and not el_id:
            raise CaptureBundleError(f"Zdjęcie '{pref.archive_path}' wymaga poprawnego element_id.")
    for rref in parsed.bundle.recordings:
        if rref.archive_path not in parsed.recordings_bytes:
            raise CaptureBundleError(
                f"Brak danych binarnych nagrania '{rref.archive_path}' — użyj paczki .s2p-capture.zip."
            )
        ext = Path(rref.archive_path).suffix.lower()
        if ext not in ALLOWED_RECORDING_EXTENSIONS:
            raise CaptureBundleError(
                f"Nieobsługiwane rozszerzenie nagrania '{rref.archive_path}' ({ext})."
            )

    # Snapshot previous apartment/dossier bytes for true atomic rollback on overwrite failures.
    apt_target = store.resolve_workspace_path(
        target_relative_path, require_json=True, forbid_final_symlink=True
    )
    apt_existed_before = apt_target.exists()
    apt_backup = (
        apt_target.read_bytes() if (apt_existed_before and apt_target.is_file() and allow_overwrite) else None
    )

    saved_path, _sha = store.write_apartment_atomic(
        target_relative_path,
        apt,
        create_only=not allow_overwrite,
        allow_overwrite=allow_overwrite,
    )
    norm_rel = store.to_relative_posix(saved_path)

    dossier_target = store.dossier_path(norm_rel)
    dossier_existed_before = dossier_target.exists()
    dossier_backup = dossier_target.read_bytes() if dossier_existed_before else None

    created_files: list[Path] = []
    attachments: list[PhotoAttachment] = []
    dossier_written = False
    hook_result: Any = None
    try:
        for idx, pref in enumerate(parsed.bundle.photos, start=1):
            clean_bytes = parsed.photos_bytes[pref.archive_path]
            leaf_name = Path(pref.archive_path).stem + ".jpg"
            saved_img, created = store.save_photo_upload_tracked(leaf_name, clean_bytes)
            if created:
                created_files.append(saved_img)
            w_px, h_px = parsed.photo_dims[pref.archive_path]
            el_id = pref.element_id if pref.element_kind != "general" else None
            attachments.append(
                PhotoAttachment(
                    photo_id=f"cap_ph_{idx:03d}_{_sha256_hex(clean_bytes)[:8]}",
                    relative_path=store.to_relative_posix(saved_img),
                    filename=saved_img.name,
                    sha256=_sha256_hex(clean_bytes),
                    caption=pref.caption,
                    linked_element_kind=pref.element_kind,
                    linked_element_id=el_id,
                    width_px=w_px,
                    height_px=h_px,
                    content_type="image/jpeg",
                )
            )
        if attachments:
            dossier = DocumentationDossier(
                schema_version="1.0",
                project_id=apt.project_id,
                linked_relative_path=norm_rel,
                photos=tuple(attachments),
            )
            store.write_dossier(dossier)
            dossier_written = True

        rec_count = 0
        for rref in parsed.bundle.recordings:
            rec_bytes = parsed.recordings_bytes[rref.archive_path]
            saved_rec, created = store.save_recording_upload_tracked(Path(rref.archive_path).name, rec_bytes)
            if created:
                created_files.append(saved_rec)
            rec_count += 1

        if post_commit_hook is not None:
            hook_result = post_commit_hook(norm_rel)
    except Exception:
        if dossier_written:
            if dossier_backup is not None:
                try:
                    _write_atomic(dossier_target, dossier_backup, "Przywracanie dossier po błędzie.")
                except OSError:
                    pass
            elif not dossier_existed_before:
                dossier_target.unlink(missing_ok=True)
        for path in created_files:
            path.unlink(missing_ok=True)
        if apt_backup is not None:
            try:
                _write_atomic(saved_path, apt_backup, "Przywracanie projektu po błędzie.")
            except OSError:
                pass
        elif not apt_existed_before:
            saved_path.unlink(missing_ok=True)
        raise

    return CaptureImportResult(
        relative_path=norm_rel,
        apartment=apt,
        diagnostics=diag,
        validation=report,
        imported_photos=len(attachments),
        imported_recordings=rec_count,
        exif_stripped_count=len(parsed.exif_stripped_paths),
        hook_result=hook_result,
    )
