"""Typed SVG render scene DTO and shared deterministic render-geometry helpers (v0.4 – TASK 004A).

Coordinate contract (single Y-axis inversion):
- Internal model space (`*_m`): right-handed local Cartesian meters (X right, Y up).
- Scene SVG viewport space (`*_svg`): screen/SVG viewport coordinates (X right, Y down)
  at `SCENE_PX_PER_METER = 100.0` px/m.
- Y-axis inversion happens ONCE inside `_make_model_to_svg()` and is exposed explicitly
  via `SceneTransformParams` so clients map pointer coordinates back to model meters
  without duplicating geometric calculations or double-inverting Y.
- Zero Shapely types are exposed in the public DTO contract.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer

from scan2plan.calibration import underlay_to_model
from scan2plan.dxf_export import DRAFT_NOTICE
from scan2plan.dxf_import import DxfImportError, extract_dxf_segments
from scan2plan.geometry import (
    GeometryError,
    OpeningGeometry,
    RoomPolygon,
    build_room_polygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_distance,
    calculate_opening_geometry,
    compute_segment_outward_normal,
    format_pl_number,
    get_room_boundary_segments,
    map_segments_to_rooms,
    resolve_door_hinge_and_latch,
)
from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    ApartmentState,
    MeasurementSource,
    NonBlankStr,
    OpeningType,
    PointUV,
    StructuralType,
    SwingDirection,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
    ValidationIssue,
    ValidationReport,
    VerificationStatus,
)
from scan2plan.validation import validate_apartment

SCENE_PX_PER_METER: float = 100.0
SCENE_MARGIN_X_PX: float = 125.0
SCENE_MARGIN_Y_PX: float = 130.0
ARCHIVAL_UNDERLAY_NOTICE: str = "PODKŁAD ARCHIWALNY – DO WERYFIKACJI TERENOWEJ"


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"Wartość logiczna (bool) nie jest dozwolona jako pole liczbowe: {value!r}")
    return value


def _require_finite_float(value: float) -> float:
    if isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"Wartość współrzędnej/wymiaru musi być skończoną liczbą: {value!r}")
    return float(value)


def _require_non_negative_int(value: int) -> int:
    if isinstance(value, bool) or value < 0:
        raise ValueError(f"Numer rewizji sceny musi być nieujemną liczbą całkowitą: {value!r}")
    return int(value)


def _freeze_issue_mapping(
    value: Mapping[str, tuple[ValidationIssue, ...]],
) -> Mapping[str, tuple[ValidationIssue, ...]]:
    return MappingProxyType({str(k): tuple(v) for k, v in value.items()})


SceneFloat = Annotated[float, BeforeValidator(_reject_bool), AfterValidator(_require_finite_float)]
SceneRevisionInt = Annotated[int, BeforeValidator(_reject_bool), AfterValidator(_require_non_negative_int)]
FrozenIssueMapping = Annotated[
    Mapping[str, tuple[ValidationIssue, ...]],
    AfterValidator(_freeze_issue_mapping),
    PlainSerializer(
        lambda m: {k: [issue.model_dump() for issue in v] for k, v in m.items()},
        return_type=dict[str, list[dict[str, object]]],
    ),
]


# ---------------------------------------------------------------------------
# Shared pure render-geometry helpers (reused by svg_export.py to avoid drift)
# ---------------------------------------------------------------------------

def readable_text_angle_deg(dx_svg: float, dy_svg: float) -> float:
    """Return an SVG rotation angle in (-90, 90] so dimension text is never upside down."""
    angle = math.degrees(math.atan2(dy_svg, dx_svg))
    if angle > 90.0:
        angle -= 180.0
    elif angle <= -90.0:
        angle += 180.0
    return angle


def door_swing_cardinal_points(
    hinge: Point2D,
    latch: Point2D,
    swing_n: tuple[float, float],
    width_m: float,
) -> list[tuple[float, float]]:
    """Return tip plus any cardinal extrema (0/90/180/270 deg) crossed by a <=180 deg door arc."""
    tip_x = hinge.x + swing_n[0] * width_m
    tip_y = hinge.y + swing_n[1] * width_m
    pts = [(tip_x, tip_y)]
    two_pi = 2.0 * math.pi
    a1 = math.atan2(latch.y - hinge.y, latch.x - hinge.x) % two_pi
    a2 = math.atan2(tip_y - hinge.y, tip_x - hinge.x) % two_pi
    ccw_span = (a2 - a1) % two_pi
    if ccw_span <= math.pi:
        start, span = a1, ccw_span
    else:
        start, span = a2, (a1 - a2) % two_pi
    for theta in (0.0, 0.5 * math.pi, math.pi, 1.5 * math.pi):
        if (theta - start) % two_pi <= span + 1e-12:
            pts.append((hinge.x + math.cos(theta) * width_m, hinge.y + math.sin(theta) * width_m))
    return pts


def compute_apartment_bounds(
    apartment: Apartment,
    *,
    allow_partial: bool = False,
) -> tuple[float, float, float, float]:
    """Compute Cartesian bounds (min_x, min_y, max_x, max_y) in meters including walls and door swings."""
    xs: list[float] = []
    ys: list[float] = []
    vertex_map = {v.id: v for v in apartment.vertices}

    for room in apartment.rooms:
        for vid in room.vertex_ids:
            v = vertex_map.get(vid)
            if v is None:
                if allow_partial:
                    continue
                raise GeometryError(f"Brak narożnika '{vid}' dla pomieszczenia '{room.id}'.")
            if math.isfinite(v.x) and math.isfinite(v.y):
                xs.append(v.x)
                ys.append(v.y)

    if allow_partial and not xs:
        for v in apartment.vertices:
            if math.isfinite(v.x) and math.isfinite(v.y):
                xs.append(v.x)
                ys.append(v.y)

    for wall in apartment.walls:
        try:
            wgeom = build_wall_geometry(apartment, wall)
        except GeometryError:
            if allow_partial:
                continue
            raise
        if wgeom.polygon_coordinates:
            for x, y in wgeom.polygon_coordinates:
                if math.isfinite(x) and math.isfinite(y):
                    xs.append(x)
                    ys.append(y)

    for op in apartment.openings:
        if op.opening_type == OpeningType.DOOR:
            try:
                ogeom = calculate_opening_geometry(apartment, op)
                hinge_info = resolve_door_hinge_and_latch(ogeom)
            except GeometryError:
                if allow_partial:
                    continue
                raise
            if hinge_info is not None:
                hinge, latch, swing_n = hinge_info
                for px, py in door_swing_cardinal_points(hinge, latch, swing_n, ogeom.width_m):
                    if math.isfinite(px) and math.isfinite(py):
                        xs.append(px)
                        ys.append(py)

    if not xs or not ys:
        raise GeometryError("Nie można wyznaczyć zakresu sceny – brak skończonych współrzędnych.")
    return min(xs), min(ys), max(xs), max(ys)


def compute_underlay_svg_matrix(
    underlay: UnderlayReference,
    to_svg: Callable[[float, float], tuple[float, float]],
) -> tuple[float, float, float, float, float, float]:
    """Compute exact SVG affine matrix (a, b, c, d, e, f) mapping underlay (u, v) pixels to SVG coords."""
    cal = underlay.calibration
    if cal is None:
        raise GeometryError(f"Podkład '{underlay.id}' nie posiada kalibracji.")
    om = underlay_to_model(PointUV(u=0.0, v=0.0), cal)
    um = underlay_to_model(PointUV(u=1.0, v=0.0), cal)
    vm = underlay_to_model(PointUV(u=0.0, v=1.0), cal)
    o_pt = to_svg(om.x, om.y)
    u_pt = to_svg(um.x, um.y)
    v_pt = to_svg(vm.x, vm.y)
    a = u_pt[0] - o_pt[0]
    b = u_pt[1] - o_pt[1]
    c = v_pt[0] - o_pt[0]
    d = v_pt[1] - o_pt[1]
    return a, b, c, d, o_pt[0], o_pt[1]


def compute_door_swing_svg(
    ogeom: OpeningGeometry,
    to_svg: Callable[[float, float], tuple[float, float]],
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], int, str] | None:
    """Compute door (hinge_svg, latch_svg, tip_svg, sweep_flag, svg_arc_path) in SVG Y-down space."""
    hinge_info = resolve_door_hinge_and_latch(ogeom)
    if hinge_info is None:
        return None
    hinge_m, latch_m, swing_n = hinge_info
    hinge = to_svg(hinge_m.x, hinge_m.y)
    latch = to_svg(latch_m.x, latch_m.y)
    tip = to_svg(
        hinge_m.x + swing_n[0] * ogeom.width_m,
        hinge_m.y + swing_n[1] * ogeom.width_m,
    )
    radius_px = math.hypot(latch[0] - hinge[0], latch[1] - hinge[1])
    if radius_px <= 1e-6:
        return None
    v1x, v1y = latch[0] - hinge[0], latch[1] - hinge[1]
    v2x, v2y = tip[0] - hinge[0], tip[1] - hinge[1]
    sweep = 1 if (v1x * v2y - v1y * v2x) > 0.0 else 0
    arc_path = (
        f"M {latch[0]:.2f} {latch[1]:.2f} "
        f"A {radius_px:.2f} {radius_px:.2f} 0 0 {sweep} "
        f"{tip[0]:.2f} {tip[1]:.2f}"
    )
    return hinge, latch, tip, sweep, arc_path


# ---------------------------------------------------------------------------
# Typed SceneDTO models (immutable, strict, finite floats, zero Shapely)
# ---------------------------------------------------------------------------

class ScenePoint(BaseModel):
    """Immutable 2D point in either model meters or SVG viewport pixels."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    x: SceneFloat
    y: SceneFloat


