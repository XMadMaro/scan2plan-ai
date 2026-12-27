"""Sidecar persistent change history, lineage, and snapshot contracts (v0.7 – TASK 007A).

Guarantees:
- Keeps ``Apartment`` schema 1.0–1.2 unchanged; lineage, persistent change entries, and snapshot
  metadata live in workspace sidecar files keyed identically to v0.6 ``dossiers/``.
- ``clone_apartment_to_state()`` is pure, supports v1.0–v1.2 (including ``UnderlayReference``
  with frozen ``MappingProxyType`` fields), and strictly preserves ``project_id``,
  ``MeasurementSource``, and ``VerificationStatus`` (including ``APPROVED`` protection).
- Never fabricates missing data, signatures, or license numbers.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from scan2plan.documentation import (
    DocumentationError,
    _validate_safe_relative_path,
    dossier_filename_for_path,
)
from scan2plan.models import Apartment, ApartmentState, NonBlankStr
from scan2plan.scene import _reject_bool

CHANGE_LOG_SCHEMA_VERSION: str = "1.0"
MAX_CHANGE_LOG_ENTRIES: int = 500
MAX_PROJECT_SNAPSHOTS: int = 100
MAX_NOTE_LENGTH: int = 2_000
MAX_LABEL_LENGTH: int = 240
MAX_AUTHOR_LENGTH: int = 240
MAX_EVENT_IDS: int = 200

_SAFE_SNAPSHOT_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_SAFE_ENTRY_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}\Z")

ChangeEventKind = Literal[
    "saved",
    "saved_as",
    "cloned_from",
    "snapshot_created",
    "restored_notice",
]


class ChangeHistoryError(ValueError):
    """Raised when sidecar change-log, lineage, or snapshot metadata is invalid."""


def _require_no_control_chars(value: str, *, allow_newline: bool = False) -> str:
    for ch in value:
        code = ord(ch)
        if allow_newline and ch == "\n":
            continue
        if code < 0x20 or code == 0x7F:
            raise ValueError(f"Tekst zawiera niedozwolony znak sterujący (kod {code:#x}).")
    return value


def _validate_single_line_text(value: str) -> str:
    if not value or not value.strip():
        raise ValueError("Wartość tekstowa nie może być pusta ani składać się wyłącznie z białych znaków.")
    return _require_no_control_chars(value, allow_newline=False)


def _validate_optional_single_line(value: str | None) -> str | None:
    if value is None:
        return None
    return _require_no_control_chars(value, allow_newline=False)


def _validate_optional_multiline(value: str | None) -> str | None:
    if value is None:
        return None
    return _require_no_control_chars(value, allow_newline=True)


def _validate_utc_iso(value: str) -> str:
    _require_no_control_chars(value, allow_newline=False)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Nieprawidłowy znacznik czasu ISO-8601: '{value}'.") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"Znacznik czasu musi zawierać strefę czasową UTC/offset: '{value}'.")
    return value


def _validate_optional_utc_iso(value: str | None) -> str | None:
    if value is None:
        return None
    return _validate_utc_iso(value)


def _validate_entry_id(value: str) -> str:
    if not _SAFE_ENTRY_ID_RE.fullmatch(value):
        raise ValueError(
            f"Nieprawidłowy identyfikator wpisu historii '{value}'. "
            "Dozwolone znaki: A-Z, a-z, 0-9, '_', '.', ':', '-' (1–120 znaków)."
        )
    return value


def _validate_token_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
    for item in values:
        if len(item) > MAX_AUTHOR_LENGTH:
            raise ValueError(
                f"Identyfikator/token wpisu historii przekracza limit {MAX_AUTHOR_LENGTH} znaków."
            )
        _require_no_control_chars(item, allow_newline=False)
    return values


StrictNonNegativeInt = Annotated[int, BeforeValidator(_reject_bool), Field(ge=0)]
SingleLineNonBlankStr = Annotated[str, AfterValidator(_validate_single_line_text)]
OptionalSingleLineStr = Annotated[str | None, AfterValidator(_validate_optional_single_line)]
OptionalMultilineStr = Annotated[str | None, AfterValidator(_validate_optional_multiline)]
UtcIsoStr = Annotated[str, AfterValidator(_validate_utc_iso)]
OptionalUtcIsoStr = Annotated[str | None, AfterValidator(_validate_optional_utc_iso)]
SafeEntryId = Annotated[str, AfterValidator(_validate_entry_id)]
SafeTokenTuple = Annotated[tuple[str, ...], AfterValidator(_validate_token_tuple)]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _validate_rel_path(raw: str, label: str) -> str:
    try:
        _require_no_control_chars(raw, allow_newline=False)
        return _validate_safe_relative_path(raw, label)
    except (DocumentationError, ValueError) as exc:
        raise ChangeHistoryError(str(exc)) from exc


def apartment_sha256(apartment: Apartment) -> str:
    """Compute canonical order-invariant SHA-256 hex digest of an immutable ``Apartment`` model."""
    canonical = json.dumps(
        apartment.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sidecar_filename_for_path(linked_relative_path: str) -> str:
    """Build collision-free sidecar JSON filename (identical keying to v0.6 dossiers)."""
    normalized = _validate_rel_path(linked_relative_path, "linked_relative_path")
    try:
        return dossier_filename_for_path(normalized)
    except DocumentationError as exc:
        raise ChangeHistoryError(str(exc)) from exc


def snapshot_dir_name_for_path(linked_relative_path: str) -> str:
    """Build collision-free snapshot subdirectory name for one workspace project file."""
    filename = sidecar_filename_for_path(linked_relative_path)
    return filename.removesuffix(".json")


class ProjectLineage(BaseModel):
    """Provenance record linking a cloned lifecycle state file back to its parent file."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    parent_relative_path: NonBlankStr = Field(max_length=512)
    parent_state: ApartmentState
    parent_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_revision: StrictNonNegativeInt
    cloned_at_utc: UtcIsoStr
    note: OptionalMultilineStr = Field(default=None, max_length=MAX_NOTE_LENGTH)

    @model_validator(mode="after")
    def _check_parent_path(self) -> ProjectLineage:
        _validate_rel_path(self.parent_relative_path, "parent_relative_path")
        return self


