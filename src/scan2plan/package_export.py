"""Transactional ZIP documentation package builder and integrity verifier (v0.6 – TASK 006C).

Safety guarantees:
- Built from ONE immutable ``DocumentationContext`` snapshot (single ``Apartment`` + single revision).
- Uses strictly fixed flat archive paths (zero user-supplied filenames, zero host paths in manifest).
- Copies ONLY sanitized metadata-free JPEG photos (EXIF/GPS/XMP/IPTC/ICC/COM stripped) into ``03_zdjecia/``.
- Writes to a temporary ZIP in ``target.parent``, runs ``verify_zip_package()`` (``testzip()``,
  Zip Slip, POSIX symlink, zip-bomb size/count, SHA-256 manifest parity, EXIF absence, host path leak),
  then atomically replaces ``target``.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scan2plan.documentation import (
    DRAFT_DOCUMENT_NOTICE,
    GEOMETRIC_AREA_NOTE,
    MAX_DOSSIER_PHOTOS,
    DocumentationContext,
    DocumentationDossier,
    build_documentation_context,
    sanitize_xml_text,
)
from scan2plan.docx_export import export_docx
from scan2plan.dxf_export import export_dxf
from scan2plan.models import Apartment
from scan2plan.pdf_export import export_pdf
from scan2plan.photo_pdf_export import (
    PhotoPdfError,
    SanitizedPhoto,
    _read_photo_bounded,
    _resolve_photo_file,
    export_photo_pdf,
    sanitize_photo_bytes,
)
from scan2plan.svg_export import export_svg
from scan2plan.xlsx_export import export_xlsx

MAX_ZIP_ENTRIES: int = 200
MAX_ZIP_UNCOMPRESSED_BYTES: int = 250 * 1024 * 1024  # 250 MB zip-bomb guard
_SAFE_ARCHIVE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ZipVerificationError(RuntimeError):
    """Raised when a generated documentation ZIP fails post-export integrity checks."""

    def __init__(self, result: ZipVerificationResult) -> None:
        self.result = result
        super().__init__(
            "Wygenerowana paczka ZIP nie przeszła kontroli integralności: "
            + "; ".join(result.failure_reasons)
        )


class ManifestEntry(BaseModel):
    """One verified artifact inside a Scan2Plan AI documentation ZIP package."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    archive_path: str
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PackageManifest(BaseModel):
    """Self-describing SHA-256 manifest stored at ``manifest.json`` (zero host paths)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: Literal["1.0"] = "1.0"
    draft_notice: str = DRAFT_DOCUMENT_NOTICE
    project_id: str
    project_name: str
    schema_version: str
    revision: int = Field(ge=0)
    generated_at_utc: str
    geometric_area_note: str = GEOMETRIC_AREA_NOTE
    validation_status: str
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    entries: tuple[ManifestEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class ZipVerificationResult:
    """Result of verifying a documentation ZIP archive."""

    path: Path
    entry_count: int
    total_uncompressed_bytes: int
    crc_ok: bool
    manifest_verified: bool
    draft_notice_verified: bool
    no_zip_slip_or_symlinks: bool
    photos_stripped_of_exif: bool
    leaked_host_path: bool
    failure_reasons: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.failure_reasons) == 0


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_photo_archive_path(index: int, photo_id: str) -> str:
    slug = _SAFE_ARCHIVE_ID_RE.sub("_", photo_id).strip("_-")[:40] or "foto"
    return f"03_zdjecia/{index:02d}_{slug}.jpg"


_BIDI_CONTROL_CHARS = frozenset(
    {
        "\u200b",
        "\u200e",
        "\u200f",
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
        "\ufeff",
    }
)


def _is_unsafe_archive_name(name: str) -> bool:
    if not name or "\\" in name or name.startswith("/") or name.endswith("/") or _WIN_DRIVE_RE.match(name):
        return True
    if any(
        ord(ch) < 0x20 or (0x7F <= ord(ch) <= 0x9F) or ch in _BIDI_CONTROL_CHARS
        for ch in name
    ):
        return True
    parts = name.split("/")
    return "" in parts or ".." in parts or "." in parts


def _build_readme_text(ctx: DocumentationContext, *, included_files: list[str]) -> str:
    lines = [
        ctx.draft_notice,
        "=" * len(ctx.draft_notice),
        "",
        f"Projekt: {sanitize_xml_text(ctx.apartment.name)} ({sanitize_xml_text(ctx.apartment.project_id)})",
        f"Schemat Apartment: {ctx.apartment.schema_version} | Rewizja: r{ctx.revision}",
        f"Wygenerowano (UTC): {ctx.generated_at_utc}",
        f"Status walidacji: {ctx.validation.status.polish_label} "
        f"(błędy: {ctx.validation.error_count}, ostrzeżenia: {ctx.validation.warning_count})",
        "",
        ctx.geometric_area_note,
        "",
        "Ważne zastrzeżenia:",
        "- Dokumentacja ma charakter wyłącznie roboczy i nie stanowi formalnego projektu budowlanego.",
        "- Paczka nie zawiera podpisów, pieczątek ani wygenerowanych numerów uprawnień.",
        "- Zdjęcia w katalogu 03_zdjecia/ i w dokumencie foto PDF zostały oczyszczone z metadanych EXIF/GPS/XMP/IPTC.",
        "- Brakujące wymiary oznaczono jako 'brak danych' (nigdy nie zastępowane zerem).",
        "",
        "Zawartość paczki:",
    ]
    for apath in included_files:
        lines.append(f"  - {apath}")
    lines.append("  - manifest.json")
    return "\n".join(lines) + "\n"


def _read_zip_member_bounded(zf: zipfile.ZipFile, name: str, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with zf.open(name, mode="r") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Element '{name}' przekracza bezpieczny limit rozmiaru po rozpakowaniu.")
            chunks.append(chunk)
    return b"".join(chunks)


_FORBIDDEN_PHOTO_META_MARKERS = (
    b"Exif\x00\x00",
    b"http://ns.adobe.com/xap",
    b"ICC_PROFILE",
)


def verify_zip_package(
    zip_path: Path,
    *,
    expected_manifest: PackageManifest | None = None,
    forbidden_host_path: Path | None = None,
) -> ZipVerificationResult:
    """Audit a documentation ZIP archive for CRC, Zip Slip, symlinks, zip bombs, SHA-256, and EXIF."""
    reasons: list[str] = []
    crc_ok = False
    manifest_verified = False
    draft_ok = False
    no_slip = True
    exif_clean = True
    leaked_host = False
    entry_count = 0
    total_bytes = 0

    host_str = str(forbidden_host_path.resolve()) if forbidden_host_path is not None else ""

    with zipfile.ZipFile(zip_path, mode="r") as zf:
        infos = zf.infolist()
        entry_count = len(infos)
        # 1. Pre-flight limits, Zip Slip, POSIX symlinks, and duplicate checks BEFORE decompressing anything!
        if entry_count > MAX_ZIP_ENTRIES:
            reasons.append(f"Paczka ZIP przekracza limit liczby plików ({entry_count} > {MAX_ZIP_ENTRIES}).")
            return ZipVerificationResult(
                path=zip_path,
                entry_count=entry_count,
                total_uncompressed_bytes=0,
                crc_ok=False,
                manifest_verified=False,
                draft_notice_verified=False,
                no_zip_slip_or_symlinks=False,
                photos_stripped_of_exif=False,
                leaked_host_path=False,
                failure_reasons=tuple(reasons),
            )

        seen_names: set[str] = set()
        for info in infos:
            if _is_unsafe_archive_name(info.filename):
                no_slip = False
                reasons.append(f"Niedozwolona ścieżka w archiwum ZIP (Zip Slip): '{info.filename}'.")
            mode = info.external_attr >> 16
            ftype = stat.S_IFMT(mode)
            if ftype not in (0, stat.S_IFREG):
                no_slip = False
                reasons.append(
                    f"Wykryto niedozwolony typ pliku POSIX (mode={oct(mode)}) w archiwum ZIP: '{info.filename}'."
                )
            if info.filename in seen_names:
                reasons.append(f"Duplikat wpisu w archiwum ZIP: '{info.filename}'.")
            seen_names.add(info.filename)
            total_bytes += max(0, info.file_size)

        if total_bytes > MAX_ZIP_UNCOMPRESSED_BYTES:
            reasons.append(
                f"Rozmiar rozpakowanej paczki ZIP przekracza limit bezpieczeństwa "
                f"({total_bytes} > {MAX_ZIP_UNCOMPRESSED_BYTES} B)."
            )
            return ZipVerificationResult(
                path=zip_path,
                entry_count=entry_count,
                total_uncompressed_bytes=total_bytes,
                crc_ok=False,
                manifest_verified=False,
                draft_notice_verified=False,
                no_zip_slip_or_symlinks=no_slip,
                photos_stripped_of_exif=False,
                leaked_host_path=False,
                failure_reasons=tuple(reasons),
            )

        # 2. Stream-bounded decompression + CRC check (never lets spoofed headers trigger OOM).
        budget = MAX_ZIP_UNCOMPRESSED_BYTES
        member_bytes: dict[str, bytes] = {}
        try:
            for info in infos:
                data = _read_zip_member_bounded(zf, info.filename, budget)
                budget -= len(data)
                if info.filename not in member_bytes:
                    member_bytes[info.filename] = data
            crc_ok = True
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError) as exc:
            crc_ok = False
            reasons.append(f"Błąd integralności / CRC-32 w pliku ZIP: {exc}")

        if "manifest.json" not in seen_names:
            reasons.append("Brak pliku manifest.json w archiwum ZIP.")
        elif "manifest.json" in member_bytes:
            raw_manifest = member_bytes["manifest.json"]
            manifest_text = raw_manifest.decode("utf-8", errors="replace")
            if host_str and _contains_forbidden_path(manifest_text, (host_str,)):
                leaked_host = True
                reasons.append("Wykryto wyciek ścieżki hosta w manifest.json.")
            try:
                manifest = PackageManifest.model_validate_json(raw_manifest)
            except Exception as exc:
                reasons.append(f"Nieprawidłowy plik manifest.json: {exc}")
                manifest = None

            if manifest is not None:
                if expected_manifest is not None and manifest != expected_manifest:
                    reasons.append("Manifest w archiwum ZIP nie zgadza się z oczekiwanym manifestem.")

                manifest_paths = {e.archive_path for e in manifest.entries}
                actual_non_manifest = seen_names - {"manifest.json"}
                if manifest_paths != actual_non_manifest:
                    extras = sorted(actual_non_manifest - manifest_paths)
                    missing = sorted(manifest_paths - actual_non_manifest)
                    if extras:
                        reasons.append(f"Nieujęte w manifeście pliki w ZIP: {', '.join(extras[:5])}.")
                    if missing:
                        reasons.append(f"Brakujące pliki z manifestu w ZIP: {', '.join(missing[:5])}.")
                else:
                    all_hashes_ok = True
                    for entry in manifest.entries:
                        data = member_bytes.get(entry.archive_path)
                        if data is None:
                            all_hashes_ok = False
                            reasons.append(f"Nie udało się odczytać wpisu '{entry.archive_path}'.")
                            continue
                        if len(data) != entry.size_bytes:
                            all_hashes_ok = False
                            reasons.append(
                                f"Niezgodny rozmiar '{entry.archive_path}' ({len(data)} != {entry.size_bytes})."
                            )
                        elif _sha256_bytes(data) != entry.sha256:
                            all_hashes_ok = False
                            reasons.append(f"Niezgodny skrót SHA-256 pliku '{entry.archive_path}'.")
                        if entry.archive_path.startswith("03_zdjecia/") and any(
                            marker in data for marker in _FORBIDDEN_PHOTO_META_MARKERS
                        ):
                            exif_clean = False
                            reasons.append(f"Wykryto metadane obrazu w zdjęciu '{entry.archive_path}'.")
                        if host_str and entry.archive_path.endswith((".json", ".txt", ".svg", ".dxf")):
                            if _contains_forbidden_path(
                                data.decode("utf-8", errors="replace"), (host_str,)
                            ):
                                leaked_host = True
                                reasons.append(f"Wykryto wyciek ścieżki hosta w '{entry.archive_path}'.")
                    manifest_verified = all_hashes_ok

                readme_ok = False
                if "README_PACZKI.txt" in member_bytes:
                    readme_text = member_bytes["README_PACZKI.txt"].decode("utf-8", errors="replace")
                    readme_ok = DRAFT_DOCUMENT_NOTICE in readme_text
                draft_ok = (DRAFT_DOCUMENT_NOTICE in manifest.draft_notice) and readme_ok
                if not draft_ok:
                    reasons.append("Brak klauzuli roboczej w manifest.json lub README_PACZKI.txt.")

        # Fallback leak scan even when manifest.json is missing/invalid.
        if host_str and not leaked_host:
            for apath, data in member_bytes.items():
                if apath.endswith((".json", ".txt", ".svg", ".dxf")) and _contains_forbidden_path(
                    data.decode("utf-8", errors="replace"), (host_str,)
                ):
                    leaked_host = True
                    reasons.append(f"Wykryto wyciek ścieżki hosta w '{apath}'.")

    return ZipVerificationResult(
        path=zip_path,
        entry_count=entry_count,
        total_uncompressed_bytes=total_bytes,
        crc_ok=crc_ok,
        manifest_verified=manifest_verified,
        draft_notice_verified=draft_ok,
        no_zip_slip_or_symlinks=no_slip,
        photos_stripped_of_exif=exif_clean,
        leaked_host_path=leaked_host,
        failure_reasons=tuple(reasons),
    )


def export_documentation_package(
    apartment: Apartment,
    output_path: Path,
    dossier: DocumentationDossier | None = None,
    photo_root: Path | None = None,
    *,
    linked_relative_path: str | None = None,
    revision: int = 0,
    generated_at_utc: str | None = None,
    pdf_scale: int | None = None,
    paper_size: Literal["A4", "A3"] = "A4",
    include_underlay_in_svg: bool = False,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
    resolved_underlay_path: Path | None = None,
    include_docx: bool = True,
    include_xlsx: bool = True,
    include_photo_pdf: bool = True,
    include_floor_plan_in_docx: bool = True,
    preloaded_photo_bytes: Mapping[str, bytes] | None = None,
) -> ZipVerificationResult:
    """Build and verify a complete transactional documentation ZIP from ONE Apartment snapshot."""
    ctx = build_documentation_context(
        apartment,
        dossier,
        linked_relative_path=linked_relative_path,
        revision=revision,
        generated_at_utc=generated_at_utc,
    )
    if len(ctx.dossier.photos) > MAX_DOSSIER_PHOTOS:
        raise PhotoPdfError(f"Liczba zdjęć przekracza limit ({MAX_DOSSIER_PHOTOS}).")

    # Pre-validate and sanitize photos ONCE (reused identically in 03_zdjecia/ and dokumentacja_foto.pdf).
    cleaned_photos: list[tuple[str, bytes]] = []
    cleaned_by_id: dict[str, SanitizedPhoto] = {}
    if ctx.dossier.photos:
        for idx, photo in enumerate(ctx.dossier.photos, start=1):
            if preloaded_photo_bytes is not None and photo.photo_id in preloaded_photo_bytes:
                raw_bytes = preloaded_photo_bytes[photo.photo_id]
            else:
                if photo_root is None:
                    raise PhotoPdfError("Wymagany jest katalog 'photo_root' do bezpiecznego spakowania zdjęć.")
                resolved = _resolve_photo_file(photo_root, photo.relative_path)
                raw_bytes = _read_photo_bounded(resolved)
            cleaned = sanitize_photo_bytes(raw_bytes)
            cleaned_by_id[photo.photo_id] = cleaned
            cleaned_photos.append((_safe_photo_archive_path(idx, photo.photo_id), cleaned.data))

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.stem}.tmp.", suffix=".zip")
    tmp_zip = Path(tmp_name)

    try:
        os.close(fd)
        with tempfile.TemporaryDirectory(prefix="scan2plan_pkg_") as stage_dir_str:
            stage = Path(stage_dir_str)
            staged_files: list[tuple[str, bytes]] = []

            def _add_file(archive_path: str, local_path: Path) -> None:
                data = local_path.read_bytes()
                staged_files.append((archive_path, data))

            # 01_rzut: DXF, PDF, SVG, JSON (all from the SAME snapshot ctx.apartment)
            dxf_p = stage / "inventory.dxf"
            export_dxf(ctx.apartment, dxf_p)
            _add_file("01_rzut/inventory.dxf", dxf_p)

            pdf_p = stage / "inventory.pdf"
            export_pdf(ctx.apartment, pdf_p, scale=pdf_scale, paper_size=paper_size)
            _add_file("01_rzut/inventory.pdf", pdf_p)

            svg_p = stage / "inventory.svg"
            export_svg(
                ctx.apartment,
                svg_p,
                include_underlay=include_underlay_in_svg,
                underlay_base_dir=underlay_base_dir,
                allowed_root=allowed_root,
                resolved_underlay_path=resolved_underlay_path,
            )
            _add_file("01_rzut/inventory.svg", svg_p)

            apt_bytes = (ctx.apartment.model_dump_json(indent=2) + "\n").encode("utf-8")
            staged_files.append(("01_rzut/apartment.json", apt_bytes))

            # 02_dokumentacja: DOCX, XLSX, photo PDF
            if include_docx:
                docx_p = stage / "karta_lokalu.docx"
                export_docx(
                    ctx.apartment,
                    docx_p,
                    ctx.dossier,
                    linked_relative_path=ctx.dossier.linked_relative_path,
                    revision=ctx.revision,
                    generated_at_utc=ctx.generated_at_utc,
                    include_floor_plan=include_floor_plan_in_docx,
                )
                _add_file("02_dokumentacja/karta_lokalu.docx", docx_p)

            if include_xlsx:
                xlsx_p = stage / "zestawienie.xlsx"
                export_xlsx(
                    ctx.apartment,
                    xlsx_p,
                    ctx.dossier,
                    linked_relative_path=ctx.dossier.linked_relative_path,
                    revision=ctx.revision,
                    generated_at_utc=ctx.generated_at_utc,
                )
                _add_file("02_dokumentacja/zestawienie.xlsx", xlsx_p)

            if include_photo_pdf:
                photo_pdf_p = stage / "dokumentacja_foto.pdf"
                export_photo_pdf(
                    ctx.apartment,
                    photo_pdf_p,
                    ctx.dossier,
                    photo_root=photo_root,
                    linked_relative_path=ctx.dossier.linked_relative_path,
                    revision=ctx.revision,
                    generated_at_utc=ctx.generated_at_utc,
                    preloaded_sanitized_photos=cleaned_by_id,
                )
                _add_file("02_dokumentacja/dokumentacja_foto.pdf", photo_pdf_p)

            # 03_zdjecia: sanitized metadata-free JPEGs ONLY
            staged_files.extend(cleaned_photos)

            # 04_raporty: validation.json
            val_bytes = (ctx.validation.model_dump_json(indent=2) + "\n").encode("utf-8")
            staged_files.append(("04_raporty/validation.json", val_bytes))

            # README_PACZKI.txt
            readme_bytes = _build_readme_text(
                ctx, included_files=[ap for ap, _ in staged_files]
            ).encode("utf-8")
            staged_files.append(("README_PACZKI.txt", readme_bytes))

            entries = tuple(
                ManifestEntry(
                    archive_path=ap,
                    size_bytes=len(data),
                    sha256=_sha256_bytes(data),
                )
                for ap, data in staged_files
            )
            manifest = PackageManifest(
                project_id=ctx.apartment.project_id,
                project_name=ctx.apartment.name,
                schema_version=ctx.apartment.schema_version,
                revision=ctx.revision,
                generated_at_utc=ctx.generated_at_utc,
                validation_status=ctx.validation.status.value,
                error_count=ctx.validation.error_count,
                warning_count=ctx.validation.warning_count,
                entries=entries,
            )
            manifest_bytes = (manifest.model_dump_json(indent=2) + "\n").encode("utf-8")

            with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for ap, data in staged_files:
                    zi = zipfile.ZipInfo(filename=ap, date_time=(2026, 1, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    zi.external_attr = 0o644 << 16  # explicit regular file mode (never symlink)
                    zf.writestr(zi, data)
                mzi = zipfile.ZipInfo(filename="manifest.json", date_time=(2026, 1, 1, 0, 0, 0))
                mzi.compress_type = zipfile.ZIP_DEFLATED
                mzi.external_attr = 0o644 << 16
                zf.writestr(mzi, manifest_bytes)

        result = verify_zip_package(
            tmp_zip,
            expected_manifest=manifest,
            forbidden_host_path=photo_root,
        )
        if not result.is_valid:
            raise ZipVerificationError(result)
        os.replace(tmp_zip, target)
    except BaseException:
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return ZipVerificationResult(
        path=target,
        entry_count=result.entry_count,
        total_uncompressed_bytes=result.total_uncompressed_bytes,
        crc_ok=result.crc_ok,
        manifest_verified=result.manifest_verified,
        draft_notice_verified=result.draft_notice_verified,
        no_zip_slip_or_symlinks=result.no_zip_slip_or_symlinks,
        photos_stripped_of_exif=result.photos_stripped_of_exif,
        leaked_host_path=result.leaked_host_path,
        failure_reasons=result.failure_reasons,
    )


# ---------------------------------------------------------------------------
# v0.7 – Differential Inventory transactional ZIP package
# ---------------------------------------------------------------------------


class DiffPackageManifest(BaseModel):
    """Self-describing SHA-256 manifest for a differential inventory ZIP (zero host paths)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: Literal["1.0"] = "1.0"
    package_kind: Literal["differential_inventory"] = "differential_inventory"
    draft_notice: str = DRAFT_DOCUMENT_NOTICE
    baseline_project_id: str
    target_project_id: str
    baseline_state: str
    target_state: str
    diff_mode: str
    tolerance_m: float
    generated_at_utc: str
    geometric_area_note: str = GEOMETRIC_AREA_NOTE
    structural_warning_count: int = Field(ge=0)
    critical_warning_count: int = Field(ge=0)
    includes_docs: bool = False
    entries: tuple[ManifestEntry, ...] = ()


