"""Deterministic 2D/2.5D computational geometry engine for Scan2Plan AI (v0.1 & v0.2).

Design rules:
- Pure functions without mutating input data.
- Full floating-point precision during calculations (rounding ONLY in presentation helpers).
- Shapely objects are kept strictly internal and never exposed in public types.
- Local Cartesian coordinates: X right, Y up, Z height; internal units in meters.
- Explicitly separates room_boundary, wall_face, wall_axis, and wall_geometry.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from shapely import maximum_inscribed_circle
from shapely.geometry import (
    LineString,
    LinearRing,
    MultiPoint,
    Point,
    Polygon as ShapelyPolygon,
)
from shapely.ops import unary_union
from shapely.validation import explain_validity

from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    BoundarySegment,
    Opening,
    OpeningType,
    Point2D,
    Room,
    RoomMetrics,
    SwingDirection,
    ValidationIssue,
    ValidationSeverity,
    Vertex,
    Wall,
    WallMetrics,
)

LENGTH_EPSILON: float = 1e-9
AREA_EPSILON: float = 1e-9
MM_PER_METER: float = 1000.0
WALL_THICKNESS_TOLERANCE_M: float = 0.01  # 10 mm tolerance between measured gap and declared wall thickness
MIN_OPPOSING_FACE_COSINE: float = 0.7     # Max ~45 deg relative angle between two faces of the same wall

CoordinateLike = Point2D | Vertex | tuple[float, float]


class GeometryError(ValueError):
    """Raised when deterministic geometry calculation receives invalid input."""


@dataclass(frozen=True, slots=True)
class RoomPolygon:
    """Immutable public representation of a validated internal room_boundary polygon."""

    room_id: str
    vertex_ids: tuple[str, ...]
    coordinates: tuple[tuple[float, float], ...]
    bounds_m: tuple[float, float, float, float]
    label_point: Point2D


@dataclass(frozen=True, slots=True)
class WallGeometry:
    """Immutable public representation of physical wall_geometry and wall_axis."""

    wall_id: str
    face_segment_ids: tuple[str, ...]
    polygon_coordinates: tuple[tuple[float, float], ...] | None
    axis_start: Point2D | None
    axis_end: Point2D | None
    measured_gap_m: float | None
    min_gap_m: float | None
    max_gap_m: float | None
    footprint_area_m2: float | None


@dataclass(frozen=True, slots=True)
class OpeningGeometry:
    """Immutable 2D placement geometry for a door, window, or passage on a wall face."""

    opening_id: str
    opening_type: OpeningType
    segment_id: str
    start_point: Point2D
    end_point: Point2D
    width_m: float
    height_m: float | None
    area_m2: float | None
    swing_direction: SwingDirection
    inward_normal: tuple[float, float] | None
    opposite_segment_id: str | None = None
    opposite_start_point: Point2D | None = None
    opposite_end_point: Point2D | None = None


def format_pl_number(value: float, decimals: int = 2) -> str:
    """Presentation-only Polish decimal formatter using commercial ROUND_HALF_UP."""
    quant = Decimal("1") if decimals <= 0 else Decimal(f"1e-{decimals}")
    # Normalize IEEE-754 binary ULP noise (e.g. 32.434999999999995 -> 32.435) before HALF_UP
    normalized = Decimal(f"{value:.{max(decimals + 9, 12)}f}")
    rounded = normalized.quantize(quant, rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = Decimal("0").quantize(quant)
    return f"{rounded:.{decimals}f}".replace(".", ",")


def _extract_xy(point: CoordinateLike) -> tuple[float, float]:
    if isinstance(point, (Point2D, Vertex)):
        x, y = point.x, point.y
    elif isinstance(point, tuple) and len(point) == 2:
        x, y = float(point[0]), float(point[1])
    else:
        raise GeometryError(f"Nieprawidłowa reprezentacja punktu 2D: {point!r}")

    if not (math.isfinite(x) and math.isfinite(y)):
        raise GeometryError(f"Współrzędne punktu muszą być skończonymi liczbami: ({x}, {y})")
    return x, y


def _index_vertices(vertices: Mapping[str, Vertex] | Sequence[Vertex]) -> dict[str, Vertex]:
    if isinstance(vertices, Mapping):
        return dict(vertices)
    return {v.id: v for v in vertices}


def _to_shapely_polygon(polygon: RoomPolygon) -> ShapelyPolygon:
    return ShapelyPolygon(polygon.coordinates)


def _compute_interior_label_point(poly: ShapelyPolygon) -> Point2D:
    """Find a visually well-placed point guaranteed to lie strictly inside the polygon."""
    min_x, min_y, max_x, max_y = poly.bounds
    span = max(max_x - min_x, max_y - min_y, 1.0)
    tolerance = max(span * 1e-4, 1e-6)

    inscribed_center: Point | None = None
    inscribed_radius = 0.0
    try:
        mic = maximum_inscribed_circle(poly, tolerance=tolerance)
        if not mic.is_empty and len(mic.coords) >= 2:
            candidate = Point(mic.coords[0])
            if poly.contains(candidate):
                inscribed_center = candidate
                inscribed_radius = float(mic.length)
    except Exception:
        inscribed_center = None

    centroid = poly.centroid
    if poly.contains(centroid):
        centroid_clearance = float(centroid.distance(poly.boundary))
        if inscribed_center is None or centroid_clearance >= 0.75 * inscribed_radius:
            return Point2D(x=float(centroid.x), y=float(centroid.y))

    if inscribed_center is not None:
        return Point2D(x=float(inscribed_center.x), y=float(inscribed_center.y))

    rep = poly.representative_point()
    return Point2D(x=float(rep.x), y=float(rep.y))


def meters_to_millimeters(value_m: float) -> float:
    """Convert a length or coordinate value from meters to millimeters."""
    if not math.isfinite(value_m):
        raise GeometryError(f"Wartość w metrach musi być skończona: {value_m}")
    return value_m * MM_PER_METER


def millimeters_to_meters(value_mm: float) -> float:
    """Convert a length or coordinate value from millimeters to meters."""
    if not math.isfinite(value_mm):
        raise GeometryError(f"Wartość w milimetrach musi być skończona: {value_mm}")
    return value_mm / MM_PER_METER


def calculate_distance(p1: CoordinateLike, p2: CoordinateLike) -> float:
    """Calculate Euclidean distance between two 2D points in meters."""
    x1, y1 = _extract_xy(p1)
    x2, y2 = _extract_xy(p2)
    return math.hypot(x2 - x1, y2 - y1)


def calculate_segment_length(
    segment: BoundarySegment,
    vertices: Mapping[str, Vertex] | Sequence[Vertex],
) -> float:
    """Calculate length of a boundary segment in meters."""
    vertex_map = _index_vertices(vertices)
    if segment.start_vertex_id not in vertex_map:
        raise GeometryError(
            f"Odcinek '{segment.id}' odwołuje się do nieistniejącego narożnika "
            f"'{segment.start_vertex_id}'."
        )
    if segment.end_vertex_id not in vertex_map:
        raise GeometryError(
            f"Odcinek '{segment.id}' odwołuje się do nieistniejącego narożnika "
            f"'{segment.end_vertex_id}'."
        )
    return calculate_distance(
        vertex_map[segment.start_vertex_id],
        vertex_map[segment.end_vertex_id],
    )


def validate_room_polygon(
    room: Room,
    vertices: Mapping[str, Vertex] | Sequence[Vertex],
) -> list[ValidationIssue]:
    """Validate polygon topology and non-degeneracy for a single room without mutating input."""
    issues: list[ValidationIssue] = []
    vertex_map = _index_vertices(vertices)

    if len(room.vertex_ids) < 3 or len(set(room.vertex_ids)) < 3:
        issues.append(
            ValidationIssue(
                code="INSUFFICIENT_VERTICES",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Pomieszczenie '{room.id}' musi posiadać co najmniej 3 różne narożniki "
                    f"(podano {len(set(room.vertex_ids))} unikalnych)."
                ),
                affected_element_id=room.id,
            )
        )
        return issues

    if len(set(room.vertex_ids)) != len(room.vertex_ids):
        issues.append(
            ValidationIssue(
                code="DUPLICATE_ROOM_VERTEX",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Obrys pomieszczenia '{room.id}' zawiera powtórzone identyfikatory narożników."
                ),
                affected_element_id=room.id,
            )
        )
        return issues

    coords: list[tuple[float, float]] = []
    missing_refs: list[str] = []
    non_finite_refs: list[str] = []

    for vid in room.vertex_ids:
        v = vertex_map.get(vid)
        if v is None:
            missing_refs.append(vid)
            continue
        if not (math.isfinite(v.x) and math.isfinite(v.y)):
            non_finite_refs.append(vid)
            continue
        coords.append((v.x, v.y))

    if missing_refs:
        for vid in missing_refs:
            issues.append(
                ValidationIssue(
                    code="MISSING_VERTEX_REFERENCE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Pomieszczenie '{room.id}' odwołuje się do nieistniejącego "
                        f"narożnika '{vid}'."
                    ),
                    affected_element_id=room.id,
                )
            )
        return issues

    if non_finite_refs:
        for vid in non_finite_refs:
            issues.append(
                ValidationIssue(
                    code="NON_FINITE_COORDINATE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Narożnik '{vid}' pomieszczenia '{room.id}' posiada nieskończone "
                        f"lub nieokreślone współrzędne (NaN/Infinity)."
                    ),
                    affected_element_id=vid,
                )
            )
        return issues

    n = len(coords)
    for i in range(n):
        p1 = coords[i]
        p2 = coords[(i + 1) % n]
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) <= LENGTH_EPSILON:
            issues.append(
                ValidationIssue(
                    code="ZERO_LENGTH_EDGE",
                    severity=ValidationSeverity.ERROR,
                    message=(
                        f"Pomieszczenie '{room.id}' posiada krawędź o zerowej długości "
                        f"pomiędzy narożnikami '{room.vertex_ids[i]}' i "
                        f"'{room.vertex_ids[(i + 1) % n]}'."
                    ),
                    affected_element_id=room.id,
                )
            )
            return issues

    hull_area = float(MultiPoint(coords).convex_hull.area)
    if hull_area <= AREA_EPSILON:
        issues.append(
            ValidationIssue(
                code="ZERO_AREA_POLYGON",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Pomieszczenie '{room.id}' posiada zerową powierzchnię geometryczną "
                    f"(współliniowe lub zdegenerowane narożniki)."
                ),
                affected_element_id=room.id,
            )
        )
        return issues

    ring = LinearRing(coords)
    poly = ShapelyPolygon(coords)

    if not ring.is_simple:
        issues.append(
            ValidationIssue(
                code="SELF_INTERSECTING_POLYGON",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Obrys pomieszczenia '{room.id}' przecina sam siebie (samoprzecięcie)."
                ),
                affected_element_id=room.id,
            )
        )
        return issues

    if not poly.is_valid:
        reason = explain_validity(poly)
        is_self_intersect = "self-intersection" in reason.lower()
        issues.append(
            ValidationIssue(
                code="SELF_INTERSECTING_POLYGON" if is_self_intersect else "INVALID_POLYGON",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Nieprawidłowa geometria wielokąta pomieszczenia '{room.id}': {reason}."
                ),
                affected_element_id=room.id,
            )
        )
        return issues

    if float(poly.area) <= AREA_EPSILON:
        issues.append(
            ValidationIssue(
                code="ZERO_AREA_POLYGON",
                severity=ValidationSeverity.ERROR,
                message=(
                    f"Pomieszczenie '{room.id}' posiada zerową powierzchnię geometryczną "
                    f"(współliniowe lub zdegenerowane narożniki)."
                ),
                affected_element_id=room.id,
            )
        )
        return issues

    return issues


def build_room_polygon(
    room: Room,
    vertices: Mapping[str, Vertex] | Sequence[Vertex],
) -> RoomPolygon:
    """Build a validated immutable RoomPolygon without exposing Shapely types."""
    issues = validate_room_polygon(room, vertices)
    if issues:
        messages = "; ".join(issue.message for issue in issues)
        raise GeometryError(messages)

    vertex_map = _index_vertices(vertices)
    coords = tuple((vertex_map[vid].x, vertex_map[vid].y) for vid in room.vertex_ids)
    poly = ShapelyPolygon(coords)
    min_x, min_y, max_x, max_y = poly.bounds
    label_point = _compute_interior_label_point(poly)

    return RoomPolygon(
        room_id=room.id,
        vertex_ids=tuple(room.vertex_ids),
        coordinates=coords,
        bounds_m=(float(min_x), float(min_y), float(max_x), float(max_y)),
        label_point=label_point,
    )


def compute_segment_outward_normal(
    polygon: RoomPolygon,
    p1: tuple[float, float],
    p2: tuple[float, float],
) -> tuple[float, float]:
    """Compute unit normal pointing OUTWARD from polygon along edge (p1, p2).

    Invariant to edge direction (p1->p2 vs p2->p1) and polygon winding (CW vs CCW).
    """
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    length = math.hypot(dx, dy)
    if length <= LENGTH_EPSILON:
        raise GeometryError(
            "Nie można wyznaczyć wektora normalnego dla krawędzi o zerowej długości."
        )

    n1 = (-dy / length, dx / length)
    n2 = (dy / length, -dx / length)
    mid_x = (p1[0] + p2[0]) / 2.0
    mid_y = (p1[1] + p2[1]) / 2.0

    poly = _to_shapely_polygon(polygon)
    min_x, min_y, max_x, max_y = polygon.bounds_m
    min_span = min(max_x - min_x, max_y - min_y)
    probe = min(length * 1e-3, min_span * 0.1, 1e-3)
    if probe > 0.0:
        pt1 = Point(mid_x + n1[0] * probe, mid_y + n1[1] * probe)
        pt2 = Point(mid_x + n2[0] * probe, mid_y + n2[1] * probe)
        c1 = poly.contains(pt1)
        c2 = poly.contains(pt2)
        if c1 and not c2:
            return n2
        if c2 and not c1:
            return n1

    # Fallback via polygon winding, aligned to the matching boundary edge orientation
    coords = polygon.coordinates
    n = len(coords)
    signed_area_2 = sum(
        coords[i][0] * coords[(i + 1) % n][1] - coords[(i + 1) % n][0] * coords[i][1]
        for i in range(n)
    )
    edge_sign = 1.0
    for i in range(n):
        ea = coords[i]
        eb = coords[(i + 1) % n]
        direct = max(
            math.hypot(ea[0] - p1[0], ea[1] - p1[1]),
            math.hypot(eb[0] - p2[0], eb[1] - p2[1]),
        )
        reverse = max(
            math.hypot(ea[0] - p2[0], ea[1] - p2[1]),
            math.hypot(eb[0] - p1[0], eb[1] - p1[1]),
        )
        if direct <= LENGTH_EPSILON * 100.0:
            edge_sign = 1.0
            break
        if reverse <= LENGTH_EPSILON * 100.0:
            edge_sign = -1.0
            break

    # For CCW polygon (signed_area_2 > 0) and forward edge (edge_sign > 0), right normal n2 is outward
    use_n2 = (signed_area_2 * edge_sign) > 0.0
    return n2 if use_n2 else n1


def calculate_room_area(polygon: RoomPolygon) -> float:
    """Calculate geometric floor area of a room polygon in square meters."""
    poly = _to_shapely_polygon(polygon)
    if not poly.is_valid or float(poly.area) <= AREA_EPSILON:
        raise GeometryError(
            f"Nie można obliczyć pola nieprawidłowego wielokąta '{polygon.room_id}'."
        )
    return float(poly.area)


def calculate_room_perimeter(polygon: RoomPolygon) -> float:
    """Calculate geometric perimeter of a room polygon in meters."""
    poly = _to_shapely_polygon(polygon)
    if not poly.is_valid or float(poly.area) <= AREA_EPSILON:
        raise GeometryError(
            f"Nie można obliczyć obwodu nieprawidłowego wielokąta '{polygon.room_id}'."
        )
    return float(poly.exterior.length)


def calculate_room_volume(area_m2: float, height_m: float | None) -> float | None:
    """Calculate room volume in cubic meters. Returns None when height is unknown."""
    if not math.isfinite(area_m2) or area_m2 <= 0.0:
        raise GeometryError(f"Powierzchnia pomieszczenia musi być dodatnią liczbą: {area_m2}")
    if height_m is None:
        return None
    if not math.isfinite(height_m) or height_m <= 0.0:
        raise GeometryError(f"Wysokość pomieszczenia musi być dodatnią liczbą: {height_m}")
    return area_m2 * height_m


def calculate_gross_wall_surface(perimeter_m: float, height_m: float | None) -> float | None:
    """Calculate gross wall surface area (perimeter * height) in m²."""
    if not math.isfinite(perimeter_m) or perimeter_m <= 0.0:
        raise GeometryError(f"Obwód pomieszczenia musi być dodatnią liczbą: {perimeter_m}")
    if height_m is None:
        return None
    if not math.isfinite(height_m) or height_m <= 0.0:
        raise GeometryError(f"Wysokość pomieszczenia musi być dodatnią liczbą: {height_m}")
    return perimeter_m * height_m


def calculate_net_wall_surface(
    gross_wall_surface_m2: float | None,
    openings_area_m2: float | None,
) -> float | None:
    """Calculate net wall surface area (gross - openings). Returns None if either input is unknown."""
    if gross_wall_surface_m2 is None or openings_area_m2 is None:
        return None
    if not math.isfinite(gross_wall_surface_m2) or gross_wall_surface_m2 <= 0.0:
        raise GeometryError(
            f"Powierzchnia ścian brutto musi być dodatnią liczbą: {gross_wall_surface_m2}"
        )
    if not math.isfinite(openings_area_m2) or openings_area_m2 < 0.0:
        raise GeometryError(
            f"Powierzchnia otworów musi być nieujemną liczbą: {openings_area_m2}"
        )
    net = gross_wall_surface_m2 - openings_area_m2
    if net < -AREA_EPSILON:
        raise GeometryError(
            f"Suma powierzchni otworów ({openings_area_m2:.4f} m²) przekracza powierzchnię "
            f"ścian brutto ({gross_wall_surface_m2:.4f} m²)."
        )
    return max(0.0, net)


def calculate_point_along_endpoints(
    start: CoordinateLike,
    end: CoordinateLike,
    distance_m: float,
    from_end: bool = False,
) -> Point2D:
    """Calculate a 2D point located at distance_m along the segment from start or end."""
    if not math.isfinite(distance_m):
        raise GeometryError(f"Odległość wzdłuż odcinka musi być skończoną liczbą: {distance_m}")

    x1, y1 = _extract_xy(start)
    x2, y2 = _extract_xy(end)
    length = math.hypot(x2 - x1, y2 - y1)

    if length <= LENGTH_EPSILON:
        raise GeometryError("Nie można wyznaczyć punktu na odcinku o zerowej długości.")

    if distance_m < -LENGTH_EPSILON:
        raise GeometryError(
            f"Odległość wzdłuż odcinka nie może być ujemna (podano {distance_m} m)."
        )
    if distance_m > length + LENGTH_EPSILON:
        raise GeometryError(
            f"Odległość {distance_m} m przekracza długość odcinka ({length} m)."
        )

    clamped = min(max(distance_m, 0.0), length)
    ratio = clamped / length
    if from_end:
        x = x2 + ratio * (x1 - x2)
        y = y2 + ratio * (y1 - y2)
    else:
        x = x1 + ratio * (x2 - x1)
        y = y1 + ratio * (y2 - y1)

    return Point2D(x=x, y=y)


def calculate_point_along_segment(
    apartment: Apartment,
    segment_id: str,
    reference_vertex_id: str,
    distance_m: float,
) -> Point2D:
    """Calculate a point along a named boundary segment measured from one of its endpoints."""
    segment_map = {seg.id: seg for seg in apartment.boundary_segments}
    segment = segment_map.get(segment_id)
    if segment is None:
        raise GeometryError(f"Nie znaleziono odcinka o identyfikatorze '{segment_id}'.")

    if reference_vertex_id == segment.start_vertex_id:
        from_end = False
    elif reference_vertex_id == segment.end_vertex_id:
        from_end = True
    else:
        raise GeometryError(
            f"Narożnik referencyjny '{reference_vertex_id}' nie należy do odcinka '{segment_id}' "
            f"(końce: '{segment.start_vertex_id}', '{segment.end_vertex_id}')."
        )

    vertex_map = _index_vertices(apartment.vertices)
    start_vertex = vertex_map.get(segment.start_vertex_id)
    end_vertex = vertex_map.get(segment.end_vertex_id)
    if start_vertex is None:
        raise GeometryError(
            f"Odcinek '{segment_id}' odwołuje się do nieistniejącego narożnika "
            f"'{segment.start_vertex_id}'."
        )
    if end_vertex is None:
        raise GeometryError(
            f"Odcinek '{segment_id}' odwołuje się do nieistniejącego narożnika "
            f"'{segment.end_vertex_id}'."
        )

    return calculate_point_along_endpoints(
        start=start_vertex,
        end=end_vertex,
        distance_m=distance_m,
        from_end=from_end,
    )


def get_room_boundary_segments(apartment: Apartment, room: Room) -> list[BoundarySegment]:
    """Return ordered BoundarySegments matching the edges of room.vertex_ids."""
    edge_lookup: dict[frozenset[str], BoundarySegment] = {}
    for seg in apartment.boundary_segments:
        pair = frozenset((seg.start_vertex_id, seg.end_vertex_id))
        if pair not in edge_lookup:
            edge_lookup[pair] = seg

    ordered: list[BoundarySegment] = []
    n = len(room.vertex_ids)
    for i in range(n):
        u = room.vertex_ids[i]
        v = room.vertex_ids[(i + 1) % n]
        seg = edge_lookup.get(frozenset((u, v)))
        if seg is None:
            raise GeometryError(
                f"Brak odcinka obrysu dla krawędzi ('{u}', '{v}') w pomieszczeniu '{room.id}'."
            )
        ordered.append(seg)
    return ordered


def map_segments_to_rooms(apartment: Apartment) -> dict[str, list[Room]]:
    """Map each BoundarySegment ID to the Room(s) whose boundary uses it."""
    pair_to_seg_id: dict[frozenset[str], str] = {}
    for seg in apartment.boundary_segments:
        pair = frozenset((seg.start_vertex_id, seg.end_vertex_id))
        if pair not in pair_to_seg_id:
            pair_to_seg_id[pair] = seg.id

    mapping: dict[str, list[Room]] = {seg.id: [] for seg in apartment.boundary_segments}
    for room in apartment.rooms:
        n = len(room.vertex_ids)
        if n < 2:
            continue
        for i in range(n):
            u = room.vertex_ids[i]
            v = room.vertex_ids[(i + 1) % n]
            seg_id = pair_to_seg_id.get(frozenset((u, v)))
            if seg_id is not None and room not in mapping[seg_id]:
                mapping[seg_id].append(room)
    return mapping


def check_rooms_overlap(polygons: Sequence[RoomPolygon]) -> list[tuple[str, str, float]]:
    """Return all pairs of rooms whose interior polygons overlap with area > AREA_EPSILON."""
    shapely_polys = [(p.room_id, _to_shapely_polygon(p)) for p in polygons]
    overlaps: list[tuple[str, str, float]] = []
    count = len(shapely_polys)
    for i in range(count):
        id_a, poly_a = shapely_polys[i]
        for j in range(i + 1, count):
            id_b, poly_b = shapely_polys[j]
            inter_area = float(poly_a.intersection(poly_b).area)
            if inter_area > AREA_EPSILON:
                overlaps.append((id_a, id_b, inter_area))
    return overlaps


def check_rooms_shared_edges(polygons: Sequence[RoomPolygon]) -> list[tuple[str, str, float]]:
    """Return pairs of rooms whose boundaries touch along a shared linear segment (> LENGTH_EPSILON)."""
    shapely_polys = [(p.room_id, _to_shapely_polygon(p)) for p in polygons]
    shared: list[tuple[str, str, float]] = []
    count = len(shapely_polys)
    for i in range(count):
        id_a, poly_a = shapely_polys[i]
        for j in range(i + 1, count):
            id_b, poly_b = shapely_polys[j]
            boundary_inter = poly_a.boundary.intersection(poly_b.boundary)
            shared_len = float(boundary_inter.length)
            if shared_len > LENGTH_EPSILON:
                shared.append((id_a, id_b, shared_len))
    return shared


def is_opening_on_shared_room_boundary(
    opening: Opening,
    apartment: Apartment,
    poly_a: RoomPolygon,
    poly_b: RoomPolygon,
) -> bool:
    """Verify geometrically that an opening segment lies on the shared boundary of two rooms."""
    try:
        ogeom = calculate_opening_geometry(apartment, opening)
    except GeometryError:
        return False

    shared_geom = _to_shapely_polygon(poly_a).boundary.intersection(
        _to_shapely_polygon(poly_b).boundary
    )
    if shared_geom.is_empty or float(shared_geom.length) <= LENGTH_EPSILON:
        return False

    op_line = LineString(
        [(ogeom.start_point.x, ogeom.start_point.y), (ogeom.end_point.x, ogeom.end_point.y)]
    )
    overlap_len = float(op_line.intersection(shared_geom).length)
    return overlap_len >= ogeom.width_m - 1e-6


def shared_room_boundary_covered_by_passages(
    apartment: Apartment,
    poly_a: RoomPolygon,
    poly_b: RoomPolygon,
) -> bool:
    """Verify that the entire zero-thickness shared boundary between two rooms is covered by PASSAGE openings."""
    shared_geom = _to_shapely_polygon(poly_a).boundary.intersection(
        _to_shapely_polygon(poly_b).boundary
    )
    shared_len = float(shared_geom.length)
    if shared_geom.is_empty or shared_len <= LENGTH_EPSILON:
        return False

    target_pair = frozenset((poly_a.room_id, poly_b.room_id))
    covered_parts = []
    for op in apartment.openings:
        if op.opening_type != OpeningType.PASSAGE:
            continue
        if frozenset(op.connects_room_ids) != target_pair:
            continue
        try:
            ogeom = calculate_opening_geometry(apartment, op)
        except GeometryError:
            continue
        op_line = LineString(
            [(ogeom.start_point.x, ogeom.start_point.y), (ogeom.end_point.x, ogeom.end_point.y)]
        )
        part = op_line.intersection(shared_geom)
        if not part.is_empty and float(part.length) > LENGTH_EPSILON:
            covered_parts.append(part)

    if not covered_parts:
        return False
    covered_len = float(unary_union(covered_parts).length)
    return covered_len >= shared_len - 1e-6


def build_wall_geometry(apartment: Apartment, wall: Wall) -> WallGeometry:
    """Deterministically construct wall_geometry and wall_axis for a physical Wall.

    - 2-face shared wall: projects both faces onto their mean axis direction, rejects
      disjoint faces without longitudinal overlap, clips both faces to the shared
      overlap interval [t_start, t_end], and computes local thickness, axis, and footprint
      strictly over that overlap zone (accurately supporting unequal and tapered walls).
    - 1-face exterior wall: offsets outward from the parent room by thickness_m;
      returns None polygon/axis if thickness_m is None (never invents thickness).
    """
    segment_map = {seg.id: seg for seg in apartment.boundary_segments}
    vertex_map = _index_vertices(apartment.vertices)

    if len(wall.face_segment_ids) not in (1, 2):
        raise GeometryError(
            f"Ściana '{wall.id}' musi być powiązana z 1 lub 2 licami (podano {len(wall.face_segment_ids)})."
        )

    for seg_id in wall.face_segment_ids:
        if seg_id not in segment_map:
            raise GeometryError(
                f"Ściana '{wall.id}' odwołuje się do nieistniejącego odcinka '{seg_id}'."
            )

    if len(wall.face_segment_ids) == 1:
        seg = segment_map[wall.face_segment_ids[0]]
        vs = vertex_map.get(seg.start_vertex_id)
        ve = vertex_map.get(seg.end_vertex_id)
        if vs is None or ve is None:
            raise GeometryError(f"Brak narożników dla odcinka '{seg.id}' w ścianie '{wall.id}'.")

        if wall.thickness_m is None:
            return WallGeometry(
                wall_id=wall.id,
                face_segment_ids=wall.face_segment_ids,
                polygon_coordinates=None,
                axis_start=wall.axis_start,
                axis_end=wall.axis_end,
                measured_gap_m=None,
                min_gap_m=None,
                max_gap_m=None,
                footprint_area_m2=None,
            )

        if not math.isfinite(wall.thickness_m) or wall.thickness_m <= 0.0:
            raise GeometryError(
                f"Nieprawidłowa grubość ściany '{wall.id}': {wall.thickness_m} m."
            )

        seg_rooms = map_segments_to_rooms(apartment).get(seg.id, [])
        if not seg_rooms:
            raise GeometryError(
                f"Odcinek '{seg.id}' ściany '{wall.id}' nie należy do żadnego pomieszczenia."
            )

        room_poly = build_room_polygon(seg_rooms[0], vertex_map)
        p1 = (vs.x, vs.y)
        p2 = (ve.x, ve.y)
        nx, ny = compute_segment_outward_normal(room_poly, p1, p2)

        t = wall.thickness_m
        p1_out = (p1[0] + nx * t, p1[1] + ny * t)
        p2_out = (p2[0] + nx * t, p2[1] + ny * t)
        coords = (p1, p2, p2_out, p1_out)
        poly = ShapelyPolygon(coords)

        axis_start = wall.axis_start or Point2D(x=p1[0] + nx * t * 0.5, y=p1[1] + ny * t * 0.5)
        axis_end = wall.axis_end or Point2D(x=p2[0] + nx * t * 0.5, y=p2[1] + ny * t * 0.5)

        return WallGeometry(
            wall_id=wall.id,
            face_segment_ids=wall.face_segment_ids,
            polygon_coordinates=coords,
            axis_start=axis_start,
            axis_end=axis_end,
            measured_gap_m=t,
            min_gap_m=t,
            max_gap_m=t,
            footprint_area_m2=float(poly.area),
        )

    # 2-face shared wall between two rooms
    seg1 = segment_map[wall.face_segment_ids[0]]
    seg2 = segment_map[wall.face_segment_ids[1]]

    a1_v = vertex_map.get(seg1.start_vertex_id)
    b1_v = vertex_map.get(seg1.end_vertex_id)
    a2_v = vertex_map.get(seg2.start_vertex_id)
    b2_v = vertex_map.get(seg2.end_vertex_id)
    if a1_v is None or b1_v is None or a2_v is None or b2_v is None:
        raise GeometryError(f"Brak narożników dla lic ściany '{wall.id}'.")

    a1, b1 = (a1_v.x, a1_v.y), (b1_v.x, b1_v.y)
    a2, b2 = (a2_v.x, a2_v.y), (b2_v.x, b2_v.y)

    len1 = math.hypot(b1[0] - a1[0], b1[1] - a1[1])
    len2 = math.hypot(b2[0] - a2[0], b2[1] - a2[1])
    if len1 <= LENGTH_EPSILON or len2 <= LENGTH_EPSILON:
        raise GeometryError(f"Zerowa długość lica w ścianie '{wall.id}'.")

    u1 = ((b1[0] - a1[0]) / len1, (b1[1] - a1[1]) / len1)
    u2 = ((b2[0] - a2[0]) / len2, (b2[1] - a2[1]) / len2)

    # Align seg2 direction with seg1
    dot_u = u1[0] * u2[0] + u1[1] * u2[1]
    if dot_u < 0.0:
        a2, b2 = b2, a2
        u2 = (-u2[0], -u2[1])
        dot_u = -dot_u

    if dot_u < MIN_OPPOSING_FACE_COSINE:
        raise GeometryError(
            f"Lica '{seg1.id}' i '{seg2.id}' ściany '{wall.id}' nie są naprzeciwległe "
            f"(zbyt duży kąt względny)."
        )

    ux_sum = u1[0] + u2[0]
    uy_sum = u1[1] + u2[1]
    u_norm = math.hypot(ux_sum, uy_sum)
    axis_u = (ux_sum / u_norm, uy_sum / u_norm)
    axis_n = (-axis_u[1], axis_u[0])

    # Project endpoints onto shared axis direction to verify longitudinal overlap exists
    t_a1 = 0.0
    t_b1 = (b1[0] - a1[0]) * axis_u[0] + (b1[1] - a1[1]) * axis_u[1]
    t_a2 = (a2[0] - a1[0]) * axis_u[0] + (a2[1] - a1[1]) * axis_u[1]
    t_b2 = (b2[0] - a1[0]) * axis_u[0] + (b2[1] - a1[1]) * axis_u[1]

    t_start = max(min(t_a1, t_b1), min(t_a2, t_b2))
    t_end = min(max(t_a1, t_b1), max(t_a2, t_b2))
    if t_end - t_start <= LENGTH_EPSILON:
        raise GeometryError(
            f"Lica '{seg1.id}' i '{seg2.id}' ściany '{wall.id}' nie pokrywają się wzdłuż "
            f"osi ściany (rozłączne odcinki)."
        )

    # Trim only unambiguous longitudinal overhangs where BOTH face directions agree;
    # preserve exact full end caps when endpoints lie within the taper normal cone.
    s1_start, s1_end = 0.0, len1
    s2_start, s2_end = 0.0, len2

    vs_x, vs_y = a2[0] - a1[0], a2[1] - a1[1]
    d1_s = vs_x * u1[0] + vs_y * u1[1]
    d2_s = vs_x * u2[0] + vs_y * u2[1]
    if d1_s > LENGTH_EPSILON and d2_s > LENGTH_EPSILON:
        s1_start = d1_s
    elif d1_s < -LENGTH_EPSILON and d2_s < -LENGTH_EPSILON:
        s2_start = -d2_s

    ve_x, ve_y = b2[0] - b1[0], b2[1] - b1[1]
    d1_e = ve_x * u1[0] + ve_y * u1[1]
    d2_e = ve_x * u2[0] + ve_y * u2[1]
    if d1_e < -LENGTH_EPSILON and d2_e < -LENGTH_EPSILON:
        s1_end = len1 + d1_e
    elif d1_e > LENGTH_EPSILON and d2_e > LENGTH_EPSILON:
        s2_end = len2 - d2_e

    if (
        s1_start < -LENGTH_EPSILON
        or s1_end > len1 + LENGTH_EPSILON
        or s2_start < -LENGTH_EPSILON
        or s2_end > len2 + LENGTH_EPSILON
        or (s1_end - s1_start) <= LENGTH_EPSILON
        or (s2_end - s2_start) <= LENGTH_EPSILON
    ):
        raise GeometryError(
            f"Lica '{seg1.id}' i '{seg2.id}' ściany '{wall.id}' nie pokrywają się wzdłuż "
            f"osi ściany (rozłączne odcinki)."
        )

    p1_start = (a1[0] + s1_start * u1[0], a1[1] + s1_start * u1[1])
    p1_end = (a1[0] + s1_end * u1[0], a1[1] + s1_end * u1[1])
    p2_start = (a2[0] + s2_start * u2[0], a2[1] + s2_start * u2[1])
    p2_end = (a2[0] + s2_end * u2[0], a2[1] + s2_end * u2[1])

    quad = (p1_start, p1_end, p2_end, p2_start)
    ring = LinearRing(quad)
    wall_poly = ShapelyPolygon(quad)
    if not ring.is_simple or not wall_poly.is_valid or float(wall_poly.area) <= AREA_EPSILON:
        raise GeometryError(
            f"Nie można zbudować poprawnego wielokąta fizycznej ściany '{wall.id}' "
            f"pomiędzy odcinkami '{seg1.id}' i '{seg2.id}' (zerowa grubość lub samoprzecięcie)."
        )

    gap_start = abs(
        (p2_start[0] - p1_start[0]) * axis_n[0] + (p2_start[1] - p1_start[1]) * axis_n[1]
    )
    gap_end = abs(
        (p2_end[0] - p1_end[0]) * axis_n[0] + (p2_end[1] - p1_end[1]) * axis_n[1]
    )
    line_min_dist = float(
        LineString([p1_start, p1_end]).distance(LineString([p2_start, p2_end]))
    )
    min_gap = min(gap_start, gap_end, line_min_dist)
    max_gap = max(gap_start, gap_end)
    mean_gap = 0.5 * (gap_start + gap_end)

    axis_start = wall.axis_start or Point2D(
        x=(p1_start[0] + p2_start[0]) * 0.5,
        y=(p1_start[1] + p2_start[1]) * 0.5,
    )
    axis_end = wall.axis_end or Point2D(
        x=(p1_end[0] + p2_end[0]) * 0.5,
        y=(p1_end[1] + p2_end[1]) * 0.5,
    )

    return WallGeometry(
        wall_id=wall.id,
        face_segment_ids=wall.face_segment_ids,
        polygon_coordinates=quad,
        axis_start=axis_start,
        axis_end=axis_end,
        measured_gap_m=mean_gap,
        min_gap_m=min_gap,
        max_gap_m=max_gap,
        footprint_area_m2=float(wall_poly.area),
    )


def calculate_wall_axis(apartment: Apartment, wall: Wall) -> tuple[Point2D, Point2D] | None:
    """Return the centerline (wall_axis) endpoints of a physical Wall, or None if indeterminate."""
    geom = build_wall_geometry(apartment, wall)
    if geom.axis_start is None or geom.axis_end is None:
        return None
    return geom.axis_start, geom.axis_end


def check_wall_room_overlap(
    wall_geom: WallGeometry,
    room_polygons: Sequence[RoomPolygon],
) -> list[tuple[str, float]]:
    """Return rooms whose interior polygon overlaps wall_geom.polygon_coordinates."""
    if wall_geom.polygon_coordinates is None:
        return []
    wall_poly = ShapelyPolygon(wall_geom.polygon_coordinates)
    overlaps: list[tuple[str, float]] = []
    for rp in room_polygons:
        inter_area = float(wall_poly.intersection(_to_shapely_polygon(rp)).area)
        if inter_area > AREA_EPSILON:
            overlaps.append((rp.room_id, inter_area))
    return overlaps


def get_shared_wall_for_opening(apartment: Apartment, opening: Opening) -> Wall | None:
    """Return the 2-face Wall traversed by an opening, if applicable."""
    if opening.wall_id is not None:
        for w in apartment.walls:
            if w.id == opening.wall_id and len(w.face_segment_ids) == 2 and opening.segment_id in w.face_segment_ids:
                return w
        return None
    for w in apartment.walls:
        if len(w.face_segment_ids) == 2 and opening.segment_id in w.face_segment_ids:
            return w
    return None


def project_opening_to_opposite_face(
    apartment: Apartment,
    opening: Opening,
    wall: Wall,
) -> tuple[BoundarySegment, Point2D, Point2D, float, float, float]:
    """Project an opening from its source face onto the opposite face of a 2-face Wall.

    Returns ``(opposite_segment, opp_start_pt, opp_end_pt, opp_t0, opp_t1, opp_seg_length)``
    where ``opp_t0 <= opp_t1`` are scalar distances along ``opposite_segment`` from its start vertex.
    """
    if len(wall.face_segment_ids) != 2 or opening.segment_id not in wall.face_segment_ids:
        raise GeometryError(
            f"Otwór '{opening.id}' nie leży na 2-licowej ścianie '{wall.id}'."
        )
    opp_seg_id = (
        wall.face_segment_ids[1]
        if wall.face_segment_ids[0] == opening.segment_id
        else wall.face_segment_ids[0]
    )
    segment_map = {s.id: s for s in apartment.boundary_segments}
    vertex_map = _index_vertices(apartment.vertices)
    opp_seg = segment_map.get(opp_seg_id)
    if opp_seg is None:
        raise GeometryError(
            f"Ściana '{wall.id}' odwołuje się do nieistniejącego odcinka '{opp_seg_id}'."
        )
    os_v = vertex_map.get(opp_seg.start_vertex_id)
    oe_v = vertex_map.get(opp_seg.end_vertex_id)
    if os_v is None or oe_v is None:
        raise GeometryError(f"Brak narożników dla odcinka '{opp_seg.id}' w ścianie '{wall.id}'.")

    start_pt = calculate_point_along_segment(
        apartment, opening.segment_id, opening.reference_vertex_id, opening.distance_from_ref_m
    )
    end_pt = calculate_point_along_segment(
        apartment,
        opening.segment_id,
        opening.reference_vertex_id,
        opening.distance_from_ref_m + opening.width_m,
    )

    dx = oe_v.x - os_v.x
    dy = oe_v.y - os_v.y
    opp_len = math.hypot(dx, dy)
    if opp_len <= LENGTH_EPSILON:
        raise GeometryError(f"Przeciwległe lico '{opp_seg.id}' ma zerową długość.")
    ux, uy = dx / opp_len, dy / opp_len

    # Orthogonal projection of start_pt and end_pt onto opposite face line
    t_a = (start_pt.x - os_v.x) * ux + (start_pt.y - os_v.y) * uy
    t_b = (end_pt.x - os_v.x) * ux + (end_pt.y - os_v.y) * uy
    t0, t1 = (t_a, t_b) if t_a <= t_b else (t_b, t_a)

    opp_start = Point2D(x=os_v.x + t_a * ux, y=os_v.y + t_a * uy)
    opp_end = Point2D(x=os_v.x + t_b * ux, y=os_v.y + t_b * uy)
    return opp_seg, opp_start, opp_end, t0, t1, opp_len


def calculate_opening_geometry(apartment: Apartment, opening: Opening) -> OpeningGeometry:
    """Compute exact 2D start/end points, opposite-face projection, area, and inward normal."""
    if not math.isfinite(opening.width_m) or opening.width_m <= 0.0:
        raise GeometryError(
            f"Szerokość otworu '{opening.id}' musi być dodatnią liczbą: {opening.width_m}."
        )
    if not math.isfinite(opening.distance_from_ref_m) or opening.distance_from_ref_m < -LENGTH_EPSILON:
        raise GeometryError(
            f"Odległość otworu '{opening.id}' nie może być ujemna: {opening.distance_from_ref_m}."
        )

    start_pt = calculate_point_along_segment(
        apartment,
        opening.segment_id,
        opening.reference_vertex_id,
        opening.distance_from_ref_m,
    )
    end_pt = calculate_point_along_segment(
        apartment,
        opening.segment_id,
        opening.reference_vertex_id,
        opening.distance_from_ref_m + opening.width_m,
    )

    area_m2: float | None = None
    if opening.height_m is not None:
        if not math.isfinite(opening.height_m) or opening.height_m <= 0.0:
            raise GeometryError(
                f"Wysokość otworu '{opening.id}' musi być dodatnią liczbą: {opening.height_m}."
            )
        area_m2 = opening.width_m * opening.height_m

    inward_normal: tuple[float, float] | None = None
    seg_rooms = map_segments_to_rooms(apartment).get(opening.segment_id, [])
    if seg_rooms:
        vertex_map = _index_vertices(apartment.vertices)
        seg = next(s for s in apartment.boundary_segments if s.id == opening.segment_id)
        room_poly = build_room_polygon(seg_rooms[0], vertex_map)
        out_nx, out_ny = compute_segment_outward_normal(
            room_poly,
            (vertex_map[seg.start_vertex_id].x, vertex_map[seg.start_vertex_id].y),
            (vertex_map[seg.end_vertex_id].x, vertex_map[seg.end_vertex_id].y),
        )
        inward_normal = (-out_nx, -out_ny)

    opp_seg_id: str | None = None
    opp_start: Point2D | None = None
    opp_end: Point2D | None = None
    shared_wall = get_shared_wall_for_opening(apartment, opening)
    if shared_wall is not None:
        opp_seg, opp_s, opp_e, t0, t1, opp_len = project_opening_to_opposite_face(
            apartment, opening, shared_wall
        )
        if t0 >= -LENGTH_EPSILON and t1 <= opp_len + LENGTH_EPSILON:
            opp_seg_id = opp_seg.id
            opp_start = opp_s
            opp_end = opp_e

    return OpeningGeometry(
        opening_id=opening.id,
        opening_type=opening.opening_type,
        segment_id=opening.segment_id,
        start_point=start_pt,
        end_point=end_pt,
        width_m=opening.width_m,
        height_m=opening.height_m,
        area_m2=area_m2,
        swing_direction=opening.swing_direction,
        inward_normal=inward_normal,
        opposite_segment_id=opp_seg_id,
        opposite_start_point=opp_start,
        opposite_end_point=opp_end,
    )


def resolve_door_hinge_and_latch(
    ogeom: OpeningGeometry,
) -> tuple[Point2D, Point2D, tuple[float, float]] | None:
    """Resolve door (hinge_point, latch_point, swing_unit_normal) in Cartesian space.

    Uses the room's inward_normal so hinge placement is 100% invariant to segment
    orientation and choice of reference_vertex_id.
    Returns None when swing_direction is UNKNOWN/NONE/SLIDING or inward_normal is missing.
    """
    if ogeom.inward_normal is None:
        return None
    if ogeom.swing_direction not in (
        SwingDirection.INWARD_LEFT,
        SwingDirection.INWARD_RIGHT,
        SwingDirection.OUTWARD_LEFT,
        SwingDirection.OUTWARD_RIGHT,
    ):
        return None

    in_nx, in_ny = ogeom.inward_normal
    # Vector pointing to the LEFT when facing along inward_normal in right-handed (X right, Y up)
    left_dir = (-in_ny, in_nx)

    p1 = ogeom.start_point
    p2 = ogeom.end_point
    dot_p1_left = (p1.x - p2.x) * left_dir[0] + (p1.y - p2.y) * left_dir[1]
    left_pt, right_pt = (p1, p2) if dot_p1_left >= 0.0 else (p2, p1)

    if ogeom.swing_direction in (SwingDirection.INWARD_LEFT, SwingDirection.OUTWARD_LEFT):
        hinge, latch = left_pt, right_pt
    else:
        hinge, latch = right_pt, left_pt

    dir_sign = (
        1.0
        if ogeom.swing_direction in (SwingDirection.INWARD_LEFT, SwingDirection.INWARD_RIGHT)
        else -1.0
    )
    swing_normal = (in_nx * dir_sign, in_ny * dir_sign)
    return hinge, latch, swing_normal


def get_room_openings(apartment: Apartment, room: Room) -> list[Opening]:
    """Return all openings affecting a room's walls (direct segments + shared 2-face walls)."""
    room_seg_ids = {seg.id for seg in get_room_boundary_segments(apartment, room)}
    matched: list[Opening] = []
    seen_ids: set[str] = set()

    for op in apartment.openings:
        applies = op.segment_id in room_seg_ids
        if not applies:
            shared_wall = get_shared_wall_for_opening(apartment, op)
            if shared_wall is not None and any(sid in room_seg_ids for sid in shared_wall.face_segment_ids):
                applies = True
        if applies and op.id not in seen_ids:
            seen_ids.add(op.id)
            matched.append(op)
    return matched


