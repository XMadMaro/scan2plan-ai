"""Pydantic v2 contracts for local SQLite property management & site context (v0.8 – TASK 008A).

Design guarantees:
- Pure typed DTOs (zero Shapely, zero sqlite3 types).
- ``Apartment`` JSON (1.0–1.2), ``dossiers/``, ``history/``, and ``snapshots/`` remain canonical;
  SQLite manages buildings, units, document metadata, site contexts, and derived search indexes.
- Missing values (``year_built``, ``floors_count``, ``north_angle_deg``, ``geometric_floor_area_m2``)
  stay ``None`` (never coerced to ``0``).
- ``SiteContextRecord.verification_status`` is locked to ``"unverified"`` and ``disclaimer_pl``
  to ``GEOPORTAL_DISCLAIMER_PL`` so Geoportal/ULDK/BDOT10k data can never be misrepresented.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from scan2plan.documentation import DocumentationError, _validate_safe_relative_path
from scan2plan.models import ApartmentState, NonBlankStr
from scan2plan.scene import _reject_bool

CATALOG_SCHEMA_VERSION: str = "1.0"
MAX_SHORT_CHARS: int = 240
MAX_NOTE_CHARS: int = 4_000
MAX_TAGS_COUNT: int = 32
MAX_TAG_CHARS: int = 64
MAX_SEARCH_QUERY_CHARS: int = 200
MAX_GEOJSON_BYTES: int = 2 * 1024 * 1024  # 2 MB UTF-8 safety guard
MAX_BACKUP_ITEMS: int = 10_000

GEOPORTAL_DISCLAIMER_PL: str = (
    "Dane poglądowe GUGiK / Geoportal – nie zastępują pomiaru geodezyjnego ani dokumentacji projektowej."
)

_SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_POLISH_EXTRA_FOLD = str.maketrans({"ł": "l", "Ł": "l"})

DocumentCategory = Literal[
    "protocol",
    "permit",
    "project",
    "contract",
    "photo_archive",
    "note",
    "other",
]
OwnerKind = Literal["building", "unit"]
SiteContextSourceKind = Literal["uldk", "bdot10k", "orthophoto", "local_import"]
SearchResultKind = Literal[
    "building",
    "unit",
    "inventory_file",
    "photo",
    "document",
    "history",
    "site_context",
]


class PropertyCatalogError(ValueError):
    """Base error for property catalog and SQLite operations."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class PropertyNotFoundError(PropertyCatalogError):
    """Raised when a requested building, unit, document, or site context does not exist."""


class PropertyConflictError(PropertyCatalogError):
    """Raised on duplicate IDs, owner mismatch, or restricted delete with dependent records."""


class PropertySecurityError(PropertyCatalogError):
    """Raised on symlink escape, traversal, or forbidden file path in catalog storage."""


def _require_no_control_chars(value: str, *, allow_newline: bool = False) -> str:
    for ch in value:
        code = ord(ch)
        if allow_newline and ch == "\n":
            continue
        if code < 0x20 or code == 0x7F:
            raise ValueError(f"Tekst zawiera niedozwolony znak sterujący (kod {code:#x}).")
    return value


