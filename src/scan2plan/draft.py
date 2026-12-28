"""Pure deterministic Draft-to-Apartment builders for the New Project Wizard (v0.4 – TASK 004D).

Design principles:
- Never weaken `Apartment` validation to represent empty/incomplete drafts.
- All drafts live in dedicated immutable Pydantic v2 DTOs until validated into an `Apartment`.
- Reuses `triangulation.py`, `calibration.py`, and `vectorization.py` directly (zero duplication).
- Preserves honest provenance (`structural_type=unknown`, `height_m=None` when omitted,
  traced underlay elements strictly `UNVERIFIED` with `state=archival` default).
"""

from __future__ import annotations

import math
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, model_validator

from scan2plan.calibration import CalibrationError, calibrate_from_points
from scan2plan.geometry import calculate_apartment_metrics
from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    ApartmentState,
    BoundarySegment,
    ControlMeasurement,
    MeasurementSource,
    NonBlankStr,
    Point2D,
    PointUV,
    Room,
    StructuralType,
    UnderlayCoordinateSpace,
    UnderlayReference,
    ValidationReport,
    VerificationStatus,
    Vertex,
)
from scan2plan.triangulation import (
    RoomMeasurementInput,
    TriangulationResult,
    build_apartment_from_measurements,
)
from scan2plan.validation import validate_apartment
from scan2plan.vectorization import (
    VectorizationError,
    VectorizationInput,
    vectorize_from_underlay,
)


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"Wartość logiczna (bool) nie jest dozwolona w polu liczbowym: {value!r}")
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


DraftFiniteFloat = Annotated[float, BeforeValidator(_reject_bool), AfterValidator(_require_finite)]
DraftPositiveFloat = Annotated[
    float, BeforeValidator(_reject_bool), AfterValidator(_require_positive_finite)
]
DraftNonNegativeFloat = Annotated[
    float, BeforeValidator(_reject_bool), AfterValidator(_require_non_negative_finite)
]


