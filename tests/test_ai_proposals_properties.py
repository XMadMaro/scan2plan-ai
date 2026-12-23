"""Property-based tests (Hypothesis) for TASK 005A AI proposal contracts and validator."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.ai_proposals import (
    AiProposal,
    AiProposalDraft,
    FieldNoteTranscript,
    HistoricalDeclaration,
    ProposalStatus,
    evaluate_proposal,
    preview_ai_proposal,
)
from scan2plan.models import Apartment
from scan2plan.validation import load_and_validate_json

_APARTMENT, _ = load_and_validate_json(
    Path(__file__).resolve().parent.parent / "examples" / "apartment_multi_room.json"
)
assert _APARTMENT is not None
APARTMENT: Apartment = _APARTMENT
SNAPSHOT = APARTMENT.model_dump_json()

IDS = st.sampled_from(
    [e.id for e in (*APARTMENT.vertices, *APARTMENT.boundary_segments, *APARTMENT.rooms, *APARTMENT.walls, *APARTMENT.openings)]
    + ["ghost", ""]
)
STATUSES = st.sampled_from(["approved", "measured", "cross_checked", "unverified", "estimated", "unknown", "rejected", "x"])
SOURCES = st.sampled_from(["user_statement", "ai_estimation", "laser_measurement", "manual_measurement", "calculated", "x"])
NUMBERS = st.one_of(
    st.floats(min_value=-20, max_value=20, allow_nan=False).map(lambda v: round(v, 2)),
    st.sampled_from([1.2, 0.9, 2.05, 1e300, -1e300, 10**400]),
    st.booleans(),
    st.none(),
)
TEXT = "Wymiary to 1,20 m oraz 90 cm i 2,05 m, przesuń o 0,10 m."

FIELD_VALUES: dict[str, st.SearchStrategy[Any]] = {
    **{
        name: IDS
        for name in (
            "vertex_id", "segment_id", "anchor_vertex_id", "wall_id", "primary_segment_id",
            "room_id", "opening_id", "reference_vertex_id", "target_id",
        )
    },
    **{
        name: NUMBERS
        for name in (
            "new_x", "new_y", "new_length_m", "dx_m", "dy_m", "normal_offset_m", "height_m",
            "thickness_m", "width_m", "distance_from_ref_m", "sill_height_m", "uncertainty_m",
            "height_uncertainty_m",
        )
    },
    "status": STATUSES,
    "height_status": STATUSES,
    "new_status": STATUSES,
    "source": SOURCES,
    "height_source": SOURCES,
    "structural_type": st.sampled_from(["unknown", "partition", "load_bearing", "other"]),
    "target_kind": st.sampled_from(["vertex", "segment", "wall", "opening", "room_height"]),
    "opening_type": st.sampled_from(["door", "window", "passage"]),
    "name": st.text(st.characters(exclude_categories=["C"]), max_size=8),
}
RELEVANT: dict[str, list[str]] = {
    "move_vertex": ["vertex_id", "new_x", "new_y", "source", "status"],
    "resize_segment": ["segment_id", "anchor_vertex_id", "new_length_m", "source", "status"],
    "move_coupled_wall_end": ["wall_id", "primary_segment_id", "anchor_vertex_id", "new_length_m", "status"],
    "translate_wall_rigid": ["wall_id", "dx_m", "dy_m", "normal_offset_m", "source", "status"],
    "update_room": ["room_id", "name", "height_m", "height_source", "height_status", "height_uncertainty_m"],
    "update_segment": ["segment_id", "structural_type", "thickness_m", "source", "status", "uncertainty_m"],
    "update_wall": ["wall_id", "structural_type", "thickness_m", "source", "status", "uncertainty_m"],
    "add_opening": [
        "opening_id", "opening_type", "segment_id", "reference_vertex_id", "distance_from_ref_m",
        "width_m", "height_m", "source", "status",
    ],
    "update_opening": ["opening_id", "reference_vertex_id", "distance_from_ref_m", "width_m", "sill_height_m", "status"],
    "delete_opening": ["opening_id"],
    "set_verification_status": ["target_kind", "target_id", "new_status"],
}


@st.composite
def operations(draw: st.DrawFn) -> dict[str, Any]:
    kind = draw(st.sampled_from(sorted(RELEVANT)))
    payload: dict[str, Any] = {"operation": kind}
    for name in RELEVANT[kind]:
        if draw(st.integers(0, 4)) > 0:
            payload[name] = draw(FIELD_VALUES[name])
    return payload


@settings(max_examples=300, deadline=None)
@given(
    operation=operations(),
    origin=st.sampled_from(["user_statement", "ai_estimation"]),
    revision=st.integers(0, 50),
)
def test_validator_invariants_hold_for_arbitrary_model_output(
    operation: dict[str, Any], origin: str, revision: int
) -> None:
    note = FieldNoteTranscript(transcript_id="n", text=TEXT, origin="typed_text")
    draft = AiProposalDraft(operation=operation, value_origin=origin, raw_source_excerpt=TEXT)
    assert AiProposalDraft.model_validate_json(draft.model_dump_json()) == draft

    result = evaluate_proposal(APARTMENT, draft, note, base_revision=revision)
    proposal = result.proposal

    assert APARTMENT.model_dump_json() == SNAPSHOT
    assert AiProposal.model_validate_json(proposal.model_dump_json()) == proposal
    assert result.can_apply == (proposal.status is ProposalStatus.READY_FOR_PREVIEW)
    if result.can_apply:
        assert result.preview is not None and result.preview.can_apply
    if proposal.proposed_operation is not None:
        dumped = proposal.proposed_operation.model_dump(mode="json")
        for key in ("status", "height_status", "new_status"):
            assert dumped.get(key) not in ("approved", "measured", "cross_checked")
        for key in ("source", "height_source"):
            assert dumped.get(key) in (None, "user_statement", "ai_estimation")
        assert dumped["expected_revision"] == revision
    if proposal.status is ProposalStatus.READY_FOR_PREVIEW:
        again = preview_ai_proposal(APARTMENT, proposal, note, current_revision=revision)
        assert again.proposal.proposed_operation == proposal.proposed_operation
        assert again.can_apply


@settings(max_examples=60, deadline=None)
@given(
    excerpt=st.text(min_size=1, max_size=200).filter(lambda s: bool(s.strip())),
    subject=st.sampled_from(["wall", "opening", "room", "other"]),
    element=st.none() | st.text(min_size=1, max_size=20).filter(lambda s: bool(s.strip())),
)
def test_historical_declaration_json_roundtrip(excerpt: str, subject: str, element: str | None) -> None:
    declaration = HistoricalDeclaration(
        declaration_id="h1",
        source_transcript_id="n",
        raw_source_excerpt=excerpt,
        subject=subject,
        referenced_element_id=element,
    )
    assert HistoricalDeclaration.model_validate_json(declaration.model_dump_json()) == declaration
    assert declaration.status == "unverified" and declaration.source == "user_statement"


@settings(max_examples=100, deadline=None)
@given(centimetres=st.integers(min_value=210, max_value=400), style=st.sampled_from(["m", "cm", "mm"]))
def test_spoken_units_ground_the_same_value(centimetres: int, style: str) -> None:
    spoken = {
        "m": f"{centimetres // 100},{centimetres % 100:02d} m",
        "cm": f"{centimetres} cm",
        "mm": f"{centimetres}0 mm",
    }[style]
    text = f"Salon ma wysokość {spoken}."
    note = FieldNoteTranscript(transcript_id="n", text=text, origin="typed_text")

    def status_for(height: float) -> ProposalStatus:
        draft = AiProposalDraft(
            operation={"operation": "update_room", "room_id": "room_salon", "height_m": height},
            value_origin="user_statement",
            raw_source_excerpt=text,
        )
        return evaluate_proposal(APARTMENT, draft, note, base_revision=0).proposal.status

    literal = float(f"{centimetres // 100}.{centimetres % 100:02d}")
    # window_salon tops out at 2.35 m, so lower ceilings are legitimately rejected by geometry.
    expected = ProposalStatus.READY_FOR_PREVIEW if centimetres >= 235 else ProposalStatus.REJECTED
    assert status_for(literal) is expected
    assert status_for(literal + 0.01) is ProposalStatus.REQUIRES_CLARIFICATION
