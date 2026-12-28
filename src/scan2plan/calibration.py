"""Deterministic isotropic 2D similarity calibration and cross-check engine (v0.3).

Pure math functions with full floating-point precision, no NumPy/Shapely leakage,
and explicit Y-axis inversion for image/PDF coordinates vs Y-up DXF coordinates.
Never silently stretches X vs Y axes (preserves real old-building angles).
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from scan2plan.models import (
    ControlCheckResult,
    ControlMeasurement,
    MeasurementSource,
    Point2D,
    PointUV,
    UnderlayCalibration,
    UnderlayCoordinateSpace,
    UnderlayReference,
    VerificationStatus,
)

CALIBRATION_EPSILON: float = 1e-9
DEFAULT_CALIBRATION_TOLERANCE_M: float = 0.02  # 20 mm default for archival scans
UNTRUSTED_CALIBRATION_SOURCES = frozenset(
    {
        MeasurementSource.AI_ESTIMATION,
        MeasurementSource.VIDEO_ESTIMATION,
        MeasurementSource.CALCULATED,
        MeasurementSource.USER_STATEMENT,
    }
)
UNTRUSTED_CALIBRATION_STATUSES = frozenset(
    {
        VerificationStatus.REJECTED,
        VerificationStatus.ESTIMATED,
        VerificationStatus.UNKNOWN,
        VerificationStatus.UNVERIFIED,
    }
)
ANISOTROPY_PARALLEL_ANGLE_DEG: float = 15.0
ANISOTROPY_RATIO_THRESHOLD: float = 0.01  # > 1% relative scale difference across axes

DXF_UNIT_METERS: dict[int, tuple[str, float]] = {
    1: ("in", 0.0254),
    2: ("ft", 0.3048),
    4: ("mm", 0.001),
    5: ("cm", 0.01),
    6: ("m", 1.0),
}
MM_PER_INCH: float = 25.4
PT_PER_INCH: float = 72.0


class CalibrationError(ValueError):
    """Raised when underlay calibration receives invalid or degenerate input."""


class CalibrationInput(BaseModel):
    """Declarative input JSON schema for 2-point underlay scale calibration."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=True)

    point_a: PointUV
    point_b: PointUV
    known_distance_m: float
    known_distance_source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT
    known_distance_status: VerificationStatus = VerificationStatus.MEASURED
    align_horizontal: bool = False
    rotation_deg: float = 0.0
    origin_underlay: PointUV | None = None
    origin_model_m: Point2D = Point2D(x=0.0, y=0.0)
    tolerance_m: float = DEFAULT_CALIBRATION_TOLERANCE_M
    control_measurements: tuple[ControlMeasurement, ...] = ()


def _require_finite_uv(point: PointUV, label: str) -> None:
    if not (math.isfinite(point.u) and math.isfinite(point.v)):
        raise CalibrationError(
            f"Współrzędne punktu {label} muszą być skończone: ({point.u}, {point.v})."
        )


def _require_finite_xy(point: Point2D, label: str) -> None:
    if not (math.isfinite(point.x) and math.isfinite(point.y)):
        raise CalibrationError(
            f"Współrzędne punktu {label} muszą być skończone: ({point.x}, {point.y})."
        )


def _fold_angle_deg(angle_deg: float) -> float:
    """Fold an undirected segment orientation into [0, 180)."""
    mod = angle_deg % 180.0
    return 0.0 if mod >= 180.0 - 1e-12 else mod


def _segment_direction_deg(p1: Point2D, p2: Point2D) -> float:
    return _fold_angle_deg(math.degrees(math.atan2(p2.y - p1.y, p2.x - p1.x)))


