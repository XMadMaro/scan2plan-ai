"""Documentation dossier contracts, text sanitizers, and deterministic context builder (v0.6 – TASK 006A).

Design guarantees:
- Keeps ``Apartment`` (schema 1.0–1.2) untouched; card metadata and photo links live in a separate
  ``DocumentationDossier`` keyed by a safe slug + hash of the project's relative path (no collisions
  across ``Save As`` copies or v0.7 lifecycle states sharing one ``project_id``).
- Never invents missing dimensions or false signatures/stamps/license numbers.
- ``ERROR`` validation issues strictly block documentation generation via ``ExportBlockedError``.
- ``WARNING`` issues (e.g. missing room height or wall thickness) pass cleanly as ``brak danych``.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scan2plan.dxf_export import DRAFT_NOTICE, ExportBlockedError
from scan2plan.geometry import calculate_apartment_metrics
from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    ApartmentState,
    MeasurementSource,
    NonBlankStr,
    OpeningType,
    StructuralType,
    SwingDirection,
    ValidationReport,
    ValidationSeverity,
    VerificationStatus,
)
from scan2plan.validation import report_with_rejected_errors, validate_apartment

DOSSIER_SCHEMA_VERSION: str = "1.0"
DRAFT_DOCUMENT_NOTICE: str = DRAFT_NOTICE
GEOMETRIC_AREA_NOTE: str = (
    "Powierzchnia geometryczna podłogi [m²] – nie uwzględnia norm redukcji wysokości / "
    "skosów (PN-ISO 9836, PN-70/B-02365)."
)
WALL_STRUCTURAL_DISCLAIMER: str = (
    "Typ konstrukcyjny 'nieznany' nie oznacza ściany działowej – przed robotami "
    "konstrukcyjnymi wymagana jest ocena uprawnionego specjalisty."
)
MISSING_VALUE_LABEL: str = "brak danych"

MAX_DOSSIER_PHOTOS: int = 50
MAX_PHOTO_UPLOAD_BYTES: int = 15 * 1024 * 1024  # 15 MB per uploaded photo
ALLOWED_PHOTO_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
ALLOWED_PHOTO_CONTENT_TYPES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/webp"})
MAX_DOSSIER_TEXT_CHARS: int = 4_000
MAX_DOSSIER_SHORT_CHARS: int = 240

# Illegal XML 1.0 control chars + DEL + surrogates + noncharacters \ufffe/\uffff.
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://|^(?:data|javascript|file):", re.IGNORECASE)
_FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r", "\n")

SOURCE_LABELS_PL: dict[MeasurementSource, str] = {
    MeasurementSource.MANUAL_MEASUREMENT: "Pomiar ręczny",
    MeasurementSource.LASER_MEASUREMENT: "Dalmierz laserowy",
    MeasurementSource.ROOMPLAN: "Apple RoomPlan",
    MeasurementSource.ARKIT: "ARKit",
    MeasurementSource.ARCORE: "ARCore",
    MeasurementSource.IMPORTED_PDF: "Importowany PDF",
    MeasurementSource.IMPORTED_DXF: "Importowany DXF",
    MeasurementSource.ARCHIVED_DOCUMENT: "Dokument archiwalny",
    MeasurementSource.USER_STATEMENT: "Deklaracja użytkownika",
    MeasurementSource.VIDEO_ESTIMATION: "Estymacja z filmu",
    MeasurementSource.AI_ESTIMATION: "Propozycja AI",
    MeasurementSource.CALCULATED: "Wyliczone przez program",
}

STATUS_LABELS_PL: dict[VerificationStatus, str] = {
    VerificationStatus.UNKNOWN: "Nieokreślony",
    VerificationStatus.ESTIMATED: "Szacowany",
    VerificationStatus.UNVERIFIED: "Niezweryfikowany",
    VerificationStatus.MEASURED: "Zmierzony",
    VerificationStatus.CROSS_CHECKED: "Zweryfikowany krzyżowo",
    VerificationStatus.APPROVED: "Zatwierdzony (w aplikacji)",
    VerificationStatus.REJECTED: "Odrzucony",
}

STRUCTURAL_TYPE_LABELS_PL: dict[StructuralType, str] = {
    StructuralType.UNKNOWN: "Nieznany (do weryfikacji)",
    StructuralType.PARTITION: "Działowa",
    StructuralType.LOAD_BEARING: "Nośna (wymaga oceny)",
    StructuralType.OTHER: "Inna",
}

OPENING_TYPE_LABELS_PL: dict[OpeningType, str] = {
    OpeningType.DOOR: "Drzwi",
    OpeningType.WINDOW: "Okno",
    OpeningType.PASSAGE: "Przejście",
}

SWING_LABELS_PL: dict[SwingDirection, str] = {
    SwingDirection.UNKNOWN: "Nieznany",
    SwingDirection.INWARD_LEFT: "Do środka – lewe",
    SwingDirection.INWARD_RIGHT: "Do środka – prawe",
    SwingDirection.OUTWARD_LEFT: "Na zewnątrz – lewe",
    SwingDirection.OUTWARD_RIGHT: "Na zewnątrz – prawe",
    SwingDirection.SLIDING: "Przesuwne",
    SwingDirection.NONE: "Brak skrzydła",
}

STATE_LABELS_PL: dict[ApartmentState, str] = {
    ApartmentState.ARCHIVAL: "Archiwalny",
    ApartmentState.OBSERVED: "Zaobserwowany",
    ApartmentState.PROPOSED: "Projektowany",
    ApartmentState.AS_BUILT: "Powykonawczy",
}

SEVERITY_LABELS_PL: dict[ValidationSeverity, str] = {
    ValidationSeverity.ERROR: "Błąd blokujący",
    ValidationSeverity.WARNING: "Ostrzeżenie",
    ValidationSeverity.INFO: "Informacja",
}

ELEMENT_KIND_LABELS_PL: dict[str, str] = {
    "room": "Pomieszczenie",
    "wall": "Ściana",
    "opening": "Otwór",
    "segment": "Odcinek",
    "general": "Ogólne",
}


class DocsDependencyError(RuntimeError):
    """Raised when an optional `[docs]` dependency (`python-docx` / `openpyxl`) is missing."""


class DocumentationError(ValueError):
    """Raised when dossier metadata or photo records are invalid or inconsistent."""


def sanitize_xml_text(value: str | None) -> str:
    """Remove characters illegal in XML 1.0 (OOXML DOCX/XLSX) without altering valid Unicode."""
    if value is None:
        return ""
    return _XML_ILLEGAL_RE.sub("", value)


def is_formula_injection_risk(value: str) -> bool:
    """Return True if a spreadsheet text value begins with a formula-triggering character."""
    if not value:
        return False
    if value[0] in _FORMULA_TRIGGER_CHARS:
        return True
    stripped = value.lstrip()
    return bool(stripped) and stripped[0] in _FORMULA_TRIGGER_CHARS


def sanitize_excel_text(value: str | None) -> str:
    """Sanitize a text string for safe literal storage in XLSX (XML-safe + formula-injection safe)."""
    cleaned = sanitize_xml_text(value).replace("\r\n", "\n").replace("\r", "\n")
    if is_formula_injection_risk(cleaned):
        return "'" + cleaned
    return cleaned


def missing_text(value: str | None) -> str:
    """Return human-readable Polish placeholder when a descriptive field is missing or blank."""
    if value is None:
        return MISSING_VALUE_LABEL
    cleaned = sanitize_xml_text(value).strip()
    return cleaned if cleaned else MISSING_VALUE_LABEL


def _validate_safe_relative_path(raw_path: str, label: str = "ścieżka") -> str:
    if not raw_path or not raw_path.strip():
        raise DocumentationError(f"Pusta {label}.")
    if "\x00" in raw_path or "\r" in raw_path or "\n" in raw_path:
        raise DocumentationError(f"Niedozwolone znaki sterujące w polu '{label}'.")
    if _URL_SCHEME_RE.match(raw_path.strip()) or _WIN_DRIVE_RE.match(raw_path.strip()):
        raise DocumentationError(f"Pole '{label}' musi być ścieżką względną wewnątrz workspace.")
    normalized = raw_path.strip().replace("\\", "/")
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise DocumentationError(f"Pole '{label}' nie może być ścieżką bezwzględną ani zawierać '..'.")
    import posixpath

    collapsed = posixpath.normpath(normalized)
    if collapsed in ("", ".", "..") or collapsed.startswith("/") or ".." in collapsed.split("/"):
        raise DocumentationError(f"Nieprawidłowa znormalizowana ścieżka '{label}'.")
    return collapsed


def dossier_filename_for_path(linked_relative_path: str) -> str:
    """Build a collision-free dossier filename keyed by normalized relative project path."""
    normalized = _validate_safe_relative_path(linked_relative_path, "linked_relative_path")
    stem_raw = normalized.rsplit(".", 1)[0] if "." in normalized.rsplit("/", 1)[-1] else normalized
    safe_stem = _SAFE_SLUG_RE.sub("_", stem_raw.replace("/", "_")).strip("_-").lower()
    if not safe_stem:
        safe_stem = "projekt"
    safe_stem = safe_stem[:48].rstrip("_-") or "projekt"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"{safe_stem}_{digest}.json"


class DossierMetadata(BaseModel):
    """Optional descriptive card metadata stored separately from geometric `Apartment` truth."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    address: str | None = Field(default=None, max_length=MAX_DOSSIER_SHORT_CHARS)
    city: str | None = Field(default=None, max_length=MAX_DOSSIER_SHORT_CHARS)
    postal_code: str | None = Field(default=None, max_length=32)
    building_year: str | None = Field(default=None, max_length=32)
    floor_label: str | None = Field(default=None, max_length=64)
    apartment_number: str | None = Field(default=None, max_length=64)
    client_name: str | None = Field(default=None, max_length=MAX_DOSSIER_SHORT_CHARS)
    prepared_by: str | None = Field(default=None, max_length=MAX_DOSSIER_SHORT_CHARS)
    inspection_date: str | None = Field(default=None, max_length=32)
    building_notes: str | None = Field(default=None, max_length=MAX_DOSSIER_TEXT_CHARS)
    general_notes: str | None = Field(default=None, max_length=MAX_DOSSIER_TEXT_CHARS)


