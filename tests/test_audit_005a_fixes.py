"""Regression tests for gaps found while attacking the first TASK 005A implementation (RED -> GREEN)."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from scan2plan.ai_proposals import (
    AiProposalDraft,
    FieldNoteTranscript,
    ProposalAssessment,
    ProposalStatus,
    evaluate_proposal,
)
from scan2plan.llm_adapter import (
    LlmTimeoutError,
    OllamaProposalExtractor,
    _response_format,
    _ResponseEnvelope,
    build_context_summary,
)
from scan2plan.models import Apartment
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
CLARIFY = ProposalStatus.REQUIRES_CLARIFICATION
READY = ProposalStatus.READY_FOR_PREVIEW


def _load(name: str) -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / name)
    assert apartment is not None
    return apartment


def _evaluate(
    apartment: Apartment, text: str, excerpt: str, operation: dict[str, Any]
) -> ProposalAssessment:
    note = FieldNoteTranscript(transcript_id="n", text=text, origin="typed_text")
    draft = AiProposalDraft(
        operation=operation, value_origin="user_statement", raw_source_excerpt=excerpt
    )
    return evaluate_proposal(apartment, draft, note, base_revision=0)


def _height(value: float) -> dict[str, Any]:
    return {"operation": "update_room", "room_id": "room_salon", "height_m": value}


def _length(value: float) -> dict[str, Any]:
    return {
        "operation": "resize_segment",
        "segment_id": "segment_001",
        "anchor_vertex_id": "v1",
        "new_length_m": value,
    }


@pytest.mark.parametrize(
    ("text", "excerpt", "value"),
    [
        ("Salon ma 12,5 m wysokości.", "5 m wysokości", 5.0),
        ("Salon ma 2 m 75 cm wysokości.", "Salon ma 2 m", 2.0),
        ("Salon ma 2,75 m wysokości.", "Salon ma 2", 2.0),
    ],
)
def test_quote_cannot_cut_a_number_in_half(text: str, excerpt: str, value: float) -> None:
    result = _evaluate(_load("apartment_multi_room.json"), text, excerpt, _height(value))
    assert result.proposal.status is CLARIFY


def test_value_quoted_from_another_room_is_not_evidence() -> None:
    text = "Salon jest wysoki. Kuchnia ma 2,60 m wysokości."
    result = _evaluate(
        _load("apartment_multi_room.json"), text, "Salon jest wysoki", _height(2.6)
    )
    assert result.proposal.status is CLARIFY


def test_quote_cannot_hide_that_the_change_is_relative() -> None:
    result = _evaluate(
        _load("apartment_rectangle.json"), "Skróć o 1,20 m ścianę.", "1,20 m ścianę", _length(1.2)
    )
    assert result.proposal.status is CLARIFY


@pytest.mark.parametrize(
    "text",
    [
        "Kiedyś były drzwi do kuchni.",
        "Tu były drzwi do kuchni.",
        "Usunęliśmy drzwi do kuchni.",
        "Wyburzyliśmy drzwi do kuchni.",
        "Zamurowaliśmy drzwi do kuchni.",
    ],
)
def test_quote_cannot_hide_that_the_statement_is_historical(text: str) -> None:
    operation = {"operation": "delete_opening", "opening_id": "door_salon_kuchnia"}
    result = _evaluate(_load("apartment_multi_room.json"), text, "drzwi do kuchni", operation)
    assert "HISTORICAL_STATEMENT" in {issue.code for issue in result.proposal.issues}
    assert result.proposal.status is CLARIFY


def test_history_in_another_sentence_does_not_block_a_current_change() -> None:
    text = "Tu kiedyś była ściana. Salon ma wysokość 2,75 m."
    result = _evaluate(
        _load("apartment_multi_room.json"), text, "Salon ma wysokość 2,75 m", _height(2.75)
    )
    assert result.proposal.status is READY


def test_displacement_prefers_the_relative_number() -> None:
    text = "Ścianę o długości 3,20 m przesuń o 0,05 m."
    operation = {"operation": "translate_wall_rigid", "wall_id": "wall_shared_001", "dy_m": 0.0}
    apartment = _load("apartment_multi_room.json")
    assert _evaluate(apartment, text, text, {**operation, "dx_m": 3.2}).proposal.status is CLARIFY
    assert _evaluate(apartment, text, text, {**operation, "dx_m": -0.05}).proposal.status is READY
    assert _evaluate(apartment, text, text, {**operation, "dx_m": 0.0}).proposal.status is CLARIFY


def test_clearing_a_measured_value_is_announced() -> None:
    result = _evaluate(
        _load("apartment_multi_room.json"),
        "Wysokość salonu jest nieznana.",
        "Wysokość salonu jest nieznana.",
        {"operation": "update_room", "room_id": "room_salon", "clear_height": True},
    )
    assert result.proposal.status is READY
    assert any("usunie" in warning for warning in result.proposal.warnings)


@pytest.mark.parametrize("name", ["Salon\x00", "Salon\u202e", "\ud800", "x" * 5_000])
def test_control_characters_and_oversized_text_are_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        AiProposalDraft(
            operation={"operation": "update_room", "room_id": "room_salon", "name": name},
            value_origin="user_statement",
            raw_source_excerpt="to jest salon",
        )


def test_total_deadline_covers_slowly_sent_headers() -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def drip() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            try:
                conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                while not stop.wait(0.05):
                    conn.sendall(b"a")
            except OSError:
                pass

    thread = threading.Thread(target=drip, daemon=True)
    thread.start()
    guard = threading.Timer(4.0, stop.set)
    guard.start()
    started = time.monotonic()
    note = FieldNoteTranscript(transcript_id="n", text="notatka", origin="typed_text")
    try:
        with pytest.raises(LlmTimeoutError):
            OllamaProposalExtractor(
                model="m", base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", timeout_s=0.4
            ).extract(note, build_context_summary(_load("apartment_rectangle.json")))
        assert time.monotonic() - started < 2.0
    finally:
        guard.cancel()
        stop.set()
        listener.close()
        thread.join(2)


def test_response_format_has_no_limits_that_inflate_the_decoder_grammar() -> None:
    text = json.dumps(_response_format())
    assert "maxLength" not in text and "maxItems" not in text
    assert "maxLength" in json.dumps(_ResponseEnvelope.model_json_schema())  # still enforced on parse