def _detect_anisotropy(
    ref_angle_deg: float,
    checks: Sequence[ControlCheckResult],
) -> tuple[bool, float | None]:
    """Compare calibrated/expected ratios across angularly separated measurements.

    Uses a relative ratio threshold (max/min - 1 > ANISOTROPY_RATIO_THRESHOLD).
    Excludes the synthetic reference (ref_angle_deg, 1.0) ONLY when at least one
    control measurement roughly parallel to the reference segment (< 15°) itself
    disagrees with 1.0, proving a uniform error in the reference length rather
    than perpendicular axis shrinkage. Uses the same 15° boundary for pairwise
    comparisons so no [15°, 30°) dead zone hides shrinkage on diagonal checks.
    """
    check_samples: list[tuple[float, float]] = [
        (chk.direction_angle_deg, chk.calibrated_distance_m / chk.expected_distance_m)
        for chk in checks
        if chk.expected_distance_m > CALIBRATION_EPSILON
        and chk.calibrated_distance_m > CALIBRATION_EPSILON
    ]

    def _ang_sep(a: float, b: float) -> float:
        sep = abs(a - b) % 180.0
        return min(sep, 180.0 - sep)

    def _max_pair_ratio(samples: Sequence[tuple[float, float]]) -> tuple[bool, float | None]:
        suspected = False
        worst_ratio: float | None = None
        count = len(samples)
        for i in range(count):
            ang_i, ratio_i = samples[i]
            for j in range(i + 1, count):
                ang_j, ratio_j = samples[j]
                if _ang_sep(ang_i, ang_j) < ANISOTROPY_PARALLEL_ANGLE_DEG:
                    continue
                ratio = max(ratio_i, ratio_j) / min(ratio_i, ratio_j)
                if ratio - 1.0 > ANISOTROPY_RATIO_THRESHOLD:
                    suspected = True
                    if worst_ratio is None or ratio > worst_ratio:
                        worst_ratio = ratio
        return suspected, worst_ratio

    ref_disproved_by_parallel_check = any(
        _ang_sep(ang, ref_angle_deg) < ANISOTROPY_PARALLEL_ANGLE_DEG
        and (max(r, 1.0) / min(r, 1.0) - 1.0) > ANISOTROPY_RATIO_THRESHOLD
        for ang, r in check_samples
    )
    if ref_disproved_by_parallel_check:
        return _max_pair_ratio(check_samples)

    return _max_pair_ratio([(ref_angle_deg, 1.0), *check_samples])


def _require_valid_calibration_transform(calibration: UnderlayCalibration) -> None:
    scale = calibration.meters_per_unit
    if not math.isfinite(scale) or scale <= 0.0:
        raise CalibrationError(f"Nieprawidłowa skala kalibracji: {scale} m/jedn.")
    _require_finite_uv(calibration.origin_underlay, "origin_underlay")
    _require_finite_xy(calibration.origin_model_m, "origin_model_m")
    if not math.isfinite(calibration.rotation_deg):
        raise CalibrationError(
            f"Kąt obrotu kalibracji musi być skończoną liczbą: {calibration.rotation_deg}°."
        )


def underlay_to_model(point: PointUV, calibration: UnderlayCalibration) -> Point2D:
    """Transform an underlay (u, v) point to model Cartesian meters (X right, Y up)."""
    _require_finite_uv(point, "wejściowego")
    _require_valid_calibration_transform(calibration)
    scale = calibration.meters_per_unit

    x0 = point.u - calibration.origin_underlay.u
    y0 = (
        calibration.origin_underlay.v - point.v
        if calibration.y_axis_inverted
        else point.v - calibration.origin_underlay.v
    )

    theta = math.radians(calibration.rotation_deg)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    xr = x0 * cos_t - y0 * sin_t
    yr = x0 * sin_t + y0 * cos_t

    return Point2D(
        x=calibration.origin_model_m.x + scale * xr,
        y=calibration.origin_model_m.y + scale * yr,
    )


def model_to_underlay(point: Point2D, calibration: UnderlayCalibration) -> PointUV:
    """Inverse transform from model Cartesian meters (X right, Y up) back to underlay (u, v)."""
    _require_finite_xy(point, "modelu")
    _require_valid_calibration_transform(calibration)
    scale = calibration.meters_per_unit

    xr = (point.x - calibration.origin_model_m.x) / scale
    yr = (point.y - calibration.origin_model_m.y) / scale

    theta = math.radians(calibration.rotation_deg)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    x0 = xr * cos_t + yr * sin_t
    y0 = -xr * sin_t + yr * cos_t

    u = calibration.origin_underlay.u + x0
    v = (
        calibration.origin_underlay.v - y0
        if calibration.y_axis_inverted
        else calibration.origin_underlay.v + y0
    )
    return PointUV(u=u, v=v)


