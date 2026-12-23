"""AI proposal contracts and the deterministic semantic validator (v0.5 – TASK 005A).

Trust model:
- Everything in ``AiProposalBatch`` / ``AiProposalDraft`` is untrusted output of a language model.
- ``evaluate_proposal`` is the only way to turn a draft into an ``AiProposal``; its verdict is
  computed by plain Python and never by the model.
- Nothing in this module applies, saves, or approves anything. A proposal that is
  ``ready_for_preview`` carries a typed operation from ``edit_operations.py`` which a human may
  preview and apply through the existing ``EditSession``.

Policy enforced here on top of the 004A engine (which would accept some of it from a human):
- no ``approved`` / ``measured`` / ``cross_checked`` status and no unlocking of APPROVED elements,
- provenance limited to ``user_statement`` or ``ai_estimation``,
- no change of ``structural_type``,
- every dimension must be literally present in the quoted statement.
"""

from __future__ import annotations

import math
import re
import unicodedata
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationError,
    model_validator,
)

from scan2plan.edit_operations import (
    EditImpactPreview,
    EditOperation,
    NonNegativeFiniteFloat,
    RevisionInt,
    StaleRevisionError,
    parse_edit_operation,
)
from scan2plan.editor import preview_operation
from scan2plan.geometry import format_pl_number
from scan2plan.models import (
    Apartment,
    MeasurementSource,
    NonBlankStr,
    Room,
    StructuralType,
    VerificationStatus,
)

MAX_TRANSCRIPT_CHARS: int = 20_000
MAX_TRANSCRIPT_SEGMENTS: int = 5_000
MAX_EXCERPT_CHARS: int = 2_000
MAX_BATCH_ITEMS: int = 20
MAX_QUESTIONS: int = 10
MAX_JSON_DEPTH: int = 6
MAX_JSON_ITEMS: int = 64
MAX_JSON_STRING_CHARS: int = 500
GROUNDING_TOLERANCE_M: float = 1e-6
MAX_ABS_LENGTH_M: float = 1_000.0  # far beyond any apartment; larger values are garbage

AI_FORBIDDEN_STATUSES = frozenset({"approved", "measured", "cross_checked"})
AI_ALLOWED_SOURCES = frozenset({"user_statement", "ai_estimation"})
_MEASURED_STATUSES = frozenset({VerificationStatus.MEASURED, VerificationStatus.CROSS_CHECKED})

ValueOrigin = Literal["user_statement", "ai_estimation"]


class AiProposalError(ValueError):
    """Raised when a proposal, batch, or transcript is used inconsistently by the caller."""


# ---------------------------------------------------------------------------
# Untrusted JSON payload (deeply immutable)
# ---------------------------------------------------------------------------

def _freeze_json(value: Any, depth: int = 0) -> Any:
    if depth > MAX_JSON_DEPTH:
        raise ValueError("Zbyt głęboko zagnieżdżona struktura JSON w propozycji AI.")
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str):
        # Categories "C*": control, bidirectional override, and surrogate characters.
        if len(value) > MAX_JSON_STRING_CHARS or any(unicodedata.category(c)[0] == "C" for c in value):
            raise ValueError("Propozycja AI zawiera zbyt długi tekst lub niedozwolone znaki sterujące.")
        return value
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Propozycja AI zawiera liczbę nieskończoną lub NaN.")
        return value
    if isinstance(value, (Mapping, list, tuple)) and len(value) > MAX_JSON_ITEMS:
        raise ValueError("Propozycja AI zawiera zbyt wiele pól.")
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Klucze propozycji AI muszą być tekstem.")
        return MappingProxyType({key: _freeze_json(item, depth + 1) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item, depth + 1) for item in value)
    raise ValueError(f"Nieobsługiwany typ danych w propozycji AI: {type(value).__name__}.")


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


FrozenJsonObject = Annotated[
    Mapping[str, Any],
    AfterValidator(_freeze_json),
    PlainSerializer(_thaw_json, return_type=dict[str, Any]),
]
ExcerptStr = Annotated[NonBlankStr, Field(max_length=MAX_EXCERPT_CHARS)]
ShortStr = Annotated[NonBlankStr, Field(max_length=500)]
IdStr = Annotated[NonBlankStr, Field(max_length=200)]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


# ---------------------------------------------------------------------------
# Transcript
# ---------------------------------------------------------------------------

class TranscriptSegment(_Contract):
    """Time-stamped fragment of a transcript."""

    start_s: NonNegativeFiniteFloat
    end_s: NonNegativeFiniteFloat
    text: str = Field(max_length=MAX_TRANSCRIPT_CHARS)

    @model_validator(mode="after")
    def _check_order(self) -> TranscriptSegment:
        if self.end_s < self.start_s:
            raise ValueError("Koniec fragmentu transkrypcji nie może poprzedzać jego początku.")
        return self


class FieldNoteTranscript(_Contract):
    """Text of a field note. Untrusted data; deliberately has no confidence field."""

    transcript_id: IdStr
    text: NonBlankStr = Field(max_length=MAX_TRANSCRIPT_CHARS)
    origin: Literal["audio", "video", "typed_text"]
    language: NonBlankStr = Field(default="pl", max_length=35)
    segments: tuple[TranscriptSegment, ...] = Field(default=(), max_length=MAX_TRANSCRIPT_SEGMENTS)
    source_file_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    transcription_model: ShortStr | None = None
    transcription_model_version: ShortStr | None = None

    @model_validator(mode="after")
    def _check_recording_provenance(self) -> FieldNoteTranscript:
        if self.origin != "typed_text" and (
            self.source_file_sha256 is None or self.transcription_model is None
        ):
            raise ValueError(
                "Transkrypcja nagrania wymaga skrótu SHA-256 pliku źródłowego i nazwy modelu transkrypcji."
            )
        return self


# ---------------------------------------------------------------------------
# Drafts: untrusted model output
# ---------------------------------------------------------------------------

class ClarificationQuestionDraft(_Contract):
    """Question suggested by the language model."""

    text_pl: ShortStr
    element_id: IdStr | None = None
    missing_field: IdStr | None = None


