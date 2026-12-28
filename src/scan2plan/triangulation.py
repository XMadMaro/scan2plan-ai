"""Deterministic laser rangefinder triangulation (sides + diagonals -> 2D coordinates).

Reconstructs exact Cartesian vertex coordinates for both convex and concave irregular rooms
(e.g. old tenement buildings, L-shapes, darts) from wall lengths and diagonal measurements.
Uses check diagonals or explicit triangle orientations to disambiguate concave reflexes and
flags unverified convexity when multiple valid non-self-intersecting polygons exist.
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from scan2plan.geometry import (
    AREA_EPSILON,
    LENGTH_EPSILON,
    GeometryError,
    build_room_polygon,
    calculate_distance,
    calculate_interior_angles_deg,
)
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    NonBlankStr,
    Point2D,
    Room,
    StructuralType,
    VerificationStatus,
    Vertex,
)

MAX_EXHAUSTIVE_CONCAVE_VERTICES = 10


class TriangulationError(ValueError):
    """Raised when side and diagonal measurements cannot form a valid polygon."""


class DiagonalMeasurement(BaseModel):
    """Single diagonal length measured between two non-adjacent corner indices (0-based)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    from_vertex_index: int = Field(..., ge=0)
    to_vertex_index: int = Field(..., ge=0)
    length_m: float


class RoomMeasurementInput(BaseModel):
    """Field rangefinder measurement input for reconstructing a single room polygon."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: NonBlankStr
    apartment_name: NonBlankStr = "Pomiar z dalmierza"
    room_id: NonBlankStr = "room_001"
    room_name: NonBlankStr = "Pomieszczenie"
    side_lengths_m: tuple[float, ...]
    diagonals: tuple[DiagonalMeasurement, ...] = ()
    triangle_orientations: tuple[int, ...] | None = None
    height_m: float | None = None
    source: MeasurementSource = MeasurementSource.LASER_MEASUREMENT
    check_tolerance_m: float = 0.01


class TriangulationResult(BaseModel):
    """Deterministic reconstruction result with cross-check discrepancies and ambiguity flags."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    coordinates: tuple[Point2D, ...]
    check_discrepancies_m: dict[str, float]
    max_discrepancy_m: float
    within_tolerance: bool
    interior_angles_deg: tuple[float, ...]
    triangle_orientations: tuple[int, ...] = ()
    alternative_valid_solutions: int = 1
    convexity_unverified: bool = False


def _place_third_vertex(
    p_a: Point2D,
    p_b: Point2D,
    dist_a: float,
    dist_b: float,
    orientation: int,
    label: str,
) -> Point2D:
    """Place vertex C at dist_a from A and dist_b from B on side `orientation` (+1=CCW, -1=CW)."""
    d = math.hypot(p_b.x - p_a.x, p_b.y - p_a.y)
    if d <= LENGTH_EPSILON:
        raise TriangulationError(f"Zerowa podstawa trójkąta dla {label}.")

    if dist_a + dist_b <= d + LENGTH_EPSILON or abs(dist_a - dist_b) >= d - LENGTH_EPSILON:
        raise TriangulationError(
            f"Niespójne pomiary dalmierza dla {label}: boki ({d:.4f} m, {dist_a:.4f} m, "
            f"{dist_b:.4f} m) nie spełniają ostrej nierówności trójkąta."
        )

    ux = (p_b.x - p_a.x) / d
    uy = (p_b.y - p_a.y) / d
    x_proj = (d * d + dist_a * dist_a - dist_b * dist_b) / (2.0 * d)
    h_sq = dist_a * dist_a - x_proj * x_proj
    if h_sq <= LENGTH_EPSILON * LENGTH_EPSILON:
        raise TriangulationError(
            f"Zdegenerowany trójkąt dla {label} (wierzchołki współliniowe)."
        )
    h = math.sqrt(h_sq) * (1.0 if orientation >= 0 else -1.0)

    cx = p_a.x + x_proj * ux - h * uy
    cy = p_a.y + x_proj * uy + h * ux
    return Point2D(x=cx, y=cy)


def _canonical_pair(i: int, j: int) -> tuple[int, int]:
    return (i, j) if i < j else (j, i)


def _signed_area(coords: Sequence[Point2D]) -> float:
    n = len(coords)
    return 0.5 * sum(
        coords[i].x * coords[(i + 1) % n].y - coords[(i + 1) % n].x * coords[i].y
        for i in range(n)
    )