def _validate_single_line(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Wartość tekstowa nie może być pusta ani składać się wyłącznie z białych znaków.")
    return _require_no_control_chars(cleaned, allow_newline=False)


def _validate_filename(value: str) -> str:
    cleaned = _validate_single_line(value)
    if "/" in cleaned or "\\" in cleaned or cleaned in (".", ".."):
        raise ValueError("Nazwa pliku nie może zawierać separatorów katalogów ani '..'.")
    return cleaned


def _validate_opt_single_line(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return _require_no_control_chars(cleaned, allow_newline=False)


def _normalize_opt_caption(value: object) -> object:
    if value is None or not isinstance(value, str):
        return value
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch for ch in normalized if ch in ("\n", "\t") or (ord(ch) >= 0x20 and ord(ch) != 0x7F)
    ).strip()
    return cleaned or None


def _validate_opt_multiline(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return _require_no_control_chars(cleaned, allow_newline=True)


def _validate_safe_id(value: str) -> str:
    if not _SAFE_ID_RE.fullmatch(value):
        raise ValueError(
            f"Nieprawidłowy identyfikator '{value}'. "
            "Dozwolone znaki: A-Z, a-z, 0-9, '_', '-' (1–80 znaków)."
        )
    return value


def _validate_tags(tags: tuple[str, ...]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        item = _validate_single_line(raw)
        if len(item) > MAX_TAG_CHARS:
            raise ValueError(f"Tag przekracza limit {MAX_TAG_CHARS} znaków.")
        key = normalize_search_text(item)
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    return tuple(cleaned)


def _validate_rel_path(value: str) -> str:
    _require_no_control_chars(value, allow_newline=False)
    try:
        return _validate_safe_relative_path(value, "relative_path")
    except DocumentationError as exc:
        raise ValueError(str(exc)) from exc


def _validate_bbox_generic(value: object, *, wgs84: bool) -> tuple[float, float, float, float] | None:
    if value is None:
        return None
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        raise ValueError("Zakres bbox wymaga dokładnie 4 liczb (min_x, min_y, max_x, max_y).")
    out: list[float] = []
    for coord in value:
        _reject_bool(coord)
        if not isinstance(coord, (int, float)):
            raise ValueError("Współrzędna bbox musi być skończoną liczbą.")
        try:
            fval = float(coord)
        except OverflowError as exc:
            raise ValueError("Współrzędna bbox przekracza zakres float64.") from exc
        if not math.isfinite(fval):
            raise ValueError("Współrzędna bbox musi być skończoną liczbą.")
        out.append(fval)
    min_x, min_y, max_x, max_y = out
    if min_x > max_x or min_y > max_y:
        raise ValueError("Nieprawidłowy zakres bbox: wymagane min_x <= max_x oraz min_y <= max_y.")
    if wgs84 and not (-180.0 <= min_x <= 180.0 and -180.0 <= max_x <= 180.0 and -90.0 <= min_y <= 90.0 and -90.0 <= max_y <= 90.0):
        raise ValueError("Zakres bbox_wgs84 musi mieścić się w granicach lon [-180, 180], lat [-90, 90].")
    return (min_x, min_y, max_x, max_y)


def _validate_bbox_2180(value: object) -> tuple[float, float, float, float] | None:
    return _validate_bbox_generic(value, wgs84=False)


def _validate_bbox_wgs84(value: object) -> tuple[float, float, float, float] | None:
    return _validate_bbox_generic(value, wgs84=True)


def _validate_geojson_utf8(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_GEOJSON_BYTES or len(value.encode("utf-8")) > MAX_GEOJSON_BYTES:
        raise ValueError(f"Dane GeoJSON przekraczają maksymalny limit rozmiaru ({MAX_GEOJSON_BYTES} B UTF-8).")
    return value


def normalize_search_text(text: str) -> str:
    """Fold Polish diacritics (including ``ł/Ł``) and lowercase for deterministic offline search."""
    folded = text.translate(_POLISH_EXTRA_FOLD)
    decomposed = unicodedata.normalize("NFKD", folded)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.lower().split())


SafeEntityId = Annotated[str, AfterValidator(_validate_safe_id)]
SafeRelPath = Annotated[str, AfterValidator(_validate_rel_path), Field(max_length=512)]
OptSafeRelPath = SafeRelPath | None
SingleLineStr = Annotated[str, AfterValidator(_validate_single_line)]
SafeFilenameStr = Annotated[str, AfterValidator(_validate_filename)]
OptSingleLineStr = Annotated[str | None, AfterValidator(_validate_opt_single_line)]
OptMultilineStr = Annotated[str | None, AfterValidator(_validate_opt_multiline)]
OptCaptionStr = Annotated[str | None, BeforeValidator(_normalize_opt_caption)]
SafeTags = Annotated[tuple[str, ...], AfterValidator(_validate_tags), Field(max_length=MAX_TAGS_COUNT)]
StrictOptInt = Annotated[int | None, BeforeValidator(_reject_bool)]
StrictOptFloat = Annotated[float | None, BeforeValidator(_reject_bool)]
BboxEpsg2180 = Annotated[tuple[float, float, float, float] | None, BeforeValidator(_validate_bbox_2180)]
BboxWgs84 = Annotated[tuple[float, float, float, float] | None, BeforeValidator(_validate_bbox_wgs84)]
GeoJsonUtf8Str = Annotated[str, Field(max_length=MAX_GEOJSON_BYTES), AfterValidator(_validate_geojson_utf8)] | None


class BuildingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    building_id: SafeEntityId | None = None
    name: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    address: OptSingleLineStr = Field(default=None, max_length=MAX_SHORT_CHARS)
    city: OptSingleLineStr = Field(default=None, max_length=MAX_SHORT_CHARS)
    postal_code: OptSingleLineStr = Field(default=None, max_length=32)
    year_built: StrictOptInt = Field(default=None, ge=1000, le=2200)
    floors_count: StrictOptInt = Field(default=None, ge=1, le=200)
    parcel_teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    north_angle_deg: StrictOptFloat = Field(default=None, ge=0.0, lt=360.0)
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class BuildingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    name: SingleLineStr | None = Field(default=None, max_length=MAX_SHORT_CHARS)
    address: OptSingleLineStr = Field(default=None, max_length=MAX_SHORT_CHARS)
    city: OptSingleLineStr = Field(default=None, max_length=MAX_SHORT_CHARS)
    postal_code: OptSingleLineStr = Field(default=None, max_length=32)
    year_built: StrictOptInt = Field(default=None, ge=1000, le=2200)
    floors_count: StrictOptInt = Field(default=None, ge=1, le=200)
    parcel_teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    north_angle_deg: StrictOptFloat = Field(default=None, ge=0.0, lt=360.0)
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class BuildingRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    building_id: SafeEntityId
    name: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    address: OptSingleLineStr = Field(default=None, max_length=MAX_SHORT_CHARS)
    city: OptSingleLineStr = Field(default=None, max_length=MAX_SHORT_CHARS)
    postal_code: OptSingleLineStr = Field(default=None, max_length=32)
    year_built: StrictOptInt = Field(default=None, ge=1000, le=2200)
    floors_count: StrictOptInt = Field(default=None, ge=1, le=200)
    parcel_teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    north_angle_deg: StrictOptFloat = Field(default=None, ge=0.0, lt=360.0)
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)
    unit_count: int = Field(default=0, ge=0)
    document_count: int = Field(default=0, ge=0)
    context_count: int = Field(default=0, ge=0)
    created_at_utc: NonBlankStr
    updated_at_utc: NonBlankStr


class UnitCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    unit_id: SafeEntityId | None = None
    building_id: SafeEntityId
    label: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    unit_number: OptSingleLineStr = Field(default=None, max_length=64)
    floor_label: OptSingleLineStr = Field(default=None, max_length=64)
    project_id: OptSingleLineStr = Field(default=None, max_length=120)
    tags: SafeTags = ()
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class UnitUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    building_id: SafeEntityId | None = None
    label: SingleLineStr | None = Field(default=None, max_length=MAX_SHORT_CHARS)
    unit_number: OptSingleLineStr = Field(default=None, max_length=64)
    floor_label: OptSingleLineStr = Field(default=None, max_length=64)
    project_id: OptSingleLineStr = Field(default=None, max_length=120)
    tags: SafeTags | None = None
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class UnitRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    unit_id: SafeEntityId
    building_id: SafeEntityId
    building_name: str | None = None
    label: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    unit_number: OptSingleLineStr = Field(default=None, max_length=64)
    floor_label: OptSingleLineStr = Field(default=None, max_length=64)
    project_id: OptSingleLineStr = Field(default=None, max_length=120)
    tags: SafeTags = ()
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)
    inventory_file_count: int = Field(default=0, ge=0)
    document_count: int = Field(default=0, ge=0)
    photo_count: int = Field(default=0, ge=0)
    context_count: int = Field(default=0, ge=0)
    created_at_utc: NonBlankStr
    updated_at_utc: NonBlankStr


class InventoryFileIndex(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: SafeRelPath
    unit_id: SafeEntityId | None = None
    project_id: NonBlankStr
    name: NonBlankStr
    state: ApartmentState
    schema_version: NonBlankStr
    room_count: int = Field(ge=0)
    geometric_floor_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    has_underlay: bool
    is_valid: bool
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    modified_at_utc: NonBlankStr
    snapshot_count: int = Field(default=0, ge=0)
    change_log_entry_count: int = Field(default=0, ge=0)
    lineage_parent_path: OptSafeRelPath = None
    latest_event_summary_pl: str | None = None
    photo_count: int = Field(default=0, ge=0)
    room_names: tuple[str, ...] = ()


class PropertyDocumentRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    document_id: SafeEntityId
    owner_kind: OwnerKind
    owner_id: SafeEntityId
    title: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    category: DocumentCategory = "other"
    relative_path: SafeRelPath
    filename: SafeFilenameStr = Field(max_length=255)
    content_type: SingleLineStr = Field(max_length=128)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)
    created_at_utc: NonBlankStr


class PhotoIndexRecord(BaseModel):
    """Derived photo row matching ``documentation.PhotoAttachment`` field limits."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    photo_id: NonBlankStr = Field(max_length=120)
    linked_relative_path: SafeRelPath
    unit_id: SafeEntityId | None = None
    filename: NonBlankStr = Field(max_length=255)
    caption: OptCaptionStr = Field(default=None, max_length=MAX_NOTE_CHARS)
    linked_element_kind: NonBlankStr = Field(max_length=32)
    linked_element_id: str | None = Field(default=None, max_length=200)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SiteContextRecord(BaseModel):
    """Parcel/building external or offline-imported context — strictly ``unverified``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    context_id: SafeEntityId
    owner_kind: OwnerKind
    owner_id: SafeEntityId
    source_kind: SiteContextSourceKind
    verification_status: Literal["unverified"] = "unverified"
    parcel_teryt_id: OptSingleLineStr = Field(default=None, max_length=120)
    crs: OptSingleLineStr = Field(default=None, max_length=64)
    north_angle_deg: StrictOptFloat = Field(default=None, ge=0.0, lt=360.0)
    bbox_epsg2180: BboxEpsg2180 = None
    bbox_wgs84: BboxWgs84 = None
    centroid_lat: StrictOptFloat = Field(default=None, ge=-90.0, le=90.0)
    centroid_lon: StrictOptFloat = Field(default=None, ge=-180.0, le=180.0)
    geometry_geojson_json: GeoJsonUtf8Str = None
    local_asset_path: OptSafeRelPath = None
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    attribution_pl: SingleLineStr = Field(max_length=MAX_SHORT_CHARS)
    disclaimer_pl: Literal[GEOPORTAL_DISCLAIMER_PL] = GEOPORTAL_DISCLAIMER_PL
    fetched_at_utc: NonBlankStr
    notes: OptMultilineStr = Field(default=None, max_length=MAX_NOTE_CHARS)


class SearchResultItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    kind: SearchResultKind
    entity_id: NonBlankStr
    title: NonBlankStr
    snippet: str
    owner_label: str | None = None
    linked_relative_path: str | None = None
    unit_id: str | None = None
    building_id: str | None = None
    rank: float = 0.0


class SearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    query: str
    engine: Literal["fts5", "like"]
    total: int = Field(ge=0)
    items: tuple[SearchResultItem, ...]


class CatalogStats(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: str = CATALOG_SCHEMA_VERSION
    db_relative_path: str = "catalog/scan2plan.sqlite3"
    search_engine: Literal["fts5", "like"]
    building_count: int = Field(ge=0)
    unit_count: int = Field(ge=0)
    inventory_file_count: int = Field(ge=0)
    linked_inventory_file_count: int = Field(ge=0)
    document_count: int = Field(ge=0)
    photo_count: int = Field(ge=0)
    site_context_count: int = Field(ge=0)
    change_event_count: int = Field(ge=0)
    last_reindexed_at_utc: str | None = None


class CatalogInventoryLink(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: SafeRelPath
    unit_id: SafeEntityId


class CatalogBackupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    exported_at_utc: NonBlankStr
    buildings: tuple[BuildingRecord, ...] = Field(default=(), max_length=MAX_BACKUP_ITEMS)
    units: tuple[UnitRecord, ...] = Field(default=(), max_length=MAX_BACKUP_ITEMS)
    inventory_links: tuple[CatalogInventoryLink, ...] = Field(default=(), max_length=MAX_BACKUP_ITEMS)
    documents: tuple[PropertyDocumentRecord, ...] = Field(default=(), max_length=MAX_BACKUP_ITEMS)
    site_contexts: tuple[SiteContextRecord, ...] = Field(default=(), max_length=MAX_BACKUP_ITEMS)