def calculate_room_openings_area(apartment: Apartment, room_id: str) -> float | None:
    """Sum areas of all openings affecting a room.

    Returns 0.0 if the room has no openings.
    Returns None if any opening affecting the room has unknown height_m (never invents heights).
    """
    matching = [r for r in apartment.rooms if r.id == room_id]
    if not matching:
        raise GeometryError(f"Nie znaleziono pomieszczenia o identyfikatorze '{room_id}'.")
    room = matching[0]
    openings = get_room_openings(apartment, room)
    if not openings:
        return 0.0

    total = 0.0
    for op in openings:
        if op.height_m is None:
            return None
        if not math.isfinite(op.width_m) or op.width_m <= 0.0:
            raise GeometryError(f"Nieprawidłowa szerokość otworu '{op.id}': {op.width_m}")
        if not math.isfinite(op.height_m) or op.height_m <= 0.0:
            raise GeometryError(f"Nieprawidłowa wysokość otworu '{op.id}': {op.height_m}")
        total += op.width_m * op.height_m
    return total


def calculate_room_metrics(apartment: Apartment, room_id: str | None = None) -> RoomMetrics:
    """Compute all deterministic metrics for a single room without mutating input."""
    if not apartment.rooms:
        raise GeometryError("Model mieszkania nie zawiera żadnego pomieszczenia.")

    if room_id is None:
        if len(apartment.rooms) != 1:
            raise GeometryError(
                f"Dla modelu wielopomieszczeniowego ({len(apartment.rooms)} pokoi) "
                f"podaj room_id lub użyj calculate_apartment_metrics()."
            )
        room = apartment.rooms[0]
    else:
        matching = [r for r in apartment.rooms if r.id == room_id]
        if not matching:
            raise GeometryError(f"Nie znaleziono pomieszczenia o identyfikatorze '{room_id}'.")
        room = matching[0]

    vertex_map = _index_vertices(apartment.vertices)
    polygon = build_room_polygon(room, vertex_map)
    ordered_segments = get_room_boundary_segments(apartment, room)

    area_m2 = calculate_room_area(polygon)
    perimeter_m = calculate_room_perimeter(polygon)
    volume_m3 = calculate_room_volume(area_m2, room.height_m)
    gross_wall_surface_m2 = calculate_gross_wall_surface(perimeter_m, room.height_m)

    room_openings = get_room_openings(apartment, room)
    openings_area_m2 = calculate_room_openings_area(apartment, room.id)
    net_wall_surface_m2 = calculate_net_wall_surface(gross_wall_surface_m2, openings_area_m2)

    segment_lengths_m = {
        seg.id: calculate_segment_length(seg, vertex_map) for seg in ordered_segments
    }

    return RoomMetrics(
        room_id=room.id,
        room_name=room.name,
        area_m2=area_m2,
        perimeter_m=perimeter_m,
        height_m=room.height_m,
        volume_m3=volume_m3,
        gross_wall_surface_m2=gross_wall_surface_m2,
        openings_area_m2=openings_area_m2,
        net_wall_surface_m2=net_wall_surface_m2,
        opening_count=len(room_openings),
        segment_lengths_m=segment_lengths_m,
        vertex_count=len(room.vertex_ids),
    )


