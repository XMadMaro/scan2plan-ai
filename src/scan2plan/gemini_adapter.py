"""Opt-in Google Gemini adapters for transcription and edit proposals (v0.5 – TASK 005B).

Off by default: nothing here runs unless the user starts it and provides their own key in the
``GEMINI_API_KEY`` environment variable. The recording or the note, and the list of elements it may
refer to, then leave this computer. Results are untrusted and go through the same validator as the
output of a local model.

Uses ``http.client`` for the same reasons as ``llm_adapter``: no proxy variables and no redirects.
Requests are never retried automatically, because each attempt is billed.
"""

from __future__ import annotations

import base64
import http.client
import math
import os
import re
import ssl
import time
from collections.abc import Mapping
from typing import Any, get_args

from scan2plan.ai_proposals import MAX_TRANSCRIPT_CHARS, AiProposalBatch, FieldNoteTranscript
from scan2plan.audio import PreparedRecording, transcript_id_for
from scan2plan.edit_operations import EditOperation
from scan2plan.llm_adapter import (
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TIMEOUT_S,
    SYSTEM_PROMPT,
    ContextSummary,
    LlmAdapterError,
    LlmModelNotFoundError,
    LlmResponseError,
    LlmTimeoutError,
    LlmUnavailableError,
    _response_format,
    build_user_message,
    exchange_json,
    parse_extractor_response,
    strict_json,
)

GEMINI_HOST = "generativelanguage.googleapis.com"
API_KEY_ENV = "GEMINI_API_KEY"
DEFAULT_TRANSCRIPTION_MODEL = "gemini-transcribe-1"
DEFAULT_PROPOSAL_MODEL = "gemini-3.5-flash-lite"
MAX_OUTPUT_TOKENS = 8192  # caps the cost of a single answer

_INTERACTIONS_PATH = "/v1beta/interactions"


class GeminiKeyError(LlmAdapterError):
    """The API key is missing, malformed, or refused."""


class GeminiLimitError(LlmAdapterError):
    """The account ran out of credit or reached its request limit."""


def _open_connection() -> http.client.HTTPSConnection:
    return http.client.HTTPSConnection(GEMINI_HOST, context=ssl.create_default_context())


class _GeminiClient:
    def __init__(self, model: str, timeout_s: float) -> None:
        if not isinstance(model, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,99}", model):
            raise ValueError("Niepoprawna nazwa modelu Gemini.")
        if isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Limit czasu musi być dodatnią liczbą skończoną.")
        self.model = model
        self._timeout_s = float(timeout_s)
        self._read_key()

    @staticmethod
    def _read_key() -> str:
        # Read on every use and never stored, so the key cannot end up in a repr or a dump.
        key = os.environ.get(API_KEY_ENV, "").strip()
        # The pattern also stops http.client from quoting a malformed key in its own error message.
        if not re.fullmatch(r"[\x21-\x7e]{10,500}", key):
            raise GeminiKeyError(
                f"Funkcje Gemini są wyłączone: brak poprawnego klucza w zmiennej środowiskowej {API_KEY_ENV}. "
                "Edycja ręczna działa bez klucza."
            )
        return key

    def generate(self, payload: Mapping[str, Any]) -> str:
        """Send one stateless request and return the text of the finished answer."""
        # Without store=false Google keeps the request and the answer (55 days on the paid tier).
        body = {**payload, "model": self.model, "store": False}
        try:
            status, raw = exchange_json(
                _open_connection(),
                _INTERACTIONS_PATH,
                body,
                deadline=time.monotonic() + self._timeout_s,
                max_response_bytes=DEFAULT_MAX_RESPONSE_BYTES,
                headers={"x-goog-api-key": self._read_key()},
            )
        except TimeoutError as exc:
            raise LlmTimeoutError(f"Gemini nie odpowiedziało w ciągu {self._timeout_s:g} s.") from exc
        except http.client.HTTPException as exc:
            raise LlmResponseError("Gemini zwróciło niepoprawną odpowiedź HTTP.") from exc
        except OSError as exc:
            raise LlmUnavailableError(
                "Brak połączenia z Gemini. Sprawdź internet i spróbuj ponownie albo kontynuuj edycję ręczną."
            ) from exc
        if len(raw) > DEFAULT_MAX_RESPONSE_BYTES:
            raise LlmResponseError("Odpowiedź Gemini jest zbyt duża.")
        if status != 200:
            raise self._http_error(status, raw)

        data = strict_json(raw)
        if not isinstance(data, dict) or data.get("status") != "completed":
            raise LlmResponseError("Gemini nie dokończyło odpowiedzi. Spróbuj ponownie lub skróć notatkę.")
        return _output_text(data)

    def _http_error(self, status: int, raw: bytes) -> LlmAdapterError:
        detail = f"HTTP {status}{_error_code(raw)}"
        if status in (401, 403):
            return GeminiKeyError(f"Gemini odrzuciło klucz ze zmiennej {API_KEY_ENV} ({detail}).")
        if status == 402:
            return GeminiLimitError(f"Na koncie Gemini skończyły się środki ({detail}).")
        if status == 429:
            return GeminiLimitError(f"Osiągnięto limit zapytań Gemini ({detail}). Spróbuj ponownie później.")
        if status == 404:
            return LlmModelNotFoundError(f"Model '{self.model}' nie jest dostępny w Gemini ({detail}).")
        if status >= 500:
            return LlmUnavailableError(f"Gemini jest chwilowo niedostępne ({detail}). Spróbuj ponownie później.")
        return LlmResponseError(f"Gemini odrzuciło zapytanie ({detail}).")


