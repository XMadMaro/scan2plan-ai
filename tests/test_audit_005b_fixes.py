"""Regression tests for the independent audit of TASK 005A and 005B (RED -> GREEN)."""

from __future__ import annotations

import http.client
import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from scan2plan import audio, gemini_adapter
from scan2plan.ai_proposals import (
    AiProposalDraft,
    FieldNoteTranscript,
    ProposalAssessment,
    ProposalStatus,
    evaluate_proposal,
)
from scan2plan.llm_adapter import NonLocalLlmError, OllamaProposalExtractor
from scan2plan.models import Apartment
from scan2plan.validation import load_and_validate_json
from scan2plan.workspace import WorkspaceConflictError, WorkspaceError, WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
CLARIFY = ProposalStatus.REQUIRES_CLARIFICATION
READY = ProposalStatus.READY_FOR_PREVIEW


@pytest.fixture
def multi() -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apartment is not None
    return apartment


def _evaluate(apartment: Apartment, text: str, origin: str = "user_statement", **operation: Any) -> ProposalAssessment:
    note = FieldNoteTranscript(transcript_id="n", text=text, origin="typed_text")
    draft = AiProposalDraft(operation=operation, value_origin=origin, raw_source_excerpt=text)
    return evaluate_proposal(apartment, draft, note, base_revision=0)


# 1. Estimates --------------------------------------------------------------

ESTIMATE = "Kuchnia ma na oko 2,6 m wysokości."


@pytest.mark.parametrize("claimed", ["unverified", "unknown", "rejected", "estimated"])
def test_estimate_is_always_marked_as_estimated(multi: Apartment, claimed: str) -> None:
    result = _evaluate(
        multi, ESTIMATE, "ai_estimation",
        operation="update_room", room_id="room_kuchnia", height_m=2.6, height_status=claimed,
    )  # fmt: skip
    assert result.proposal.status is READY
    assert result.proposal.proposed_operation.model_dump(mode="json")["height_status"] == "estimated"


def test_model_cannot_invent_the_precision_of_an_estimate(multi: Apartment) -> None:
    operation = {"operation": "update_room", "room_id": "room_kuchnia", "height_m": 2.6, "height_uncertainty_m": 0.001}
    result = _evaluate(multi, ESTIMATE, "ai_estimation", **operation)
    assert result.proposal.status is CLARIFY and not result.can_apply
    assert [q.missing_field for q in result.proposal.clarification_questions] == ["height_uncertainty_m"]

    spoken = "Kuchnia ma około 2,6 m wysokości, z dokładnością do 5 cm."
    result = _evaluate(multi, spoken, "ai_estimation", **{**operation, "height_uncertainty_m": 0.05})
    assert result.proposal.status is READY


# 2. store=false ------------------------------------------------------------

def test_caller_cannot_switch_storage_or_model(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    def exchange(_connection: http.client.HTTPConnection, _path: str, body: dict[str, Any], **_: Any) -> Any:
        sent.append(body)
        steps = [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}]
        return 200, json.dumps({"status": "completed", "steps": steps}).encode()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-1234567890")
    monkeypatch.setattr(gemini_adapter, "exchange_json", exchange)
    client = gemini_adapter._GeminiClient("gemini-3.5-flash-lite", 5.0)
    client.generate({"store": True, "model": "other", "input": "x"})
    assert sent[0]["store"] is False and sent[0]["model"] == "gemini-3.5-flash-lite"


# 3. Statements about the past ----------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "Były tu drzwi do kuchni.",
        "Były drzwi do kuchni tutaj.",
        "W tym miejscu były drzwi do kuchni.",
        "Zlikwidowano drzwi do kuchni.",
        "Zlikwidowaliśmy drzwi do kuchni.",
        "Wcześniej drzwi do kuchni prowadziły z salonu.",
        "Poprzednio drzwi do kuchni prowadziły z salonu.",
        "Drzwi do kuchni już nie ma.",
        "Nie ma już drzwi do kuchni.",
        "Kiedys byly drzwi do kuchni.",
        "Usunelismy drzwi do kuchni.",
        "Wczesniej drzwi do kuchni prowadzily z salonu.",
    ],
)
def test_common_polish_descriptions_of_the_past_need_confirmation(multi: Apartment, text: str) -> None:
    result = _evaluate(multi, text, operation="delete_opening", opening_id="door_salon_kuchnia")
    assert "HISTORICAL_STATEMENT" in {issue.code for issue in result.proposal.issues}
    assert result.proposal.status is CLARIFY and not result.can_apply


@pytest.mark.parametrize("text", ["Usuń drzwi do kuchni.", "Trzeba zlikwidować drzwi do kuchni."])
def test_present_instructions_are_not_taken_for_history(multi: Apartment, text: str) -> None:
    result = _evaluate(multi, text, operation="delete_opening", opening_id="door_salon_kuchnia")
    assert "HISTORICAL_STATEMENT" not in {issue.code for issue in result.proposal.issues}


