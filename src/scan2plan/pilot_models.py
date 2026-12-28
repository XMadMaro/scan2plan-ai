"""Pydantic v2 contracts for Business Pilot tracking and evaluation (v1.0 – TASK 010A).

Design guarantees:
- Keeps ``Apartment`` (schema 1.0–1.2) untouched; pilot cases live in separate versioned
  sidecar files ``workspace/pilots/<case_id>.json``.
- Pure time and accuracy metrics: zero PLN hourly rates, zero fabricated savings baselines.
  When ``baseline_minutes`` is absent, time savings stay strictly ``None`` (``brak danych``).
- Tolerance thresholds (default ±20 mm, ±1.0% area) are explicitly ``informational_only = True``
  pilot targets, never legal or building-code compliance claims.
- All numeric fields reject ``bool``, ``NaN``, and ``Inf``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from scan2plan.diff_engine import MatchMethod
from scan2plan.dxf_export import DRAFT_NOTICE
from scan2plan.models import MeasurementSource, NonBlankStr
from scan2plan.scene import _reject_bool

PILOT_SCHEMA_VERSION: str = "1.0"
PILOT_DRAFT_NOTICE_PL: str = DRAFT_NOTICE
PILOT_DISCLAIMER_PL: str = (
    "RAPORT PILOTAŻOWY – NIE ZASTĘPUJE FORMALNEGO ODBIORU BUDOWLANEGO ANI PROJEKTU. "
    "Progi tolerancji i wskaźnik gotowości mają charakter wyłącznie informacyjny."
)
PILOT_NO_BASELINE_NOTE_PL: str = (
    "Oszczędności czasu są liczone wyłącznie dla wpisów z jawnie podanym czasem bazowym "
    "(baseline_minutes). Brak wartości bazowej pozostaje nieokreślony (brak danych)."
)

MAX_PILOT_TITLE_CHARS: int = 160
MAX_PILOT_NOTES_CHARS: int = 2_000
MAX_PILOT_OBJECT_CHARS: int = 240
MAX_PILOT_SOURCE_CHARS: int = 240
MAX_PILOT_AREA_CHARS: int = 120
MAX_PILOT_FEEDBACK_CHARS: int = 2_000
MAX_PILOT_ITEMS: int = 200
MAX_PILOT_PATH_CHARS: int = 500

SAFE_PILOT_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")

StrictFloat = Annotated[float, BeforeValidator(_reject_bool)]
StrictOptFloat = Annotated[float | None, BeforeValidator(_reject_bool)]
StrictPositiveFloat = Annotated[float, BeforeValidator(_reject_bool), Field(gt=0.0)]
StrictNonNegativeInt = Annotated[int, BeforeValidator(_reject_bool), Field(ge=0)]

PilotStatus = Literal["draft", "in_progress", "completed", "archived"]
ParticipantRole = Literal["operator", "architect", "inspector", "owner", "other"]
EquipmentKind = Literal[
    "laser_rangefinder",
    "tape_measure",
    "android_camera",
    "ios_lidar",
    "archival_underlay",
    "voice_recorder",
    "other",
]
CaptureMethod = Literal[
    "triangulation",
    "underlay_vectorization",
    "editor_manual",
    "imported_scan",
    "mixed",
]
TimePhase = Literal[
    "field_measurement",
    "underlay_calibration",
    "vectorization_editing",
    "documentation_photos",
    "takeoff_export",
    "review_qa",
    "other",
]
ChecklistStatus = Literal["pending", "passed", "failed", "not_applicable"]
FeedbackSeverity = Literal["BLOCKER", "HIGH", "MEDIUM", "LOW", "PRAISE"]


def _validate_safe_id(value: str) -> str:
    if not isinstance(value, str) or not SAFE_PILOT_ID_RE.match(value):
        raise ValueError(
            "Identyfikator musi zaczynać się od litery lub cyfry i zawierać wyłącznie [A-Za-z0-9_-] (maks. 80 znaków)."
        )
    return value


SafeId = Annotated[str, BeforeValidator(_validate_safe_id)]


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class PilotError(ValueError):
    """Raised on invalid pilot inputs or blocked evaluation."""


class PilotEvaluationError(PilotError):
    """Raised when apartment accuracy evaluation is blocked by validation errors or REJECTED elements."""


class PilotToleranceConfig(BaseModel):
    """Informational pilot tolerances (not legal norms)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    length_tolerance_mm: StrictPositiveFloat = Field(default=20.0, le=500.0)
    area_tolerance_pct: StrictPositiveFloat = Field(default=1.0, le=50.0)
    informational_only: Literal[True] = True


