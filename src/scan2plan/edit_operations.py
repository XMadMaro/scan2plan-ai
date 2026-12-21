"""Typed Pydantic v2 edit operation contracts, impact preview DTOs, and exceptions (v0.4 – TASK 004A).

Reusable across FastAPI, React UI, automated tests, CLI, and future AI proposals (v0.5).
All numeric inputs strictly forbid NaN and Infinity.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

from scan2plan.models import (
    Apartment,
    MeasurementSource,
    NonBlankStr,
    OpeningType,
    StructuralType,
    SwingDirection,
    ValidationReport,
    VerificationStatus,
)
from scan2plan.scene import SceneDTO


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"Wartość logiczna (bool) nie jest dozwolona jako pole liczbowe: {value!r}")
    return value


def _require_finite(value: float) -> float:
    if isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"Wartość musi być skończoną liczbą (bez NaN/Infinity): {value!r}")
    return float(value)


def _require_positive_finite(value: float) -> float:
    val = _require_finite(value)
    if val <= 0.0:
        raise ValueError(f"Wartość musi być dodatnią liczbą skończoną: {val!r}")
    return val


def _require_non_negative_finite(value: float) -> float:
    val = _require_finite(value)
    if val < 0.0:
        raise ValueError(f"Wartość nie może być ujemna: {val!r}")
    return val


def _require_non_negative_int(value: int) -> int:
    if isinstance(value, bool) or value < 0:
        raise ValueError(f"Numer rewizji musi być nieujemną liczbą całkowitą: {value!r}")
    return int(value)


FiniteFloat = Annotated[float, BeforeValidator(_reject_bool), AfterValidator(_require_finite)]
PositiveFiniteFloat = Annotated[
    float, BeforeValidator(_reject_bool), AfterValidator(_require_positive_finite)
]
NonNegativeFiniteFloat = Annotated[
    float, BeforeValidator(_reject_bool), AfterValidator(_require_non_negative_finite)
]
RevisionInt = Annotated[int, BeforeValidator(_reject_bool), AfterValidator(_require_non_negative_int)]


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class EditError(ValueError):
    """Base error raised by the deterministic editing engine."""


class EditBlockedError(EditError):
    """Raised when an edit operation fails validation, ambiguity, or safety checks."""

    def __init__(self, message: str, preview: EditImpactPreview | None = None) -> None:
        self.preview = preview
        super().__init__(message)


class StaleRevisionError(EditBlockedError):
    """Raised when expected_revision or preview_id does not match the current session revision."""


class ApprovedElementProtectedError(EditBlockedError):
    """Raised when an operation attempts to modify an APPROVED element directly or indirectly."""


# ---------------------------------------------------------------------------
# Discriminated Union of Edit Operations (11 typed contracts)
# ---------------------------------------------------------------------------

class MoveVertexOperation(BaseModel):
    """Move a single corner vertex to explicit Cartesian meter coordinates (X right, Y up)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["move_vertex"] = "move_vertex"
    vertex_id: NonBlankStr
    new_x: FiniteFloat
    new_y: FiniteFloat
    expected_revision: RevisionInt | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None
    uncertainty_m: NonNegativeFiniteFloat | None = None
    clear_uncertainty: bool = False

    @model_validator(mode="after")
    def _check_clear_flags(self) -> MoveVertexOperation:
        if self.clear_uncertainty and self.uncertainty_m is not None:
            raise ValueError("Nie można jednocześnie ustawić uncertainty_m i clear_uncertainty=True.")
        return self


class ResizeSegmentOperation(BaseModel):
    """Change the length of a BoundarySegment keeping anchor_vertex_id fixed and preserving direction."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["resize_segment"] = "resize_segment"
    segment_id: NonBlankStr
    anchor_vertex_id: NonBlankStr
    new_length_m: PositiveFiniteFloat
    expected_revision: RevisionInt | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None
    uncertainty_m: NonNegativeFiniteFloat | None = None


class MoveCoupledWallEndOperation(BaseModel):
    """Controlled adjustment of unambiguously paired endpoints of a parallel 2-face physical wall.

    Refuses tapered/non-parallel faces and unaligned overhanging moving ends rather than
    implicitly altering wall thickness or moving unrelated room corners.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["move_coupled_wall_end"] = "move_coupled_wall_end"
    wall_id: NonBlankStr
    primary_segment_id: NonBlankStr
    anchor_vertex_id: NonBlankStr
    new_length_m: PositiveFiniteFloat
    expected_revision: RevisionInt | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None