class AiProposalDraft(_Contract):
    """Unverified edit suggestion. ``operation`` stays raw so that gaps can become questions."""

    operation: FrozenJsonObject
    value_origin: ValueOrigin
    raw_source_excerpt: ExcerptStr
    referenced_element_id: IdStr | None = None
    clarification_questions: tuple[ClarificationQuestionDraft, ...] = Field(
        default=(), max_length=MAX_QUESTIONS
    )


HistoricalSubject = Literal["wall", "opening", "room", "other"]


class HistoricalDeclarationDraft(_Contract):
    """Unverified statement about a past state, as extracted by the language model."""

    raw_source_excerpt: ExcerptStr
    subject: HistoricalSubject
    referenced_element_id: IdStr | None = None


class AiProposalBatch(_Contract):
    """Untrusted result of a ``ProposalExtractor``; must go through ``evaluate_proposal_batch``."""

    source_transcript_id: IdStr
    extractor_name: ShortStr
    extractor_model: ShortStr | None = None
    proposals: tuple[AiProposalDraft, ...] = Field(default=(), max_length=MAX_BATCH_ITEMS)
    historical_declarations: tuple[HistoricalDeclarationDraft, ...] = Field(
        default=(), max_length=MAX_BATCH_ITEMS
    )
    clarification_questions: tuple[ClarificationQuestionDraft, ...] = Field(
        default=(), max_length=MAX_QUESTIONS
    )


# ---------------------------------------------------------------------------
# Evaluated contracts
# ---------------------------------------------------------------------------

class ProposalStatus(str, Enum):
    """Verdict of the deterministic validator (there is intentionally no approved/applied state)."""

    READY_FOR_PREVIEW = "ready_for_preview"
    REQUIRES_CLARIFICATION = "requires_clarification"
    BLOCKED_POLICY = "blocked_policy"
    REJECTED = "rejected"


class ClarificationQuestion(_Contract):
    """Question to the user, in Polish, tied to a missing or ambiguous field."""

    question_id: IdStr
    text_pl: NonBlankStr
    element_id: str | None = None
    missing_field: str | None = None


class ProposalIssue(_Contract):
    """Machine-readable reason why a proposal is not ready."""

    code: NonBlankStr
    message_pl: NonBlankStr
    affected_element_id: str | None = None


class HistoricalDeclaration(_Contract):
    """Record of what the user said about the past. Never a basis for changing current geometry."""

    declaration_id: IdStr
    source_transcript_id: IdStr
    raw_source_excerpt: ExcerptStr
    subject: HistoricalSubject
    referenced_element_id: IdStr | None = None
    source: Literal["user_statement"] = "user_statement"
    status: Literal["unverified"] = "unverified"
    warnings: tuple[str, ...] = ()


class AiProposal(_Contract):
    """Evaluated proposal.

    The contract itself refuses forbidden statuses and sources, so a hand-edited JSON file cannot
    smuggle them in. ``status`` is still only a record: always re-evaluate a stored proposal with
    ``preview_ai_proposal`` before showing it.
    """

    proposal_id: IdStr
    source_transcript_id: IdStr
    expected_revision: RevisionInt
    status: ProposalStatus
    value_origin: ValueOrigin
    raw_source_excerpt: ExcerptStr
    referenced_element_id: IdStr | None = None
    proposed_operation: EditOperation | None = None
    clarification_questions: tuple[ClarificationQuestion, ...] = ()
    issues: tuple[ProposalIssue, ...] = ()
    warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check_consistency(self) -> AiProposal:
        operation = self.proposed_operation
        if operation is not None:
            violations = _status_and_source_violations(operation.model_dump(mode="json"))
            if violations:
                raise ValueError(violations[0].message_pl)
            if operation.expected_revision != self.expected_revision:
                raise ValueError("Rewizja operacji nie zgadza się z rewizją propozycji AI.")
        if self.status is ProposalStatus.READY_FOR_PREVIEW:
            if operation is None or self.clarification_questions or self.issues:
                raise ValueError("Propozycja gotowa do podglądu wymaga kompletnej operacji bez zastrzeżeń.")
        elif self.status is ProposalStatus.REQUIRES_CLARIFICATION:
            if not self.clarification_questions:
                raise ValueError("Propozycja wymagająca doprecyzowania musi zawierać pytanie.")
        elif operation is not None or not self.issues:
            raise ValueError("Zablokowana lub odrzucona propozycja nie może zawierać operacji i wymaga powodu.")
        return self


class ProposalAssessment(_Contract):
    """Proposal together with the dry-run preview that justified its verdict."""

    proposal: AiProposal
    preview: EditImpactPreview | None = None
    can_apply: bool = False

    @model_validator(mode="after")
    def _check_can_apply(self) -> ProposalAssessment:
        ready = self.proposal.status is ProposalStatus.READY_FOR_PREVIEW
        if self.can_apply != (ready and self.preview is not None and self.preview.can_apply):
            raise ValueError("Pole can_apply musi wynikać ze statusu propozycji i podglądu operacji.")
        return self


class EvaluatedProposalBatch(_Contract):
    """Deterministic verdicts for one transcript against one model revision."""

    source_transcript_id: IdStr
    base_revision: RevisionInt
    extractor_name: ShortStr
    extractor_model: ShortStr | None = None
    assessments: tuple[ProposalAssessment, ...] = ()
    historical_declarations: tuple[HistoricalDeclaration, ...] = ()
    clarification_questions: tuple[ClarificationQuestion, ...] = ()
    issues: tuple[ProposalIssue, ...] = ()


# ---------------------------------------------------------------------------
# Policy tables
# ---------------------------------------------------------------------------

_STATUS_FIELDS = ("status", "height_status", "new_status")
_SOURCE_FIELDS = ("source", "height_source")