class PilotChecklistItem(BaseModel):
    """One field/QA verification step executed during a pilot apartment survey."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    item_id: SafeId
    category: NonBlankStr = Field(max_length=80)
    label_pl: NonBlankStr = Field(max_length=320)
    status: ChecklistStatus = "pending"
    note: str | None = Field(default=None, max_length=MAX_PILOT_NOTES_CHARS)
    updated_at_utc: str | None = None


def default_pilot_checklist() -> tuple[PilotChecklistItem, ...]:
    """Return the default 10-step Polish field-pilot checklist (laser + Android friendly)."""
    rows: list[tuple[str, str, str]] = [
        ("field_perimeter", "Pomiar", "Zmierzono wszystkie ściany i przekątne pomieszczeń dalmierzem / taśmą."),
        ("field_heights", "Pomiar", "Zmierzono wysokości pomieszczeń (brakujące pozostawiono jako nieokreślone)."),
        ("field_walls", "Pomiar", "Sprawdzono grubości ścian i oznaczono ściany nieznane jako unknown (bez zgadywania)."),
        ("field_openings", "Pomiar", "Zmierzono szerokości, wysokości i parapety (sill_height_m) otworów."),
        ("android_photos", "Dokumentacja", "Wykonano zdjęcia ogólne i detali na Androidzie oraz dołączono do dokumentacji."),
        ("control_checks", "Jakość", "Wykonano niezależne pomiary kontrolne (przynajmniej 1 odcinek na pomieszczenie)."),
        ("validation_gate", "Jakość", "Walidacja modelu nie zawiera błędów ERROR; elementy zatwierdzone chronione."),
        ("exports_verified", "Eksport", "Wygenerowano i otwarto eksporty DXF / PDF / SVG (oraz opcjonalnie DOCX / XLSX / ZIP)."),
        ("takeoff_checked", "Przedmiar", "Sprawdzono przedmiar ilościowy (zapas 0% / preset) i pozycje 'brak danych'."),
        ("stakeholder_review", "Odbiór", "Przeprowadzono przegląd z architektem / inspektorem i zapisano uwagi."),
    ]
    return tuple(
        PilotChecklistItem(item_id=iid, category=cat, label_pl=label) for iid, cat, label in rows
    )


class ControlCheckSample(BaseModel):
    """Independent control measurement comparing reference vs modeled/measured length (meters)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    sample_id: SafeId
    label: NonBlankStr = Field(max_length=160)
    element_id: str | None = Field(default=None, max_length=120)
    reference_m: StrictPositiveFloat = Field(le=500.0)
    measured_m: StrictPositiveFloat = Field(le=500.0)
    source: MeasurementSource = MeasurementSource.LASER_MEASUREMENT
    note: str | None = Field(default=None, max_length=MAX_PILOT_NOTES_CHARS)


class TimeEntry(BaseModel):
    """Actual effort log for one pilot phase, with optional user-supplied manual baseline."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    entry_id: SafeId
    phase: TimePhase
    actor_role: ParticipantRole = "operator"
    actual_minutes: StrictPositiveFloat = Field(le=10_000.0)
    baseline_minutes: Annotated[float, BeforeValidator(_reject_bool), Field(gt=0.0, le=10_000.0)] | None = None
    baseline_source: str | None = Field(default=None, max_length=MAX_PILOT_SOURCE_CHARS)
    note: str | None = Field(default=None, max_length=MAX_PILOT_NOTES_CHARS)
    recorded_at_utc: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _check_baseline_source(self) -> TimeEntry:
        if self.baseline_source is not None and not self.baseline_source.strip():
            raise ValueError("Pole baseline_source nie może być pustym ciągiem białych znaków.")
        if self.baseline_minutes is not None and not (self.baseline_source and self.baseline_source.strip()):
            raise ValueError(
                "Podanie baseline_minutes wymaga wskazania źródła czasu bazowego (baseline_source)."
            )
        return self


class PilotFeedbackItem(BaseModel):
    """Qualitative finding or defect recorded by operator, architect, or inspector."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    feedback_id: SafeId
    actor_role: ParticipantRole
    severity: FeedbackSeverity
    area: NonBlankStr = Field(max_length=MAX_PILOT_AREA_CHARS)
    message_pl: NonBlankStr = Field(max_length=MAX_PILOT_FEEDBACK_CHARS)
    element_id: str | None = Field(default=None, max_length=120)
    created_at_utc: str = Field(default_factory=utc_now_iso)