def calculate_wall_metrics(apartment: Apartment, wall: Wall) -> WallMetrics:
    """Compute deterministic metrics for a single physical Wall."""
    geom = build_wall_geometry(apartment, wall)
    seg_rooms = map_segments_to_rooms(apartment)
    owning_room_ids: set[str] = set()
    for seg_id in wall.face_segment_ids:
        for room in seg_rooms.get(seg_id, []):
            owning_room_ids.add(room.id)

    axis_length: float | None = None
    if geom.axis_start is not None and geom.axis_end is not None:
        axis_length = calculate_distance(geom.axis_start, geom.axis_end)

    return WallMetrics(
        wall_id=wall.id,
        face_segment_ids=wall.face_segment_ids,
        structural_type=wall.structural_type,
        declared_thickness_m=wall.thickness_m,
        measured_gap_m=geom.measured_gap_m,
        min_gap_m=geom.min_gap_m,
        max_gap_m=geom.max_gap_m,
        axis_length_m=axis_length,
        footprint_area_m2=geom.footprint_area_m2,
        is_shared_wall=len(wall.face_segment_ids) == 2 and len(owning_room_ids) == 2,
    )


def calculate_apartment_metrics(apartment: Apartment) -> ApartmentMetrics:
    """Compute aggregated metrics across all validated, non-overlapping rooms in an apartment."""
    if not apartment.rooms:
        raise GeometryError("Model mieszkania nie zawiera żadnego pomieszczenia.")

    vertex_map = _index_vertices(apartment.vertices)
    polygons = [build_room_polygon(room, vertex_map) for room in apartment.rooms]
    overlaps = check_rooms_overlap(polygons)
    if overlaps:
        id_a, id_b, area = overlaps[0]
        raise GeometryError(
            f"Nie można zsumować powierzchni – pomieszczenia '{id_a}' i '{id_b}' "
            f"nakładają się (część wspólna {area:.4f} m²)."
        )

    room_metrics = tuple(calculate_room_metrics(apartment, r.id) for r in apartment.rooms)
    wall_metrics = tuple(calculate_wall_metrics(apartment, w) for w in apartment.walls)

    total_area = sum(rm.area_m2 for rm in room_metrics)
    total_volume = (
        sum(rm.volume_m3 for rm in room_metrics if rm.volume_m3 is not None)
        if all(rm.volume_m3 is not None for rm in room_metrics)
        else None
    )
    total_gross = (
        sum(
            rm.gross_wall_surface_m2
            for rm in room_metrics
            if rm.gross_wall_surface_m2 is not None
        )
        if all(rm.gross_wall_surface_m2 is not None for rm in room_metrics)
        else None
    )
    total_openings = (
        sum(rm.openings_area_m2 for rm in room_metrics if rm.openings_area_m2 is not None)
        if all(rm.openings_area_m2 is not None for rm in room_metrics)
        else None
    )
    total_net = (
        sum(rm.net_wall_surface_m2 for rm in room_metrics if rm.net_wall_surface_m2 is not None)
        if all(rm.net_wall_surface_m2 is not None for rm in room_metrics)
        else None
    )

    return ApartmentMetrics(
        project_id=apartment.project_id,
        schema_version=apartment.schema_version,
        room_count=len(room_metrics),
        wall_count=len(wall_metrics),
        opening_count=len(apartment.openings),
        total_geometric_floor_area_m2=total_area,
        total_volume_m3=total_volume,
        total_gross_wall_surface_m2=total_gross,
        total_openings_area_m2=total_openings,
        total_net_wall_surface_m2=total_net,
        rooms=room_metrics,
        walls=wall_metrics,
    )