def _redact_host_strings(value: str | None, forbidden: tuple[str, ...]) -> str | None:
    if value is None:
        return None
    cleaned = value
    for s in forbidden:
        if not s:
            continue
        cleaned = cleaned.replace(s, "[ukryta_sciezka]")
        escaped = s.replace("\\", "\\\\")
        if escaped != s:
            cleaned = cleaned.replace(escaped, "[ukryta_sciezka]")
    return cleaned


def _build_diff_readme_text(
    diff: object,
    *,
    generated_at_utc: str,
    included_files: list[str],
    includes_docs: bool,
) -> str:
    from scan2plan.diff_engine import ApartmentDiff

    assert isinstance(diff, ApartmentDiff)
    lines = [
        DRAFT_DOCUMENT_NOTICE,
        "=" * len(DRAFT_DOCUMENT_NOTICE),
        "",
        (
            f"Porównanie: {sanitize_xml_text(diff.baseline_project_id)} ({diff.baseline_state.value}) "
            f"→ {sanitize_xml_text(diff.target_project_id)} ({diff.target_state.value})"
        ),
        f"Tryb dopasowania: {diff.options.mode.value} | Tolerancja: {diff.options.tolerance_m} m",
        f"Wygenerowano (UTC): {generated_at_utc}",
        (
            f"Ostrzeżenia konstrukcyjne: {diff.summary.structural_warning_count} "
            f"(krytyczne: {diff.summary.critical_warning_count})"
        ),
        f"Zawiera raporty DOCX/XLSX [docs]: {'tak' if includes_docs else 'nie'}",
        "",
        GEOMETRIC_AREA_NOTE,
        "",
        "Ważne zastrzeżenia:",
        "- Dokumentacja ma charakter wyłącznie roboczy i nie stanowi formalnego projektu budowlanego.",
        "- Typ konstrukcyjny 'nieznany' nie oznacza ściany działowej.",
        "- Paczka nie zawiera podpisów, pieczątek ani wygenerowanych numerów uprawnień.",
        "- Brakujące wymiary oznaczono jako 'brak danych' (nigdy nie zastępowane zerem).",
        "",
        "Zawartość paczki:",
    ]
    for apath in included_files:
        lines.append(f"  - {apath}")
    lines.append("  - manifest.json")
    return "\n".join(lines) + "\n"


