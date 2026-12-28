"""Local hybrid SQLite property catalog & FTS5 search engine (v0.8 – TASK 008A).

Architecture guarantees:
- Stdlib ``sqlite3`` only (zero new mandatory dependencies), stored at
  ``<workspace>/catalog/scan2plan.sqlite3`` with ``WAL`` journal mode and ``PRAGMA foreign_keys = ON``.
- Symlink defense rejects ANY symlink (including in-workspace) or non-regular file along
  ``catalog/``, ``catalog/scan2plan.sqlite3``, and SQLite sidecar ``-wal``/``-shm`` files.
- Canonical sources of truth stay in ``Apartment`` JSON (1.0–1.2), ``dossiers/``, ``history/``,
  and ``snapshots/``. Derived indexes (``inventory_files``, ``dossier_photos_index``,
  ``change_events_index``, ``search_index``) are fully rebuildable via ``reindex_workspace()``.
- Missing measurements stay ``NULL`` / ``None`` (never coerced to ``0.0``); site context rows
  enforce ``CHECK (verification_status = 'unverified')`` in SQLite as well as Pydantic.
- Safe FTS5 query quoting prevents operator/syntax injection; falls back cleanly to ``LIKE`` if
  the Python runtime's SQLite build lacks FTS5.
"""

from __future__ import annotations

import json
import re
import sqlite3
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from scan2plan.geometry import GeometryError, calculate_apartment_metrics
from scan2plan.property_models import (
    GEOPORTAL_DISCLAIMER_PL,
    MAX_SEARCH_QUERY_CHARS,
    BuildingCreate,
    BuildingRecord,
    BuildingUpdate,
    CatalogBackupPayload,
    CatalogInventoryLink,
    CatalogStats,
    DocumentCategory,
    InventoryFileIndex,
    OwnerKind,
    PhotoIndexRecord,
    PropertyCatalogError,
    PropertyConflictError,
    PropertyDocumentRecord,
    PropertyNotFoundError,
    PropertySecurityError,
    SearchResponse,
    SearchResultItem,
    SearchResultKind,
    SiteContextRecord,
    UnitCreate,
    UnitRecord,
    UnitUpdate,
    _validate_rel_path,
    normalize_search_text,
)
from scan2plan.workspace import WorkspaceError, WorkspaceNotFoundError, WorkspaceStore

CATALOG_DIR_NAME: str = "catalog"
CATALOG_DB_FILENAME: str = "scan2plan.sqlite3"
CATALOG_DB_REL_PATH: str = f"{CATALOG_DIR_NAME}/{CATALOG_DB_FILENAME}"
_SEARCH_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _detect_fts5() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE _fts_probe USING fts5(x)")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