class PilotCase(BaseModel):
    """Versioned Business Pilot sidecar record for one real apartment."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    case_id: SafeId
    title: NonBlankStr = Field(max_length=MAX_PILOT_TITLE_CHARS)
    project_relative_path: str | None = Field(default=None, max_length=MAX_PILOT_PATH_CHARS)
    reference_relative_path: str | None = Field(default=None, max_length=MAX_PILOT_PATH_CHARS)
    object_profile: str | None = Field(default=None, max_length=MAX_PILOT_OBJECT_CHARS)
    status: PilotStatus = "in_progress"
    equipment: tuple[EquipmentKind, ...] = ("laser_rangefinder", "android_camera")
    capture_method: CaptureMethod = "triangulation"
    participants: tuple[ParticipantRole, ...] = ("operator",)
    tolerances: PilotToleranceConfig = Field(default_factory=PilotToleranceConfig)
    checklist: tuple[PilotChecklistItem, ...] = Field(default_factory=default_pilot_checklist)
    control_samples: tuple[ControlCheckSample, ...] = ()
    time_entries: tuple[TimeEntry, ...] = ()
    feedback: tuple[PilotFeedbackItem, ...] = ()
    notes: str | None = Field(default=None, max_length=MAX_PILOT_NOTES_CHARS)
    created_at_utc: str = Field(default_factory=utc_now_iso)
    updated_at_utc: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _validate_unique_ids_and_limits(self) -> PilotCase:
        for field_name, items, id_attr in (
            ("checklist", self.checklist, "item_id"),
            ("control_samples", self.control_samples, "sample_id"),
            ("time_entries", self.time_entries, "entry_id"),
            ("feedback", self.feedback, "feedback_id"),
        ):
            if len(items) > MAX_PILOT_ITEMS:
                raise ValueError(f"Pole {field_name} przekracza limit {MAX_PILOT_ITEMS} pozycji.")
            seen: set[str] = set()
            for item in items:
                ident = getattr(item, id_attr)
                if ident in seen:
                    raise ValueError(f"Zduplikowany identyfikator '{ident}' w polu {field_name}.")
                seen.add(ident)
        for path_field in ("project_relative_path", "reference_relative_path"):
            val = getattr(self, path_field)
            if val is not None and not val.strip():
                raise ValueError(f"Pole {path_field} nie może być puste.")
        return self


# ---------------------------------------------------------------------------
# Evaluation & Report DTOs (pure computed data, None preserved everywhere)
# ---------------------------------------------------------------------------


class ControlSampleError(BaseModel):
    """Residual error for one independent laser/tape control sample."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    sample_id: str
    label: str
    element_id: str | None = None
    reference_m: float
    measured_m: float
    error_mm: float
    abs_error_mm: float
    within_tolerance: bool
    source: MeasurementSource


class ControlAccuracySummary(BaseModel):
    """Aggregate control-measurement residuals in millimeters."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    tolerance_mm: float
    sample_count: StrictNonNegativeInt
    passed_count: StrictNonNegativeInt
    failed_count: StrictNonNegativeInt
    mae_mm: StrictOptFloat = None
    rmse_mm: StrictOptFloat = None
    max_abs_error_mm: StrictOptFloat = None
    within_tolerance: bool | None = None
    samples: tuple[ControlSampleError, ...] = ()


class RoomAccuracyDelta(BaseModel):
    """Per-room comparison between reference and pilot ``Apartment`` models."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: str
    matched_by: MatchMethod
    reference_room_id: str | None = None
    pilot_room_id: str | None = None
    room_name: str
    ref_area_m2: StrictOptFloat = None
    pilot_area_m2: StrictOptFloat = None
    delta_area_m2: StrictOptFloat = None
    delta_area_pct: StrictOptFloat = None
    within_area_tolerance: bool | None = None
    ref_perimeter_m: StrictOptFloat = None
    pilot_perimeter_m: StrictOptFloat = None
    delta_perimeter_m: StrictOptFloat = None
    ref_height_m: StrictOptFloat = None
    pilot_height_m: StrictOptFloat = None
    delta_height_mm: StrictOptFloat = None


