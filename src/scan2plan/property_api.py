"""Local property catalog, document vault, and site-context API router (v0.8 – TASK 008C).

Mirrors ``docs_api.py`` and ``diff_api.py``: shares the workspace jail, session lock,
security middleware, and Polish structured error format.
Offline-first: ``allow_network=False`` by default on all GUGiK/Geoportal endpoints.
"""

from __future__ import annotations

import re
import threading
import unicodedata
import urllib.parse
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from scan2plan.geoportal import (
    DEFAULT_GEOPORTAL_TIMEOUT_S,
    MAX_ORTO_PX,
    MAX_SITE_CONTEXT_BYTES,
    MIN_ORTO_PX,
    GeoportalNetworkDisabledError,
    fetch_orthophoto_wms,
    fetch_uldk_parcel_by_id,
    fetch_uldk_parcel_by_xy,
    import_site_context_bytes,
)
from scan2plan.models import NonBlankStr
from scan2plan.property_db import PropertyCatalogDB
from scan2plan.property_models import (
    MAX_NOTE_CHARS,
    MAX_SEARCH_QUERY_CHARS,
    MAX_SHORT_CHARS,
    BboxEpsg2180,
    BuildingCreate,
    BuildingRecord,
    BuildingUpdate,
    CatalogBackupPayload,
    CatalogStats,
    DocumentCategory,
    InventoryFileIndex,
    OptMultilineStr,
    OptSingleLineStr,
    OwnerKind,
    PhotoIndexRecord,
    PropertyCatalogError,
    PropertyDocumentRecord,
    SafeEntityId,
    SafeFilenameStr,
    SafeRelPath,
    SearchResponse,
    SearchResultKind,
    SingleLineStr,
    SiteContextRecord,
    StrictOptFloat,
    UnitCreate,
    UnitRecord,
    UnitUpdate,
)
from scan2plan.scene import _reject_bool
from scan2plan.workspace import (
    _PROJECT_LIST_EXCLUDED_DIRS,
    MAX_DOCUMENT_FILE_BYTES,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceSecurityError,
    WorkspaceStore,
)

_ALLOWED_DOCUMENT_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".rtf": "application/rtf",
    ".zip": "application/zip",
    ".dxf": "application/dxf",
    ".dwg": "application/octet-stream",
}
OfflineContextSourceKind = Literal["local_import", "bdot10k", "orthophoto"]
StrictTimeoutFloat = Annotated[float, BeforeValidator(_reject_bool), Field(gt=0.0, le=30.0)]


class LinkInventoryFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: SafeRelPath
    unit_id: SafeEntityId


class UnlinkInventoryFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: SafeRelPath


class ImportBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    payload: CatalogBackupPayload
    overwrite_existing: bool = Field(default=False, strict=True)


class UploadDocumentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    owner_kind: OwnerKind
    owner_id: SafeEntityId
    title: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    category: DocumentCategory = "other"
    filename: SafeFilenameStr = Field(max_length=255)
    data_base64: NonBlankStr
    content_type: OptSingleLineStr = Field(default=None, max_length=128)
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class ImportContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    owner_kind: OwnerKind
    owner_id: SafeEntityId
    filename: SafeFilenameStr = Field(max_length=255)
    data_base64: NonBlankStr
    source_kind: OfflineContextSourceKind = "local_import"
    crs: OptSingleLineStr = Field(default=None, max_length=64)
    parcel_teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    attribution_pl: SingleLineStr = Field(default="Import lokalny (offline)", max_length=MAX_SHORT_CHARS)
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class FetchUldkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    owner_kind: OwnerKind
    owner_id: SafeEntityId
    mode: Literal["by_id", "by_xy"] = "by_id"
    teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    x: StrictOptFloat = None
    y: StrictOptFloat = None
    srid: Annotated[int, BeforeValidator(_reject_bool)] = 2180
    allow_network: bool = Field(default=False, strict=True)
    timeout_s: StrictTimeoutFloat = DEFAULT_GEOPORTAL_TIMEOUT_S
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)

    @model_validator(mode="after")
    def _check_mode_fields(self) -> FetchUldkRequest:
        if self.mode == "by_id":
            if not self.teryt_id:
                raise ValueError("Tryb 'by_id' wymaga podania identyfikatora działki 'teryt_id'.")
        elif self.x is None or self.y is None:
            raise ValueError("Tryb 'by_xy' wymaga podania współrzędnych 'x' i 'y'.")
        if self.srid not in (2180, 4326):
            raise ValueError("Pole 'srid' przyjmuje wyłącznie 2180 lub 4326.")
        return self


class FetchOrthophotoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    owner_kind: OwnerKind
    owner_id: SafeEntityId
    bbox_epsg2180: BboxEpsg2180
    width_px: Annotated[int, BeforeValidator(_reject_bool)] = Field(default=1024, ge=MIN_ORTO_PX, le=MAX_ORTO_PX)
    height_px: Annotated[int, BeforeValidator(_reject_bool)] = Field(default=1024, ge=MIN_ORTO_PX, le=MAX_ORTO_PX)
    parcel_teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    allow_network: bool = Field(default=False, strict=True)
    timeout_s: StrictTimeoutFloat = DEFAULT_GEOPORTAL_TIMEOUT_S
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)

    @model_validator(mode="after")
    def _require_bbox(self) -> FetchOrthophotoRequest:
        if self.bbox_epsg2180 is None:
            raise ValueError("Wymagany jest zakres 'bbox_epsg2180' (min_x, min_y, max_x, max_y).")
        return self


class UpdateNorthAngleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    north_angle_deg: StrictOptFloat = Field(default=None, ge=0.0, lt=360.0)


def _content_disposition(disposition: Literal["attachment", "inline"], filename: str) -> str:
    clean = "".join(ch for ch in filename if ord(ch) >= 0x20 and ord(ch) != 0x7F)
    for ch in ('"', ";", "\\", "/"):
        clean = clean.replace(ch, "_")
    clean = clean.strip() or "plik"
    folded = unicodedata.normalize("NFKD", clean.replace("ł", "l").replace("Ł", "L"))
    ascii_fallback = "".join(ch for ch in folded if 0x20 <= ord(ch) <= 0x7E) or "plik"
    utf8_encoded = urllib.parse.quote(clean, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_encoded}"


def _parse_strict_bool_query(raw: str, name: str) -> bool:
    low = raw.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    raise PropertyCatalogError("INVALID_QUERY_PARAM", f"Parametr '{name}' musi mieć wartość 'true' lub 'false'.")


def _sanitize_cleanup_detail(exc: BaseException, workspace_root: Path) -> str:
    """Format a deletion failure without leaking host filesystem paths."""
    raw = exc.strerror or type(exc).__name__ if isinstance(exc, OSError) else str(exc)
    root_str = str(workspace_root)
    cleaned = re.sub(re.escape(root_str) + r"(?=$|[\\/'\"\s])", "<workspace>", raw)
    cleaned = re.sub(
        r"/(?:tmp|var|home|opt|srv|mnt|data|root|etc|usr|Users|private|run)/[^\s'\"]+",
        "<path>",
        cleaned,
    )
    return re.sub(r"[A-Za-z]:[\\/][^\s'\"]+", "<path>", cleaned)


def cleanup_deleted_catalog_files(
    store: WorkspaceStore,
    docs: list[PropertyDocumentRecord],
    ctxs: list[SiteContextRecord],
) -> list[str]:
    """Remove files referenced by deleted DB records and return sanitized Polish warnings for failures."""
    warnings: list[str] = []
    for doc in docs:
        try:
            store.resolve_document_path(doc.relative_path).unlink(missing_ok=True)
        except WorkspaceNotFoundError:
            pass
        except (WorkspaceError, OSError) as exc:
            warnings.append(
                f"Nie udało się usunąć pliku dokumentu '{doc.document_id}': "
                f"{_sanitize_cleanup_detail(exc, store.root)}"
            )
    for ctx in ctxs:
        if not ctx.local_asset_path:
            continue
        try:
            store.resolve_context_asset_path(ctx.local_asset_path).unlink(missing_ok=True)
        except WorkspaceNotFoundError:
            pass
        except (WorkspaceError, OSError) as exc:
            warnings.append(
                f"Nie udało się usunąć pliku kontekstu '{ctx.context_id}': "
                f"{_sanitize_cleanup_detail(exc, store.root)}"
            )
    return warnings


