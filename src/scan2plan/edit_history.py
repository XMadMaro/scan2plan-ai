"""In-memory revisioned edit session with bounded Undo/Redo snapshots and preview binding (v0.4 – TASK 004A).

Guarantees:
- Immutable Apartment snapshots (zero duplicated uncompressed underlay image buffers).
- Strictly monotonic revision numbers across apply, undo, and redo so stale previews
  can never become valid again after history navigation.
- Exact `is_dirty` tracking relative to the last saved state fingerprint (returning to
  the saved state via undo/redo restores `is_dirty == False`).
- Failed operations never mutate the active model, revision, or Undo/Redo stacks.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from scan2plan.edit_operations import (
    EditApplyResult,
    EditBlockedError,
    EditImpactPreview,
    EditOperation,
    NonBlankStr,
    RevisionInt,
    StaleRevisionError,
)
from scan2plan.editor import apply_operation, preview_operation
from scan2plan.models import Apartment
from scan2plan.scene import SceneDTO, build_scene

DEFAULT_MAX_HISTORY: int = 50
MAX_CACHED_PREVIEWS: int = 64


def _apartment_fingerprint(apartment: Apartment) -> str:
    return hashlib.sha256(apartment.model_dump_json().encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class HistoryEntry(BaseModel):
    """Lightweight immutable history log entry (contains no heavy raster payloads)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    entry_id: NonBlankStr
    revision: RevisionInt
    operation_type: NonBlankStr
    summary_pl: NonBlankStr
    timestamp_utc: NonBlankStr
    affected_element_ids: tuple[str, ...] = ()


class SessionStateSummary(BaseModel):
    """Compact summary of the current EditSession revision and history state."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    current_revision: RevisionInt
    can_undo: bool
    can_redo: bool
    undo_count: int
    redo_count: int
    is_dirty: bool
    max_history: int


class HistoryTransitionResult(BaseModel):
    """Result of executing an Undo or Redo transition in EditSession."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    apartment: Apartment
    previous_revision: RevisionInt
    new_revision: RevisionInt
    action: Literal["undo", "redo"]
    entry: HistoryEntry
    is_dirty: bool
    scene: SceneDTO


@dataclass(frozen=True, slots=True)
class _SnapshotFrame:
    before_apartment: Apartment
    after_apartment: Apartment
    entry: HistoryEntry


@dataclass(frozen=True, slots=True)
class _CachedPreview:
    preview_id: str
    base_revision: int
    operation: EditOperation
    normalized_payload: str


def _normalize_op_for_binding(operation: EditOperation) -> str:
    """Serialize operation deterministically excluding expected_revision for preview/apply matching."""
    data = operation.model_dump(mode="json")
    data.pop("expected_revision", None)
    import json

    return json.dumps(data, sort_keys=True, separators=(",", ":"))