class TranslateWallRigidOperation(BaseModel):
    """Rigidly translate an entire physical wall without changing its length, thickness, or opening offsets."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["translate_wall_rigid"] = "translate_wall_rigid"
    wall_id: NonBlankStr
    dx_m: FiniteFloat | None = None
    dy_m: FiniteFloat | None = None
    normal_offset_m: FiniteFloat | None = None
    expected_revision: RevisionInt | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None

    @model_validator(mode="after")
    def _check_vector_mode(self) -> TranslateWallRigidOperation:
        has_xy = self.dx_m is not None or self.dy_m is not None
        has_normal = self.normal_offset_m is not None
        if has_xy and has_normal:
            raise ValueError(
                "Podaj albo wektor (dx_m, dy_m), albo normal_offset_m – nie oba jednocześnie."
            )
        if not has_xy and not has_normal:
            raise ValueError(
                "Wymagane jest podanie wektora (dx_m, dy_m) lub przesunięcia normal_offset_m."
            )
        if has_xy and (self.dx_m is None or self.dy_m is None):
            raise ValueError("Przy przesunięciu wektorowym wymagane są obie składowe: dx_m oraz dy_m.")
        return self


class UpdateRoomOperation(BaseModel):
    """Update room name, height (or clear to unknown/None), and height provenance."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["update_room"] = "update_room"
    room_id: NonBlankStr
    name: NonBlankStr | None = None
    height_m: PositiveFiniteFloat | None = None
    clear_height: bool = False
    height_source: MeasurementSource | None = None
    height_status: VerificationStatus | None = None
    height_uncertainty_m: NonNegativeFiniteFloat | None = None
    clear_height_uncertainty: bool = False
    expected_revision: RevisionInt | None = None

    @model_validator(mode="after")
    def _check_clear_flags(self) -> UpdateRoomOperation:
        if self.clear_height and self.height_m is not None:
            raise ValueError("Nie można jednocześnie ustawić height_m i clear_height=True.")
        if self.clear_height_uncertainty and self.height_uncertainty_m is not None:
            raise ValueError(
                "Nie można jednocześnie ustawić height_uncertainty_m i clear_height_uncertainty=True."
            )
        return self


class UpdateSegmentOperation(BaseModel):
    """Update non-geometric metadata of a BoundarySegment."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["update_segment"] = "update_segment"
    segment_id: NonBlankStr
    structural_type: StructuralType | None = None
    thickness_m: PositiveFiniteFloat | None = None
    clear_thickness: bool = False
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None
    uncertainty_m: NonNegativeFiniteFloat | None = None
    clear_uncertainty: bool = False
    expected_revision: RevisionInt | None = None

    @model_validator(mode="after")
    def _check_clear_flags(self) -> UpdateSegmentOperation:
        if self.clear_thickness and self.thickness_m is not None:
            raise ValueError("Nie można jednocześnie ustawić thickness_m i clear_thickness=True.")
        if self.clear_uncertainty and self.uncertainty_m is not None:
            raise ValueError("Nie można jednocześnie ustawić uncertainty_m i clear_uncertainty=True.")
        return self


class UpdateWallOperation(BaseModel):
    """Update metadata of a physical Wall (conflict-checked against 2-face geometry)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["update_wall"] = "update_wall"
    wall_id: NonBlankStr
    structural_type: StructuralType | None = None
    thickness_m: PositiveFiniteFloat | None = None
    clear_thickness: bool = False
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None
    uncertainty_m: NonNegativeFiniteFloat | None = None
    clear_uncertainty: bool = False
    expected_revision: RevisionInt | None = None

    @model_validator(mode="after")
    def _check_clear_flags(self) -> UpdateWallOperation:
        if self.clear_thickness and self.thickness_m is not None:
            raise ValueError("Nie można jednocześnie ustawić thickness_m i clear_thickness=True.")
        if self.clear_uncertainty and self.uncertainty_m is not None:
            raise ValueError("Nie można jednocześnie ustawić uncertainty_m i clear_uncertainty=True.")
        return self


