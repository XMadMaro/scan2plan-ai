"""Pydantic v2 data models for Scan2Plan AI (v0.1 – v0.3)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
from types import MappingProxyType
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer


def _require_non_blank(value: str) -> str:
    if not value or not value.strip():
        raise ValueError("Wartość tekstowa (identyfikator lub nazwa) nie może być pusta ani składać się wyłącznie z białych znaków.")
    return value


def _freeze_float_mapping(value: Mapping[str, float]) -> Mapping[str, float]:
    return MappingProxyType(dict(value))


def _freeze_int_mapping(value: Mapping[str, int]) -> Mapping[str, int]:
    return MappingProxyType({str(k): int(v) for k, v in value.items()})


NonBlankStr = Annotated[str, AfterValidator(_require_non_blank)]
FrozenFloatMapping = Annotated[
    Mapping[str, float],
    AfterValidator(_freeze_float_mapping),
    PlainSerializer(lambda m: dict(m), return_type=dict[str, float]),
]
FrozenIntMapping = Annotated[
    Mapping[str, int],
    AfterValidator(_freeze_int_mapping),
    PlainSerializer(lambda m: dict(m), return_type=dict[str, int]),
]


class MeasurementSource(str, Enum):
    """Origin of a measurement or geometric coordinate."""

    MANUAL_MEASUREMENT = "manual_measurement"
    LASER_MEASUREMENT = "laser_measurement"
    ROOMPLAN = "roomplan"
    ARKIT = "arkit"
    ARCORE = "arcore"
    IMPORTED_PDF = "imported_pdf"
    IMPORTED_DXF = "imported_dxf"
    ARCHIVED_DOCUMENT = "archived_document"
    USER_STATEMENT = "user_statement"
    VIDEO_ESTIMATION = "video_estimation"
    AI_ESTIMATION = "ai_estimation"
    CALCULATED = "calculated"


class VerificationStatus(str, Enum):
    """Verification level of a measurement or element."""

    UNKNOWN = "unknown"
    ESTIMATED = "estimated"
    UNVERIFIED = "unverified"
    MEASURED = "measured"
    CROSS_CHECKED = "cross_checked"
    APPROVED = "approved"
    REJECTED = "rejected"


class StructuralType(str, Enum):
    """Structural classification of a wall/boundary segment."""

    UNKNOWN = "unknown"
    PARTITION = "partition"
    LOAD_BEARING = "load_bearing"
    OTHER = "other"


class ApartmentState(str, Enum):
    """Lifecycle state of an apartment model."""

    ARCHIVAL = "archival"
    OBSERVED = "observed"
    PROPOSED = "proposed"
    AS_BUILT = "as_built"


class UnderlayFormat(str, Enum):
    """Supported archival floor-plan underlay file formats (v0.3)."""

    PDF = "pdf"
    PNG = "png"
    JPG = "jpg"
    DXF = "dxf"


class UnderlayCoordinateSpace(str, Enum):
    """Native coordinate space of an imported archival underlay."""

    IMAGE_PX = "image_px"
    PDF_PT = "pdf_pt"
    DXF_UNITS = "dxf_units"


class OpeningType(str, Enum):
    """Architectural opening category along a room boundary segment."""

    DOOR = "door"
    WINDOW = "window"
    PASSAGE = "passage"


class SwingDirection(str, Enum):
    """Door leaf swing orientation relative to the room interior.

    Geometric convention (independent of segment direction or reference_vertex_id):
    Looking along the room's inward normal (into the room interior), ``*_LEFT`` places
    the hinge on the left jamb and ``*_RIGHT`` places the hinge on the right jamb.
    ``INWARD_*`` swings into the room interior; ``OUTWARD_*`` swings outward.
    """

    UNKNOWN = "unknown"
    INWARD_LEFT = "inward_left"
    INWARD_RIGHT = "inward_right"
    OUTWARD_LEFT = "outward_left"
    OUTWARD_RIGHT = "outward_right"
    SLIDING = "sliding"
    NONE = "none"


class ValidationSeverity(str, Enum):
    """Severity level of a validation finding."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class ValidationStatus(str, Enum):
    """Aggregate status of a validation report."""

    VALID = "VALID"
    VALID_WITH_WARNINGS = "VALID_WITH_WARNINGS"
    INVALID = "INVALID"

    @property
    def polish_label(self) -> str:
        """Return human-readable Polish status label."""
        labels = {
            ValidationStatus.VALID: "POPRAWNA",
            ValidationStatus.VALID_WITH_WARNINGS: "POPRAWNA Z OSTRZEŻENIAMI",
            ValidationStatus.INVALID: "NIEPOPRAWNA",
        }
        return labels[self]