def _contains_forbidden_path(text: str, forbidden: tuple[str, ...]) -> bool:
    for s in forbidden:
        if not s:
            continue
        if s in text:
            return True
        if s.replace("\\", "\\\\") in text:
            return True
    return False


def verify_diff_zip_package(
    zip_path: Path,
    *,
    expected_manifest: DiffPackageManifest | None = None,
    forbidden_host_path: Path | None = None,
    forbidden_host_paths: tuple[Path, ...] = (),
) -> ZipVerificationResult:
    """Audit a differential inventory ZIP archive for CRC, Zip Slip, symlinks, zip bombs, and SHA-256."""
    from pydantic import ValidationError

    reasons: list[str] = []
    crc_ok = False
    manifest_verified = False
    draft_ok = False
    no_slip = True
    leaked_host = False
    entry_count = 0
    total_bytes = 0
    host_candidates: list[str] = []
    for p in (*((forbidden_host_path,) if forbidden_host_path is not None else ()), *forbidden_host_paths):
        s = str(p.resolve())
        if s and s not in host_candidates:
            host_candidates.append(s)
    forbidden_strs = tuple(host_candidates)

    with zipfile.ZipFile(zip_path, mode="r") as zf:
        infos = zf.infolist()
        entry_count = len(infos)
        if entry_count > MAX_ZIP_ENTRIES:
            reasons.append(f"Paczka ZIP przekracza limit liczby plików ({entry_count} > {MAX_ZIP_ENTRIES}).")
            return ZipVerificationResult(
                path=zip_path,
                entry_count=entry_count,
                total_uncompressed_bytes=0,
                crc_ok=False,
                manifest_verified=False,
                draft_notice_verified=False,
                no_zip_slip_or_symlinks=False,
                photos_stripped_of_exif=True,
                leaked_host_path=False,
                failure_reasons=tuple(reasons),
            )

        seen_names: set[str] = set()
        for info in infos:
            if _is_unsafe_archive_name(info.filename):
                no_slip = False
                reasons.append(f"Niedozwolona ścieżka w archiwum ZIP (Zip Slip): '{info.filename}'.")
            mode = info.external_attr >> 16
            ftype = stat.S_IFMT(mode)
            if ftype != 0 and ftype != stat.S_IFREG:
                no_slip = False
                reasons.append(f"Wykryto niedozwolony typ pliku POSIX (symlink/special) w archiwum ZIP: '{info.filename}'.")
            if info.filename in seen_names:
                reasons.append(f"Duplikat wpisu w archiwum ZIP: '{info.filename}'.")
            seen_names.add(info.filename)
            total_bytes += max(0, info.file_size)

        if total_bytes > MAX_ZIP_UNCOMPRESSED_BYTES:
            reasons.append(
                f"Rozmiar rozpakowanej paczki ZIP przekracza limit ({total_bytes} > {MAX_ZIP_UNCOMPRESSED_BYTES} B)."
            )
            return ZipVerificationResult(
                path=zip_path,
                entry_count=entry_count,
                total_uncompressed_bytes=total_bytes,
                crc_ok=False,
                manifest_verified=False,
                draft_notice_verified=False,
                no_zip_slip_or_symlinks=no_slip,
                photos_stripped_of_exif=True,
                leaked_host_path=False,
                failure_reasons=tuple(reasons),
            )

        budget = MAX_ZIP_UNCOMPRESSED_BYTES
        member_bytes: dict[str, bytes] = {}
        try:
            for info in infos:
                data = _read_zip_member_bounded(zf, info.filename, budget)
                budget -= len(data)
                if info.filename not in member_bytes:
                    member_bytes[info.filename] = data
            crc_ok = True
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError) as exc:
            crc_ok = False
            reasons.append(f"Błąd integralności / CRC-32 w pliku ZIP: {exc}")

        if "manifest.json" not in seen_names or "manifest.json" not in member_bytes:
            reasons.append("Brak pliku manifest.json w archiwum ZIP.")
        else:
            raw_manifest = member_bytes["manifest.json"]
            manifest_text = raw_manifest.decode("utf-8", errors="replace")
            if _contains_forbidden_path(manifest_text, forbidden_strs):
                leaked_host = True
                reasons.append("Wykryto wyciek ścieżki hosta w manifest.json.")
            try:
                manifest = DiffPackageManifest.model_validate_json(raw_manifest)
            except (ValidationError, ValueError) as exc:
                reasons.append(f"Nieprawidłowy plik manifest.json: {exc}")
                manifest = None

            if manifest is not None:
                if expected_manifest is not None and manifest != expected_manifest:
                    reasons.append("Manifest w archiwum ZIP różni się od oczekiwanego manifestu.")
                manifest_paths = {e.archive_path for e in manifest.entries}
                actual_non_manifest = seen_names - {"manifest.json"}
                if manifest_paths != actual_non_manifest:
                    reasons.append("Lista plików w ZIP nie odpowiada zawartości manifest.json.")
                else:
                    all_hashes_ok = True
                    for entry in manifest.entries:
                        data = member_bytes.get(entry.archive_path)
                        if data is None or len(data) != entry.size_bytes:
                            all_hashes_ok = False
                            reasons.append(f"Niezgodny rozmiar pliku '{entry.archive_path}'.")
                        elif _sha256_bytes(data) != entry.sha256:
                            all_hashes_ok = False
                            reasons.append(f"Niezgodny skrót SHA-256 pliku '{entry.archive_path}'.")
                    manifest_verified = all_hashes_ok
                draft_ok = DRAFT_DOCUMENT_NOTICE in manifest.draft_notice
                if not draft_ok:
                    reasons.append("Brak klauzuli roboczej w manifest.json.")

        if "README_PACZKI.txt" not in member_bytes:
            draft_ok = False
            reasons.append("Brak pliku README_PACZKI.txt w archiwum ZIP.")
        else:
            readme_text = member_bytes["README_PACZKI.txt"].decode("utf-8", errors="replace")
            if DRAFT_DOCUMENT_NOTICE not in readme_text:
                draft_ok = False
                reasons.append("Brak klauzuli roboczej w README_PACZKI.txt.")

        # Scan text members (diff.json, README, SVG, DXF) for leaked host paths.
        if forbidden_strs:
            for apath, data in member_bytes.items():
                if apath == "manifest.json":
                    continue
                if apath.endswith((".json", ".txt", ".svg", ".dxf")) and _contains_forbidden_path(
                    data.decode("utf-8", errors="replace"), forbidden_strs
                ):
                    leaked_host = True
                    reasons.append(f"Wykryto wyciek ścieżki hosta w pliku '{apath}'.")

    return ZipVerificationResult(
        path=zip_path,
        entry_count=entry_count,
        total_uncompressed_bytes=total_bytes,
        crc_ok=crc_ok,
        manifest_verified=manifest_verified,
        draft_notice_verified=draft_ok,
        no_zip_slip_or_symlinks=no_slip,
        photos_stripped_of_exif=True,
        leaked_host_path=leaked_host,
        failure_reasons=tuple(reasons),
    )