PhotoElementKind = Literal["room", "wall", "opening", "segment", "general"]


class PhotoAttachment(BaseModel):
    """Metadata record of one local photo attached to a documentation dossier."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    photo_id: NonBlankStr = Field(max_length=120)
    relative_path: NonBlankStr = Field(max_length=512)
    filename: NonBlankStr = Field(max_length=255)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    caption: str | None = Field(default=None, max_length=1_000)
    taken_at: str | None = Field(default=None, max_length=64)
    linked_element_kind: PhotoElementKind = "general"
    linked_element_id: str | None = Field(default=None, max_length=200)
    width_px: int | None = Field(default=None, gt=0)
    height_px: int | None = Field(default=None, gt=0)
    content_type: Literal["image/jpeg", "image/png", "image/webp"] = "image/jpeg"

    @model_validator(mode="after")
    def _validate_link_and_path(self) -> PhotoAttachment:
        _validate_safe_relative_path(self.relative_path, "relative_path")
        if self.linked_element_kind == "general" and self.linked_element_id is not None:
            raise ValueError("Zdjęcie ogólne nie może wskazywać identyfikatora konkretnego elementu.")
        if self.linked_element_kind != "general" and (
            self.linked_element_id is None or not self.linked_element_id.strip()
        ):
            raise ValueError("Zdjęcie przypięte do elementu wymaga pola 'linked_element_id'.")
        return self


class DocumentationDossier(BaseModel):
    """Sidecar dossier storing apartment card metadata and photo attachments for one project file."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    project_id: NonBlankStr = Field(max_length=200)
    linked_relative_path: NonBlankStr = Field(max_length=512)
    metadata: DossierMetadata = Field(default_factory=DossierMetadata)
    photos: tuple[PhotoAttachment, ...] = Field(default=(), max_length=MAX_DOSSIER_PHOTOS)
    updated_at_utc: str | None = None

    @model_validator(mode="after")
    def _check_unique_photo_ids(self) -> DocumentationDossier:
        _validate_safe_relative_path(self.linked_relative_path, "linked_relative_path")
        seen: set[str] = set()
        for photo in self.photos:
            if photo.photo_id in seen:
                raise ValueError(f"Duplikat identyfikatora zdjęcia: '{photo.photo_id}'.")
            seen.add(photo.photo_id)
        return self