def calculate_interior_angles_deg(polygon: RoomPolygon) -> tuple[float, ...]:
    """Calculate interior vertex angles in degrees preserving exact irregular geometry."""
    coords = polygon.coordinates
    n = len(coords)
    signed_area_2 = sum(
        coords[i][0] * coords[(i + 1) % n][1] - coords[(i + 1) % n][0] * coords[i][1]
        for i in range(n)
    )
    ccw = signed_area_2 > 0.0

    angles: list[float] = []
    for i in range(n):
        prev_pt = coords[(i - 1) % n]
        curr_pt = coords[i]
        next_pt = coords[(i + 1) % n]

        v1x, v1y = prev_pt[0] - curr_pt[0], prev_pt[1] - curr_pt[1]
        v2x, v2y = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]

        cross = v1x * v2y - v1y * v2x
        dot = v1x * v2x + v1y * v2y
        angle_rad = math.atan2(-cross if ccw else cross, dot)
        if angle_rad < 0.0:
            angle_rad += 2.0 * math.pi
        angles.append(math.degrees(angle_rad))

    return tuple(angles)


def translate_apartment(apartment: Apartment, dx: float, dy: float) -> Apartment:
    """Return a new Apartment with all vertices and explicit wall axes translated by (dx, dy)."""
    if not (math.isfinite(dx) and math.isfinite(dy)):
        raise GeometryError(f"Wektor translacji musi być skończony: ({dx}, {dy})")
    new_vertices = tuple(
        v.model_copy(update={"x": v.x + dx, "y": v.y + dy}) for v in apartment.vertices
    )
    new_walls = tuple(
        w.model_copy(
            update={
                "axis_start": Point2D(x=w.axis_start.x + dx, y=w.axis_start.y + dy)
                if w.axis_start is not None
                else None,
                "axis_end": Point2D(x=w.axis_end.x + dx, y=w.axis_end.y + dy)
                if w.axis_end is not None
                else None,
            }
        )
        for w in apartment.walls
    )
    return apartment.model_copy(update={"vertices": new_vertices, "walls": new_walls})