_ID_FIELD_KINDS: dict[str, str] = {
    "vertex_id": "vertex",
    "anchor_vertex_id": "vertex",
    "reference_vertex_id": "vertex",
    "segment_id": "segment",
    "primary_segment_id": "segment",
    "wall_id": "wall",
    "room_id": "room",
    "opening_id": "opening",
}
_TARGET_KINDS: dict[str, str] = {
    "vertex": "vertex",
    "segment": "segment",
    "wall": "wall",
    "opening": "opening",
    "room_height": "room",
}

_COORDINATE_FIELDS = frozenset({"new_x", "new_y"})
_DISPLACEMENT_FIELDS = frozenset({"dx_m", "dy_m", "normal_offset_m"})
_GEOMETRY_FIELDS = _COORDINATE_FIELDS | _DISPLACEMENT_FIELDS | {"new_length_m"}
_DIMENSION_FIELDS = frozenset(
    {
        "height_m",
        "thickness_m",
        "distance_from_ref_m",
        "width_m",
        "sill_height_m",
        "uncertainty_m",
        "height_uncertainty_m",
    }
)
# Optional dimensions of a new opening: a guess is dropped and the value stays unknown.
_OPTIONAL_OPENING_FIELDS = ("height_m", "sill_height_m")
# Fields whose change makes the element's source/status describe the new statement.
_PROVENANCE_FIELDS = _GEOMETRY_FIELDS | _DIMENSION_FIELDS | {"segment_id", "reference_vertex_id"}

_FIELD_LABELS: dict[str, str] = {
    "new_x": "współrzędna X",
    "new_y": "współrzędna Y",
    "new_length_m": "długość",
    "dx_m": "przesunięcie w osi X",
    "dy_m": "przesunięcie w osi Y",
    "normal_offset_m": "przesunięcie prostopadłe ściany",
    "height_m": "wysokość",
    "thickness_m": "grubość",
    "distance_from_ref_m": "odległość otworu od narożnika",
    "width_m": "szerokość otworu",
    "sill_height_m": "wysokość parapetu",
    "uncertainty_m": "niepewność pomiaru",
    "height_uncertainty_m": "niepewność wysokości",
}
_MISSING_FIELD_QUESTIONS: dict[str, str] = {
    "reference_vertex_id": "Od którego narożnika odcinka liczona jest odległość otworu?",
    "anchor_vertex_id": "Który narożnik odcinka ma pozostać nieruchomy?",
    "vertex_id": "Którego narożnika dotyczy zmiana?",
    "segment_id": "Którego odcinka ściany dotyczy zmiana?",
    "primary_segment_id": "Którego lica ściany dotyczy podana długość?",
    "wall_id": "Której ściany dotyczy zmiana?",
    "room_id": "Którego pomieszczenia dotyczy zmiana?",
    "opening_id": "Którego otworu (drzwi, okna, przejścia) dotyczy zmiana?",
    "opening_type": "Czy chodzi o drzwi, okno czy przejście?",
    "target_id": "Którego elementu dotyczy zmiana statusu?",
    "target_kind": "Jakiego rodzaju elementu dotyczy zmiana statusu?",
    "new_status": "Jaki status ma otrzymać element?",
    "connects_room_ids": "Które pomieszczenia łączy ten otwór?",
}

# Matched against text without Polish diacritics, which typed notes often lack. A false alarm only
# costs a question, a miss could present a past state as a change.
_HISTORICAL_RE = re.compile(
    r"\b(?:kiedys|dawniej|niegdys|pierwotnie|wczesniej|poprzednio|usun(?:al|el)\w*|usuniet\w*"
    r"|wyburz(?:yl|on)\w*|zburz(?:yl|on)\w*|rozebra[nl]\w*|zamurowa[nl]\w*|zlikwidowa[nl]\w*"
    r"|(?:tu|tutaj|tam|w tym miejscu)\s+(?:byl|stal)[aoy]?\b"
    r"|(?:byl|stal)[aoy]?\s+(?:\w+\s+){0,3}(?:tu|tutaj|tam|w tym miejscu)\b"
    r"|juz\s+nie\s+ma\b|nie\s+ma\s+juz\b)"
)
_WITHOUT_DIACRITICS = str.maketrans("ąćęłńóśźż", "acelnoszz")
_SENTENCE_END_RE = re.compile(r"[.!?;]\s")
_NEW_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


# ---------------------------------------------------------------------------
# Lengths spoken in the quoted statement
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _SpokenLength:
    metres: float
    relative: bool
    unit_given: bool
    start: int
    end: int


_UNIT = r"(?:mm|milimetr\w*|cm|centymetr\w*|m|metr\w*)\b"
_LENGTH_RE = re.compile(
    rf"(?<![\w.,])(?P<sign>[-−+]\s?)?(?P<num>[0-9]+(?:[.,][0-9]+)?)(?![.,]?\d)(?:\s*(?P<unit>{_UNIT}))?",
    re.IGNORECASE,
)
_NOT_A_LENGTH_RE = re.compile(
    r"\s*(?:m[2²3³]|m\s?kw|%|°|zł|kg|kwadrat|sześcien|stopni|procent)", re.IGNORECASE
)
_RELATIVE_RE = re.compile(r"\bo\s+(?:(?:około|ok\.|jakieś|dokładnie|kolejne|dodatkowe)\s+)?$", re.IGNORECASE)
_BY_RE = re.compile(r"\s*(?:x|×|na)\s*", re.IGNORECASE)


def _unit_scale(unit: str) -> float:
    lowered = unit.lower()
    if lowered.startswith(("mm", "mili")):
        return 1000.0
    if lowered.startswith("c"):
        return 100.0
    return 1.0