def _error_code(raw: bytes) -> str:
    """Machine-readable code only; the server's free text is not shown."""
    try:
        code = strict_json(raw)["error"]["code"]
    except (LlmResponseError, KeyError, TypeError, IndexError):
        return ""
    return f", {code}" if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,60}", code) else ""


def _output_text(data: Mapping[str, Any]) -> str:
    try:
        return "".join(
            block["text"]
            for step in data["steps"]
            if step["type"] == "model_output"
            for block in step.get("content", ())
            if block["type"] == "text"
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise LlmResponseError("Gemini zwróciło odpowiedź w nieznanym formacie.") from exc


class GeminiTranscriber:
    """``Transcriber`` backed by the Gemini speech-to-text model."""

    def __init__(self, model: str = DEFAULT_TRANSCRIPTION_MODEL, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self._client = _GeminiClient(model, timeout_s)

    def transcribe(self, recording: PreparedRecording) -> FieldNoteTranscript:
        text = self._client.generate(
            {
                "input": [
                    {
                        "type": "audio",
                        "mime_type": "audio/wav",
                        "data": base64.b64encode(recording.wav_bytes).decode("ascii"),
                    }
                ],
                "generation_config": {
                    "transcription_config": {
                        "language_codes": ["pl-PL"],
                        # The "smart" mode rewrites text and obeys instructions spoken in the recording.
                        "mode": {"type": "verbatim"},
                    }
                },
            }
        ).strip()
        if not text:
            raise LlmResponseError("W nagraniu nie rozpoznano mowy.")
        if len(text) > MAX_TRANSCRIPT_CHARS:
            raise LlmResponseError("Transkrypcja jest zbyt długa. Podziel nagranie na krótsze notatki.")
        return FieldNoteTranscript(
            transcript_id=transcript_id_for(recording),
            text=text,
            origin=recording.origin,
            source_file_sha256=recording.source_sha256,
            transcription_model=self._client.model,
        )


def _proposal_schema() -> dict[str, Any]:
    """Shared schema with the operation names spelled out.

    Operation fields are described in the prompt and checked by the validator. A union of all eleven
    contracts could exceed the size of schema Gemini accepts.
    """
    schema = _response_format()
    names = [c.model_fields["operation"].default for c in get_args(get_args(EditOperation)[0])]
    schema["$defs"]["AiProposalDraft"]["properties"]["operation"] = {
        "type": "object",
        "properties": {"operation": {"type": "string", "enum": names}},
        "required": ["operation"],
        "additionalProperties": True,
    }
    return schema


class GeminiProposalExtractor:
    """``ProposalExtractor`` backed by a Gemini text model."""

    name = "gemini"

    def __init__(self, model: str = DEFAULT_PROPOSAL_MODEL, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self._client = _GeminiClient(model, timeout_s)

    def extract(self, transcript: FieldNoteTranscript, context_summary: ContextSummary) -> AiProposalBatch:
        text = self._client.generate(
            {
                "system_instruction": SYSTEM_PROMPT,
                "input": build_user_message(transcript, context_summary),
                "response_format": {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": _proposal_schema(),
                },
                "generation_config": {"max_output_tokens": MAX_OUTPUT_TOKENS},
            }
        )
        return parse_extractor_response(
            text, transcript, extractor_name=self.name, extractor_model=self._client.model
        )