def _build_candidate_polygon(
    side_lengths_m: Sequence[float],
    diag_map: dict[tuple[int, int], float],
    chosen_anchor: int,
    orientations: Sequence[int],
) -> tuple[tuple[Point2D, ...], tuple[float, ...], set[tuple[int, int]]]:
    n = len(side_lengths_m)
    used_pairs: set[tuple[int, int]] = set()
    rel_coords: list[Point2D] = [
        Point2D(x=0.0, y=0.0),
        Point2D(x=float(side_lengths_m[chosen_anchor]), y=0.0),
    ]

    for tri_idx, k in enumerate(range(2, n)):
        orig_prev = (chosen_anchor + k - 1) % n
        orig_curr = (chosen_anchor + k) % n
        side_prev_to_curr = float(side_lengths_m[orig_prev])

        if k < n - 1:
            pair = _canonical_pair(chosen_anchor, orig_curr)
            dist_from_anchor = diag_map[pair]
            used_pairs.add(pair)
        else:
            dist_from_anchor = float(side_lengths_m[orig_curr])

        new_pt = _place_third_vertex(
            p_a=rel_coords[0],
            p_b=rel_coords[-1],
            dist_a=dist_from_anchor,
            dist_b=side_prev_to_curr,
            orientation=orientations[tri_idx],
            label=f"narożnika v{orig_curr + 1}",
        )
        rel_coords.append(new_pt)

    # Map coordinates back to original vertex index order [0..n-1]
    coords_by_orig: list[Point2D] = [Point2D(x=0.0, y=0.0)] * n
    for k in range(n):
        coords_by_orig[(chosen_anchor + k) % n] = rel_coords[k]

    # Ensure positive overall CCW orientation (reflect across X-axis if total area < 0)
    if _signed_area(coords_by_orig) < -AREA_EPSILON:
        coords_by_orig = [Point2D(x=pt.x, y=-pt.y) for pt in coords_by_orig]

    # Normalize so vertex 0 is at (0, 0) and edge 0->1 lies along +X axis
    p0 = coords_by_orig[0]
    p1 = coords_by_orig[1]
    angle = math.atan2(p1.y - p0.y, p1.x - p0.x)
    cos_a = math.cos(-angle)
    sin_a = math.sin(-angle)
    normalized: list[Point2D] = []
    for pt in coords_by_orig:
        dx = pt.x - p0.x
        dy = pt.y - p0.y
        nx = dx * cos_a - dy * sin_a
        ny = dx * sin_a + dy * cos_a
        if abs(nx) < 1e-13:
            nx = 0.0
        if abs(ny) < 1e-13:
            ny = 0.0
        normalized.append(Point2D(x=nx, y=ny))

    temp_vertices = tuple(Vertex(id=f"v{i + 1}", x=pt.x, y=pt.y) for i, pt in enumerate(normalized))
    temp_room = Room(
        id="triangulated",
        name="Triangulated",
        vertex_ids=tuple(v.id for v in temp_vertices),
    )
    polygon = build_room_polygon(temp_room, temp_vertices)
    angles_deg = calculate_interior_angles_deg(polygon)
    return tuple(normalized), angles_deg, used_pairs