def _spoken_lengths(text: str) -> list[_SpokenLength]:
    """Find lengths written with digits. Never guesses the unit of a bare integer."""
    matches = list(_LENGTH_RE.finditer(text))
    units: list[str | None] = [m.group("unit") for m in matches]
    # "90 x 205 cm": the unit applies to both numbers.
    for i in range(len(matches) - 2, -1, -1):
        between = text[matches[i].end() : matches[i + 1].start()]
        if units[i] is None and units[i + 1] is not None and _BY_RE.fullmatch(between):
            units[i] = units[i + 1]

    lengths: list[_SpokenLength] = []
    skip_next = False
    for i, match in enumerate(matches):
        if skip_next:
            skip_next = False
            continue
        if _NOT_A_LENGTH_RE.match(text, match.end()):
            continue
        raw = match.group("num")
        unit = units[i]
        has_decimals = "," in raw or "." in raw
        if unit is None and not has_decimals:
            continue
        value = float(raw.replace(",", ".")) / _unit_scale(unit or "m")
        end = match.end()

        # "2 m 70 cm" and "2 metry 70"
        if unit is not None and _unit_scale(unit) == 1.0 and not has_decimals and i + 1 < len(matches):
            following = matches[i + 1]
            tail = following.group("num")
            adjacent = text[match.end() : following.start()].isspace() and not following.group("sign")
            centimetres = (units[i + 1] is None and len(tail) == 2) or (
                units[i + 1] is not None and _unit_scale(units[i + 1] or "") == 100.0 and len(tail) <= 2
            )
            if (
                adjacent
                and centimetres
                and tail.isdigit()
                and not _NOT_A_LENGTH_RE.match(text, following.end())
            ):
                value += int(tail) / 100.0
                end = following.end()
                skip_next = True

        sign = (match.group("sign") or "").strip()
        lengths.append(
            _SpokenLength(
                metres=-value if sign in ("-", "−") else value,
                relative=_RELATIVE_RE.search(text[: match.start()]) is not None,
                unit_given=unit is not None,
                start=match.start("num"),
                end=end,
            )
        )
    return lengths


def _find_spoken(field: str, value: float, spoken: list[_SpokenLength]) -> _SpokenLength | None:
    has_relative = any(item.relative for item in spoken)
    for item in spoken:
        if field in _DISPLACEMENT_FIELDS:
            if has_relative and not item.relative:
                continue
            # Direction is an interpretation shown in the preview, unless the statement has a minus.
            matches = not (item.metres < 0 < value) and abs(abs(item.metres) - abs(value)) <= GROUNDING_TOLERANCE_M
        else:
            matches = not item.relative and abs(item.metres - value) <= GROUNDING_TOLERANCE_M
        if matches:
            return item
    return None


# ---------------------------------------------------------------------------
# Validator helpers
# ---------------------------------------------------------------------------

def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


class _Quote:
    """Places where an excerpt occurs in the transcript.

    Everything is read from the transcript around the quote, not from the quote itself: a model
    that cuts "12,5 m" down to "5 m" or drops the leading "kiedyś" must not change its meaning.
    """

    def __init__(self, excerpt: str, transcript: FieldNoteTranscript) -> None:
        self._text = _normalize_text(transcript.text)
        needle = _normalize_text(excerpt)
        self._spans: list[tuple[int, int]] = []
        # A single word is not a basis for a change.
        if len(re.findall(r"\w+", needle)) >= 2:
            pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
            self._spans = [match.span() for match in re.finditer(pattern, self._text)]

    def __bool__(self) -> bool:
        return bool(self._spans)

    def spoken_lengths(self) -> list[_SpokenLength]:
        """Lengths that lie entirely inside the quote."""
        return [
            item
            for item in _spoken_lengths(self._text)
            if any(start <= item.start and item.end <= end for start, end in self._spans)
        ]

    def is_historical(self) -> bool:
        """True when a sentence touched by the quote describes a past state."""
        for start, end in self._spans:
            before = [match.end() for match in _SENTENCE_END_RE.finditer(self._text, 0, start)]
            after = _SENTENCE_END_RE.search(self._text, max(end - 1, start))
            sentence = self._text[before[-1] if before else 0 : after.start() if after else len(self._text)]
            if _HISTORICAL_RE.search(sentence.translate(_WITHOUT_DIACRITICS)):
                return True
        return False


def _status_and_source_violations(payload: Mapping[str, Any]) -> list[ProposalIssue]:
    issues: list[ProposalIssue] = []
    for name in _STATUS_FIELDS:
        value = payload.get(name)
        if isinstance(value, str) and value.strip().casefold() in AI_FORBIDDEN_STATUSES:
            issues.append(
                ProposalIssue(
                    code="FORBIDDEN_STATUS",
                    message_pl=(
                        f"Propozycja AI nie może nadać statusu '{value.strip().casefold()}'. "
                        f"Status nadaje wyłącznie użytkownik."
                    ),
                )
            )
    for name in _SOURCE_FIELDS:
        value = payload.get(name)
        if isinstance(value, str) and value.strip().casefold() not in AI_ALLOWED_SOURCES:
            issues.append(
                ProposalIssue(
                    code="FORBIDDEN_SOURCE",
                    message_pl=(
                        "Propozycja AI może wskazać jako źródło wyłącznie wypowiedź użytkownika "
                        "(user_statement) lub szacunek AI (ai_estimation)."
                    ),
                )
            )
    return issues


class _ModelIndex:
    """Lookup of element IDs by kind."""

    def __init__(self, apartment: Apartment) -> None:
        self.by_kind: dict[str, dict[str, Any]] = {
            "vertex": {e.id: e for e in apartment.vertices},
            "segment": {e.id: e for e in apartment.boundary_segments},
            "wall": {e.id: e for e in apartment.walls},
            "room": {e.id: e for e in apartment.rooms},
            "opening": {e.id: e for e in apartment.openings},
        }

    def get(self, kind: str, element_id: Any) -> Any | None:
        return self.by_kind[kind].get(element_id) if isinstance(element_id, str) else None

    def contains(self, element_id: str | None) -> bool:
        return any(element_id in items for items in self.by_kind.values())

    def segment_has_vertex(self, segment_id: Any, vertex_id: Any) -> bool:
        segment = self.get("segment", segment_id)
        return segment is not None and vertex_id in (segment.start_vertex_id, segment.end_vertex_id)