# 4. ffmpeg messages --------------------------------------------------------

def test_flood_of_ffmpeg_messages_is_not_kept_in_memory() -> None:
    script = (
        "import sys\n"
        "for _ in range(320): sys.stderr.buffer.write(b'x' * 65536)\n"
        "sys.stdout.buffer.write(b'dane')\n"
        "sys.exit(3)"
    )
    returncode, stdout, stderr = audio._run_ffmpeg([sys.executable, "-c", script])
    assert (returncode, stdout) == (3, b"dane")
    assert 0 < len(stderr) <= audio.MAX_FFMPEG_MESSAGE_BYTES


# 5. Lowering the status of a measurement ------------------------------------

@pytest.mark.parametrize(
    "operation",
    [
        {"operation": "set_verification_status", "target_kind": "segment", "target_id": "seg_s_south",
         "new_status": "rejected"},
        {"operation": "update_segment", "segment_id": "seg_s_south", "status": "unknown"},
        {"operation": "set_verification_status", "target_kind": "room_height", "target_id": "room_salon",
         "new_status": "unverified"},
        {"operation": "update_room", "room_id": "room_salon", "height_status": "rejected"},
    ],
)  # fmt: skip
def test_lowering_the_status_of_a_measurement_is_announced(multi: Apartment, operation: dict[str, Any]) -> None:
    result = _evaluate(multi, "Ten pomiar w salonie jest zły.", **operation)
    assert result.proposal.status is READY
    assert any("measured" in warning for warning in result.proposal.warnings)


# 6. Explicit minus ----------------------------------------------------------

@pytest.mark.parametrize(("value", "expected"), [(0.05, CLARIFY), (-0.05, READY)])
def test_spoken_minus_is_not_dropped(multi: Apartment, value: float, expected: ProposalStatus) -> None:
    result = _evaluate(
        multi, "Przesuń ścianę o -0,05 m.",
        operation="translate_wall_rigid", wall_id="wall_shared_001", dx_m=value, dy_m=0.0,
    )  # fmt: skip
    assert result.proposal.status is expected


# 7. Ollama cloud tags -------------------------------------------------------

@pytest.mark.parametrize("model", ["llama3-cloud:latest", "llama3:cloud-preview", "llama3:120b-cloud-preview"])
def test_cloud_tags_are_refused_in_any_position(model: str) -> None:
    with pytest.raises(NonLocalLlmError):
        OllamaProposalExtractor(model)


@pytest.mark.parametrize("model", ["cloudy:7b", "icloud-helper:latest", "llama3.1:8b"])
def test_local_models_with_similar_names_are_accepted(model: str) -> None:
    OllamaProposalExtractor(model)


# 8. Two writers of one transcript -------------------------------------------

def test_only_one_of_simultaneous_writers_saves_the_transcript(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path)
    for round_number in range(40):
        barrier = threading.Barrier(6)
        saved: list[str] = []
        refused: list[str] = []

        def write(text: str, note: str = f"note_{round_number}", gate: threading.Barrier = barrier) -> None:
            transcript = FieldNoteTranscript(transcript_id=note, text=text, origin="typed_text")
            gate.wait()
            try:
                store.write_transcript(transcript)
                saved.append(text)  # noqa: B023
            except WorkspaceConflictError:
                refused.append(text)  # noqa: B023

        threads = [threading.Thread(target=write, args=(f"wersja {i}",)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(saved) == 1 and len(refused) == 5
        assert store.read_transcript(f"transcripts/note_{round_number}.json").text == saved[0]


def test_file_in_place_of_the_transcripts_folder_is_not_called_a_conflict(tmp_path: Path) -> None:
    (tmp_path / "transcripts").write_text("plik")
    transcript = FieldNoteTranscript(transcript_id="note_1", text="Notatka.", origin="typed_text")
    with pytest.raises(WorkspaceError) as caught:
        WorkspaceStore(tmp_path).write_transcript(transcript)
    assert not isinstance(caught.value, WorkspaceConflictError)
    assert (tmp_path / "transcripts").read_text() == "plik"


def test_failed_save_does_not_block_the_next_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = WorkspaceStore(tmp_path)
    transcript = FieldNoteTranscript(transcript_id="note_1", text="Notatka.", origin="typed_text")

    def full_disk(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("scan2plan.workspace.os.fsync", full_disk)
        with pytest.raises(WorkspaceError):
            store.write_transcript(transcript)
    assert list((tmp_path / "transcripts").iterdir()) == []
    assert store.write_transcript(transcript).is_file()


# 9. Digits ------------------------------------------------------------------

@pytest.mark.parametrize("number", ["٢,٧٥", "２,７５", "2,٧5"])
def test_only_ascii_digits_are_evidence(multi: Apartment, number: str) -> None:
    result = _evaluate(
        multi, f"Salon ma wysokość {number} m.", operation="update_room", room_id="room_salon", height_m=2.75
    )
    assert result.proposal.status is CLARIFY
