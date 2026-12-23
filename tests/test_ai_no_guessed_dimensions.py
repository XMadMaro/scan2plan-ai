"""User decision of 2026-12-23: AI never invents a dimension that is absent from the note (RED -> GREEN)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scan2plan.ai_proposals import (
    AiProposalDraft,
    FieldNoteTranscript,
    ProposalAssessment,
    ProposalStatus,
    evaluate_proposal,
    preview_ai_proposal,
)
from scan2plan.models import Apartment
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
DOOR = {
    "operation": "add_opening",
    "opening_type": "door",
    "segment_id": "seg_k_south",
    "reference_vertex_id": "v5",
    "distance_from_ref_m": 0.5,
    "width_m": 0.9,
}
PLACED = "Na południowej ścianie kuchni są drzwi, 0,50 m od narożnika, szerokość 90 cm."


@pytest.fixture
def multi() -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apartment is not None
    return apartment


def _note(text: str) -> FieldNoteTranscript:
    return FieldNoteTranscript(transcript_id="n", text=text, origin="typed_text")


def _evaluate(
    apartment: Apartment, text: str, operation: dict[str, Any], origin: str = "ai_estimation"
) -> ProposalAssessment:
    draft = AiProposalDraft(operation=operation, value_origin=origin, raw_source_excerpt=text)
    return evaluate_proposal(apartment, draft, _note(text), base_revision=0)


def _missing(result: ProposalAssessment) -> set[str | None]:
    return {question.missing_field for question in result.proposal.clarification_questions}


@pytest.mark.parametrize("origin", ["ai_estimation", "user_statement"])
def test_door_without_dimensions_leads_to_questions(multi: Apartment, origin: str) -> None:
    result = _evaluate(multi, "Na południowej ścianie kuchni są jakieś drzwi.", DOOR, origin)
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION and not result.can_apply
    assert _missing(result) == {"distance_from_ref_m", "width_m"}


@pytest.mark.parametrize(
    "operation",
    [
        {"operation": "update_room", "room_id": "room_kuchnia", "height_m": 2.6},
        {"operation": "update_segment", "segment_id": "seg_s_south", "thickness_m": 0.15},
        {"operation": "update_wall", "wall_id": "wall_shared_001", "thickness_m": 0.15},
        {"operation": "update_opening", "opening_id": "window_salon", "width_m": 1.2},
        {"operation": "update_opening", "opening_id": "window_salon", "height_m": 1.4},
        {"operation": "update_opening", "opening_id": "window_salon", "sill_height_m": 0.9},
    ],
)
def test_guessed_change_of_an_element_leads_to_a_question(multi: Apartment, operation: dict[str, Any]) -> None:
    result = _evaluate(multi, "To trzeba jeszcze sprawdzić.", operation)
    field = next(name for name in operation if name.endswith("_m"))
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION and not result.can_apply
    assert _missing(result) == {field}


def test_guessed_optional_dimension_of_a_new_opening_stays_unknown(multi: Apartment) -> None:
    result = _evaluate(multi, PLACED, {**DOOR, "height_m": 2.05, "sill_height_m": 0.0})
    proposal = result.proposal
    assert proposal.status is ProposalStatus.READY_FOR_PREVIEW
    data = proposal.proposed_operation.model_dump(mode="json")
    assert data["height_m"] is None and data["sill_height_m"] is None
    assert data["width_m"] == 0.9 and data["status"] == "estimated"
    assert sum("pozostaje nieznana" in warning for warning in proposal.warnings) == 2
    assert preview_ai_proposal(multi, proposal, _note(PLACED), current_revision=0).can_apply


def test_spoken_optional_dimension_is_kept(multi: Apartment) -> None:
    text = PLACED[:-1] + ", wysokość 2,05 m."
    result = _evaluate(multi, text, {**DOOR, "height_m": 2.05})
    assert result.proposal.proposed_operation.model_dump()["height_m"] == 2.05


def test_height_claimed_as_spoken_is_asked_about(multi: Apartment) -> None:
    """The note may contain the number in words, so it is not silently dropped."""
    text = PLACED[:-1] + ", wysokość dwa zero pięć."
    result = _evaluate(multi, text, {**DOOR, "height_m": 2.05}, "user_statement")
    assert _missing(result) == {"height_m"}