def evaluate_control_measurements(
    calibration: UnderlayCalibration,
    measurements: Sequence[ControlMeasurement],
    *,
    tolerance_m: float | None = None,
) -> tuple[tuple[ControlCheckResult, ...], float | None, bool, float | None]:
    """Evaluate independent control distances against a calibration transform."""
    eff_tol = calibration.tolerance_m if tolerance_m is None else tolerance_m
    if not math.isfinite(eff_tol) or eff_tol <= 0.0:
        raise CalibrationError(f"Tolerancja kalibracji musi być dodatnią liczbą skończoną: {eff_tol} m.")

    results: list[ControlCheckResult] = []
    seen_ids: set[str] = set()
    for meas in measurements:
        if meas.id in seen_ids:
            raise CalibrationError(f"Powtarzający się identyfikator pomiaru kontrolnego: '{meas.id}'.")
        seen_ids.add(meas.id)
        _require_finite_uv(meas.point_a, f"{meas.id}.point_a")
        _require_finite_uv(meas.point_b, f"{meas.id}.point_b")
        if not math.isfinite(meas.expected_distance_m) or meas.expected_distance_m <= 0.0:
            raise CalibrationError(
                f"Oczekiwana długość pomiaru kontrolnego '{meas.id}' musi być dodatnia: "
                f"{meas.expected_distance_m} m."
            )
        if math.hypot(meas.point_b.u - meas.point_a.u, meas.point_b.v - meas.point_a.v) <= CALIBRATION_EPSILON:
            raise CalibrationError(
                f"Punkty referencyjne pomiaru kontrolnego '{meas.id}' pokrywają się."
            )

        ma = underlay_to_model(meas.point_a, calibration)
        mb = underlay_to_model(meas.point_b, calibration)
        cal_dist = math.hypot(mb.x - ma.x, mb.y - ma.y)
        signed = cal_dist - meas.expected_distance_m
        abs_disc = abs(signed)
        disc_pct = (abs_disc / meas.expected_distance_m) * 100.0
        results.append(
            ControlCheckResult(
                measurement_id=meas.id,
                label=meas.label,
                point_a=meas.point_a,
                point_b=meas.point_b,
                expected_distance_m=meas.expected_distance_m,
                calibrated_distance_m=cal_dist,
                discrepancy_m=abs_disc,
                signed_discrepancy_m=signed,
                discrepancy_pct=disc_pct,
                within_tolerance=abs_disc <= eff_tol,
                direction_angle_deg=_segment_direction_deg(ma, mb),
                source=meas.source,
                status=meas.status,
            )
        )

    max_disc = max((r.discrepancy_m for r in results), default=None)
    ref_a = underlay_to_model(calibration.reference_point_a, calibration)
    ref_b = underlay_to_model(calibration.reference_point_b, calibration)
    ref_angle = _segment_direction_deg(ref_a, ref_b)
    aniso_suspected, aniso_ratio = _detect_anisotropy(ref_angle, results)
    return tuple(results), max_disc, aniso_suspected, aniso_ratio