class EditSession:
    """Stateful, framework-independent editing session backed by immutable Apartment snapshots."""

    def __init__(
        self,
        apartment: Apartment,
        *,
        max_history: int = DEFAULT_MAX_HISTORY,
        initial_revision: int = 0,
        mark_saved: bool = True,
        underlay_base_dir: Path | None = None,
        allowed_root: Path | None = None,
    ) -> None:
        if isinstance(max_history, bool) or max_history < 1:
            raise ValueError(f"max_history musi być liczbą całkowitą >= 1 (podano {max_history}).")
        if isinstance(initial_revision, bool) or initial_revision < 0:
            raise ValueError(
                f"initial_revision musi być nieujemną liczbą całkowitą (podano {initial_revision})."
            )
        self._apartment: Apartment = apartment
        self._revision: int = initial_revision
        self._max_history: int = max_history
        self._underlay_base_dir: Path | None = underlay_base_dir
        self._allowed_root: Path | None = allowed_root
        self._saved_fingerprint: str | None = (
            _apartment_fingerprint(apartment) if mark_saved else None
        )
        self._undo_stack: list[_SnapshotFrame] = []
        self._redo_stack: list[_SnapshotFrame] = []
        self._preview_cache: dict[str, _CachedPreview] = {}

    @property
    def apartment(self) -> Apartment:
        return self._apartment

    @property
    def current_revision(self) -> int:
        return self._revision

    @property
    def max_history(self) -> int:
        return self._max_history

    @property
    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    @property
    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    @property
    def is_dirty(self) -> bool:
        if self._saved_fingerprint is None:
            return True
        return _apartment_fingerprint(self._apartment) != self._saved_fingerprint

    @property
    def history(self) -> tuple[HistoryEntry, ...]:
        return tuple(frame.entry for frame in self._undo_stack)

    @property
    def redo_history(self) -> tuple[HistoryEntry, ...]:
        return tuple(frame.entry for frame in reversed(self._redo_stack))

    def summary(self) -> SessionStateSummary:
        return SessionStateSummary(
            current_revision=self._revision,
            can_undo=self.can_undo,
            can_redo=self.can_redo,
            undo_count=len(self._undo_stack),
            redo_count=len(self._redo_stack),
            is_dirty=self.is_dirty,
            max_history=self._max_history,
        )

    def mark_saved(self) -> None:
        """Record the current model state as the saved baseline (`is_dirty` becomes False)."""
        self._saved_fingerprint = _apartment_fingerprint(self._apartment)

    def get_scene(
        self,
        *,
        allow_invalid: bool = True,
        underlay_base_dir: Path | None = None,
        allowed_root: Path | None = None,
    ) -> SceneDTO:
        """Build the current deterministic SceneDTO for the active revision."""
        eff_base_dir = underlay_base_dir if underlay_base_dir is not None else self._underlay_base_dir
        eff_allowed_root = allowed_root if allowed_root is not None else self._allowed_root
        return build_scene(
            self._apartment,
            revision=self._revision,
            allow_invalid=allow_invalid,
            underlay_base_dir=eff_base_dir,
            allowed_root=eff_allowed_root,
        )

    def _cache_preview(self, operation: EditOperation, impact: EditImpactPreview) -> None:
        if len(self._preview_cache) >= MAX_CACHED_PREVIEWS:
            oldest_key = next(iter(self._preview_cache))
            del self._preview_cache[oldest_key]
        self._preview_cache[impact.preview_id] = _CachedPreview(
            preview_id=impact.preview_id,
            base_revision=self._revision,
            operation=operation,
            normalized_payload=_normalize_op_for_binding(operation),
        )

    def register_preview(
        self,
        operation: EditOperation,
        impact: EditImpactPreview,
    ) -> EditImpactPreview:
        """Register an already-computed preview if it matches the current revision and operation."""
        if impact.stale_revision or impact.base_revision != self._revision:
            raise StaleRevisionError(
                f"Podgląd '{impact.preview_id}' jest nieaktualny dla bieżącej rewizji {self._revision} "
                f"(bazowa rewizja podglądu: {impact.base_revision})."
            )
        if impact.operation_type != operation.operation:
            raise EditBlockedError(
                f"Typ operacji w podglądzie ('{impact.operation_type}') nie odpowiada "
                f"operacji ('{operation.operation}')."
            )
        self._cache_preview(operation, impact)
        return impact

    def preview(
        self,
        operation: EditOperation,
        *,
        include_proposed_scene: bool = True,
    ) -> EditImpactPreview:
        """Preview an operation against the current revision without mutating session state."""
        impact = preview_operation(
            self._apartment,
            operation,
            base_revision=self._revision,
            include_proposed_scene=include_proposed_scene,
            underlay_base_dir=self._underlay_base_dir,
            allowed_root=self._allowed_root,
        )
        if not impact.stale_revision:
            self._cache_preview(operation, impact)
        return impact

    def apply(
        self,
        operation: EditOperation,
        *,
        preview_id: str | None = None,
    ) -> EditApplyResult:
        """Apply a validated operation to the session, enforcing revision and preview binding."""
        if preview_id is not None:
            cached = self._preview_cache.get(preview_id)
            if cached is None or cached.base_revision != self._revision:
                raise StaleRevisionError(
                    f"Podgląd '{preview_id}' jest nieaktualny lub nie istnieje dla rewizji "
                    f"{self._revision}. Wymagane ponowne przeliczenie podglądu."
                )
            if _normalize_op_for_binding(operation) != cached.normalized_payload:
                raise EditBlockedError(
                    f"Przekazana operacja nie odpowiada zatwierdzanemu podglądowi '{preview_id}'."
                )

        if operation.expected_revision is not None and operation.expected_revision != self._revision:
            raise StaleRevisionError(
                f"Nieaktualna rewizja modelu: operacja oczekuje rewizji {operation.expected_revision}, "
                f"a bieżąca rewizja to {self._revision}."
            )

        # Always re-compute & re-validate directly on backend (never trust client-computed state)
        result = apply_operation(
            self._apartment,
            operation,
            base_revision=self._revision,
            expected_revision=self._revision,
            underlay_base_dir=self._underlay_base_dir,
            allowed_root=self._allowed_root,
        )

        entry = HistoryEntry(
            entry_id=f"hist_{uuid.uuid4().hex[:12]}",
            revision=result.new_revision,
            operation_type=operation.operation,
            summary_pl=result.preview.operation_summary_pl,
            timestamp_utc=_utc_now_iso(),
            affected_element_ids=result.preview.changed_element_ids,
        )
        frame = _SnapshotFrame(
            before_apartment=self._apartment,
            after_apartment=result.apartment,
            entry=entry,
        )
        self._undo_stack.append(frame)
        if len(self._undo_stack) > self._max_history:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._preview_cache.clear()
        self._apartment = result.apartment
        self._revision = result.new_revision
        return result

    def apply_preview(self, preview_id: str) -> EditApplyResult:
        """Commit a previously computed preview by its ID if still bound to the current revision."""
        cached = self._preview_cache.get(preview_id)
        if cached is None or cached.base_revision != self._revision:
            raise StaleRevisionError(
                f"Podgląd '{preview_id}' jest nieaktualny dla bieżącej rewizji {self._revision}. "
                f"Wymagane ponowne przeliczenie podglądu."
            )
        op_bound = cached.operation.model_copy(update={"expected_revision": self._revision})
        return self.apply(op_bound, preview_id=preview_id)

    def undo(self) -> HistoryTransitionResult:
        """Revert the latest applied operation, monotonically advancing revision and clearing previews."""
        if not self._undo_stack:
            raise EditBlockedError("Brak operacji w historii do cofnięcia (Undo).")
        frame = self._undo_stack.pop()
        self._redo_stack.append(frame)
        prev_rev = self._revision
        self._revision += 1
        self._preview_cache.clear()
        self._apartment = frame.before_apartment
        scene = build_scene(
            self._apartment,
            revision=self._revision,
            allow_invalid=True,
            underlay_base_dir=self._underlay_base_dir,
            allowed_root=self._allowed_root,
        )
        return HistoryTransitionResult(
            apartment=self._apartment,
            previous_revision=prev_rev,
            new_revision=self._revision,
            action="undo",
            entry=frame.entry,
            is_dirty=self.is_dirty,
            scene=scene,
        )

    def redo(self) -> HistoryTransitionResult:
        """Re-apply the most recently undone operation, monotonically advancing revision."""
        if not self._redo_stack:
            raise EditBlockedError("Brak cofniętych operacji do ponowienia (Redo).")
        frame = self._redo_stack.pop()
        self._undo_stack.append(frame)
        if len(self._undo_stack) > self._max_history:
            self._undo_stack.pop(0)
        prev_rev = self._revision
        self._revision += 1
        self._preview_cache.clear()
        self._apartment = frame.after_apartment
        scene = build_scene(
            self._apartment,
            revision=self._revision,
            allow_invalid=True,
            underlay_base_dir=self._underlay_base_dir,
            allowed_root=self._allowed_root,
        )
        return HistoryTransitionResult(
            apartment=self._apartment,
            previous_revision=prev_rev,
            new_revision=self._revision,
            action="redo",
            entry=frame.entry,
            is_dirty=self.is_dirty,
            scene=scene,
        )