class MissingDataItem(BaseModel):
    """One missing or unverified measurement reported transparently in generated documentation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: NonBlankStr
    element_id: NonBlankStr
    field: NonBlankStr
    message_pl: NonBlankStr


class OrphanedPhotoLink(BaseModel):
    """Warning record for a photo whose linked element no longer exists in the current revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    photo_id: NonBlankStr
    linked_element_kind: PhotoElementKind
    linked_element_id: NonBlankStr
    message_pl: NonBlankStr


class DocumentationContext(BaseModel):
    """Immutable deterministic snapshot passed into XLSX, DOCX, photo PDF, and ZIP exporters."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    apartment: Apartment
    metrics: ApartmentMetrics
    validation: ValidationReport
    dossier: DocumentationDossier
    revision: int = Field(ge=0)
    generated_at_utc: NonBlankStr
    draft_notice: str = DRAFT_DOCUMENT_NOTICE
    geometric_area_note: str = GEOMETRIC_AREA_NOTE
    missing_items: tuple[MissingDataItem, ...] = ()
    orphaned_photos: tuple[OrphanedPhotoLink, ...] = ()


def _collect_missing_items(apartment: Apartment) -> tuple[MissingDataItem, ...]:
    items: list[MissingDataItem] = []
    for room in apartment.rooms:
        if room.height_m is None:
            items.append(
                MissingDataItem(
                    category="Pomieszczenie",
                    element_id=room.id,
                    field="height_m",
                    message_pl=f"Brak wysokości pomieszczenia „{room.name}” – kubatura i powierzchnia ścian pozostają nieokreślone.",
                )
            )
    for wall in apartment.walls:
        if wall.thickness_m is None:
            items.append(
                MissingDataItem(
                    category="Ściana",
                    element_id=wall.id,
                    field="thickness_m",
                    message_pl=f"Brak deklarowanej grubości ściany '{wall.id}'.",
                )
            )
        if wall.structural_type is StructuralType.UNKNOWN:
            items.append(
                MissingDataItem(
                    category="Ściana",
                    element_id=wall.id,
                    field="structural_type",
                    message_pl=f"Nieznana funkcja konstrukcyjna ściany '{wall.id}' (nie zakładaj ściany działowej).",
                )
            )
    for opening in apartment.openings:
        if opening.height_m is None:
            items.append(
                MissingDataItem(
                    category="Otwór",
                    element_id=opening.id,
                    field="height_m",
                    message_pl=f"Brak wysokości otworu '{opening.id}' – powierzchnia ścian netto pozostaje nieokreślona.",
                )
            )
    for seg in apartment.boundary_segments:
        if seg.status in (
            VerificationStatus.UNKNOWN,
            VerificationStatus.ESTIMATED,
            VerificationStatus.UNVERIFIED,
            VerificationStatus.REJECTED,
        ):
            items.append(
                MissingDataItem(
                    category="Odcinek",
                    element_id=seg.id,
                    field="status",
                    message_pl=f"Odcinek '{seg.id}' ma status '{STATUS_LABELS_PL[seg.status]}' – wymaga potwierdzenia pomiarowego.",
                )
            )
    return tuple(items)


def _find_orphaned_photos(
    apartment: Apartment,
    dossier: DocumentationDossier,
) -> tuple[OrphanedPhotoLink, ...]:
    valid_ids: dict[str, set[str]] = {
        "room": {r.id for r in apartment.rooms},
        "wall": {w.id for w in apartment.walls},
        "opening": {o.id for o in apartment.openings},
        "segment": {s.id for s in apartment.boundary_segments},
    }
    orphaned: list[OrphanedPhotoLink] = []
    for photo in dossier.photos:
        if photo.linked_element_kind == "general" or photo.linked_element_id is None:
            continue
        if photo.linked_element_id not in valid_ids[photo.linked_element_kind]:
            kind_label = ELEMENT_KIND_LABELS_PL[photo.linked_element_kind].lower()
            orphaned.append(
                OrphanedPhotoLink(
                    photo_id=photo.photo_id,
                    linked_element_kind=photo.linked_element_kind,
                    linked_element_id=photo.linked_element_id,
                    message_pl=(
                        f"Zdjęcie '{photo.photo_id}' odwołuje się do nieistniejącego elementu "
                        f"({kind_label}: '{photo.linked_element_id}') w bieżącej rewizji."
                    ),
                )
            )
    return tuple(orphaned)


def build_documentation_context(
    apartment: Apartment,
    dossier: DocumentationDossier | None = None,
    *,
    linked_relative_path: str | None = None,
    revision: int = 0,
    generated_at_utc: str | None = None,
) -> DocumentationContext:
    """Validate an ``Apartment`` snapshot and assemble a pure ``DocumentationContext``.

    Raises:
        ExportBlockedError: when validation reports any ``ERROR`` issue.
    """
    report = report_with_rejected_errors(validate_apartment(apartment))
    if not report.is_valid:
        raise ExportBlockedError(
            report,
            f"Eksport dokumentacji zablokowany z powodu {report.error_count} błędów walidacji modelu.",
        )

    metrics = calculate_apartment_metrics(apartment)
    if dossier is not None:
        if dossier.project_id != apartment.project_id:
            raise DocumentationError(
                f"Niezgodny identyfikator projektu w dossier ('{dossier.project_id}' != '{apartment.project_id}')."
            )
        if linked_relative_path is not None:
            norm_arg = _validate_safe_relative_path(linked_relative_path, "linked_relative_path")
            norm_dos = _validate_safe_relative_path(dossier.linked_relative_path, "linked_relative_path")
            if norm_arg != norm_dos:
                raise DocumentationError(
                    f"Niezgodna ścieżka projektu w dossier ('{norm_dos}' != '{norm_arg}')."
                )
        effective_dossier = dossier
    else:
        effective_dossier = DocumentationDossier(
            project_id=apartment.project_id,
            linked_relative_path=linked_relative_path or f"{apartment.project_id}.json",
        )
    timestamp = generated_at_utc or datetime.now(tz=timezone.utc).isoformat(timespec="seconds")

    return DocumentationContext(
        apartment=apartment,
        metrics=metrics,
        validation=report,
        dossier=effective_dossier,
        revision=revision,
        generated_at_utc=timestamp,
        missing_items=_collect_missing_items(apartment),
        orphaned_photos=_find_orphaned_photos(apartment, effective_dossier),
    )