class SceneBounds(BaseModel):
    """Axis-aligned bounding box in model meters."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    min_x: SceneFloat
    min_y: SceneFloat
    max_x: SceneFloat
    max_y: SceneFloat


class SceneViewBox(BaseModel):
    """SVG viewBox rectangle."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    x: SceneFloat
    y: SceneFloat
    width: SceneFloat
    height: SceneFloat


class SceneTransformParams(BaseModel):
    """Exact parameters for converting between model meters (Y up) and SVG scene coords (Y down).

    Forward mapping:
        x_svg = margin_x_px + (x_m - min_x_m) * scale_px_per_meter
        y_svg = margin_y_px + (max_y_m - y_m) * scale_px_per_meter
    Inverse mapping:
        x_m = min_x_m + (x_svg - margin_x_px) / scale_px_per_meter
        y_m = max_y_m - (y_svg - margin_y_px) / scale_px_per_meter
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    min_x_m: SceneFloat
    max_y_m: SceneFloat
    margin_x_px: SceneFloat
    margin_y_px: SceneFloat
    scale_px_per_meter: SceneFloat


class SceneRoom(BaseModel):
    """Renderable room polygon, label anchor, metrics, and validation tags."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: NonBlankStr
    data_room_id: NonBlankStr
    name: NonBlankStr
    vertex_ids: tuple[NonBlankStr, ...]
    polygon_m: tuple[ScenePoint, ...]
    polygon_svg: tuple[ScenePoint, ...]
    label_point_m: ScenePoint | None = None
    label_point_svg: ScenePoint | None = None
    area_m2: SceneFloat | None = None
    area_label_pl: str | None = None
    perimeter_m: SceneFloat | None = None
    height_m: SceneFloat | None = None
    height_source: MeasurementSource | None = None
    height_status: VerificationStatus = VerificationStatus.UNVERIFIED
    volume_m3: SceneFloat | None = None
    gross_wall_surface_m2: SceneFloat | None = None
    net_wall_surface_m2: SceneFloat | None = None
    warning_codes: tuple[str, ...] = ()