class Point2D(BaseModel):
    """Immutable 2D Cartesian point in meters (X right, Y up)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    x: float
    y: float


class PointUV(BaseModel):
    """Immutable 2D coordinate in an underlay's native space (px, pt, or DXF units)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    u: float
    v: float


class ControlMeasurement(BaseModel):
    """Independent reference distance on an underlay used to cross-check scale calibration."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    label: str | None = None
    point_a: PointUV
    point_b: PointUV
    expected_distance_m: float
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.MEASURED


class ControlCheckResult(BaseModel):
    """Result of evaluating one independent ControlMeasurement after calibration."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    measurement_id: NonBlankStr
    label: str | None = None
    point_a: PointUV
    point_b: PointUV
    expected_distance_m: float
    calibrated_distance_m: float
    discrepancy_m: float
    signed_discrepancy_m: float
    discrepancy_pct: float
    within_tolerance: bool
    direction_angle_deg: float
    source: MeasurementSource | None = None
    status: VerificationStatus | None = None


class UnderlayCalibration(BaseModel):
    """Isotropic 2D similarity calibration mapping underlay (u, v) to model (x, y) meters."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    coordinate_space: UnderlayCoordinateSpace
    reference_point_a: PointUV
    reference_point_b: PointUV
    known_distance_m: float
    known_distance_source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    known_distance_status: VerificationStatus = VerificationStatus.UNVERIFIED
    meters_per_unit: float
    rotation_deg: float = 0.0
    origin_underlay: PointUV
    origin_model_m: Point2D = Point2D(x=0.0, y=0.0)
    y_axis_inverted: bool
    tolerance_m: float = 0.02
    declared_scale_denom: int | None = None
    anisotropy_suspected: bool = False
    anisotropy_ratio: float | None = None
    max_discrepancy_m: float | None = None
    control_checks: tuple[ControlCheckResult, ...] = ()
    status: VerificationStatus = VerificationStatus.UNVERIFIED


class UnderlayReference(BaseModel):
    """Immutable metadata and calibration record for an imported archival floor plan."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True, arbitrary_types_allowed=True)

    id: NonBlankStr
    source_path: NonBlankStr
    source_format: UnderlayFormat
    source_sha256: NonBlankStr
    coordinate_space: UnderlayCoordinateSpace
    width_units: float
    height_units: float
    render_image_path: NonBlankStr | None = None
    pdf_page: int | None = None
    pdf_page_count: int | None = None
    pdf_page_width_pt: float | None = None
    pdf_page_height_pt: float | None = None
    pdf_dpi: float | None = None
    dxf_units_code: int | None = None
    dxf_declared_units: str | None = None
    dxf_layer_filter: NonBlankStr | None = None
    dxf_layers: tuple[str, ...] = ()
    dxf_unsupported_entity_counts: FrozenIntMapping = Field(default_factory=dict)
    calibration: UnderlayCalibration | None = None
    notes: tuple[str, ...] = ()


class Vertex(BaseModel):
    """Room corner vertex in local Cartesian coordinates (meters)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    x: float
    y: float
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    uncertainty_m: float | None = None


class BoundarySegment(BaseModel):
    """Single internal room boundary segment (wall face) connecting two vertices."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    start_vertex_id: NonBlankStr
    end_vertex_id: NonBlankStr
    structural_type: StructuralType = StructuralType.UNKNOWN
    thickness_m: float | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    uncertainty_m: float | None = None


class Wall(BaseModel):
    """Physical wall element linking one (exterior) or two (shared) wall faces.

    Explicitly separates wall_geometry and wall_axis from internal room_boundary
    and wall_face segments. Unknown thickness must remain None.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    face_segment_ids: tuple[NonBlankStr, ...]
    thickness_m: float | None = None
    structural_type: StructuralType = StructuralType.UNKNOWN
    axis_start: Point2D | None = None
    axis_end: Point2D | None = None
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    uncertainty_m: float | None = None


class Opening(BaseModel):
    """Architectural opening (door, window, passage) placed along a BoundarySegment."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    opening_type: OpeningType
    segment_id: NonBlankStr
    reference_vertex_id: NonBlankStr
    distance_from_ref_m: float
    width_m: float
    height_m: float | None = None
    sill_height_m: float | None = None
    swing_direction: SwingDirection = SwingDirection.UNKNOWN
    wall_id: NonBlankStr | None = None
    connects_room_ids: tuple[NonBlankStr, ...] = ()
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    uncertainty_m: float | None = None