def rotate_apartment(
    apartment: Apartment,
    angle_rad: float,
    origin: tuple[float, float] = (0.0, 0.0),
) -> Apartment:
    """Return a new Apartment rotated around origin by angle_rad (radians)."""
    if not math.isfinite(angle_rad):
        raise GeometryError(f"Kąt obrotu musi być skończony: {angle_rad}")
    ox, oy = _extract_xy(origin)
    cos_a = math.cos(angle_rad)
    sin_a = math.sin(angle_rad)

    def _rot_pt(x: float, y: float) -> tuple[float, float]:
        return (
            ox + (x - ox) * cos_a - (y - oy) * sin_a,
            oy + (x - ox) * sin_a + (y - oy) * cos_a,
        )

    new_vertices = tuple(
        v.model_copy(update={"x": _rot_pt(v.x, v.y)[0], "y": _rot_pt(v.x, v.y)[1]})
        for v in apartment.vertices
    )
    new_walls = tuple(
        w.model_copy(
            update={
                "axis_start": Point2D(
                    x=_rot_pt(w.axis_start.x, w.axis_start.y)[0],
                    y=_rot_pt(w.axis_start.x, w.axis_start.y)[1],
                )
                if w.axis_start is not None
                else None,
                "axis_end": Point2D(
                    x=_rot_pt(w.axis_end.x, w.axis_end.y)[0],
                    y=_rot_pt(w.axis_end.x, w.axis_end.y)[1],
                )
                if w.axis_end is not None
                else None,
            }
        )
        for w in apartment.walls
    )
    return apartment.model_copy(update={"vertices": new_vertices, "walls": new_walls})