class SceneWall(BaseModel):
    """Renderable physical wall polygon, optional centerline axis, and metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: NonBlankStr
    data_wall_id: NonBlankStr
    face_segment_ids: tuple[NonBlankStr, ...]
    structural_type: StructuralType
    thickness_m: SceneFloat | None = None
    measured_gap_m: SceneFloat | None = None
    source: MeasurementSource
    status: VerificationStatus
    is_shared_wall: bool
    polygon_m: tuple[ScenePoint, ...] | None = None
    polygon_svg: tuple[ScenePoint, ...] | None = None
    axis_start_m: ScenePoint | None = None
    axis_end_m: ScenePoint | None = None
    axis_start_svg: ScenePoint | None = None
    axis_end_svg: ScenePoint | None = None
    warning_codes: tuple[str, ...] = ()


class SceneSegment(BaseModel):
    """Renderable internal room boundary segment (wall face)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: NonBlankStr
    data_segment_id: NonBlankStr
    start_vertex_id: NonBlankStr
    end_vertex_id: NonBlankStr
    start_m: ScenePoint
    end_m: ScenePoint
    start_svg: ScenePoint
    end_svg: ScenePoint
    length_m: SceneFloat
    length_label_pl: str
    angle_deg: SceneFloat
    structural_type: StructuralType
    thickness_m: SceneFloat | None = None
    source: MeasurementSource | None = None
    status: VerificationStatus
    room_ids: tuple[str, ...] = ()
    wall_id: str | None = None
    warning_codes: tuple[str, ...] = ()


class SceneOpening(BaseModel):
    """Renderable architectural opening (door, window, passage) with SVG swing/cutout geometry."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: NonBlankStr
    opening_type: OpeningType
    data_opening_id: NonBlankStr
    data_door_id: NonBlankStr | None = None
    data_window_id: NonBlankStr | None = None
    segment_id: NonBlankStr
    wall_id: str | None = None
    reference_vertex_id: NonBlankStr
    distance_from_ref_m: SceneFloat
    width_m: SceneFloat
    height_m: SceneFloat | None = None
    sill_height_m: SceneFloat | None = None
    swing_direction: SwingDirection
    source: MeasurementSource
    status: VerificationStatus
    start_m: ScenePoint | None = None
    end_m: ScenePoint | None = None
    start_svg: ScenePoint | None = None
    end_svg: ScenePoint | None = None
    opposite_start_svg: ScenePoint | None = None
    opposite_end_svg: ScenePoint | None = None
    cutout_polygon_svg: tuple[ScenePoint, ...] | None = None
    door_hinge_svg: ScenePoint | None = None
    door_latch_svg: ScenePoint | None = None
    door_leaf_tip_svg: ScenePoint | None = None
    door_arc_path_svg: str | None = None
    warning_codes: tuple[str, ...] = ()


class SceneVertex(BaseModel):
    """Renderable room corner vertex with stable identifier and provenance."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: NonBlankStr
    data_vertex_id: NonBlankStr
    x_m: SceneFloat
    y_m: SceneFloat
    x_svg: SceneFloat
    y_svg: SceneFloat
    source: MeasurementSource
    status: VerificationStatus
    uncertainty_m: SceneFloat | None = None
    connected_segment_ids: tuple[str, ...] = ()
    warning_codes: tuple[str, ...] = ()


class SceneDimension(BaseModel):
    """Precomputed technical dimension line and rotated Polish label in SVG coordinates."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    segment_id: NonBlankStr
    start_svg: ScenePoint
    end_svg: ScenePoint
    ext_start_a_svg: ScenePoint | None = None
    ext_start_b_svg: ScenePoint | None = None
    ext_end_a_svg: ScenePoint | None = None
    ext_end_b_svg: ScenePoint | None = None
    draw_extension_lines: bool
    label_x_svg: SceneFloat
    label_y_svg: SceneFloat
    label_angle_deg: SceneFloat
    length_m: SceneFloat
    label_text_pl: str


class SceneControlCheck(BaseModel):
    """Calibration control check line in SVG coordinates."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    measurement_id: NonBlankStr
    start_svg: ScenePoint
    end_svg: ScenePoint
    discrepancy_m: SceneFloat
    within_tolerance: bool
    label_text_pl: str


