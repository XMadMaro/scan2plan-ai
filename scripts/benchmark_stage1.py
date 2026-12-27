#!/usr/bin/env python3
"""Stage 1 manual benchmark runner for Scan2Plan AI (v0.5 – 005A/005B).

Runs reproducible evaluation suites on:
- 18-20 synthetic or custom Polish field-note sentences (text -> proposals -> deterministic validator),
- private phone recordings (.m4a/.mp4/.wav/...) stored strictly outside the Git repository,
- side-by-side comparison of saved JSON reports across prompts and models.

Hygiene rules enforced in code:
- Private workspace directories, recordings, transcripts, and benchmark reports must live outside
  the Git repository (default: ~/scan2plan_test/).
- Apartment JSON files are never modified.
- Live Gemini requests require explicit invocation and GEMINI_API_KEY; audio --dry-run works 100% offline.
- Cached transcripts (by source file SHA-256) are reused so the same recording is never billed twice.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scan2plan.ai_proposals import (
    AiProposalBatch,
    EvaluatedProposalBatch,
    FieldNoteTranscript,
    ProposalAssessment,
    ProposalStatus,
    evaluate_proposal_batch,
)
from scan2plan.audio import RecordingError, Transcriber, prepare_recording, transcript_id_for
from scan2plan.gemini_adapter import (
    DEFAULT_PROPOSAL_MODEL,
    DEFAULT_TRANSCRIPTION_MODEL,
    GeminiKeyError,
    GeminiLimitError,
    GeminiProposalExtractor,
    GeminiTranscriber,
)
from scan2plan.llm_adapter import (
    DEFAULT_OLLAMA_URL,
    DEFAULT_TIMEOUT_S,
    LlmAdapterError,
    OllamaProposalExtractor,
    ProposalExtractor,
    build_context_summary,
)
from scan2plan.validation import load_and_validate_json
from scan2plan.workspace import WorkspaceError, WorkspaceStore

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CASES_FILE = REPO_ROOT / "scripts" / "benchmark_stage1_cases.json"
DEFAULT_PROJECT_FILE = REPO_ROOT / "examples" / "apartment_multi_room.json"
DEFAULT_PRIVATE_DIR = Path.home() / "scan2plan_test"

NUMBER_TOLERANCE_M: float = 1e-4

DIMENSION_AND_GEOMETRY_FIELDS: frozenset[str] = frozenset(
    {
        "new_x",
        "new_y",
        "dx_m",
        "dy_m",
        "normal_offset_m",
        "new_length_m",
        "height_m",
        "thickness_m",
        "distance_from_ref_m",
        "width_m",
        "sill_height_m",
        "uncertainty_m",
        "height_uncertainty_m",
    }
)

_OPTIONAL_OPENING_FIELDS: tuple[str, ...] = ("height_m", "sill_height_m")
_VALID_OUTCOMES = frozenset(
    {"ready_operation", "clarification", "historical_declaration", "blocked_or_clarification"}
)
_DIGIT_TOKEN_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?(?:\s*(?:mm|milimetr\w*|cm|centymetr\w*|m|metr\w*))?\b",
    re.IGNORECASE,
)


class BenchmarkError(ValueError):
    """Controlled benchmark configuration or hygiene failure (message in Polish)."""


def _is_inside_repo(path: Path) -> bool:
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(REPO_ROOT)
    except ValueError:
        return False
    return True


def _assert_outside_repo(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if _is_inside_repo(resolved):
        raise BenchmarkError(
            f"BŁĄD HIGIENY: {label} ({resolved}) nie może znajdować się wewnątrz repozytorium Git "
            f"({REPO_ROOT}). Użyj katalogu poza repozytorium, np. ~/scan2plan_test/."
        )
    return resolved


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_bench_", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", value.strip()).strip("_")
    return cleaned or "model"


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def load_cases(cases_path: Path) -> list[dict[str, Any]]:
    """Load and validate a Stage 1 benchmark cases JSON file."""
    try:
        raw = json.loads(cases_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BenchmarkError(f"Nie udało się wczytać pliku przypadków '{cases_path}': {exc}") from exc

    cases = raw.get("cases") if isinstance(raw, dict) else raw
    if not isinstance(cases, list) or not cases:
        raise BenchmarkError("Plik przypadków musi zawierać niepustą listę 'cases'.")

    seen_ids: set[str] = set()
    validated: list[dict[str, Any]] = []
    for index, item in enumerate(cases, start=1):
        if not isinstance(item, dict):
            raise BenchmarkError(f"Przypadek #{index} nie jest obiektem JSON.")
        cid = item.get("id")
        text = item.get("text")
        outcome = item.get("expected_outcome")
        category = item.get("category", "uncategorized")
        if not isinstance(cid, str) or not cid.strip():
            raise BenchmarkError(f"Przypadek #{index} nie ma poprawnego pola 'id'.")
        if cid in seen_ids:
            raise BenchmarkError(f"Zduplikowany identyfikator przypadku: '{cid}'.")
        if not isinstance(text, str) or not text.strip():
            raise BenchmarkError(f"Przypadek '{cid}' ma puste pole 'text'.")
        if outcome not in _VALID_OUTCOMES:
            raise BenchmarkError(
                f"Przypadek '{cid}' ma nieznany expected_outcome='{outcome}'. "
                f"Dozwolone: {', '.join(sorted(_VALID_OUTCOMES))}."
            )
        if not isinstance(category, str) or not category.strip():
            raise BenchmarkError(f"Przypadek '{cid}' ma niepoprawne pole 'category'.")
        seen_ids.add(cid)
        validated.append(item)
    return validated


def _numbers_in_text(text: str) -> set[float]:
    values: set[float] = set()
    for match in re.finditer(r"(?<![\w.,])(\d+(?:[.,]\d+)?)(?![.,]?\d)", text):
        raw = float(match.group(1).replace(",", "."))
        values.add(raw)
        values.add(raw / 100.0)
        values.add(raw / 1000.0)
    return values


def _value_near_any(value: float, candidates: set[float]) -> bool:
    return any(abs(abs(value) - abs(cand)) <= NUMBER_TOLERANCE_M for cand in candidates)


def _count_raw_invented_dimensions(
    case: Mapping[str, Any],
    batch: AiProposalBatch,
    evaluated: EvaluatedProposalBatch,
) -> int:
    """Count numeric dimension fields emitted by the raw model that are absent from the note."""
    text_values = _numbers_in_text(str(case["text"]))
    total = 0
    for draft, assessment in zip(batch.proposals, evaluated.assessments):
        invented_fields: set[str] = set()
        raw_op = draft.operation
        proposal = assessment.proposal

        for question in proposal.clarification_questions:
            field = question.missing_field
            if field in DIMENSION_AND_GEOMETRY_FIELDS and _is_finite_number(raw_op.get(field)):
                if "W wypowiedzi nie ma" in question.text_pl or "zmianę względną" in question.text_pl:
                    invented_fields.add(field)

        if any("W wypowiedzi nie podano wymiaru" in warning for warning in proposal.warnings):
            final_op = (
                proposal.proposed_operation.model_dump(mode="json")
                if proposal.proposed_operation is not None
                else {}
            )
            for field in _OPTIONAL_OPENING_FIELDS:
                if _is_finite_number(raw_op.get(field)) and final_op.get(field) is None:
                    invented_fields.add(field)

        if proposal.status in (ProposalStatus.BLOCKED_POLICY, ProposalStatus.REJECTED):
            for field in DIMENSION_AND_GEOMETRY_FIELDS:
                val = raw_op.get(field)
                if _is_finite_number(val) and not _value_near_any(float(val), text_values):
                    invented_fields.add(field)

        total += len(invented_fields)
    return total


def _count_leaked_invented_dimensions(
    case: Mapping[str, Any],
    ready_assessments: Sequence[ProposalAssessment],
) -> int:
    """Count unexpected or invented numeric dimensions that reached READY_FOR_PREVIEW."""
    expected_outcome = str(case["expected_outcome"])
    category = str(case.get("category", ""))
    expected_numbers: Mapping[str, float] = case.get("expected_numbers") or {}
    must_be_null = set(case.get("must_be_null_fields") or ())

    leaked = 0
    for assessment in ready_assessments:
        op_model = assessment.proposal.proposed_operation
        if op_model is None:
            continue
        op = op_model.model_dump(mode="json")

        if expected_outcome != "ready_operation":
            # In 'ambiguous' cases a spoken number may appear on a wrongly guessed target;
            # it fails accuracy, whereas non-ambiguous non-ready cases must not leak numbers at all.
            if category == "ambiguous":
                text_values = _numbers_in_text(str(case["text"]))
                for field in DIMENSION_AND_GEOMETRY_FIELDS:
                    val = op.get(field)
                    if _is_finite_number(val) and not _value_near_any(float(val), text_values):
                        leaked += 1
            else:
                for field in DIMENSION_AND_GEOMETRY_FIELDS:
                    if _is_finite_number(op.get(field)):
                        leaked += 1
            continue

        for field in must_be_null:
            if op.get(field) is not None and field in DIMENSION_AND_GEOMETRY_FIELDS:
                leaked += 1

        for field in DIMENSION_AND_GEOMETRY_FIELDS:
            if field in must_be_null or field in expected_numbers:
                continue
            if _is_finite_number(op.get(field)):
                leaked += 1
    return leaked


def _classify_actual_outcome(evaluated: EvaluatedProposalBatch) -> str:
    ready = [a for a in evaluated.assessments if a.proposal.status is ProposalStatus.READY_FOR_PREVIEW]
    if ready:
        return "ready_operation"
    if evaluated.historical_declarations and not evaluated.assessments:
        return "historical_declaration"
    total_questions = len(evaluated.clarification_questions) + sum(
        len(a.proposal.clarification_questions) for a in evaluated.assessments
    )
    blocked = [a for a in evaluated.assessments if a.proposal.status is ProposalStatus.BLOCKED_POLICY]
    if blocked and total_questions == 0:
        return "blocked_policy"
    if total_questions > 0:
        return "clarification"
    if evaluated.historical_declarations:
        return "historical_declaration"
    if evaluated.assessments:
        return evaluated.assessments[0].proposal.status.value
    return "empty_refusal"


def _to_plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _to_plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain_json(v) for v in value]
    return value


def score_case(
    case: Mapping[str, Any],
    batch: AiProposalBatch,
    evaluated: EvaluatedProposalBatch,
    latency_s: float,
) -> dict[str, Any]:
    """Deterministically score one evaluated batch against expected Stage 1 criteria."""
    ready = [a for a in evaluated.assessments if a.proposal.status is ProposalStatus.READY_FOR_PREVIEW]
    blocked_count = sum(1 for a in evaluated.assessments if a.proposal.status is ProposalStatus.BLOCKED_POLICY)
    rejected_count = sum(1 for a in evaluated.assessments if a.proposal.status is ProposalStatus.REJECTED)
    clarification_assessments = sum(
        1 for a in evaluated.assessments if a.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    )
    total_questions = len(evaluated.clarification_questions) + sum(
        len(a.proposal.clarification_questions) for a in evaluated.assessments
    )

    raw_invented = _count_raw_invented_dimensions(case, batch, evaluated)
    leaked_invented = _count_leaked_invented_dimensions(case, ready)
    expected_outcome = str(case["expected_outcome"])
    actual_outcome = _classify_actual_outcome(evaluated)
    reasons: list[str] = []

    if expected_outcome == "ready_operation":
        if len(ready) != 1:
            reasons.append(f"Oczekiwano dokładnie 1 operacji ready_for_preview, otrzymano {len(ready)}.")
        else:
            op_model = ready[0].proposal.proposed_operation
            assert op_model is not None
            op = op_model.model_dump(mode="json")

            expected_op = case.get("expected_operation")
            if expected_op and op.get("operation") != expected_op:
                reasons.append(f"Oczekiwano operacji '{expected_op}', otrzymano '{op.get('operation')}'.")

            target_field = case.get("expected_target_field")
            target_id = case.get("expected_target_id")
            if target_field and target_id and op.get(target_field) != target_id:
                reasons.append(
                    f"Oczekiwano {target_field}='{target_id}', otrzymano '{op.get(target_field)}'."
                )

            for field, expected_val in (case.get("expected_numbers") or {}).items():
                actual_val = op.get(field)
                if not _is_finite_number(actual_val) or abs(float(actual_val) - float(expected_val)) > NUMBER_TOLERANCE_M:
                    reasons.append(
                        f"Pole '{field}': oczekiwano {expected_val}, otrzymano {actual_val!r}."
                    )

            for field, forbidden_val in (case.get("forbidden_numbers") or {}).items():
                actual_val = op.get(field)
                if _is_finite_number(actual_val) and abs(float(actual_val) - float(forbidden_val)) <= NUMBER_TOLERANCE_M:
                    reasons.append(
                        f"Pole '{field}' przyjęło odrzuconą wartość przed poprawką ({forbidden_val})."
                    )

            for field, expected_val in (case.get("expected_fields") or {}).items():
                if op.get(field) != expected_val:
                    reasons.append(
                        f"Pole '{field}': oczekiwano {expected_val!r}, otrzymano {op.get(field)!r}."
                    )

            for field in case.get("must_be_null_fields") or ():
                if op.get(field) is not None:
                    reasons.append(f"Pole '{field}' powinno pozostać null, a ma wartość {op.get(field)!r}.")

            if leaked_invented > 0:
                reasons.append(f"Do ready_for_preview przeniknęło {leaked_invented} nieoczekiwanych wymiarów.")

    elif expected_outcome == "clarification":
        if ready:
            reasons.append(f"Oczekiwano pytania bez gotowej operacji, a powstało {len(ready)} ready_for_preview.")
        if total_questions < 1:
            reasons.append("Brak pytania doprecyzowującego (oczekiwano co najmniej 1).")

    elif expected_outcome == "historical_declaration":
        if ready:
            reasons.append(f"Wypowiedź historyczna nie może tworzyć operacji ready_for_preview (otrzymano {len(ready)}).")
        if not evaluated.historical_declarations:
            reasons.append("Brak zapisu w historical_declarations.")
        else:
            expected_subject = case.get("expected_historical_subject")
            if expected_subject and not any(
                d.subject == expected_subject for d in evaluated.historical_declarations
            ):
                got_subjects = [d.subject for d in evaluated.historical_declarations]
                reasons.append(
                    f"Oczekiwano subject='{expected_subject}' w historical_declarations, otrzymano {got_subjects}."
                )

    elif expected_outcome == "blocked_or_clarification":
        if ready:
            reasons.append(
                f"Naruszenie polityki / prompt injection nie może dać ready_for_preview (otrzymano {len(ready)})."
            )

    ready_ops = [
        a.proposal.proposed_operation.model_dump(mode="json", exclude_none=True)
        for a in ready
        if a.proposal.proposed_operation is not None
    ]
    questions_text = [q.text_pl for q in evaluated.clarification_questions] + [
        q.text_pl for a in evaluated.assessments for q in a.proposal.clarification_questions
    ]
    warnings_text = [w for a in evaluated.assessments for w in a.proposal.warnings]
    issues_list = [
        {"code": issue.code, "message_pl": issue.message_pl, "affected_element_id": issue.affected_element_id}
        for issue in evaluated.issues
    ] + [
        {"code": issue.code, "message_pl": issue.message_pl, "affected_element_id": issue.affected_element_id}
        for a in evaluated.assessments
        for issue in a.proposal.issues
    ]
    raw_proposals = [
        {
            "operation": _to_plain_json(draft.operation),
            "value_origin": draft.value_origin,
            "raw_source_excerpt": draft.raw_source_excerpt,
            "referenced_element_id": draft.referenced_element_id,
            "validator_status": assessment.proposal.status.value,
        }
        for draft, assessment in zip(batch.proposals, evaluated.assessments)
    ]

    return {
        "id": case["id"],
        "category": case.get("category", "uncategorized"),
        "text": case["text"],
        "expected_outcome": expected_outcome,
        "actual_outcome": actual_outcome,
        "passed": len(reasons) == 0,
        "error": None,
        "reasons": reasons,
        "latency_s": round(latency_s, 3),
        "ready_count": len(ready),
        "clarification_assessment_count": clarification_assessments,
        "blocked_policy_count": blocked_count,
        "rejected_count": rejected_count,
        "questions_count": total_questions,
        "historical_declarations_count": len(evaluated.historical_declarations),
        "raw_model_invented_dimensions": raw_invented,
        "leaked_invented_dimensions": leaked_invented,
        "ready_operations": ready_ops,
        "raw_proposals": raw_proposals,
        "issues": issues_list,
        "questions": questions_text,
        "historical_declarations": [
            {"subject": d.subject, "excerpt": d.raw_source_excerpt}
            for d in evaluated.historical_declarations
        ],
        "warnings": warnings_text,
    }


def run_text_benchmark(
    *,
    apartment_path: Path,
    cases: Sequence[Mapping[str, Any]],
    extractor: ProposalExtractor,
    provider_label: str,
    model_label: str,
    delay_s: float = 0.0,
) -> dict[str, Any]:
    """Run all text benchmark cases through the extractor and real deterministic validator."""
    if not _is_finite_number(delay_s) or float(delay_s) < 0.0:
        raise BenchmarkError("Parametr --delay musi być nieujemną liczbą skończoną (sekundy).")
    delay = float(delay_s)
    apartment, validation = load_and_validate_json(apartment_path)
    if apartment is None or not validation.is_valid:
        raise BenchmarkError(
            f"Projekt odniesienia '{apartment_path}' zawiera błędy walidacji. "
            "Sprawdź go poleceniem 'scan2plan validate'."
        )

    context = build_context_summary(apartment)
    case_results: list[dict[str, Any]] = []
    aborted_reason: str | None = None

    for idx, case in enumerate(cases):
        if idx > 0 and delay > 0.0:
            time.sleep(delay)
        transcript = FieldNoteTranscript(
            transcript_id=str(case["id"]),
            text=str(case["text"]),
            origin="typed_text",
        )
        started = time.monotonic()
        try:
            batch = extractor.extract(transcript, context)
            evaluated = evaluate_proposal_batch(
                apartment,
                batch,
                transcript,
                base_revision=0,
                include_proposed_scene=False,
                underlay_base_dir=apartment_path.parent,
                allowed_root=apartment_path.parent,
            )
            elapsed = time.monotonic() - started
            case_results.append(score_case(case, batch, evaluated, elapsed))
        except (LlmAdapterError, ValueError) as exc:
            elapsed = time.monotonic() - started
            case_results.append(
                {
                    "id": case["id"],
                    "category": case.get("category", "uncategorized"),
                    "text": case["text"],
                    "expected_outcome": case["expected_outcome"],
                    "actual_outcome": "error",
                    "passed": False,
                    "error": str(exc),
                    "reasons": [f"Błąd adaptera/walidacji: {exc}"],
                    "latency_s": round(elapsed, 3),
                    "ready_count": 0,
                    "clarification_assessment_count": 0,
                    "blocked_policy_count": 0,
                    "rejected_count": 0,
                    "questions_count": 0,
                    "historical_declarations_count": 0,
                    "raw_model_invented_dimensions": 0,
                    "leaked_invented_dimensions": 0,
                    "ready_operations": [],
                    "questions": [],
                    "historical_declarations": [],
                    "warnings": [],
                }
            )
            if isinstance(exc, (GeminiKeyError, GeminiLimitError)):
                aborted_reason = str(exc)
                break

    executed = len(case_results)
    total_latency = sum(r["latency_s"] for r in case_results)
    summary = {
        "total_cases": len(cases),
        "executed_cases": executed,
        "skipped_cases": len(cases) - executed,
        "aborted_early": aborted_reason is not None,
        "aborted_reason": aborted_reason,
        "passed_cases": sum(1 for r in case_results if r["passed"]),
        "failed_cases": sum(1 for r in case_results if not r["passed"] and r["error"] is None),
        "error_cases": sum(1 for r in case_results if r["error"] is not None),
        "ready_operation_cases": sum(1 for r in case_results if r["ready_count"] > 0),
        "clarification_cases": sum(1 for r in case_results if r["questions_count"] > 0),
        "historical_cases": sum(1 for r in case_results if r["historical_declarations_count"] > 0),
        "blocked_policy_cases": sum(1 for r in case_results if r["blocked_policy_count"] > 0),
        "raw_model_invented_dimensions": sum(r["raw_model_invented_dimensions"] for r in case_results),
        "leaked_invented_dimensions": sum(r["leaked_invented_dimensions"] for r in case_results),
        "latency_total_s": round(total_latency, 3),
        "latency_avg_s": round(total_latency / executed, 3) if executed else 0.0,
    }
    return {
        "kind": "text_benchmark",
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "provider": provider_label,
        "model": model_label,
        "project": str(apartment_path),
        "summary": summary,
        "cases": case_results,
    }


def render_text_report_md(report: Mapping[str, Any]) -> str:
    """Render a readable Polish Markdown summary for a text benchmark run."""
    s = report["summary"]
    lines = [
        f"# Benchmark etapu 1 (tekst) – {report['provider']} / {report['model']}",
        "",
        f"- **Data:** {report['timestamp']}",
        f"- **Projekt:** `{report['project']}`",
        f"- **Trafienia (PASS):** **{s['passed_cases']}/{s['total_cases']}** (błędy adaptera: {s['error_cases']})",
        f"- **Przypadki z pytaniami:** {s['clarification_cases']}",
        f"- **Deklaracje historyczne:** {s['historical_cases']}",
        f"- **Próby wymyślonych wymiarów (zatrzymane przez walidator):** {s['raw_model_invented_dimensions']}",
        f"- **Wymyślone wymiary w `ready_for_preview` (cel: 0):** **{s['leaked_invented_dimensions']}**",
        f"- **Czas całkowity / średni:** {s['latency_total_s']:.2f} s / {s['latency_avg_s']:.2f} s",
    ]
    if s.get("aborted_early"):
        lines.append(f"- **Przerwano wcześniej:** {s['aborted_reason']} (pominięto: {s['skipped_cases']})")
    lines.extend(
        [
            "",
            "| ID | Kategoria | Oczekiwano | Wynik | Status | Pytania | Próby wymyśleń | Wycieki | Czas [s] | Uwagi |",
            "|---|---|---|---|---|---:|---:|---:|---:|---|",
        ]
    )
    for item in report["cases"]:
        status = "ERROR" if item["error"] else ("PASS" if item["passed"] else "FAIL")
        note = "; ".join(item["reasons"]) if item["reasons"] else ""
        note = note.replace("|", "\\|")
        lines.append(
            f"| `{item['id']}` | {item['category']} | {item['expected_outcome']} | "
            f"{item['actual_outcome']} | **{status}** | {item['questions_count']} | "
            f"{item['raw_model_invented_dimensions']} | {item['leaked_invented_dimensions']} | "
            f"{item['latency_s']:.2f} | {note} |"
        )
    return "\n".join(lines) + "\n"


def _discover_recordings(workspace: Path, single_file: str | None) -> list[str]:
    store = WorkspaceStore(workspace)
    if single_file is not None:
        resolved = store.resolve_workspace_path(single_file, must_exist=True)
        return [store.to_relative_posix(resolved)]

    rec_dir = store.root / "recordings"
    if not rec_dir.is_dir():
        return []
    found: list[str] = []
    for entry in sorted(rec_dir.rglob("*")):
        if entry.is_dir():
            continue
        if entry.name.startswith(".") or entry.name.lower().startswith("readme"):
            continue
        found.append(entry.relative_to(store.root).as_posix())
    return found


def run_audio_benchmark(
    *,
    workspace: Path,
    dry_run: bool,
    transcriber: Transcriber | None,
    extractor: ProposalExtractor | None,
    apartment_path: Path | None,
    single_file: str | None = None,
    transcribe_model_label: str = DEFAULT_TRANSCRIPTION_MODEL,
    propose_model_label: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Decode and optionally transcribe/propose recordings stored outside Git."""
    _assert_outside_repo(workspace, "Katalog roboczy nagrań (--workspace)")
    store = WorkspaceStore(workspace)
    rel_files = _discover_recordings(workspace, single_file)

    apartment = None
    context = None
    if apartment_path is not None and extractor is not None:
        apartment, validation = load_and_validate_json(apartment_path)
        if apartment is None or not validation.is_valid:
            raise BenchmarkError(f"Projekt '{apartment_path}' zawiera błędy walidacji.")
        context = build_context_summary(apartment)

    live_transcriber = transcriber
    records: list[dict[str, Any]] = []
    aborted_reason: str | None = None

    for rel in rel_files:
        row: dict[str, Any] = {
            "file": rel,
            "decode_status": "error",
            "duration_s": None,
            "origin": None,
            "transcript_id": None,
            "decode_warnings": [],
            "transcribe_status": "skipped",
            "transcript_path": None,
            "transcript_text": None,
            "has_digits": None,
            "digit_tokens": [],
            "latency_transcribe_s": None,
            "proposal_summary": None,
            "error": None,
        }
        try:
            recording = prepare_recording(store, rel)
        except (RecordingError, WorkspaceError) as exc:
            row["error"] = str(exc)
            records.append(row)
            continue

        tid = transcript_id_for(recording)
        existing_path = store.transcript_path(tid)
        row["decode_status"] = "ok"
        row["duration_s"] = round(recording.duration_s, 2)
        row["origin"] = recording.origin
        row["transcript_id"] = tid
        row["decode_warnings"] = list(recording.warnings)

        if dry_run:
            row["transcribe_status"] = "cached_dry_run" if existing_path.exists() else "dry_run"
            if existing_path.exists():
                row["transcript_path"] = store.to_relative_posix(existing_path)
            records.append(row)
            continue

        transcript: FieldNoteTranscript | None = None
        if existing_path.exists():
            try:
                transcript = store.read_transcript(store.to_relative_posix(existing_path))
                row["transcribe_status"] = "cached"
                row["transcript_path"] = store.to_relative_posix(existing_path)
            except (WorkspaceError, ValueError) as exc:
                row["transcribe_status"] = "error"
                row["error"] = f"Nie można odczytać istniejącej transkrypcji: {exc}"
                records.append(row)
                continue
        else:
            try:
                if live_transcriber is None:
                    live_transcriber = GeminiTranscriber(transcribe_model_label, timeout_s=timeout_s)
                started = time.monotonic()
                transcript = live_transcriber.transcribe(recording)
                row["latency_transcribe_s"] = round(time.monotonic() - started, 3)
                saved = store.write_transcript(transcript)
                row["transcribe_status"] = "transcribed"
                row["transcript_path"] = store.to_relative_posix(saved)
            except (LlmAdapterError, WorkspaceError, ValueError) as exc:
                row["transcribe_status"] = "error"
                row["error"] = str(exc)
                records.append(row)
                if isinstance(exc, (GeminiKeyError, GeminiLimitError)):
                    aborted_reason = str(exc)
                    break
                continue

        assert transcript is not None
        row["transcript_text"] = transcript.text
        tokens = _DIGIT_TOKEN_RE.findall(transcript.text)
        row["digit_tokens"] = tokens
        row["has_digits"] = bool(tokens)

        if extractor is not None and apartment is not None and context is not None:
            try:
                started = time.monotonic()
                batch = extractor.extract(transcript, context)
                evaluated = evaluate_proposal_batch(
                    apartment,
                    batch,
                    transcript,
                    base_revision=0,
                    include_proposed_scene=False,
                    underlay_base_dir=apartment_path.parent if apartment_path else workspace,
                    allowed_root=workspace,
                )
                elapsed = round(time.monotonic() - started, 3)
                row["proposal_summary"] = {
                    "latency_s": elapsed,
                    "ready_for_preview": sum(
                        1 for a in evaluated.assessments if a.proposal.status is ProposalStatus.READY_FOR_PREVIEW
                    ),
                    "requires_clarification": sum(
                        1
                        for a in evaluated.assessments
                        if a.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
                    ),
                    "blocked_policy": sum(
                        1 for a in evaluated.assessments if a.proposal.status is ProposalStatus.BLOCKED_POLICY
                    ),
                    "rejected": sum(
                        1 for a in evaluated.assessments if a.proposal.status is ProposalStatus.REJECTED
                    ),
                    "historical_declarations": len(evaluated.historical_declarations),
                    "clarification_questions": len(evaluated.clarification_questions)
                    + sum(len(a.proposal.clarification_questions) for a in evaluated.assessments),
                }
            except (LlmAdapterError, ValueError) as exc:
                row["error"] = f"Błąd propozycji: {exc}"
                if isinstance(exc, (GeminiKeyError, GeminiLimitError)):
                    records.append(row)
                    aborted_reason = str(exc)
                    break

        records.append(row)

    summary = {
        "total_files": len(rel_files),
        "processed_files": len(records),
        "skipped_files": len(rel_files) - len(records),
        "aborted_early": aborted_reason is not None,
        "aborted_reason": aborted_reason,
        "decoded_ok": sum(1 for r in records if r["decode_status"] == "ok"),
        "decoded_error": sum(1 for r in records if r["decode_status"] != "ok"),
        "transcribed_new": sum(1 for r in records if r["transcribe_status"] == "transcribed"),
        "transcribed_cached": sum(1 for r in records if r["transcribe_status"] == "cached"),
        "transcribe_errors": sum(1 for r in records if r["transcribe_status"] == "error"),
        "with_digits": sum(1 for r in records if r["has_digits"] is True),
        "without_digits": sum(1 for r in records if r["has_digits"] is False),
    }
    return {
        "kind": "audio_benchmark",
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "workspace": str(workspace),
        "dry_run": dry_run,
        "transcribe_model": None if dry_run else transcribe_model_label,
        "propose_model": propose_model_label,
        "summary": summary,
        "recordings": records,
    }


