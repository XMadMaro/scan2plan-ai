"""Deterministic differential inventory engine and DiffSceneDTO builder (v0.7 – TASK 007A).

Design guarantees:
- Pure functions: never mutates ``baseline`` or ``target`` ``Apartment`` models.
- Zero Shapely types leaked in public Pydantic DTOs (all polygons exported as ``PolygonShape2D`` /
  ``ScenePoint`` tuples).
- Validation gate: any ``ERROR`` in either input apartment raises ``DiffBlockedError``.
- Two-stage deterministic matching:
  1. Exact ``id`` match.
  2. Symmetric Euclidean-invariant geometric matching sorted by
     ``(-round(score, 9), min(b_id, t_id), max(b_id, t_id), b_id, t_id)``,
     with explicit ``matched_by="geometry"``.
- Missing measurements stay ``None`` (never coerced to ``0.0``): if a metric is ``None`` in either
  state, its delta is ``None``.
- Single Y-axis inversion (``svg_y_down``) in ``build_diff_scene()`` with shared bounds across both
  states so demolition, new-elements, and combined views align identically.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from shapely.geometry import LineString, Point
from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry

from scan2plan.dxf_export import DRAFT_NOTICE
from scan2plan.geometry import (
    AREA_EPSILON,
    LENGTH_EPSILON,
    build_room_polygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_opening_geometry,
    format_pl_number,
)
from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    ApartmentState,
    MeasurementSource,
    NonBlankStr,
    Opening,
    OpeningType,
    Point2D,
    Room,
    RoomMetrics,
    StructuralType,
    SwingDirection,
    ValidationReport,
    VerificationStatus,
    Wall,
)
from scan2plan.scene import (
    SCENE_MARGIN_X_PX,
    SCENE_MARGIN_Y_PX,
    SCENE_PX_PER_METER,
    SceneBounds,
    ScenePoint,
    SceneTransformParams,
    SceneViewBox,
    _reject_bool,
    compute_apartment_bounds,
)
from scan2plan.validation import report_with_rejected_errors, validate_apartment

# ---------------------------------------------------------------------------
# Public enums & exceptions
# ---------------------------------------------------------------------------


class DiffMode(str, Enum):
    """Matching mode between baseline and target apartments."""

    ID_AND_GEOMETRY = "id_and_geometry"
    ID_ONLY = "id_only"


class DiffViewMode(str, Enum):
    """Visualization mode for demolition, new-elements, or combined diff views."""

    DEMOLITION = "demolition"
    NEW_ELEMENTS = "new_elements"
    COMBINED = "combined"


class MatchMethod(str, Enum):
    """How a baseline/target element pair was matched."""

    ID = "id"
    GEOMETRY = "geometry"
    NONE = "none"


class ChangeKind(str, Enum):
    """Lifecycle diff classification for rooms and walls."""

    UNCHANGED = "unchanged"
    MODIFIED = "modified"
    ADDED = "added"
    REMOVED = "removed"


class OpeningChangeKind(str, Enum):
    """Lifecycle diff classification for doors, windows, and passages."""

    UNCHANGED = "unchanged"
    MODIFIED = "modified"
    ADDED = "added"
    REMOVED = "removed"
    BRICKED_UP = "bricked_up"
    PIERCED = "pierced"


class StructuralWarningSeverity(str, Enum):
    """Severity of a structural safety warning produced by the diff engine."""

    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class DiffBlockedError(ValueError):
    """Raised when one or both input apartments fail validation with ERROR findings."""

    def __init__(
        self,
        message: str,
        *,
        baseline_report: ValidationReport | None = None,
        target_report: ValidationReport | None = None,
    ) -> None:
        self.baseline_report = baseline_report
        self.target_report = target_report
        super().__init__(message)


# ---------------------------------------------------------------------------
# Public Pydantic v2 contracts (zero Shapely types)
# ---------------------------------------------------------------------------


StrictFloat = Annotated[float, BeforeValidator(_reject_bool)]


class DiffOptions(BaseModel):
    """Explicit deterministic thresholds controlling diff matching and sliver filtering."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    mode: DiffMode = DiffMode.ID_AND_GEOMETRY
    tolerance_m: StrictFloat = Field(default=0.01, gt=0.0)
    room_iou_threshold: StrictFloat = Field(default=0.5, gt=0.0, le=1.0)
    wall_angle_tolerance_deg: StrictFloat = Field(default=5.0, gt=0.0, lt=45.0)
    wall_angle_change_tol_deg: StrictFloat = Field(default=0.5, gt=0.0, lt=45.0)
    wall_axis_distance_tol_m: StrictFloat = Field(default=0.25, gt=0.0)
    wall_min_overlap_ratio: StrictFloat = Field(default=0.3, gt=0.0, le=1.0)
    opening_overlap_ratio: StrictFloat = Field(default=0.5, gt=0.0, le=1.0)
    opening_distance_tol_m: StrictFloat = Field(default=0.15, gt=0.0)
    coordinate_frame_shift_warn_m: StrictFloat = Field(default=2.0, gt=0.0)

    @property
    def min_area_m2(self) -> float:
        """Minimum polygon area kept after boolean diff operations (filters tiny slivers)."""
        return max(self.tolerance_m * self.tolerance_m, 1e-6)


class PolygonShape2D(BaseModel):
    """Immutable 2D polygon in Cartesian meters (X right, Y up) with optional interior holes."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    exterior: tuple[Point2D, ...]
    holes: tuple[tuple[Point2D, ...], ...] = ()

    @model_validator(mode="after")
    def _check_min_ring(self) -> PolygonShape2D:
        if len(self.exterior) < 3:
            raise ValueError("Wielokąt wymaga co najmniej 3 wierzchołków obrysu zewnętrznego.")
        for hole in self.holes:
            if len(hole) < 3:
                raise ValueError("Otwór wewnętrzny wielokąta wymaga co najmniej 3 wierzchołków.")
        return self


StrictOptionalFloat = Annotated[float | None, BeforeValidator(_reject_bool)]


class MetricDelta(BaseModel):
    """Numeric delta that strictly propagates ``None`` when either state lacks a value."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    baseline: StrictOptionalFloat = None
    target: StrictOptionalFloat = None
    delta: StrictOptionalFloat = None
    delta_pct: StrictOptionalFloat = None

    @classmethod
    def from_values(cls, baseline: float | None, target: float | None) -> MetricDelta:
        """Build a null-safe delta from two optional measurements (rejects bool)."""
        _reject_bool(baseline)
        _reject_bool(target)
        if baseline is None or target is None:
            return cls(baseline=baseline, target=target, delta=None, delta_pct=None)
        delta = target - baseline
        pct = (delta / baseline * 100.0) if abs(baseline) > 1e-12 else None
        return cls(baseline=baseline, target=target, delta=delta, delta_pct=pct)


class WallGeometryDiff(BaseModel):
    """Exact boolean footprint decomposition of a physical wall comparison."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    retained_polygons_m: tuple[PolygonShape2D, ...] = ()
    demolished_polygons_m: tuple[PolygonShape2D, ...] = ()
    added_polygons_m: tuple[PolygonShape2D, ...] = ()
    retained_area_m2: float | None = None
    demolished_area_m2: float | None = None
    added_area_m2: float | None = None
    demolished_length_m: float = Field(default=0.0, ge=0.0)
    added_length_m: float = Field(default=0.0, ge=0.0)


class RoomDiff(BaseModel):
    """Diff result for one room (or unmatched added/removed room)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    change_kind: ChangeKind
    matched_by: MatchMethod
    baseline_id: str | None = None
    target_id: str | None = None
    baseline_name: str | None = None
    target_name: str | None = None
    iou: float | None = None
    baseline_polygon_m: PolygonShape2D | None = None
    target_polygon_m: PolygonShape2D | None = None
    label_point_m: Point2D | None = None
    baseline_label_point_m: Point2D | None = None
    target_label_point_m: Point2D | None = None
    area_m2: MetricDelta
    perimeter_m: MetricDelta
    height_m: MetricDelta
    volume_m3: MetricDelta
    gross_wall_surface_m2: MetricDelta
    openings_area_m2: MetricDelta
    net_wall_surface_m2: MetricDelta
    baseline_height_source: MeasurementSource | None = None
    target_height_source: MeasurementSource | None = None
    baseline_height_status: VerificationStatus | None = None
    target_height_status: VerificationStatus | None = None
    changed_fields: tuple[str, ...] = ()


class WallDiff(BaseModel):
    """Diff result for one physical wall with exact demolished/added polygons."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    change_kind: ChangeKind
    matched_by: MatchMethod
    baseline_id: str | None = None
    target_id: str | None = None
    baseline_structural_type: StructuralType | None = None
    target_structural_type: StructuralType | None = None
    baseline_status: VerificationStatus | None = None
    target_status: VerificationStatus | None = None
    baseline_source: MeasurementSource | None = None
    target_source: MeasurementSource | None = None
    baseline_axis_start_m: Point2D | None = None
    baseline_axis_end_m: Point2D | None = None
    target_axis_start_m: Point2D | None = None
    target_axis_end_m: Point2D | None = None
    length_m: MetricDelta
    thickness_m: MetricDelta
    measured_gap_m: MetricDelta = Field(default_factory=MetricDelta)
    footprint_area_m2: MetricDelta
    geometry_diff: WallGeometryDiff
    changed_fields: tuple[str, ...] = ()
    structural_warning_codes: tuple[str, ...] = ()


class OpeningDiff(BaseModel):
    """Diff result for one door, window, or passage (distinguishing bricked_up/pierced)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    change_kind: OpeningChangeKind
    matched_by: MatchMethod
    baseline_id: str | None = None
    target_id: str | None = None
    baseline_opening_type: OpeningType | None = None
    target_opening_type: OpeningType | None = None
    baseline_wall_id: str | None = None
    target_wall_id: str | None = None
    baseline_segment_id: str | None = None
    target_segment_id: str | None = None
    baseline_start_m: Point2D | None = None
    baseline_end_m: Point2D | None = None
    target_start_m: Point2D | None = None
    target_end_m: Point2D | None = None
    baseline_swing_direction: SwingDirection | None = None
    target_swing_direction: SwingDirection | None = None
    baseline_status: VerificationStatus | None = None
    target_status: VerificationStatus | None = None
    baseline_source: MeasurementSource | None = None
    target_source: MeasurementSource | None = None
    width_m: MetricDelta
    height_m: MetricDelta
    sill_height_m: MetricDelta
    area_m2: MetricDelta
    changed_fields: tuple[str, ...] = ()
    structural_warning_codes: tuple[str, ...] = ()


class StructuralWarning(BaseModel):
    """Explicit Polish safety warning raised when a change affects load-bearing/unknown walls."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    code: NonBlankStr
    severity: StructuralWarningSeverity
    element_kind: Literal["wall", "opening"]
    element_id: NonBlankStr
    structural_type: StructuralType
    message_pl: NonBlankStr


class DiffSummary(BaseModel):
    """Aggregated counts and null-safe metric totals for an ``ApartmentDiff``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    rooms_unchanged: int = Field(ge=0)
    rooms_modified: int = Field(ge=0)
    rooms_added: int = Field(ge=0)
    rooms_removed: int = Field(ge=0)
    walls_unchanged: int = Field(ge=0)
    walls_modified: int = Field(ge=0)
    walls_added: int = Field(ge=0)
    walls_removed: int = Field(ge=0)
    openings_unchanged: int = Field(ge=0)
    openings_modified: int = Field(ge=0)
    openings_added: int = Field(ge=0)
    openings_removed: int = Field(ge=0)
    openings_bricked_up: int = Field(ge=0)
    openings_pierced: int = Field(ge=0)
    geometry_matched_count: int = Field(ge=0)
    total_floor_area_m2: MetricDelta
    total_volume_m3: MetricDelta
    total_gross_wall_surface_m2: MetricDelta
    total_openings_area_m2: MetricDelta
    total_net_wall_surface_m2: MetricDelta
    total_demolished_wall_area_m2: float | None = None
    total_added_wall_area_m2: float | None = None
    total_demolished_wall_length_m: float = Field(ge=0.0)
    total_added_wall_length_m: float = Field(ge=0.0)
    structural_warning_count: int = Field(ge=0)
    critical_warning_count: int = Field(ge=0)