def calibrate_from_points(
    *,
    coordinate_space: UnderlayCoordinateSpace,
    point_a: PointUV,
    point_b: PointUV,
    known_distance_m: float,
    y_axis_inverted: bool,
    align_horizontal: bool = False,
    rotation_deg: float = 0.0,
    origin_underlay: PointUV | None = None,
    origin_model_m: Point2D = Point2D(x=0.0, y=0.0),
    tolerance_m: float = DEFAULT_CALIBRATION_TOLERANCE_M,
    known_distance_source: MeasurementSource = MeasurementSource.MANUAL_MEASUREMENT,
    known_distance_status: VerificationStatus = VerificationStatus.UNVERIFIED,
    control_measurements: Sequence[ControlMeasurement] = (),
) -> UnderlayCalibration:
    """Compute an isotropic 2D similarity calibration from two underlay points and a known distance."""
    _require_finite_uv(point_a, "A")
    _require_finite_uv(point_b, "B")
    _require_finite_xy(origin_model_m, "origin_model_m")
    eff_origin = origin_underlay if origin_underlay is not None else point_a
    _require_finite_uv(eff_origin, "origin_underlay")

    if not math.isfinite(known_distance_m) or known_distance_m <= 0.0:
        raise CalibrationError(
            f"Znana długość odcinka referencyjnego musi być dodatnią liczbą skończoną: {known_distance_m} m."
        )
    if not math.isfinite(tolerance_m) or tolerance_m <= 0.0:
        raise CalibrationError(
            f"Tolerancja kalibracji musi być dodatnią liczbą skończoną: {tolerance_m} m."
        )
    if not math.isfinite(rotation_deg):
        raise CalibrationError(f"Kąt obrotu musi być liczbą skończoną: {rotation_deg}°.")
    if align_horizontal and abs(rotation_deg) > CALIBRATION_EPSILON:
        raise CalibrationError(
            "Nie można jednocześnie ustawić align_horizontal=True oraz niezerowego rotation_deg."
        )

    dx = point_b.u - point_a.u
    dy = (point_a.v - point_b.v) if y_axis_inverted else (point_b.v - point_a.v)
    dist_units = math.hypot(dx, dy)
    if dist_units <= CALIBRATION_EPSILON:
        raise CalibrationError("Punkty kalibracji A i B nie mogą się pokrywać.")

    meters_per_unit = known_distance_m / dist_units
    eff_rotation_deg = -math.degrees(math.atan2(dy, dx)) if align_horizontal else rotation_deg

    base_cal = UnderlayCalibration(
        coordinate_space=coordinate_space,
        reference_point_a=point_a,
        reference_point_b=point_b,
        known_distance_m=known_distance_m,
        known_distance_source=known_distance_source,
        known_distance_status=known_distance_status,
        meters_per_unit=meters_per_unit,
        rotation_deg=eff_rotation_deg,
        origin_underlay=eff_origin,
        origin_model_m=origin_model_m,
        y_axis_inverted=y_axis_inverted,
        tolerance_m=tolerance_m,
        status=VerificationStatus.UNVERIFIED,
    )

    if not control_measurements:
        return base_cal

    checks, max_disc, aniso_suspected, aniso_ratio = evaluate_control_measurements(
        base_cal,
        control_measurements,
        tolerance_m=tolerance_m,
    )
    all_ok = all(chk.within_tolerance for chk in checks)
    known_trusted = (
        known_distance_source not in UNTRUSTED_CALIBRATION_SOURCES
        and known_distance_status
        not in (
            VerificationStatus.REJECTED,
            VerificationStatus.ESTIMATED,
            VerificationStatus.UNKNOWN,
        )
    )
    checks_trusted = all(
        chk.source is not None
        and chk.status is not None
        and chk.source not in UNTRUSTED_CALIBRATION_SOURCES
        and chk.status not in UNTRUSTED_CALIBRATION_STATUSES
        for chk in checks
    )
    status = (
        VerificationStatus.CROSS_CHECKED
        if (all_ok and not aniso_suspected and known_trusted and checks_trusted)
        else VerificationStatus.UNVERIFIED
    )

    return base_cal.model_copy(
        update={
            "control_checks": checks,
            "max_discrepancy_m": max_disc,
            "anisotropy_suspected": aniso_suspected,
            "anisotropy_ratio": aniso_ratio,
            "status": status,
        }
    )


def calibration_from_declared_scale(
    coordinate_space: UnderlayCoordinateSpace,
    scale_denom: int,
    *,
    dpi: float | None = None,
    width_units: float = 0.0,
    height_units: float = 0.0,
    y_axis_inverted: bool = True,
    tolerance_m: float = DEFAULT_CALIBRATION_TOLERANCE_M,
) -> UnderlayCalibration:
    """Build an initial UNVERIFIED calibration from a printed PDF scale denominator (e.g. 50 for 1:50)."""
    if scale_denom <= 0:
        raise CalibrationError(f"Deklarowany mianownik skali musi być dodatni: 1:{scale_denom}.")
    if not math.isfinite(tolerance_m) or tolerance_m <= 0.0:
        raise CalibrationError(
            f"Tolerancja kalibracji musi być dodatnią liczbą skończoną: {tolerance_m} m."
        )
    if coordinate_space == UnderlayCoordinateSpace.PDF_PT:
        meters_per_unit = (float(scale_denom) / 1000.0) * (MM_PER_INCH / PT_PER_INCH)
    elif coordinate_space == UnderlayCoordinateSpace.IMAGE_PX:
        if dpi is None or not math.isfinite(dpi) or dpi <= 0.0:
            raise CalibrationError(
                "Dla podkładu rastrowego z deklarowaną skalą wymagana jest dodatnia wartość DPI."
            )
        meters_per_unit = (float(scale_denom) / 1000.0) * (MM_PER_INCH / dpi)
    else:
        raise CalibrationError(
            f"Deklarowana skala wydruku nie dotyczy przestrzeni współrzędnych '{coordinate_space.value}'."
        )

    origin_v = height_units if y_axis_inverted else 0.0
    ref_len = max(width_units * 0.5, 1.0)
    return UnderlayCalibration(
        coordinate_space=coordinate_space,
        reference_point_a=PointUV(u=0.0, v=origin_v),
        reference_point_b=PointUV(u=ref_len, v=origin_v),
        known_distance_m=ref_len * meters_per_unit,
        known_distance_source=MeasurementSource.ARCHIVED_DOCUMENT,
        known_distance_status=VerificationStatus.UNVERIFIED,
        meters_per_unit=meters_per_unit,
        rotation_deg=0.0,
        origin_underlay=PointUV(u=0.0, v=origin_v),
        origin_model_m=Point2D(x=0.0, y=0.0),
        y_axis_inverted=y_axis_inverted,
        tolerance_m=tolerance_m,
        declared_scale_denom=scale_denom,
        status=VerificationStatus.UNVERIFIED,
    )