def reconstruct_polygon_from_measurements(
    side_lengths_m: Sequence[float],
    diagonals: Sequence[DiagonalMeasurement] = (),
    *,
    triangle_orientations: Sequence[int] | None = None,
    check_tolerance_m: float = 0.01,
) -> TriangulationResult:
    """Reconstruct exact 2D polygon coordinates from ordered side lengths and diagonals.

    Supports both convex and concave polygons:
    - If ``triangle_orientations`` (+1/-1 for each of the n - 2 fan triangles) is given,
      reconstructs that exact orientation.
    - Otherwise evaluates valid non-self-intersecting fan sign combinations (for n <= 10)
      and uses redundant check diagonals to disambiguate concave reflexes automatically.
    - Sets ``convexity_unverified = True`` whenever multiple distinct valid polygons match
      the measurements within tolerance (e.g. n >= 4 without check diagonals).
    """
    n = len(side_lengths_m)
    if n < 3:
        raise TriangulationError(
            f"Pomieszczenie wymaga co najmniej 3 boków do triangulacji (podano {n})."
        )
    if not math.isfinite(check_tolerance_m) or check_tolerance_m < 0.0:
        raise TriangulationError(
            f"Tolerancja kontroli przekątnej musi być nieujemną liczbą: {check_tolerance_m}."
        )

    for idx, length in enumerate(side_lengths_m):
        if not math.isfinite(length) or length <= LENGTH_EPSILON:
            raise TriangulationError(
                f"Długość boku nr {idx} musi być dodatnią liczbą skończoną (podano {length})."
            )

    diag_map: dict[tuple[int, int], float] = {}
    for diag in diagonals:
        i, j = diag.from_vertex_index, diag.to_vertex_index
        if i >= n or j >= n or i == j:
            raise TriangulationError(
                f"Nieprawidłowe indeksy przekątnej ({i}, {j}) dla wielokąta {n}-kątnego."
            )
        if (j - i) % n in (1, n - 1):
            raise TriangulationError(
                f"Para ({i}, {j}) to sąsiedni bok, a nie przekątna wielokąta."
            )
        if not math.isfinite(diag.length_m) or diag.length_m <= LENGTH_EPSILON:
            raise TriangulationError(
                f"Długość przekątnej ({i}, {j}) musi być dodatnią liczbą skończoną "
                f"(podano {diag.length_m})."
            )
        pair = _canonical_pair(i, j)
        if pair in diag_map:
            raise TriangulationError(f"Powielona przekątna dla pary narożników {pair}.")
        diag_map[pair] = diag.length_m

    required_count = n - 3
    if len(diag_map) < required_count:
        raise TriangulationError(
            f"Do jednoznacznej triangulacji {n}-kąta potrzeba co najmniej {required_count} "
            f"przekątnych (podano {len(diag_map)})."
        )

    chosen_anchor: int | None = None
    for anchor in range(n):
        needed = [_canonical_pair(anchor, (anchor + k) % n) for k in range(2, n - 1)]
        if all(pair in diag_map for pair in needed):
            chosen_anchor = anchor
            break

    if chosen_anchor is None:
        raise TriangulationError(
            f"Podane przekątne nie tworzą pełnej triangulacji wachlarzowej z żadnego "
            f"narożnika bazowego. Dla {n}-kąta zmierz przekątne wychodzące z jednego narożnika "
            f"(np. z narożnika 0 do narożników 2..{n - 2})."
        )

    num_triangles = n - 2
    if triangle_orientations is not None:
        if len(triangle_orientations) != num_triangles or any(
            s not in (-1, 1) for s in triangle_orientations
        ):
            raise TriangulationError(
                f"triangle_orientations musi zawierać dokładnie {num_triangles} wartości (+1 lub -1)."
            )
        orientation_combos = [tuple(int(s) for s in triangle_orientations)]
    elif n <= MAX_EXHAUSTIVE_CONCAVE_VERTICES:
        # First triangle fixes global handedness (+1); remaining triangles can be +1 (convex) or -1 (reflex)
        orientation_combos = [
            (1, *rest) for rest in itertools.product((1, -1), repeat=num_triangles - 1)
        ]
    else:
        orientation_combos = [tuple(1 for _ in range(num_triangles))]

    # Evaluate valid non-self-intersecting reconstructions
    candidates: list[
        tuple[float, int, tuple[int, ...], tuple[Point2D, ...], tuple[float, ...], dict[str, float]]
    ] = []
    last_error: Exception | None = None

    for combo in orientation_combos:
        try:
            coords, angles_deg, used_pairs = _build_candidate_polygon(
                side_lengths_m, diag_map, chosen_anchor, combo
            )
        except (TriangulationError, GeometryError) as exc:
            last_error = exc
            continue

        discrepancies: dict[str, float] = {}
        for pair, measured_len in diag_map.items():
            if pair in used_pairs:
                continue
            i, j = pair
            computed_len = calculate_distance(coords[i], coords[j])
            discrepancies[f"v{i + 1}-v{j + 1}"] = abs(computed_len - measured_len)

        max_disc = max(discrepancies.values(), default=0.0)
        # Prefer all-convex (+1) only as tie-breaker when discrepancy is equal
        reflex_count = sum(1 for s in combo if s < 0)
        candidates.append((max_disc, reflex_count, combo, coords, angles_deg, discrepancies))

    if not candidates:
        if isinstance(last_error, TriangulationError):
            raise last_error
        raise TriangulationError(
            f"Nie udało się zrekonstruować poprawnego wielokąta: {last_error}"
        )

    # Deduplicate geometrically identical solutions (within 1e-6 m)
    unique_candidates = []
    for cand in sorted(candidates, key=lambda item: (item[0], item[1])):
        coords = cand[3]
        is_dup = any(
            all(calculate_distance(a, b) <= 1e-6 for a, b in zip(coords, existing[3], strict=True))
            for existing in unique_candidates
        )
        if not is_dup:
            unique_candidates.append(cand)

    best_disc, _, best_combo, best_coords, best_angles, best_discs = unique_candidates[0]
    within_tol = best_disc <= check_tolerance_m

    has_check_diagonals = len(best_discs) > 0
    if triangle_orientations is not None:
        matching_solutions = 1
        convexity_unverified = False
    elif has_check_diagonals:
        matching_solutions = sum(1 for cand in unique_candidates if cand[0] <= check_tolerance_m)
        convexity_unverified = (matching_solutions > 1) or (
            n > MAX_EXHAUSTIVE_CONCAVE_VERTICES
        )
    else:
        matching_solutions = len(unique_candidates)
        convexity_unverified = (n >= 4 and matching_solutions > 1) or (
            n > MAX_EXHAUSTIVE_CONCAVE_VERTICES
        )

    return TriangulationResult(
        coordinates=best_coords,
        check_discrepancies_m=best_discs,
        max_discrepancy_m=best_disc,
        within_tolerance=within_tol,
        interior_angles_deg=best_angles,
        triangle_orientations=best_combo,
        alternative_valid_solutions=max(1, matching_solutions),
        convexity_unverified=convexity_unverified,
    )