class SceneDxfSegment(BaseModel):
    """Calibrated DXF underlay line segment in SVG coordinates."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    layer: str
    start_svg: ScenePoint
    end_svg: ScenePoint


class SceneUnderlay(BaseModel):
    """Archival underlay metadata and precomputed SVG transform for interactive rendering."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: NonBlankStr
    source_format: UnderlayFormat
    source_path: NonBlankStr
    render_image_path: str | None = None
    coordinate_space: UnderlayCoordinateSpace
    width_units: SceneFloat
    height_units: SceneFloat
    calibrated: bool
    calibration_status: VerificationStatus | None = None
    anisotropy_suspected: bool = False
    svg_matrix: tuple[SceneFloat, SceneFloat, SceneFloat, SceneFloat, SceneFloat, SceneFloat] | None = None
    dxf_segments_svg: tuple[SceneDxfSegment, ...] = ()
    calibration_ref_a_svg: ScenePoint | None = None
    calibration_ref_b_svg: ScenePoint | None = None
    control_checks: tuple[SceneControlCheck, ...] = ()
    archival_notice: str = ARCHIVAL_UNDERLAY_NOTICE


class SceneDTO(BaseModel):
    """Complete deterministic render scene for the v0.4 interactive SVG editor."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        allow_inf_nan=False,
        arbitrary_types_allowed=True,
    )

    project_id: NonBlankStr
    project_name: NonBlankStr
    schema_version: NonBlankStr
    state: ApartmentState
    revision: SceneRevisionInt
    coordinate_system: Literal["svg_y_down"] = "svg_y_down"
    units_model: Literal["m"] = "m"
    scale_px_per_meter: SceneFloat = SCENE_PX_PER_METER
    bounds_m: SceneBounds
    viewbox: SceneViewBox
    transform: SceneTransformParams
    draft_notice: str = DRAFT_NOTICE
    rooms: tuple[SceneRoom, ...]
    walls: tuple[SceneWall, ...]
    segments: tuple[SceneSegment, ...]
    openings: tuple[SceneOpening, ...]
    vertices: tuple[SceneVertex, ...]
    dimensions: tuple[SceneDimension, ...]
    underlay: SceneUnderlay | None = None
    metrics: ApartmentMetrics | None = None
    validation: ValidationReport
    warnings_by_element: FrozenIssueMapping = Field(default_factory=dict)


def _resolve_dxf_underlay_path(
    raw_path: str,
    base_dir: Path | None,
    allowed_root: Path | None,
) -> Path | None:
    path = Path(raw_path)
    if path.is_absolute():
        chosen = path
    elif base_dir is not None and (base_dir / path).exists():
        chosen = base_dir / path
    elif path.exists():
        chosen = path
    else:
        return None
    if allowed_root is not None and not chosen.resolve().is_relative_to(allowed_root.resolve()):
        return None
    return chosen if chosen.is_file() else None


def _build_scene_underlay(
    underlay: UnderlayReference,
    to_svg: Callable[[float, float], tuple[float, float]],
    *,
    base_dir: Path | None,
    allowed_root: Path | None,
) -> SceneUnderlay:
    cal = underlay.calibration
    if cal is None:
        return SceneUnderlay(
            id=underlay.id,
            source_format=underlay.source_format,
            source_path=underlay.source_path,
            render_image_path=underlay.render_image_path,
            coordinate_space=underlay.coordinate_space,
            width_units=underlay.width_units,
            height_units=underlay.height_units,
            calibrated=False,
        )

    svg_matrix: tuple[float, float, float, float, float, float] | None = None
    dxf_segments: list[SceneDxfSegment] = []

    if cal.coordinate_space == UnderlayCoordinateSpace.IMAGE_PX:
        svg_matrix = compute_underlay_svg_matrix(underlay, to_svg)
    elif underlay.source_format == UnderlayFormat.DXF:
        dxf_path = _resolve_dxf_underlay_path(underlay.source_path, base_dir, allowed_root)
        if dxf_path is not None:
            try:
                raw_segs = extract_dxf_segments(dxf_path, layer_filter=underlay.dxf_layer_filter)
                for seg in raw_segs:
                    pm1 = underlay_to_model(seg.start, cal)
                    pm2 = underlay_to_model(seg.end, cal)
                    p1 = to_svg(pm1.x, pm1.y)
                    p2 = to_svg(pm2.x, pm2.y)
                    dxf_segments.append(
                        SceneDxfSegment(
                            layer=seg.layer,
                            start_svg=ScenePoint(x=p1[0], y=p1[1]),
                            end_svg=ScenePoint(x=p2[0], y=p2[1]),
                        )
                    )
            except (DxfImportError, OSError, ValueError):
                dxf_segments = []

    ref_a_m = underlay_to_model(cal.reference_point_a, cal)
    ref_b_m = underlay_to_model(cal.reference_point_b, cal)
    ref_a_svg = to_svg(ref_a_m.x, ref_a_m.y)
    ref_b_svg = to_svg(ref_b_m.x, ref_b_m.y)

    checks: list[SceneControlCheck] = []
    for chk in cal.control_checks:
        ca_m = underlay_to_model(chk.point_a, cal)
        cb_m = underlay_to_model(chk.point_b, cal)
        ca = to_svg(ca_m.x, ca_m.y)
        cb = to_svg(cb_m.x, cb_m.y)
        checks.append(
            SceneControlCheck(
                measurement_id=chk.measurement_id,
                start_svg=ScenePoint(x=ca[0], y=ca[1]),
                end_svg=ScenePoint(x=cb[0], y=cb[1]),
                discrepancy_m=chk.discrepancy_m,
                within_tolerance=chk.within_tolerance,
                label_text_pl=f"{chk.measurement_id}: Δ={format_pl_number(chk.discrepancy_m * 1000.0, 1)} mm",
            )
        )

    return SceneUnderlay(
        id=underlay.id,
        source_format=underlay.source_format,
        source_path=underlay.source_path,
        render_image_path=underlay.render_image_path,
        coordinate_space=underlay.coordinate_space,
        width_units=underlay.width_units,
        height_units=underlay.height_units,
        calibrated=True,
        calibration_status=cal.status,
        anisotropy_suspected=cal.anisotropy_suspected,
        svg_matrix=svg_matrix,
        dxf_segments_svg=tuple(dxf_segments),
        calibration_ref_a_svg=ScenePoint(x=ref_a_svg[0], y=ref_a_svg[1]),
        calibration_ref_b_svg=ScenePoint(x=ref_b_svg[0], y=ref_b_svg[1]),
        control_checks=tuple(checks),
    )


def build_scene(
    apartment: Apartment,
    *,
    revision: int = 0,
    validation_report: ValidationReport | None = None,
    allow_invalid: bool = False,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> SceneDTO:
    """Build a deterministic, fully typed SceneDTO in SVG Y-down viewport coordinates.

    When `allow_invalid=True` and the apartment fails validation, metrics are omitted
    (`metrics=None`) and invalid derived primitives are skipped safely without crashing.
    """
    report = validation_report if validation_report is not None else validate_apartment(apartment)
    if not report.is_valid and not allow_invalid:
        raise GeometryError(
            "Nie można zbudować sceny dla nieprawidłowego modelu bez flagi allow_invalid=True."
        )

    issues_by_elem: dict[str, list[ValidationIssue]] = {}
    for issue in report.issues:
        if issue.affected_element_id:
            issues_by_elem.setdefault(issue.affected_element_id, []).append(issue)

    def _warn_codes(elem_id: str) -> tuple[str, ...]:
        return tuple(i.code for i in issues_by_elem.get(elem_id, ()))

    min_x, min_y, max_x, max_y = compute_apartment_bounds(
        apartment, allow_partial=not report.is_valid
    )
    span_x = max(max_x - min_x, 0.5)
    span_y = max(max_y - min_y, 0.5)
    margin_x = SCENE_MARGIN_X_PX
    margin_y = SCENE_MARGIN_Y_PX
    footer_h = 115.0
    total_w = span_x * SCENE_PX_PER_METER + 2.0 * margin_x
    total_h = margin_y + span_y * SCENE_PX_PER_METER + footer_h

    def to_svg(x_m: float, y_m: float) -> tuple[float, float]:
        sx = margin_x + (x_m - min_x) * SCENE_PX_PER_METER
        sy = margin_y + (max_y - y_m) * SCENE_PX_PER_METER
        return sx, sy

    metrics: ApartmentMetrics | None = None
    if report.is_valid:
        metrics = calculate_apartment_metrics(apartment)
    room_metrics_map = {rm.room_id: rm for rm in metrics.rooms} if metrics is not None else {}

    vertex_map = {v.id: v for v in apartment.vertices}
    seg_to_rooms = map_segments_to_rooms(apartment)
    seg_to_wall: dict[str, str] = {}
    shared_wall_seg_ids: set[str] = set()
    ext_wall_thickness_by_seg: dict[str, float] = {}
    for wall in apartment.walls:
        for sid in wall.face_segment_ids:
            seg_to_wall.setdefault(sid, wall.id)
        if len(wall.face_segment_ids) == 2:
            shared_wall_seg_ids.update(wall.face_segment_ids)
        elif (
            len(wall.face_segment_ids) == 1
            and wall.thickness_m is not None
            and math.isfinite(wall.thickness_m)
            and wall.thickness_m > 0.0
        ):
            ext_wall_thickness_by_seg[wall.face_segment_ids[0]] = wall.thickness_m

    # Rooms
    room_polygons: dict[str, RoomPolygon] = {}
    scene_rooms: list[SceneRoom] = []
    for room in apartment.rooms:
        poly: RoomPolygon | None = None
        if report.is_valid:
            poly = build_room_polygon(room, vertex_map)
            room_polygons[room.id] = poly
        else:
            try:
                poly = build_room_polygon(room, vertex_map)
                room_polygons[room.id] = poly
            except GeometryError:
                poly = None

        if poly is not None:
            coords_m = tuple(ScenePoint(x=x, y=y) for x, y in poly.coordinates)
            coords_svg = tuple(ScenePoint(x=to_svg(x, y)[0], y=to_svg(x, y)[1]) for x, y in poly.coordinates)
            lp_m = ScenePoint(x=poly.label_point.x, y=poly.label_point.y)
            lx, ly = to_svg(poly.label_point.x, poly.label_point.y)
            lp_svg: ScenePoint | None = ScenePoint(x=lx, y=ly)
        else:
            raw_pts = [
                (vertex_map[vid].x, vertex_map[vid].y)
                for vid in room.vertex_ids
                if vid in vertex_map and math.isfinite(vertex_map[vid].x) and math.isfinite(vertex_map[vid].y)
            ]
            coords_m = tuple(ScenePoint(x=x, y=y) for x, y in raw_pts)
            coords_svg = tuple(ScenePoint(x=to_svg(x, y)[0], y=to_svg(x, y)[1]) for x, y in raw_pts)
            lp_m = None
            lp_svg = None

        rm = room_metrics_map.get(room.id)
        scene_rooms.append(
            SceneRoom(
                id=room.id,
                data_room_id=room.id,
                name=room.name,
                vertex_ids=room.vertex_ids,
                polygon_m=coords_m,
                polygon_svg=coords_svg,
                label_point_m=lp_m,
                label_point_svg=lp_svg,
                area_m2=rm.area_m2 if rm is not None else None,
                area_label_pl=f"{format_pl_number(rm.area_m2)} m²" if rm is not None else None,
                perimeter_m=rm.perimeter_m if rm is not None else None,
                height_m=room.height_m if (room.height_m is not None and math.isfinite(room.height_m)) else None,
                height_source=room.height_source,
                height_status=room.height_status,
                volume_m3=rm.volume_m3 if rm is not None else None,
                gross_wall_surface_m2=rm.gross_wall_surface_m2 if rm is not None else None,
                net_wall_surface_m2=rm.net_wall_surface_m2 if rm is not None else None,
                warning_codes=_warn_codes(room.id),
            )
        )

    # Walls
    scene_walls: list[SceneWall] = []
    for wall in apartment.walls:
        wgeom = None
        try:
            wgeom = build_wall_geometry(apartment, wall)
        except GeometryError:
            wgeom = None

        owning_room_ids: set[str] = set()
        for sid in wall.face_segment_ids:
            for r in seg_to_rooms.get(sid, []):
                owning_room_ids.add(r.id)

        poly_m: tuple[ScenePoint, ...] | None = None
        poly_svg: tuple[ScenePoint, ...] | None = None
        ax_s_m: ScenePoint | None = None
        ax_e_m: ScenePoint | None = None
        ax_s_svg: ScenePoint | None = None
        ax_e_svg: ScenePoint | None = None
        measured_gap: float | None = None

        if wgeom is not None:
            if wgeom.measured_gap_m is not None and math.isfinite(wgeom.measured_gap_m):
                measured_gap = wgeom.measured_gap_m
            if wgeom.polygon_coordinates is not None and all(
                math.isfinite(x) and math.isfinite(y) for x, y in wgeom.polygon_coordinates
            ):
                poly_m = tuple(ScenePoint(x=x, y=y) for x, y in wgeom.polygon_coordinates)
                poly_svg = tuple(
                    ScenePoint(x=to_svg(x, y)[0], y=to_svg(x, y)[1])
                    for x, y in wgeom.polygon_coordinates
                )
            if (
                wgeom.axis_start is not None
                and wgeom.axis_end is not None
                and math.isfinite(wgeom.axis_start.x)
                and math.isfinite(wgeom.axis_start.y)
                and math.isfinite(wgeom.axis_end.x)
                and math.isfinite(wgeom.axis_end.y)
            ):
                ax_s_m = ScenePoint(x=wgeom.axis_start.x, y=wgeom.axis_start.y)
                ax_e_m = ScenePoint(x=wgeom.axis_end.x, y=wgeom.axis_end.y)
                s_svg = to_svg(wgeom.axis_start.x, wgeom.axis_start.y)
                e_svg = to_svg(wgeom.axis_end.x, wgeom.axis_end.y)
                ax_s_svg = ScenePoint(x=s_svg[0], y=s_svg[1])
                ax_e_svg = ScenePoint(x=e_svg[0], y=e_svg[1])

        scene_walls.append(
            SceneWall(
                id=wall.id,
                data_wall_id=wall.id,
                face_segment_ids=wall.face_segment_ids,
                structural_type=wall.structural_type,
                thickness_m=wall.thickness_m if (wall.thickness_m is not None and math.isfinite(wall.thickness_m)) else None,
                measured_gap_m=measured_gap,
                source=wall.source,
                status=wall.status,
                is_shared_wall=len(wall.face_segment_ids) == 2 and len(owning_room_ids) == 2,
                polygon_m=poly_m,
                polygon_svg=poly_svg,
                axis_start_m=ax_s_m,
                axis_end_m=ax_e_m,
                axis_start_svg=ax_s_svg,
                axis_end_svg=ax_e_svg,
                warning_codes=_warn_codes(wall.id),
            )
        )

    # Segments & connected vertex map
    connected_by_vertex: dict[str, list[str]] = {v.id: [] for v in apartment.vertices}
    scene_segments: list[SceneSegment] = []
    for seg in apartment.boundary_segments:
        if seg.start_vertex_id in connected_by_vertex:
            connected_by_vertex[seg.start_vertex_id].append(seg.id)
        if seg.end_vertex_id in connected_by_vertex and seg.end_vertex_id != seg.start_vertex_id:
            connected_by_vertex[seg.end_vertex_id].append(seg.id)
        vs = vertex_map.get(seg.start_vertex_id)
        ve = vertex_map.get(seg.end_vertex_id)
        if vs is None or ve is None:
            continue
        if not (math.isfinite(vs.x) and math.isfinite(vs.y) and math.isfinite(ve.x) and math.isfinite(ve.y)):
            continue
        seg_len = math.hypot(ve.x - vs.x, ve.y - vs.y)
        angle_deg = math.degrees(math.atan2(ve.y - vs.y, ve.x - vs.x)) % 360.0
        s1 = to_svg(vs.x, vs.y)
        s2 = to_svg(ve.x, ve.y)
        scene_segments.append(
            SceneSegment(
                id=seg.id,
                data_segment_id=seg.id,
                start_vertex_id=seg.start_vertex_id,
                end_vertex_id=seg.end_vertex_id,
                start_m=ScenePoint(x=vs.x, y=vs.y),
                end_m=ScenePoint(x=ve.x, y=ve.y),
                start_svg=ScenePoint(x=s1[0], y=s1[1]),
                end_svg=ScenePoint(x=s2[0], y=s2[1]),
                length_m=seg_len,
                length_label_pl=f"{format_pl_number(seg_len)} m",
                angle_deg=angle_deg,
                structural_type=seg.structural_type,
                thickness_m=seg.thickness_m if (seg.thickness_m is not None and math.isfinite(seg.thickness_m)) else None,
                source=seg.source,
                status=seg.status,
                room_ids=tuple(r.id for r in seg_to_rooms.get(seg.id, [])),
                wall_id=seg_to_wall.get(seg.id),
                warning_codes=_warn_codes(seg.id),
            )
        )

    # Openings
    scene_openings: list[SceneOpening] = []
    for op in apartment.openings:
        ogeom: OpeningGeometry | None = None
        try:
            ogeom = calculate_opening_geometry(apartment, op)
        except GeometryError:
            ogeom = None

        start_m: ScenePoint | None = None
        end_m: ScenePoint | None = None
        start_svg: ScenePoint | None = None
        end_svg: ScenePoint | None = None
        opp_start_svg: ScenePoint | None = None
        opp_end_svg: ScenePoint | None = None
        cutout_svg: tuple[ScenePoint, ...] | None = None
        door_hinge_svg: ScenePoint | None = None
        door_latch_svg: ScenePoint | None = None
        door_tip_svg: ScenePoint | None = None
        door_arc_svg: str | None = None

        if ogeom is not None:
            start_m = ScenePoint(x=ogeom.start_point.x, y=ogeom.start_point.y)
            end_m = ScenePoint(x=ogeom.end_point.x, y=ogeom.end_point.y)
            sx1, sy1 = to_svg(ogeom.start_point.x, ogeom.start_point.y)
            sx2, sy2 = to_svg(ogeom.end_point.x, ogeom.end_point.y)
            start_svg = ScenePoint(x=sx1, y=sy1)
            end_svg = ScenePoint(x=sx2, y=sy2)

            if ogeom.opposite_start_point is not None and ogeom.opposite_end_point is not None:
                ox1, oy1 = to_svg(ogeom.opposite_start_point.x, ogeom.opposite_start_point.y)
                ox2, oy2 = to_svg(ogeom.opposite_end_point.x, ogeom.opposite_end_point.y)
                opp_start_svg = ScenePoint(x=ox1, y=oy1)
                opp_end_svg = ScenePoint(x=ox2, y=oy2)
                cutout_svg = (
                    ScenePoint(x=sx1, y=sy1),
                    ScenePoint(x=sx2, y=sy2),
                    ScenePoint(x=ox2, y=oy2),
                    ScenePoint(x=ox1, y=oy1),
                )

            if op.opening_type == OpeningType.DOOR:
                swing = compute_door_swing_svg(ogeom, to_svg)
                if swing is not None:
                    hinge, latch, tip, _, arc_path = swing
                    door_hinge_svg = ScenePoint(x=hinge[0], y=hinge[1])
                    door_latch_svg = ScenePoint(x=latch[0], y=latch[1])
                    door_tip_svg = ScenePoint(x=tip[0], y=tip[1])
                    door_arc_svg = arc_path

        scene_openings.append(
            SceneOpening(
                id=op.id,
                opening_type=op.opening_type,
                data_opening_id=op.id,
                data_door_id=op.id if op.opening_type == OpeningType.DOOR else None,
                data_window_id=op.id if op.opening_type == OpeningType.WINDOW else None,
                segment_id=op.segment_id,
                wall_id=op.wall_id or seg_to_wall.get(op.segment_id),
                reference_vertex_id=op.reference_vertex_id,
                distance_from_ref_m=op.distance_from_ref_m if math.isfinite(op.distance_from_ref_m) else 0.0,
                width_m=op.width_m if math.isfinite(op.width_m) else 0.0,
                height_m=op.height_m if (op.height_m is not None and math.isfinite(op.height_m)) else None,
                sill_height_m=op.sill_height_m if (op.sill_height_m is not None and math.isfinite(op.sill_height_m)) else None,
                swing_direction=op.swing_direction,
                source=op.source,
                status=op.status,
                start_m=start_m,
                end_m=end_m,
                start_svg=start_svg,
                end_svg=end_svg,
                opposite_start_svg=opp_start_svg,
                opposite_end_svg=opp_end_svg,
                cutout_polygon_svg=cutout_svg,
                door_hinge_svg=door_hinge_svg,
                door_latch_svg=door_latch_svg,
                door_leaf_tip_svg=door_tip_svg,
                door_arc_path_svg=door_arc_svg,
                warning_codes=_warn_codes(op.id),
            )
        )

    # Vertices
    scene_vertices: list[SceneVertex] = []
    for v in apartment.vertices:
        if not (math.isfinite(v.x) and math.isfinite(v.y)):
            continue
        vx, vy = to_svg(v.x, v.y)
        scene_vertices.append(
            SceneVertex(
                id=v.id,
                data_vertex_id=v.id,
                x_m=v.x,
                y_m=v.y,
                x_svg=vx,
                y_svg=vy,
                source=v.source,
                status=v.status,
                uncertainty_m=v.uncertainty_m if (v.uncertainty_m is not None and math.isfinite(v.uncertainty_m)) else None,
                connected_segment_ids=tuple(connected_by_vertex.get(v.id, ())),
                warning_codes=_warn_codes(v.id),
            )
        )

    # Dimensions (only for rooms with valid polygons)
    scene_dimensions: list[SceneDimension] = []
    dimensioned_segs: set[str] = set()
    for room in apartment.rooms:
        poly = room_polygons.get(room.id)
        if poly is None:
            continue
        try:
            ordered_segs = get_room_boundary_segments(apartment, room)
        except GeometryError:
            continue
        for seg in ordered_segs:
            if seg.id in dimensioned_segs:
                continue
            dimensioned_segs.add(seg.id)
            vs = vertex_map[seg.start_vertex_id]
            ve = vertex_map[seg.end_vertex_id]
            p1 = (vs.x, vs.y)
            p2 = (ve.x, ve.y)
            seg_len_m = calculate_distance(p1, p2)
            out_nx, out_ny = compute_segment_outward_normal(poly, p1, p2)

            if seg.id in shared_wall_seg_ids or len(seg_to_rooms.get(seg.id, [])) > 1:
                offset_m = -0.18
                draw_ext_lines = False
            else:
                ext_t = ext_wall_thickness_by_seg.get(seg.id, 0.0)
                offset_m = ext_t + 0.32
                draw_ext_lines = True

            d1_m = (p1[0] + out_nx * offset_m, p1[1] + out_ny * offset_m)
            d2_m = (p2[0] + out_nx * offset_m, p2[1] + out_ny * offset_m)
            ds1 = to_svg(d1_m[0], d1_m[1])
            ds2 = to_svg(d2_m[0], d2_m[1])
            bs1 = to_svg(p1[0], p1[1])
            bs2 = to_svg(p2[0], p2[1])
            mid_x = (ds1[0] + ds2[0]) * 0.5
            mid_y = (ds1[1] + ds2[1]) * 0.5
            angle_deg = readable_text_angle_deg(ds2[0] - ds1[0], ds2[1] - ds1[1])

            scene_dimensions.append(
                SceneDimension(
                    segment_id=seg.id,
                    start_svg=ScenePoint(x=ds1[0], y=ds1[1]),
                    end_svg=ScenePoint(x=ds2[0], y=ds2[1]),
                    ext_start_a_svg=ScenePoint(x=bs1[0], y=bs1[1]) if draw_ext_lines else None,
                    ext_start_b_svg=ScenePoint(x=ds1[0], y=ds1[1]) if draw_ext_lines else None,
                    ext_end_a_svg=ScenePoint(x=bs2[0], y=bs2[1]) if draw_ext_lines else None,
                    ext_end_b_svg=ScenePoint(x=ds2[0], y=ds2[1]) if draw_ext_lines else None,
                    draw_extension_lines=draw_ext_lines,
                    label_x_svg=mid_x,
                    label_y_svg=mid_y - 4.0,
                    label_angle_deg=angle_deg,
                    length_m=seg_len_m,
                    label_text_pl=f"{format_pl_number(seg_len_m)} m",
                )
            )

    # Optional archival underlay
    scene_underlay: SceneUnderlay | None = None
    if apartment.underlay is not None:
        try:
            scene_underlay = _build_scene_underlay(
                apartment.underlay,
                to_svg,
                base_dir=underlay_base_dir,
                allowed_root=allowed_root,
            )
        except (GeometryError, ValueError):
            scene_underlay = None

    return SceneDTO(
        project_id=apartment.project_id,
        project_name=apartment.name,
        schema_version=apartment.schema_version,
        state=apartment.state,
        revision=revision,
        bounds_m=SceneBounds(min_x=min_x, min_y=min_y, max_x=max_x, max_y=max_y),
        viewbox=SceneViewBox(x=0.0, y=0.0, width=total_w, height=total_h),
        transform=SceneTransformParams(
            min_x_m=min_x,
            max_y_m=max_y,
            margin_x_px=margin_x,
            margin_y_px=margin_y,
            scale_px_per_meter=SCENE_PX_PER_METER,
        ),
        rooms=tuple(scene_rooms),
        walls=tuple(scene_walls),
        segments=tuple(scene_segments),
        openings=tuple(scene_openings),
        vertices=tuple(scene_vertices),
        dimensions=tuple(scene_dimensions),
        underlay=scene_underlay,
        metrics=metrics,
        validation=report,
        warnings_by_element={k: tuple(v) for k, v in issues_by_elem.items()},
    )