_SCHEMA_SQL_CORE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS buildings (
    building_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT,
    city TEXT,
    postal_code TEXT,
    year_built INTEGER CHECK (year_built IS NULL OR (year_built >= 1000 AND year_built <= 2200)),
    floors_count INTEGER CHECK (floors_count IS NULL OR (floors_count >= 1 AND floors_count <= 200)),
    parcel_teryt_id TEXT,
    north_angle_deg REAL CHECK (north_angle_deg IS NULL OR (north_angle_deg >= 0.0 AND north_angle_deg < 360.0)),
    notes TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS units (
    unit_id TEXT PRIMARY KEY,
    building_id TEXT NOT NULL,
    label TEXT NOT NULL,
    unit_number TEXT,
    floor_label TEXT,
    project_id TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    FOREIGN KEY (building_id) REFERENCES buildings (building_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_units_building ON units (building_id);
CREATE INDEX IF NOT EXISTS idx_units_project_id ON units (project_id);

CREATE TABLE IF NOT EXISTS inventory_links (
    relative_path TEXT PRIMARY KEY,
    unit_id TEXT NOT NULL,
    linked_at_utc TEXT NOT NULL,
    FOREIGN KEY (unit_id) REFERENCES units (unit_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_inventory_links_unit ON inventory_links (unit_id);

CREATE TABLE IF NOT EXISTS inventory_files (
    relative_path TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    state TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    room_count INTEGER NOT NULL,
    geometric_floor_area_m2 REAL,
    has_underlay INTEGER NOT NULL,
    is_valid INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    modified_at_utc TEXT NOT NULL,
    snapshot_count INTEGER NOT NULL DEFAULT 0,
    change_log_entry_count INTEGER NOT NULL DEFAULT 0,
    lineage_parent_path TEXT,
    latest_event_summary_pl TEXT,
    photo_count INTEGER NOT NULL DEFAULT 0,
    room_names_json TEXT NOT NULL DEFAULT '[]',
    dossier_notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS unit_documents (
    document_id TEXT PRIMARY KEY,
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('building', 'unit')),
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('protocol', 'permit', 'project', 'contract', 'photo_archive', 'note', 'other')),
    relative_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    notes TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_owner ON unit_documents (owner_kind, owner_id);

CREATE TABLE IF NOT EXISTS dossier_photos_index (
    photo_id TEXT NOT NULL,
    linked_relative_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    caption TEXT,
    linked_element_kind TEXT NOT NULL,
    linked_element_id TEXT,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (linked_relative_path, photo_id)
);

CREATE TABLE IF NOT EXISTS site_contexts (
    context_id TEXT PRIMARY KEY,
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('building', 'unit')),
    owner_id TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('uldk', 'bdot10k', 'orthophoto', 'local_import')),
    verification_status TEXT NOT NULL CHECK (verification_status = 'unverified'),
    parcel_teryt_id TEXT,
    crs TEXT,
    north_angle_deg REAL CHECK (north_angle_deg IS NULL OR (north_angle_deg >= 0.0 AND north_angle_deg < 360.0)),
    bbox_epsg2180_json TEXT,
    bbox_wgs84_json TEXT,
    centroid_lat REAL CHECK (centroid_lat IS NULL OR (centroid_lat >= -90.0 AND centroid_lat <= 90.0)),
    centroid_lon REAL CHECK (centroid_lon IS NULL OR (centroid_lon >= -180.0 AND centroid_lon <= 180.0)),
    geometry_geojson_json TEXT,
    local_asset_path TEXT,
    sha256 TEXT,
    attribution_pl TEXT NOT NULL,
    disclaimer_pl TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_site_contexts_owner ON site_contexts (owner_kind, owner_id);

CREATE TABLE IF NOT EXISTS change_events_index (
    entry_id TEXT NOT NULL,
    linked_relative_path TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    revision INTEGER NOT NULL,
    timestamp_utc TEXT NOT NULL,
    summary_pl TEXT NOT NULL,
    PRIMARY KEY (linked_relative_path, entry_id)
);

CREATE INDEX IF NOT EXISTS idx_change_events_path ON change_events_index (linked_relative_path);
"""

_SCHEMA_SQL_FTS5 = """
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    entity_kind UNINDEXED,
    entity_id UNINDEXED,
    owner_label UNINDEXED,
    linked_relative_path UNINDEXED,
    unit_id UNINDEXED,
    building_id UNINDEXED,
    title,
    body_normalized,
    snippet,
    tokenize='unicode61 remove_diacritics 2'
);
"""

_SCHEMA_SQL_PLAIN = """
CREATE TABLE IF NOT EXISTS search_index_plain (
    entity_kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    owner_label TEXT,
    linked_relative_path TEXT,
    unit_id TEXT,
    building_id TEXT,
    title TEXT NOT NULL,
    body_normalized TEXT NOT NULL,
    snippet TEXT NOT NULL,
    PRIMARY KEY (entity_kind, entity_id)
);
CREATE INDEX IF NOT EXISTS idx_search_plain_body ON search_index_plain (body_normalized);
"""


class PropertyCatalogDB:
    """Thread-safe per-call SQLite manager strictly confined to ``<workspace>/catalog/``."""

    def __init__(self, workspace_root: Path, *, force_like_fallback: bool = False) -> None:
        root = workspace_root.resolve()
        if not root.exists() or not root.is_dir():
            raise PropertySecurityError(
                "INVALID_WORKSPACE",
                "Katalog roboczy dla bazy kartoteki nie istnieje lub nie jest katalogiem.",
            )
        self._root = root
        self._catalog_dir = root / CATALOG_DIR_NAME
        self._db_path = self._catalog_dir / CATALOG_DB_FILENAME
        self._use_fts5 = (not force_like_fallback) and _detect_fts5()
        self._ensure_safe_db_paths()
        self._initialize_schema()

    @property
    def root(self) -> Path:
        return self._root

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def search_engine(self) -> Literal["fts5", "like"]:
        return "fts5" if self._use_fts5 else "like"

    def _ensure_safe_db_paths(self) -> None:
        try:
            try:
                cat_st = self._catalog_dir.lstat()
            except FileNotFoundError:
                cat_st = None
            if cat_st is not None:
                if stat.S_ISLNK(cat_st.st_mode):
                    raise PropertySecurityError(
                        "SYMLINK_ESCAPE",
                        "Katalog bazy danych 'catalog' nie może być linkiem symbolicznym.",
                    )
                if not stat.S_ISDIR(cat_st.st_mode):
                    raise PropertySecurityError(
                        "INVALID_FILE_TYPE",
                        "Ścieżka 'catalog' w katalogu roboczym jest plikiem, a nie katalogiem.",
                    )
            self._catalog_dir.mkdir(parents=True, exist_ok=True)
            cat_st_after = self._catalog_dir.lstat()
            if stat.S_ISLNK(cat_st_after.st_mode) or not self._catalog_dir.resolve().is_relative_to(self._root):
                raise PropertySecurityError(
                    "SYMLINK_ESCAPE",
                    "Katalog bazy danych 'catalog' wykracza poza katalog roboczy.",
                )
            for candidate in (
                self._db_path,
                self._db_path.with_name(f"{CATALOG_DB_FILENAME}-wal"),
                self._db_path.with_name(f"{CATALOG_DB_FILENAME}-shm"),
                self._db_path.with_name(f"{CATALOG_DB_FILENAME}-journal"),
            ):
                try:
                    st = candidate.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(st.st_mode):
                    raise PropertySecurityError(
                        "SYMLINK_ESCAPE",
                        f"Plik bazy danych '{candidate.name}' nie może być linkiem symbolicznym.",
                    )
                if not stat.S_ISREG(st.st_mode):
                    raise PropertySecurityError(
                        "INVALID_FILE_TYPE",
                        f"Ścieżka bazy danych '{candidate.name}' nie jest zwykłym plikiem.",
                    )
        except PropertyCatalogError:
            raise
        except OSError as exc:
            raise PropertyCatalogError(
                "IO_ERROR",
                "Nie można uzyskać bezpiecznego dostępu do katalogu bazy danych kartoteki.",
            ) from exc

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._ensure_safe_db_paths()
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA_SQL_CORE)
            if self._use_fts5:
                conn.executescript(_SCHEMA_SQL_FTS5)
            else:
                conn.executescript(_SCHEMA_SQL_PLAIN)
            row = conn.execute("SELECT 1 FROM schema_migrations WHERE version = 1").fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at_utc) VALUES (1, ?)",
                    (_utc_now_iso(),),
                )

    def _require_owner_exists(self, conn: sqlite3.Connection, owner_kind: OwnerKind, owner_id: str) -> str:
        if owner_kind == "building":
            row = conn.execute("SELECT name FROM buildings WHERE building_id = ?", (owner_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("BUILDING_NOT_FOUND", f"Nie znaleziono budynku '{owner_id}'.")
            return str(row["name"])
        row = conn.execute("SELECT label FROM units WHERE unit_id = ?", (owner_id,)).fetchone()
        if row is None:
            raise PropertyNotFoundError("UNIT_NOT_FOUND", f"Nie znaleziono lokalu '{owner_id}'.")
        return str(row["label"])

    def _delete_search_entry(self, conn: sqlite3.Connection, kind: SearchResultKind, entity_id: str) -> None:
        table = "search_index" if self._use_fts5 else "search_index_plain"
        conn.execute(
            f"DELETE FROM {table} WHERE entity_kind = ? AND entity_id = ?",
            (kind, entity_id),
        )

    def _upsert_search_entry(
        self,
        conn: sqlite3.Connection,
        *,
        kind: SearchResultKind,
        entity_id: str,
        title: str,
        body: str,
        snippet: str,
        owner_label: str | None = None,
        linked_relative_path: str | None = None,
        unit_id: str | None = None,
        building_id: str | None = None,
    ) -> None:
        self._delete_search_entry(conn, kind, entity_id)
        table = "search_index" if self._use_fts5 else "search_index_plain"
        norm_body = normalize_search_text(f"{title} {body}")
        conn.execute(
            f"""
            INSERT INTO {table} (
                entity_kind, entity_id, owner_label, linked_relative_path,
                unit_id, building_id, title, body_normalized, snippet
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                kind,
                entity_id,
                owner_label,
                linked_relative_path,
                unit_id,
                building_id,
                title,
                norm_body,
                snippet[:400],
            ),
        )

    def _index_building_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        parts = [
            row["building_id"],
            row["name"],
            row["address"] or "",
            row["city"] or "",
            row["postal_code"] or "",
            row["parcel_teryt_id"] or "",
            row["notes"] or "",
        ]
        loc = " · ".join(p for p in (row["address"], row["city"], row["parcel_teryt_id"]) if p)
        self._upsert_search_entry(
            conn,
            kind="building",
            entity_id=str(row["building_id"]),
            title=str(row["name"]),
            body=" ".join(parts),
            snippet=loc or str(row["notes"] or row["building_id"]),
            owner_label="Budynek",
            building_id=str(row["building_id"]),
        )

    def _index_unit_row(self, conn: sqlite3.Connection, row: sqlite3.Row, building_name: str | None) -> None:
        tags = json.loads(str(row["tags_json"] or "[]"))
        parts = [
            row["unit_id"],
            row["label"],
            row["unit_number"] or "",
            row["floor_label"] or "",
            row["project_id"] or "",
            building_name or "",
            " ".join(tags),
            row["notes"] or "",
        ]
        snip = " · ".join(
            p for p in (building_name, row["unit_number"], row["floor_label"], row["project_id"]) if p
        )
        self._upsert_search_entry(
            conn,
            kind="unit",
            entity_id=str(row["unit_id"]),
            title=str(row["label"]),
            body=" ".join(parts),
            snippet=snip or str(row["unit_id"]),
            owner_label=building_name or "Lokal",
            unit_id=str(row["unit_id"]),
            building_id=str(row["building_id"]),
        )

    def _index_document_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        owner_kind = str(row["owner_kind"])
        owner_id = str(row["owner_id"])
        unit_id = owner_id if owner_kind == "unit" else None
        building_id = owner_id if owner_kind == "building" else None
        if owner_kind == "unit":
            u_row = conn.execute("SELECT building_id, label FROM units WHERE unit_id = ?", (owner_id,)).fetchone()
            building_id = str(u_row["building_id"]) if u_row else None
            owner_label = str(u_row["label"]) if u_row else owner_id
        else:
            b_row = conn.execute("SELECT name FROM buildings WHERE building_id = ?", (owner_id,)).fetchone()
            owner_label = str(b_row["name"]) if b_row else owner_id
        self._upsert_search_entry(
            conn,
            kind="document",
            entity_id=str(row["document_id"]),
            title=str(row["title"]),
            body=f"{row['title']} {row['filename']} {row['category']} {row['notes'] or ''}",
            snippet=f"{row['filename']} ({row['category']})",
            owner_label=owner_label,
            linked_relative_path=str(row["relative_path"]),
            unit_id=unit_id,
            building_id=building_id,
        )

    def _index_site_context_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        owner_kind = str(row["owner_kind"])
        owner_id = str(row["owner_id"])
        unit_id = owner_id if owner_kind == "unit" else None
        building_id = owner_id if owner_kind == "building" else None
        if owner_kind == "unit":
            u_row = conn.execute("SELECT building_id, label FROM units WHERE unit_id = ?", (owner_id,)).fetchone()
            building_id = str(u_row["building_id"]) if u_row else None
            owner_label = str(u_row["label"]) if u_row else owner_id
        else:
            b_row = conn.execute("SELECT name FROM buildings WHERE building_id = ?", (owner_id,)).fetchone()
            owner_label = str(b_row["name"]) if b_row else owner_id
        title = f"{row['source_kind']} · {row['parcel_teryt_id'] or row['context_id']}"
        self._upsert_search_entry(
            conn,
            kind="site_context",
            entity_id=str(row["context_id"]),
            title=title,
            body=f"{row['source_kind']} {row['parcel_teryt_id'] or ''} {row['crs'] or ''} {row['attribution_pl']} {row['notes'] or ''}",
            snippet=f"{row['attribution_pl']} (niezweryfikowane)",
            owner_label=owner_label,
            linked_relative_path=row["local_asset_path"],
            unit_id=unit_id,
            building_id=building_id,
        )

    def _refresh_derived_search_for_paths(self, conn: sqlite3.Connection, rel_paths: list[str]) -> None:
        """Refresh search_index rows for inventory files, photos, and history linked to ``rel_paths``."""
        if not rel_paths:
            return
        link_map = {
            str(r["relative_path"]): str(r["unit_id"])
            for r in conn.execute("SELECT relative_path, unit_id FROM inventory_links").fetchall()
        }
        unit_bldg_map = {
            str(r["unit_id"]): (str(r["building_id"]), str(r["label"]))
            for r in conn.execute("SELECT unit_id, building_id, label FROM units").fetchall()
        }
        for rel in dict.fromkeys(rel_paths):
            uid = link_map.get(rel)
            bid, u_label = unit_bldg_map.get(uid, (None, None)) if uid else (None, None)
            inv = conn.execute("SELECT * FROM inventory_files WHERE relative_path = ?", (rel,)).fetchone()
            if inv is not None:
                rooms_text = " ".join(str(x) for x in json.loads(str(inv["room_names_json"] or "[]")))
                self._upsert_search_entry(
                    conn,
                    kind="inventory_file",
                    entity_id=rel,
                    title=f"{inv['name']} ({inv['state']})",
                    body=f"{rel} {inv['project_id']} {inv['name']} {inv['state']} {rooms_text} {inv['dossier_notes']} {inv['latest_event_summary_pl'] or ''}",
                    snippet=f"{inv['project_id']} · {rel}" + (f" · {rooms_text}" if rooms_text else ""),
                    owner_label=u_label or "Plik inwentaryzacji",
                    linked_relative_path=rel,
                    unit_id=uid,
                    building_id=bid,
                )
            for pr in conn.execute(
                "SELECT * FROM dossier_photos_index WHERE linked_relative_path = ?", (rel,)
            ).fetchall():
                fname = str(pr["filename"])
                caption = pr["caption"]
                self._upsert_search_entry(
                    conn,
                    kind="photo",
                    entity_id=f"{rel}#{pr['photo_id']}",
                    title=str(caption or fname),
                    body=f"{fname} {caption or ''} {pr['linked_element_kind']} {pr['linked_element_id'] or ''} {rel}",
                    snippet=f"{fname} ({rel})",
                    owner_label=u_label or "Zdjęcie",
                    linked_relative_path=rel,
                    unit_id=uid,
                    building_id=bid,
                )
            for er in conn.execute(
                "SELECT * FROM change_events_index WHERE linked_relative_path = ?", (rel,)
            ).fetchall():
                summary_pl = str(er["summary_pl"])
                ekind = str(er["event_kind"])
                self._upsert_search_entry(
                    conn,
                    kind="history",
                    entity_id=f"{rel}#{er['entry_id']}",
                    title=f"{ekind} (r{er['revision']})",
                    body=f"{ekind} {summary_pl} {rel}",
                    snippet=summary_pl,
                    owner_label=u_label or "Historia zmian",
                    linked_relative_path=rel,
                    unit_id=uid,
                    building_id=bid,
                )

    def _refresh_search_for_unit(self, conn: sqlite3.Connection, unit_id: str) -> None:
        u_row = conn.execute("SELECT * FROM units WHERE unit_id = ?", (unit_id,)).fetchone()
        if u_row is not None:
            b_row = conn.execute(
                "SELECT name FROM buildings WHERE building_id = ?", (u_row["building_id"],)
            ).fetchone()
            self._index_unit_row(conn, u_row, str(b_row["name"]) if b_row else None)
        for d_row in conn.execute(
            "SELECT * FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?", (unit_id,)
        ).fetchall():
            self._index_document_row(conn, d_row)
        for c_row in conn.execute(
            "SELECT * FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?", (unit_id,)
        ).fetchall():
            self._index_site_context_row(conn, c_row)
        rel_paths = [
            str(r["relative_path"])
            for r in conn.execute("SELECT relative_path FROM inventory_links WHERE unit_id = ?", (unit_id,)).fetchall()
        ]
        self._refresh_derived_search_for_paths(conn, rel_paths)

    def _refresh_search_for_building(self, conn: sqlite3.Connection, building_id: str) -> None:
        b_row = conn.execute("SELECT * FROM buildings WHERE building_id = ?", (building_id,)).fetchone()
        if b_row is not None:
            self._index_building_row(conn, b_row)
        for d_row in conn.execute(
            "SELECT * FROM unit_documents WHERE owner_kind = 'building' AND owner_id = ?", (building_id,)
        ).fetchall():
            self._index_document_row(conn, d_row)
        for c_row in conn.execute(
            "SELECT * FROM site_contexts WHERE owner_kind = 'building' AND owner_id = ?", (building_id,)
        ).fetchall():
            self._index_site_context_row(conn, c_row)
        for u_row in conn.execute("SELECT unit_id FROM units WHERE building_id = ?", (building_id,)).fetchall():
            self._refresh_search_for_unit(conn, str(u_row["unit_id"]))

    def _rebuild_all_search_index(self, conn: sqlite3.Connection) -> None:
        table = "search_index" if self._use_fts5 else "search_index_plain"
        conn.execute(f"DELETE FROM {table}")
        for b_row in conn.execute("SELECT * FROM buildings").fetchall():
            self._index_building_row(conn, b_row)
        b_names = {
            str(r["building_id"]): str(r["name"])
            for r in conn.execute("SELECT building_id, name FROM buildings").fetchall()
        }
        for u_row in conn.execute("SELECT * FROM units").fetchall():
            self._index_unit_row(conn, u_row, b_names.get(str(u_row["building_id"])))
        for d_row in conn.execute("SELECT * FROM unit_documents").fetchall():
            self._index_document_row(conn, d_row)
        for c_row in conn.execute("SELECT * FROM site_contexts").fetchall():
            self._index_site_context_row(conn, c_row)
        all_paths = [
            str(r["relative_path"])
            for r in conn.execute("SELECT relative_path FROM inventory_files").fetchall()
        ]
        self._refresh_derived_search_for_paths(conn, all_paths)

    # ------------------------------------------------------------------
    # Buildings CRUD
    # ------------------------------------------------------------------

    def _row_to_building(self, conn: sqlite3.Connection, row: sqlite3.Row) -> BuildingRecord:
        bid = str(row["building_id"])
        unit_count = int(conn.execute("SELECT COUNT(*) FROM units WHERE building_id = ?", (bid,)).fetchone()[0])
        doc_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM unit_documents WHERE owner_kind = 'building' AND owner_id = ?",
                (bid,),
            ).fetchone()[0]
        )
        ctx_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM site_contexts WHERE owner_kind = 'building' AND owner_id = ?",
                (bid,),
            ).fetchone()[0]
        )
        return BuildingRecord(
            building_id=bid,
            name=str(row["name"]),
            address=row["address"],
            city=row["city"],
            postal_code=row["postal_code"],
            year_built=row["year_built"],
            floors_count=row["floors_count"],
            parcel_teryt_id=row["parcel_teryt_id"],
            north_angle_deg=row["north_angle_deg"],
            notes=row["notes"],
            unit_count=unit_count,
            document_count=doc_count,
            context_count=ctx_count,
            created_at_utc=str(row["created_at_utc"]),
            updated_at_utc=str(row["updated_at_utc"]),
        )

    def create_building(self, payload: BuildingCreate) -> BuildingRecord:
        bid = payload.building_id or f"bld_{uuid.uuid4().hex[:10]}"
        now = _utc_now_iso()
        with self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO buildings (
                        building_id, name, address, city, postal_code, year_built,
                        floors_count, parcel_teryt_id, north_angle_deg, notes,
                        created_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bid,
                        payload.name,
                        payload.address,
                        payload.city,
                        payload.postal_code,
                        payload.year_built,
                        payload.floors_count,
                        payload.parcel_teryt_id,
                        payload.north_angle_deg,
                        payload.notes,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PropertyConflictError(
                    "BUILDING_ALREADY_EXISTS", f"Budynek o identyfikatorze '{bid}' już istnieje."
                ) from exc
            row = conn.execute("SELECT * FROM buildings WHERE building_id = ?", (bid,)).fetchone()
            assert row is not None
            self._index_building_row(conn, row)
            return self._row_to_building(conn, row)

    def get_building(self, building_id: str) -> BuildingRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM buildings WHERE building_id = ?", (building_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("BUILDING_NOT_FOUND", f"Nie znaleziono budynku '{building_id}'.")
            return self._row_to_building(conn, row)

    def list_buildings(self) -> tuple[BuildingRecord, ...]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM buildings ORDER BY name COLLATE NOCASE, building_id").fetchall()
            return tuple(self._row_to_building(conn, r) for r in rows)

    def update_building(self, building_id: str, payload: BuildingUpdate) -> BuildingRecord:
        fields = payload.model_dump(exclude_unset=True)
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM buildings WHERE building_id = ?", (building_id,)).fetchone()
            if existing is None:
                raise PropertyNotFoundError("BUILDING_NOT_FOUND", f"Nie znaleziono budynku '{building_id}'.")
            merged: dict[str, Any] = dict(existing)
            for key, val in fields.items():
                if key == "name" and val is None:
                    raise PropertyCatalogError("INVALID_FIELD", "Nazwa budynku nie może być pusta.")
                merged[key] = val
            merged["updated_at_utc"] = _utc_now_iso()
            conn.execute(
                """
                UPDATE buildings SET
                    name = ?, address = ?, city = ?, postal_code = ?, year_built = ?,
                    floors_count = ?, parcel_teryt_id = ?, north_angle_deg = ?, notes = ?,
                    updated_at_utc = ?
                WHERE building_id = ?
                """,
                (
                    merged["name"],
                    merged["address"],
                    merged["city"],
                    merged["postal_code"],
                    merged["year_built"],
                    merged["floors_count"],
                    merged["parcel_teryt_id"],
                    merged["north_angle_deg"],
                    merged["notes"],
                    merged["updated_at_utc"],
                    building_id,
                ),
            )
            row = conn.execute("SELECT * FROM buildings WHERE building_id = ?", (building_id,)).fetchone()
            assert row is not None
            self._refresh_search_for_building(conn, building_id)
            return self._row_to_building(conn, row)

    def delete_building_with_dependents(
        self, building_id: str, *, force: bool = False
    ) -> tuple[list[PropertyDocumentRecord], list[SiteContextRecord]]:
        """Atomically delete a building and return deleted document/context records for file cleanup."""
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM buildings WHERE building_id = ?", (building_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("BUILDING_NOT_FOUND", f"Nie znaleziono budynku '{building_id}'.")
            unit_rows = conn.execute("SELECT unit_id FROM units WHERE building_id = ?", (building_id,)).fetchall()
            doc_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM unit_documents WHERE owner_kind = 'building' AND owner_id = ?",
                    (building_id,),
                ).fetchone()[0]
            )
            ctx_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM site_contexts WHERE owner_kind = 'building' AND owner_id = ?",
                    (building_id,),
                ).fetchone()[0]
            )
            if (unit_rows or doc_cnt or ctx_cnt) and not force:
                raise PropertyConflictError(
                    "BUILDING_HAS_DEPENDENTS",
                    "Nie można usunąć budynku posiadającego powiązane lokale, dokumenty lub kontekst działki.",
                )
            deleted_docs: list[PropertyDocumentRecord] = []
            deleted_ctxs: list[SiteContextRecord] = []
            detached_paths: list[str] = []
            for u_row in unit_rows:
                uid = str(u_row["unit_id"])
                detached_paths.extend(
                    str(r["relative_path"])
                    for r in conn.execute(
                        "SELECT relative_path FROM inventory_links WHERE unit_id = ?", (uid,)
                    ).fetchall()
                )
                for doc in conn.execute(
                    "SELECT * FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?", (uid,)
                ).fetchall():
                    deleted_docs.append(self._row_to_document(doc))
                    self._delete_search_entry(conn, "document", str(doc["document_id"]))
                for ctx in conn.execute(
                    "SELECT * FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?", (uid,)
                ).fetchall():
                    deleted_ctxs.append(self._row_to_site_context(ctx))
                    self._delete_search_entry(conn, "site_context", str(ctx["context_id"]))
                conn.execute("DELETE FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?", (uid,))
                conn.execute("DELETE FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?", (uid,))
                self._delete_search_entry(conn, "unit", uid)
                conn.execute("DELETE FROM units WHERE unit_id = ?", (uid,))
            for doc in conn.execute(
                "SELECT * FROM unit_documents WHERE owner_kind = 'building' AND owner_id = ?",
                (building_id,),
            ).fetchall():
                deleted_docs.append(self._row_to_document(doc))
                self._delete_search_entry(conn, "document", str(doc["document_id"]))
            for ctx in conn.execute(
                "SELECT * FROM site_contexts WHERE owner_kind = 'building' AND owner_id = ?",
                (building_id,),
            ).fetchall():
                deleted_ctxs.append(self._row_to_site_context(ctx))
                self._delete_search_entry(conn, "site_context", str(ctx["context_id"]))
            conn.execute(
                "DELETE FROM unit_documents WHERE owner_kind = 'building' AND owner_id = ?", (building_id,)
            )
            conn.execute(
                "DELETE FROM site_contexts WHERE owner_kind = 'building' AND owner_id = ?", (building_id,)
            )
            self._delete_search_entry(conn, "building", building_id)
            conn.execute("DELETE FROM buildings WHERE building_id = ?", (building_id,))
            self._refresh_derived_search_for_paths(conn, detached_paths)
            return deleted_docs, deleted_ctxs

    def delete_building(self, building_id: str, *, force: bool = False) -> None:
        self.delete_building_with_dependents(building_id, force=force)

    # ------------------------------------------------------------------
    # Units CRUD & Inventory file linking
    # ------------------------------------------------------------------

    def _row_to_unit(self, conn: sqlite3.Connection, row: sqlite3.Row) -> UnitRecord:
        uid = str(row["unit_id"])
        b_row = conn.execute("SELECT name FROM buildings WHERE building_id = ?", (row["building_id"],)).fetchone()
        b_name = str(b_row["name"]) if b_row else None
        inv_cnt = int(conn.execute("SELECT COUNT(*) FROM inventory_links WHERE unit_id = ?", (uid,)).fetchone()[0])
        doc_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?",
                (uid,),
            ).fetchone()[0]
        )
        photo_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM dossier_photos_index p
                JOIN inventory_links l ON l.relative_path = p.linked_relative_path
                WHERE l.unit_id = ?
                """,
                (uid,),
            ).fetchone()[0]
        )
        ctx_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?",
                (uid,),
            ).fetchone()[0]
        )
        tags_raw = json.loads(str(row["tags_json"] or "[]"))
        return UnitRecord(
            unit_id=uid,
            building_id=str(row["building_id"]),
            building_name=b_name,
            label=str(row["label"]),
            unit_number=row["unit_number"],
            floor_label=row["floor_label"],
            project_id=row["project_id"],
            tags=tuple(str(t) for t in tags_raw),
            notes=row["notes"],
            inventory_file_count=inv_cnt,
            document_count=doc_cnt,
            photo_count=photo_cnt,
            context_count=ctx_cnt,
            created_at_utc=str(row["created_at_utc"]),
            updated_at_utc=str(row["updated_at_utc"]),
        )

    def create_unit(self, payload: UnitCreate) -> UnitRecord:
        uid = payload.unit_id or f"unit_{uuid.uuid4().hex[:10]}"
        now = _utc_now_iso()
        with self._connect() as conn:
            b_name = self._require_owner_exists(conn, "building", payload.building_id)
            try:
                conn.execute(
                    """
                    INSERT INTO units (
                        unit_id, building_id, label, unit_number, floor_label,
                        project_id, tags_json, notes, created_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        payload.building_id,
                        payload.label,
                        payload.unit_number,
                        payload.floor_label,
                        payload.project_id,
                        json.dumps(list(payload.tags), ensure_ascii=False),
                        payload.notes,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PropertyConflictError(
                    "UNIT_ALREADY_EXISTS", f"Lokal o identyfikatorze '{uid}' już istnieje."
                ) from exc
            row = conn.execute("SELECT * FROM units WHERE unit_id = ?", (uid,)).fetchone()
            assert row is not None
            self._index_unit_row(conn, row, b_name)
            return self._row_to_unit(conn, row)

    def get_unit(self, unit_id: str) -> UnitRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM units WHERE unit_id = ?", (unit_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("UNIT_NOT_FOUND", f"Nie znaleziono lokalu '{unit_id}'.")
            return self._row_to_unit(conn, row)

    def list_units(self, *, building_id: str | None = None) -> tuple[UnitRecord, ...]:
        with self._connect() as conn:
            if building_id is not None:
                rows = conn.execute(
                    "SELECT * FROM units WHERE building_id = ? ORDER BY unit_number, label COLLATE NOCASE, unit_id",
                    (building_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM units ORDER BY building_id, unit_number, label COLLATE NOCASE, unit_id"
                ).fetchall()
            return tuple(self._row_to_unit(conn, r) for r in rows)

    def update_unit(self, unit_id: str, payload: UnitUpdate) -> UnitRecord:
        fields = payload.model_dump(exclude_unset=True)
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM units WHERE unit_id = ?", (unit_id,)).fetchone()
            if existing is None:
                raise PropertyNotFoundError("UNIT_NOT_FOUND", f"Nie znaleziono lokalu '{unit_id}'.")
            merged: dict[str, Any] = dict(existing)
            if "building_id" in fields:
                if fields["building_id"] is None:
                    raise PropertyCatalogError("INVALID_FIELD", "Identyfikator budynku nie może być pusty.")
                merged["building_id"] = fields["building_id"]
            if "label" in fields:
                if fields["label"] is None:
                    raise PropertyCatalogError("INVALID_FIELD", "Etykieta lokalu nie może być pusta.")
                merged["label"] = fields["label"]
            for key in ("unit_number", "floor_label", "project_id", "notes"):
                if key in fields:
                    merged[key] = fields[key]
            if "tags" in fields:
                if fields["tags"] is None:
                    raise PropertyCatalogError("INVALID_FIELD", "Lista tagów nie może być wartością null.")
                merged["tags_json"] = json.dumps(list(fields["tags"]), ensure_ascii=False)
            self._require_owner_exists(conn, "building", str(merged["building_id"]))
            merged["updated_at_utc"] = _utc_now_iso()
            conn.execute(
                """
                UPDATE units SET
                    building_id = ?, label = ?, unit_number = ?, floor_label = ?,
                    project_id = ?, tags_json = ?, notes = ?, updated_at_utc = ?
                WHERE unit_id = ?
                """,
                (
                    merged["building_id"],
                    merged["label"],
                    merged["unit_number"],
                    merged["floor_label"],
                    merged["project_id"],
                    merged["tags_json"],
                    merged["notes"],
                    merged["updated_at_utc"],
                    unit_id,
                ),
            )
            row = conn.execute("SELECT * FROM units WHERE unit_id = ?", (unit_id,)).fetchone()
            assert row is not None
            self._refresh_search_for_unit(conn, unit_id)
            return self._row_to_unit(conn, row)

    def delete_unit_with_dependents(
        self, unit_id: str, *, force: bool = False
    ) -> tuple[list[PropertyDocumentRecord], list[SiteContextRecord]]:
        """Atomically delete a unit and return deleted document/context records for file cleanup."""
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM units WHERE unit_id = ?", (unit_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("UNIT_NOT_FOUND", f"Nie znaleziono lokalu '{unit_id}'.")
            doc_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?",
                    (unit_id,),
                ).fetchone()[0]
            )
            ctx_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?",
                    (unit_id,),
                ).fetchone()[0]
            )
            detached_paths = [
                str(r["relative_path"])
                for r in conn.execute(
                    "SELECT relative_path FROM inventory_links WHERE unit_id = ?", (unit_id,)
                ).fetchall()
            ]
            if (doc_cnt or ctx_cnt or detached_paths) and not force:
                raise PropertyConflictError(
                    "UNIT_HAS_DEPENDENTS",
                    "Nie można usunąć lokalu posiadającego powiązane pliki, dokumenty lub kontekst działki.",
                )
            deleted_docs: list[PropertyDocumentRecord] = []
            deleted_ctxs: list[SiteContextRecord] = []
            for doc in conn.execute(
                "SELECT * FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?", (unit_id,)
            ).fetchall():
                deleted_docs.append(self._row_to_document(doc))
                self._delete_search_entry(conn, "document", str(doc["document_id"]))
            for ctx in conn.execute(
                "SELECT * FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?", (unit_id,)
            ).fetchall():
                deleted_ctxs.append(self._row_to_site_context(ctx))
                self._delete_search_entry(conn, "site_context", str(ctx["context_id"]))
            conn.execute("DELETE FROM unit_documents WHERE owner_kind = 'unit' AND owner_id = ?", (unit_id,))
            conn.execute("DELETE FROM site_contexts WHERE owner_kind = 'unit' AND owner_id = ?", (unit_id,))
            conn.execute("DELETE FROM inventory_links WHERE unit_id = ?", (unit_id,))
            self._delete_search_entry(conn, "unit", unit_id)
            conn.execute("DELETE FROM units WHERE unit_id = ?", (unit_id,))
            self._refresh_derived_search_for_paths(conn, detached_paths)
            return deleted_docs, deleted_ctxs

    def delete_unit(self, unit_id: str, *, force: bool = False) -> None:
        self.delete_unit_with_dependents(unit_id, force=force)

    def link_inventory_file(self, relative_path: str, unit_id: str) -> None:
        norm = _validate_rel_path(relative_path)
        with self._connect() as conn:
            self._require_owner_exists(conn, "unit", unit_id)
            conn.execute(
                """
                INSERT INTO inventory_links (relative_path, unit_id, linked_at_utc)
                VALUES (?, ?, ?)
                ON CONFLICT(relative_path) DO UPDATE SET unit_id = excluded.unit_id, linked_at_utc = excluded.linked_at_utc
                """,
                (norm, unit_id, _utc_now_iso()),
            )
            self._refresh_derived_search_for_paths(conn, [norm])

    def unlink_inventory_file(self, relative_path: str) -> None:
        norm = _validate_rel_path(relative_path)
        with self._connect() as conn:
            conn.execute("DELETE FROM inventory_links WHERE relative_path = ?", (norm,))
            self._refresh_derived_search_for_paths(conn, [norm])

    def list_inventory_files(self, *, unit_id: str | None = None) -> tuple[InventoryFileIndex, ...]:
        with self._connect() as conn:
            if unit_id is not None:
                rows = conn.execute(
                    """
                    SELECT f.*, l.unit_id FROM inventory_files f
                    JOIN inventory_links l ON l.relative_path = f.relative_path
                    WHERE l.unit_id = ?
                    ORDER BY f.relative_path
                    """,
                    (unit_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT f.*, l.unit_id FROM inventory_files f
                    LEFT JOIN inventory_links l ON l.relative_path = f.relative_path
                    ORDER BY f.relative_path
                    """
                ).fetchall()
            return tuple(
                InventoryFileIndex(
                    relative_path=str(r["relative_path"]),
                    unit_id=r["unit_id"],
                    project_id=str(r["project_id"]),
                    name=str(r["name"]),
                    state=str(r["state"]),  # type: ignore[arg-type]
                    schema_version=str(r["schema_version"]),
                    room_count=int(r["room_count"]),
                    geometric_floor_area_m2=r["geometric_floor_area_m2"],
                    has_underlay=bool(r["has_underlay"]),
                    is_valid=bool(r["is_valid"]),
                    sha256=str(r["sha256"]),
                    modified_at_utc=str(r["modified_at_utc"]),
                    snapshot_count=int(r["snapshot_count"]),
                    change_log_entry_count=int(r["change_log_entry_count"]),
                    lineage_parent_path=r["lineage_parent_path"],
                    latest_event_summary_pl=r["latest_event_summary_pl"],
                    photo_count=int(r["photo_count"]),
                    room_names=tuple(str(x) for x in json.loads(str(r["room_names_json"] or "[]"))),
                )
                for r in rows
            )

    def list_photos(self, *, unit_id: str | None = None) -> tuple[PhotoIndexRecord, ...]:
        with self._connect() as conn:
            if unit_id is not None:
                rows = conn.execute(
                    """
                    SELECT p.*, l.unit_id FROM dossier_photos_index p
                    JOIN inventory_links l ON l.relative_path = p.linked_relative_path
                    WHERE l.unit_id = ?
                    ORDER BY p.linked_relative_path, p.photo_id
                    """,
                    (unit_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT p.*, l.unit_id FROM dossier_photos_index p
                    LEFT JOIN inventory_links l ON l.relative_path = p.linked_relative_path
                    ORDER BY p.linked_relative_path, p.photo_id
                    """
                ).fetchall()
            return tuple(
                PhotoIndexRecord(
                    photo_id=str(r["photo_id"]),
                    linked_relative_path=str(r["linked_relative_path"]),
                    unit_id=r["unit_id"],
                    filename=str(r["filename"]),
                    caption=r["caption"],
                    linked_element_kind=str(r["linked_element_kind"]),
                    linked_element_id=r["linked_element_id"],
                    sha256=str(r["sha256"]),
                )
                for r in rows
            )

    # ------------------------------------------------------------------
    # Documents CRUD
    # ------------------------------------------------------------------

    def _row_to_document(self, row: sqlite3.Row) -> PropertyDocumentRecord:
        return PropertyDocumentRecord(
            document_id=str(row["document_id"]),
            owner_kind=str(row["owner_kind"]),  # type: ignore[arg-type]
            owner_id=str(row["owner_id"]),
            title=str(row["title"]),
            category=str(row["category"]),  # type: ignore[arg-type]
            relative_path=str(row["relative_path"]),
            filename=str(row["filename"]),
            content_type=str(row["content_type"]),
            size_bytes=int(row["size_bytes"]),
            sha256=str(row["sha256"]),
            notes=row["notes"],
            created_at_utc=str(row["created_at_utc"]),
        )

    def register_document(self, doc: PropertyDocumentRecord) -> PropertyDocumentRecord:
        with self._connect() as conn:
            self._require_owner_exists(conn, doc.owner_kind, doc.owner_id)
            try:
                conn.execute(
                    """
                    INSERT INTO unit_documents (
                        document_id, owner_kind, owner_id, title, category,
                        relative_path, filename, content_type, size_bytes,
                        sha256, notes, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc.document_id,
                        doc.owner_kind,
                        doc.owner_id,
                        doc.title,
                        doc.category,
                        doc.relative_path,
                        doc.filename,
                        doc.content_type,
                        doc.size_bytes,
                        doc.sha256,
                        doc.notes,
                        doc.created_at_utc,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PropertyConflictError(
                    "DOCUMENT_CONFLICT",
                    f"Dokument '{doc.document_id}' lub ścieżka '{doc.relative_path}' już istnieje.",
                ) from exc
            row = conn.execute("SELECT * FROM unit_documents WHERE document_id = ?", (doc.document_id,)).fetchone()
            assert row is not None
            self._index_document_row(conn, row)
            return self._row_to_document(row)

    def get_document(self, document_id: str) -> PropertyDocumentRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM unit_documents WHERE document_id = ?", (document_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("DOCUMENT_NOT_FOUND", f"Nie znaleziono dokumentu '{document_id}'.")
            return self._row_to_document(row)

    def list_documents(
        self,
        *,
        owner_kind: OwnerKind | None = None,
        owner_id: str | None = None,
        category: DocumentCategory | None = None,
    ) -> tuple[PropertyDocumentRecord, ...]:
        clauses: list[str] = []
        params: list[Any] = []
        if owner_kind is not None:
            clauses.append("owner_kind = ?")
            params.append(owner_kind)
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM unit_documents{where} ORDER BY created_at_utc DESC, document_id",
                params,
            ).fetchall()
            return tuple(self._row_to_document(r) for r in rows)

    def delete_document(self, document_id: str) -> PropertyDocumentRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM unit_documents WHERE document_id = ?", (document_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError("DOCUMENT_NOT_FOUND", f"Nie znaleziono dokumentu '{document_id}'.")
            doc = self._row_to_document(row)
            self._delete_search_entry(conn, "document", document_id)
            conn.execute("DELETE FROM unit_documents WHERE document_id = ?", (document_id,))
            return doc

    # ------------------------------------------------------------------
    # Site contexts CRUD (strictly unverified)
    # ------------------------------------------------------------------

    def _row_to_site_context(self, row: sqlite3.Row) -> SiteContextRecord:
        bbox2180 = json.loads(str(row["bbox_epsg2180_json"])) if row["bbox_epsg2180_json"] else None
        bbox4326 = json.loads(str(row["bbox_wgs84_json"])) if row["bbox_wgs84_json"] else None
        return SiteContextRecord(
            context_id=str(row["context_id"]),
            owner_kind=str(row["owner_kind"]),  # type: ignore[arg-type]
            owner_id=str(row["owner_id"]),
            source_kind=str(row["source_kind"]),  # type: ignore[arg-type]
            verification_status="unverified",
            parcel_teryt_id=row["parcel_teryt_id"],
            crs=row["crs"],
            north_angle_deg=row["north_angle_deg"],
            bbox_epsg2180=tuple(float(x) for x in bbox2180) if bbox2180 else None,  # type: ignore[arg-type]
            bbox_wgs84=tuple(float(x) for x in bbox4326) if bbox4326 else None,  # type: ignore[arg-type]
            centroid_lat=row["centroid_lat"],
            centroid_lon=row["centroid_lon"],
            geometry_geojson_json=row["geometry_geojson_json"],
            local_asset_path=row["local_asset_path"],
            sha256=row["sha256"],
            attribution_pl=str(row["attribution_pl"]),
            disclaimer_pl=str(row["disclaimer_pl"] or GEOPORTAL_DISCLAIMER_PL),
            fetched_at_utc=str(row["fetched_at_utc"]),
            notes=row["notes"],
        )

    def save_site_context(self, ctx: SiteContextRecord) -> SiteContextRecord:
        with self._connect() as conn:
            self._require_owner_exists(conn, ctx.owner_kind, ctx.owner_id)
            existing = conn.execute(
                "SELECT owner_kind, owner_id, source_kind FROM site_contexts WHERE context_id = ?",
                (ctx.context_id,),
            ).fetchone()
            if existing is not None and (
                str(existing["owner_kind"]) != ctx.owner_kind
                or str(existing["owner_id"]) != ctx.owner_id
                or str(existing["source_kind"]) != ctx.source_kind
            ):
                raise PropertyConflictError(
                    "SITE_CONTEXT_CONFLICT",
                    f"Kontekst działki '{ctx.context_id}' należy już do innego właściciela lub źródła.",
                )
            conn.execute(
                """
                INSERT INTO site_contexts (
                    context_id, owner_kind, owner_id, source_kind, verification_status,
                    parcel_teryt_id, crs, north_angle_deg, bbox_epsg2180_json, bbox_wgs84_json,
                    centroid_lat, centroid_lon, geometry_geojson_json, local_asset_path,
                    sha256, attribution_pl, disclaimer_pl, fetched_at_utc, notes
                ) VALUES (?, ?, ?, ?, 'unverified', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(context_id) DO UPDATE SET
                    parcel_teryt_id = excluded.parcel_teryt_id,
                    crs = excluded.crs,
                    north_angle_deg = excluded.north_angle_deg,
                    bbox_epsg2180_json = excluded.bbox_epsg2180_json,
                    bbox_wgs84_json = excluded.bbox_wgs84_json,
                    centroid_lat = excluded.centroid_lat,
                    centroid_lon = excluded.centroid_lon,
                    geometry_geojson_json = excluded.geometry_geojson_json,
                    local_asset_path = excluded.local_asset_path,
                    sha256 = excluded.sha256,
                    attribution_pl = excluded.attribution_pl,
                    disclaimer_pl = excluded.disclaimer_pl,
                    fetched_at_utc = excluded.fetched_at_utc,
                    notes = excluded.notes
                """,
                (
                    ctx.context_id,
                    ctx.owner_kind,
                    ctx.owner_id,
                    ctx.source_kind,
                    ctx.parcel_teryt_id,
                    ctx.crs,
                    ctx.north_angle_deg,
                    json.dumps(list(ctx.bbox_epsg2180)) if ctx.bbox_epsg2180 is not None else None,
                    json.dumps(list(ctx.bbox_wgs84)) if ctx.bbox_wgs84 is not None else None,
                    ctx.centroid_lat,
                    ctx.centroid_lon,
                    ctx.geometry_geojson_json,
                    ctx.local_asset_path,
                    ctx.sha256,
                    ctx.attribution_pl,
                    GEOPORTAL_DISCLAIMER_PL,
                    ctx.fetched_at_utc,
                    ctx.notes,
                ),
            )
            row = conn.execute("SELECT * FROM site_contexts WHERE context_id = ?", (ctx.context_id,)).fetchone()
            assert row is not None
            self._index_site_context_row(conn, row)
            return self._row_to_site_context(row)

    def get_site_context(self, context_id: str) -> SiteContextRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM site_contexts WHERE context_id = ?", (context_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError(
                    "SITE_CONTEXT_NOT_FOUND", f"Nie znaleziono kontekstu działki '{context_id}'."
                )
            return self._row_to_site_context(row)

    def list_site_contexts(
        self,
        *,
        owner_kind: OwnerKind | None = None,
        owner_id: str | None = None,
    ) -> tuple[SiteContextRecord, ...]:
        clauses: list[str] = []
        params: list[Any] = []
        if owner_kind is not None:
            clauses.append("owner_kind = ?")
            params.append(owner_kind)
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM site_contexts{where} ORDER BY fetched_at_utc DESC, context_id",
                params,
            ).fetchall()
            return tuple(self._row_to_site_context(r) for r in rows)

    def update_site_context_north_angle(
        self, context_id: str, north_angle_deg: float | None
    ) -> SiteContextRecord:
        if isinstance(north_angle_deg, bool):
            raise PropertyCatalogError("INVALID_FIELD", "Kąt północy nie może być wartością bool.")
        if north_angle_deg is not None and not (0.0 <= north_angle_deg < 360.0):
            raise PropertyCatalogError("INVALID_FIELD", "Kąt północy musi mieścić się w zakresie [0, 360).")
        with self._connect() as conn:
            existing = conn.execute("SELECT 1 FROM site_contexts WHERE context_id = ?", (context_id,)).fetchone()
            if existing is None:
                raise PropertyNotFoundError(
                    "SITE_CONTEXT_NOT_FOUND", f"Nie znaleziono kontekstu działki '{context_id}'."
                )
            conn.execute(
                "UPDATE site_contexts SET north_angle_deg = ? WHERE context_id = ?",
                (north_angle_deg, context_id),
            )
            row = conn.execute("SELECT * FROM site_contexts WHERE context_id = ?", (context_id,)).fetchone()
            assert row is not None
            return self._row_to_site_context(row)

    def delete_site_context(self, context_id: str) -> SiteContextRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM site_contexts WHERE context_id = ?", (context_id,)).fetchone()
            if row is None:
                raise PropertyNotFoundError(
                    "SITE_CONTEXT_NOT_FOUND", f"Nie znaleziono kontekstu działki '{context_id}'."
                )
            ctx = self._row_to_site_context(row)
            self._delete_search_entry(conn, "site_context", context_id)
            conn.execute("DELETE FROM site_contexts WHERE context_id = ?", (context_id,))
            return ctx

    # ------------------------------------------------------------------
    # Deterministic workspace reindex & full-text search
    # ------------------------------------------------------------------

    def reindex_workspace(self, store: WorkspaceStore) -> CatalogStats:
        """Rebuild derived project/dossier/photo/change-log/FTS indexes atomically from disk."""
        projects = store.list_projects()
        inv_rows: list[tuple[Any, ...]] = []
        photo_rows: list[tuple[Any, ...]] = []
        event_rows: list[tuple[Any, ...]] = []
        file_search_meta: list[dict[str, Any]] = []

        for summary in projects:
            rel = summary.relative_path
            room_names: list[str] = []
            floor_area_m2: float | None = None
            try:
                _, apt, _ = store.read_apartment(rel)
                room_names = [r.name for r in apt.rooms]
                if summary.is_valid_apartment:
                    metrics = calculate_apartment_metrics(apt)
                    floor_area_m2 = metrics.total_geometric_floor_area_m2
            except (WorkspaceNotFoundError, OSError):
                continue
            except (WorkspaceError, GeometryError, ValueError):
                floor_area_m2 = None

            dossier_notes = ""
            p_count = 0
            try:
                dossier = store.read_dossier(rel)
            except (WorkspaceError, WorkspaceNotFoundError, OSError):
                dossier = None
            if dossier is not None:
                meta = dossier.metadata
                dossier_notes = " ".join(
                    str(x)
                    for x in (
                        meta.address,
                        meta.city,
                        meta.client_name,
                        meta.prepared_by,
                        meta.building_notes,
                        meta.general_notes,
                    )
                    if x
                )
                p_count = len(dossier.photos)
                for ph in dossier.photos:
                    photo_rows.append(
                        (
                            ph.photo_id,
                            rel,
                            ph.filename,
                            ph.caption,
                            ph.linked_element_kind,
                            ph.linked_element_id,
                            ph.sha256,
                        )
                    )

            snap_count = 0
            entry_count = 0
            lineage_parent: str | None = None
            latest_summary: str | None = None
            try:
                log = store.read_change_log(rel)
            except (WorkspaceError, WorkspaceNotFoundError, OSError):
                log = None
            if log is not None:
                snap_count = len(log.snapshots)
                entry_count = len(log.entries)
                lineage_parent = log.lineage.parent_relative_path if log.lineage else None
                latest_summary = log.entries[-1].summary_pl if log.entries else None
                for entry in log.entries:
                    event_rows.append(
                        (
                            entry.entry_id,
                            rel,
                            entry.event_kind,
                            entry.revision,
                            entry.timestamp_utc,
                            entry.summary_pl,
                        )
                    )

            inv_rows.append(
                (
                    rel,
                    summary.project_id,
                    summary.name,
                    summary.state,
                    summary.schema_version,
                    summary.room_count,
                    floor_area_m2,
                    1 if summary.has_underlay else 0,
                    1 if summary.is_valid_apartment else 0,
                    summary.sha256,
                    summary.modified_at_utc,
                    snap_count,
                    entry_count,
                    lineage_parent,
                    latest_summary,
                    p_count,
                    json.dumps(room_names, ensure_ascii=False),
                    dossier_notes,
                )
            )
            file_search_meta.append(
                {
                    "rel": rel,
                    "project_id": summary.project_id,
                    "name": summary.name,
                    "state": summary.state,
                    "rooms": " ".join(room_names),
                    "dossier_notes": dossier_notes,
                    "latest_summary": latest_summary or "",
                }
            )

        now = _utc_now_iso()
        table = "search_index" if self._use_fts5 else "search_index_plain"
        with self._connect() as conn:
            conn.execute("DELETE FROM inventory_files")
            conn.execute("DELETE FROM dossier_photos_index")
            conn.execute("DELETE FROM change_events_index")
            conn.execute(f"DELETE FROM {table}")

            conn.executemany(
                """
                INSERT INTO inventory_files (
                    relative_path, project_id, name, state, schema_version,
                    room_count, geometric_floor_area_m2, has_underlay, is_valid,
                    sha256, modified_at_utc, snapshot_count, change_log_entry_count,
                    lineage_parent_path, latest_event_summary_pl, photo_count, room_names_json,
                    dossier_notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                inv_rows,
            )
            conn.executemany(
                """
                INSERT INTO dossier_photos_index (
                    photo_id, linked_relative_path, filename, caption,
                    linked_element_kind, linked_element_id, sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                photo_rows,
            )
            conn.executemany(
                """
                INSERT INTO change_events_index (
                    entry_id, linked_relative_path, event_kind, revision,
                    timestamp_utc, summary_pl
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                event_rows,
            )

            link_map = {
                str(r["relative_path"]): str(r["unit_id"])
                for r in conn.execute("SELECT relative_path, unit_id FROM inventory_links").fetchall()
            }
            unit_bldg_map = {
                str(r["unit_id"]): (str(r["building_id"]), str(r["label"]))
                for r in conn.execute("SELECT unit_id, building_id, label FROM units").fetchall()
            }
            bldg_names = {
                str(r["building_id"]): str(r["name"])
                for r in conn.execute("SELECT building_id, name FROM buildings").fetchall()
            }

            for b_row in conn.execute("SELECT * FROM buildings").fetchall():
                self._index_building_row(conn, b_row)
            for u_row in conn.execute("SELECT * FROM units").fetchall():
                self._index_unit_row(conn, u_row, bldg_names.get(str(u_row["building_id"])))
            for d_row in conn.execute("SELECT * FROM unit_documents").fetchall():
                self._index_document_row(conn, d_row)
            for c_row in conn.execute("SELECT * FROM site_contexts").fetchall():
                self._index_site_context_row(conn, c_row)

            for fm in file_search_meta:
                rel = fm["rel"]
                uid = link_map.get(rel)
                bid, u_label = unit_bldg_map.get(uid, (None, None)) if uid else (None, None)
                self._upsert_search_entry(
                    conn,
                    kind="inventory_file",
                    entity_id=rel,
                    title=f"{fm['name']} ({fm['state']})",
                    body=f"{rel} {fm['project_id']} {fm['name']} {fm['state']} {fm['rooms']} {fm['dossier_notes']} {fm['latest_summary']}",
                    snippet=f"{fm['project_id']} · {rel}" + (f" · {fm['rooms']}" if fm["rooms"] else ""),
                    owner_label=u_label or "Plik inwentaryzacji",
                    linked_relative_path=rel,
                    unit_id=uid,
                    building_id=bid,
                )

            for pr in photo_rows:
                photo_id, rel, fname, caption, ekind, eid, _ = pr
                uid = link_map.get(rel)
                bid, u_label = unit_bldg_map.get(uid, (None, None)) if uid else (None, None)
                self._upsert_search_entry(
                    conn,
                    kind="photo",
                    entity_id=f"{rel}#{photo_id}",
                    title=caption or fname,
                    body=f"{fname} {caption or ''} {ekind} {eid or ''} {rel}",
                    snippet=f"{fname} ({rel})",
                    owner_label=u_label or "Zdjęcie",
                    linked_relative_path=rel,
                    unit_id=uid,
                    building_id=bid,
                )

            for er in event_rows:
                entry_id, rel, ekind, rev, _ts, summary_pl = er
                uid = link_map.get(rel)
                bid, u_label = unit_bldg_map.get(uid, (None, None)) if uid else (None, None)
                self._upsert_search_entry(
                    conn,
                    kind="history",
                    entity_id=f"{rel}#{entry_id}",
                    title=f"{ekind} (r{rev})",
                    body=f"{ekind} {summary_pl} {rel}",
                    snippet=summary_pl,
                    owner_label=u_label or "Historia zmian",
                    linked_relative_path=rel,
                    unit_id=uid,
                    building_id=bid,
                )

            conn.execute(
                """
                INSERT INTO catalog_meta (key, value) VALUES ('last_reindexed_at_utc', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (now,),
            )

        return self.stats()

    def search(
        self,
        query: str,
        *,
        kinds: tuple[SearchResultKind, ...] | None = None,
        limit: int = 50,
    ) -> SearchResponse:
        cleaned = query.strip()[:MAX_SEARCH_QUERY_CHARS]
        safe_limit = max(1, min(200, int(limit)))
        tokens = _SEARCH_TOKEN_RE.findall(normalize_search_text(cleaned))
        if not tokens:
            return SearchResponse(query=cleaned, engine=self.search_engine, total=0, items=())

        kind_clause = ""
        kind_params: list[Any] = []
        if kinds:
            placeholders = ",".join("?" for _ in kinds)
            kind_clause = f" AND entity_kind IN ({placeholders})"
            kind_params = list(kinds)

        with self._connect() as conn:
            if self._use_fts5:
                fts_expr = " ".join(f'"{tok}"*' for tok in tokens)
                rows = conn.execute(
                    f"""
                    SELECT entity_kind, entity_id, owner_label, linked_relative_path,
                           unit_id, building_id, title, snippet, bm25(search_index) AS score
                    FROM search_index
                    WHERE search_index MATCH ?{kind_clause}
                    ORDER BY score ASC, entity_kind ASC, entity_id ASC
                    LIMIT ?
                    """,
                    [fts_expr, *kind_params, safe_limit],
                ).fetchall()
            else:
                like_clauses = " AND ".join("body_normalized LIKE ?" for _ in tokens)
                like_params = [f"%{tok}%" for tok in tokens]
                rows = conn.execute(
                    f"""
                    SELECT entity_kind, entity_id, owner_label, linked_relative_path,
                           unit_id, building_id, title, snippet, 0.0 AS score
                    FROM search_index_plain
                    WHERE {like_clauses}{kind_clause}
                    ORDER BY entity_kind ASC, title COLLATE NOCASE ASC, entity_id ASC
                    LIMIT ?
                    """,
                    [*like_params, *kind_params, safe_limit],
                ).fetchall()

        items = tuple(
            SearchResultItem(
                kind=str(r["entity_kind"]),  # type: ignore[arg-type]
                entity_id=str(r["entity_id"]),
                title=str(r["title"]),
                snippet=str(r["snippet"]),
                owner_label=r["owner_label"],
                linked_relative_path=r["linked_relative_path"],
                unit_id=r["unit_id"],
                building_id=r["building_id"],
                rank=float(r["score"] or 0.0),
            )
            for r in rows
        )
        return SearchResponse(query=cleaned, engine=self.search_engine, total=len(items), items=items)

    def stats(self) -> CatalogStats:
        with self._connect() as conn:
            b_cnt = int(conn.execute("SELECT COUNT(*) FROM buildings").fetchone()[0])
            u_cnt = int(conn.execute("SELECT COUNT(*) FROM units").fetchone()[0])
            inv_cnt = int(conn.execute("SELECT COUNT(*) FROM inventory_files").fetchone()[0])
            lnk_cnt = int(conn.execute("SELECT COUNT(*) FROM inventory_links").fetchone()[0])
            doc_cnt = int(conn.execute("SELECT COUNT(*) FROM unit_documents").fetchone()[0])
            ph_cnt = int(conn.execute("SELECT COUNT(*) FROM dossier_photos_index").fetchone()[0])
            ctx_cnt = int(conn.execute("SELECT COUNT(*) FROM site_contexts").fetchone()[0])
            ev_cnt = int(conn.execute("SELECT COUNT(*) FROM change_events_index").fetchone()[0])
            meta_row = conn.execute(
                "SELECT value FROM catalog_meta WHERE key = 'last_reindexed_at_utc'"
            ).fetchone()
        return CatalogStats(
            db_relative_path=CATALOG_DB_REL_PATH,
            search_engine=self.search_engine,
            building_count=b_cnt,
            unit_count=u_cnt,
            inventory_file_count=inv_cnt,
            linked_inventory_file_count=lnk_cnt,
            document_count=doc_cnt,
            photo_count=ph_cnt,
            site_context_count=ctx_cnt,
            change_event_count=ev_cnt,
            last_reindexed_at_utc=str(meta_row["value"]) if meta_row else None,
        )

    # ------------------------------------------------------------------
    # Portable JSON backup / restore
    # ------------------------------------------------------------------

    def export_backup(self) -> CatalogBackupPayload:
        """Read a consistent snapshot of all user-owned catalog tables in a single transaction."""
        with self._connect() as conn:
            buildings = tuple(
                self._row_to_building(conn, r)
                for r in conn.execute("SELECT * FROM buildings ORDER BY name COLLATE NOCASE, building_id").fetchall()
            )
            units = tuple(
                self._row_to_unit(conn, r)
                for r in conn.execute(
                    "SELECT * FROM units ORDER BY building_id, unit_number, label COLLATE NOCASE, unit_id"
                ).fetchall()
            )
            links = tuple(
                CatalogInventoryLink(relative_path=str(r["relative_path"]), unit_id=str(r["unit_id"]))
                for r in conn.execute("SELECT relative_path, unit_id FROM inventory_links ORDER BY relative_path").fetchall()
            )
            docs = tuple(
                self._row_to_document(r)
                for r in conn.execute("SELECT * FROM unit_documents ORDER BY created_at_utc DESC, document_id").fetchall()
            )
            contexts = tuple(
                self._row_to_site_context(r)
                for r in conn.execute("SELECT * FROM site_contexts ORDER BY fetched_at_utc DESC, context_id").fetchall()
            )
        return CatalogBackupPayload(
            exported_at_utc=_utc_now_iso(),
            buildings=buildings,
            units=units,
            inventory_links=links,
            documents=docs,
            site_contexts=contexts,
        )

    def import_backup(self, payload: CatalogBackupPayload, *, overwrite_existing: bool = False) -> CatalogStats:
        """Transactionally restore buildings, units, links, documents, and site contexts from JSON."""
        table = "search_index" if self._use_fts5 else "search_index_plain"
        with self._connect() as conn:
            if overwrite_existing:
                conn.execute("DELETE FROM inventory_links")
                conn.execute("DELETE FROM unit_documents")
                conn.execute("DELETE FROM site_contexts")
                conn.execute("DELETE FROM units")
                conn.execute("DELETE FROM buildings")
                conn.execute(f"DELETE FROM {table} WHERE entity_kind IN ('building', 'unit', 'document', 'site_context')")

            try:
                for b in payload.buildings:
                    conn.execute(
                        """
                        INSERT INTO buildings (
                            building_id, name, address, city, postal_code, year_built,
                            floors_count, parcel_teryt_id, north_angle_deg, notes,
                            created_at_utc, updated_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            b.building_id,
                            b.name,
                            b.address,
                            b.city,
                            b.postal_code,
                            b.year_built,
                            b.floors_count,
                            b.parcel_teryt_id,
                            b.north_angle_deg,
                            b.notes,
                            b.created_at_utc,
                            b.updated_at_utc,
                        ),
                    )
                for u in payload.units:
                    conn.execute(
                        """
                        INSERT INTO units (
                            unit_id, building_id, label, unit_number, floor_label,
                            project_id, tags_json, notes, created_at_utc, updated_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            u.unit_id,
                            u.building_id,
                            u.label,
                            u.unit_number,
                            u.floor_label,
                            u.project_id,
                            json.dumps(list(u.tags), ensure_ascii=False),
                            u.notes,
                            u.created_at_utc,
                            u.updated_at_utc,
                        ),
                    )
                _reserved_dirs = {
                    "history",
                    "snapshots",
                    "dossiers",
                    "transcripts",
                    "catalog",
                    "documents",
                    "context",
                    ".locks",
                }
                for lnk in payload.inventory_links:
                    if lnk.relative_path.split("/", 1)[0].lower() in _reserved_dirs:
                        raise PropertySecurityError(
                            "RESERVED_DIRECTORY",
                            f"Kopia katalogu zawiera powiązanie do zastrzeżonego katalogu '{lnk.relative_path}'.",
                        )
                    conn.execute(
                        "INSERT INTO inventory_links (relative_path, unit_id, linked_at_utc) VALUES (?, ?, ?)",
                        (lnk.relative_path, lnk.unit_id, _utc_now_iso()),
                    )
                for d in payload.documents:
                    d_parts = d.relative_path.split("/")
                    # Accept legacy 3-part `documents/<owner_id>/<file>` from 008A unit tests or canonical 4-part
                    valid_doc_prefix = (
                        (len(d_parts) == 4 and d_parts[0] == "documents" and d_parts[1] == d.owner_kind and d_parts[2] == d.owner_id)
                        or (len(d_parts) == 3 and d_parts[0] == "documents" and d_parts[1] == d.owner_id)
                    )
                    if not valid_doc_prefix or any(p in ("", ".", "..") for p in d_parts):
                        raise PropertySecurityError(
                            "INVALID_DOCUMENT_PATH",
                            f"Nieprawidłowa ścieżka dokumentu w kopii katalogu: '{d.relative_path}'.",
                        )
                    self._require_owner_exists(conn, d.owner_kind, d.owner_id)
                    conn.execute(
                        """
                        INSERT INTO unit_documents (
                            document_id, owner_kind, owner_id, title, category,
                            relative_path, filename, content_type, size_bytes,
                            sha256, notes, created_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            d.document_id,
                            d.owner_kind,
                            d.owner_id,
                            d.title,
                            d.category,
                            d.relative_path,
                            d.filename,
                            d.content_type,
                            d.size_bytes,
                            d.sha256,
                            d.notes,
                            d.created_at_utc,
                        ),
                    )
                for c in payload.site_contexts:
                    if c.local_asset_path is not None:
                        c_parts = c.local_asset_path.split("/")
                        if (
                            len(c_parts) != 3
                            or c_parts[0] != "context"
                            or c_parts[1] != c.context_id
                            or any(p in ("", ".", "..") for p in c_parts)
                        ):
                            raise PropertySecurityError(
                                "INVALID_CONTEXT_PATH",
                                f"Nieprawidłowa ścieżka zasobu kontekstu w kopii katalogu: '{c.local_asset_path}'.",
                            )
                    self._require_owner_exists(conn, c.owner_kind, c.owner_id)
                    conn.execute(
                        """
                        INSERT INTO site_contexts (
                            context_id, owner_kind, owner_id, source_kind, verification_status,
                            parcel_teryt_id, crs, north_angle_deg, bbox_epsg2180_json, bbox_wgs84_json,
                            centroid_lat, centroid_lon, geometry_geojson_json, local_asset_path,
                            sha256, attribution_pl, disclaimer_pl, fetched_at_utc, notes
                        ) VALUES (?, ?, ?, ?, 'unverified', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            c.context_id,
                            c.owner_kind,
                            c.owner_id,
                            c.source_kind,
                            c.parcel_teryt_id,
                            c.crs,
                            c.north_angle_deg,
                            json.dumps(list(c.bbox_epsg2180)) if c.bbox_epsg2180 is not None else None,
                            json.dumps(list(c.bbox_wgs84)) if c.bbox_wgs84 is not None else None,
                            c.centroid_lat,
                            c.centroid_lon,
                            c.geometry_geojson_json,
                            c.local_asset_path,
                            c.sha256,
                            c.attribution_pl,
                            GEOPORTAL_DISCLAIMER_PL,
                            c.fetched_at_utc,
                            c.notes,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise PropertyConflictError(
                    "BACKUP_IMPORT_CONFLICT",
                    f"Nie można zaimportować kopii katalogu (duplikat lub brak powiązania): {exc}",
                ) from exc

            self._rebuild_all_search_index(conn)

        return self.stats()
