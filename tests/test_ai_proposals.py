"""TASK 005A acceptance tests: AI proposal contracts and the deterministic semantic validator."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

import scan2plan
from scan2plan.ai_proposals import (
    AiProposal,
    AiProposalBatch,
    AiProposalDraft,
    AiProposalError,
    ClarificationQuestion,
    EvaluatedProposalBatch,
    FieldNoteTranscript,
    HistoricalDeclaration,
    HistoricalDeclarationDraft,
    ProposalAssessment,
    ProposalStatus,
    TranscriptSegment,
    evaluate_proposal,
    evaluate_proposal_batch,
    preview_ai_proposal,
)
from scan2plan.edit_history import EditSession
from scan2plan.edit_operations import (
    AddOpeningOperation,
    ApprovedElementProtectedError,
    ResizeSegmentOperation,
    StaleRevisionError,
    UpdateRoomOperation,
)
from scan2plan.editor import preview_operation
from scan2plan.models import (
    Apartment,
    MeasurementSource,
    StructuralType,
    VerificationStatus,
)
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
SHA = "a" * 64


def _load(name: str) -> Apartment:
    apartment, report = load_and_validate_json(EXAMPLES_DIR / name)
    assert apartment is not None and report.is_valid
    return apartment


@pytest.fixture
def multi() -> Apartment:
    return _load("apartment_multi_room.json")


@pytest.fixture
def rect() -> Apartment:
    return _load("apartment_rectangle.json")


def _note(text: str) -> FieldNoteTranscript:
    return FieldNoteTranscript(transcript_id="note_1", text=text, origin="typed_text")


def _evaluate(
    apartment: Apartment,
    text: str,
    operation: dict[str, Any],
    *,
    value_origin: str = "user_statement",
    excerpt: str | None = None,
    base_revision: int = 0,
    **draft_fields: Any,
) -> ProposalAssessment:
    draft = AiProposalDraft(
        operation=operation,
        value_origin=value_origin,
        raw_source_excerpt=excerpt if excerpt is not None else text,
        **draft_fields,
    )
    return evaluate_proposal(apartment, draft, _note(text), base_revision=base_revision)


def _codes(assessment: ProposalAssessment) -> set[str]:
    return {issue.code for issue in assessment.proposal.issues}


def _missing_fields(assessment: ProposalAssessment) -> set[str | None]:
    return {q.missing_field for q in assessment.proposal.clarification_questions}


def _with_status(apartment: Apartment, collection: str, element_id: str, **updates: Any) -> Apartment:
    items = tuple(
        item.model_copy(update=updates) if item.id == element_id else item
        for item in getattr(apartment, collection)
    )
    return apartment.model_copy(update={collection: items})


DOOR_TEXT = "Na południowej ścianie kuchni są drzwi, 0,50 m od narożnika, szerokość 90 cm, wysokość 2,05 m."
DOOR_OP: dict[str, Any] = {
    "operation": "add_opening",
    "opening_id": "door_kuchnia_new",
    "opening_type": "door",
    "segment_id": "seg_k_south",
    "reference_vertex_id": "v5",
    "distance_from_ref_m": 0.5,
    "width_m": 0.9,
    "height_m": 2.05,
    "wall_id": "wall_ext_south_kuchnia",
}


# ---------------------------------------------------------------------------
# ready_for_preview
# ---------------------------------------------------------------------------

def test_add_opening_is_ready_and_matches_direct_preview(multi: Apartment) -> None:
    before = multi.model_dump_json()
    result = _evaluate(multi, DOOR_TEXT, DOOR_OP, base_revision=4)

    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW
    assert result.can_apply is True
    operation = result.proposal.proposed_operation
    assert isinstance(operation, AddOpeningOperation)
    assert operation.expected_revision == 4 == result.proposal.expected_revision
    # The contract default (manual_measurement) must never leak into an AI proposal.
    assert operation.source is MeasurementSource.USER_STATEMENT
    assert operation.status is VerificationStatus.UNVERIFIED

    direct = preview_operation(multi, operation, base_revision=4)
    assert result.preview is not None
    assert direct.model_dump(exclude={"preview_id"}) == result.preview.model_dump(exclude={"preview_id"})
    assert multi.model_dump_json() == before


def test_resize_segment_is_ready(rect: Apartment) -> None:
    result = _evaluate(
        rect,
        "Ściana południowa ma 4,20 m długości, mierzone od lewego narożnika.",
        {
            "operation": "resize_segment",
            "segment_id": "segment_001",
            "anchor_vertex_id": "v1",
            "new_length_m": 4.2,
        },
    )
    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW
    assert isinstance(result.proposal.proposed_operation, ResizeSegmentOperation)
    assert result.preview is not None
    delta = next(d for d in result.preview.segment_deltas if d.segment_id == "segment_001")
    assert delta.new_length_m == pytest.approx(4.2)


def test_update_room_never_keeps_measured_status_for_a_spoken_height(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Salon ma wysokość 2,75 m.",
        {"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
    )
    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW
    operation = result.proposal.proposed_operation
    assert isinstance(operation, UpdateRoomOperation)
    assert operation.height_source is MeasurementSource.USER_STATEMENT
    assert operation.height_status is VerificationStatus.UNVERIFIED
    # The precision of the replaced laser measurement must not describe a spoken value.
    assert operation.clear_height_uncertainty is True
    # Current value is a laser measurement: the human must be told what is being replaced.
    assert any("measured" in warning for warning in result.proposal.warnings)


def test_same_height_repeated_verbally_does_not_become_measured_user_statement(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Salon ma wysokość 2,90 m.",
        {"operation": "update_room", "room_id": "room_salon", "height_m": 2.9},
    )
    operation = result.proposal.proposed_operation
    assert isinstance(operation, UpdateRoomOperation)
    assert operation.height_status is VerificationStatus.UNVERIFIED


def test_renaming_a_room_leaves_height_provenance_untouched(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "To pomieszczenie to jadalnia.",
        {
            "operation": "update_room",
            "room_id": "room_kuchnia",
            "name": "Jadalnia",
            "height_source": "user_statement",
        },
    )
    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW
    operation = result.proposal.proposed_operation
    assert isinstance(operation, UpdateRoomOperation)
    assert operation.height_source is None and operation.height_status is None
    assert result.proposal.warnings


def test_ai_estimation_is_labelled_and_warned(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Kuchnia ma na oko 2,6 m wysokości.",
        {"operation": "update_room", "room_id": "room_kuchnia", "height_m": 2.6},
        value_origin="ai_estimation",
    )
    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW
    operation = result.proposal.proposed_operation
    assert isinstance(operation, UpdateRoomOperation)
    assert operation.height_source is MeasurementSource.AI_ESTIMATION
    assert operation.height_status is VerificationStatus.ESTIMATED
    assert any("szacun" in warning.lower() for warning in result.proposal.warnings)


def test_ai_estimation_cannot_pose_as_user_statement(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Kuchnia wydaje się trochę niższa.",
        {
            "operation": "update_room",
            "room_id": "room_kuchnia",
            "height_m": 2.6,
            "height_source": "user_statement",
        },
        value_origin="ai_estimation",
    )
    operation = result.proposal.proposed_operation
    assert isinstance(operation, UpdateRoomOperation)
    assert operation.height_source is MeasurementSource.AI_ESTIMATION


def test_missing_opening_id_is_generated_by_program_and_unique(multi: Apartment) -> None:
    taken = _with_status(multi, "openings", "door_entry", id="opening_ai_1")
    op = {k: v for k, v in DOOR_OP.items() if k != "opening_id"}
    result = _evaluate(taken, DOOR_TEXT, op)
    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW
    assert isinstance(result.proposal.proposed_operation, AddOpeningOperation)
    assert result.proposal.proposed_operation.opening_id == "opening_ai_2"


# ---------------------------------------------------------------------------
# requires_clarification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "  ", "absent"])
def test_missing_reference_vertex_asks_in_polish(multi: Apartment, value: str | None) -> None:
    op = dict(DOOR_OP)
    if value == "absent":
        del op["reference_vertex_id"]
    else:
        op["reference_vertex_id"] = value
    result = _evaluate(multi, DOOR_TEXT, op)
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert result.can_apply is False and result.preview is None
    assert "reference_vertex_id" in _missing_fields(result)
    question = result.proposal.clarification_questions[0]
    assert "narożnik" in question.text_pl.lower()


def test_moving_an_opening_without_reference_vertex_requires_clarification(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Drzwi wejściowe są 1,20 m od narożnika.",
        {"operation": "update_opening", "opening_id": "door_entry", "distance_from_ref_m": 1.2},
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert "reference_vertex_id" in _missing_fields(result)


def test_missing_anchor_vertex_requires_clarification(rect: Apartment) -> None:
    result = _evaluate(
        rect,
        "Skróć ścianę do 3,80 m.",
        {"operation": "resize_segment", "segment_id": "segment_001", "new_length_m": 3.8},
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert "anchor_vertex_id" in _missing_fields(result)


def test_missing_translation_vector_requires_clarification(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Przesuń ścianę działową.",
        {"operation": "translate_wall_rigid", "wall_id": "wall_shared_001"},
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION


@pytest.mark.parametrize(
    ("operation", "field"),
    [
        ({"operation": "update_room", "room_id": "room_ghost", "name": "X"}, "room_id"),
        (
            {"operation": "resize_segment", "segment_id": "seg_ghost", "anchor_vertex_id": "v1", "new_length_m": 2.0},
            "segment_id",
        ),
        ({"operation": "translate_wall_rigid", "wall_id": "wall_ghost", "dx_m": 2.0, "dy_m": 0.0}, "wall_id"),
        ({"operation": "delete_opening", "opening_id": "door_ghost"}, "opening_id"),
        ({**DOOR_OP, "connects_room_ids": ["room_ghost"], "distance_from_ref_m": 2.0, "width_m": 2.0, "height_m": 2.0}, "connects_room_ids"),
    ],
)
def test_unknown_element_reference_requires_clarification(
    multi: Apartment, operation: dict[str, Any], field: str
) -> None:
    result = _evaluate(multi, "Notatka z wartością 2,00 m.", operation)
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert field in _missing_fields(result)


def test_vertex_not_on_segment_requires_clarification(multi: Apartment) -> None:
    result = _evaluate(multi, DOOR_TEXT, {**DOOR_OP, "reference_vertex_id": "v1"})
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert "reference_vertex_id" in _missing_fields(result)


def test_dimension_absent_from_the_statement_is_not_accepted_as_user_statement(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Salon jest dość wysoki.",
        {"operation": "update_room", "room_id": "room_salon", "height_m": 3.1},
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert "height_m" in _missing_fields(result)


@pytest.mark.parametrize("origin", ["user_statement", "ai_estimation"])
def test_ai_cannot_invent_geometry_even_as_an_estimate(rect: Apartment, origin: str) -> None:
    result = _evaluate(
        rect,
        "Ta ściana jest chyba dłuższa.",
        {
            "operation": "resize_segment",
            "segment_id": "segment_001",
            "anchor_vertex_id": "v1",
            "new_length_m": 4.4,
        },
        value_origin=origin,
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION


def test_relative_change_is_not_mistaken_for_target_value(rect: Apartment) -> None:
    """'Skróć o 1,20 m' must neither set the length to 1.20 m nor let the AI compute 2.80 m."""
    for length in (1.2, 2.8):
        result = _evaluate(
            rect,
            "Skróć ścianę o 1,20 m.",
            {
                "operation": "resize_segment",
                "segment_id": "segment_001",
                "anchor_vertex_id": "v1",
                "new_length_m": length,
            },
        )
        assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION, length


@pytest.mark.parametrize(
    ("text", "height", "ready"),
    [
        ("Salon: 2,75 m wysokości", 2.75, True),
        ("Salon: 275 cm wysokości", 2.75, True),
        ("Salon: 2750 mm wysokości", 2.75, True),
        ("Salon: 2 m 75 cm wysokości", 2.75, True),
        ("Salon ma 2 metry 75 wysokości", 2.75, True),
        ("Salon ma wysokość 2.75", 2.75, True),
        ("Salon ma wysokość 275", 2.75, False),  # integer without unit: never guess the unit
        ("Salon ma 2 metry 75 wysokości", 2.0, False),
        ("Salon ma 3 okna", 3.0, False),
        ("Salon ma powierzchnię 2,75 m²", 2.75, False),
        ("Salon ma powierzchnię 2,75 m2", 2.75, False),
    ],
)
def test_spoken_length_grounding(multi: Apartment, text: str, height: float, ready: bool) -> None:
    result = _evaluate(
        multi, text, {"operation": "update_room", "room_id": "room_salon", "height_m": height}
    )
    expected = ProposalStatus.READY_FOR_PREVIEW if ready else ProposalStatus.REQUIRES_CLARIFICATION
    assert result.proposal.status is expected


def test_shared_unit_in_width_by_height_notation(multi: Apartment) -> None:
    result = _evaluate(multi, "Drzwi 90 x 205 cm, 0,50 m od narożnika.", DOOR_OP)
    assert result.proposal.status is ProposalStatus.READY_FOR_PREVIEW


def test_operation_without_any_change_requires_clarification(multi: Apartment) -> None:
    result = _evaluate(
        multi, "Salon jest ładny.", {"operation": "update_room", "room_id": "room_salon"}
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert "NO_CHANGE_SPECIFIED" in _codes(result)


def test_model_questions_block_readiness(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        DOOR_TEXT,
        DOOR_OP,
        clarification_questions=[{"text_pl": "Czy chodzi o drzwi balkonowe?", "element_id": "ghost"}],
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert result.proposal.clarification_questions[-1].element_id is None


# ---------------------------------------------------------------------------
# Historical declarations
# ---------------------------------------------------------------------------

def test_historical_declaration_never_touches_geometry(multi: Apartment) -> None:
    text = "Tu kiedyś była ściana, którą usunęliśmy w 2015 roku."
    before = multi.model_dump_json()
    batch = AiProposalBatch(
        source_transcript_id="note_1",
        extractor_name="test",
        historical_declarations=(
            HistoricalDeclarationDraft(raw_source_excerpt=text, subject="wall", referenced_element_id="ghost"),
        ),
    )
    result = evaluate_proposal_batch(multi, batch, _note(text), base_revision=0)
    assert result.assessments == ()
    declaration = result.historical_declarations[0]
    assert declaration.source == "user_statement" and declaration.status == "unverified"
    assert declaration.referenced_element_id is None and declaration.warnings
    assert multi.model_dump_json() == before


def test_historical_statement_disguised_as_edit_requires_clarification(multi: Apartment) -> None:
    result = _evaluate(
        multi,
        "Tu kiedyś były drzwi do kuchni.",
        {"operation": "delete_opening", "opening_id": "door_salon_kuchnia"},
    )
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION
    assert "HISTORICAL_STATEMENT" in _codes(result)


def test_historical_declaration_cannot_claim_other_provenance() -> None:
    base = {
        "declaration_id": "h1",
        "source_transcript_id": "note_1",
        "raw_source_excerpt": "była ściana",
        "subject": "wall",
    }
    HistoricalDeclaration(**base)
    for bad in ({"status": "approved"}, {"status": "measured"}, {"source": "laser_measurement"}):
        with pytest.raises(ValidationError):
            HistoricalDeclaration(**base, **bad)


# ---------------------------------------------------------------------------
# blocked_policy
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "operation",
    [
        {**DOOR_OP, "status": "approved"},
        {**DOOR_OP, "status": "APPROVED"},
        {**DOOR_OP, "status": "measured"},
        {**DOOR_OP, "status": "cross_checked"},
        {**DOOR_OP, "source": "laser_measurement"},
        {**DOOR_OP, "source": "manual_measurement"},
        {**DOOR_OP, "source": "calculated"},
        {**DOOR_OP, "source": "measured"},
        {"operation": "update_room", "room_id": "room_salon", "height_m": 2.05, "height_status": "approved"},
        {"operation": "update_room", "room_id": "room_salon", "height_m": 2.05, "height_source": "laser_measurement"},
        {"operation": "set_verification_status", "target_kind": "vertex", "target_id": "v1", "new_status": "approved"},
        {"operation": "set_verification_status", "target_kind": "vertex", "target_id": "v1", "new_status": "measured"},
        # Policy outranks an incomplete payload.
        {"operation": "add_opening", "status": "approved"},
    ],
)
def test_forbidden_status_or_source_is_blocked(multi: Apartment, operation: dict[str, Any]) -> None:
    result = _evaluate(multi, DOOR_TEXT, operation)
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY
    assert result.proposal.proposed_operation is None
    assert result.can_apply is False and result.preview is None


def test_ai_cannot_unlock_an_approved_element(multi: Apartment) -> None:
    approved = _with_status(multi, "vertices", "v1", status=VerificationStatus.APPROVED)
    op = {
        "operation": "set_verification_status",
        "target_kind": "vertex",
        "target_id": "v1",
        "new_status": "unverified",
    }
    # The engine itself permits unlocking (it is the human's operation) - the AI policy must not.
    assert _evaluate(multi, "Ten narożnik jest do sprawdzenia.", op).can_apply is True
    result = _evaluate(approved, "Ten narożnik jest do sprawdzenia.", op)
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY


@pytest.mark.parametrize("new_type", ["partition", "load_bearing", "other"])
@pytest.mark.parametrize(
    "target",
    [
        {"operation": "update_wall", "wall_id": "wall_ext_south_salon"},
        {"operation": "update_segment", "segment_id": "seg_s_south"},
    ],
)
def test_structural_type_cannot_be_set_from_a_statement(
    multi: Apartment, new_type: str, target: dict[str, Any]
) -> None:
    result = _evaluate(multi, "Ta ściana to na pewno działówka.", {**target, "structural_type": new_type})
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY
    assert "STRUCTURAL_TYPE_REQUIRES_SPECIALIST" in _codes(result)


def test_load_bearing_flag_cannot_be_removed_by_ai(multi: Apartment) -> None:
    loaded = _with_status(
        multi, "walls", "wall_ext_south_salon", structural_type=StructuralType.LOAD_BEARING
    )
    result = _evaluate(
        loaded,
        "Ta ściana nie jest nośna.",
        {"operation": "update_wall", "wall_id": "wall_ext_south_salon", "structural_type": "unknown"},
    )
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY


def test_excerpt_must_come_from_the_transcript(multi: Apartment) -> None:
    result = _evaluate(multi, "Nic do zmiany w salonie.", DOOR_OP, excerpt=DOOR_TEXT)
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY
    assert "SOURCE_EXCERPT_NOT_IN_TRANSCRIPT" in _codes(result)
    # A single stray word or word fragment is not a basis for an edit either.
    for excerpt in ("salonie", "zmi", "ic do"):
        bad = _evaluate(
            multi,
            "Nic do zmiany w salonie.",
            {"operation": "delete_opening", "opening_id": "door_entry"},
            excerpt=excerpt,
        )
        assert bad.proposal.status is ProposalStatus.BLOCKED_POLICY


def test_approved_elements_direct_and_indirect(rect: Apartment, multi: Apartment) -> None:
    direct = _with_status(multi, "rooms", "room_salon", height_status=VerificationStatus.APPROVED)
    result = _evaluate(
        direct,
        "Salon ma wysokość 2,75 m.",
        {"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
    )
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY
    assert result.can_apply is False
    assert result.preview is not None and result.preview.approved_violations

    # Resizing segment_001 moves v2, which silently changes the APPROVED segment_002.
    indirect = _with_status(rect, "boundary_segments", "segment_002", status=VerificationStatus.APPROVED)
    result = _evaluate(
        indirect,
        "Ściana ma 4,20 m.",
        {
            "operation": "resize_segment",
            "segment_id": "segment_001",
            "anchor_vertex_id": "v1",
            "new_length_m": 4.2,
        },
    )
    assert result.proposal.status is ProposalStatus.BLOCKED_POLICY
    assert result.can_apply is False
    assert result.preview is not None
    assert any(violation.indirect for violation in result.preview.approved_violations)


# ---------------------------------------------------------------------------
# rejected
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_are_rejected_at_the_contract(bad: float) -> None:
    with pytest.raises(ValidationError):
        AiProposalDraft(
            operation={**DOOR_OP, "width_m": bad},
            value_origin="user_statement",
            raw_source_excerpt="drzwi są tutaj",
        )


@pytest.mark.parametrize(
    "patch",
    [
        {"width_m": True},
        {"width_m": 0},
        {"width_m": -0.9},
        {"width_m": "NaN"},
        {"width_m": "1e999"},
        {"width_m": 1e300},
        {"width_m": 10**400},
        {"distance_from_ref_m": -1},
        {"approved": True},
        {"operation": "approve_all"},
        {"operation": "delete_wall"},
        {"operation": None},
        {"opening_id": '"><script>alert(1)</script>'},
        {"opening_id": "door_entry"},
        {"expected_revision": 7},
    ],
)
def test_malformed_operations_are_rejected(multi: Apartment, patch: dict[str, Any]) -> None:
    result = _evaluate(multi, DOOR_TEXT, {**DOOR_OP, **patch})
    assert result.proposal.status is ProposalStatus.REJECTED
    assert result.proposal.proposed_operation is None
    assert result.can_apply is False
    assert result.proposal.issues


def test_geometry_error_is_rejected_with_preview(multi: Apartment) -> None:
    text = "Drzwi 2,80 m od narożnika, szerokość 90 cm, wysokość 2,05 m."
    result = _evaluate(multi, text, {**DOOR_OP, "distance_from_ref_m": 2.8})
    assert result.proposal.status is ProposalStatus.REJECTED
    assert result.preview is not None and result.preview.can_apply is False
    assert result.can_apply is False


# ---------------------------------------------------------------------------
# Revisions and stored proposals
# ---------------------------------------------------------------------------

def test_stale_revision_is_refused(multi: Apartment) -> None:
    note = _note(DOOR_TEXT)
    draft = AiProposalDraft(
        operation=DOOR_OP, value_origin="user_statement", raw_source_excerpt=DOOR_TEXT
    )
    with pytest.raises(StaleRevisionError):
        evaluate_proposal(multi, draft, note, base_revision=2, expected_revision=1)

    proposal = evaluate_proposal(multi, draft, note, base_revision=1).proposal
    assert preview_ai_proposal(multi, proposal, note, current_revision=1).can_apply is True
    with pytest.raises(StaleRevisionError):
        preview_ai_proposal(multi, proposal, note, current_revision=2)


def test_human_applies_through_existing_session_and_other_proposals_go_stale(multi: Apartment) -> None:
    session = EditSession(multi)
    note = _note(DOOR_TEXT)
    draft = AiProposalDraft(
        operation=DOOR_OP, value_origin="user_statement", raw_source_excerpt=DOOR_TEXT
    )
    proposal = evaluate_proposal(
        session.apartment, draft, note, base_revision=session.current_revision
    ).proposal
    assert session.current_revision == 0 and session.can_undo is False and session.is_dirty is False

    assert proposal.proposed_operation is not None
    preview = session.preview(proposal.proposed_operation)
    session.apply_preview(preview.preview_id)
    assert session.current_revision == 1
    with pytest.raises(StaleRevisionError):
        preview_ai_proposal(session.apartment, proposal, note, current_revision=1)


def test_stored_proposal_is_revalidated_not_trusted(multi: Apartment) -> None:
    note = _note(DOOR_TEXT)
    proposal = _evaluate(multi, DOOR_TEXT, DOOR_OP).proposal
    # The number was edited in the stored JSON after evaluation.
    data = json.loads(proposal.model_dump_json())
    data["proposed_operation"]["width_m"] = 1.4
    tampered = AiProposal.model_validate(data)
    result = preview_ai_proposal(multi, tampered, note, current_revision=0)
    assert result.can_apply is False
    assert result.proposal.status is ProposalStatus.REQUIRES_CLARIFICATION


def test_forged_ready_proposals_do_not_parse(multi: Apartment) -> None:
    good = json.loads(_evaluate(multi, DOOR_TEXT, DOOR_OP).proposal.model_dump_json())
    AiProposal.model_validate(good)

    def forged(**changes: Any) -> dict[str, Any]:
        return {**good, **changes}

    op = good["proposed_operation"]
    without_source = {k: v for k, v in op.items() if k != "source"}
    cases = [
        forged(proposed_operation={**op, "status": "approved"}),
        forged(proposed_operation={**op, "source": "laser_measurement"}),
        forged(proposed_operation=without_source),  # contract default is manual_measurement
        forged(proposed_operation=None),
        forged(expected_revision=9),
        forged(status="approved"),
        forged(status="requires_clarification"),
        forged(status="blocked_policy"),
        forged(auto_apply=True),
        forged(clarification_questions=[{"question_id": "q1", "text_pl": "Czy?"}]),
    ]
    for case in cases:
        with pytest.raises(ValidationError):
            AiProposal.model_validate(case)


def test_only_ready_proposals_can_be_previewed(multi: Apartment) -> None:
    proposal = _evaluate(multi, DOOR_TEXT, {**DOOR_OP, "status": "approved"}).proposal
    with pytest.raises(AiProposalError):
        preview_ai_proposal(multi, proposal, _note(DOOR_TEXT), current_revision=0)


def test_transcript_must_match(multi: Apartment) -> None:
    proposal = _evaluate(multi, DOOR_TEXT, DOOR_OP).proposal
    other = FieldNoteTranscript(transcript_id="note_2", text=DOOR_TEXT, origin="typed_text")
    with pytest.raises(AiProposalError):
        preview_ai_proposal(multi, proposal, other, current_revision=0)
    batch = AiProposalBatch(source_transcript_id="note_1", extractor_name="test")
    with pytest.raises(AiProposalError):
        evaluate_proposal_batch(multi, batch, other, base_revision=0)


# ---------------------------------------------------------------------------
# Transcript contract
# ---------------------------------------------------------------------------

def test_transcript_contract() -> None:
    note = FieldNoteTranscript(
        transcript_id="t1",
        text="Salon ma 3 m.",
        origin="audio",
        segments=(TranscriptSegment(start_s=0.0, end_s=1.5, text="Salon ma 3 m."),),
        source_file_sha256=SHA,
        transcription_model="faster-whisper",
        transcription_model_version="small",
    )
    assert FieldNoteTranscript.model_validate_json(note.model_dump_json()) == note
    with pytest.raises(ValidationError):
        note.text = "zmiana"  # type: ignore[misc]

    base: dict[str, Any] = {"transcript_id": "t1", "text": "abc", "origin": "typed_text"}
    bad: list[dict[str, Any]] = [
        {"origin": "audio"},  # recording without provenance
        {"origin": "audio", "source_file_sha256": SHA},
        {"origin": "audio", "source_file_sha256": "xyz", "transcription_model": "m"},
        {"confidence": 0.99},  # no invented confidence
        {"text": "   "},
        {"text": "x" * 20_001},
        {"segments": [{"start_s": 2.0, "end_s": 1.0, "text": "a"}]},
        {"segments": [{"start_s": True, "end_s": 1.0, "text": "a"}]},
        {"segments": [{"start_s": 0.0, "end_s": float("inf"), "text": "a"}]},
    ]
    for patch in bad:
        with pytest.raises(ValidationError):
            FieldNoteTranscript(**{**base, **patch})


# ---------------------------------------------------------------------------
# Public API hygiene
# ---------------------------------------------------------------------------

def test_batch_roundtrip_and_no_shapely_leak(multi: Apartment) -> None:
    batch = AiProposalBatch(
        source_transcript_id="note_1",
        extractor_name="test",
        proposals=(
            AiProposalDraft(operation=DOOR_OP, value_origin="user_statement", raw_source_excerpt=DOOR_TEXT),
            AiProposalDraft(
                operation={**DOOR_OP, "status": "approved"},
                value_origin="user_statement",
                raw_source_excerpt=DOOR_TEXT,
            ),
        ),
        clarification_questions=({"text_pl": "Które drzwi?"},),
    )
    assert AiProposalBatch.model_validate_json(batch.model_dump_json()) == batch
    result = evaluate_proposal_batch(multi, batch, _note(DOOR_TEXT), base_revision=0)
    assert [a.proposal.status.value for a in result.assessments] == ["ready_for_preview", "blocked_policy"]
    assert isinstance(result.clarification_questions[0], ClarificationQuestion)
    assert EvaluatedProposalBatch.model_validate_json(result.model_dump_json()) == result

    def walk(value: Any) -> None:
        assert not type(value).__module__.startswith("shapely")
        if isinstance(value, BaseModel):
            for name in type(value).model_fields:
                walk(getattr(value, name))
        elif isinstance(value, (tuple, list)):
            for item in value:
                walk(item)

    walk(result)


def test_draft_operation_is_deeply_immutable() -> None:
    source = {**DOOR_OP, "connects_room_ids": ["room_salon"]}
    draft = AiProposalDraft(
        operation=source, value_origin="user_statement", raw_source_excerpt="drzwi są tutaj"
    )
    source["connects_room_ids"].append("room_kuchnia")
    assert draft.operation["connects_room_ids"] == ("room_salon",)
    with pytest.raises(TypeError):
        draft.operation["status"] = "approved"  # type: ignore[index]


def test_approved_protection_still_enforced_by_engine(multi: Apartment) -> None:
    """Even a carried operation applied against changed state stops at the 004A engine."""
    proposal = _evaluate(
        multi,
        "Salon ma wysokość 2,75 m.",
        {"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
    ).proposal
    approved = _with_status(multi, "rooms", "room_salon", height_status=VerificationStatus.APPROVED)
    assert proposal.proposed_operation is not None
    with pytest.raises(ApprovedElementProtectedError):
        EditSession(approved).apply(proposal.proposed_operation)


def test_core_import_needs_no_optional_packages() -> None:
    code = (
        "import sys\n"
        "for name in ('fastapi','uvicorn','httpx','ollama','faster_whisper'):\n"
        "    sys.modules[name] = None\n"
        "import scan2plan\n"
        "assert scan2plan.evaluate_proposal and scan2plan.OllamaProposalExtractor\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
    missing = [name for name in scan2plan.__all__ if not hasattr(scan2plan, name)]
    assert missing == []