class ModelAccuracySummary(BaseModel):
    """Aggregate accuracy between reference and pilot ``Apartment`` models."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    area_tolerance_pct: float
    reference_project_id: str
    pilot_project_id: str
    matched_room_count: StrictNonNegativeInt
    unmatched_reference_rooms: StrictNonNegativeInt
    unmatched_pilot_rooms: StrictNonNegativeInt
    wall_count_reference: StrictNonNegativeInt
    wall_count_pilot: StrictNonNegativeInt
    opening_count_reference: StrictNonNegativeInt
    opening_count_pilot: StrictNonNegativeInt
    total_floor_area_ref_m2: StrictOptFloat = None
    total_floor_area_pilot_m2: StrictOptFloat = None
    total_floor_area_delta_m2: StrictOptFloat = None
    total_floor_area_delta_pct: StrictOptFloat = None
    area_mae_m2: StrictOptFloat = None
    area_rmse_m2: StrictOptFloat = None
    area_max_abs_m2: StrictOptFloat = None
    area_max_abs_pct: StrictOptFloat = None
    height_sample_count: StrictNonNegativeInt = 0
    height_mae_mm: StrictOptFloat = None
    height_max_abs_mm: StrictOptFloat = None
    all_rooms_within_tolerance: bool | None = None
    coordinate_frame_warning: str | None = None
    rooms: tuple[RoomAccuracyDelta, ...] = ()


class PhaseTimeSummary(BaseModel):
    """Time aggregation for one workflow phase (paired baseline subset only)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    phase: TimePhase
    entry_count: StrictNonNegativeInt
    actual_minutes: float
    baseline_coverage_count: StrictNonNegativeInt
    actual_minutes_with_baseline: StrictOptFloat = None
    baseline_minutes: StrictOptFloat = None
    saved_minutes: StrictOptFloat = None
    saved_pct: StrictOptFloat = None


class TimeMetricsSummary(BaseModel):
    """Total time and honest baseline-paired savings across all entries."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    total_entry_count: StrictNonNegativeInt
    baseline_coverage_count: StrictNonNegativeInt
    total_actual_minutes: float
    actual_minutes_with_baseline: StrictOptFloat = None
    total_baseline_minutes: StrictOptFloat = None
    total_saved_minutes: StrictOptFloat = None
    total_saved_pct: StrictOptFloat = None
    phases: tuple[PhaseTimeSummary, ...] = ()
    note_pl: str = PILOT_NO_BASELINE_NOTE_PL


class ChecklistSummary(BaseModel):
    """Completion stats for the pilot checklist."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    total_count: StrictNonNegativeInt
    passed_count: StrictNonNegativeInt
    failed_count: StrictNonNegativeInt
    pending_count: StrictNonNegativeInt
    not_applicable_count: StrictNonNegativeInt
    completion_pct: StrictOptFloat = None
    pass_rate_pct: StrictOptFloat = None


class FeedbackSummary(BaseModel):
    """Counts of recorded stakeholder findings by severity."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    total_count: StrictNonNegativeInt
    blocker_count: StrictNonNegativeInt
    high_count: StrictNonNegativeInt
    medium_count: StrictNonNegativeInt
    low_count: StrictNonNegativeInt
    praise_count: StrictNonNegativeInt


class PilotCaseEvaluation(BaseModel):
    """Complete deterministic evaluation of one ``PilotCase``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    case: PilotCase
    draft_notice: str = PILOT_DRAFT_NOTICE_PL
    disclaimer_pl: str = PILOT_DISCLAIMER_PL
    checklist_summary: ChecklistSummary
    control_accuracy: ControlAccuracySummary
    model_accuracy: ModelAccuracySummary | None = None
    time_summary: TimeMetricsSummary
    feedback_summary: FeedbackSummary
    ready_for_rollout_review: bool
    readiness_blockers_pl: tuple[str, ...] = ()
    warnings_pl: tuple[str, ...] = ()


class PilotCohortSummary(BaseModel):
    """Aggregate KPI summary across multiple evaluated pilot apartments."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    draft_notice: str = PILOT_DRAFT_NOTICE_PL
    disclaimer_pl: str = PILOT_DISCLAIMER_PL
    case_count: StrictNonNegativeInt
    completed_case_count: StrictNonNegativeInt
    ready_for_rollout_review_count: StrictNonNegativeInt
    total_control_samples: StrictNonNegativeInt
    control_mae_mm: StrictOptFloat = None
    control_max_abs_mm: StrictOptFloat = None
    model_compared_case_count: StrictNonNegativeInt
    mean_area_mae_m2: StrictOptFloat = None
    max_area_abs_m2: StrictOptFloat = None
    max_area_abs_pct: StrictOptFloat = None
    total_actual_minutes: float
    total_baseline_coverage_count: StrictNonNegativeInt
    total_time_entries: StrictNonNegativeInt
    paired_actual_minutes: StrictOptFloat = None
    paired_baseline_minutes: StrictOptFloat = None
    paired_saved_minutes: StrictOptFloat = None
    paired_saved_pct: StrictOptFloat = None
    total_blocker_count: StrictNonNegativeInt
    total_high_count: StrictNonNegativeInt