class ApartmentDiff(BaseModel):
    """Complete deterministic differential inventory report between two valid apartments."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    baseline_project_id: NonBlankStr
    target_project_id: NonBlankStr
    baseline_name: NonBlankStr
    target_name: NonBlankStr
    baseline_state: ApartmentState
    target_state: ApartmentState
    baseline_label: str | None = None
    target_label: str | None = None
    baseline_path: str | None = None
    target_path: str | None = None
    options: DiffOptions
    draft_notice: str = DRAFT_NOTICE
    coordinate_frame_warning: str | None = None
    same_project_id: bool
    summary: DiffSummary
    rooms: tuple[RoomDiff, ...]
    walls: tuple[WallDiff, ...]
    openings: tuple[OpeningDiff, ...]
    structural_warnings: tuple[StructuralWarning, ...]
    baseline_metrics: ApartmentMetrics
    target_metrics: ApartmentMetrics


# ---------------------------------------------------------------------------
# DiffSceneDTO contracts (SVG Y-down, shared across SVG export & React UI)
# ---------------------------------------------------------------------------


DiffHatchPattern = Literal["none", "diagonal_demo", "cross_new", "dashed_mod"]


class DiffLegendItem(BaseModel):
    """Pattern- and color-coded legend item readable in color, grayscale, and color-blindness."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    kind_key: NonBlankStr
    label_pl: NonBlankStr
    stroke_hex: NonBlankStr
    fill_hex: NonBlankStr
    stroke_dasharray: str | None = None
    hatch_pattern: DiffHatchPattern = "none"


class ScenePolygonShape(BaseModel):
    """SVG-space polygon with optional interior hole rings."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    exterior: tuple[ScenePoint, ...]
    holes: tuple[tuple[ScenePoint, ...], ...] = ()


class DiffSceneRoom(BaseModel):
    """Renderable room overlay in a differential view."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    element_id: NonBlankStr
    name: NonBlankStr
    change_kind: ChangeKind
    matched_by: MatchMethod
    polygon_svg: ScenePolygonShape
    label_point_svg: ScenePoint | None = None
    label_pl: NonBlankStr


class DiffSceneWall(BaseModel):
    """Renderable wall fragment (retained, demolished, or added) in SVG Y-down space."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    element_id: NonBlankStr
    change_kind: ChangeKind
    layer_kind: Literal["existing", "demolished", "added"]
    matched_by: MatchMethod
    structural_type: StructuralType
    polygon_svg: ScenePolygonShape | None = None
    axis_start_svg: ScenePoint | None = None
    axis_end_svg: ScenePoint | None = None
    hatch_pattern: DiffHatchPattern = "none"
    has_warning: bool = False


class DiffSceneOpening(BaseModel):
    """Renderable opening diff marker in SVG Y-down space."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    element_id: NonBlankStr
    change_kind: OpeningChangeKind
    matched_by: MatchMethod
    opening_type: OpeningType
    start_svg: ScenePoint
    end_svg: ScenePoint
    label_svg: ScenePoint
    label_pl: NonBlankStr
    has_warning: bool = False


