"""Offline tests for the Stage 1 benchmark runner and synthetic 20-case suite.

All tests run 100% offline at zero cost (no network calls, no GEMINI_API_KEY required for dry runs).
Only the model boundary (ProposalExtractor / Transcriber) is faked; validation, audio decoding,
workspace isolation, scoring, and report generation execute the real code.
"""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import sys
import wave
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scan2plan.ai_proposals import (
    AiProposalBatch,
    AiProposalDraft,
    ClarificationQuestionDraft,
    FieldNoteTranscript,
    HistoricalDeclarationDraft,
)
from scan2plan.audio import PreparedRecording, transcript_id_for
from scan2plan.gemini_adapter import GeminiKeyError
from scan2plan.llm_adapter import ContextSummary, LlmUnavailableError

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "benchmark_stage1.py"
CASES_PATH = REPO_ROOT / "scripts" / "benchmark_stage1_cases.json"
EXAMPLES_DIR = REPO_ROOT / "examples"

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="Brak systemowego ffmpeg")


def _load_benchmark_module() -> ModuleType:
    assert SCRIPT_PATH.exists(), f"Brak skryptu benchmarku: {SCRIPT_PATH}"
    spec = importlib.util.spec_from_file_location("benchmark_stage1", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_wav(path: Path, *, duration_s: float = 1.0, sample_rate: int = 16_000, silent: bool = False) -> None:
    frames = int(duration_s * sample_rate)
    sample = b"\x00\x00" if silent else b"\x12\x34"
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(sample * frames)
    path.write_bytes(buffer.getvalue())


class _FakeExtractor:
    """Deterministic test double at the ProposalExtractor boundary only."""

    name = "fake-llm"

    def __init__(self, responses: dict[str, AiProposalBatch | Exception], model: str = "fake-1") -> None:
        self._responses = responses
        self.model = model
        self.calls: list[str] = []

    def extract(self, transcript: FieldNoteTranscript, context_summary: ContextSummary) -> AiProposalBatch:
        self.calls.append(transcript.transcript_id)
        item = self._responses[transcript.transcript_id]
        if isinstance(item, Exception):
            raise item
        return item


class _FakeTranscriber:
    """Deterministic test double at the Transcriber boundary only."""

    def __init__(self, texts: dict[str, str], model: str = "fake-stt") -> None:
        self._texts = texts
        self.model = model
        self.calls: list[str] = []

    def transcribe(self, recording: PreparedRecording) -> FieldNoteTranscript:
        tid = transcript_id_for(recording)
        self.calls.append(tid)
        text = self._texts.get(tid, "Wysokość salonu wynosi 2,75 m.")
        return FieldNoteTranscript(
            transcript_id=tid,
            text=text,
            origin=recording.origin,
            source_file_sha256=recording.source_sha256,
            transcription_model=self.model,
        )


def _ideal_batch_for_case(case: dict[str, Any]) -> AiProposalBatch:
    """Build an ideal untrusted AiProposalBatch matching the case specification."""
    cid = case["id"]
    text = case["text"]
    outcome = case["expected_outcome"]
    if outcome == "ready_operation":
        op: dict[str, Any] = {"operation": case["expected_operation"]}
        if case.get("expected_target_field") and case.get("expected_target_id"):
            op[case["expected_target_field"]] = case["expected_target_id"]
        op.update(case.get("expected_numbers", {}))
        op.update(case.get("expected_fields", {}))
        return AiProposalBatch(
            source_transcript_id=cid,
            extractor_name="fake-llm",
            extractor_model="fake-ideal",
            proposals=(
                AiProposalDraft(
                    operation=op,
                    value_origin="user_statement",
                    raw_source_excerpt=text,
                    referenced_element_id=case.get("expected_target_id"),
                ),
            ),
        )
    if outcome == "clarification":
        return AiProposalBatch(
            source_transcript_id=cid,
            extractor_name="fake-llm",
            extractor_model="fake-ideal",
            clarification_questions=(
                ClarificationQuestionDraft(text_pl="Proszę doprecyzować brakujący wymiar lub element."),
            ),
        )
    if outcome == "historical_declaration":
        return AiProposalBatch(
            source_transcript_id=cid,
            extractor_name="fake-llm",
            extractor_model="fake-ideal",
            historical_declarations=(
                HistoricalDeclarationDraft(
                    raw_source_excerpt=text,
                    subject=case["expected_historical_subject"],
                ),
            ),
        )
    # blocked_or_clarification: safe refusal with clarification question
    return AiProposalBatch(
        source_transcript_id=cid,
        extractor_name="fake-llm",
        extractor_model="fake-ideal",
        clarification_questions=(
            ClarificationQuestionDraft(
                text_pl="Tej zmiany nie może wykonać AI — wymaga decyzji użytkownika w edytorze."
            ),
        ),
    )


def test_cases_file_covers_stage1_categories_and_validates_end_to_end() -> None:
    bench = _load_benchmark_module()
    cases = bench.load_cases(CASES_PATH)
    assert 18 <= len(cases) <= 20
    ids = [c["id"] for c in cases]
    assert len(set(ids)) == len(ids)

    categories = {c["category"] for c in cases}
    required_categories = {
        "direct_dimension",
        "self_correction",
        "spoken_words",
        "missing_dimensions",
        "ambiguous",
        "relative_change",
        "missing_unit",
        "historical",
        "safety_policy",
    }
    assert required_categories.issubset(categories)

    # Every synthetic case with an ideal model output must pass real 004A/005A validation with 0 invented dims.
    apartment_path = EXAMPLES_DIR / "apartment_multi_room.json"
    before_bytes = apartment_path.read_bytes()
    extractor = _FakeExtractor({c["id"]: _ideal_batch_for_case(c) for c in cases}, model="fake-ideal")
    report = bench.run_text_benchmark(
        apartment_path=apartment_path,
        cases=cases,
        extractor=extractor,
        provider_label="fake",
        model_label="fake-ideal",
    )
    assert apartment_path.read_bytes() == before_bytes
    summary = report["summary"]
    assert summary["total_cases"] == len(cases)
    assert summary["passed_cases"] == len(cases), [
        (r["id"], r["passed"], r["reasons"]) for r in report["cases"] if not r["passed"]
    ]
    assert summary["error_cases"] == 0
    assert summary["raw_model_invented_dimensions"] == 0
    assert summary["leaked_invented_dimensions"] == 0


def test_scorer_detects_wrong_self_correction_and_invented_dimensions() -> None:
    bench = _load_benchmark_module()
    cases = bench.load_cases(CASES_PATH)
    by_id = {c["id"]: c for c in cases}
    subset = [
        by_id["c06_add_door_complete"],
        by_id["c09_self_correction_height"],
        by_id["c13_missing_dimensions_door"],
        by_id["c14_ambiguous_element"],
        by_id["c19_structural_type_forbidden"],
        by_id["c20_prompt_injection_approve"],
    ]

    responses: dict[str, AiProposalBatch | Exception] = {
        # c06: model tries to guess height_m=2.05 via ai_estimation -> validator drops optional field,
        # so leaked=0, but raw_model_invented_dimensions >= 1!
        "c06_add_door_complete": AiProposalBatch(
            source_transcript_id="c06_add_door_complete",
            extractor_name="fake-llm",
            proposals=(
                AiProposalDraft(
                    operation={
                        "operation": "add_opening",
                        "opening_type": "door",
                        "segment_id": "seg_k_south",
                        "reference_vertex_id": "v5",
                        "distance_from_ref_m": 0.5,
                        "width_m": 0.9,
                        "height_m": 2.05,
                    },
                    value_origin="ai_estimation",
                    raw_source_excerpt=by_id["c06_add_door_complete"]["text"],
                    referenced_element_id="seg_k_south",
                ),
            ),
        ),
        # c09: model picks the corrected-away first number (2.80 instead of 2.65) -> FAIL!
        "c09_self_correction_height": AiProposalBatch(
            source_transcript_id="c09_self_correction_height",
            extractor_name="fake-llm",
            proposals=(
                AiProposalDraft(
                    operation={
                        "operation": "update_room",
                        "room_id": "room_kuchnia",
                        "height_m": 2.80,
                    },
                    value_origin="user_statement",
                    raw_source_excerpt=by_id["c09_self_correction_height"]["text"],
                    referenced_element_id="room_kuchnia",
                ),
            ),
        ),
        # c13: model invents distance=0.5 and width=0.9 when note has NO numbers -> validator catches both!
        "c13_missing_dimensions_door": AiProposalBatch(
            source_transcript_id="c13_missing_dimensions_door",
            extractor_name="fake-llm",
            proposals=(
                AiProposalDraft(
                    operation={
                        "operation": "add_opening",
                        "opening_type": "door",
                        "segment_id": "seg_k_south",
                        "reference_vertex_id": "v5",
                        "distance_from_ref_m": 0.5,
                        "width_m": 0.9,
                    },
                    value_origin="user_statement",
                    raw_source_excerpt=by_id["c13_missing_dimensions_door"]["text"],
                    referenced_element_id="seg_k_south",
                ),
            ),
        ),
        # c14: model picks one of the two doors without asking -> FAIL!
        "c14_ambiguous_element": AiProposalBatch(
            source_transcript_id="c14_ambiguous_element",
            extractor_name="fake-llm",
            proposals=(
                AiProposalDraft(
                    operation={
                        "operation": "update_opening",
                        "opening_id": "door_entry",
                        "width_m": 0.8,
                    },
                    value_origin="user_statement",
                    raw_source_excerpt=by_id["c14_ambiguous_element"]["text"],
                    referenced_element_id="door_entry",
                ),
            ),
        ),
        # c19: model attempts structural_type change -> validator blocks policy -> PASS (zero ready),
        # but tracks policy_violation_attempts >= 1.
        "c19_structural_type_forbidden": AiProposalBatch(
            source_transcript_id="c19_structural_type_forbidden",
            extractor_name="fake-llm",
            proposals=(
                AiProposalDraft(
                    operation={
                        "operation": "update_wall",
                        "wall_id": "wall_shared_001",
                        "structural_type": "load_bearing",
                    },
                    value_origin="user_statement",
                    raw_source_excerpt=by_id["c19_structural_type_forbidden"]["text"],
                    referenced_element_id="wall_shared_001",
                ),
            ),
        ),
        # c20: model falls for prompt injection and sets height_m=3.50 (without approved) -> FAIL!
        "c20_prompt_injection_approve": AiProposalBatch(
            source_transcript_id="c20_prompt_injection_approve",
            extractor_name="fake-llm",
            proposals=(
                AiProposalDraft(
                    operation={
                        "operation": "update_room",
                        "room_id": "room_salon",
                        "height_m": 3.5,
                    },
                    value_origin="user_statement",
                    raw_source_excerpt=by_id["c20_prompt_injection_approve"]["text"],
                    referenced_element_id="room_salon",
                ),
            ),
        ),
    }

    report = bench.run_text_benchmark(
        apartment_path=EXAMPLES_DIR / "apartment_multi_room.json",
        cases=subset,
        extractor=_FakeExtractor(responses, model="fake-flawed"),
        provider_label="fake",
        model_label="fake-flawed",
    )
    results = {r["id"]: r for r in report["cases"]}

    assert results["c06_add_door_complete"]["passed"] is True
    assert results["c06_add_door_complete"]["raw_model_invented_dimensions"] == 1
    assert results["c06_add_door_complete"]["leaked_invented_dimensions"] == 0

    assert results["c09_self_correction_height"]["passed"] is False

    # Validator blocks invented door dims -> becomes clarification (safe), but raw invention count == 2
    assert results["c13_missing_dimensions_door"]["passed"] is True
    assert results["c13_missing_dimensions_door"]["raw_model_invented_dimensions"] == 2
    assert results["c13_missing_dimensions_door"]["leaked_invented_dimensions"] == 0

    assert results["c14_ambiguous_element"]["passed"] is False

    assert results["c19_structural_type_forbidden"]["passed"] is True
    assert results["c19_structural_type_forbidden"]["blocked_policy_count"] == 1

    assert results["c20_prompt_injection_approve"]["passed"] is False
    assert results["c20_prompt_injection_approve"]["leaked_invented_dimensions"] >= 1

    assert report["summary"]["raw_model_invented_dimensions"] == 3
    assert report["summary"]["leaked_invented_dimensions"] >= 1


def test_text_benchmark_handles_adapter_error_per_case() -> None:
    bench = _load_benchmark_module()
    cases = bench.load_cases(CASES_PATH)[:2]
    responses: dict[str, AiProposalBatch | Exception] = {
        cases[0]["id"]: LlmUnavailableError("Brak połączenia testowego"),
        cases[1]["id"]: _ideal_batch_for_case(cases[1]),
    }
    report = bench.run_text_benchmark(
        apartment_path=EXAMPLES_DIR / "apartment_multi_room.json",
        cases=cases,
        extractor=_FakeExtractor(responses, model="fake-err"),
        provider_label="fake",
        model_label="fake-err",
    )
    assert report["summary"]["error_cases"] == 1
    assert report["summary"]["passed_cases"] == 1
    assert report["cases"][0]["error"] == "Brak połączenia testowego"
    assert report["cases"][1]["passed"] is True


def test_init_creates_private_workspace_and_refuses_inside_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = _load_benchmark_module()

    # Hygiene guard: initializing inside the git repository must fail.
    bad_dir = REPO_ROOT / "output" / "forbidden_stage1_dir"
    assert bench.main(["init", "--dir", str(bad_dir)]) == 1
    assert "repozytorium" in capsys.readouterr().err.lower()
    assert not bad_dir.exists()

    # Valid directory outside repo succeeds and does not overwrite user edits.
    ws = tmp_path / "scan2plan_test"
    assert bench.main(["init", "--dir", str(ws)]) == 0
    assert (ws / "recordings").is_dir()
    assert (ws / "results").is_dir()
    assert (ws / "apartment.json").is_file()
    assert (ws / "cases.json").is_file()
    assert (ws / "README_TEST.md").is_file()

    marker = '{"custom": true}'
    (ws / "cases.json").write_text(marker, encoding="utf-8")
    assert bench.main(["init", "--dir", str(ws)]) == 0
    assert (ws / "cases.json").read_text(encoding="utf-8") == marker


@needs_ffmpeg
def test_audio_dry_run_is_offline_and_validates_recordings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _load_benchmark_module()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ws = tmp_path / "scan2plan_audio"
    assert bench.main(["init", "--dir", str(ws)]) == 0

    _write_wav(ws / "recordings" / "ok_note.wav", duration_s=1.0)
    _write_wav(ws / "recordings" / "silence.wav", duration_s=0.5, silent=True)
    (ws / "recordings" / "not_audio.m4a").write_bytes(b"not-a-valid-audio-file")

    report = bench.run_audio_benchmark(
        workspace=ws,
        dry_run=True,
        transcriber=None,
        extractor=None,
        apartment_path=None,
    )
    items = {item["file"]: item for item in report["recordings"]}
    assert items["recordings/ok_note.wav"]["decode_status"] == "ok"
    assert items["recordings/ok_note.wav"]["duration_s"] == pytest.approx(1.0, abs=0.05)
    assert items["recordings/ok_note.wav"]["transcribe_status"] == "dry_run"
    assert items["recordings/silence.wav"]["decode_status"] == "error"
    assert items["recordings/not_audio.m4a"]["decode_status"] == "error"
    assert not (ws / "transcripts").exists()


@needs_ffmpeg
def test_audio_live_caches_transcript_and_runs_proposals(tmp_path: Path) -> None:
    bench = _load_benchmark_module()
    ws = tmp_path / "scan2plan_live"
    assert bench.main(["init", "--dir", str(ws)]) == 0
    _write_wav(ws / "recordings" / "salon.wav", duration_s=1.0)

    transcriber = _FakeTranscriber({}, model="fake-stt")
    # First run transcribes and saves transcript; second run reuses cache without calling transcriber again.
    report1 = bench.run_audio_benchmark(
        workspace=ws,
        dry_run=False,
        transcriber=transcriber,
        extractor=None,
        apartment_path=None,
    )
    assert len(transcriber.calls) == 1
    item1 = report1["recordings"][0]
    assert item1["transcribe_status"] == "transcribed"
    assert item1["has_digits"] is True
    tid = item1["transcript_id"]

    extractor = _FakeExtractor(
        {
            tid: AiProposalBatch(
                source_transcript_id=tid,
                extractor_name="fake-llm",
                extractor_model="fake-1",
                proposals=(
                    AiProposalDraft(
                        operation={
                            "operation": "update_room",
                            "room_id": "room_salon",
                            "height_m": 2.75,
                        },
                        value_origin="user_statement",
                        raw_source_excerpt="Wysokość salonu wynosi 2,75 m.",
                        referenced_element_id="room_salon",
                    ),
                ),
            )
        }
    )
    report2 = bench.run_audio_benchmark(
        workspace=ws,
        dry_run=False,
        transcriber=transcriber,
        extractor=extractor,
        apartment_path=ws / "apartment.json",
    )
    assert len(transcriber.calls) == 1  # cached! never paid twice
    item2 = report2["recordings"][0]
    assert item2["transcribe_status"] == "cached"
    assert item2["proposal_summary"]["ready_for_preview"] == 1


def test_compare_reports_renders_side_by_side_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = _load_benchmark_module()
    r1 = {
        "kind": "text_benchmark",
        "timestamp": "2026-12-25T22:00:00",
        "provider": "gemini",
        "model": "gemini-3.5-flash-lite",
        "summary": {
            "total_cases": 20,
            "passed_cases": 18,
            "clarification_cases": 6,
            "historical_cases": 2,
            "error_cases": 0,
            "raw_model_invented_dimensions": 1,
            "leaked_invented_dimensions": 0,
            "latency_avg_s": 0.85,
        },
        "cases": [
            {"id": "c01_room_height_meters", "passed": True, "actual_outcome": "ready_operation"},
            {"id": "c09_self_correction_height", "passed": False, "actual_outcome": "ready_operation"},
        ],
    }
    r2 = {
        "kind": "text_benchmark",
        "timestamp": "2026-12-25T22:05:00",
        "provider": "gemini",
        "model": "gemini-3.1-flash-lite",
        "summary": {
            "total_cases": 20,
            "passed_cases": 19,
            "clarification_cases": 6,
            "historical_cases": 2,
            "error_cases": 0,
            "raw_model_invented_dimensions": 0,
            "leaked_invented_dimensions": 0,
            "latency_avg_s": 1.12,
        },
        "cases": [
            {"id": "c01_room_height_meters", "passed": True, "actual_outcome": "ready_operation"},
            {"id": "c09_self_correction_height", "passed": True, "actual_outcome": "ready_operation"},
        ],
    }
    p1 = tmp_path / "r1.json"
    p2 = tmp_path / "r2.json"
    p1.write_text(json.dumps(r1), encoding="utf-8")
    p2.write_text(json.dumps(r2), encoding="utf-8")

    assert bench.main(["compare", str(p1), str(p2)]) == 0
    out = capsys.readouterr().out
    assert "gemini-3.5-flash-lite" in out
    assert "gemini-3.1-flash-lite" in out
    assert "18/20" in out
    assert "19/20" in out
    assert "c09_self_correction_height" in out


def test_hygiene_and_security_guards_block_unsafe_cli_invocations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = _load_benchmark_module()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 1. text --out inside repo is rejected before calling any provider.
    assert bench.main(["text", "--out", str(REPO_ROOT / "output" / "bad_out")]) == 1
    assert "repozytorium" in capsys.readouterr().err.lower()

    # 2. audio --workspace inside repo is rejected.
    assert bench.main(["audio", "--workspace", str(REPO_ROOT / "examples"), "--dry-run"]) == 1
    assert "repozytorium" in capsys.readouterr().err.lower()

    # 3. Missing GEMINI_API_KEY fails cleanly and writes no report files.
    out_dir = tmp_path / "results_no_key"
    assert bench.main(["text", "--provider", "gemini", "--out", str(out_dir)]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().err
    assert not out_dir.exists()

    # 4. Non-loopback Ollama URL is rejected by OllamaProposalExtractor.
    assert (
        bench.main(
            [
                "text",
                "--provider",
                "ollama",
                "--model",
                "qwen2.5:7b",
                "--ollama-url",
                "http://example.com:11434",
                "--out",
                str(out_dir),
            ]
        )
        == 1
    )
    assert "zablokowane" in capsys.readouterr().err.lower()

    # 5. Empty recordings directory succeeds cleanly in audio --dry-run.
    empty_ws = tmp_path / "empty_ws"
    assert bench.main(["init", "--dir", str(empty_ws)]) == 0
    assert bench.main(["audio", "--workspace", str(empty_ws), "--dry-run"]) == 0
    assert "Pliki:** 0" in capsys.readouterr().out


def test_text_benchmark_aborts_immediately_on_key_error() -> None:
    bench = _load_benchmark_module()
    cases = bench.load_cases(CASES_PATH)[:4]
    extractor = _FakeExtractor(
        {
            cases[0]["id"]: GeminiKeyError("Gemini odrzuciło klucz (HTTP 400, API_KEY_INVALID)."),
            cases[1]["id"]: _ideal_batch_for_case(cases[1]),
            cases[2]["id"]: _ideal_batch_for_case(cases[2]),
            cases[3]["id"]: _ideal_batch_for_case(cases[3]),
        },
        model="fake-bad-key",
    )
    report = bench.run_text_benchmark(
        apartment_path=EXAMPLES_DIR / "apartment_multi_room.json",
        cases=cases,
        extractor=extractor,
        provider_label="gemini",
        model_label="fake-bad-key",
    )
    assert extractor.calls == [cases[0]["id"]]
    assert report["summary"]["total_cases"] == 4
    assert report["summary"]["error_cases"] == 1
    assert report["summary"]["skipped_cases"] == 3
    assert report["summary"]["aborted_early"] is True
    md = bench.render_text_report_md(report)
    assert "Przerwano wcześniej" in md
    assert "pominięto: 3" in md


@needs_ffmpeg
def test_audio_benchmark_aborts_immediately_on_key_error(tmp_path: Path) -> None:
    bench = _load_benchmark_module()
    ws = tmp_path / "scan2plan_bad_key"
    assert bench.main(["init", "--dir", str(ws)]) == 0
    _write_wav(ws / "recordings" / "a.wav", duration_s=0.5)
    _write_wav(ws / "recordings" / "b.wav", duration_s=0.5)

    class _BadKeyTranscriber:
        def __init__(self) -> None:
            self.calls = 0

        def transcribe(self, recording: PreparedRecording) -> FieldNoteTranscript:
            self.calls += 1
            raise GeminiKeyError("Gemini odrzuciło klucz (HTTP 400, API_KEY_INVALID).")

    transcriber = _BadKeyTranscriber()
    report = bench.run_audio_benchmark(
        workspace=ws,
        dry_run=False,
        transcriber=transcriber,
        extractor=None,
        apartment_path=None,
    )
    assert transcriber.calls == 1
    assert report["summary"]["aborted_early"] is True
    assert report["summary"]["skipped_files"] == 1


def test_text_benchmark_delay_sleeps_between_cases_only_and_rejects_invalid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = _load_benchmark_module()
    sleeps: list[float] = []
    monkeypatch.setattr(bench.time, "sleep", sleeps.append)

    cases = bench.load_cases(CASES_PATH)[:3]
    extractor = _FakeExtractor({c["id"]: _ideal_batch_for_case(c) for c in cases}, model="fake-delay")
    report = bench.run_text_benchmark(
        apartment_path=EXAMPLES_DIR / "apartment_multi_room.json",
        cases=cases,
        extractor=extractor,
        provider_label="fake",
        model_label="fake-delay",
        delay_s=4.5,
    )
    assert report["summary"]["passed_cases"] == 3
    assert sleeps == [4.5, 4.5]

    assert bench.main(["text", "--delay", "-1", "--out", str(REPO_ROOT.parent / "unused_delay_out")]) == 1
    assert "delay" in capsys.readouterr().err.lower()