def export_diff_package(
    diff: object,
    baseline: Apartment,
    target: Apartment,
    output_path: Path | str,
    *,
    scale: int | None = None,
    paper: str = "A4",
    include_docs: bool = True,
    generated_at_utc: str | None = None,
) -> ZipVerificationResult:
    """Build a transactional differential inventory ZIP package with SHA-256 manifest."""
    from datetime import UTC, datetime

    from scan2plan.diff_dxf_export import export_diff_dxf
    from scan2plan.diff_engine import ApartmentDiff, DiffViewMode
    from scan2plan.diff_pdf_export import export_diff_pdf, export_diff_report_pdf
    from scan2plan.diff_svg_export import export_diff_svg, validate_diff_matches_apartments

    if not isinstance(diff, ApartmentDiff):
        raise TypeError("Parametr 'diff' musi być instancją ApartmentDiff.")
    validate_diff_matches_apartments(diff, baseline, target)

    if include_docs:
        from scan2plan.diff_docs_export import export_diff_docx, export_diff_xlsx
        from scan2plan.docx_export import _require_python_docx
        from scan2plan.xlsx_export import _require_openpyxl

        _require_openpyxl()
        _require_python_docx()

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ts_utc = generated_at_utc or datetime.now(UTC).isoformat()

    forbidden_paths: list[Path] = [out.parent]
    for raw_p in (diff.baseline_path, diff.target_path):
        if raw_p:
            p = Path(raw_p)
            if p.parent != Path("."):
                forbidden_paths.append(p.parent)
    forbidden_tuple = tuple(dict.fromkeys(p.resolve() for p in forbidden_paths))
    forbidden_strs = tuple(str(p) for p in forbidden_tuple)

    fd, tmp_name = tempfile.mkstemp(prefix=".scan2plan_diff_pkg_", suffix=".zip", dir=str(out.parent))
    tmp_zip = Path(tmp_name)

    try:
        os.close(fd)
        with tempfile.TemporaryDirectory(prefix="scan2plan_diff_stage_") as stage_dir:
            stage = Path(stage_dir)
            staged_files: list[tuple[str, bytes]] = []

            def _add_file(archive_path: str, file_path: Path) -> None:
                staged_files.append((archive_path, file_path.read_bytes()))

            # Strip local host paths and redact any host path embedded in labels/names/ids/warnings.
            sanitized_b_pid = _redact_host_strings(diff.baseline_project_id, forbidden_strs) or "baseline"
            sanitized_t_pid = _redact_host_strings(diff.target_project_id, forbidden_strs) or "target"
            sanitized_warnings = tuple(
                w.model_copy(
                    update={
                        "code": _redact_host_strings(w.code, forbidden_strs) or w.code,
                        "element_id": _redact_host_strings(w.element_id, forbidden_strs) or w.element_id,
                        "message_pl": _redact_host_strings(w.message_pl, forbidden_strs) or "",
                    }
                )
                for w in diff.structural_warnings
            )
            sanitized_rooms = tuple(
                r.model_copy(
                    update={
                        "diff_id": _redact_host_strings(r.diff_id, forbidden_strs) or r.diff_id,
                        "baseline_id": _redact_host_strings(r.baseline_id, forbidden_strs),
                        "target_id": _redact_host_strings(r.target_id, forbidden_strs),
                        "baseline_name": _redact_host_strings(r.baseline_name, forbidden_strs),
                        "target_name": _redact_host_strings(r.target_name, forbidden_strs),
                    }
                )
                for r in diff.rooms
            )
            sanitized_walls = tuple(
                w.model_copy(
                    update={
                        "diff_id": _redact_host_strings(w.diff_id, forbidden_strs) or w.diff_id,
                        "baseline_id": _redact_host_strings(w.baseline_id, forbidden_strs),
                        "target_id": _redact_host_strings(w.target_id, forbidden_strs),
                    }
                )
                for w in diff.walls
            )
            sanitized_openings = tuple(
                o.model_copy(
                    update={
                        "diff_id": _redact_host_strings(o.diff_id, forbidden_strs) or o.diff_id,
                        "baseline_id": _redact_host_strings(o.baseline_id, forbidden_strs),
                        "target_id": _redact_host_strings(o.target_id, forbidden_strs),
                    }
                )
                for o in diff.openings
            )
            sanitized_diff = diff.model_copy(
                update={
                    "baseline_path": None,
                    "target_path": None,
                    "baseline_project_id": sanitized_b_pid,
                    "target_project_id": sanitized_t_pid,
                    "baseline_label": _redact_host_strings(diff.baseline_label, forbidden_strs),
                    "target_label": _redact_host_strings(diff.target_label, forbidden_strs),
                    "baseline_name": _redact_host_strings(diff.baseline_name, forbidden_strs) or sanitized_b_pid,
                    "target_name": _redact_host_strings(diff.target_name, forbidden_strs) or sanitized_t_pid,
                    "coordinate_frame_warning": _redact_host_strings(
                        diff.coordinate_frame_warning, forbidden_strs
                    ),
                    "rooms": sanitized_rooms,
                    "walls": sanitized_walls,
                    "openings": sanitized_openings,
                    "structural_warnings": sanitized_warnings,
                }
            )
            diff_bytes = (sanitized_diff.model_dump_json(indent=2) + "\n").encode("utf-8")
            staged_files.append(("00_raport/diff.json", diff_bytes))

            rep_pdf_p = stage / "raport_roznic.pdf"
            export_diff_report_pdf(sanitized_diff, baseline, target, rep_pdf_p, paper=paper)
            _add_file("00_raport/raport_roznic.pdf", rep_pdf_p)

            view_files = (
                (DiffViewMode.DEMOLITION, "rzut_wyburzen"),
                (DiffViewMode.NEW_ELEMENTS, "rzut_nowych_elementow"),
                (DiffViewMode.COMBINED, "porownanie_laczne"),
            )
            for mode, stem in view_files:
                svg_p = stage / f"{stem}.svg"
                export_diff_svg(sanitized_diff, baseline, target, svg_p, view_mode=mode)
                _add_file(f"01_rzuty/{stem}.svg", svg_p)

                dxf_p = stage / f"{stem}.dxf"
                export_diff_dxf(sanitized_diff, baseline, target, dxf_p, view_mode=mode)
                _add_file(f"01_rzuty/{stem}.dxf", dxf_p)

                pdf_p = stage / f"{stem}.pdf"
                export_diff_pdf(
                    sanitized_diff, baseline, target, pdf_p, view_mode=mode, scale=scale, paper=paper
                )
                _add_file(f"01_rzuty/{stem}.pdf", pdf_p)

            if include_docs:
                xlsx_p = stage / "raport_roznic.xlsx"
                export_diff_xlsx(sanitized_diff, xlsx_p)
                _add_file("02_zestawienia/raport_roznic.xlsx", xlsx_p)

                docx_p = stage / "raport_roznic.docx"
                export_diff_docx(sanitized_diff, baseline, target, docx_p)
                _add_file("02_zestawienia/raport_roznic.docx", docx_p)

            readme_bytes = _build_diff_readme_text(
                sanitized_diff,
                generated_at_utc=ts_utc,
                included_files=[ap for ap, _ in staged_files],
                includes_docs=include_docs,
            ).encode("utf-8")
            staged_files.append(("README_PACZKI.txt", readme_bytes))

            entries = tuple(
                ManifestEntry(
                    archive_path=ap,
                    size_bytes=len(data),
                    sha256=_sha256_bytes(data),
                )
                for ap, data in staged_files
            )
            manifest = DiffPackageManifest(
                baseline_project_id=sanitized_diff.baseline_project_id,
                target_project_id=sanitized_diff.target_project_id,
                baseline_state=sanitized_diff.baseline_state.value,
                target_state=sanitized_diff.target_state.value,
                diff_mode=sanitized_diff.options.mode.value,
                tolerance_m=sanitized_diff.options.tolerance_m,
                generated_at_utc=ts_utc,
                structural_warning_count=sanitized_diff.summary.structural_warning_count,
                critical_warning_count=sanitized_diff.summary.critical_warning_count,
                includes_docs=include_docs,
                entries=entries,
            )
            manifest_bytes = (manifest.model_dump_json(indent=2) + "\n").encode("utf-8")

            with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for ap, data in staged_files:
                    zi = zipfile.ZipInfo(filename=ap, date_time=(2026, 1, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    zi.external_attr = (stat.S_IFREG | 0o644) << 16
                    zf.writestr(zi, data)
                mzi = zipfile.ZipInfo(filename="manifest.json", date_time=(2026, 1, 1, 0, 0, 0))
                mzi.compress_type = zipfile.ZIP_DEFLATED
                mzi.external_attr = (stat.S_IFREG | 0o644) << 16
                zf.writestr(mzi, manifest_bytes)

        result = verify_diff_zip_package(
            tmp_zip,
            expected_manifest=manifest,
            forbidden_host_paths=forbidden_tuple,
        )
        if not result.is_valid:
            raise ZipVerificationError(result)
        os.replace(tmp_zip, out)
    except BaseException:
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return ZipVerificationResult(
        path=out,
        entry_count=result.entry_count,
        total_uncompressed_bytes=result.total_uncompressed_bytes,
        crc_ok=result.crc_ok,
        manifest_verified=result.manifest_verified,
        draft_notice_verified=result.draft_notice_verified,
        no_zip_slip_or_symlinks=result.no_zip_slip_or_symlinks,
        photos_stripped_of_exif=result.photos_stripped_of_exif,
        leaked_host_path=result.leaked_host_path,
        failure_reasons=(),
    )