def build_apartment_from_measurements(
    measurement: RoomMeasurementInput,
) -> tuple[Apartment, TriangulationResult]:
    """Reconstruct a complete Apartment JSON model from laser rangefinder measurements."""
    if measurement.height_m is not None:
        if not math.isfinite(measurement.height_m) or measurement.height_m <= 0.0:
            raise TriangulationError(
                f"Wysokość pomieszczenia musi być dodatnią liczbą skończoną (podano {measurement.height_m} m)."
            )

    result = reconstruct_polygon_from_measurements(
        side_lengths_m=measurement.side_lengths_m,
        diagonals=measurement.diagonals,
        triangle_orientations=measurement.triangle_orientations,
        check_tolerance_m=measurement.check_tolerance_m,
    )

    if result.check_discrepancies_m and not result.within_tolerance:
        status = VerificationStatus.UNVERIFIED
    elif result.convexity_unverified:
        status = VerificationStatus.UNVERIFIED
    elif (
        result.check_discrepancies_m
        and result.within_tolerance
        and measurement.source
        in {MeasurementSource.LASER_MEASUREMENT, MeasurementSource.MANUAL_MEASUREMENT}
    ):
        status = VerificationStatus.CROSS_CHECKED
    else:
        # Triangulated coordinates without an independent check diagonal or from untrusted source stay UNVERIFIED.
        status = VerificationStatus.UNVERIFIED

    vertices = tuple(
        Vertex(
            id=f"v{i + 1}",
            x=pt.x,
            y=pt.y,
            source=measurement.source,
            status=status,
        )
        for i, pt in enumerate(result.coordinates)
    )
    n = len(vertices)
    segments = tuple(
        BoundarySegment(
            id=f"segment_{i + 1:03d}",
            start_vertex_id=vertices[i].id,
            end_vertex_id=vertices[(i + 1) % n].id,
            structural_type=StructuralType.UNKNOWN,
            thickness_m=None,
            source=measurement.source,
            status=status,
        )
        for i in range(n)
    )
    if measurement.height_m is None:
        height_status = VerificationStatus.UNKNOWN
    elif measurement.source in {
        MeasurementSource.LASER_MEASUREMENT,
        MeasurementSource.MANUAL_MEASUREMENT,
    }:
        height_status = VerificationStatus.MEASURED
    else:
        height_status = VerificationStatus.UNVERIFIED

    room = Room(
        id=measurement.room_id,
        name=measurement.room_name,
        vertex_ids=tuple(v.id for v in vertices),
        height_m=measurement.height_m,
        height_source=measurement.source if measurement.height_m is not None else None,
        height_status=height_status,
    )

    apartment = Apartment(
        schema_version="1.1",
        project_id=measurement.project_id,
        name=measurement.apartment_name,
        units="m",
        state=ApartmentState.OBSERVED,
        vertices=vertices,
        boundary_segments=segments,
        rooms=(room,),
    )
    return apartment, result


def load_measurement_input_json(path: Path) -> RoomMeasurementInput:
    """Load and validate a RoomMeasurementInput JSON file from disk."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return RoomMeasurementInput.model_validate(raw)
