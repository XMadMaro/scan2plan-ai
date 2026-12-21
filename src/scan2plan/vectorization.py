"""Declarative manual vectorization from a calibrated archival underlay to Apartment v1.2."""

from __future__ import annotations

import json
import math
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from scan2plan.calibration import load_underlay_json, underlay_to_model
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    NonBlankStr,
    Opening,
    OpeningType,
    PointUV,
    Room,
    StructuralType,
    SwingDirection,
    UnderlayFormat,
    UnderlayReference,
    VerificationStatus,
    Vertex,
    Wall,
)


class VectorizationError(ValueError):
    """Raised when manual vectorization input lacks calibration or has inconsistent dimensions."""


class VectorizedVertexInput(BaseModel):
    """Corner read manually in underlay coordinates (px, pt, or DXF native units)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    u: float
    v: float
    uncertainty_m: float | None = None


class VectorizedSegmentInput(BaseModel):
    """Room boundary segment traced on an archival underlay."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    start_vertex_id: NonBlankStr
    end_vertex_id: NonBlankStr
    structural_type: StructuralType = StructuralType.UNKNOWN
    thickness_m: float | None = None


class VectorizedWallInput(BaseModel):
    """Physical wall grouping one or two traced wall faces."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    face_segment_ids: tuple[NonBlankStr, ...]
    thickness_m: float | None = None
    structural_type: StructuralType = StructuralType.UNKNOWN


class VectorizedOpeningInput(BaseModel):
    """Opening positioned along a traced boundary segment using either meters or underlay units."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    opening_type: OpeningType
    segment_id: NonBlankStr
    reference_vertex_id: NonBlankStr
    distance_from_ref_m: float | None = None
    distance_from_ref_units: float | None = None
    width_m: float | None = None
    width_units: float | None = None
    height_m: float | None = None
    sill_height_m: float | None = None
    swing_direction: SwingDirection = SwingDirection.UNKNOWN
    wall_id: NonBlankStr | None = None
    connects_room_ids: tuple[NonBlankStr, ...] = ()


class VectorizedRoomInput(BaseModel):
    """Room polygon traced on an archival underlay (height remains None unless explicitly known)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    id: NonBlankStr
    name: NonBlankStr
    vertex_ids: tuple[NonBlankStr, ...]
    height_m: float | None = None
    height_source: MeasurementSource | None = None
    height_status: VerificationStatus = VerificationStatus.UNVERIFIED


class VectorizationInput(BaseModel):
    """Declarative specification converting traced underlay points into Apartment v1.2."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    project_id: NonBlankStr
    name: NonBlankStr
    state: ApartmentState = ApartmentState.ARCHIVAL
    underlay: UnderlayReference | None = None
    underlay_path: str | None = None
    vertices: tuple[VectorizedVertexInput, ...]
    boundary_segments: tuple[VectorizedSegmentInput, ...]
    rooms: tuple[VectorizedRoomInput, ...]
    walls: tuple[VectorizedWallInput, ...] = ()
    openings: tuple[VectorizedOpeningInput, ...] = ()


def _measurement_source_for_format(fmt: UnderlayFormat) -> MeasurementSource:
    if fmt == UnderlayFormat.PDF:
        return MeasurementSource.IMPORTED_PDF
    if fmt == UnderlayFormat.DXF:
        return MeasurementSource.IMPORTED_DXF
    return MeasurementSource.ARCHIVED_DOCUMENT


def _resolve_scalar_m(
    val_m: float | None,
    val_units: float | None,
    meters_per_unit: float,
    label: str,
) -> float:
    if (val_m is None) == (val_units is None):
        raise VectorizationError(
            f"Dla pola '{label}' podaj dokładnie jedną wartość: w metrach albo w jednostkach podkładu."
        )
    if val_m is not None:
        if not math.isfinite(val_m):
            raise VectorizationError(f"Wartość '{label}' musi być skończoną liczbą: {val_m}.")
        return val_m
    assert val_units is not None
    if not math.isfinite(val_units):
        raise VectorizationError(f"Wartość '{label}' musi być skończoną liczbą: {val_units}.")
    return val_units * meters_per_unit