class Room(BaseModel):
    """Single room defined by an ordered ring of vertex IDs (internal room_boundary)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    name: NonBlankStr
    vertex_ids: tuple[NonBlankStr, ...]
    height_m: float | None = None
    height_source: MeasurementSource | None = None
    height_status: VerificationStatus = VerificationStatus.UNVERIFIED
    height_uncertainty_m: float | None = None


class Apartment(BaseModel):
    """Versioned single-source-of-truth apartment data model (v1.0, v1.1 & v1.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    schema_version: NonBlankStr = "1.0"
    project_id: NonBlankStr
    name: NonBlankStr
    units: NonBlankStr = "m"
    state: ApartmentState = ApartmentState.OBSERVED
    vertices: tuple[Vertex, ...]
    boundary_segments: tuple[BoundarySegment, ...]
    rooms: tuple[Room, ...]
    walls: tuple[Wall, ...] = ()
    openings: tuple[Opening, ...] = ()
    underlay: UnderlayReference | None = None


class ValidationIssue(BaseModel):
    """Single validation finding with Polish message and element reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: NonBlankStr
    severity: ValidationSeverity
    message: NonBlankStr
    affected_element_id: str | None = None


class ValidationReport(BaseModel):
    """Structured validation report for an apartment model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str | None = None
    schema_version: str = "1.0"
    is_valid: bool
    status: ValidationStatus
    error_count: int
    warning_count: int
    info_count: int
    issues: tuple[ValidationIssue, ...] = ()

    @classmethod
    def from_issues(
        cls,
        issues: Sequence[ValidationIssue],
        project_id: str | None = None,
        schema_version: str = "1.0",
    ) -> ValidationReport:
        """Build a report with computed counts and status from a sequence of issues."""
        issue_tuple = tuple(issues)
        error_count = sum(1 for item in issue_tuple if item.severity == ValidationSeverity.ERROR)
        warning_count = sum(1 for item in issue_tuple if item.severity == ValidationSeverity.WARNING)
        info_count = sum(1 for item in issue_tuple if item.severity == ValidationSeverity.INFO)

        if error_count > 0:
            status = ValidationStatus.INVALID
        elif warning_count > 0:
            status = ValidationStatus.VALID_WITH_WARNINGS
        else:
            status = ValidationStatus.VALID

        return cls(
            project_id=project_id,
            schema_version=schema_version,
            is_valid=error_count == 0,
            status=status,
            error_count=error_count,
            warning_count=warning_count,
            info_count=info_count,
            issues=issue_tuple,
        )


class RoomMetrics(BaseModel):
    """Deterministic geometric measurements computed for a single room."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    room_id: str
    room_name: str
    area_m2: float
    perimeter_m: float
    height_m: float | None = None
    volume_m3: float | None = None
    gross_wall_surface_m2: float | None = None
    openings_area_m2: float | None = 0.0
    net_wall_surface_m2: float | None = None
    opening_count: int = 0
    segment_lengths_m: FrozenFloatMapping
    vertex_count: int


class WallMetrics(BaseModel):
    """Deterministic measurements computed for a physical wall."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    wall_id: str
    face_segment_ids: tuple[str, ...]
    structural_type: StructuralType
    declared_thickness_m: float | None = None
    measured_gap_m: float | None = None
    min_gap_m: float | None = None
    max_gap_m: float | None = None
    axis_length_m: float | None = None
    footprint_area_m2: float | None = None
    is_shared_wall: bool


class ApartmentMetrics(BaseModel):
    """Aggregated deterministic measurements for a validated single- or multi-room apartment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str
    schema_version: str
    room_count: int
    wall_count: int
    opening_count: int
    total_geometric_floor_area_m2: float
    total_volume_m3: float | None = None
    total_gross_wall_surface_m2: float | None = None
    total_openings_area_m2: float | None = None
    total_net_wall_surface_m2: float | None = None
    rooms: tuple[RoomMetrics, ...]
    walls: tuple[WallMetrics, ...]