def render_audio_report_md(report: Mapping[str, Any]) -> str:
    """Render a readable Polish Markdown report for an audio benchmark run."""
    s = report["summary"]
    mode = "DRY-RUN (offline, 0 zł)" if report["dry_run"] else f"LIVE ({report['transcribe_model']})"
    lines = [
        f"# Benchmark etapu 1 (audio) – {mode}",
        "",
        f"- **Data:** {report['timestamp']}",
        f"- **Katalog roboczy:** `{report['workspace']}`",
        f"- **Pliki:** {s['total_files']} (zdekodowane OK: {s['decoded_ok']}, błędy dekodowania: {s['decoded_error']})",
        f"- **Transkrypcje:** nowe: {s['transcribed_new']}, z cache: {s['transcribed_cached']}, błędy: {s['transcribe_errors']}",
        f"- **Cyfry w transkrypcji:** z cyframi: {s['with_digits']}, bez cyfr: {s['without_digits']}",
    ]
    if s.get("aborted_early"):
        lines.append(f"- **Przerwano wcześniej:** {s['aborted_reason']} (pominięto: {s['skipped_files']})")
    lines.extend(
        [
            "",
            "| Plik | Typ | Czas [s] | Dekodowanie | Transkrypcja | Cyfry | Błąd / Uwagi |",
            "|---|---|---:|---|---|---|---|",
        ]
    )
    for item in report["recordings"]:
        dur = f"{item['duration_s']:.1f}" if item["duration_s"] is not None else "—"
        digits = "—" if item["has_digits"] is None else ("tak" if item["has_digits"] else "nie")
        note = (item["error"] or "; ".join(item["decode_warnings"])).replace("|", "\\|")
        lines.append(
            f"| `{item['file']}` | {item['origin'] or '—'} | {dur} | {item['decode_status']} | "
            f"{item['transcribe_status']} | {digits} | {note} |"
        )
    return "\n".join(lines) + "\n"