class AddOpeningOperation(BaseModel):
    """Add a door, window, or passage along a BoundarySegment."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["add_opening"] = "add_opening"
    opening_id: NonBlankStr
    opening_type: OpeningType
    segment_id: NonBlankStr
    reference_vertex_id: NonBlankStr
    distance_from_ref_m: NonNegativeFiniteFloat
    width_m: PositiveFiniteFloat
    height_m: PositiveFiniteFloat | None = None
    sill_height_m: NonNegativeFiniteFloat | None = None
    swing_direction: SwingDirection = SwingDirection.UNKNOWN
    wall_id: NonBlankStr | None = None
    connects_room_ids: tuple[NonBlankStr, ...] = ()
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    uncertainty_m: NonNegativeFiniteFloat | None = None
    expected_revision: RevisionInt | None = None


class UpdateOpeningOperation(BaseModel):
    """Update placement, dimensions, swing direction, or metadata of an existing Opening."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["update_opening"] = "update_opening"
    opening_id: NonBlankStr
    opening_type: OpeningType | None = None
    segment_id: NonBlankStr | None = None
    reference_vertex_id: NonBlankStr | None = None
    distance_from_ref_m: NonNegativeFiniteFloat | None = None
    width_m: PositiveFiniteFloat | None = None
    height_m: PositiveFiniteFloat | None = None
    clear_height: bool = False
    sill_height_m: NonNegativeFiniteFloat | None = None
    clear_sill_height: bool = False
    swing_direction: SwingDirection | None = None
    wall_id: NonBlankStr | None = None
    clear_wall_id: bool = False
    connects_room_ids: tuple[NonBlankStr, ...] | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None
    uncertainty_m: NonNegativeFiniteFloat | None = None
    clear_uncertainty: bool = False
    expected_revision: RevisionInt | None = None

    @model_validator(mode="after")
    def _check_clear_flags(self) -> UpdateOpeningOperation:
        if self.clear_height and self.height_m is not None:
            raise ValueError("Nie można jednocześnie ustawić height_m i clear_height=True.")
        if self.clear_sill_height and self.sill_height_m is not None:
            raise ValueError("Nie można jednocześnie ustawić sill_height_m i clear_sill_height=True.")
        if self.clear_wall_id and self.wall_id is not None:
            raise ValueError("Nie można jednocześnie ustawić wall_id i clear_wall_id=True.")
        if self.clear_uncertainty and self.uncertainty_m is not None:
            raise ValueError("Nie można jednocześnie ustawić uncertainty_m i clear_uncertainty=True.")
        return self


class DeleteOpeningOperation(BaseModel):
    """Remove an existing architectural opening from the apartment model."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["delete_opening"] = "delete_opening"
    opening_id: NonBlankStr
    expected_revision: RevisionInt | None = None


class SetVerificationStatusOperation(BaseModel):
    """Explicit human-in-the-loop operation to approve or unlock an element's verification status.

    This is the ONLY operation permitted to transition an element into or out of
    VerificationStatus.APPROVED. Note: APPROVED in Scan2Plan AI is an inventory workflow
    status, NOT a formal building-permit design approval.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: Literal["set_verification_status"] = "set_verification_status"
    target_kind: Literal["vertex", "segment", "wall", "opening", "room_height"]
    target_id: NonBlankStr
    new_status: VerificationStatus
    reason: NonBlankStr | None = None
    expected_revision: RevisionInt | None = None


EditOperation = Annotated[
    Union[
        MoveVertexOperation,
        ResizeSegmentOperation,
        MoveCoupledWallEndOperation,
        TranslateWallRigidOperation,
        UpdateRoomOperation,
        UpdateSegmentOperation,
        UpdateWallOperation,
        AddOpeningOperation,
        UpdateOpeningOperation,
        DeleteOpeningOperation,
        SetVerificationStatusOperation,
    ],
    Field(discriminator="operation"),
]

_EDIT_OPERATION_ADAPTER: TypeAdapter[EditOperation] = TypeAdapter(EditOperation)


def parse_edit_operation(data: dict[str, Any] | str | bytes | EditOperation) -> EditOperation:
    """Validate and parse any JSON string, bytes, or mapping into a typed EditOperation."""
    if isinstance(data, (str, bytes)):
        return _EDIT_OPERATION_ADAPTER.validate_json(data)
    return _EDIT_OPERATION_ADAPTER.validate_python(data)