class PersistentChangeEntry(BaseModel):
    """Single immutable audit record stored in a project's sidecar change log."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    entry_id: SafeEntryId
    timestamp_utc: UtcIsoStr
    event_kind: ChangeEventKind
    revision: StrictNonNegativeInt
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    summary_pl: SingleLineNonBlankStr = Field(max_length=1_000)
    operation_types: SafeTokenTuple = Field(default=(), max_length=MAX_EVENT_IDS)
    affected_element_ids: SafeTokenTuple = Field(default=(), max_length=MAX_EVENT_IDS)
    author_label: OptionalSingleLineStr = Field(default=None, max_length=MAX_AUTHOR_LENGTH)


class SnapshotRecord(BaseModel):
    """Metadata of one immutable JSON snapshot stored in ``snapshots/<project_key>/``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    snapshot_id: NonBlankStr = Field(max_length=80)
    label: SingleLineNonBlankStr = Field(max_length=MAX_LABEL_LENGTH)
    note: OptionalMultilineStr = Field(default=None, max_length=MAX_NOTE_LENGTH)
    state: ApartmentState
    revision: StrictNonNegativeInt
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    relative_path: NonBlankStr = Field(max_length=512)
    created_at_utc: UtcIsoStr
    size_bytes: StrictNonNegativeInt

    @model_validator(mode="after")
    def _check_snapshot_fields(self) -> SnapshotRecord:
        if not _SAFE_SNAPSHOT_ID_RE.fullmatch(self.snapshot_id):
            raise ValueError(
                f"Nieprawidłowy identyfikator snapshotu '{self.snapshot_id}'. "
                "Dozwolone znaki: A-Z, a-z, 0-9, '_', '-' (1–80 znaków)."
            )
        _validate_rel_path(self.relative_path, "relative_path")
        return self