def calibration_from_dxf_units(
    units_code: int,
    *,
    origin_underlay: PointUV = PointUV(u=0.0, v=0.0),
    tolerance_m: float = DEFAULT_CALIBRATION_TOLERANCE_M,
) -> UnderlayCalibration:
    """Build an initial UNVERIFIED calibration from a known DXF $INSUNITS code."""
    unit_info = DXF_UNIT_METERS.get(units_code)
    if unit_info is None:
        raise CalibrationError(
            f"Nieznany lub bezwymiarowy kod jednostek DXF ($INSUNITS={units_code}). "
            f"Podaj jednostki jawnie (--units mm|cm|m|in|ft) lub wykonaj kalibrację 2-punktową."
        )
    if not math.isfinite(tolerance_m) or tolerance_m <= 0.0:
        raise CalibrationError(
            f"Tolerancja kalibracji musi być dodatnią liczbą skończoną: {tolerance_m} m."
        )
    _, meters_per_unit = unit_info
    return UnderlayCalibration(
        coordinate_space=UnderlayCoordinateSpace.DXF_UNITS,
        reference_point_a=origin_underlay,
        reference_point_b=PointUV(u=origin_underlay.u + 1.0 / meters_per_unit, v=origin_underlay.v),
        known_distance_m=1.0,
        known_distance_source=MeasurementSource.IMPORTED_DXF,
        known_distance_status=VerificationStatus.UNVERIFIED,
        meters_per_unit=meters_per_unit,
        rotation_deg=0.0,
        origin_underlay=origin_underlay,
        origin_model_m=Point2D(x=0.0, y=0.0),
        y_axis_inverted=False,
        tolerance_m=tolerance_m,
        status=VerificationStatus.UNVERIFIED,
    )


def calibrate_underlay(
    underlay: UnderlayReference,
    cal_input: CalibrationInput,
) -> UnderlayReference:
    """Return a new UnderlayReference enriched with a calibrated transform (no input mutation)."""
    y_axis_inverted = underlay.coordinate_space != UnderlayCoordinateSpace.DXF_UNITS
    calibration = calibrate_from_points(
        coordinate_space=underlay.coordinate_space,
        point_a=cal_input.point_a,
        point_b=cal_input.point_b,
        known_distance_m=cal_input.known_distance_m,
        y_axis_inverted=y_axis_inverted,
        align_horizontal=cal_input.align_horizontal,
        rotation_deg=cal_input.rotation_deg,
        origin_underlay=cal_input.origin_underlay,
        origin_model_m=cal_input.origin_model_m,
        tolerance_m=cal_input.tolerance_m,
        known_distance_source=cal_input.known_distance_source,
        known_distance_status=cal_input.known_distance_status,
        control_measurements=cal_input.control_measurements,
    )
    notes = [
        n
        for n in underlay.notes
        if "nie posiada wiarygodnej skali" not in n
        and "Nie zgadnięto skali" not in n
    ]
    if calibration.anisotropy_suspected and calibration.anisotropy_ratio is not None:
        pct = (calibration.anisotropy_ratio - 1.0) * 100.0
        notes.append(
            f"Wykryto podejrzenie anizotropii/skurczu skanu między osiami (~{pct:.2f}%). "
            f"Nie zastosowano rozciągania osi; zachowano rzeczywiste kąty."
        )
    return underlay.model_copy(update={"calibration": calibration, "notes": tuple(notes)})


def load_calibration_input_json(path: Path) -> CalibrationInput:
    """Load and validate a CalibrationInput JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return CalibrationInput.model_validate(data)


def save_underlay_json(underlay: UnderlayReference, output_path: Path) -> Path:
    """Write an UnderlayReference JSON atomically in UTF-8."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        underlay.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")
    try:
        tmp_path.write_text(payload + "\n", encoding="utf-8")
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return output_path


def load_underlay_json(path: Path) -> UnderlayReference:
    """Load and validate an UnderlayReference JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return UnderlayReference.model_validate(data)