def _model_policy_violations(payload: Mapping[str, Any], index: _ModelIndex) -> list[ProposalIssue]:
    """Policy that depends on the current model: structural type and APPROVED unlocking."""
    issues: list[ProposalIssue] = []
    kind = payload.get("operation")
    new_type = payload.get("structural_type")
    if isinstance(new_type, str):
        target_kind = "segment" if kind == "update_segment" else "wall"
        target_id = payload.get(f"{target_kind}_id")
        target = index.get(target_kind, target_id)
        current = target.structural_type if target is not None else StructuralType.UNKNOWN
        if new_type.strip().casefold() != current.value:
            issues.append(
                ProposalIssue(
                    code="STRUCTURAL_TYPE_REQUIRES_SPECIALIST",
                    message_pl=(
                        "Funkcji konstrukcyjnej ściany nie można zmienić na podstawie wypowiedzi ani AI. "
                        "Wymagana jest weryfikacja przez uprawnionego konstruktora i ręczna zmiana w edytorze."
                    ),
                    affected_element_id=target.id if target is not None else None,
                )
            )
    if kind == "set_verification_status":
        target_kind = _TARGET_KINDS.get(str(payload.get("target_kind")), "")
        target = index.get(target_kind, payload.get("target_id")) if target_kind else None
        if target is not None:
            if _recorded_status(target) is VerificationStatus.APPROVED:
                issues.append(
                    ProposalIssue(
                        code="APPROVED_UNLOCK_FORBIDDEN",
                        message_pl=(
                            f"Element '{target.id}' jest zatwierdzony. Odblokować go może wyłącznie użytkownik."
                        ),
                        affected_element_id=target.id,
                    )
                )
    return issues


class _Questions:
    """Collects clarification questions (at most one per field) with stable IDs."""

    def __init__(self) -> None:
        self._items: dict[tuple[str | None, str], ClarificationQuestion] = {}
        self._asked_fields: set[str] = set()

    def ask(self, text_pl: str, *, element_id: str | None = None, field: str | None = None) -> None:
        if field is not None and field in self._asked_fields:
            return
        key = (field, text_pl)
        if key in self._items:
            return
        if field is not None:
            self._asked_fields.add(field)
        self._items[key] = ClarificationQuestion(
            question_id=f"q{len(self._items) + 1}",
            text_pl=text_pl,
            element_id=element_id,
            missing_field=field,
        )

    def ask_missing(self, field: str) -> None:
        label = _FIELD_LABELS.get(field, field)
        self.ask(
            _MISSING_FIELD_QUESTIONS.get(field, f"Brakuje wartości: {label}. Jaka to wartość w metrach?"),
            field=field,
        )

    def add_drafts(self, drafts: Iterable[ClarificationQuestionDraft], index: _ModelIndex) -> None:
        for draft in drafts:
            known = draft.element_id if index.contains(draft.element_id) else None
            self.ask(draft.text_pl, element_id=known, field=draft.missing_field)

    def __bool__(self) -> bool:
        return bool(self._items)

    def as_tuple(self) -> tuple[ClarificationQuestion, ...]:
        return tuple(self._items.values())