def scale_apartment(
    apartment: Apartment,
    factor: float,
    origin: tuple[float, float] = (0.0, 0.0),
) -> Apartment:
    """Return a new Apartment scaled uniformly around origin by non-zero factor."""
    if not math.isfinite(factor) or abs(factor) <= LENGTH_EPSILON:
        raise GeometryError(f"Współczynnik skalowania musi być skończony i niezerowy: {factor}")
    ox, oy = _extract_xy(origin)
    abs_f = abs(factor)

    new_vertices = tuple(
        v.model_copy(
            update={
                "x": ox + (v.x - ox) * factor,
                "y": oy + (v.y - oy) * factor,
            }
        )
        for v in apartment.vertices
    )
    new_segments = tuple(
        s.model_copy(
            update={"thickness_m": s.thickness_m * abs_f if s.thickness_m is not None else None}
        )
        for s in apartment.boundary_segments
    )
    new_walls = tuple(
        w.model_copy(
            update={
                "thickness_m": w.thickness_m * abs_f if w.thickness_m is not None else None,
                "axis_start": Point2D(
                    x=ox + (w.axis_start.x - ox) * factor,
                    y=oy + (w.axis_start.y - oy) * factor,
                )
                if w.axis_start is not None
                else None,
                "axis_end": Point2D(
                    x=ox + (w.axis_end.x - ox) * factor,
                    y=oy + (w.axis_end.y - oy) * factor,
                )
                if w.axis_end is not None
                else None,
            }
        )
        for w in apartment.walls
    )
    new_openings = tuple(
        op.model_copy(
            update={
                "distance_from_ref_m": op.distance_from_ref_m * abs_f,
                "width_m": op.width_m * abs_f,
            }
        )
        for op in apartment.openings
    )
    return apartment.model_copy(
        update={
            "vertices": new_vertices,
            "boundary_segments": new_segments,
            "walls": new_walls,
            "openings": new_openings,
        }
    )


def reverse_room_orientation(apartment: Apartment, room_id: str | None = None) -> Apartment:
    """Return a new Apartment with reversed vertex order for the target room(s)."""
    new_rooms: list[Room] = []
    matched = False
    for room in apartment.rooms:
        if room_id is None or room.id == room_id:
            new_rooms.append(
                room.model_copy(update={"vertex_ids": tuple(reversed(room.vertex_ids))})
            )
            matched = True
        else:
            new_rooms.append(room)

    if room_id is not None and not matched:
        raise GeometryError(f"Nie znaleziono pomieszczenia o identyfikatorze '{room_id}'.")

    return apartment.model_copy(update={"rooms": tuple(new_rooms)})
