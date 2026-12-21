"""Tests for deterministic 2-point underlay calibration, cross-check, and anisotropy detection."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from scan2plan.calibration import (
    CalibrationError,
    CalibrationInput,
    calibrate_from_points,
    calibrate_underlay,
    calibration_from_declared_scale,
    calibration_from_dxf_units,
    model_to_underlay,
    underlay_to_model,
)
from scan2plan.models import (
    ControlMeasurement,
    Point2D,
    PointUV,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
    VerificationStatus,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "portable_calibration_cases.json"


def _make_png_underlay(width: float = 1000.0, height: float = 800.0) -> UnderlayReference:
    return UnderlayReference(
        id="und_test",
        source_path="demo.png",
        source_format=UnderlayFormat.PNG,
        source_sha256="a" * 64,
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        width_units=width,
        height_units=height,
    )


def test_portable_calibration_cases() -> None:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for case in data["cases"]:
        cal = calibrate_from_points(
            coordinate_space=UnderlayCoordinateSpace(case["coordinate_space"]),
            point_a=PointUV(**case["point_a"]),
            point_b=PointUV(**case["point_b"]),
            known_distance_m=case["known_distance_m"],
            y_axis_inverted=case["y_axis_inverted"],
            align_horizontal=case["align_horizontal"],
            rotation_deg=case["rotation_deg"],
            origin_model_m=Point2D(**case["origin_model_m"]),
        )
        assert cal.meters_per_unit == pytest.approx(case["expected_meters_per_unit"], rel=1e-9)
        assert cal.rotation_deg == pytest.approx(case["expected_rotation_deg"], abs=1e-9)
        for sample in case["samples"]:
            pt = underlay_to_model(PointUV(**sample["uv"]), cal)
            assert pt.x == pytest.approx(sample["expected_xy"]["x"], abs=1e-9)
            assert pt.y == pytest.approx(sample["expected_xy"]["y"], abs=1e-9)
            back = model_to_underlay(pt, cal)
            assert back.u == pytest.approx(sample["uv"]["u"], abs=1e-9)
            assert back.v == pytest.approx(sample["uv"]["v"], abs=1e-9)


def test_control_measurements_cross_check_and_failure_status() -> None:
    und = _make_png_underlay()
    # Passing cross-check: 400 px -> 4.0 m (0.01 m/px), vertical 300 px -> 3.0 m
    cal_ok = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.02,
            control_measurements=(
                ControlMeasurement(
                    id="chk_v",
                    label="Szerokość pionowa",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=300),
                    expected_distance_m=3.005,  # 5 mm discrepancy <= 20 mm
                ),
            ),
        ),
    )
    assert cal_ok.calibration is not None
    assert cal_ok.calibration.status == VerificationStatus.CROSS_CHECKED
    assert cal_ok.calibration.anisotropy_suspected is False
    assert cal_ok.calibration.max_discrepancy_m == pytest.approx(0.005, abs=1e-9)

    # No control checks -> MUST remain UNVERIFIED
    cal_no_chk = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
        ),
    )
    assert cal_no_chk.calibration is not None
    assert cal_no_chk.calibration.status == VerificationStatus.UNVERIFIED

    # Failing cross-check -> UNVERIFIED
    cal_bad = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.02,
            control_measurements=(
                ControlMeasurement(
                    id="chk_bad",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=300),
                    expected_distance_m=3.06,  # 60 mm discrepancy
                ),
            ),
        ),
    )
    assert cal_bad.calibration is not None
    assert cal_bad.calibration.status == VerificationStatus.UNVERIFIED
    assert cal_bad.calibration.control_checks[0].within_tolerance is False


def test_anisotropy_detection_flags_paper_shrink_without_distorting_angles() -> None:
    """Różnica skali X vs Y (np. skurcz ksero 3%) wykrywana bez cichego rozciągania."""
    und = _make_png_underlay()
    # Horizontal reference: 400 px == 4.00 m (scale 0.01 m/px)
    # Vertical scan shrunk by 3%: 291 px instead of 300 px for real 3.00 m -> ratio 2.91/3.00 = 0.97
    cal_ref = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.0,
            tolerance_m=0.02,
            control_measurements=(
                ControlMeasurement(
                    id="chk_y_shrunk",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=309),
                    expected_distance_m=3.0,
                ),
            ),
        ),
    )
    cal = cal_ref.calibration
    assert cal is not None
    assert cal.anisotropy_suspected is True
    assert cal.anisotropy_ratio == pytest.approx(3.0 / 2.91, rel=1e-4)
    assert cal.status == VerificationStatus.UNVERIFIED
    # Isotropic transform preserved: 90° corner in px remains 90° in meters
    p0 = underlay_to_model(PointUV(u=100, v=600), cal)
    px = underlay_to_model(PointUV(u=500, v=600), cal)
    py = underlay_to_model(PointUV(u=100, v=309), cal)
    dot = (px.x - p0.x) * (py.x - p0.x) + (px.y - p0.y) * (py.y - p0.y)
    assert dot == pytest.approx(0.0, abs=1e-9)


def test_uniform_scale_error_does_not_false_positive_as_anisotropy() -> None:
    und = _make_png_underlay()
    # Suppose reference A-B was entered as 4.20 m instead of 4.00 m (both X and Y scaled by 1.05x)
    # Control horizontal and vertical both measure 1.05x expected -> NOT anisotropic!
    cal_ref = calibrate_underlay(
        und,
        CalibrationInput(
            point_a=PointUV(u=100, v=600),
            point_b=PointUV(u=500, v=600),
            known_distance_m=4.2,
            tolerance_m=0.02,
            control_measurements=(
                ControlMeasurement(
                    id="chk_h",
                    point_a=PointUV(u=100, v=500),
                    point_b=PointUV(u=500, v=500),
                    expected_distance_m=4.0,
                ),
                ControlMeasurement(
                    id="chk_v",
                    point_a=PointUV(u=100, v=600),
                    point_b=PointUV(u=100, v=300),
                    expected_distance_m=3.0,
                ),
            ),
        ),
    )
    assert cal_ref.calibration is not None
    assert cal_ref.calibration.anisotropy_suspected is False
    assert cal_ref.calibration.status == VerificationStatus.UNVERIFIED


def test_invalid_calibration_inputs_raise_controlled_error() -> None:
    with pytest.raises(CalibrationError):
        calibrate_from_points(
            coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
            point_a=PointUV(u=10, v=10),
            point_b=PointUV(u=10, v=10),
            known_distance_m=2.0,
            y_axis_inverted=True,
        )
    with pytest.raises(CalibrationError):
        calibrate_from_points(
            coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
            point_a=PointUV(u=0, v=0),
            point_b=PointUV(u=100, v=0),
            known_distance_m=-4.0,
            y_axis_inverted=True,
        )
    with pytest.raises(CalibrationError):
        calibration_from_dxf_units(0)
    with pytest.raises(CalibrationError):
        calibration_from_declared_scale(UnderlayCoordinateSpace.PDF_PT, 0)


@settings(max_examples=80, deadline=None)
@given(
    au=st.floats(-5000.0, 5000.0, allow_nan=False, allow_infinity=False),
    av=st.floats(-5000.0, 5000.0, allow_nan=False, allow_infinity=False),
    du=st.floats(-500.0, 500.0, allow_nan=False, allow_infinity=False),
    dv=st.floats(-500.0, 500.0, allow_nan=False, allow_infinity=False),
    known_m=st.floats(0.5, 50.0, allow_nan=False, allow_infinity=False),
    rot_deg=st.floats(-180.0, 180.0, allow_nan=False, allow_infinity=False),
    y_inv=st.booleans(),
    pu=st.floats(-2000.0, 2000.0, allow_nan=False, allow_infinity=False),
    pv=st.floats(-2000.0, 2000.0, allow_nan=False, allow_infinity=False),
)
def test_property_calibration_roundtrip_and_distance_preservation(
    au: float,
    av: float,
    du: float,
    dv: float,
    known_m: float,
    rot_deg: float,
    y_inv: bool,
    pu: float,
    pv: float,
) -> None:
    if math.hypot(du, dv) < 1.0:
        return
    pa = PointUV(u=au, v=av)
    pb = PointUV(u=au + du, v=av + dv)
    cal = calibrate_from_points(
        coordinate_space=(
            UnderlayCoordinateSpace.IMAGE_PX if y_inv else UnderlayCoordinateSpace.DXF_UNITS
        ),
        point_a=pa,
        point_b=pb,
        known_distance_m=known_m,
        y_axis_inverted=y_inv,
        rotation_deg=rot_deg,
    )
    # Distance A->B in meters equals known_distance_m
    ma = underlay_to_model(pa, cal)
    mb = underlay_to_model(pb, cal)
    assert math.hypot(mb.x - ma.x, mb.y - ma.y) == pytest.approx(known_m, rel=1e-9, abs=1e-9)

    # Bijective roundtrip underlay -> model -> underlay
    p_in = PointUV(u=pu, v=pv)
    p_m = underlay_to_model(p_in, cal)
    p_back = model_to_underlay(p_m, cal)
    assert p_back.u == pytest.approx(p_in.u, rel=1e-8, abs=1e-6)
    assert p_back.v == pytest.approx(p_in.v, rel=1e-8, abs=1e-6)
