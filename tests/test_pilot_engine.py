"""Unit tests for v1.0 Business Pilot models and deterministic evaluation engine (TASK 010A)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.models import Apartment
from scan2plan.pilot_engine import (
    evaluate_apartment_accuracy,
    evaluate_control_samples,
    evaluate_pilot_case,
    summarize_pilot_cohort,
    summarize_times,
)
from scan2plan.pilot_models import (
    ControlCheckSample,
    PilotCase,
    PilotChecklistItem,
    PilotEvaluationError,
    PilotFeedbackItem,
    TimeEntry,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(name: str) -> Apartment:
    raw = json.loads((EXAMPLES_DIR / name).read_text(encoding="utf-8"))
    return Apartment.model_validate(raw)


def _rect_apartment(
    *,
    project_id: str,
    width: float,
    depth: float,
    height_m: float | None = 2.7,
) -> Apartment:
    raw = {
        "schema_version": "1.1",
        "project_id": project_id,
        "name": f"Test {project_id}",
        "units": "m",
        "state": "observed",
        "vertices": [
            {"id": "v1", "x": 0.0, "y": 0.0, "source": "laser_measurement"},
            {"id": "v2", "x": width, "y": 0.0, "source": "laser_measurement"},
            {"id": "v3", "x": width, "y": depth, "source": "laser_measurement"},
            {"id": "v4", "x": 0.0, "y": depth, "source": "laser_measurement"},
        ],
        "boundary_segments": [
            {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2", "structural_type": "unknown", "thickness_m": None},
            {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3", "structural_type": "unknown", "thickness_m": None},
            {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4", "structural_type": "unknown", "thickness_m": None},
            {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1", "structural_type": "unknown", "thickness_m": None},
        ],
        "rooms": [
            {
                "id": "r1",
                "name": "Salon",
                "vertex_ids": ["v1", "v2", "v3", "v4"],
                "height_m": height_m,
                "height_source": "laser_measurement" if height_m is not None else None,
                "height_status": "measured" if height_m is not None else "unknown",
            }
        ],
        "walls": [],
        "openings": [],
    }
    return Apartment.model_validate(raw)


def test_control_samples_empty_and_known_residuals() -> None:
    empty = evaluate_control_samples([], tolerance_mm=20.0)
    assert empty.sample_count == 0
    assert empty.mae_mm is None
    assert empty.rmse_mm is None
    assert empty.max_abs_error_mm is None
    assert empty.within_tolerance is None

    samples = [
        ControlCheckSample(sample_id="c1", label="Ściana N", reference_m=4.000, measured_m=4.010),
        ControlCheckSample(sample_id="c2", label="Ściana S", reference_m=4.000, measured_m=3.970),
    ]
    res = evaluate_control_samples(samples, tolerance_mm=20.0)
    # Signed: +10 mm and -30 mm -> MAE = 20 mm, RMSE = sqrt((100+900)/2) = sqrt(500), max = 30 mm.
    assert res.passed_count == 1
    assert res.failed_count == 1
    assert res.mae_mm == pytest.approx(20.0, abs=1e-9)
    assert res.rmse_mm == pytest.approx(math.sqrt(500.0), abs=1e-9)
    assert res.max_abs_error_mm == pytest.approx(30.0, abs=1e-9)
    assert res.within_tolerance is False
    assert res.samples[0].error_mm == pytest.approx(10.0, abs=1e-9)
    assert res.samples[1].error_mm == pytest.approx(-30.0, abs=1e-9)


def test_apartment_accuracy_identical_and_known_delta_and_missing_height() -> None:
    ref = _rect_apartment(project_id="REF", width=4.0, depth=5.0, height_m=2.70)
    same = evaluate_apartment_accuracy(ref, ref, area_tolerance_pct=1.0)
    assert same.matched_room_count == 1
    assert same.area_mae_m2 == pytest.approx(0.0, abs=1e-9)
    assert same.height_max_abs_mm == pytest.approx(0.0, abs=1e-9)
    assert same.all_rooms_within_tolerance is True

    # Pilot width 4.05 -> area 20.25 vs 20.00 (+0.25 m2, +1.25% -> exceeds 1.0%), height missing -> None.
    pilot = _rect_apartment(project_id="PILOT", width=4.05, depth=5.0, height_m=None)
    res = evaluate_apartment_accuracy(ref, pilot, area_tolerance_pct=1.0)
    assert res.total_floor_area_ref_m2 == pytest.approx(20.0, abs=1e-9)
    assert res.total_floor_area_pilot_m2 == pytest.approx(20.25, abs=1e-9)
    assert res.total_floor_area_delta_m2 == pytest.approx(0.25, abs=1e-9)
    assert res.total_floor_area_delta_pct == pytest.approx(1.25, abs=1e-9)
    assert res.height_sample_count == 0
    assert res.height_mae_mm is None
    assert res.height_max_abs_mm is None
    assert res.all_rooms_within_tolerance is False


def test_apartment_accuracy_blocks_invalid_apartment() -> None:
    valid = _rect_apartment(project_id="OK", width=4.0, depth=3.0)
    invalid = _load_example("apartment_invalid.json")
    with pytest.raises(PilotEvaluationError):
        evaluate_apartment_accuracy(valid, invalid, area_tolerance_pct=1.0)


def test_summarize_times_strictly_pairs_baseline_subset() -> None:
    no_base = summarize_times(
        [TimeEntry(entry_id="t1", phase="field_measurement", actual_minutes=25.0)]
    )
    assert no_base.total_actual_minutes == pytest.approx(25.0)
    assert no_base.baseline_coverage_count == 0
    assert no_base.total_baseline_minutes is None
    assert no_base.total_saved_minutes is None
    assert no_base.total_saved_pct is None

    mixed = summarize_times(
        [
            TimeEntry(
                entry_id="t1",
                phase="field_measurement",
                actual_minutes=30.0,
                baseline_minutes=60.0,
                baseline_source="Pomiar taśmą",
            ),
            TimeEntry(
                entry_id="t2",
                phase="review_qa",
                actual_minutes=20.0,
                baseline_minutes=None,
            ),
        ]
    )
    # Total actual = 50 min, paired subset = 30 vs 60 -> saved 30 min (50%), NOT 60 - 50 = 10 min!
    assert mixed.total_actual_minutes == pytest.approx(50.0)
    assert mixed.baseline_coverage_count == 1
    assert mixed.actual_minutes_with_baseline == pytest.approx(30.0)
    assert mixed.total_baseline_minutes == pytest.approx(60.0)
    assert mixed.total_saved_minutes == pytest.approx(30.0)
    assert mixed.total_saved_pct == pytest.approx(50.0)


def test_pilot_case_readiness_and_cohort_aggregation() -> None:
    all_passed = tuple(
        PilotChecklistItem(item_id=f"i{i}", category="Pomiar", label_pl=f"Krok {i}", status="passed")
        for i in range(2)
    )
    case_ok = PilotCase(
        case_id="case_ok",
        title="Mieszkanie A",
        status="completed",
        checklist=all_passed,
        control_samples=(
            ControlCheckSample(sample_id="s1", label="A", reference_m=3.0, measured_m=3.005),
        ),
        time_entries=(
            TimeEntry(
                entry_id="t1",
                phase="field_measurement",
                actual_minutes=20.0,
                baseline_minutes=40.0,
                baseline_source="Poprzedni pomiar",
            ),
        ),
        feedback=(
            PilotFeedbackItem(
                feedback_id="f1",
                actor_role="architect",
                severity="PRAISE",
                area="DXF",
                message_pl="Czytelne warstwy.",
            ),
        ),
    )
    case_blocked = PilotCase(
        case_id="case_blk",
        title="Mieszkanie B",
        status="in_progress",
        checklist=(
            PilotChecklistItem(item_id="i1", category="Pomiar", label_pl="Krok", status="failed"),
        ),
        control_samples=(
            ControlCheckSample(sample_id="s1", label="B", reference_m=5.0, measured_m=5.030),
        ),
        time_entries=(
            TimeEntry(entry_id="t1", phase="review_qa", actual_minutes=15.0),
        ),
        feedback=(
            PilotFeedbackItem(
                feedback_id="f1",
                actor_role="inspector",
                severity="BLOCKER",
                area="Ściany",
                message_pl="Brak oznaczenia ściany nośnej.",
            ),
        ),
    )
    ev1 = evaluate_pilot_case(case_ok)
    ev2 = evaluate_pilot_case(case_blocked)
    assert ev1.ready_for_rollout_review is True
    assert ev2.ready_for_rollout_review is False
    assert ev2.feedback_summary.blocker_count == 1
    assert len(ev2.readiness_blockers_pl) >= 2

    cohort = summarize_pilot_cohort([ev1, ev2])
    assert cohort.case_count == 2
    assert cohort.completed_case_count == 1
    assert cohort.ready_for_rollout_review_count == 1
    assert cohort.total_control_samples == 2
    # Weighted MAE = (5 + 30) / 2 = 17.5 mm, max = 30.0 mm.
    assert cohort.control_mae_mm == pytest.approx(17.5, abs=1e-9)
    assert cohort.control_max_abs_mm == pytest.approx(30.0, abs=1e-9)
    assert cohort.total_actual_minutes == pytest.approx(35.0)
    assert cohort.paired_actual_minutes == pytest.approx(20.0)
    assert cohort.paired_baseline_minutes == pytest.approx(40.0)
    assert cohort.paired_saved_minutes == pytest.approx(20.0)
    assert cohort.paired_saved_pct == pytest.approx(50.0)
    assert cohort.total_blocker_count == 1


def test_models_reject_bool_nan_duplicates_and_path_traversal_id() -> None:
    with pytest.raises(ValidationError):
        ControlCheckSample(sample_id="c1", label="bad", reference_m=True, measured_m=2.0)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ControlCheckSample(sample_id="c1", label="bad", reference_m=float("nan"), measured_m=2.0)
    with pytest.raises(ValidationError):
        PilotCase(case_id="../escape", title="Bad ID")
    with pytest.raises(ValidationError):
        PilotCase(
            case_id="dup_case",
            title="Duplicate",
            control_samples=(
                ControlCheckSample(sample_id="s1", label="A", reference_m=1.0, measured_m=1.0),
                ControlCheckSample(sample_id="s1", label="B", reference_m=2.0, measured_m=2.0),
            ),
        )
    # baseline_minutes requires explicit baseline_source.
    with pytest.raises(ValidationError):
        TimeEntry(entry_id="tb", phase="field_measurement", actual_minutes=10.0, baseline_minutes=20.0)


def test_audit_regressions_unmatched_rooms_empty_case_and_negative_savings() -> None:
    # HIGH #1: 0 matched rooms with unmatched rooms must NOT yield ready=True or tolerance=None.
    ref = _rect_apartment(project_id="R1", width=4.0, depth=5.0)
    far_pilot = Apartment.model_validate(
        {
            **ref.model_dump(mode="json"),
            "project_id": "P1",
            "vertices": [
                {"id": "v10", "x": 100.0, "y": 100.0, "source": "laser_measurement"},
                {"id": "v11", "x": 104.0, "y": 100.0, "source": "laser_measurement"},
                {"id": "v12", "x": 104.0, "y": 105.0, "source": "laser_measurement"},
                {"id": "v13", "x": 100.0, "y": 105.0, "source": "laser_measurement"},
            ],
            "boundary_segments": [
                {"id": "sx1", "start_vertex_id": "v10", "end_vertex_id": "v11", "structural_type": "unknown", "thickness_m": None},
                {"id": "sx2", "start_vertex_id": "v11", "end_vertex_id": "v12", "structural_type": "unknown", "thickness_m": None},
                {"id": "sx3", "start_vertex_id": "v12", "end_vertex_id": "v13", "structural_type": "unknown", "thickness_m": None},
                {"id": "sx4", "start_vertex_id": "v13", "end_vertex_id": "v10", "structural_type": "unknown", "thickness_m": None},
            ],
            "rooms": [
                {
                    "id": "r_other",
                    "name": "Inny",
                    "vertex_ids": ["v10", "v11", "v12", "v13"],
                    "height_m": 2.7,
                    "height_source": "laser_measurement",
                    "height_status": "measured",
                }
            ],
        }
    )
    acc = evaluate_apartment_accuracy(ref, far_pilot, area_tolerance_pct=1.0)
    assert acc.matched_room_count == 0
    assert acc.unmatched_reference_rooms == 1
    assert acc.unmatched_pilot_rooms == 1
    assert acc.all_rooms_within_tolerance is False

    # MEDIUM #2: Empty draft case must never be ready_for_rollout_review.
    empty_draft = PilotCase(case_id="empty_draft", title="Pusty", status="draft", checklist=())
    ev_empty = evaluate_pilot_case(empty_draft)
    assert ev_empty.ready_for_rollout_review is False
    assert len(ev_empty.readiness_blockers_pl) >= 3

    # Negative savings (actual > baseline) preserved honestly.
    neg = summarize_times(
        [
            TimeEntry(
                entry_id="tn",
                phase="field_measurement",
                actual_minutes=50.0,
                baseline_minutes=40.0,
                baseline_source="Pomiar ręczny",
            )
        ]
    )
    assert neg.total_saved_minutes == pytest.approx(-10.0)
    assert neg.total_saved_pct == pytest.approx(-25.0)