def _is_absent(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _classify_contract_errors(
    payload: Mapping[str, Any], error: ValidationError
) -> tuple[list[str], bool]:
    """Split contract errors into missing fields (askable) and everything else (rejection)."""
    missing: list[str] = []
    malformed = False
    for item in error.errors(include_url=False, include_context=False):
        location = item["loc"]
        field = location[1] if len(location) == 2 and isinstance(location[1], str) else None
        if field is not None and _is_absent(payload.get(field)) and item["type"] != "extra_forbidden":
            missing.append(field)
        elif (
            len(location) == 1
            and payload.get("operation") == "translate_wall_rigid"
            and payload.get("normal_offset_m") is None
        ):
            missing.extend(name for name in ("dx_m", "dy_m") if payload.get(name) is None)
            malformed = malformed or not missing
        else:
            malformed = True
    return missing, malformed


def _with_generated_opening_id(payload: dict[str, Any], index: _ModelIndex) -> None:
    """An ID is not a measurement, so the program assigns one instead of asking the user."""
    if payload.get("operation") == "add_opening" and _is_absent(payload.get("opening_id")):
        number = 1
        while index.contains(f"opening_ai_{number}"):
            number += 1
        payload["opening_id"] = f"opening_ai_{number}"


def _check_references(payload: Mapping[str, Any], index: _ModelIndex, questions: _Questions) -> None:
    kind = payload["operation"]

    def unknown(field: str, element_id: str) -> None:
        question = _MISSING_FIELD_QUESTIONS[field]
        questions.ask(f"W modelu nie ma elementu '{element_id}'. {question}", field=field)

    for field, element_kind in _ID_FIELD_KINDS.items():
        element_id = payload.get(field)
        if element_id is None or (kind == "add_opening" and field == "opening_id"):
            continue
        if index.get(element_kind, element_id) is None:
            unknown(field, element_id)
    if kind == "set_verification_status":
        if index.get(_TARGET_KINDS[payload["target_kind"]], payload["target_id"]) is None:
            unknown("target_id", payload["target_id"])
    for room_id in payload.get("connects_room_ids") or ():
        if index.get("room", room_id) is None:
            unknown("connects_room_ids", room_id)

    # A vertex must be an endpoint of the segment it is measured on or anchored to.
    segment_id = payload.get("segment_id") or payload.get("primary_segment_id")
    if kind == "update_opening":
        opening = index.get("opening", payload["opening_id"])
        segment_id = segment_id or (opening.segment_id if opening is not None else None)
    if index.get("segment", segment_id) is not None:
        for field in ("anchor_vertex_id", "reference_vertex_id"):
            vertex_id = payload.get(field)
            if vertex_id is not None and not index.segment_has_vertex(segment_id, vertex_id):
                questions.ask(
                    f"Narożnik '{vertex_id}' nie należy do odcinka '{segment_id}'. "
                    f"{_MISSING_FIELD_QUESTIONS[field]}",
                    element_id=segment_id,
                    field=field,
                )


def _check_ambiguity(payload: Mapping[str, Any], questions: _Questions) -> bool:
    """Ask about gaps the contract tolerates. Returns True when the operation changes nothing."""
    kind = payload["operation"]
    if kind == "update_opening":
        moves_segment = payload.get("segment_id") is not None
        moves_along = payload.get("distance_from_ref_m") is not None
        if (moves_along or moves_segment) and payload.get("reference_vertex_id") is None:
            questions.ask_missing("reference_vertex_id")
        if moves_segment or payload.get("reference_vertex_id") is not None:
            if not moves_along:
                questions.ask_missing("distance_from_ref_m")
    if kind in ("update_room", "update_segment", "update_wall", "update_opening"):
        ignored = {"operation", "expected_revision", "source", "height_source"}
        ignored.add(f"{kind.removeprefix('update_')}_id")
        if all(value is None or value is False for name, value in payload.items() if name not in ignored):
            questions.ask("Jaką zmianę należy wprowadzić w tym elemencie?")
            return True
    return False


def _drop_guessed_options(
    operation: EditOperation, origin: ValueOrigin, spoken: list[_SpokenLength], warnings: list[str]
) -> EditOperation:
    """Leave optional dimensions of a new opening unknown when the model admits it guessed them."""
    if operation.operation != "add_opening" or origin != "ai_estimation":
        return operation
    guessed = [
        field
        for field in _OPTIONAL_OPENING_FIELDS
        if (value := getattr(operation, field)) is not None and _find_spoken(field, value, spoken) is None
    ]
    warnings.extend(
        f"W wypowiedzi nie podano wymiaru „{_FIELD_LABELS[field]}”, więc wartość pozostaje nieznana."
        for field in guessed
    )
    return operation.model_copy(update=dict.fromkeys(guessed))


def _check_grounding(
    payload: Mapping[str, Any],
    value_origin: ValueOrigin,
    spoken: list[_SpokenLength],
    index: _ModelIndex,
    questions: _Questions,
    warnings: list[str],
) -> None:
    """Numbers must come from the quoted statement; the model may neither invent nor compute them."""
    for field in (*sorted(_GEOMETRY_FIELDS), *sorted(_DIMENSION_FIELDS)):
        value = payload.get(field)
        if value is None:
            continue
        label = _FIELD_LABELS[field]
        if field in _COORDINATE_FIELDS:
            vertex = index.get("vertex", payload.get("vertex_id"))
            if vertex is not None and getattr(vertex, field[-1]) == value:
                continue
        if field in ("dx_m", "dy_m") and value == 0.0 and (payload["dx_m"] or payload["dy_m"]):
            continue
        found = _find_spoken(field, value, spoken)
        if found is not None:
            if value_origin == "ai_estimation":
                warnings.append(
                    f"Wartość „{label}” ({format_pl_number(value, 3)} m) to szacunek wynikający z interpretacji AI, "
                    f"a nie pomiar. Sprawdź, czy dotyczy tego elementu."
                )
            if not found.unit_given:
                warnings.append(
                    f"W wypowiedzi nie podano jednostki dla pola „{label}” – przyjęto "
                    f"{format_pl_number(value, 3)} m. Sprawdź tę wartość."
                )
            continue
        relative = any(item.relative for item in spoken)
        questions.ask(
            (
                f"Wypowiedź podaje zmianę względną („o …”). Jaka ma być docelowa {label} w metrach?"
                if relative
                else f"W wypowiedzi nie ma wartości {format_pl_number(value, 3)} m. "
                f"Jaka jest właściwa {label} w metrach?"
            )
            if field not in _DISPLACEMENT_FIELDS
            else f"W wypowiedzi nie ma takiej wartości. Jakie jest {label} w metrach?",
            field=field,
        )


def _recorded_status(target: Any) -> VerificationStatus:
    return target.height_status if isinstance(target, Room) else target.status


def _warn_about_lost_status(target: Any | None, new_status: VerificationStatus, warnings: list[str]) -> None:
    """The policy already forbids granting these statuses, so any new status lowers them."""
    if target is not None and _recorded_status(target) in _MEASURED_STATUSES:
        warnings.append(
            f"Propozycja zmieni status elementu '{target.id}' z '{_recorded_status(target).value}' "
            f"na '{new_status.value}', więc pomiar przestanie być traktowany jako wiarygodny."
        )


def _apply_provenance(
    operation: EditOperation, origin: ValueOrigin, index: _ModelIndex, warnings: list[str]
) -> EditOperation:
    """Make source, status, and uncertainty describe the statement rather than the replaced value."""
    data = operation.model_dump()
    fields = type(operation).model_fields
    prefix = "height_" if operation.operation == "update_room" else ""
    source_field, status_field = f"{prefix}source", f"{prefix}status"
    if operation.operation == "set_verification_status":
        target = index.get(_TARGET_KINDS[operation.target_kind], operation.target_id)
        _warn_about_lost_status(target, operation.new_status, warnings)
    if source_field not in fields:
        return operation

    if any(data.get(name) for name in ("clear_height", "clear_sill_height", "clear_thickness")):
        warnings.append("Propozycja usunie z modelu zapisaną wartość wymiaru.")
    own_id = {"update_segment": "segment_id"}.get(operation.operation)
    changes_value = any(data.get(name) is not None for name in _PROVENANCE_FIELDS if name != own_id)
    if not changes_value:
        if data[status_field] is not None:
            kind = operation.operation.removeprefix("update_")
            _warn_about_lost_status(index.get(kind, data.get(f"{kind}_id")), data[status_field], warnings)
        if data[source_field] is not None:
            data[source_field] = None
            warnings.append("Pominięto zmianę źródła danych, ponieważ propozycja nie zmienia żadnego wymiaru.")
        return parse_edit_operation(data)

    data[source_field] = MeasurementSource(origin)
    if origin == "ai_estimation":
        data[status_field] = VerificationStatus.ESTIMATED
    # add_opening has a contract default, so an unset status cannot be told apart by None alone.
    elif data[status_field] is None or status_field not in operation.model_fields_set:
        data[status_field] = VerificationStatus.UNVERIFIED
    # The precision of the replaced measurement does not carry over to a spoken value.
    clear_field, uncertainty_field = f"clear_{prefix}uncertainty", f"{prefix}uncertainty_m"
    if clear_field in fields and data[uncertainty_field] is None:
        data[clear_field] = True

    if operation.operation != "add_opening":
        for field, kind in _ID_FIELD_KINDS.items():
            target = index.get(kind, data.get(field))
            if target is None or field in ("anchor_vertex_id", "reference_vertex_id"):
                continue
            if operation.operation == "update_opening" and kind != "opening":
                continue
            status = _recorded_status(target)
            if status in _MEASURED_STATUSES:
                warnings.append(
                    f"Propozycja zastąpi dane elementu '{target.id}' o statusie '{status.value}' "
                    f"wartością niezmierzoną."
                )
    return parse_edit_operation(data)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def evaluate_proposal(
    apartment: Apartment,
    draft: AiProposalDraft,
    transcript: FieldNoteTranscript,
    *,
    base_revision: int,
    expected_revision: int | None = None,
    proposal_id: str | None = None,
    include_proposed_scene: bool = True,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> ProposalAssessment:
    """Deterministically judge one untrusted draft against the current model. Mutates nothing.

    Precedence: policy violation, malformed contract, missing or ambiguous data, dry-run preview.

    Raises:
        StaleRevisionError: when the caller's ``expected_revision`` is not ``base_revision``.
    """
    if expected_revision is not None and expected_revision != base_revision:
        raise StaleRevisionError(
            f"Nieaktualna propozycja AI: przygotowano ją dla rewizji {expected_revision}, "
            f"a bieżąca rewizja to {base_revision}. Wymagana ponowna ocena propozycji."
        )

    index = _ModelIndex(apartment)
    questions = _Questions()
    warnings: list[str] = []
    issues: list[ProposalIssue] = []

    def finish(
        status: ProposalStatus,
        operation: EditOperation | None = None,
        preview: EditImpactPreview | None = None,
    ) -> ProposalAssessment:
        asks = status is ProposalStatus.REQUIRES_CLARIFICATION
        proposal = AiProposal(
            proposal_id=proposal_id or f"prop_{uuid.uuid4().hex[:12]}",
            source_transcript_id=transcript.transcript_id,
            expected_revision=base_revision,
            status=status,
            value_origin=draft.value_origin,
            raw_source_excerpt=draft.raw_source_excerpt,
            referenced_element_id=(
                draft.referenced_element_id if index.contains(draft.referenced_element_id) else None
            ),
            proposed_operation=operation,
            clarification_questions=questions.as_tuple() if asks else (),
            issues=tuple(issues),
            warnings=tuple(dict.fromkeys(warnings)),
        )
        return ProposalAssessment(
            proposal=proposal,
            preview=preview,
            can_apply=status is ProposalStatus.READY_FOR_PREVIEW,
        )

    def reject(code: str, message_pl: str) -> ProposalAssessment:
        issues.append(ProposalIssue(code=code, message_pl=message_pl))
        return finish(ProposalStatus.REJECTED)

    payload: dict[str, Any] = _thaw_json(draft.operation)

    # 1. Policy
    issues.extend(_status_and_source_violations(payload))
    issues.extend(_model_policy_violations(payload, index))
    quote = _Quote(draft.raw_source_excerpt, transcript)
    if not quote:
        issues.append(
            ProposalIssue(
                code="SOURCE_EXCERPT_NOT_IN_TRANSCRIPT",
                message_pl="Cytat uzasadniający propozycję nie występuje w transkrypcji.",
            )
        )
    if issues:
        return finish(ProposalStatus.BLOCKED_POLICY)

    # 2. Contract
    claimed_revision = payload.pop("expected_revision", None)
    if claimed_revision is not None and (
        isinstance(claimed_revision, bool) or claimed_revision != base_revision
    ):
        return reject("STALE_REVISION", "Propozycja odwołuje się do innej rewizji modelu.")
    _with_generated_opening_id(payload, index)
    operation: EditOperation | None = None
    try:
        operation = parse_edit_operation({**payload, "expected_revision": base_revision})
    except ValidationError as exc:
        missing, malformed = _classify_contract_errors(payload, exc)
        if malformed:
            return reject(
                "INVALID_OPERATION",
                "Propozycja AI nie jest poprawną operacją edycji (nieznana operacja, nieznane pole "
                "lub niedozwolona wartość).",
            )
        for field in missing:
            questions.ask_missing(field)
    if operation is not None and any(
        abs(getattr(operation, name, None) or 0.0) > MAX_ABS_LENGTH_M
        for name in _GEOMETRY_FIELDS | _DIMENSION_FIELDS
    ):
        return reject("VALUE_OUT_OF_RANGE", "Propozycja AI zawiera nierealną wartość wymiaru.")
    if operation is not None and operation.operation == "add_opening":
        if not _NEW_ID_RE.fullmatch(operation.opening_id) or index.contains(operation.opening_id):
            return reject(
                "INVALID_NEW_ELEMENT_ID",
                "Identyfikator nowego otworu jest zajęty lub zawiera niedozwolone znaki.",
            )

    # 3. Missing or ambiguous data
    if operation is not None:
        spoken = quote.spoken_lengths()
        operation = _drop_guessed_options(operation, draft.value_origin, spoken, warnings)
        data = operation.model_dump(mode="json")
        _check_references(data, index, questions)
        if _check_ambiguity(data, questions):
            issues.append(
                ProposalIssue(
                    code="NO_CHANGE_SPECIFIED", message_pl="Propozycja nie zawiera żadnej zmiany elementu."
                )
            )
        _check_grounding(data, draft.value_origin, spoken, index, questions, warnings)
        operation = _apply_provenance(operation, draft.value_origin, index, warnings)
    if draft.referenced_element_id is not None and not index.contains(draft.referenced_element_id):
        questions.ask(
            f"W modelu nie ma elementu '{draft.referenced_element_id}'. Którego elementu dotyczy wypowiedź?",
            field="referenced_element_id",
        )
    if quote.is_historical():
        issues.append(
            ProposalIssue(
                code="HISTORICAL_STATEMENT",
                message_pl="Wypowiedź brzmi jak opis dawnego stanu, a nie zmiana stanu obecnego.",
            )
        )
        questions.ask(
            "Wypowiedź brzmi jak opis dawnego stanu. Czy na pewno chodzi o zmianę aktualnego stanu lokalu?"
        )
    questions.add_drafts(draft.clarification_questions, index)
    if questions or operation is None:
        return finish(ProposalStatus.REQUIRES_CLARIFICATION, operation)

    # 4. Dry run on the 004A engine
    try:
        preview = preview_operation(
            apartment,
            operation,
            base_revision=base_revision,
            include_proposed_scene=include_proposed_scene,
            underlay_base_dir=underlay_base_dir,
            allowed_root=allowed_root,
        )
    except (ValueError, ArithmeticError):
        return reject("PREVIEW_FAILED", "Nie udało się obliczyć podglądu proponowanej operacji.")
    if preview.can_apply:
        return finish(ProposalStatus.READY_FOR_PREVIEW, operation, preview)
    issues.extend(
        ProposalIssue(
            code="APPROVED_ELEMENT_PROTECTED",
            message_pl=violation.message_pl,
            affected_element_id=violation.element_id,
        )
        for violation in preview.approved_violations
    )
    if issues:
        return finish(ProposalStatus.BLOCKED_POLICY, preview=preview)
    issues.extend(
        ProposalIssue(code="PREVIEW_BLOCKED", message_pl=reason) for reason in preview.blocking_reasons_pl
    )
    return finish(ProposalStatus.REJECTED, preview=preview)


def _require_same_transcript(transcript_id: str, transcript: FieldNoteTranscript) -> None:
    if transcript_id != transcript.transcript_id:
        raise AiProposalError(
            f"Propozycja dotyczy transkrypcji '{transcript_id}', a przekazano '{transcript.transcript_id}'."
        )


def evaluate_proposal_batch(
    apartment: Apartment,
    batch: AiProposalBatch,
    transcript: FieldNoteTranscript,
    *,
    base_revision: int,
    expected_revision: int | None = None,
    include_proposed_scene: bool = True,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> EvaluatedProposalBatch:
    """Judge every item independently against the same revision.

    Applying one proposal advances the revision, so the remaining ones must be evaluated again.
    """
    _require_same_transcript(batch.source_transcript_id, transcript)
    if expected_revision is not None and expected_revision != base_revision:
        raise StaleRevisionError(
            f"Nieaktualne propozycje AI: oczekiwano rewizji {expected_revision}, "
            f"a bieżąca rewizja to {base_revision}."
        )
    index = _ModelIndex(apartment)
    assessments = tuple(
        evaluate_proposal(
            apartment,
            draft,
            transcript,
            base_revision=base_revision,
            include_proposed_scene=include_proposed_scene,
            underlay_base_dir=underlay_base_dir,
            allowed_root=allowed_root,
        )
        for draft in batch.proposals
    )

    declarations: list[HistoricalDeclaration] = []
    issues: list[ProposalIssue] = []
    for item in batch.historical_declarations:
        if not _Quote(item.raw_source_excerpt, transcript):
            issues.append(
                ProposalIssue(
                    code="SOURCE_EXCERPT_NOT_IN_TRANSCRIPT",
                    message_pl="Pominięto deklarację historyczną: jej cytat nie występuje w transkrypcji.",
                )
            )
            continue
        known = item.referenced_element_id is None or index.contains(item.referenced_element_id)
        declarations.append(
            HistoricalDeclaration(
                declaration_id=f"hist_decl_{uuid.uuid4().hex[:12]}",
                source_transcript_id=transcript.transcript_id,
                raw_source_excerpt=item.raw_source_excerpt,
                subject=item.subject,
                referenced_element_id=item.referenced_element_id if known else None,
                warnings=() if known else ("Wskazany element nie istnieje w modelu – powiązanie pominięto.",),
            )
        )

    questions = _Questions()
    questions.add_drafts(batch.clarification_questions, index)
    return EvaluatedProposalBatch(
        source_transcript_id=transcript.transcript_id,
        base_revision=base_revision,
        extractor_name=batch.extractor_name,
        extractor_model=batch.extractor_model,
        assessments=assessments,
        historical_declarations=tuple(declarations),
        clarification_questions=questions.as_tuple(),
        issues=tuple(issues),
    )


def preview_ai_proposal(
    apartment: Apartment,
    proposal: AiProposal,
    transcript: FieldNoteTranscript,
    *,
    current_revision: int,
    include_proposed_scene: bool = True,
    underlay_base_dir: Path | None = None,
    allowed_root: Path | None = None,
) -> ProposalAssessment:
    """Re-evaluate a stored proposal from scratch before showing it; its stored status is not trusted.

    Raises:
        StaleRevisionError: when the model has changed since the proposal was evaluated.
        AiProposalError: when the proposal is not ready or belongs to another transcript.
    """
    _require_same_transcript(proposal.source_transcript_id, transcript)
    if proposal.status is not ProposalStatus.READY_FOR_PREVIEW or proposal.proposed_operation is None:
        raise AiProposalError("Podgląd jest dostępny wyłącznie dla propozycji gotowych do podglądu.")
    draft = AiProposalDraft(
        operation=proposal.proposed_operation.model_dump(
            mode="json", exclude_none=True, exclude={"expected_revision"}
        ),
        value_origin=proposal.value_origin,
        raw_source_excerpt=proposal.raw_source_excerpt,
        referenced_element_id=proposal.referenced_element_id,
    )
    return evaluate_proposal(
        apartment,
        draft,
        transcript,
        base_revision=current_revision,
        expected_revision=proposal.expected_revision,
        proposal_id=proposal.proposal_id,
        include_proposed_scene=include_proposed_scene,
        underlay_base_dir=underlay_base_dir,
        allowed_root=allowed_root,
    )