class ProjectChangeLog(BaseModel):
    """Sidecar change history, lineage, and snapshot index for one workspace project file."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    project_id: SingleLineNonBlankStr = Field(max_length=200)
    linked_relative_path: NonBlankStr = Field(max_length=512)
    state: ApartmentState
    lineage: ProjectLineage | None = None
    entries: tuple[PersistentChangeEntry, ...] = Field(default=(), max_length=MAX_CHANGE_LOG_ENTRIES)
    snapshots: tuple[SnapshotRecord, ...] = Field(default=(), max_length=MAX_PROJECT_SNAPSHOTS)
    updated_at_utc: OptionalUtcIsoStr = None

    @model_validator(mode="after")
    def _check_integrity(self) -> ProjectChangeLog:
        normalized_linked = _validate_rel_path(self.linked_relative_path, "linked_relative_path")
        expected_snap_prefix = f"snapshots/{snapshot_dir_name_for_path(normalized_linked)}/"

        if self.lineage is not None:
            parent_norm = _validate_rel_path(self.lineage.parent_relative_path, "parent_relative_path")
            if parent_norm == normalized_linked:
                raise ValueError("Rodowód projektu (lineage) nie może wskazywać samego siebie.")

        seen_entries: set[str] = set()
        for entry in self.entries:
            if entry.entry_id in seen_entries:
                raise ValueError(f"Duplikat identyfikatora wpisu historii: '{entry.entry_id}'.")
            seen_entries.add(entry.entry_id)

        seen_snapshots: set[str] = set()
        for snap in self.snapshots:
            if snap.snapshot_id in seen_snapshots:
                raise ValueError(f"Duplikat identyfikatora snapshotu: '{snap.snapshot_id}'.")
            seen_snapshots.add(snap.snapshot_id)
            snap_norm = _validate_rel_path(snap.relative_path, "relative_path")
            if not snap_norm.startswith(expected_snap_prefix):
                raise ValueError(
                    f"Snapshot '{snap.snapshot_id}' musi znajdować się w katalogu '{expected_snap_prefix}'."
                )
        return self


def clone_apartment_to_state(
    apartment: Apartment,
    target_state: ApartmentState,
    *,
    new_name: str | None = None,
) -> Apartment:
    """Return a new validated immutable ``Apartment`` set to ``target_state``.

    Safe across schema versions 1.0–1.2 (including ``UnderlayReference`` models containing
    frozen ``MappingProxyType`` fields that cannot be passed to ``copy.deepcopy``).
    Preserves ``schema_version``, ``project_id``, ``units``, geometry, underlay metadata,
    ``MeasurementSource``, and ``VerificationStatus`` (including ``APPROVED`` locks).
    """
    if not isinstance(target_state, ApartmentState):
        raise ChangeHistoryError(f"Nieprawidłowy stan docelowy: {target_state!r}.")
    payload = apartment.model_dump(mode="json")
    payload["state"] = target_state.value
    if new_name is not None:
        try:
            cleaned = _require_no_control_chars(new_name.strip(), allow_newline=False)
        except ValueError as exc:
            raise ChangeHistoryError(str(exc)) from exc
        if not cleaned:
            raise ChangeHistoryError("Nowa nazwa lokalu nie może być pusta.")
        payload["name"] = cleaned
    return Apartment.model_validate(payload)


def create_empty_change_log(
    apartment: Apartment,
    linked_relative_path: str,
    *,
    lineage: ProjectLineage | None = None,
    updated_at_utc: str | None = None,
) -> ProjectChangeLog:
    """Create a fresh sidecar ``ProjectChangeLog`` bound to one workspace project file."""
    normalized = _validate_rel_path(linked_relative_path, "linked_relative_path")
    return ProjectChangeLog(
        project_id=apartment.project_id,
        linked_relative_path=normalized,
        state=apartment.state,
        lineage=lineage,
        entries=(),
        snapshots=(),
        updated_at_utc=updated_at_utc or _utc_now_iso(),
    )


def append_change_entry(
    log: ProjectChangeLog,
    entry: PersistentChangeEntry,
    *,
    max_entries: int = MAX_CHANGE_LOG_ENTRIES,
) -> ProjectChangeLog:
    """Return a new validated ``ProjectChangeLog`` with ``entry`` appended (FIFO-bounded)."""
    if isinstance(max_entries, bool) or max_entries < 1 or max_entries > MAX_CHANGE_LOG_ENTRIES:
        raise ChangeHistoryError(
            f"max_entries musi mieścić się w przedziale 1–{MAX_CHANGE_LOG_ENTRIES} (podano {max_entries})."
        )
    if any(existing.entry_id == entry.entry_id for existing in log.entries):
        raise ChangeHistoryError(f"Wpis historii '{entry.entry_id}' już istnieje.")
    combined = (*log.entries, entry)
    if len(combined) > max_entries:
        combined = combined[-max_entries:]
    payload = log.model_dump(mode="python")
    payload["entries"] = combined
    payload["updated_at_utc"] = entry.timestamp_utc
    return ProjectChangeLog.model_validate(payload)


def append_snapshot_record(
    log: ProjectChangeLog,
    record: SnapshotRecord,
    *,
    max_snapshots: int = MAX_PROJECT_SNAPSHOTS,
) -> ProjectChangeLog:
    """Return a new validated ``ProjectChangeLog`` with ``record`` appended.

    Raises ``ChangeHistoryError`` when the snapshot limit is reached instead of silently
    orphaning snapshot files on disk.
    """
    if isinstance(max_snapshots, bool) or max_snapshots < 1 or max_snapshots > MAX_PROJECT_SNAPSHOTS:
        raise ChangeHistoryError(
            f"max_snapshots musi mieścić się w przedziale 1–{MAX_PROJECT_SNAPSHOTS} (podano {max_snapshots})."
        )
    if any(existing.snapshot_id == record.snapshot_id for existing in log.snapshots):
        raise ChangeHistoryError(f"Snapshot '{record.snapshot_id}' już istnieje.")
    if len(log.snapshots) >= max_snapshots:
        raise ChangeHistoryError(
            f"Osiągnięto limit {max_snapshots} snapshotów dla pliku '{log.linked_relative_path}'."
        )
    payload = log.model_dump(mode="python")
    payload["snapshots"] = (*log.snapshots, record)
    payload["updated_at_utc"] = record.created_at_utc
    return ProjectChangeLog.model_validate(payload)
