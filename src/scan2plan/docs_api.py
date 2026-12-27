"""Documentation dossier, photo attachment, and DOCX/XLSX/photo-PDF/ZIP API router (v0.6 – TASK 006C).

Extracted into a dedicated ``APIRouter`` so ``api.py`` stays concise while reusing the exact
same session lock, ``WorkspaceStore``, base64 upload decoder, and security middleware.
"""

from __future__ import annotations

import re
import tempfile
import threading
import unicodedata
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from scan2plan.documentation import (
    ALLOWED_PHOTO_EXTENSIONS,
    MAX_DOSSIER_PHOTOS,
    MAX_PHOTO_UPLOAD_BYTES,
    DocumentationDossier,
    DocumentationError,
    DossierMetadata,
    MissingDataItem,
    OrphanedPhotoLink,
    PhotoAttachment,
    PhotoElementKind,
    build_documentation_context,
)
from scan2plan.docx_export import export_docx
from scan2plan.models import NonBlankStr
from scan2plan.package_export import export_documentation_package
from scan2plan.photo_pdf_export import (
    _read_photo_bounded,
    _resolve_photo_file,
    export_photo_pdf,
    sanitize_photo_bytes,
)
from scan2plan.workspace import (
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceSecurityError,
    WorkspaceStore,
)
from scan2plan.xlsx_export import export_xlsx

_SAFE_DISPLAY_NAME_RE = re.compile(r"[^A-Za-z0-9ĄĆĘŁŃÓŚŹŻąćęłńóśźż._ -]+")


def _validate_photo_link_fields(kind: PhotoElementKind, element_id: str | None) -> None:
    if kind == "general" and element_id is not None:
        raise ValueError("Zdjęcie ogólne nie może wskazywać identyfikatora elementu.")
    if kind != "general" and (element_id is None or not element_id.strip()):
        raise ValueError("Zdjęcie przypięte do elementu wymaga pola 'linked_element_id'.")


def _validate_upload_photo_filename(raw: str) -> tuple[str, str]:
    if "\x00" in raw or "\r" in raw or "\n" in raw or any(unicodedata.category(c) == "Cf" for c in raw):
        raise WorkspaceSecurityError("INVALID_FILENAME", "Nazwa pliku zdjęcia zawiera niedozwolone znaki.")
    if "/" in raw or "\\" in raw or ".." in raw or ":" in raw:
        raise WorkspaceSecurityError(
            "PATH_TRAVERSAL",
            "Nazwa przesyłanego pliku zdjęcia nie może zawierać ścieżek ani '..'.",
        )
    ext = Path(raw).suffix.lower()
    if ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise WorkspaceError(
            "PHOTO_UNSUPPORTED_FORMAT",
            f"Nieobsługiwany format zdjęcia '{ext or '(brak)'}'. Dozwolone: JPG, JPEG, PNG, WEBP.",
        )
    stem = _SAFE_DISPLAY_NAME_RE.sub("_", Path(raw).stem).strip("._ ") or "photo"
    return stem[:80], f"{stem[:80]}.jpg"


class DossierResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    dossier: DocumentationDossier
    persisted: bool
    missing_items: tuple[MissingDataItem, ...] = ()
    orphaned_photos: tuple[OrphanedPhotoLink, ...] = ()


class UpdateDossierRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    metadata: DossierMetadata


class PhotoListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    photos: tuple[PhotoAttachment, ...]
    orphaned_photos: tuple[OrphanedPhotoLink, ...] = ()


class UploadPhotoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    filename: NonBlankStr = Field(max_length=255)
    data_base64: NonBlankStr
    caption: str | None = Field(default=None, max_length=1_000)
    taken_at: str | None = Field(default=None, max_length=64)
    linked_element_kind: PhotoElementKind = "general"
    linked_element_id: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _check_link(self) -> UploadPhotoRequest:
        _validate_photo_link_fields(self.linked_element_kind, self.linked_element_id)
        return self


class UploadPhotoResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    photo: PhotoAttachment
    had_exif_stripped: bool
    orphaned_photos: tuple[OrphanedPhotoLink, ...] = ()


class UpdatePhotoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    caption: str | None = Field(default=None, max_length=1_000)
    taken_at: str | None = Field(default=None, max_length=64)
    linked_element_kind: PhotoElementKind = "general"
    linked_element_id: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _check_link(self) -> UpdatePhotoRequest:
        _validate_photo_link_fields(self.linked_element_kind, self.linked_element_id)
        return self


class ExportDocsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    format: Literal["docx", "xlsx", "photos_pdf", "zip"]
    scale: Literal[20, 50, 100] | None = None
    paper: Literal["A4", "A3"] = "A4"
    include_floor_plan: bool = True
    include_docx: bool = True
    include_xlsx: bool = True
    include_photo_pdf: bool = True
    include_underlay_in_svg: bool = False


def _utc_now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def create_docs_router(
    *,
    store: WorkspaceStore,
    lock: threading.RLock,
    get_session_or_404: Callable[[str], Any],
    decode_base64_upload: Callable[..., bytes],
    sanitize_download_stem: Callable[[str], str],
) -> APIRouter:
    """Create the `/api/sessions/{session_id}/(dossier|photos|export-docs)` APIRouter."""
    router = APIRouter()
    docs_lock = threading.Lock()

    def _load_or_default_dossier(rec: Any) -> tuple[DocumentationDossier, bool]:
        existing = store.read_dossier(rec.relative_path)
        if existing is not None:
            if existing.project_id != rec.edit_session.apartment.project_id:
                raise DocumentationError(
                    "Zapisany plik dossier dotyczy innego identyfikatora projektu niż otwarta sesja."
                )
            return existing, True
        return (
            DocumentationDossier(
                project_id=rec.edit_session.apartment.project_id,
                linked_relative_path=rec.relative_path,
            ),
            False,
        )

    def _build_safe_diagnostics(
        apt: Any, dossier: DocumentationDossier, revision: int
    ) -> tuple[tuple[MissingDataItem, ...], tuple[OrphanedPhotoLink, ...]]:
        """Collect diagnostics even when model has validation errors (dossier UI must stay readable)."""
        try:
            ctx = build_documentation_context(apt, dossier, revision=revision)
            return ctx.missing_items, ctx.orphaned_photos
        except Exception:
            # Compute orphan check directly without throwing on invalid Apartment geometry.
            from scan2plan.documentation import _collect_missing_items, _find_orphaned_photos

            return _collect_missing_items(apt), _find_orphaned_photos(apt, dossier)

    @router.get("/api/sessions/{session_id}/dossier", response_model=DossierResponse)
    def get_dossier_endpoint(session_id: str) -> DossierResponse:
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            dossier, persisted = _load_or_default_dossier(rec)
            missing, orphaned = _build_safe_diagnostics(
                rec.edit_session.apartment, dossier, rec.edit_session.current_revision
            )
            return DossierResponse(
                dossier=dossier,
                persisted=persisted,
                missing_items=missing,
                orphaned_photos=orphaned,
            )

    @router.put("/api/sessions/{session_id}/dossier", response_model=DossierResponse)
    def update_dossier_endpoint(session_id: str, req: UpdateDossierRequest) -> DossierResponse:
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            existing, _ = _load_or_default_dossier(rec)
            updated = DocumentationDossier(
                project_id=rec.edit_session.apartment.project_id,
                linked_relative_path=rec.relative_path,
                metadata=req.metadata,
                photos=existing.photos,
                updated_at_utc=_utc_now_iso(),
            )
            store.write_dossier(updated)
            missing, orphaned = _build_safe_diagnostics(
                rec.edit_session.apartment, updated, rec.edit_session.current_revision
            )
            return DossierResponse(
                dossier=updated,
                persisted=True,
                missing_items=missing,
                orphaned_photos=orphaned,
            )

    @router.get("/api/sessions/{session_id}/photos", response_model=PhotoListResponse)
    def list_photos_endpoint(session_id: str) -> PhotoListResponse:
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            dossier, _ = _load_or_default_dossier(rec)
            _, orphaned = _build_safe_diagnostics(
                rec.edit_session.apartment, dossier, rec.edit_session.current_revision
            )
            return PhotoListResponse(photos=dossier.photos, orphaned_photos=orphaned)

    @router.post("/api/sessions/{session_id}/photos", response_model=UploadPhotoResponse, status_code=201)
    def upload_photo_endpoint(session_id: str, req: UploadPhotoRequest) -> UploadPhotoResponse:
        safe_stem, display_filename = _validate_upload_photo_filename(req.filename)
        decoded = decode_base64_upload(
            req.data_base64,
            max_bytes=MAX_PHOTO_UPLOAD_BYTES,
            label="zdjęcia",
            code_prefix="PHOTO",
        )
        # Validate format, pixel limits, EXIF-transpose, and strip ALL EXIF/GPS/XMP/IPTC/ICC BEFORE disk write.
        cleaned = sanitize_photo_bytes(decoded)

        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            existing, _ = _load_or_default_dossier(rec)
            if len(existing.photos) >= MAX_DOSSIER_PHOTOS:
                raise WorkspaceConflictError(
                    "MAX_PHOTOS_REACHED",
                    f"Osiągnięto maksymalny limit zdjęć w karcie lokalu ({MAX_DOSSIER_PHOTOS}).",
                )
            saved_path, created = store.save_photo_upload_tracked(f"{safe_stem}.jpg", cleaned.data)
            try:
                rel_path = store.to_relative_posix(saved_path)
                photo = PhotoAttachment(
                    photo_id=f"ph_{uuid.uuid4().hex[:10]}",
                    relative_path=rel_path,
                    filename=display_filename,
                    sha256=cleaned.sha256,
                    caption=req.caption,
                    taken_at=req.taken_at,
                    linked_element_kind=req.linked_element_kind,
                    linked_element_id=req.linked_element_id,
                    width_px=cleaned.width_px,
                    height_px=cleaned.height_px,
                    content_type="image/jpeg",
                )
                updated = DocumentationDossier(
                    project_id=rec.edit_session.apartment.project_id,
                    linked_relative_path=rec.relative_path,
                    metadata=existing.metadata,
                    photos=(*existing.photos, photo),
                    updated_at_utc=_utc_now_iso(),
                )
                store.write_dossier(updated)
            except BaseException:
                if created:
                    try:
                        saved_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            _, orphaned = _build_safe_diagnostics(
                rec.edit_session.apartment, updated, rec.edit_session.current_revision
            )
            return UploadPhotoResponse(
                photo=photo,
                had_exif_stripped=cleaned.had_exif,
                orphaned_photos=orphaned,
            )

    @router.put("/api/sessions/{session_id}/photos/{photo_id}", response_model=PhotoListResponse)
    def update_photo_endpoint(
        session_id: str, photo_id: str, req: UpdatePhotoRequest
    ) -> PhotoListResponse:
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            existing, _ = _load_or_default_dossier(rec)
            found = False
            new_photos: list[PhotoAttachment] = []
            for p in existing.photos:
                if p.photo_id == photo_id:
                    found = True
                    new_photos.append(
                        PhotoAttachment(
                            photo_id=p.photo_id,
                            relative_path=p.relative_path,
                            filename=p.filename,
                            sha256=p.sha256,
                            caption=req.caption,
                            taken_at=req.taken_at,
                            linked_element_kind=req.linked_element_kind,
                            linked_element_id=req.linked_element_id,
                            width_px=p.width_px,
                            height_px=p.height_px,
                            content_type=p.content_type,
                        )
                    )
                else:
                    new_photos.append(p)
            if not found:
                raise WorkspaceNotFoundError(f"Nie znaleziono zdjęcia '{photo_id}' w karcie lokalu.")
            updated = DocumentationDossier(
                project_id=rec.edit_session.apartment.project_id,
                linked_relative_path=rec.relative_path,
                metadata=existing.metadata,
                photos=tuple(new_photos),
                updated_at_utc=_utc_now_iso(),
            )
            store.write_dossier(updated)
            _, orphaned = _build_safe_diagnostics(
                rec.edit_session.apartment, updated, rec.edit_session.current_revision
            )
            return PhotoListResponse(photos=updated.photos, orphaned_photos=orphaned)

    @router.delete("/api/sessions/{session_id}/photos/{photo_id}", response_model=PhotoListResponse)
    def delete_photo_endpoint(session_id: str, photo_id: str) -> PhotoListResponse:
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            existing, _ = _load_or_default_dossier(rec)
            target_photo = next((p for p in existing.photos if p.photo_id == photo_id), None)
            if target_photo is None:
                raise WorkspaceNotFoundError(f"Nie znaleziono zdjęcia '{photo_id}' w karcie lokalu.")
            remaining = tuple(p for p in existing.photos if p.photo_id != photo_id)
            updated = DocumentationDossier(
                project_id=rec.edit_session.apartment.project_id,
                linked_relative_path=rec.relative_path,
                metadata=existing.metadata,
                photos=remaining,
                updated_at_utc=_utc_now_iso(),
            )
            store.write_dossier(updated)
            # Delete on-disk image only when no dossier in workspace still references it.
            store.delete_photo_if_unreferenced(target_photo.relative_path)
            _, orphaned = _build_safe_diagnostics(
                rec.edit_session.apartment, updated, rec.edit_session.current_revision
            )
            return PhotoListResponse(photos=updated.photos, orphaned_photos=orphaned)

    @router.get("/api/sessions/{session_id}/photos/{photo_id}/image")
    def get_photo_image_endpoint(session_id: str, photo_id: str) -> Response:
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            dossier, _ = _load_or_default_dossier(rec)
            photo = next((p for p in dossier.photos if p.photo_id == photo_id), None)
            if photo is None:
                raise WorkspaceNotFoundError(f"Nie znaleziono zdjęcia '{photo_id}' w karcie lokalu.")
            resolved = _resolve_photo_file(store.root, photo.relative_path)
            raw_bytes = _read_photo_bounded(resolved)
        cleaned = sanitize_photo_bytes(raw_bytes)
        return Response(
            content=cleaned.data,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/sessions/{session_id}/export-docs")
    def export_docs_endpoint(session_id: str, req: ExportDocsRequest) -> Response:
        # Snapshot apartment, dossier, underlay path, AND photo bytes under (lock, docs_lock) so
        # concurrent DELETE/save-as/edit cannot race file reads or mix revisions.
        with lock, docs_lock:
            rec = get_session_or_404(session_id)
            apt_snapshot = rec.edit_session.apartment
            revision = rec.edit_session.current_revision
            rel_project_path = rec.relative_path
            project_parent = rec.resolved_path.parent
            dossier, _ = _load_or_default_dossier(rec)

            preloaded_photo_bytes: dict[str, bytes] = {}
            if req.format in ("photos_pdf", "zip") and dossier.photos:
                for p in dossier.photos:
                    resolved = _resolve_photo_file(store.root, p.relative_path)
                    preloaded_photo_bytes[p.photo_id] = _read_photo_bounded(resolved)

            resolved_underlay: Path | None = None
            if (
                req.format == "zip"
                and req.include_underlay_in_svg
                and apt_snapshot.underlay is not None
                and apt_snapshot.underlay.calibration is not None
            ):
                raw_asset = apt_snapshot.underlay.render_image_path or apt_snapshot.underlay.source_path
                resolved_underlay = store.resolve_underlay_asset(
                    raw_asset,
                    project_file=rec.resolved_path,
                    fallback_base_dir=rec.initial_underlay_base_dir,
                )

        stem = sanitize_download_stem(apt_snapshot.project_id)
        with tempfile.TemporaryDirectory(prefix="scan2plan_docs_exp_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            if req.format == "xlsx":
                out_file = tmp_dir / f"{stem}_zestawienie.xlsx"
                export_xlsx(
                    apt_snapshot,
                    out_file,
                    dossier,
                    linked_relative_path=rel_project_path,
                    revision=revision,
                )
                filename = f"{stem}_zestawienie.xlsx"
                media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            elif req.format == "docx":
                out_file = tmp_dir / f"{stem}_karta_lokalu.docx"
                export_docx(
                    apt_snapshot,
                    out_file,
                    dossier,
                    linked_relative_path=rel_project_path,
                    revision=revision,
                    include_floor_plan=req.include_floor_plan,
                )
                filename = f"{stem}_karta_lokalu.docx"
                media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            elif req.format == "photos_pdf":
                sanitized_map = {
                    pid: sanitize_photo_bytes(raw) for pid, raw in preloaded_photo_bytes.items()
                }
                out_file = tmp_dir / f"{stem}_dokumentacja_foto.pdf"
                export_photo_pdf(
                    apt_snapshot,
                    out_file,
                    dossier,
                    photo_root=store.root,
                    linked_relative_path=rel_project_path,
                    revision=revision,
                    preloaded_sanitized_photos=sanitized_map,
                )
                filename = f"{stem}_dokumentacja_foto.pdf"
                media = "application/pdf"
            else:
                out_file = tmp_dir / f"{stem}_dokumentacja.zip"
                export_documentation_package(
                    apt_snapshot,
                    out_file,
                    dossier,
                    photo_root=store.root,
                    linked_relative_path=rel_project_path,
                    revision=revision,
                    pdf_scale=req.scale,
                    paper_size=req.paper,
                    include_underlay_in_svg=req.include_underlay_in_svg,
                    underlay_base_dir=project_parent,
                    allowed_root=store.root,
                    resolved_underlay_path=resolved_underlay,
                    include_docx=req.include_docx,
                    include_xlsx=req.include_xlsx,
                    include_photo_pdf=req.include_photo_pdf,
                    include_floor_plan_in_docx=req.include_floor_plan,
                    preloaded_photo_bytes=preloaded_photo_bytes,
                )
                filename = f"{stem}_dokumentacja.zip"
                media = "application/zip"

            payload = out_file.read_bytes()

        return Response(
            content=payload,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    return router