class DraftPoint2D(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    x: DraftFiniteFloat
    y: DraftFiniteFloat


class DraftPointUV(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    u: DraftFiniteFloat
    v: DraftFiniteFloat


class DraftRectRoomRequest(BaseModel):
    """Input contract for creating a rectangular room draft."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    project_id: NonBlankStr
    apartment_name: NonBlankStr = "Nowa inwentaryzacja"
    room_id: NonBlankStr = "room_001"
    room_name: NonBlankStr = "Pomieszczenie"
    width_m: DraftPositiveFloat
    length_m: DraftPositiveFloat
    height_m: DraftPositiveFloat | None = None
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    state: ApartmentState = ApartmentState.OBSERVED


class DraftIrregularRoomRequest(BaseModel):
    """Input contract for creating an irregular polygon room draft from explicit coordinates."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    project_id: NonBlankStr
    apartment_name: NonBlankStr = "Nowa inwentaryzacja"
    room_id: NonBlankStr = "room_001"
    room_name: NonBlankStr = "Pomieszczenie"
    vertices: tuple[DraftPoint2D, ...]
    height_m: DraftPositiveFloat | None = None
    source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    status: VerificationStatus = VerificationStatus.UNVERIFIED
    state: ApartmentState = ApartmentState.OBSERVED

    @model_validator(mode="after")
    def _check_min_vertices(self) -> DraftIrregularRoomRequest:
        if len(self.vertices) < 3:
            raise ValueError("Pomieszczenie nieregularne wymaga co najmniej 3 narożników.")
        return self


class DraftCalibrateRequest(BaseModel):
    """Input contract for interactive 2-point underlay scale calibration and cross-checks."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    underlay: UnderlayReference
    point_a: DraftPointUV
    point_b: DraftPointUV
    known_distance_m: DraftPositiveFloat
    known_distance_source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    known_distance_status: VerificationStatus = VerificationStatus.UNVERIFIED
    align_horizontal: bool = False
    rotation_deg: DraftFiniteFloat = 0.0
    tolerance_m: DraftPositiveFloat = 0.02
    control_measurements: tuple[ControlMeasurement, ...] = ()

    @model_validator(mode="after")
    def _check_finite_nested(self) -> DraftCalibrateRequest:
        _reject_non_finite_nested(self.underlay.model_dump(mode="python"), "underlay")
        for idx, cm in enumerate(self.control_measurements):
            _reject_non_finite_nested(cm.model_dump(mode="python"), f"control_measurements[{idx}]")
        return self


def _reject_non_finite_nested(obj: Any, path: str) -> None:
    if isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError(f"Nieskończona wartość liczbowa (NaN/Infinity) w polu '{path}'.")
    if isinstance(obj, dict):
        for k, v in obj.items():
            _reject_non_finite_nested(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _reject_non_finite_nested(item, f"{path}[{idx}]")


class DraftApartmentPreviewResponse(BaseModel):
    """Unified deterministic preview response for all New Project Wizard modes."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    apartment: Apartment
    metrics: ApartmentMetrics | None = None
    validation: ValidationReport
    triangulation: TriangulationResult | None = None


def _build_preview_response(
    apartment: Apartment,
    triangulation: TriangulationResult | None = None,
) -> DraftApartmentPreviewResponse:
    _reject_non_finite_nested(apartment.model_dump(mode="python"), "apartment")
    report = validate_apartment(apartment)
    metrics: ApartmentMetrics | None = None
    if report.is_valid:
        metrics = calculate_apartment_metrics(apartment)
        _reject_non_finite_nested(metrics.model_dump(mode="python"), "metrics")
    return DraftApartmentPreviewResponse(
        apartment=apartment,
        metrics=metrics,
        validation=report,
        triangulation=triangulation,
    )


def _single_room_apartment_from_points(
    *,
    project_id: str,
    apartment_name: str,
    room_id: str,
    room_name: str,
    points: tuple[Point2D, ...],
    height_m: float | None,
    source: MeasurementSource,
    status: VerificationStatus,
    state: ApartmentState,
) -> Apartment:
    if status == VerificationStatus.APPROVED:
        raise ValueError(
            "Status „zatwierdzony” nie może zostać nadany podczas tworzenia nowego projektu. "
            "Zatwierdzenie wymaga osobnej, świadomej operacji użytkownika w edytorze."
        )
    if source in (
        MeasurementSource.CALCULATED,
        MeasurementSource.AI_ESTIMATION,
        MeasurementSource.VIDEO_ESTIMATION,
        MeasurementSource.USER_STATEMENT,
    ) and status in (VerificationStatus.MEASURED, VerificationStatus.CROSS_CHECKED):
        raise ValueError(
            f"Źródło '{source.value}' nie może mieć statusu '{status.value}'."
        )
    effective_status = status
    vertices = tuple(
        Vertex(
            id=f"v{idx + 1}",
            x=pt.x,
            y=pt.y,
            source=source,
            status=effective_status,
        )
        for idx, pt in enumerate(points)
    )
    n = len(vertices)
    segments = tuple(
        BoundarySegment(
            id=f"segment_{idx + 1:03d}",
            start_vertex_id=vertices[idx].id,
            end_vertex_id=vertices[(idx + 1) % n].id,
            structural_type=StructuralType.UNKNOWN,
            thickness_m=None,
            source=source,
            status=effective_status,
        )
        for idx in range(n)
    )
    room = Room(
        id=room_id,
        name=room_name,
        vertex_ids=tuple(v.id for v in vertices),
        height_m=height_m,
        height_source=source if height_m is not None else None,
        height_status=effective_status if height_m is not None else VerificationStatus.UNKNOWN,
    )
    return Apartment(
        schema_version="1.0",
        project_id=project_id,
        name=apartment_name,
        units="m",
        state=state,
        vertices=vertices,
        boundary_segments=segments,
        rooms=(room,),
    )


def preview_rectangle_draft(req: DraftRectRoomRequest) -> DraftApartmentPreviewResponse:
    """Build and validate a rectangular single-room draft."""
    pts = (
        Point2D(x=0.0, y=0.0),
        Point2D(x=req.width_m, y=0.0),
        Point2D(x=req.width_m, y=req.length_m),
        Point2D(x=0.0, y=req.length_m),
    )
    apt = _single_room_apartment_from_points(
        project_id=req.project_id,
        apartment_name=req.apartment_name,
        room_id=req.room_id,
        room_name=req.room_name,
        points=pts,
        height_m=req.height_m,
        source=req.source,
        status=req.status,
        state=req.state,
    )
    return _build_preview_response(apt)


def preview_irregular_draft(req: DraftIrregularRoomRequest) -> DraftApartmentPreviewResponse:
    """Build and validate an irregular polygon draft preserving exact user coordinates."""
    pts = tuple(Point2D(x=p.x, y=p.y) for p in req.vertices)
    apt = _single_room_apartment_from_points(
        project_id=req.project_id,
        apartment_name=req.apartment_name,
        room_id=req.room_id,
        room_name=req.room_name,
        points=pts,
        height_m=req.height_m,
        source=req.source,
        status=req.status,
        state=req.state,
    )
    return _build_preview_response(apt)


def preview_triangulate_draft(req: RoomMeasurementInput) -> DraftApartmentPreviewResponse:
    """Reconstruct a room draft from laser rangefinder sides and diagonals."""
    _reject_non_finite_nested(req.model_dump(mode="python"), "triangulate")
    apt, tri = build_apartment_from_measurements(req)
    return _build_preview_response(apt, triangulation=tri)


def calibrate_underlay_draft(req: DraftCalibrateRequest) -> UnderlayReference:
    """Compute an isotropic 2-point calibration for an imported underlay without mutating input."""
    if req.known_distance_status == VerificationStatus.APPROVED:
        raise CalibrationError(
            "Status „zatwierdzony” nie może zostać nadany podczas kalibracji podkładu. "
            "Zatwierdzenie wymaga osobnej, świadomej operacji użytkownika w edytorze."
        )
    _non_measured_sources = (
        MeasurementSource.CALCULATED,
        MeasurementSource.AI_ESTIMATION,
        MeasurementSource.VIDEO_ESTIMATION,
        MeasurementSource.USER_STATEMENT,
    )
    if (
        req.known_distance_source in _non_measured_sources
        and req.known_distance_status
        in (VerificationStatus.MEASURED, VerificationStatus.CROSS_CHECKED)
    ):
        raise CalibrationError(
            f"Źródło '{req.known_distance_source.value}' nie może mieć statusu "
            f"'{req.known_distance_status.value}'."
        )
    for cm in req.control_measurements:
        if cm.status == VerificationStatus.APPROVED:
            raise CalibrationError(
                f"Pomiar kontrolny '{cm.id}' nie może mieć statusu „zatwierdzony” podczas kalibracji."
            )
    if req.underlay.coordinate_space == UnderlayCoordinateSpace.PDF_PT and req.underlay.render_image_path is not None:
        raise CalibrationError(
            "Niespójna przestrzeń współrzędnych podkładu PDF (pdf_pt z render_image_path)."
        )
    y_inverted = req.underlay.coordinate_space != UnderlayCoordinateSpace.DXF_UNITS
    cal = calibrate_from_points(
        coordinate_space=req.underlay.coordinate_space,
        point_a=PointUV(u=req.point_a.u, v=req.point_a.v),
        point_b=PointUV(u=req.point_b.u, v=req.point_b.v),
        known_distance_m=req.known_distance_m,
        y_axis_inverted=y_inverted,
        align_horizontal=req.align_horizontal,
        rotation_deg=req.rotation_deg,
        tolerance_m=req.tolerance_m,
        known_distance_source=req.known_distance_source,
        known_distance_status=req.known_distance_status,
        control_measurements=req.control_measurements,
    )
    return req.underlay.model_copy(update={"calibration": cal})


def preview_vectorize_draft(spec: VectorizationInput) -> DraftApartmentPreviewResponse:
    """Convert traced underlay coordinates into an honest Apartment v1.2 preview (never measured)."""
    _reject_non_finite_nested(spec.model_dump(mode="python"), "vectorize")
    if spec.underlay_path is not None:
        raise VectorizationError(
            "Interaktywny kreator wymaga przekazania obiektu 'underlay' zamiast 'underlay_path'."
        )
    if spec.underlay is None or spec.underlay.calibration is None:
        raise VectorizationError(
            "Podkład musi zostać najpierw skalibrowany (2 punkty + długość referencyjna)."
        )
    if spec.state != ApartmentState.ARCHIVAL:
        raise VectorizationError(
            "Kreator odrysowywania z podkładu tworzy wyłącznie stan „archiwalny” (archival). "
            "Zmianę stanu wykonaj później jawną operacją."
        )
    cal = spec.underlay.calibration
    if (
        cal.status == VerificationStatus.APPROVED
        or cal.known_distance_status == VerificationStatus.APPROVED
    ):
        raise VectorizationError(
            "Kalibracja podkładu nie może mieć statusu „zatwierdzony” w kreatorze nowego projektu."
        )
    if cal.status == VerificationStatus.CROSS_CHECKED and not cal.control_checks:
        raise VectorizationError(
            "Kalibracja podkładu nie może mieć statusu 'cross_checked' bez pomiarów kontrolnych."
        )
    for room in spec.rooms:
        if room.height_status == VerificationStatus.APPROVED:
            raise VectorizationError(
                f"Wysokość pomieszczenia '{room.id}' nie może mieć statusu „zatwierdzony” "
                f"podczas tworzenia projektu z podkładu."
            )
    apt = vectorize_from_underlay(spec)
    _reject_non_finite_nested(apt.model_dump(mode="python"), "vectorize_result")
    return _build_preview_response(apt)
