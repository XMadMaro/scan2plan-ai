"""Integration of the whole TASK 005A pipeline plus guards that had no direct test."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from test_llm_adapter import GOOD_ENVELOPE, NOTE, _chat, _extract

from scan2plan import ai_proposals
from scan2plan.ai_proposals import (
    MAX_JSON_DEPTH,
    MAX_JSON_ITEMS,
    AiProposal,
    AiProposalBatch,
    AiProposalDraft,
    HistoricalDeclarationDraft,
    ProposalAssessment,
    ProposalStatus,
    evaluate_proposal,
    evaluate_proposal_batch,
    preview_ai_proposal,
)
from scan2plan.edit_history import EditSession
from scan2plan.edit_operations import StaleRevisionError
from scan2plan.geometry import GeometryError
from scan2plan.llm_adapter import OllamaProposalExtractor
from scan2plan.models import Apartment, MeasurementSource, VerificationStatus
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def multi() -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apartment is not None
    return apartment


def _draft(operation: dict[str, Any] | None = None) -> AiProposalDraft:
    return AiProposalDraft(
        operation=operation or GOOD_ENVELOPE["proposals"][0]["operation"],
        value_origin="user_statement",
        raw_source_excerpt=NOTE.text,
    )


def test_note_to_saved_file_and_undo(multi: Apartment, tmp_path: Path) -> None:
    """HTTP adapter -> validator -> stored JSON -> preview -> human apply -> file -> undo."""
    before = multi.model_dump_json()
    session = EditSession(multi)

    batch, _ = _extract(session.apartment, lambda _: _chat(json.dumps(GOOD_ENVELOPE)))
    result = evaluate_proposal_batch(
        session.apartment, batch, NOTE, base_revision=session.current_revision
    )
    # The proposal survives being written to and read from a separate JSON file.
    stored = tmp_path / "proposal.json"
    stored.write_text(result.assessments[0].proposal.model_dump_json(), encoding="utf-8")
    proposal = AiProposal.model_validate_json(stored.read_text(encoding="utf-8"))
    assert preview_ai_proposal(session.apartment, proposal, NOTE, current_revision=0).can_apply

    # Nothing has changed until a person applies the preview.
    assert session.apartment.model_dump_json() == before and session.current_revision == 0
    assert proposal.proposed_operation is not None
    session.apply_preview(session.preview(proposal.proposed_operation).preview_id)

    saved = tmp_path / "apartment.json"
    saved.write_text(session.apartment.model_dump_json(), encoding="utf-8")
    reloaded, report = load_and_validate_json(saved)
    assert report.is_valid and reloaded == session.apartment
    room = next(room for room in reloaded.rooms if room.id == "room_salon")
    assert room.height_m == 2.75
    assert room.height_source is MeasurementSource.USER_STATEMENT
    assert room.height_status is VerificationStatus.UNVERIFIED

    session.undo()
    assert session.apartment.model_dump_json() == before
    assert multi.model_dump_json() == before


def test_stale_batch_is_refused_as_a_whole(multi: Apartment) -> None:
    batch = AiProposalBatch(
        source_transcript_id=NOTE.transcript_id, extractor_name="test", proposals=(_draft(),)
    )
    with pytest.raises(StaleRevisionError):
        evaluate_proposal_batch(multi, batch, NOTE, base_revision=2, expected_revision=1)
    ok = evaluate_proposal_batch(multi, batch, NOTE, base_revision=2, expected_revision=2)
    assert ok.base_revision == 2 and ok.assessments[0].can_apply


def test_invented_historical_quote_is_dropped_and_reported(multi: Apartment) -> None:
    batch = AiProposalBatch(
        source_transcript_id=NOTE.transcript_id,
        extractor_name="test",
        historical_declarations=(
            HistoricalDeclarationDraft(raw_source_excerpt="Tu była ściana.", subject="wall"),
            HistoricalDeclarationDraft(raw_source_excerpt=NOTE.text, subject="room"),
        ),
    )
    result = evaluate_proposal_batch(multi, batch, NOTE, base_revision=0)
    assert [item.raw_source_excerpt for item in result.historical_declarations] == [NOTE.text]
    assert [issue.code for issue in result.issues] == ["SOURCE_EXCERPT_NOT_IN_TRANSCRIPT"]


def test_can_apply_cannot_be_forged(multi: Apartment) -> None:
    good = evaluate_proposal(multi, _draft(), NOTE, base_revision=0)
    assert good.can_apply
    for forged in (
        {"proposal": good.proposal, "preview": None, "can_apply": True},
        {"proposal": good.proposal, "preview": good.preview, "can_apply": False},
    ):
        with pytest.raises(ValidationError):
            ProposalAssessment(**forged)


def test_model_output_size_and_type_limits() -> None:
    nested: Any = 1
    for _ in range(MAX_JSON_DEPTH + 2):
        nested = [nested]
    for operation in (
        {"x": nested},
        {f"k{i}": i for i in range(MAX_JSON_ITEMS + 1)},
        {"x": {1: "non-text key"}},
        {"x": {"set"}},
    ):
        with pytest.raises(ValidationError):
            AiProposalDraft(operation=operation, value_origin="user_statement", raw_source_excerpt="x")
    # Enum members are stored as their plain JSON value.
    assert _draft({"status": VerificationStatus.UNVERIFIED}).operation["status"] == "unverified"


def test_preview_crash_becomes_a_rejection(multi: Apartment, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise GeometryError("internal detail")

    monkeypatch.setattr(ai_proposals, "preview_operation", broken)
    result = evaluate_proposal(multi, _draft(), NOTE, base_revision=0)
    assert result.proposal.status is ProposalStatus.REJECTED and not result.can_apply
    assert [issue.code for issue in result.proposal.issues] == ["PREVIEW_FAILED"]
    assert "internal detail" not in result.model_dump_json()


@pytest.mark.parametrize(
    "limits",
    [{"timeout_s": 0}, {"timeout_s": float("nan")}, {"timeout_s": True}, {"num_ctx": 0}, {"max_response_bytes": 1.5}],
)
def test_adapter_rejects_bad_limits(limits: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        OllamaProposalExtractor(model="m", **limits)
