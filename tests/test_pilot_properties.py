"""Property-based tests (Hypothesis) for Business Pilot engine invariants (v1.0 – TASK 010A)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.models import Apartment
from scan2plan.pilot_engine import (
    evaluate_apartment_accuracy,
    evaluate_control_samples,
    summarize_times,
)
from scan2plan.pilot_models import ControlCheckSample, PilotCase, TimeEntry

_finite_len = st.floats(min_value=0.1, max_value=50.0, allow_nan=False, allow_infinity=False)
_finite_delta = st.floats(min_value=-20.0, max_value=20.0, allow_nan=False, allow_infinity=False)
_angle_rad = st.floats(min_value=-math.pi, max_value=math.pi, allow_nan=False, allow_infinity=False)
_minutes = st.floats(min_value=0.5, max_value=300.0, allow_nan=False, allow_infinity=False)
_phases = st.sampled_from(
    [
        "field_measurement",
        "underlay_calibration",
        "vectorization_editing",
        "documentation_photos",
        "takeoff_export",
        "review_qa",
    ]
)


def _transformed_rect(
    w: float,
    h: float,
    tx: float,
    ty: float,
    theta: float,
) -> Apartment:
    c, s = math.cos(theta), math.sin(theta)
    pts = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    verts = []
    for idx, (x, y) in enumerate(pts, start=1):
        rx = x * c - y * s + tx
        ry = x * s + y * c + ty
        verts.append({"id": f"v{idx}", "x": rx, "y": ry, "source": "laser_measurement"})
    raw = {
        "schema_version": "1.1",
        "project_id": "PROP",
        "name": "Prop Rect",
        "units": "m",
        "state": "observed",
        "vertices": verts,
        "boundary_segments": [
            {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2", "structural_type": "unknown", "thickness_m": None},
            {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3", "structural_type": "unknown", "thickness_m": None},
            {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4", "structural_type": "unknown", "thickness_m": None},
            {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1", "structural_type": "unknown", "thickness_m": None},
        ],
        "rooms": [
            {
                "id": "r1",
                "name": "Pokój",
                "vertex_ids": ["v1", "v2", "v3", "v4"],
                "height_m": 2.7,
                "height_source": "laser_measurement",
                "height_status": "measured",
            }
        ],
        "walls": [],
        "openings": [],
    }
    return Apartment.model_validate(raw)


@given(
    pairs=st.lists(st.tuples(_finite_len, _finite_len), min_size=1, max_size=20),
    tol=st.floats(min_value=1.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=60, deadline=None)
def test_control_sample_error_ordering_and_symmetry(pairs: list[tuple[float, float]], tol: float) -> None:
    fwd = [
        ControlCheckSample(sample_id=f"s{i}", label=f"L{i}", reference_m=r, measured_m=m)
        for i, (r, m) in enumerate(pairs)
    ]
    rev = [
        ControlCheckSample(sample_id=f"s{i}", label=f"L{i}", reference_m=m, measured_m=r)
        for i, (r, m) in enumerate(pairs)
    ]
    ef = evaluate_control_samples(fwd, tol)
    er = evaluate_control_samples(rev, tol)
    assert ef.mae_mm is not None and ef.rmse_mm is not None and ef.max_abs_error_mm is not None
    assert ef.mae_mm <= ef.rmse_mm + 1e-9
    assert ef.rmse_mm <= ef.max_abs_error_mm + 1e-9
    assert ef.mae_mm == pytest.approx(er.mae_mm, abs=1e-9)
    assert ef.rmse_mm == pytest.approx(er.rmse_mm, abs=1e-9)
    assert ef.max_abs_error_mm == pytest.approx(er.max_abs_error_mm, abs=1e-9)


@given(
    w=st.floats(min_value=2.0, max_value=10.0, allow_nan=False, allow_infinity=False),
    h=st.floats(min_value=2.0, max_value=10.0, allow_nan=False, allow_infinity=False),
    tx=_finite_delta,
    ty=_finite_delta,
    theta=_angle_rad,
)
@settings(max_examples=40, deadline=None)
def test_apartment_accuracy_translation_rotation_invariant(
    w: float,
    h: float,
    tx: float,
    ty: float,
    theta: float,
) -> None:
    ref = _transformed_rect(w, h, 0.0, 0.0, 0.0)
    moved = _transformed_rect(w, h, tx, ty, theta)
    acc = evaluate_apartment_accuracy(ref, moved, area_tolerance_pct=0.5)
    assert acc.matched_room_count == 1
    assert acc.area_mae_m2 is not None and acc.area_mae_m2 < 1e-6
    assert acc.all_rooms_within_tolerance is True


@given(
    specs=st.lists(
        st.tuples(_phases, _minutes, st.one_of(st.none(), _minutes)),
        min_size=1,
        max_size=15,
    )
)
@settings(max_examples=50, deadline=None)
def test_time_summary_conservation_and_json_roundtrip(
    specs: list[tuple[str, float, float | None]],
) -> None:
    entries = tuple(
        TimeEntry(
            entry_id=f"e{i}",
            phase=phase,  # type: ignore[arg-type]
            actual_minutes=actual,
            baseline_minutes=base,
            baseline_source="manual" if base is not None else None,
        )
        for i, (phase, actual, base) in enumerate(specs)
    )
    summary = summarize_times(entries)
    assert summary.total_actual_minutes == pytest.approx(sum(p.actual_minutes for p in summary.phases), abs=1e-9)
    assert summary.baseline_coverage_count == sum(p.baseline_coverage_count for p in summary.phases)
    case = PilotCase(case_id="roundtrip_1", title="Roundtrip", time_entries=entries)
    reloaded = PilotCase.model_validate_json(case.model_dump_json())
    assert reloaded == case