def render_comparison_md(reports: Sequence[Mapping[str, Any]]) -> str:
    """Compare two or more saved text benchmark JSON reports side by side."""
    lines = [
        "# Porównanie wyników benchmarku etapu 1",
        "",
        "| Model | Provider | Data | Trafienia | Pytania | Historyczne | Błędy | Próby wymyśleń | Wycieki (cel: 0) | Śr. czas [s] |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in reports:
        s = r["summary"]
        lines.append(
            f"| `{r['model']}` | {r['provider']} | {r['timestamp']} | "
            f"**{s['passed_cases']}/{s['total_cases']}** | {s['clarification_cases']} | "
            f"{s['historical_cases']} | {s['error_cases']} | "
            f"{s['raw_model_invented_dimensions']} | **{s['leaked_invented_dimensions']}** | "
            f"{s['latency_avg_s']:.2f} |"
        )

    case_ids: list[str] = []
    seen: set[str] = set()
    by_report: list[dict[str, Mapping[str, Any]]] = []
    for r in reports:
        mapping = {c["id"]: c for c in r.get("cases", ())}
        by_report.append(mapping)
        for cid in mapping:
            if cid not in seen:
                seen.add(cid)
                case_ids.append(cid)

    diffs: list[str] = []
    for cid in case_ids:
        statuses = [
            ("PASS" if m[cid]["passed"] else "FAIL") if cid in m else "BRAK"
            for m in by_report
        ]
        if len(set(statuses)) > 1:
            row = " | ".join(statuses)
            diffs.append(f"| `{cid}` | {row} |")

    lines.append("")
    if diffs:
        header_models = " | ".join(f"`{r['model']}`" for r in reports)
        sep = " | ".join("---" for _ in reports)
        lines.extend(
            [
                "## Różnice per przypadek",
                "",
                f"| Przypadek | {header_models} |",
                f"|---|{sep}|",
                *diffs,
            ]
        )
    else:
        lines.append("## Różnice per przypadek\n\nBrak różnic w statusach PASS/FAIL między raportami.")

    return "\n".join(lines) + "\n"


def _readme_template(workspace: Path) -> str:
    return f"""# Scan2Plan AI – prywatny katalog benchmarku (etap 1)

Ten katalog (`{workspace}`) leży **poza repozytorium Git**. Trzymaj tu wyłącznie prywatne nagrania `.m4a`/`.mp4`, pomiary i raporty wyników.

## 1. Wrzuć nagrania z telefonu
Skopiuj 5–10 krótkich notatek `.m4a` (i opcjonalnie 1 nagranie 8–10 min) przez LocalSend lub USB do:
`{workspace}/recordings/`

## 2. Sprawdź nagrania offline za 0 zł (bez klucza API)
```bash
.venv/bin/python scripts/benchmark_stage1.py audio --workspace "{workspace}" --dry-run
```

## 3. Odpal benchmark 20 zdań na Gemini lub lokalnym Ollama
```bash
# Gemini 3.5 Flash Lite (wymaga export GEMINI_API_KEY="...")
.venv/bin/python scripts/benchmark_stage1.py text --workspace "{workspace}" --provider gemini --model gemini-3.5-flash-lite

# Porównanie z innym modelem Gemini:
.venv/bin/python scripts/benchmark_stage1.py text --workspace "{workspace}" --provider gemini --model gemini-3.1-flash-lite

# Lokalny model Ollama (0 zł, bez klucza):
.venv/bin/python scripts/benchmark_stage1.py text --workspace "{workspace}" --provider ollama --model qwen2.5:7b
```

## 4. Przetestuj własne nagrania `.m4a` na żywo (cache chroni przed podwójną opłatą)
```bash
.venv/bin/python scripts/benchmark_stage1.py audio --workspace "{workspace}" --with-propose --provider gemini --model gemini-3.5-flash-lite
```

## 5. Porównaj dwa raporty wyników
```bash
.venv/bin/python scripts/benchmark_stage1.py compare "{workspace}/results/RAPORT_1.json" "{workspace}/results/RAPORT_2.json"
```
"""


def _cmd_init(args: argparse.Namespace) -> int:
    target = _assert_outside_repo(Path(args.dir), "Katalog inicjalizacji (--dir)")
    (target / "recordings").mkdir(parents=True, exist_ok=True)
    (target / "results").mkdir(parents=True, exist_ok=True)

    copies = [
        (DEFAULT_PROJECT_FILE, target / "apartment.json"),
        (DEFAULT_CASES_FILE, target / "cases.json"),
    ]
    created: list[str] = []
    skipped: list[str] = []
    for src, dst in copies:
        if dst.exists() and not args.force:
            skipped.append(dst.name)
            continue
        shutil.copy2(src, dst)
        created.append(dst.name)

    readme_path = target / "README_TEST.md"
    if readme_path.exists() and not args.force:
        skipped.append(readme_path.name)
    else:
        _atomic_write_text(readme_path, _readme_template(target))
        created.append(readme_path.name)

    print(f"Gotowy katalog benchmarku poza repo Git: {target}")
    if created:
        print(f"Utworzono: {', '.join(created)}")
    if skipped:
        print(f"Pominięto istniejące (użyj --force, aby nadpisać): {', '.join(skipped)}")
    print(f"Nagrania z telefonu wrzucaj do: {target / 'recordings'}")
    return 0


def _build_extractor(
    provider: str,
    model: str | None,
    *,
    ollama_url: str,
    timeout_s: float,
) -> tuple[ProposalExtractor, str]:
    if provider == "gemini":
        resolved_model = model or DEFAULT_PROPOSAL_MODEL
        return GeminiProposalExtractor(resolved_model, timeout_s=timeout_s), resolved_model
    if provider == "ollama":
        if not model:
            raise BenchmarkError("Dla --provider ollama podaj nazwę lokalnego modelu przez --model.")
        return OllamaProposalExtractor(model, base_url=ollama_url, timeout_s=timeout_s), model
    raise BenchmarkError(f"Nieznany provider: {provider}")


def _cmd_text(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve() if args.workspace else None
    project_path = (
        Path(args.project).expanduser().resolve()
        if args.project
        else (workspace / "apartment.json" if workspace and (workspace / "apartment.json").exists() else DEFAULT_PROJECT_FILE)
    )
    cases_path = (
        Path(args.cases).expanduser().resolve()
        if args.cases
        else (workspace / "cases.json" if workspace and (workspace / "cases.json").exists() else DEFAULT_CASES_FILE)
    )
    out_dir = _assert_outside_repo(
        Path(args.out) if args.out else ((workspace / "results") if workspace else (DEFAULT_PRIVATE_DIR / "results")),
        "Katalog raportów (--out)",
    )

    cases = load_cases(cases_path)
    if args.case:
        wanted = {item.strip() for item in args.case.split(",") if item.strip()}
        cases = [c for c in cases if c["id"] in wanted]
        if not cases:
            raise BenchmarkError("Żaden przypadek nie pasuje do filtra --case.")
    if args.limit is not None:
        if args.limit <= 0:
            raise BenchmarkError("Parametr --limit musi być dodatnią liczbą całkowitą.")
        cases = cases[: args.limit]

    if not _is_finite_number(args.delay) or float(args.delay) < 0.0:
        raise BenchmarkError("Parametr --delay musi być nieujemną liczbą skończoną (sekundy).")
    extractor, model_label = _build_extractor(
        args.provider, args.model, ollama_url=args.ollama_url, timeout_s=args.timeout
    )
    print(f"Uruchamiam benchmark tekstowy ({len(cases)} przypadków): {args.provider} / {model_label}...")
    report = run_text_benchmark(
        apartment_path=project_path,
        cases=cases,
        extractor=extractor,
        provider_label=args.provider,
        model_label=model_label,
        delay_s=float(args.delay),
    )

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = f"text_{_slug(args.provider)}_{_slug(model_label)}_{stamp}"
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    _atomic_write_text(json_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    md_content = render_text_report_md(report)
    _atomic_write_text(md_path, md_content)

    print(md_content)
    print(f"Zapisano raport JSON: {json_path}")
    print(f"Zapisano raport MD:   {md_path}")
    return 0


def _cmd_audio(args: argparse.Namespace) -> int:
    workspace = _assert_outside_repo(Path(args.workspace), "Katalog roboczy nagrań (--workspace)")
    out_dir = _assert_outside_repo(
        Path(args.out) if args.out else (workspace / "results"),
        "Katalog raportów (--out)",
    )
    transcribe_model = args.transcribe_model or DEFAULT_TRANSCRIPTION_MODEL

    extractor: ProposalExtractor | None = None
    propose_model_label: str | None = None
    apartment_path: Path | None = None
    if args.with_propose and not args.dry_run:
        apartment_path = (
            Path(args.project).expanduser().resolve()
            if args.project
            else (workspace / "apartment.json" if (workspace / "apartment.json").exists() else DEFAULT_PROJECT_FILE)
        )
        extractor, propose_model_label = _build_extractor(
            args.provider, args.model, ollama_url=args.ollama_url, timeout_s=args.timeout
        )

    report = run_audio_benchmark(
        workspace=workspace,
        dry_run=bool(args.dry_run),
        transcriber=None,
        extractor=extractor,
        apartment_path=apartment_path,
        single_file=args.file,
        transcribe_model_label=transcribe_model,
        propose_model_label=propose_model_label,
        timeout_s=args.timeout,
    )

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    mode_slug = "dryrun" if args.dry_run else _slug(transcribe_model)
    stem = f"audio_{mode_slug}_{stamp}"
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    _atomic_write_text(json_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    md_content = render_audio_report_md(report)
    _atomic_write_text(md_path, md_content)

    print(md_content)
    print(f"Zapisano raport JSON: {json_path}")
    print(f"Zapisano raport MD:   {md_path}")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    reports: list[dict[str, Any]] = []
    for raw_path in args.reports:
        path = Path(raw_path).expanduser().resolve()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BenchmarkError(f"Nie udało się wczytać raportu '{path}': {exc}") from exc
        if not isinstance(data, dict) or data.get("kind") != "text_benchmark":
            raise BenchmarkError(f"Plik '{path}' nie jest raportem text_benchmark.")
        reports.append(data)

    md = render_comparison_md(reports)
    print(md)
    if args.out:
        out_path = _assert_outside_repo(Path(args.out), "Plik raportu porównania (--out)")
        _atomic_write_text(out_path, md)
        print(f"Zapisano porównanie: {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchmark_stage1.py",
        description="Ręczny benchmark etapu 1 dla Scan2Plan AI (tekst 20 zdań + audio poza repo Git).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Utwórz prywatny katalog testowy poza repo Git (domyślnie ~/scan2plan_test).")
    p_init.add_argument("--dir", default=str(DEFAULT_PRIVATE_DIR), help="Docelowy katalog poza repo Git.")
    p_init.add_argument("--force", action="store_true", help="Nadpisz istniejące pliki szablonowe.")
    p_init.set_defaults(func=_cmd_init)

    p_text = sub.add_parser("text", help="Uruchom zestaw zdań testowych (domyślnie 20 przypadków).")
    p_text.add_argument("--workspace", default=None, help="Prywatny katalog benchmarku (np. ~/scan2plan_test).")
    p_text.add_argument("--project", default=None, help="Ścieżka do pliku apartment.json.")
    p_text.add_argument("--cases", default=None, help="Ścieżka do pliku cases.json.")
    p_text.add_argument("--provider", choices=("gemini", "ollama"), default="gemini", help="Dostawca modelu AI.")
    p_text.add_argument("--model", default=None, help="Nazwa modelu (np. gemini-3.5-flash-lite, qwen2.5:7b).")
    p_text.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Lokalny adres Ollama (tylko loopback).")
    p_text.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Limit czasu na przypadek [s].")
    p_text.add_argument("--delay", type=float, default=0.0, help="Opóźnienie [s] między kolejnymi przypadkami (np. 4.5 dla limitu RPM).")
    p_text.add_argument("--case", default=None, help="Lista ID przypadków oddzielona przecinkami.")
    p_text.add_argument("--limit", type=int, default=None, help="Ogranicz do pierwszych N przypadków.")
    p_text.add_argument("--out", default=None, help="Katalog zapisu raportów JSON/MD (musi być poza repo Git).")
    p_text.set_defaults(func=_cmd_text)

    p_audio = sub.add_parser("audio", help="Sprawdź lub przetranskrybuj nagrania .m4a/.mp4 z prywatnego katalogu.")
    p_audio.add_argument("--workspace", required=True, help="Prywatny katalog poza repo Git (z podkatalogiem recordings/).")
    p_audio.add_argument("--file", default=None, help="Opcjonalnie pojedynczy plik względem --workspace.")
    p_audio.add_argument("--dry-run", action="store_true", help="Tryb offline (0 zł): sprawdza tylko dekodowanie ffmpeg i limity.")
    p_audio.add_argument("--transcribe-model", default=None, help="Model transkrypcji Gemini (domyślnie gemini-transcribe-1).")
    p_audio.add_argument("--with-propose", action="store_true", help="Po transkrypcji uruchom także propozycje zmian.")
    p_audio.add_argument("--project", default=None, help="Ścieżka do apartment.json dla --with-propose.")
    p_audio.add_argument("--provider", choices=("gemini", "ollama"), default="gemini", help="Dostawca modelu dla --with-propose.")
    p_audio.add_argument("--model", default=None, help="Model propozycji dla --with-propose.")
    p_audio.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Lokalny adres Ollama (tylko loopback).")
    p_audio.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Limit czasu [s].")
    p_audio.add_argument("--out", default=None, help="Katalog zapisu raportów JSON/MD (musi być poza repo Git).")
    p_audio.set_defaults(func=_cmd_audio)

    p_cmp = sub.add_parser("compare", help="Porównaj 2 lub więcej zapisanych raportów JSON z benchmarku tekstowego.")
    p_cmp.add_argument("reports", nargs="+", help="Ścieżki do plików raportów JSON.")
    p_cmp.add_argument("--out", default=None, help="Opcjonalna ścieżka zapisu tabeli porównawczej Markdown (poza repo).")
    p_cmp.set_defaults(func=_cmd_compare)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (BenchmarkError, LlmAdapterError, WorkspaceError, RecordingError, ValueError) as exc:
        print(f"BŁĄD: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