def vectorize_from_underlay(
    spec: VectorizationInput,
    *,
    base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> Apartment:
    """Transform declarative traced underlay coordinates into an honest Apartment v1.2 model.

    All traced elements automatically carry source derived from the underlay format
    and status=UNVERIFIED (even when calibration itself is CROSS_CHECKED).
    """
    if spec.underlay is not None and spec.underlay_path is not None:
        raise VectorizationError("Podaj 'underlay' albo 'underlay_path', nie oba jednocześnie.")
    if spec.underlay is not None:
        underlay = spec.underlay
    elif spec.underlay_path is not None:
        path = Path(spec.underlay_path)
        if not path.is_absolute() and base_dir is not None:
            path = base_dir / path
        if allowed_root is not None:
            resolved_root = allowed_root.resolve()
            resolved_path = path.resolve()
            if not resolved_path.is_relative_to(resolved_root):
                raise VectorizationError(
                    f"Ścieżka podkładu '{spec.underlay_path}' wykracza poza dozwolony katalog '{allowed_root}'."
                )
        if not path.is_file():
            raise VectorizationError(f"Nie znaleziono pliku skalibrowanego podkładu: '{path}'.")
        underlay = load_underlay_json(path)
    else:
        raise VectorizationError("Wymagane jest podanie skalibrowanego podkładu ('underlay' lub 'underlay_path').")

    if underlay.calibration is None:
        raise VectorizationError(
            f"Podkład '{underlay.id}' nie jest skalibrowany. "
            f"Wykonaj najpierw kalibrację skali przed wektoryzacją."
        )

    cal = underlay.calibration
    source = _measurement_source_for_format(underlay.source_format)

    vertices: list[Vertex] = []
    for v_in in spec.vertices:
        pt_m = underlay_to_model(PointUV(u=v_in.u, v=v_in.v), cal)
        vertices.append(
            Vertex(
                id=v_in.id,
                x=pt_m.x,
                y=pt_m.y,
                source=source,
                status=VerificationStatus.UNVERIFIED,
                uncertainty_m=v_in.uncertainty_m,
            )
        )

    segments = tuple(
        BoundarySegment(
            id=s_in.id,
            start_vertex_id=s_in.start_vertex_id,
            end_vertex_id=s_in.end_vertex_id,
            structural_type=s_in.structural_type,
            thickness_m=s_in.thickness_m,
            source=source,
            status=VerificationStatus.UNVERIFIED,
        )
        for s_in in spec.boundary_segments
    )

    walls = tuple(
        Wall(
            id=w_in.id,
            face_segment_ids=w_in.face_segment_ids,
            thickness_m=w_in.thickness_m,
            structural_type=w_in.structural_type,
            source=source,
            status=VerificationStatus.UNVERIFIED,
        )
        for w_in in spec.walls
    )

    openings: list[Opening] = []
    for o_in in spec.openings:
        dist_m = _resolve_scalar_m(
            o_in.distance_from_ref_m,
            o_in.distance_from_ref_units,
            cal.meters_per_unit,
            f"{o_in.id}.distance_from_ref",
        )
        width_m = _resolve_scalar_m(
            o_in.width_m,
            o_in.width_units,
            cal.meters_per_unit,
            f"{o_in.id}.width",
        )
        openings.append(
            Opening(
                id=o_in.id,
                opening_type=o_in.opening_type,
                segment_id=o_in.segment_id,
                reference_vertex_id=o_in.reference_vertex_id,
                distance_from_ref_m=dist_m,
                width_m=width_m,
                height_m=o_in.height_m,
                sill_height_m=o_in.sill_height_m,
                swing_direction=o_in.swing_direction,
                wall_id=o_in.wall_id,
                connects_room_ids=o_in.connects_room_ids,
                source=source,
                status=VerificationStatus.UNVERIFIED,
            )
        )

    rooms = tuple(
        Room(
            id=r_in.id,
            name=r_in.name,
            vertex_ids=r_in.vertex_ids,
            height_m=r_in.height_m,
            height_source=r_in.height_source if r_in.height_m is not None else None,
            height_status=(
                VerificationStatus.UNKNOWN
                if r_in.height_m is None
                else (
                    VerificationStatus.UNVERIFIED
                    if r_in.height_source is None
                    else r_in.height_status
                )
            ),
        )
        for r_in in spec.rooms
    )

    return Apartment(
        schema_version="1.2",
        project_id=spec.project_id,
        name=spec.name,
        units="m",
        state=spec.state,
        vertices=tuple(vertices),
        boundary_segments=segments,
        rooms=rooms,
        walls=walls,
        openings=tuple(openings),
        underlay=underlay,
    )


def load_vectorization_input_json(path: Path) -> VectorizationInput:
    """Load and validate a VectorizationInput JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return VectorizationInput.model_validate(data)