def _verify_owner_exists(db: PropertyCatalogDB, owner_kind: OwnerKind, owner_id: str) -> None:
    if owner_kind == "building":
        db.get_building(owner_id)
    else:
        db.get_unit(owner_id)


def _safe_unlink_inside_workspace(resolved_path: Path | None) -> None:
    if resolved_path is None:
        return
    try:
        resolved_path.unlink(missing_ok=True)
    except OSError:
        pass


def create_property_router(
    *,
    store: WorkspaceStore,
    lock: threading.RLock,
    decode_base64_upload: Callable[..., bytes],
    geoportal_resolver: Callable[[str, int], str] | None = None,
    geoportal_connector: Callable[[str, str, float], Any] | None = None,
) -> APIRouter:
    """Create the ``/api/catalog`` router sharing the workspace jail and lock."""
    router = APIRouter(prefix="/api/catalog", tags=["catalog"])
    db_holder: list[PropertyCatalogDB] = []

    def _get_db() -> PropertyCatalogDB:
        if not db_holder:
            store.catalog_db_path()
            db_holder.append(PropertyCatalogDB(store.root))
        return db_holder[0]

    # ---- Stats, Reindex, Search, Backup -----------------------------------

    @router.get("/stats", response_model=CatalogStats)
    def catalog_stats() -> CatalogStats:
        with lock:
            return _get_db().stats()

    @router.post("/reindex", response_model=CatalogStats)
    def catalog_reindex() -> CatalogStats:
        with lock:
            return _get_db().reindex_workspace(store)

    @router.get("/search", response_model=SearchResponse)
    def catalog_search(
        q: Annotated[str, Query(max_length=MAX_SEARCH_QUERY_CHARS)] = "",
        kind: Annotated[SearchResultKind | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> SearchResponse:
        with lock:
            kinds = (kind,) if kind is not None else None
            return _get_db().search(q, kinds=kinds, limit=limit)

    @router.get("/backup")
    def catalog_export_backup() -> Response:
        with lock:
            payload = _get_db().export_backup()
        data = (payload.model_dump_json(indent=2) + "\n").encode("utf-8")
        return Response(
            content=data,
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="scan2plan_catalog_backup.json"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/backup/import", response_model=CatalogStats)
    def catalog_import_backup(req: ImportBackupRequest) -> CatalogStats:
        with lock:
            return _get_db().import_backup(req.payload, overwrite_existing=req.overwrite_existing)

    # ---- Buildings ---------------------------------------------------------

    @router.get("/buildings", response_model=tuple[BuildingRecord, ...])
    def list_buildings() -> tuple[BuildingRecord, ...]:
        with lock:
            return _get_db().list_buildings()

    @router.post("/buildings", response_model=BuildingRecord, status_code=201)
    def create_building(req: BuildingCreate) -> BuildingRecord:
        with lock:
            return _get_db().create_building(req)

    @router.get("/buildings/{building_id}", response_model=BuildingRecord)
    def get_building(building_id: str) -> BuildingRecord:
        with lock:
            return _get_db().get_building(building_id)

    @router.patch("/buildings/{building_id}", response_model=BuildingRecord)
    def update_building(building_id: str, req: BuildingUpdate) -> BuildingRecord:
        with lock:
            return _get_db().update_building(building_id, req)

    @router.delete("/buildings/{building_id}")
    def delete_building(
        building_id: str,
        force: Annotated[str, Query()] = "false",
    ) -> dict[str, Any]:
        force_bool = _parse_strict_bool_query(force, "force")
        with lock:
            docs_to_clean, ctxs_to_clean = _get_db().delete_building_with_dependents(
                building_id, force=force_bool
            )
            warnings = cleanup_deleted_catalog_files(store, docs_to_clean, ctxs_to_clean)
            resp: dict[str, Any] = {"deleted": True, "building_id": building_id}
            if warnings:
                resp["cleanup_warnings"] = warnings
            return resp

    # ---- Units -------------------------------------------------------------

    @router.get("/units", response_model=tuple[UnitRecord, ...])
    def list_units(building_id: str | None = Query(default=None)) -> tuple[UnitRecord, ...]:
        with lock:
            return _get_db().list_units(building_id=building_id)

    @router.post("/units", response_model=UnitRecord, status_code=201)
    def create_unit(req: UnitCreate) -> UnitRecord:
        with lock:
            return _get_db().create_unit(req)

    @router.get("/units/{unit_id}", response_model=UnitRecord)
    def get_unit(unit_id: str) -> UnitRecord:
        with lock:
            return _get_db().get_unit(unit_id)

    @router.patch("/units/{unit_id}", response_model=UnitRecord)
    def update_unit(unit_id: str, req: UnitUpdate) -> UnitRecord:
        with lock:
            return _get_db().update_unit(unit_id, req)

    @router.delete("/units/{unit_id}")
    def delete_unit(
        unit_id: str,
        force: Annotated[str, Query()] = "false",
    ) -> dict[str, Any]:
        force_bool = _parse_strict_bool_query(force, "force")
        with lock:
            docs_to_clean, ctxs_to_clean = _get_db().delete_unit_with_dependents(
                unit_id, force=force_bool
            )
            warnings = cleanup_deleted_catalog_files(store, docs_to_clean, ctxs_to_clean)
            resp: dict[str, Any] = {"deleted": True, "unit_id": unit_id}
            if warnings:
                resp["cleanup_warnings"] = warnings
            return resp

    # ---- Inventory files & Photos -----------------------------------------

    @router.get("/inventory-files", response_model=tuple[InventoryFileIndex, ...])
    def list_inventory_files(unit_id: str | None = Query(default=None)) -> tuple[InventoryFileIndex, ...]:
        with lock:
            return _get_db().list_inventory_files(unit_id=unit_id)

    @router.post("/inventory-files/link")
    def link_inventory_file(req: LinkInventoryFileRequest) -> dict[str, Any]:
        with lock:
            resolved = store.resolve_workspace_path(req.relative_path, require_json=True, must_exist=True)
            rel = store.to_relative_posix(resolved)
            top_dir = rel.split("/", 1)[0].lower()
            if top_dir in _PROJECT_LIST_EXCLUDED_DIRS:
                raise WorkspaceSecurityError(
                    "RESERVED_DIRECTORY",
                    f"Nie można powiązać pliku z zastrzeżonego katalogu pomocniczego '{top_dir}'.",
                )
            db = _get_db()
            db.link_inventory_file(rel, req.unit_id)
            return {"linked": True, "relative_path": rel, "unit_id": req.unit_id}

    @router.post("/inventory-files/unlink")
    def unlink_inventory_file(req: UnlinkInventoryFileRequest) -> dict[str, Any]:
        with lock:
            resolved = store.resolve_workspace_path(req.relative_path, require_json=True, must_exist=False)
            rel = store.to_relative_posix(resolved)
            _get_db().unlink_inventory_file(rel)
            return {"unlinked": True, "relative_path": rel}

    @router.get("/photos", response_model=tuple[PhotoIndexRecord, ...])
    def list_photos(unit_id: str | None = Query(default=None)) -> tuple[PhotoIndexRecord, ...]:
        with lock:
            return _get_db().list_photos(unit_id=unit_id)

    # ---- Documents ---------------------------------------------------------

    @router.get("/documents", response_model=tuple[PropertyDocumentRecord, ...])
    def list_documents(
        owner_kind: Annotated[OwnerKind | None, Query()] = None,
        owner_id: Annotated[str | None, Query()] = None,
        category: Annotated[DocumentCategory | None, Query()] = None,
    ) -> tuple[PropertyDocumentRecord, ...]:
        with lock:
            return _get_db().list_documents(owner_kind=owner_kind, owner_id=owner_id, category=category)

    @router.post("/documents", response_model=PropertyDocumentRecord, status_code=201)
    def upload_document(req: UploadDocumentRequest) -> PropertyDocumentRecord:
        ext = Path(req.filename).suffix.lower()
        safe_ctype = _ALLOWED_DOCUMENT_MIME.get(ext)
        if safe_ctype is None:
            raise WorkspaceSecurityError(
                "UNSUPPORTED_EXTENSION",
                f"Nieobsługiwane rozszerzenie dokumentu: '{ext or '<brak>'}'.",
            )
        with lock:
            db = _get_db()
            _verify_owner_exists(db, req.owner_kind, req.owner_id)
        raw = decode_base64_upload(
            req.data_base64,
            max_bytes=MAX_DOCUMENT_FILE_BYTES,
            label="dokumentu",
            code_prefix="DOCUMENT",
        )
        with lock:
            db = _get_db()
            _verify_owner_exists(db, req.owner_kind, req.owner_id)
            rel, abs_path, sha, created = store.save_document_bytes_tracked(
                req.owner_kind, req.owner_id, req.filename, raw
            )
            doc_rec = PropertyDocumentRecord(
                document_id=f"doc_{uuid.uuid4().hex[:12]}",
                owner_kind=req.owner_kind,
                owner_id=req.owner_id,
                title=req.title,
                category=req.category,
                relative_path=rel,
                filename=req.filename,
                content_type=safe_ctype,
                size_bytes=len(raw),
                sha256=sha,
                notes=req.notes,
                created_at_utc=datetime.now(UTC).isoformat(),
            )
            try:
                return db.register_document(doc_rec)
            except BaseException:
                if created:
                    _safe_unlink_inside_workspace(abs_path)
                raise

    @router.get("/documents/{document_id}", response_model=PropertyDocumentRecord)
    def get_document(document_id: str) -> PropertyDocumentRecord:
        with lock:
            return _get_db().get_document(document_id)

    @router.get("/documents/{document_id}/file")
    def download_document(document_id: str) -> FileResponse:
        with lock:
            doc = _get_db().get_document(document_id)
            resolved = store.resolve_document_path(doc.relative_path)
        return FileResponse(
            resolved,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": _content_disposition("attachment", doc.filename),
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.delete("/documents/{document_id}")
    def delete_document(document_id: str) -> dict[str, Any]:
        with lock:
            deleted = _get_db().delete_document(document_id)
            warnings = cleanup_deleted_catalog_files(store, [deleted], [])
            resp: dict[str, Any] = {"deleted": True, "document_id": document_id}
            if warnings:
                resp["cleanup_warnings"] = warnings
            return resp

    # ---- Site Contexts (offline import + opt-in GUGiK/Geoportal) ----------

    @router.get("/contexts", response_model=tuple[SiteContextRecord, ...])
    def list_contexts(
        owner_kind: Annotated[OwnerKind | None, Query()] = None,
        owner_id: Annotated[str | None, Query()] = None,
    ) -> tuple[SiteContextRecord, ...]:
        with lock:
            return _get_db().list_site_contexts(owner_kind=owner_kind, owner_id=owner_id)

    @router.post("/contexts/import", response_model=SiteContextRecord, status_code=201)
    def import_context(req: ImportContextRequest) -> SiteContextRecord:
        with lock:
            db = _get_db()
            _verify_owner_exists(db, req.owner_kind, req.owner_id)
        raw = decode_base64_upload(
            req.data_base64,
            max_bytes=MAX_SITE_CONTEXT_BYTES,
            label="kontekstu działki",
            code_prefix="CONTEXT",
        )
        with lock:
            db = _get_db()
            _verify_owner_exists(db, req.owner_kind, req.owner_id)
            result = import_site_context_bytes(
                req.filename,
                raw,
                owner_kind=req.owner_kind,
                owner_id=req.owner_id,
                source_kind=req.source_kind,
                crs=req.crs,
                parcel_teryt_id=req.parcel_teryt_id,
                attribution_pl=req.attribution_pl,
                notes=req.notes,
            )
            saved_abs: Path | None = None
            created = False
            record = result.record
            if result.asset_bytes is not None and result.asset_filename is not None:
                rel, saved_abs, sha, created = store.save_context_asset_bytes_tracked(
                    record.context_id, result.asset_filename, result.asset_bytes
                )
                record = record.model_copy(update={"local_asset_path": rel, "sha256": sha})
            try:
                return db.save_site_context(record)
            except BaseException:
                if created:
                    _safe_unlink_inside_workspace(saved_abs)
                raise

    @router.post("/contexts/fetch-uldk", response_model=SiteContextRecord, status_code=201)
    def fetch_uldk_endpoint(req: FetchUldkRequest) -> SiteContextRecord:
        if not req.allow_network:
            raise GeoportalNetworkDisabledError(
                "NETWORK_DISABLED",
                "Dostęp sieciowy do GUGiK/Geoportal jest domyślnie wyłączony (allow_network=False). "
                "Użyj importu offline lub jawnie włącz pobieranie.",
            )
        with lock:
            db = _get_db()
            _verify_owner_exists(db, req.owner_kind, req.owner_id)
        if req.mode == "by_id":
            assert req.teryt_id is not None
            result = fetch_uldk_parcel_by_id(
                req.teryt_id,
                owner_kind=req.owner_kind,
                owner_id=req.owner_id,
                allow_network=True,
                timeout_s=req.timeout_s,
                notes=req.notes,
                _resolver=geoportal_resolver,
                _connector=geoportal_connector,
            )
        else:
            assert req.x is not None and req.y is not None
            result = fetch_uldk_parcel_by_xy(
                req.x,
                req.y,
                srid=req.srid,
                owner_kind=req.owner_kind,
                owner_id=req.owner_id,
                allow_network=True,
                timeout_s=req.timeout_s,
                notes=req.notes,
                _resolver=geoportal_resolver,
                _connector=geoportal_connector,
            )
        with lock:
            return _get_db().save_site_context(result.record)

    @router.post("/contexts/fetch-orthophoto", response_model=SiteContextRecord, status_code=201)
    def fetch_orthophoto_endpoint(req: FetchOrthophotoRequest) -> SiteContextRecord:
        if not req.allow_network:
            raise GeoportalNetworkDisabledError(
                "NETWORK_DISABLED",
                "Dostęp sieciowy do GUGiK/Geoportal jest domyślnie wyłączony (allow_network=False). "
                "Użyj importu offline lub jawnie włącz pobieranie.",
            )
        with lock:
            db = _get_db()
            _verify_owner_exists(db, req.owner_kind, req.owner_id)
        assert req.bbox_epsg2180 is not None
        result = fetch_orthophoto_wms(
            req.bbox_epsg2180,
            owner_kind=req.owner_kind,
            owner_id=req.owner_id,
            width_px=req.width_px,
            height_px=req.height_px,
            parcel_teryt_id=req.parcel_teryt_id,
            allow_network=True,
            timeout_s=req.timeout_s,
            notes=req.notes,
            _resolver=geoportal_resolver,
            _connector=geoportal_connector,
        )
        with lock:
            saved_abs: Path | None = None
            created = False
            record = result.record
            if result.asset_bytes is not None and result.asset_filename is not None:
                rel, saved_abs, sha, created = store.save_context_asset_bytes_tracked(
                    record.context_id, result.asset_filename, result.asset_bytes
                )
                record = record.model_copy(update={"local_asset_path": rel, "sha256": sha})
            try:
                return _get_db().save_site_context(record)
            except BaseException:
                if created:
                    _safe_unlink_inside_workspace(saved_abs)
                raise

    @router.get("/contexts/{context_id}", response_model=SiteContextRecord)
    def get_context(context_id: str) -> SiteContextRecord:
        with lock:
            return _get_db().get_site_context(context_id)

    @router.get("/contexts/{context_id}/asset")
    def download_context_asset(context_id: str) -> FileResponse:
        with lock:
            ctx = _get_db().get_site_context(context_id)
            if not ctx.local_asset_path:
                raise WorkspaceNotFoundError(f"Kontekst '{context_id}' nie posiada zapisanego pliku lokalnego.")
            resolved = store.resolve_context_asset_path(ctx.local_asset_path)
        ext = resolved.suffix.lower()
        if ext in (".png", ".jpg", ".jpeg"):
            media = "image/png" if ext == ".png" else "image/jpeg"
            disp = _content_disposition("inline", resolved.name)
        else:
            media = "application/octet-stream"
            disp = _content_disposition("attachment", resolved.name)
        return FileResponse(
            resolved,
            media_type=media,
            headers={
                "Content-Disposition": disp,
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.patch("/contexts/{context_id}/north-angle", response_model=SiteContextRecord)
    def update_context_north_angle(context_id: str, req: UpdateNorthAngleRequest) -> SiteContextRecord:
        with lock:
            return _get_db().update_site_context_north_angle(context_id, req.north_angle_deg)

    @router.delete("/contexts/{context_id}")
    def delete_context(context_id: str) -> dict[str, Any]:
        with lock:
            deleted = _get_db().delete_site_context(context_id)
            warnings = cleanup_deleted_catalog_files(store, [], [deleted])
            resp: dict[str, Any] = {"deleted": True, "context_id": context_id}
            if warnings:
                resp["cleanup_warnings"] = warnings
            return resp

    return router