class DiffSceneDTO(BaseModel):
    """Complete deterministic SVG Y-down diff scene shared by SVG export and frontend UI."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    baseline_project_id: NonBlankStr
    target_project_id: NonBlankStr
    baseline_state: ApartmentState
    target_state: ApartmentState
    view_mode: DiffViewMode
    coordinate_system: Literal["svg_y_down"] = "svg_y_down"
    units_model: Literal["m"] = "m"
    scale_px_per_meter: float = SCENE_PX_PER_METER
    bounds_m: SceneBounds
    viewbox: SceneViewBox
    transform: SceneTransformParams
    draft_notice: str = DRAFT_NOTICE
    coordinate_frame_warning: str | None = None
    rooms: tuple[DiffSceneRoom, ...]
    walls: tuple[DiffSceneWall, ...]
    openings: tuple[DiffSceneOpening, ...]
    legend_items: tuple[DiffLegendItem, ...]
    structural_warnings: tuple[StructuralWarning, ...]


# ---------------------------------------------------------------------------
# Internal extraction records (Shapely stays strictly private inside module)
# ---------------------------------------------------------------------------


class _RoomRecord:
    __slots__ = ("label_point", "metrics", "poly", "room", "shape")

    def __init__(
        self,
        room: Room,
        metrics: RoomMetrics,
        poly: ShapelyPolygon,
        shape: PolygonShape2D,
        label_point: Point2D,
    ) -> None:
        self.room = room
        self.metrics = metrics
        self.poly = poly
        self.shape = shape
        self.label_point = label_point


class _WallRecord:
    __slots__ = (
        "angle_deg",
        "area_m2",
        "axis_end",
        "axis_start",
        "dir_x",
        "dir_y",
        "length_m",
        "measured_gap_m",
        "poly",
        "shape",
        "thickness_m",
        "wall",
    )

    def __init__(
        self,
        wall: Wall,
        poly: ShapelyPolygon | None,
        shape: PolygonShape2D | None,
        axis_start: Point2D,
        axis_end: Point2D,
        thickness_m: float | None,
        measured_gap_m: float | None,
        area_m2: float | None,
    ) -> None:
        self.wall = wall
        self.poly = poly
        self.shape = shape
        self.axis_start = axis_start
        self.axis_end = axis_end
        dx = axis_end.x - axis_start.x
        dy = axis_end.y - axis_start.y
        length = math.hypot(dx, dy)
        self.length_m = length
        if length > LENGTH_EPSILON:
            ux, uy = dx / length, dy / length
            # Canonicalize undirected wall direction into [0, 180) degrees.
            if uy < -LENGTH_EPSILON or (abs(uy) <= LENGTH_EPSILON and ux < 0.0):
                ux, uy = -ux, -uy
            self.dir_x = ux
            self.dir_y = uy
            self.angle_deg = math.degrees(math.atan2(uy, ux))
            if self.angle_deg < 0.0:
                self.angle_deg += 180.0
            if self.angle_deg >= 180.0:
                self.angle_deg -= 180.0
        else:
            self.dir_x = 1.0
            self.dir_y = 0.0
            self.angle_deg = 0.0
        self.thickness_m = thickness_m
        self.measured_gap_m = measured_gap_m
        self.area_m2 = area_m2


class _OpeningRecord:
    __slots__ = (
        "area_m2",
        "end_pt",
        "host_wall_id",
        "opening",
        "opposite_end_pt",
        "opposite_start_pt",
        "start_pt",
        "width_m",
    )

    def __init__(
        self,
        opening: Opening,
        host_wall_id: str | None,
        start_pt: Point2D,
        end_pt: Point2D,
        width_m: float,
        area_m2: float | None,
        opposite_start_pt: Point2D | None = None,
        opposite_end_pt: Point2D | None = None,
    ) -> None:
        self.opening = opening
        self.host_wall_id = host_wall_id
        self.start_pt = start_pt
        self.end_pt = end_pt
        self.width_m = width_m
        self.area_m2 = area_m2
        self.opposite_start_pt = opposite_start_pt
        self.opposite_end_pt = opposite_end_pt


# ---------------------------------------------------------------------------
# Private pure helpers
# ---------------------------------------------------------------------------


def _ring_to_points(coords: object) -> tuple[Point2D, ...]:
    pts = [Point2D(x=float(x), y=float(y)) for x, y in coords]  # type: ignore[union-attr]
    if len(pts) > 1 and math.hypot(pts[0].x - pts[-1].x, pts[0].y - pts[-1].y) <= 1e-12:
        pts.pop()
    return tuple(pts)


def _shapely_poly_to_shape(poly: ShapelyPolygon) -> PolygonShape2D | None:
    ext = _ring_to_points(poly.exterior.coords)
    if len(ext) < 3:
        return None
    holes: list[tuple[Point2D, ...]] = []
    for interior in poly.interiors:
        hole_pts = _ring_to_points(interior.coords)
        if len(hole_pts) >= 3:
            holes.append(hole_pts)
    return PolygonShape2D(exterior=ext, holes=tuple(holes))


def _make_diff_id(prefix: str, *parts: str) -> str:
    encoded = ":".join(quote(p, safe="-_.") for p in parts)
    return f"{prefix}:{encoded}"


def _is_non_sliver_polygon(poly: ShapelyPolygon, min_area_m2: float, min_width_m: float) -> bool:
    area = float(poly.area)
    if area <= min_area_m2:
        return False
    if min_width_m > 0.0:
        eroded = poly.buffer(-0.49 * min_width_m)
        if eroded.is_empty:
            return False
    return True


def _extract_polygon_shapes(
    geom: BaseGeometry,
    min_area_m2: float,
    min_width_m: float = 0.0,
) -> tuple[tuple[PolygonShape2D, ...], float]:
    """Extract valid non-sliver polygons above ``min_area_m2`` / ``min_width_m`` and total area."""
    if geom.is_empty:
        return (), 0.0
    polys: list[ShapelyPolygon] = []
    if isinstance(geom, ShapelyPolygon):
        polys.append(geom)
    elif hasattr(geom, "geoms"):
        for part in geom.geoms:
            if isinstance(part, ShapelyPolygon):
                polys.append(part)
    shapes: list[tuple[tuple[float, float], PolygonShape2D, float]] = []
    for poly in polys:
        if not poly.is_valid:
            poly = poly.buffer(0)
            if not isinstance(poly, ShapelyPolygon):
                sub_shapes, _ = _extract_polygon_shapes(poly, min_area_m2, min_width_m)
                for s in sub_shapes:
                    rebuilt = ShapelyPolygon(
                        [(p.x, p.y) for p in s.exterior],
                        [[(hp.x, hp.y) for hp in h] for h in s.holes],
                    )
                    c = rebuilt.centroid
                    shapes.append(((round(c.x, 6), round(c.y, 6)), s, float(rebuilt.area)))
                continue
        if not _is_non_sliver_polygon(poly, min_area_m2, min_width_m):
            continue
        shape = _shapely_poly_to_shape(poly)
        if shape is None:
            continue
        c = poly.centroid
        shapes.append(((round(c.x, 6), round(c.y, 6)), shape, float(poly.area)))
    # Sort deterministically by centroid so output is stable across platforms/geos versions.
    shapes.sort(key=lambda item: (item[0][0], item[0][1], -round(item[2], 6)))
    total_area = sum(item[2] for item in shapes)
    return tuple(item[1] for item in shapes), total_area


def _build_room_records(apartment: Apartment, metrics: ApartmentMetrics) -> list[_RoomRecord]:
    vmap = {v.id: v for v in apartment.vertices}
    rmap = {rm.room_id: rm for rm in metrics.rooms}
    records: list[_RoomRecord] = []
    for room in apartment.rooms:
        rpoly = build_room_polygon(room, vmap)
        spoly = ShapelyPolygon(rpoly.coordinates)
        shape = _shapely_poly_to_shape(spoly)
        if shape is None:
            continue
        records.append(_RoomRecord(room, rmap[room.id], spoly, shape, rpoly.label_point))
    return records


def _build_wall_records(apartment: Apartment) -> list[_WallRecord]:
    seg_map = {s.id: s for s in apartment.boundary_segments}
    vmap = {v.id: v for v in apartment.vertices}
    records: list[_WallRecord] = []
    for wall in apartment.walls:
        wgeom = build_wall_geometry(apartment, wall)
        if wgeom.polygon_coordinates is not None:
            spoly = ShapelyPolygon(wgeom.polygon_coordinates)
            shape = _shapely_poly_to_shape(spoly)
            axis_s = wgeom.axis_start
            axis_e = wgeom.axis_end
            if axis_s is None or axis_e is None:
                seg = seg_map[wall.face_segment_ids[0]]
                vs, ve = vmap[seg.start_vertex_id], vmap[seg.end_vertex_id]
                axis_s = Point2D(x=vs.x, y=vs.y)
                axis_e = Point2D(x=ve.x, y=ve.y)
            records.append(
                _WallRecord(
                    wall,
                    spoly,
                    shape,
                    axis_s,
                    axis_e,
                    wall.thickness_m,
                    wgeom.measured_gap_m,
                    wgeom.footprint_area_m2,
                )
            )
        else:
            # 1-face wall with unknown thickness: use face endpoints strictly for axis comparison.
            seg = seg_map[wall.face_segment_ids[0]]
            vs, ve = vmap[seg.start_vertex_id], vmap[seg.end_vertex_id]
            axis_s = wgeom.axis_start or Point2D(x=vs.x, y=vs.y)
            axis_e = wgeom.axis_end or Point2D(x=ve.x, y=ve.y)
            records.append(_WallRecord(wall, None, None, axis_s, axis_e, None, None, None))
    return records


def _build_opening_records(apartment: Apartment) -> list[_OpeningRecord]:
    seg_to_wall: dict[str, str] = {}
    for wall in apartment.walls:
        for sid in wall.face_segment_ids:
            seg_to_wall.setdefault(sid, wall.id)
    records: list[_OpeningRecord] = []
    for opening in apartment.openings:
        ogeom = calculate_opening_geometry(apartment, opening)
        host_wall_id = opening.wall_id or seg_to_wall.get(opening.segment_id)
        records.append(
            _OpeningRecord(
                opening,
                host_wall_id,
                ogeom.start_point,
                ogeom.end_point,
                ogeom.width_m,
                ogeom.area_m2,
                ogeom.opposite_start_point,
                ogeom.opposite_end_point,
            )
        )
    return records


def _angle_diff_deg(a: _WallRecord, b: _WallRecord) -> float:
    dot = max(-1.0, min(1.0, abs(a.dir_x * b.dir_x + a.dir_y * b.dir_y)))
    return math.degrees(math.acos(dot))


def _wall_axis_projections(a: _WallRecord, b: _WallRecord) -> tuple[float, float, float, float, float, float]:
    """Symmetric projections (a_span, b_span, overlap, perp_dist) along mean wall axis."""
    if a.length_m <= LENGTH_EPSILON or b.length_m <= LENGTH_EPSILON:
        dist = math.hypot(a.axis_start.x - b.axis_start.x, a.axis_start.y - b.axis_start.y)
        return 0.0, 0.0, 0.0, dist, 0.0, 0.0
    bx, by = b.dir_x, b.dir_y
    if a.dir_x * bx + a.dir_y * by < 0.0:
        bx, by = -bx, -by
    ux = a.dir_x + bx
    uy = a.dir_y + by
    unorm = math.hypot(ux, uy)
    if unorm <= LENGTH_EPSILON:
        ux, uy = a.dir_x, a.dir_y
    else:
        ux, uy = ux / unorm, uy / unorm
    nx, ny = -uy, ux

    a0 = a.axis_start.x * ux + a.axis_start.y * uy
    a1 = a.axis_end.x * ux + a.axis_end.y * uy
    a_lo, a_hi = min(a0, a1), max(a0, a1)

    b0 = b.axis_start.x * ux + b.axis_start.y * uy
    b1 = b.axis_end.x * ux + b.axis_end.y * uy
    b_lo, b_hi = min(b0, b1), max(b0, b1)

    overlap = max(0.0, min(a_hi, b_hi) - max(a_lo, b_lo))
    a_mid_n = 0.5 * (a.axis_start.x + a.axis_end.x) * nx + 0.5 * (a.axis_start.y + a.axis_end.y) * ny
    b_mid_n = 0.5 * (b.axis_start.x + b.axis_end.x) * nx + 0.5 * (b.axis_start.y + b.axis_end.y) * ny
    perp_dist = abs(a_mid_n - b_mid_n)
    return a_hi - a_lo, b_hi - b_lo, overlap, perp_dist, a_lo, b_lo


def _effective_wall_axis_tol(a: _WallRecord, b: _WallRecord, options: DiffOptions) -> float:
    """Account for half-thickness offset when one 1-face wall has unknown thickness (poly=None)."""
    if (a.poly is None) != (b.poly is None):
        known = a.measured_gap_m if a.poly is not None else b.measured_gap_m
        if known is None:
            known = a.thickness_m if a.poly is not None else b.thickness_m
        if known is not None and known > 0.0:
            return options.wall_axis_distance_tol_m + 0.5 * known
    return options.wall_axis_distance_tol_m


def _symmetric_greedy_match(
    candidates: list[tuple[float, str, str]],
) -> list[tuple[str, str, float]]:
    """Deterministic greedy 1-to-1 matching symmetric under swapping baseline and target."""
    candidates.sort(
        key=lambda item: (
            -round(item[0], 9),
            min(item[1], item[2]),
            max(item[1], item[2]),
            item[1],
            item[2],
        )
    )
    used_b: set[str] = set()
    used_t: set[str] = set()
    matched: list[tuple[str, str, float]] = []
    for score, b_id, t_id in candidates:
        if b_id in used_b or t_id in used_t:
            continue
        used_b.add(b_id)
        used_t.add(t_id)
        matched.append((b_id, t_id, score))
    return matched


def _polygon_iou(a: ShapelyPolygon, b: ShapelyPolygon) -> float:
    inter = float(a.intersection(b).area)
    if inter <= AREA_EPSILON:
        return 0.0
    union = float(a.area) + float(b.area) - inter
    if union <= AREA_EPSILON:
        return 0.0
    return inter / union


def _optional_float_changed(a: float | None, b: float | None, tol: float) -> bool:
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    return abs(a - b) > tol


def _endpoint_shift_m(a_s: Point2D, a_e: Point2D, b_s: Point2D, b_e: Point2D) -> float:
    d_direct = max(math.hypot(a_s.x - b_s.x, a_s.y - b_s.y), math.hypot(a_e.x - b_e.x, a_e.y - b_e.y))
    d_flipped = max(math.hypot(a_s.x - b_e.x, a_s.y - b_e.y), math.hypot(a_e.x - b_s.x, a_e.y - b_s.y))
    return min(d_direct, d_flipped)


def _opening_position_shift_m(
    bo: _OpeningRecord,
    to: _OpeningRecord,
    same_paired_wall: bool,
) -> float:
    """Symmetric position shift; treats opposite-face projections on the same 2-face wall as identical."""
    candidates = [_endpoint_shift_m(bo.start_pt, bo.end_pt, to.start_pt, to.end_pt)]
    if same_paired_wall:
        if bo.opposite_start_pt is not None and bo.opposite_end_pt is not None:
            candidates.append(
                _endpoint_shift_m(bo.opposite_start_pt, bo.opposite_end_pt, to.start_pt, to.end_pt)
            )
        if to.opposite_start_pt is not None and to.opposite_end_pt is not None:
            candidates.append(
                _endpoint_shift_m(bo.start_pt, bo.end_pt, to.opposite_start_pt, to.opposite_end_pt)
            )
    return min(candidates)


def _opening_span_metrics(a: _OpeningRecord, b: _OpeningRecord) -> tuple[float, float, float]:
    """Symmetric (overlap_ratio, perp_dist_m, endpoint_shift_m) between two opening segments."""
    ax, ay = a.end_pt.x - a.start_pt.x, a.end_pt.y - a.start_pt.y
    bx, by = b.end_pt.x - b.start_pt.x, b.end_pt.y - b.start_pt.y
    la, lb = math.hypot(ax, ay), math.hypot(bx, by)
    if la <= LENGTH_EPSILON or lb <= LENGTH_EPSILON:
        return 0.0, math.inf, math.inf
    aux, auy = ax / la, ay / la
    bux, buy = bx / lb, by / lb
    if aux * bux + auy * buy < 0.0:
        bux, buy = -bux, -buy
    ux, uy = aux + bux, auy + buy
    unorm = math.hypot(ux, uy)
    if unorm <= LENGTH_EPSILON:
        ux, uy = aux, auy
    else:
        ux, uy = ux / unorm, uy / unorm
    nx, ny = -uy, ux

    a0 = a.start_pt.x * ux + a.start_pt.y * uy
    a1 = a.end_pt.x * ux + a.end_pt.y * uy
    b0 = b.start_pt.x * ux + b.start_pt.y * uy
    b1 = b.end_pt.x * ux + b.end_pt.y * uy
    a_lo, a_hi = min(a0, a1), max(a0, a1)
    b_lo, b_hi = min(b0, b1), max(b0, b1)
    overlap = max(0.0, min(a_hi, b_hi) - max(a_lo, b_lo))
    span_union = max(max(a_hi, b_hi) - min(a_lo, b_lo), LENGTH_EPSILON)
    overlap_ratio = overlap / span_union

    a_mid_n = 0.5 * (a.start_pt.x + a.end_pt.x) * nx + 0.5 * (a.start_pt.y + a.end_pt.y) * ny
    b_mid_n = 0.5 * (b.start_pt.x + b.end_pt.x) * nx + 0.5 * (b.start_pt.y + b.end_pt.y) * ny
    perp_dist = abs(a_mid_n - b_mid_n)

    d_direct = max(
        math.hypot(a.start_pt.x - b.start_pt.x, a.start_pt.y - b.start_pt.y),
        math.hypot(a.end_pt.x - b.end_pt.x, a.end_pt.y - b.end_pt.y),
    )
    d_flipped = max(
        math.hypot(a.start_pt.x - b.end_pt.x, a.start_pt.y - b.end_pt.y),
        math.hypot(a.end_pt.x - b.start_pt.x, a.end_pt.y - b.start_pt.y),
    )
    return overlap_ratio, perp_dist, min(d_direct, d_flipped)


def _opening_angle_diff_deg(a: _OpeningRecord, b: _OpeningRecord) -> float:
    la = math.hypot(a.end_pt.x - a.start_pt.x, a.end_pt.y - a.start_pt.y)
    lb = math.hypot(b.end_pt.x - b.start_pt.x, b.end_pt.y - b.start_pt.y)
    if la <= LENGTH_EPSILON or lb <= LENGTH_EPSILON:
        return 180.0
    aux, auy = (a.end_pt.x - a.start_pt.x) / la, (a.end_pt.y - a.start_pt.y) / la
    bux, buy = (b.end_pt.x - b.start_pt.x) / lb, (b.end_pt.y - b.start_pt.y) / lb
    dot = max(-1.0, min(1.0, abs(aux * bux + auy * buy)))
    return math.degrees(math.acos(dot))


def _opening_on_retained_wall(
    opening: _OpeningRecord,
    matched_host_diff: WallDiff | None,
    surviving_wall_rec: _WallRecord | None,
    tolerance_m: float,
    *,
    both_have_poly: bool = False,
) -> bool:
    """Return True if an unmatched opening lies along the retained part of a matched wall."""
    if matched_host_diff is None:
        return False
    line = LineString([(opening.start_pt.x, opening.start_pt.y), (opening.end_pt.x, opening.end_pt.y)])
    mid = Point(
        0.5 * (opening.start_pt.x + opening.end_pt.x),
        0.5 * (opening.start_pt.y + opening.end_pt.y),
    )
    retained_shapes = matched_host_diff.geometry_diff.retained_polygons_m
    if retained_shapes:
        for shape in retained_shapes:
            spoly = ShapelyPolygon(
                [(p.x, p.y) for p in shape.exterior],
                [[(hp.x, hp.y) for hp in h] for h in shape.holes],
            )
            if spoly.distance(mid) <= tolerance_m or spoly.distance(line) <= tolerance_m:
                return True
        return False
    # If BOTH walls have thickness polygons and retained_polygons_m is empty (0% overlap), never match!
    if both_have_poly or surviving_wall_rec is None:
        return False
    if surviving_wall_rec.poly is not None:
        return bool(
            surviving_wall_rec.poly.distance(mid) <= tolerance_m
            or surviving_wall_rec.poly.distance(line) <= tolerance_m
        )
    axis_line = LineString(
        [
            (surviving_wall_rec.axis_start.x, surviving_wall_rec.axis_start.y),
            (surviving_wall_rec.axis_end.x, surviving_wall_rec.axis_end.y),
        ]
    )
    return bool(axis_line.distance(mid) <= tolerance_m)


def _apartments_centroid(rooms: list[_RoomRecord]) -> Point2D | None:
    if not rooms:
        return None
    total_area = sum(float(r.poly.area) for r in rooms)
    if total_area <= AREA_EPSILON:
        return None
    cx = sum(float(r.poly.centroid.x) * float(r.poly.area) for r in rooms) / total_area
    cy = sum(float(r.poly.centroid.y) * float(r.poly.area) for r in rooms) / total_area
    return Point2D(x=cx, y=cy)


def _format_blocked_message(label: str, report: ValidationReport) -> str:
    errors = [i.message for i in report.issues if i.severity.value == "ERROR"][:3]
    joined = "; ".join(errors) if errors else "nieznany błąd walidacji"
    return f"Nie można porównać stanów – model {label} zawiera błędy walidacji ({report.error_count}): {joined}"


def _build_room_diff(
    b: _RoomRecord | None,
    t: _RoomRecord | None,
    matched_by: MatchMethod,
    iou: float | None,
    options: DiffOptions,
) -> RoomDiff:
    if b is not None and t is None:
        return RoomDiff(
            diff_id=_make_diff_id("room", "rm", b.room.id),
            change_kind=ChangeKind.REMOVED,
            matched_by=MatchMethod.NONE,
            baseline_id=b.room.id,
            baseline_name=b.room.name,
            baseline_polygon_m=b.shape,
            label_point_m=b.label_point,
            baseline_label_point_m=b.label_point,
            target_label_point_m=None,
            area_m2=MetricDelta.from_values(b.metrics.area_m2, None),
            perimeter_m=MetricDelta.from_values(b.metrics.perimeter_m, None),
            height_m=MetricDelta.from_values(b.metrics.height_m, None),
            volume_m3=MetricDelta.from_values(b.metrics.volume_m3, None),
            gross_wall_surface_m2=MetricDelta.from_values(b.metrics.gross_wall_surface_m2, None),
            openings_area_m2=MetricDelta.from_values(b.metrics.openings_area_m2, None),
            net_wall_surface_m2=MetricDelta.from_values(b.metrics.net_wall_surface_m2, None),
            baseline_height_source=b.room.height_source,
            baseline_height_status=b.room.height_status,
        )
    if b is None and t is not None:
        return RoomDiff(
            diff_id=_make_diff_id("room", "add", t.room.id),
            change_kind=ChangeKind.ADDED,
            matched_by=MatchMethod.NONE,
            target_id=t.room.id,
            target_name=t.room.name,
            target_polygon_m=t.shape,
            label_point_m=t.label_point,
            baseline_label_point_m=None,
            target_label_point_m=t.label_point,
            area_m2=MetricDelta.from_values(None, t.metrics.area_m2),
            perimeter_m=MetricDelta.from_values(None, t.metrics.perimeter_m),
            height_m=MetricDelta.from_values(None, t.metrics.height_m),
            volume_m3=MetricDelta.from_values(None, t.metrics.volume_m3),
            gross_wall_surface_m2=MetricDelta.from_values(None, t.metrics.gross_wall_surface_m2),
            openings_area_m2=MetricDelta.from_values(None, t.metrics.openings_area_m2),
            net_wall_surface_m2=MetricDelta.from_values(None, t.metrics.net_wall_surface_m2),
            target_height_source=t.room.height_source,
            target_height_status=t.room.height_status,
        )
    assert b is not None and t is not None
    changed: list[str] = []
    if b.room.name != t.room.name:
        changed.append("name")
    sym_diff_shapes, _ = _extract_polygon_shapes(
        b.poly.symmetric_difference(t.poly),
        options.min_area_m2,
        options.tolerance_m,
    )
    if sym_diff_shapes:
        changed.append("polygon")
    if _optional_float_changed(b.metrics.height_m, t.metrics.height_m, options.tolerance_m):
        changed.append("height_m")
    if b.room.height_source != t.room.height_source:
        changed.append("height_source")
    if b.room.height_status != t.room.height_status:
        changed.append("height_status")
    if _optional_float_changed(b.metrics.openings_area_m2, t.metrics.openings_area_m2, options.min_area_m2):
        changed.append("openings_area_m2")
    kind = ChangeKind.MODIFIED if changed else ChangeKind.UNCHANGED
    return RoomDiff(
        diff_id=_make_diff_id("room", b.room.id, t.room.id),
        change_kind=kind,
        matched_by=matched_by,
        baseline_id=b.room.id,
        target_id=t.room.id,
        baseline_name=b.room.name,
        target_name=t.room.name,
        iou=iou,
        baseline_polygon_m=b.shape,
        target_polygon_m=t.shape,
        label_point_m=t.label_point,
        baseline_label_point_m=b.label_point,
        target_label_point_m=t.label_point,
        area_m2=MetricDelta.from_values(b.metrics.area_m2, t.metrics.area_m2),
        perimeter_m=MetricDelta.from_values(b.metrics.perimeter_m, t.metrics.perimeter_m),
        height_m=MetricDelta.from_values(b.metrics.height_m, t.metrics.height_m),
        volume_m3=MetricDelta.from_values(b.metrics.volume_m3, t.metrics.volume_m3),
        gross_wall_surface_m2=MetricDelta.from_values(
            b.metrics.gross_wall_surface_m2, t.metrics.gross_wall_surface_m2
        ),
        openings_area_m2=MetricDelta.from_values(b.metrics.openings_area_m2, t.metrics.openings_area_m2),
        net_wall_surface_m2=MetricDelta.from_values(
            b.metrics.net_wall_surface_m2, t.metrics.net_wall_surface_m2
        ),
        baseline_height_source=b.room.height_source,
        target_height_source=t.room.height_source,
        baseline_height_status=b.room.height_status,
        target_height_status=t.room.height_status,
        changed_fields=tuple(changed),
    )


def _wall_structural_warnings(wd: WallDiff) -> list[StructuralWarning]:
    warnings: list[StructuralWarning] = []
    b_type = wd.baseline_structural_type
    t_type = wd.target_structural_type
    elem_id = wd.target_id or wd.baseline_id or wd.diff_id

    if wd.change_kind == ChangeKind.REMOVED and b_type is not None:
        if b_type == StructuralType.LOAD_BEARING:
            warnings.append(
                StructuralWarning(
                    code="LOAD_BEARING_WALL_REMOVED",
                    severity=StructuralWarningSeverity.CRITICAL,
                    element_kind="wall",
                    element_id=elem_id,
                    structural_type=b_type,
                    message_pl=(
                        f"KRYTYCZNE: Usunięto/wyburzono ścianę nośną '{elem_id}'. "
                        "Wymagany projekt konstrukcyjny i ocena uprawnionego konstruktora."
                    ),
                )
            )
        elif b_type == StructuralType.UNKNOWN:
            warnings.append(
                StructuralWarning(
                    code="UNKNOWN_WALL_REMOVED",
                    severity=StructuralWarningSeverity.WARNING,
                    element_kind="wall",
                    element_id=elem_id,
                    structural_type=b_type,
                    message_pl=(
                        f"UWAGA: Usunięto/wyburzono ścianę '{elem_id}' o nieznanym typie konstrukcyjnym. "
                        "Typ 'nieznany' nie oznacza ściany działowej – wymagana weryfikacja specjalisty."
                    ),
                )
            )
    elif wd.change_kind == ChangeKind.MODIFIED:
        geom_changed = bool(
            set(wd.changed_fields)
            & {"geometry", "length_m", "thickness_m", "axis"}
        )
        if geom_changed:
            if b_type == StructuralType.LOAD_BEARING or t_type == StructuralType.LOAD_BEARING:
                warnings.append(
                    StructuralWarning(
                        code="LOAD_BEARING_WALL_MODIFIED",
                        severity=StructuralWarningSeverity.CRITICAL,
                        element_kind="wall",
                        element_id=elem_id,
                        structural_type=StructuralType.LOAD_BEARING,
                        message_pl=(
                            f"KRYTYCZNE: Zmodyfikowano geometrię ściany nośnej '{elem_id}'. "
                            "Wymagana weryfikacja przez uprawnionego konstruktora."
                        ),
                    )
                )
            elif b_type == StructuralType.UNKNOWN or t_type == StructuralType.UNKNOWN:
                warnings.append(
                    StructuralWarning(
                        code="UNKNOWN_WALL_MODIFIED",
                        severity=StructuralWarningSeverity.WARNING,
                        element_kind="wall",
                        element_id=elem_id,
                        structural_type=StructuralType.UNKNOWN,
                        message_pl=(
                            f"UWAGA: Zmodyfikowano geometrię ściany '{elem_id}' o nieznanym typie "
                            "konstrukcyjnym – sprawdź funkcję nośną przed robotami."
                        ),
                    )
                )
        if "structural_type" in wd.changed_fields and b_type is not None and t_type is not None:
            if b_type == StructuralType.LOAD_BEARING and t_type != StructuralType.LOAD_BEARING:
                warnings.append(
                    StructuralWarning(
                        code="LOAD_BEARING_RECLASSIFIED",
                        severity=StructuralWarningSeverity.CRITICAL,
                        element_kind="wall",
                        element_id=elem_id,
                        structural_type=StructuralType.LOAD_BEARING,
                        message_pl=(
                            f"KRYTYCZNE: Obniżono klasyfikację ściany nośnej '{elem_id}' "
                            f"({b_type.value} → {t_type.value}). Wymagane potwierdzenie uprawnionego konstruktora."
                        ),
                    )
                )
            else:
                warnings.append(
                    StructuralWarning(
                        code="STRUCTURAL_TYPE_CHANGED",
                        severity=StructuralWarningSeverity.WARNING,
                        element_kind="wall",
                        element_id=elem_id,
                        structural_type=t_type,
                        message_pl=(
                            f"Zmieniono klasyfikację konstrukcyjną ściany '{elem_id}' "
                            f"({b_type.value} → {t_type.value}). Wymagane potwierdzenie specjalisty."
                        ),
                    )
                )
    return warnings


def _build_wall_diff(
    b: _WallRecord | None,
    t: _WallRecord | None,
    matched_by: MatchMethod,
    options: DiffOptions,
) -> tuple[WallDiff, list[StructuralWarning]]:
    if b is not None and t is None:
        gd = WallGeometryDiff(
            retained_polygons_m=(),
            demolished_polygons_m=(b.shape,) if b.shape is not None else (),
            added_polygons_m=(),
            retained_area_m2=0.0 if b.area_m2 is not None else None,
            demolished_area_m2=b.area_m2,
            added_area_m2=0.0 if b.area_m2 is not None else None,
            demolished_length_m=b.length_m,
            added_length_m=0.0,
        )
        raw = WallDiff(
            diff_id=_make_diff_id("wall", "rm", b.wall.id),
            change_kind=ChangeKind.REMOVED,
            matched_by=MatchMethod.NONE,
            baseline_id=b.wall.id,
            baseline_structural_type=b.wall.structural_type,
            baseline_status=b.wall.status,
            baseline_source=b.wall.source,
            baseline_axis_start_m=b.axis_start,
            baseline_axis_end_m=b.axis_end,
            length_m=MetricDelta.from_values(b.length_m, None),
            thickness_m=MetricDelta.from_values(b.thickness_m, None),
            measured_gap_m=MetricDelta.from_values(b.measured_gap_m, None),
            footprint_area_m2=MetricDelta.from_values(b.area_m2, None),
            geometry_diff=gd,
        )
        warns = _wall_structural_warnings(raw)
        if warns:
            raw = raw.model_copy(
                update={"structural_warning_codes": tuple(w.code for w in warns)}
            )
        return raw, warns

    if b is None and t is not None:
        gd = WallGeometryDiff(
            retained_polygons_m=(),
            demolished_polygons_m=(),
            added_polygons_m=(t.shape,) if t.shape is not None else (),
            retained_area_m2=0.0 if t.area_m2 is not None else None,
            demolished_area_m2=0.0 if t.area_m2 is not None else None,
            added_area_m2=t.area_m2,
            demolished_length_m=0.0,
            added_length_m=t.length_m,
        )
        raw = WallDiff(
            diff_id=_make_diff_id("wall", "add", t.wall.id),
            change_kind=ChangeKind.ADDED,
            matched_by=MatchMethod.NONE,
            target_id=t.wall.id,
            target_structural_type=t.wall.structural_type,
            target_status=t.wall.status,
            target_source=t.wall.source,
            target_axis_start_m=t.axis_start,
            target_axis_end_m=t.axis_end,
            length_m=MetricDelta.from_values(None, t.length_m),
            thickness_m=MetricDelta.from_values(None, t.thickness_m),
            measured_gap_m=MetricDelta.from_values(None, t.measured_gap_m),
            footprint_area_m2=MetricDelta.from_values(None, t.area_m2),
            geometry_diff=gd,
        )
        return raw, []

    assert b is not None and t is not None
    angle_diff = _angle_diff_deg(b, t)
    b_span, t_span, overlap_len, perp_dist, _, _ = _wall_axis_projections(b, t)
    eff_axis_tol = _effective_wall_axis_tol(b, t, options)

    min_area = options.min_area_m2
    if b.poly is not None and t.poly is not None:
        ret_shapes, ret_area = _extract_polygon_shapes(b.poly.intersection(t.poly), min_area)
        demo_shapes, demo_area = _extract_polygon_shapes(
            b.poly.difference(t.poly), min_area, options.tolerance_m
        )
        add_shapes, add_area = _extract_polygon_shapes(
            t.poly.difference(b.poly), min_area, options.tolerance_m
        )
        geom_diff_hit = bool(demo_shapes or add_shapes)
        disconnected = ret_area <= AREA_EPSILON
    else:
        ret_shapes, demo_shapes, add_shapes = (), (), ()
        ret_area = demo_area = add_area = None
        geom_diff_hit = False
        disconnected = False

    if angle_diff > options.wall_angle_tolerance_deg or perp_dist > eff_axis_tol or disconnected:
        demo_len = b.length_m
        add_len = t.length_m
    else:
        demo_len = max(0.0, b_span - overlap_len)
        add_len = max(0.0, t_span - overlap_len)
        if demo_len <= options.tolerance_m:
            demo_len = 0.0
        if add_len <= options.tolerance_m:
            add_len = 0.0

    if b.poly is not None and t.poly is not None:
        gd = WallGeometryDiff(
            retained_polygons_m=ret_shapes,
            demolished_polygons_m=demo_shapes,
            added_polygons_m=add_shapes,
            retained_area_m2=ret_area,
            demolished_area_m2=demo_area,
            added_area_m2=add_area,
            demolished_length_m=demo_len,
            added_length_m=add_len,
        )
    else:
        gd = WallGeometryDiff(
            retained_polygons_m=(),
            demolished_polygons_m=(),
            added_polygons_m=(),
            retained_area_m2=None,
            demolished_area_m2=None,
            added_area_m2=None,
            demolished_length_m=demo_len,
            added_length_m=add_len,
        )

    changed: list[str] = []
    if geom_diff_hit:
        changed.append("geometry")
    if perp_dist > options.tolerance_m or angle_diff > options.wall_angle_change_tol_deg:
        changed.append("axis")
    if abs(b.length_m - t.length_m) > options.tolerance_m or demo_len > 0.0 or add_len > 0.0:
        changed.append("length_m")
    if _optional_float_changed(b.thickness_m, t.thickness_m, options.tolerance_m):
        changed.append("thickness_m")
    if b.wall.structural_type != t.wall.structural_type:
        changed.append("structural_type")
    if b.wall.source != t.wall.source:
        changed.append("source")
    if b.wall.status != t.wall.status:
        changed.append("status")

    kind = ChangeKind.MODIFIED if changed else ChangeKind.UNCHANGED
    raw = WallDiff(
        diff_id=_make_diff_id("wall", b.wall.id, t.wall.id),
        change_kind=kind,
        matched_by=matched_by,
        baseline_id=b.wall.id,
        target_id=t.wall.id,
        baseline_structural_type=b.wall.structural_type,
        target_structural_type=t.wall.structural_type,
        baseline_status=b.wall.status,
        target_status=t.wall.status,
        baseline_source=b.wall.source,
        target_source=t.wall.source,
        baseline_axis_start_m=b.axis_start,
        baseline_axis_end_m=b.axis_end,
        target_axis_start_m=t.axis_start,
        target_axis_end_m=t.axis_end,
        length_m=MetricDelta.from_values(b.length_m, t.length_m),
        thickness_m=MetricDelta.from_values(b.thickness_m, t.thickness_m),
        measured_gap_m=MetricDelta.from_values(b.measured_gap_m, t.measured_gap_m),
        footprint_area_m2=MetricDelta.from_values(b.area_m2, t.area_m2),
        geometry_diff=gd,
        changed_fields=tuple(changed),
    )
    warns = _wall_structural_warnings(raw)
    if warns:
        raw = raw.model_copy(update={"structural_warning_codes": tuple(w.code for w in warns)})
    return raw, warns


def _effective_host_structural_type(host_wd: WallDiff | None) -> StructuralType | None:
    if host_wd is None:
        return None
    if (
        host_wd.baseline_structural_type == StructuralType.LOAD_BEARING
        or host_wd.target_structural_type == StructuralType.LOAD_BEARING
    ):
        return StructuralType.LOAD_BEARING
    if (
        host_wd.baseline_structural_type == StructuralType.UNKNOWN
        or host_wd.target_structural_type == StructuralType.UNKNOWN
    ):
        return StructuralType.UNKNOWN
    return host_wd.target_structural_type or host_wd.baseline_structural_type


def _opening_structural_warnings(
    od: OpeningDiff,
    host_structural_type: StructuralType | None,
) -> list[StructuralWarning]:
    if host_structural_type not in (StructuralType.LOAD_BEARING, StructuralType.UNKNOWN):
        return []
    elem_id = od.target_id or od.baseline_id or od.diff_id
    if od.change_kind == OpeningChangeKind.PIERCED:
        if host_structural_type == StructuralType.LOAD_BEARING:
            return [
                StructuralWarning(
                    code="LOAD_BEARING_WALL_PIERCED",
                    severity=StructuralWarningSeverity.CRITICAL,
                    element_kind="opening",
                    element_id=elem_id,
                    structural_type=host_structural_type,
                    message_pl=(
                        f"KRYTYCZNE: Wykuto nowy otwór '{elem_id}' w ścianie nośnej. "
                        "Wymagany projekt nadproża i ocena uprawnionego konstruktora."
                    ),
                )
            ]
        return [
            StructuralWarning(
                code="UNKNOWN_WALL_PIERCED",
                severity=StructuralWarningSeverity.WARNING,
                element_kind="opening",
                element_id=elem_id,
                structural_type=host_structural_type,
                message_pl=(
                    f"UWAGA: Wykuto nowy otwór '{elem_id}' w ścianie o nieznanym typie konstrukcyjnym. "
                    "Zweryfikuj funkcję nośną i nadproże przed robotami."
                ),
            )
        ]
    if od.change_kind == OpeningChangeKind.BRICKED_UP:
        if host_structural_type == StructuralType.LOAD_BEARING:
            return [
                StructuralWarning(
                    code="LOAD_BEARING_OPENING_BRICKED_UP",
                    severity=StructuralWarningSeverity.WARNING,
                    element_kind="opening",
                    element_id=elem_id,
                    structural_type=host_structural_type,
                    message_pl=(
                        f"UWAGA: Zamurowano otwór '{elem_id}' w ścianie nośnej. "
                        "Zweryfikuj sposób podparcia nadproża i dobór materiału wypełnienia."
                    ),
                )
            ]
        return [
            StructuralWarning(
                code="UNKNOWN_OPENING_BRICKED_UP",
                severity=StructuralWarningSeverity.WARNING,
                element_kind="opening",
                element_id=elem_id,
                structural_type=host_structural_type,
                message_pl=(
                    f"UWAGA: Zamurowano otwór '{elem_id}' w ścianie o nieznanym typie konstrukcyjnym."
                ),
            )
        ]
    if od.change_kind == OpeningChangeKind.MODIFIED and (
        set(od.changed_fields)
        & {"width_m", "height_m", "position", "sill_height_m", "opening_type", "wall_id"}
    ):
        if host_structural_type == StructuralType.LOAD_BEARING:
            return [
                StructuralWarning(
                    code="LOAD_BEARING_OPENING_MODIFIED",
                    severity=StructuralWarningSeverity.CRITICAL,
                    element_kind="opening",
                    element_id=elem_id,
                    structural_type=host_structural_type,
                    message_pl=(
                        f"KRYTYCZNE: Zmodyfikowano wymiary lub położenie otworu '{elem_id}' w ścianie nośnej. "
                        "Wymagana ocena uprawnionego konstruktora."
                    ),
                )
            ]
        return [
            StructuralWarning(
                code="UNKNOWN_OPENING_MODIFIED",
                severity=StructuralWarningSeverity.WARNING,
                element_kind="opening",
                element_id=elem_id,
                structural_type=host_structural_type,
                message_pl=(
                    f"UWAGA: Zmodyfikowano otwór '{elem_id}' w ścianie o nieznanym typie konstrukcyjnym."
                ),
            )
        ]
    return []


# ---------------------------------------------------------------------------
# Public API: compare_apartments
# ---------------------------------------------------------------------------


def compare_apartments(
    baseline: Apartment,
    target: Apartment,
    *,
    options: DiffOptions | None = None,
    baseline_label: str | None = None,
    target_label: str | None = None,
    baseline_path: str | None = None,
    target_path: str | None = None,
) -> ApartmentDiff:
    """Compare two validated ``Apartment`` models deterministically without mutating inputs."""
    opts = options or DiffOptions()
    b_report = report_with_rejected_errors(validate_apartment(baseline))
    if not b_report.is_valid:
        raise DiffBlockedError(
            _format_blocked_message("bazowy", b_report),
            baseline_report=b_report,
        )
    t_report = report_with_rejected_errors(validate_apartment(target))
    if not t_report.is_valid:
        raise DiffBlockedError(
            _format_blocked_message("docelowy", t_report),
            baseline_report=b_report,
            target_report=t_report,
        )

    b_metrics = calculate_apartment_metrics(baseline)
    t_metrics = calculate_apartment_metrics(target)

    b_rooms = _build_room_records(baseline, b_metrics)
    t_rooms = _build_room_records(target, t_metrics)
    b_room_map = {r.room.id: r for r in b_rooms}
    t_room_map = {r.room.id: r for r in t_rooms}

    # Coordinate frame drift warning
    coord_warning: str | None = None
    b_cent = _apartments_centroid(b_rooms)
    t_cent = _apartments_centroid(t_rooms)
    if b_cent is not None and t_cent is not None:
        shift = math.hypot(t_cent.x - b_cent.x, t_cent.y - b_cent.y)
        if shift > opts.coordinate_frame_shift_warn_m:
            coord_warning = (
                f"Wykryto duże przesunięcie środków ciężkości obu modeli ({format_pl_number(shift, 2)} m). "
                "Sprawdź, czy oba pliki znajdują się w tym samym układzie współrzędnych – "
                "rozjazd układów może uniemożliwić poprawne parowanie geometryczne."
            )

    # --- 1. Rooms (Stage 1: ID, Stage 2: symmetric IoU) ---
    room_diffs: list[RoomDiff] = []
    matched_b_rooms: set[str] = set()
    matched_t_rooms: set[str] = set()

    for rid in sorted(set(b_room_map) & set(t_room_map)):
        br, tr = b_room_map[rid], t_room_map[rid]
        iou = _polygon_iou(br.poly, tr.poly)
        room_diffs.append(_build_room_diff(br, tr, MatchMethod.ID, iou, opts))
        matched_b_rooms.add(rid)
        matched_t_rooms.add(rid)

    if opts.mode == DiffMode.ID_AND_GEOMETRY:
        rem_b = [r for r in b_rooms if r.room.id not in matched_b_rooms]
        rem_t = [r for r in t_rooms if r.room.id not in matched_t_rooms]
        room_candidates: list[tuple[float, str, str]] = []
        for br in rem_b:
            for tr in rem_t:
                iou = _polygon_iou(br.poly, tr.poly)
                if iou >= opts.room_iou_threshold:
                    room_candidates.append((iou, br.room.id, tr.room.id))
        for b_id, t_id, iou in _symmetric_greedy_match(room_candidates):
            room_diffs.append(
                _build_room_diff(b_room_map[b_id], t_room_map[t_id], MatchMethod.GEOMETRY, iou, opts)
            )
            matched_b_rooms.add(b_id)
            matched_t_rooms.add(t_id)

    for rid in sorted(set(b_room_map) - matched_b_rooms):
        room_diffs.append(_build_room_diff(b_room_map[rid], None, MatchMethod.NONE, None, opts))
    for rid in sorted(set(t_room_map) - matched_t_rooms):
        room_diffs.append(_build_room_diff(None, t_room_map[rid], MatchMethod.NONE, None, opts))

    room_diffs.sort(key=lambda r: (r.change_kind.value, r.baseline_id or "", r.target_id or ""))

    # --- 2. Walls (Stage 1: ID, Stage 2: symmetric axis/angle/overlap) ---
    b_walls = _build_wall_records(baseline)
    t_walls = _build_wall_records(target)
    b_wall_map = {w.wall.id: w for w in b_walls}
    t_wall_map = {w.wall.id: w for w in t_walls}

    wall_diffs: list[WallDiff] = []
    structural_warnings: list[StructuralWarning] = []
    matched_b_walls: set[str] = set()
    matched_t_walls: set[str] = set()
    b_wall_to_diff: dict[str, WallDiff] = {}
    t_wall_to_diff: dict[str, WallDiff] = {}

    for wid in sorted(set(b_wall_map) & set(t_wall_map)):
        wd, warns = _build_wall_diff(b_wall_map[wid], t_wall_map[wid], MatchMethod.ID, opts)
        wall_diffs.append(wd)
        structural_warnings.extend(warns)
        matched_b_walls.add(wid)
        matched_t_walls.add(wid)
        b_wall_to_diff[wid] = wd
        t_wall_to_diff[wid] = wd

    if opts.mode == DiffMode.ID_AND_GEOMETRY:
        rem_bw = [w for w in b_walls if w.wall.id not in matched_b_walls]
        rem_tw = [w for w in t_walls if w.wall.id not in matched_t_walls]
        wall_candidates: list[tuple[float, str, str]] = []
        for bw in rem_bw:
            for tw in rem_tw:
                angle_diff = _angle_diff_deg(bw, tw)
                if angle_diff > opts.wall_angle_tolerance_deg:
                    continue
                _, _, overlap_len, perp_dist, _, _ = _wall_axis_projections(bw, tw)
                eff_axis_tol = _effective_wall_axis_tol(bw, tw, opts)
                if perp_dist > eff_axis_tol:
                    continue
                min_len = min(bw.length_m, tw.length_m)
                max_len = max(bw.length_m, tw.length_m)
                if min_len <= LENGTH_EPSILON or max_len <= LENGTH_EPSILON:
                    continue
                overlap_ratio_min = overlap_len / min_len
                if overlap_ratio_min < opts.wall_min_overlap_ratio:
                    continue
                overlap_ratio_max = overlap_len / max_len
                score = (
                    0.5 * overlap_ratio_max
                    + 0.3 * (1.0 - perp_dist / eff_axis_tol)
                    + 0.2 * (1.0 - angle_diff / opts.wall_angle_tolerance_deg)
                )
                wall_candidates.append((score, bw.wall.id, tw.wall.id))
        for b_id, t_id, _ in _symmetric_greedy_match(wall_candidates):
            wd, warns = _build_wall_diff(b_wall_map[b_id], t_wall_map[t_id], MatchMethod.GEOMETRY, opts)
            wall_diffs.append(wd)
            structural_warnings.extend(warns)
            matched_b_walls.add(b_id)
            matched_t_walls.add(t_id)
            b_wall_to_diff[b_id] = wd
            t_wall_to_diff[t_id] = wd

    for wid in sorted(set(b_wall_map) - matched_b_walls):
        wd, warns = _build_wall_diff(b_wall_map[wid], None, MatchMethod.NONE, opts)
        wall_diffs.append(wd)
        structural_warnings.extend(warns)
        b_wall_to_diff[wid] = wd
    for wid in sorted(set(t_wall_map) - matched_t_walls):
        wd, warns = _build_wall_diff(None, t_wall_map[wid], MatchMethod.NONE, opts)
        wall_diffs.append(wd)
        structural_warnings.extend(warns)
        t_wall_to_diff[wid] = wd

    wall_diffs.sort(key=lambda w: (w.change_kind.value, w.baseline_id or "", w.target_id or ""))

    # --- 3. Openings (Stage 1: ID, Stage 2: symmetric span overlap) ---
    b_openings = _build_opening_records(baseline)
    t_openings = _build_opening_records(target)
    b_op_map = {o.opening.id: o for o in b_openings}
    t_op_map = {o.opening.id: o for o in t_openings}

    opening_diffs: list[OpeningDiff] = []
    matched_b_ops: set[str] = set()
    matched_t_ops: set[str] = set()

    def _effective_pair_host_type(
        b_wd: WallDiff | None, t_wd: WallDiff | None
    ) -> StructuralType | None:
        t1 = _effective_host_structural_type(b_wd)
        t2 = _effective_host_structural_type(t_wd)
        if StructuralType.LOAD_BEARING in (t1, t2):
            return StructuralType.LOAD_BEARING
        if StructuralType.UNKNOWN in (t1, t2):
            return StructuralType.UNKNOWN
        return t2 or t1

    def _build_matched_opening(
        bo: _OpeningRecord, to: _OpeningRecord, method: MatchMethod
    ) -> OpeningDiff:
        b_host_wd = b_wall_to_diff.get(bo.host_wall_id or "")
        t_host_wd = t_wall_to_diff.get(to.host_wall_id or "")
        same_paired_wall = (
            b_host_wd is not None
            and t_host_wd is not None
            and b_host_wd.diff_id == t_host_wd.diff_id
        )
        end_shift = _opening_position_shift_m(bo, to, same_paired_wall)
        changed: list[str] = []
        if bo.opening.opening_type != to.opening.opening_type:
            changed.append("opening_type")
        if abs(bo.width_m - to.width_m) > opts.tolerance_m:
            changed.append("width_m")
        if _optional_float_changed(bo.opening.height_m, to.opening.height_m, opts.tolerance_m):
            changed.append("height_m")
        if _optional_float_changed(bo.opening.sill_height_m, to.opening.sill_height_m, opts.tolerance_m):
            changed.append("sill_height_m")
        if bo.opening.swing_direction != to.opening.swing_direction:
            changed.append("swing_direction")
        if end_shift > opts.tolerance_m:
            changed.append("position")
        if b_host_wd is not None and t_host_wd is not None:
            if b_host_wd.diff_id != t_host_wd.diff_id:
                changed.append("wall_id")
        elif bo.host_wall_id != to.host_wall_id:
            changed.append("wall_id")
        if bo.opening.source != to.opening.source:
            changed.append("source")
        if bo.opening.status != to.opening.status:
            changed.append("status")

        kind = OpeningChangeKind.MODIFIED if changed else OpeningChangeKind.UNCHANGED
        od = OpeningDiff(
            diff_id=_make_diff_id("opening", bo.opening.id, to.opening.id),
            change_kind=kind,
            matched_by=method,
            baseline_id=bo.opening.id,
            target_id=to.opening.id,
            baseline_opening_type=bo.opening.opening_type,
            target_opening_type=to.opening.opening_type,
            baseline_wall_id=bo.host_wall_id,
            target_wall_id=to.host_wall_id,
            baseline_segment_id=bo.opening.segment_id,
            target_segment_id=to.opening.segment_id,
            baseline_start_m=bo.start_pt,
            baseline_end_m=bo.end_pt,
            target_start_m=to.start_pt,
            target_end_m=to.end_pt,
            baseline_swing_direction=bo.opening.swing_direction,
            target_swing_direction=to.opening.swing_direction,
            baseline_status=bo.opening.status,
            target_status=to.opening.status,
            baseline_source=bo.opening.source,
            target_source=to.opening.source,
            width_m=MetricDelta.from_values(bo.width_m, to.width_m),
            height_m=MetricDelta.from_values(bo.opening.height_m, to.opening.height_m),
            sill_height_m=MetricDelta.from_values(bo.opening.sill_height_m, to.opening.sill_height_m),
            area_m2=MetricDelta.from_values(bo.area_m2, to.area_m2),
            changed_fields=tuple(changed),
        )
        warns = _opening_structural_warnings(od, _effective_pair_host_type(b_host_wd, t_host_wd))
        if warns:
            structural_warnings.extend(warns)
            od = od.model_copy(update={"structural_warning_codes": tuple(w.code for w in warns)})
        return od

    for oid in sorted(set(b_op_map) & set(t_op_map)):
        opening_diffs.append(_build_matched_opening(b_op_map[oid], t_op_map[oid], MatchMethod.ID))
        matched_b_ops.add(oid)
        matched_t_ops.add(oid)

    if opts.mode == DiffMode.ID_AND_GEOMETRY:
        rem_bo = [o for o in b_openings if o.opening.id not in matched_b_ops]
        rem_to = [o for o in t_openings if o.opening.id not in matched_t_ops]
        op_candidates: list[tuple[float, str, str]] = []
        for bo in rem_bo:
            for to in rem_to:
                if _opening_angle_diff_deg(bo, to) > opts.wall_angle_tolerance_deg:
                    continue
                overlap_ratio, perp_dist, _ = _opening_span_metrics(bo, to)
                b_host = b_wall_to_diff.get(bo.host_wall_id or "")
                t_host = t_wall_to_diff.get(to.host_wall_id or "")
                eff_op_dist_tol = opts.opening_distance_tol_m
                if (
                    b_host is not None
                    and t_host is not None
                    and b_host.diff_id == t_host.diff_id
                ):
                    wall_widths = [
                        w
                        for w in (
                            b_host.measured_gap_m.baseline,
                            b_host.measured_gap_m.target,
                            b_host.thickness_m.baseline,
                            b_host.thickness_m.target,
                        )
                        if w is not None and w > 0.0
                    ]
                    if wall_widths:
                        eff_op_dist_tol = max(eff_op_dist_tol, max(wall_widths) + opts.tolerance_m)
                if perp_dist > eff_op_dist_tol:
                    continue
                if overlap_ratio < opts.opening_overlap_ratio:
                    continue
                score = 0.7 * overlap_ratio + 0.3 * (1.0 - perp_dist / eff_op_dist_tol)
                op_candidates.append((score, bo.opening.id, to.opening.id))
        for b_id, t_id, _ in _symmetric_greedy_match(op_candidates):
            opening_diffs.append(
                _build_matched_opening(b_op_map[b_id], t_op_map[t_id], MatchMethod.GEOMETRY)
            )
            matched_b_ops.add(b_id)
            matched_t_ops.add(t_id)

    for oid in sorted(set(b_op_map) - matched_b_ops):
        bo = b_op_map[oid]
        host_wd = b_wall_to_diff.get(bo.host_wall_id or "")
        matched_host = host_wd if (host_wd is not None and host_wd.matched_by != MatchMethod.NONE) else None
        b_wrec = b_wall_map.get(matched_host.baseline_id or "") if matched_host is not None else None
        t_wrec = t_wall_map.get(matched_host.target_id or "") if matched_host is not None else None
        both_poly = b_wrec is not None and b_wrec.poly is not None and t_wrec is not None and t_wrec.poly is not None
        is_bricked = _opening_on_retained_wall(bo, matched_host, t_wrec, opts.tolerance_m, both_have_poly=both_poly)
        okind = OpeningChangeKind.BRICKED_UP if is_bricked else OpeningChangeKind.REMOVED
        od = OpeningDiff(
            diff_id=_make_diff_id("opening", okind.value, bo.opening.id),
            change_kind=okind,
            matched_by=MatchMethod.NONE,
            baseline_id=bo.opening.id,
            baseline_opening_type=bo.opening.opening_type,
            baseline_wall_id=bo.host_wall_id,
            baseline_segment_id=bo.opening.segment_id,
            baseline_start_m=bo.start_pt,
            baseline_end_m=bo.end_pt,
            baseline_swing_direction=bo.opening.swing_direction,
            baseline_status=bo.opening.status,
            baseline_source=bo.opening.source,
            width_m=MetricDelta.from_values(bo.width_m, None),
            height_m=MetricDelta.from_values(bo.opening.height_m, None),
            sill_height_m=MetricDelta.from_values(bo.opening.sill_height_m, None),
            area_m2=MetricDelta.from_values(bo.area_m2, None),
        )
        if is_bricked and matched_host is not None:
            warns = _opening_structural_warnings(od, _effective_host_structural_type(matched_host))
            if warns:
                structural_warnings.extend(warns)
                od = od.model_copy(update={"structural_warning_codes": tuple(w.code for w in warns)})
        opening_diffs.append(od)

    for oid in sorted(set(t_op_map) - matched_t_ops):
        to = t_op_map[oid]
        host_wd = t_wall_to_diff.get(to.host_wall_id or "")
        matched_host = host_wd if (host_wd is not None and host_wd.matched_by != MatchMethod.NONE) else None
        b_wrec = b_wall_map.get(matched_host.baseline_id or "") if matched_host is not None else None
        t_wrec = t_wall_map.get(matched_host.target_id or "") if matched_host is not None else None
        both_poly = b_wrec is not None and b_wrec.poly is not None and t_wrec is not None and t_wrec.poly is not None
        is_pierced = _opening_on_retained_wall(to, matched_host, b_wrec, opts.tolerance_m, both_have_poly=both_poly)
        okind = OpeningChangeKind.PIERCED if is_pierced else OpeningChangeKind.ADDED
        od = OpeningDiff(
            diff_id=_make_diff_id("opening", okind.value, to.opening.id),
            change_kind=okind,
            matched_by=MatchMethod.NONE,
            target_id=to.opening.id,
            target_opening_type=to.opening.opening_type,
            target_wall_id=to.host_wall_id,
            target_segment_id=to.opening.segment_id,
            target_start_m=to.start_pt,
            target_end_m=to.end_pt,
            target_swing_direction=to.opening.swing_direction,
            target_status=to.opening.status,
            target_source=to.opening.source,
            width_m=MetricDelta.from_values(None, to.width_m),
            height_m=MetricDelta.from_values(None, to.opening.height_m),
            sill_height_m=MetricDelta.from_values(None, to.opening.sill_height_m),
            area_m2=MetricDelta.from_values(None, to.area_m2),
        )
        if is_pierced and matched_host is not None:
            warns = _opening_structural_warnings(od, _effective_host_structural_type(matched_host))
            if warns:
                structural_warnings.extend(warns)
                od = od.model_copy(update={"structural_warning_codes": tuple(w.code for w in warns)})
        opening_diffs.append(od)

    opening_diffs.sort(key=lambda o: (o.change_kind.value, o.baseline_id or "", o.target_id or ""))
    structural_warnings.sort(
        key=lambda w: (0 if w.severity == StructuralWarningSeverity.CRITICAL else 1, w.code, w.element_id)
    )

    # --- 4. Null-safe summary aggregation ---
    demo_areas = [wd.geometry_diff.demolished_area_m2 for wd in wall_diffs]
    add_areas = [wd.geometry_diff.added_area_m2 for wd in wall_diffs]
    total_demo_area: float | None = (
        None if any(a is None for a in demo_areas) else sum(a for a in demo_areas if a is not None)
    )
    total_add_area: float | None = (
        None if any(a is None for a in add_areas) else sum(a for a in add_areas if a is not None)
    )

    geometry_matched = (
        sum(1 for r in room_diffs if r.matched_by == MatchMethod.GEOMETRY)
        + sum(1 for w in wall_diffs if w.matched_by == MatchMethod.GEOMETRY)
        + sum(1 for o in opening_diffs if o.matched_by == MatchMethod.GEOMETRY)
    )

    summary = DiffSummary(
        rooms_unchanged=sum(1 for r in room_diffs if r.change_kind == ChangeKind.UNCHANGED),
        rooms_modified=sum(1 for r in room_diffs if r.change_kind == ChangeKind.MODIFIED),
        rooms_added=sum(1 for r in room_diffs if r.change_kind == ChangeKind.ADDED),
        rooms_removed=sum(1 for r in room_diffs if r.change_kind == ChangeKind.REMOVED),
        walls_unchanged=sum(1 for w in wall_diffs if w.change_kind == ChangeKind.UNCHANGED),
        walls_modified=sum(1 for w in wall_diffs if w.change_kind == ChangeKind.MODIFIED),
        walls_added=sum(1 for w in wall_diffs if w.change_kind == ChangeKind.ADDED),
        walls_removed=sum(1 for w in wall_diffs if w.change_kind == ChangeKind.REMOVED),
        openings_unchanged=sum(1 for o in opening_diffs if o.change_kind == OpeningChangeKind.UNCHANGED),
        openings_modified=sum(1 for o in opening_diffs if o.change_kind == OpeningChangeKind.MODIFIED),
        openings_added=sum(1 for o in opening_diffs if o.change_kind == OpeningChangeKind.ADDED),
        openings_removed=sum(1 for o in opening_diffs if o.change_kind == OpeningChangeKind.REMOVED),
        openings_bricked_up=sum(1 for o in opening_diffs if o.change_kind == OpeningChangeKind.BRICKED_UP),
        openings_pierced=sum(1 for o in opening_diffs if o.change_kind == OpeningChangeKind.PIERCED),
        geometry_matched_count=geometry_matched,
        total_floor_area_m2=MetricDelta.from_values(
            b_metrics.total_geometric_floor_area_m2, t_metrics.total_geometric_floor_area_m2
        ),
        total_volume_m3=MetricDelta.from_values(b_metrics.total_volume_m3, t_metrics.total_volume_m3),
        total_gross_wall_surface_m2=MetricDelta.from_values(
            b_metrics.total_gross_wall_surface_m2, t_metrics.total_gross_wall_surface_m2
        ),
        total_openings_area_m2=MetricDelta.from_values(
            b_metrics.total_openings_area_m2, t_metrics.total_openings_area_m2
        ),
        total_net_wall_surface_m2=MetricDelta.from_values(
            b_metrics.total_net_wall_surface_m2, t_metrics.total_net_wall_surface_m2
        ),
        total_demolished_wall_area_m2=total_demo_area,
        total_added_wall_area_m2=total_add_area,
        total_demolished_wall_length_m=sum(wd.geometry_diff.demolished_length_m for wd in wall_diffs),
        total_added_wall_length_m=sum(wd.geometry_diff.added_length_m for wd in wall_diffs),
        structural_warning_count=len(structural_warnings),
        critical_warning_count=sum(
            1 for w in structural_warnings if w.severity == StructuralWarningSeverity.CRITICAL
        ),
    )

    return ApartmentDiff(
        baseline_project_id=baseline.project_id,
        target_project_id=target.project_id,
        baseline_name=baseline.name,
        target_name=target.name,
        baseline_state=baseline.state,
        target_state=target.state,
        baseline_label=baseline_label,
        target_label=target_label,
        baseline_path=baseline_path,
        target_path=target_path,
        options=opts,
        coordinate_frame_warning=coord_warning,
        same_project_id=(baseline.project_id == target.project_id),
        summary=summary,
        rooms=tuple(room_diffs),
        walls=tuple(wall_diffs),
        openings=tuple(opening_diffs),
        structural_warnings=tuple(structural_warnings),
        baseline_metrics=b_metrics,
        target_metrics=t_metrics,
    )


# ---------------------------------------------------------------------------
# Public API: build_diff_scene
# ---------------------------------------------------------------------------


_LEGEND_ITEMS_ALL: tuple[DiffLegendItem, ...] = (
    DiffLegendItem(
        kind_key="existing",
        label_pl="Bez zmian / zachowane",
        stroke_hex="#475569",
        fill_hex="#e2e8f0",
        stroke_dasharray=None,
        hatch_pattern="none",
    ),
    DiffLegendItem(
        kind_key="demolished",
        label_pl="Wyburzenia / zamurowania",
        stroke_hex="#b91c1c",
        fill_hex="#fecaca",
        stroke_dasharray="8 4",
        hatch_pattern="diagonal_demo",
    ),
    DiffLegendItem(
        kind_key="added",
        label_pl="Nowe elementy / przebicia",
        stroke_hex="#15803d",
        fill_hex="#bbf7d0",
        stroke_dasharray=None,
        hatch_pattern="cross_new",
    ),
    DiffLegendItem(
        kind_key="modified",
        label_pl="Zmodyfikowane",
        stroke_hex="#b45309",
        fill_hex="#fde68a",
        stroke_dasharray="4 3",
        hatch_pattern="dashed_mod",
    ),
)

_OPENING_CHANGE_LABELS_PL: dict[OpeningChangeKind, str] = {
    OpeningChangeKind.UNCHANGED: "bez zmian",
    OpeningChangeKind.MODIFIED: "zmieniono",
    OpeningChangeKind.ADDED: "nowy",
    OpeningChangeKind.REMOVED: "usunięty",
    OpeningChangeKind.BRICKED_UP: "zamurowany",
    OpeningChangeKind.PIERCED: "wykuty",
}


def _legend_for_view(view_mode: DiffViewMode) -> tuple[DiffLegendItem, ...]:
    if view_mode == DiffViewMode.DEMOLITION:
        return tuple(i for i in _LEGEND_ITEMS_ALL if i.kind_key in ("existing", "demolished", "modified"))
    if view_mode == DiffViewMode.NEW_ELEMENTS:
        return tuple(i for i in _LEGEND_ITEMS_ALL if i.kind_key in ("existing", "added", "modified"))
    return _LEGEND_ITEMS_ALL


def build_diff_scene(
    diff: ApartmentDiff,
    baseline: Apartment,
    target: Apartment,
    *,
    view_mode: DiffViewMode = DiffViewMode.COMBINED,
) -> DiffSceneDTO:
    """Build a deterministic SVG Y-down ``DiffSceneDTO`` aligned across both compared states."""
    b_min_x, b_min_y, b_max_x, b_max_y = compute_apartment_bounds(baseline)
    t_min_x, t_min_y, t_max_x, t_max_y = compute_apartment_bounds(target)
    min_x = min(b_min_x, t_min_x)
    min_y = min(b_min_y, t_min_y)
    max_x = max(b_max_x, t_max_x)
    max_y = max(b_max_y, t_max_y)

    span_x = max(max_x - min_x, 0.5)
    span_y = max(max_y - min_y, 0.5)
    margin_x = SCENE_MARGIN_X_PX
    margin_y = SCENE_MARGIN_Y_PX
    footer_h = 140.0
    total_w = span_x * SCENE_PX_PER_METER + 2.0 * margin_x
    total_h = margin_y + span_y * SCENE_PX_PER_METER + footer_h

    def to_svg(pt: Point2D) -> ScenePoint:
        return ScenePoint(
            x=margin_x + (pt.x - min_x) * SCENE_PX_PER_METER,
            y=margin_y + (max_y - pt.y) * SCENE_PX_PER_METER,
        )

    def shape_to_svg(shape: PolygonShape2D) -> ScenePolygonShape:
        return ScenePolygonShape(
            exterior=tuple(to_svg(p) for p in shape.exterior),
            holes=tuple(tuple(to_svg(hp) for hp in h) for h in shape.holes),
        )

    scene_rooms: list[DiffSceneRoom] = []
    for rd in diff.rooms:
        if view_mode == DiffViewMode.DEMOLITION and rd.change_kind == ChangeKind.ADDED:
            continue
        if view_mode == DiffViewMode.NEW_ELEMENTS and rd.change_kind == ChangeKind.REMOVED:
            continue
        use_baseline = view_mode == DiffViewMode.DEMOLITION or rd.target_polygon_m is None
        shape = rd.baseline_polygon_m if use_baseline else rd.target_polygon_m
        if shape is None:
            continue
        if use_baseline:
            name = rd.baseline_name or rd.target_name or rd.diff_id
            elem_id = rd.baseline_id or rd.target_id or rd.diff_id
            area_val = rd.area_m2.baseline if rd.area_m2.baseline is not None else rd.area_m2.target
            lp_m = rd.baseline_label_point_m or rd.label_point_m
        else:
            name = rd.target_name or rd.baseline_name or rd.diff_id
            elem_id = rd.target_id or rd.baseline_id or rd.diff_id
            area_val = rd.area_m2.target if rd.area_m2.target is not None else rd.area_m2.baseline
            lp_m = rd.target_label_point_m or rd.label_point_m
        area_str = f"{format_pl_number(area_val, 2)} m²" if area_val is not None else "brak danych"
        suffix = ""
        if rd.change_kind == ChangeKind.REMOVED:
            suffix = " [USUNIĘTE]"
        elif rd.change_kind == ChangeKind.ADDED:
            suffix = " [NOWE]"
        elif rd.change_kind == ChangeKind.MODIFIED:
            suffix = " [ZMIANA]"
        scene_rooms.append(
            DiffSceneRoom(
                diff_id=rd.diff_id,
                element_id=elem_id,
                name=name,
                change_kind=rd.change_kind,
                matched_by=rd.matched_by,
                polygon_svg=shape_to_svg(shape),
                label_point_svg=to_svg(lp_m) if lp_m is not None else None,
                label_pl=f"{name} ({area_str}){suffix}",
            )
        )

    scene_walls: list[DiffSceneWall] = []
    for wd in diff.walls:
        if view_mode == DiffViewMode.DEMOLITION:
            elem_id = wd.baseline_id or wd.target_id or wd.diff_id
            stype = wd.baseline_structural_type or wd.target_structural_type or StructuralType.UNKNOWN
        else:
            elem_id = wd.target_id or wd.baseline_id or wd.diff_id
            stype = wd.target_structural_type or wd.baseline_structural_type or StructuralType.UNKNOWN
        has_warn = bool(wd.structural_warning_codes)
        gd = wd.geometry_diff
        metadata_only_mod = (
            wd.change_kind == ChangeKind.MODIFIED
            and not gd.demolished_polygons_m
            and not gd.added_polygons_m
        )

        if gd.retained_polygons_m:
            for poly in gd.retained_polygons_m:
                scene_walls.append(
                    DiffSceneWall(
                        diff_id=wd.diff_id,
                        element_id=elem_id,
                        change_kind=wd.change_kind,
                        layer_kind="existing",
                        matched_by=wd.matched_by,
                        structural_type=stype,
                        polygon_svg=shape_to_svg(poly),
                        axis_start_svg=to_svg(wd.baseline_axis_start_m) if wd.baseline_axis_start_m else None,
                        axis_end_svg=to_svg(wd.baseline_axis_end_m) if wd.baseline_axis_end_m else None,
                        hatch_pattern="dashed_mod" if metadata_only_mod else "none",
                        has_warning=has_warn,
                    )
                )
        if view_mode in (DiffViewMode.DEMOLITION, DiffViewMode.COMBINED) and gd.demolished_polygons_m:
            for poly in gd.demolished_polygons_m:
                scene_walls.append(
                    DiffSceneWall(
                        diff_id=wd.diff_id,
                        element_id=wd.baseline_id or elem_id,
                        change_kind=wd.change_kind,
                        layer_kind="demolished",
                        matched_by=wd.matched_by,
                        structural_type=wd.baseline_structural_type or stype,
                        polygon_svg=shape_to_svg(poly),
                        axis_start_svg=to_svg(wd.baseline_axis_start_m) if wd.baseline_axis_start_m else None,
                        axis_end_svg=to_svg(wd.baseline_axis_end_m) if wd.baseline_axis_end_m else None,
                        hatch_pattern="diagonal_demo",
                        has_warning=has_warn,
                    )
                )
        if view_mode in (DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED) and gd.added_polygons_m:
            for poly in gd.added_polygons_m:
                scene_walls.append(
                    DiffSceneWall(
                        diff_id=wd.diff_id,
                        element_id=wd.target_id or elem_id,
                        change_kind=wd.change_kind,
                        layer_kind="added",
                        matched_by=wd.matched_by,
                        structural_type=wd.target_structural_type or stype,
                        polygon_svg=shape_to_svg(poly),
                        axis_start_svg=to_svg(wd.target_axis_start_m) if wd.target_axis_start_m else None,
                        axis_end_svg=to_svg(wd.target_axis_end_m) if wd.target_axis_end_m else None,
                        hatch_pattern="cross_new",
                        has_warning=has_warn,
                    )
                )
        # Fallback for thickness=None walls (no polygons — render axis line honestly without fake width).
        if not gd.retained_polygons_m and not gd.demolished_polygons_m and not gd.added_polygons_m:
            if wd.change_kind == ChangeKind.REMOVED and view_mode in (
                DiffViewMode.DEMOLITION,
                DiffViewMode.COMBINED,
            ):
                if wd.baseline_axis_start_m and wd.baseline_axis_end_m:
                    scene_walls.append(
                        DiffSceneWall(
                            diff_id=wd.diff_id,
                            element_id=wd.baseline_id or elem_id,
                            change_kind=wd.change_kind,
                            layer_kind="demolished",
                            matched_by=wd.matched_by,
                            structural_type=wd.baseline_structural_type or stype,
                            axis_start_svg=to_svg(wd.baseline_axis_start_m),
                            axis_end_svg=to_svg(wd.baseline_axis_end_m),
                            hatch_pattern="diagonal_demo",
                            has_warning=has_warn,
                        )
                    )
            elif wd.change_kind == ChangeKind.ADDED and view_mode in (
                DiffViewMode.NEW_ELEMENTS,
                DiffViewMode.COMBINED,
            ):
                if wd.target_axis_start_m and wd.target_axis_end_m:
                    scene_walls.append(
                        DiffSceneWall(
                            diff_id=wd.diff_id,
                            element_id=wd.target_id or elem_id,
                            change_kind=wd.change_kind,
                            layer_kind="added",
                            matched_by=wd.matched_by,
                            structural_type=wd.target_structural_type or stype,
                            axis_start_svg=to_svg(wd.target_axis_start_m),
                            axis_end_svg=to_svg(wd.target_axis_end_m),
                            hatch_pattern="cross_new",
                            has_warning=has_warn,
                        )
                    )
            elif wd.change_kind in (ChangeKind.UNCHANGED, ChangeKind.MODIFIED):
                if view_mode == DiffViewMode.DEMOLITION:
                    as_pt = wd.baseline_axis_start_m or wd.target_axis_start_m
                    ae_pt = wd.baseline_axis_end_m or wd.target_axis_end_m
                else:
                    as_pt = wd.target_axis_start_m or wd.baseline_axis_start_m
                    ae_pt = wd.target_axis_end_m or wd.baseline_axis_end_m
                if as_pt and ae_pt:
                    scene_walls.append(
                        DiffSceneWall(
                            diff_id=wd.diff_id,
                            element_id=elem_id,
                            change_kind=wd.change_kind,
                            layer_kind="existing",
                            matched_by=wd.matched_by,
                            structural_type=stype,
                            axis_start_svg=to_svg(as_pt),
                            axis_end_svg=to_svg(ae_pt),
                            hatch_pattern="dashed_mod" if wd.change_kind == ChangeKind.MODIFIED else "none",
                            has_warning=has_warn,
                        )
                    )

    scene_openings: list[DiffSceneOpening] = []
    for od in diff.openings:
        if view_mode == DiffViewMode.DEMOLITION and od.change_kind in (
            OpeningChangeKind.ADDED,
            OpeningChangeKind.PIERCED,
        ):
            continue
        if view_mode == DiffViewMode.NEW_ELEMENTS and od.change_kind in (
            OpeningChangeKind.REMOVED,
            OpeningChangeKind.BRICKED_UP,
        ):
            continue
        use_baseline_op = view_mode == DiffViewMode.DEMOLITION or od.target_start_m is None
        s_pt = od.baseline_start_m if use_baseline_op else od.target_start_m
        e_pt = od.baseline_end_m if use_baseline_op else od.target_end_m
        if s_pt is None or e_pt is None:
            continue
        s_svg = to_svg(s_pt)
        e_svg = to_svg(e_pt)
        label_svg = ScenePoint(x=0.5 * (s_svg.x + e_svg.x), y=0.5 * (s_svg.y + e_svg.y))
        if use_baseline_op:
            elem_id = od.baseline_id or od.target_id or od.diff_id
            otype = od.baseline_opening_type or od.target_opening_type or OpeningType.DOOR
        else:
            elem_id = od.target_id or od.baseline_id or od.diff_id
            otype = od.target_opening_type or od.baseline_opening_type or OpeningType.DOOR
        kind_pl = _OPENING_CHANGE_LABELS_PL[od.change_kind]
        scene_openings.append(
            DiffSceneOpening(
                diff_id=od.diff_id,
                element_id=elem_id,
                change_kind=od.change_kind,
                matched_by=od.matched_by,
                opening_type=otype,
                start_svg=s_svg,
                end_svg=e_svg,
                label_svg=label_svg,
                label_pl=f"{elem_id} ({kind_pl})",
                has_warning=bool(od.structural_warning_codes),
            )
        )

    return DiffSceneDTO(
        baseline_project_id=diff.baseline_project_id,
        target_project_id=diff.target_project_id,
        baseline_state=diff.baseline_state,
        target_state=diff.target_state,
        view_mode=view_mode,
        bounds_m=SceneBounds(min_x=min_x, min_y=min_y, max_x=max_x, max_y=max_y),
        viewbox=SceneViewBox(x=0.0, y=0.0, width=total_w, height=total_h),
        transform=SceneTransformParams(
            min_x_m=min_x,
            max_y_m=max_y,
            margin_x_px=margin_x,
            margin_y_px=margin_y,
            scale_px_per_meter=SCENE_PX_PER_METER,
        ),
        coordinate_frame_warning=diff.coordinate_frame_warning,
        rooms=tuple(scene_rooms),
        walls=tuple(scene_walls),
        openings=tuple(scene_openings),
        legend_items=_legend_for_view(view_mode),
        structural_warnings=diff.structural_warnings,
    )