# ---------------------------------------------------------------------------
# Impact Preview & Apply Result DTOs
# ---------------------------------------------------------------------------

class VertexDelta(BaseModel):
    """Coordinate change for a single vertex, distinguishing user input vs calculated coords."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    vertex_id: NonBlankStr
    old_x: FiniteFloat
    old_y: FiniteFloat
    new_x: FiniteFloat
    new_y: FiniteFloat
    dx_m: FiniteFloat
    dy_m: FiniteFloat
    displacement_m: NonNegativeFiniteFloat
    coordinate_origin: Literal["user_input", "calculated"]


class SegmentDelta(BaseModel):
    """Length and orientation change for an affected boundary segment."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    segment_id: NonBlankStr
    old_length_m: NonNegativeFiniteFloat
    new_length_m: NonNegativeFiniteFloat
    delta_length_m: FiniteFloat
    old_angle_deg: FiniteFloat
    new_angle_deg: FiniteFloat
    delta_angle_deg: FiniteFloat


class RoomMetricsDelta(BaseModel):
    """Before/after room measurements; new_* fields remain None when proposed geometry is invalid."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    room_id: NonBlankStr
    room_name: NonBlankStr
    old_area_m2: FiniteFloat | None = None
    new_area_m2: FiniteFloat | None = None
    delta_area_m2: FiniteFloat | None = None
    old_perimeter_m: FiniteFloat | None = None
    new_perimeter_m: FiniteFloat | None = None
    delta_perimeter_m: FiniteFloat | None = None
    old_volume_m3: FiniteFloat | None = None
    new_volume_m3: FiniteFloat | None = None
    delta_volume_m3: FiniteFloat | None = None
    old_gross_wall_surface_m2: FiniteFloat | None = None
    new_gross_wall_surface_m2: FiniteFloat | None = None
    delta_gross_wall_surface_m2: FiniteFloat | None = None
    old_net_wall_surface_m2: FiniteFloat | None = None
    new_net_wall_surface_m2: FiniteFloat | None = None
    delta_net_wall_surface_m2: FiniteFloat | None = None


class OpeningImpact(BaseModel):
    """Effect of an edit operation on an architectural opening."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    opening_id: NonBlankStr
    segment_id: NonBlankStr
    change_kind: Literal["added", "updated", "deleted", "shifted", "invalidated"]
    valid_after: bool
    message_pl: NonBlankStr


class ApprovedViolation(BaseModel):
    """Direct or indirect violation of an APPROVED element's immutability protection."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    element_kind: Literal["vertex", "segment", "wall", "opening", "room_height"]
    element_id: NonBlankStr
    indirect: bool
    message_pl: NonBlankStr


class EditConflict(BaseModel):
    """Semantic or geometric conflict blocking an edit operation."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    code: NonBlankStr
    affected_element_id: str | None = None
    message_pl: NonBlankStr


class EditImpactPreview(BaseModel):
    """Pure dry-run preview describing all geometric, metric, validation, and safety consequences."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    preview_id: NonBlankStr
    base_revision: RevisionInt
    operation_type: NonBlankStr
    operation_summary_pl: NonBlankStr
    stale_revision: bool = False
    changed_element_ids: tuple[str, ...] = ()
    moved_vertices: tuple[VertexDelta, ...] = ()
    segment_deltas: tuple[SegmentDelta, ...] = ()
    room_deltas: tuple[RoomMetricsDelta, ...] = ()
    opening_impacts: tuple[OpeningImpact, ...] = ()
    conflicts: tuple[EditConflict, ...] = ()
    approved_violations: tuple[ApprovedViolation, ...] = ()
    safety_warnings: tuple[str, ...] = ()
    validation: ValidationReport
    can_apply: bool
    blocking_reasons_pl: tuple[str, ...] = ()
    proposed_scene: SceneDTO | None = None


class EditApplyResult(BaseModel):
    """Result of committing a validated edit operation to a new monotonic revision."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    apartment: Apartment
    previous_revision: RevisionInt
    new_revision: RevisionInt
    preview: EditImpactPreview
    scene: SceneDTO
