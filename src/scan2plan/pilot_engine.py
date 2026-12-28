"""Pure deterministic Business Pilot evaluation engine (v1.0 – TASK 010A).

Design guarantees:
- Pure functions: never mutates input ``PilotCase`` or ``Apartment`` objects, zero disk/network I/O.
- Reuses ``compare_apartments()`` from ``diff_engine.py`` (zero duplicated pairing or geometry math).
- Missing data stays strictly ``None`` (never coerced to ``0.0``).
- Time savings are computed strictly over the paired subset of entries that explicitly supply
  ``baseline_minutes``.
- All readiness flags are informational review aids, never formal building-code certifications.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence

from scan2plan.diff_engine import DiffBlockedError, DiffOptions, MetricDelta, compare_apartments
from scan2plan.models import Apartment
from scan2plan.pilot_models import (
    ChecklistSummary,
    ControlAccuracySummary,
    ControlCheckSample,
    ControlSampleError,
    FeedbackSummary,
    ModelAccuracySummary,
    PhaseTimeSummary,
    PilotCase,
    PilotCaseEvaluation,
    PilotChecklistItem,
    PilotCohortSummary,
    PilotEvaluationError,
    PilotFeedbackItem,
    RoomAccuracyDelta,
    TimeEntry,
    TimeMetricsSummary,
    TimePhase,
)


def _rmse(values: Sequence[float]) -> float:
    return math.sqrt(sum(v * v for v in values) / len(values))


def _mae(values: Sequence[float]) -> float:
    return sum(abs(v) for v in values) / len(values)


def evaluate_control_samples(
    samples: Sequence[ControlCheckSample],
    tolerance_mm: float,
) -> ControlAccuracySummary:
    """Compute signed/absolute residuals (mm) for independent laser/tape control samples."""
    if not samples:
        return ControlAccuracySummary(
            tolerance_mm=tolerance_mm,
            sample_count=0,
            passed_count=0,
            failed_count=0,
            mae_mm=None,
            rmse_mm=None,
            max_abs_error_mm=None,
            within_tolerance=None,
            samples=(),
        )

    evaluated: list[ControlSampleError] = []
    errors_mm: list[float] = []
    passed = 0
    failed = 0
    for s in samples:
        err_mm = (s.measured_m - s.reference_m) * 1000.0
        abs_mm = abs(err_mm)
        ok = abs_mm <= tolerance_mm + 1e-9
        if ok:
            passed += 1
        else:
            failed += 1
        errors_mm.append(err_mm)
        evaluated.append(
            ControlSampleError(
                sample_id=s.sample_id,
                label=s.label,
                element_id=s.element_id,
                reference_m=s.reference_m,
                measured_m=s.measured_m,
                error_mm=err_mm,
                abs_error_mm=abs_mm,
                within_tolerance=ok,
                source=s.source,
            )
        )

    return ControlAccuracySummary(
        tolerance_mm=tolerance_mm,
        sample_count=len(evaluated),
        passed_count=passed,
        failed_count=failed,
        mae_mm=_mae(errors_mm),
        rmse_mm=_rmse(errors_mm),
        max_abs_error_mm=max(abs(v) for v in errors_mm),
        within_tolerance=(failed == 0),
        samples=tuple(evaluated),
    )


def evaluate_apartment_accuracy(
    reference_apt: Apartment,
    pilot_apt: Apartment,
    *,
    area_tolerance_pct: float,
    diff_options: DiffOptions | None = None,
) -> ModelAccuracySummary:
    """Compare pilot ``Apartment`` against reference ``Apartment`` via ``compare_apartments()``."""
    try:
        diff = compare_apartments(reference_apt, pilot_apt, options=diff_options)
    except DiffBlockedError as exc:
        raise PilotEvaluationError(str(exc)) from exc

    rooms: list[RoomAccuracyDelta] = []
    area_errors_m2: list[float] = []
    area_abs_pcts: list[float] = []
    height_errors_mm: list[float] = []
    matched_count = 0
    unmatched_ref = 0
    unmatched_pilot = 0
    tol_flags: list[bool] = []

    for rd in diff.rooms:
        is_matched = rd.baseline_id is not None and rd.target_id is not None
        if is_matched:
            matched_count += 1
        elif rd.baseline_id is not None:
            unmatched_ref += 1
        else:
            unmatched_pilot += 1

        room_name = rd.target_name or rd.baseline_name or rd.target_id or rd.baseline_id or rd.diff_id
        delta_height_mm = rd.height_m.delta * 1000.0 if rd.height_m.delta is not None else None
        within_tol: bool | None = None
        if is_matched and rd.area_m2.delta is not None:
            area_errors_m2.append(rd.area_m2.delta)
        if is_matched and rd.area_m2.delta_pct is not None:
            abs_pct = abs(rd.area_m2.delta_pct)
            area_abs_pcts.append(abs_pct)
            within_tol = abs_pct <= area_tolerance_pct + 1e-9
            tol_flags.append(within_tol)
        if is_matched and delta_height_mm is not None:
            height_errors_mm.append(delta_height_mm)

        rooms.append(
            RoomAccuracyDelta(
                diff_id=rd.diff_id,
                matched_by=rd.matched_by,
                reference_room_id=rd.baseline_id,
                pilot_room_id=rd.target_id,
                room_name=room_name,
                ref_area_m2=rd.area_m2.baseline,
                pilot_area_m2=rd.area_m2.target,
                delta_area_m2=rd.area_m2.delta,
                delta_area_pct=rd.area_m2.delta_pct,
                within_area_tolerance=within_tol,
                ref_perimeter_m=rd.perimeter_m.baseline,
                pilot_perimeter_m=rd.perimeter_m.target,
                delta_perimeter_m=rd.perimeter_m.delta,
                ref_height_m=rd.height_m.baseline,
                pilot_height_m=rd.height_m.target,
                delta_height_mm=delta_height_mm,
            )
        )

    total_area_delta = MetricDelta.from_values(
        diff.baseline_metrics.total_geometric_floor_area_m2,
        diff.target_metrics.total_geometric_floor_area_m2,
    )

    all_within: bool | None
    if unmatched_ref > 0 or unmatched_pilot > 0:
        all_within = False
    elif not tol_flags:
        all_within = None
    else:
        all_within = all(tol_flags)

    return ModelAccuracySummary(
        area_tolerance_pct=area_tolerance_pct,
        reference_project_id=diff.baseline_project_id,
        pilot_project_id=diff.target_project_id,
        matched_room_count=matched_count,
        unmatched_reference_rooms=unmatched_ref,
        unmatched_pilot_rooms=unmatched_pilot,
        wall_count_reference=len(reference_apt.walls),
        wall_count_pilot=len(pilot_apt.walls),
        opening_count_reference=len(reference_apt.openings),
        opening_count_pilot=len(pilot_apt.openings),
        total_floor_area_ref_m2=total_area_delta.baseline,
        total_floor_area_pilot_m2=total_area_delta.target,
        total_floor_area_delta_m2=total_area_delta.delta,
        total_floor_area_delta_pct=total_area_delta.delta_pct,
        area_mae_m2=_mae(area_errors_m2) if area_errors_m2 else None,
        area_rmse_m2=_rmse(area_errors_m2) if area_errors_m2 else None,
        area_max_abs_m2=max(abs(v) for v in area_errors_m2) if area_errors_m2 else None,
        area_max_abs_pct=max(area_abs_pcts) if area_abs_pcts else None,
        height_sample_count=len(height_errors_mm),
        height_mae_mm=_mae(height_errors_mm) if height_errors_mm else None,
        height_max_abs_mm=max(abs(v) for v in height_errors_mm) if height_errors_mm else None,
        all_rooms_within_tolerance=all_within,
        coordinate_frame_warning=diff.coordinate_frame_warning,
        rooms=tuple(rooms),
    )


def summarize_times(entries: Sequence[TimeEntry]) -> TimeMetricsSummary:
    """Aggregate actual minutes and strictly paired baseline savings by workflow phase."""
    by_phase: dict[TimePhase, list[TimeEntry]] = defaultdict(list)
    for entry in entries:
        by_phase[entry.phase].append(entry)

    phase_summaries: list[PhaseTimeSummary] = []
    for phase in sorted(by_phase.keys()):
        group = by_phase[phase]
        actual_sum = sum(e.actual_minutes for e in group)
        paired = [e for e in group if e.baseline_minutes is not None]
        if paired:
            p_actual = sum(e.actual_minutes for e in paired)
            p_base = sum(e.baseline_minutes for e in paired if e.baseline_minutes is not None)
            p_saved = p_base - p_actual
            p_pct = (p_saved / p_base) * 100.0 if p_base > 0.0 else None
        else:
            p_actual = None
            p_base = None
            p_saved = None
            p_pct = None
        phase_summaries.append(
            PhaseTimeSummary(
                phase=phase,
                entry_count=len(group),
                actual_minutes=actual_sum,
                baseline_coverage_count=len(paired),
                actual_minutes_with_baseline=p_actual,
                baseline_minutes=p_base,
                saved_minutes=p_saved,
                saved_pct=p_pct,
            )
        )

    total_actual = sum(e.actual_minutes for e in entries)
    all_paired = [e for e in entries if e.baseline_minutes is not None]
    if all_paired:
        tot_p_actual = sum(e.actual_minutes for e in all_paired)
        tot_p_base = sum(e.baseline_minutes for e in all_paired if e.baseline_minutes is not None)
        tot_saved = tot_p_base - tot_p_actual
        tot_pct = (tot_saved / tot_p_base) * 100.0 if tot_p_base > 0.0 else None
    else:
        tot_p_actual = None
        tot_p_base = None
        tot_saved = None
        tot_pct = None

    return TimeMetricsSummary(
        total_entry_count=len(entries),
        baseline_coverage_count=len(all_paired),
        total_actual_minutes=total_actual,
        actual_minutes_with_baseline=tot_p_actual,
        total_baseline_minutes=tot_p_base,
        total_saved_minutes=tot_saved,
        total_saved_pct=tot_pct,
        phases=tuple(phase_summaries),
    )


def summarize_checklist(items: Sequence[PilotChecklistItem]) -> ChecklistSummary:
    """Summarize completion and pass rate for the pilot checklist."""
    passed = sum(1 for i in items if i.status == "passed")
    failed = sum(1 for i in items if i.status == "failed")
    pending = sum(1 for i in items if i.status == "pending")
    na = sum(1 for i in items if i.status == "not_applicable")
    total = len(items)
    completion_pct = ((passed + failed + na) / total) * 100.0 if total > 0 else None
    applicable = passed + failed
    pass_rate_pct = (passed / applicable) * 100.0 if applicable > 0 else None
    return ChecklistSummary(
        total_count=total,
        passed_count=passed,
        failed_count=failed,
        pending_count=pending,
        not_applicable_count=na,
        completion_pct=completion_pct,
        pass_rate_pct=pass_rate_pct,
    )


def summarize_feedback(items: Sequence[PilotFeedbackItem]) -> FeedbackSummary:
    """Count recorded feedback items by severity."""
    return FeedbackSummary(
        total_count=len(items),
        blocker_count=sum(1 for i in items if i.severity == "BLOCKER"),
        high_count=sum(1 for i in items if i.severity == "HIGH"),
        medium_count=sum(1 for i in items if i.severity == "MEDIUM"),
        low_count=sum(1 for i in items if i.severity == "LOW"),
        praise_count=sum(1 for i in items if i.severity == "PRAISE"),
    )


def evaluate_pilot_case(
    case: PilotCase,
    *,
    pilot_apt: Apartment | None = None,
    reference_apt: Apartment | None = None,
    diff_options: DiffOptions | None = None,
) -> PilotCaseEvaluation:
    """Evaluate one ``PilotCase`` deterministically without mutating inputs."""
    control_summary = evaluate_control_samples(
        case.control_samples,
        case.tolerances.length_tolerance_mm,
    )
    checklist_summary = summarize_checklist(case.checklist)
    time_summary = summarize_times(case.time_entries)
    feedback_summary = summarize_feedback(case.feedback)

    warnings: list[str] = []
    model_summary: ModelAccuracySummary | None = None
    if reference_apt is not None and pilot_apt is not None:
        model_summary = evaluate_apartment_accuracy(
            reference_apt,
            pilot_apt,
            area_tolerance_pct=case.tolerances.area_tolerance_pct,
            diff_options=diff_options,
        )
        if model_summary.unmatched_reference_rooms > 0 or model_summary.unmatched_pilot_rooms > 0:
            warnings.append(
                "Nie wszystkie pomieszczenia zostały sparowane między modelem referencyjnym a pilotażowym."
            )
        if model_summary.coordinate_frame_warning:
            warnings.append(model_summary.coordinate_frame_warning)
    elif case.reference_relative_path and reference_apt is None:
        warnings.append("Wskazano model referencyjny, lecz nie został wczytany do porównania.")

    if control_summary.sample_count == 0:
        warnings.append("Brak próbek kontrolnych z dalmierza/taśmy (dokładność długości: brak danych).")
    if time_summary.total_entry_count == 0:
        warnings.append("Brak wpisów czasu pracy.")
    elif time_summary.baseline_coverage_count == 0:
        warnings.append("Brak czasu bazowego (baseline_minutes) — oszczędności pozostają nieokreślone.")

    blockers: list[str] = []
    if case.status in ("draft", "archived"):
        blockers.append(f"Status przypadku '{case.status}' nie pozwala na przegląd gotowości.")
    if feedback_summary.blocker_count > 0:
        blockers.append(f"Otwarte uwagi krytyczne (BLOCKER): {feedback_summary.blocker_count}.")
    if checklist_summary.total_count == 0 or (
        checklist_summary.passed_count + checklist_summary.failed_count == 0
    ):
        blockers.append("Checklista nie zawiera żadnych ocenionych punktów (passed/failed).")
    if checklist_summary.failed_count > 0:
        blockers.append(f"Niezaliczone punkty checklisty: {checklist_summary.failed_count}.")
    if checklist_summary.pending_count > 0:
        blockers.append(f"Nieukończone punkty checklisty: {checklist_summary.pending_count}.")
    if control_summary.sample_count == 0:
        blockers.append("Brak próbek kontrolnych z dalmierza/taśmy.")
    elif control_summary.within_tolerance is False:
        blockers.append(
            f"Przekroczono informacyjną tolerancję długości ({case.tolerances.length_tolerance_mm:.1f} mm)."
        )
    if time_summary.total_entry_count == 0:
        blockers.append("Brak wpisów czasu pracy.")
    if model_summary is not None and model_summary.all_rooms_within_tolerance is False:
        blockers.append(
            f"Przekroczono informacyjną tolerancję powierzchni ({case.tolerances.area_tolerance_pct:.2f}%) lub brak pary pokoi."
        )

    return PilotCaseEvaluation(
        case=case,
        checklist_summary=checklist_summary,
        control_accuracy=control_summary,
        model_accuracy=model_summary,
        time_summary=time_summary,
        feedback_summary=feedback_summary,
        ready_for_rollout_review=(len(blockers) == 0),
        readiness_blockers_pl=tuple(blockers),
        warnings_pl=tuple(warnings),
    )


def summarize_pilot_cohort(evaluations: Sequence[PilotCaseEvaluation]) -> PilotCohortSummary:
    """Aggregate KPIs honestly across multiple evaluated pilot cases."""
    total_samples = sum(ev.control_accuracy.sample_count for ev in evaluations)
    if total_samples > 0:
        weighted_abs_sum = sum(
            ev.control_accuracy.mae_mm * ev.control_accuracy.sample_count
            for ev in evaluations
            if ev.control_accuracy.mae_mm is not None
        )
        control_mae = weighted_abs_sum / total_samples
        control_max = max(
            ev.control_accuracy.max_abs_error_mm
            for ev in evaluations
            if ev.control_accuracy.max_abs_error_mm is not None
        )
    else:
        control_mae = None
        control_max = None

    with_model = [ev.model_accuracy for ev in evaluations if ev.model_accuracy is not None]
    maes = [m.area_mae_m2 for m in with_model if m.area_mae_m2 is not None]
    max_m2s = [m.area_max_abs_m2 for m in with_model if m.area_max_abs_m2 is not None]
    max_pcts = [m.area_max_abs_pct for m in with_model if m.area_max_abs_pct is not None]

    total_actual = sum(ev.time_summary.total_actual_minutes for ev in evaluations)
    total_entries = sum(ev.time_summary.total_entry_count for ev in evaluations)
    total_cov = sum(ev.time_summary.baseline_coverage_count for ev in evaluations)

    paired_evs = [ev.time_summary for ev in evaluations if ev.time_summary.baseline_coverage_count > 0]
    if paired_evs:
        p_actual = sum(t.actual_minutes_with_baseline for t in paired_evs if t.actual_minutes_with_baseline is not None)
        p_base = sum(t.total_baseline_minutes for t in paired_evs if t.total_baseline_minutes is not None)
        p_saved = p_base - p_actual
        p_pct = (p_saved / p_base) * 100.0 if p_base > 0.0 else None
    else:
        p_actual = None
        p_base = None
        p_saved = None
        p_pct = None

    return PilotCohortSummary(
        case_count=len(evaluations),
        completed_case_count=sum(1 for ev in evaluations if ev.case.status == "completed"),
        ready_for_rollout_review_count=sum(1 for ev in evaluations if ev.ready_for_rollout_review),
        total_control_samples=total_samples,
        control_mae_mm=control_mae,
        control_max_abs_mm=control_max,
        model_compared_case_count=len(with_model),
        mean_area_mae_m2=(sum(maes) / len(maes)) if maes else None,
        max_area_abs_m2=max(max_m2s) if max_m2s else None,
        max_area_abs_pct=max(max_pcts) if max_pcts else None,
        total_actual_minutes=total_actual,
        total_baseline_coverage_count=total_cov,
        total_time_entries=total_entries,
        paired_actual_minutes=p_actual,
        paired_baseline_minutes=p_base,
        paired_saved_minutes=p_saved,
        paired_saved_pct=p_pct,
        total_blocker_count=sum(ev.feedback_summary.blocker_count for ev in evaluations),
        total_high_count=sum(ev.feedback_summary.high_count for ev in evaluations),
    )
