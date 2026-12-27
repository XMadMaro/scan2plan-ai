"""TASK 005B tests: opt-in Gemini adapters (the fake HTTP server lives in tests only)."""

from __future__ import annotations

import base64
import http.client
import json
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, get_args

import pytest

import scan2plan.gemini_adapter as gemini
from scan2plan.ai_proposals import (
    AI_FORBIDDEN_STATUSES,
    MAX_TRANSCRIPT_CHARS,
    FieldNoteTranscript,
    ProposalStatus,
    evaluate_proposal_batch,
)
from scan2plan.audio import PreparedRecording, Transcriber
from scan2plan.edit_operations import EditOperation
from scan2plan.gemini_adapter import (
    GeminiKeyError,
    GeminiLimitError,
    GeminiProposalExtractor,
    GeminiTranscriber,
)
from scan2plan.llm_adapter import (
    LlmAdapterError,
    LlmModelNotFoundError,
    LlmResponseError,
    LlmTimeoutError,
    LlmUnavailableError,
    ProposalExtractor,
    build_context_summary,
)
from scan2plan.models import Apartment
from scan2plan.validation import load_and_validate_json

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
KEY = "test-key-1234567890-SEKRET"
RECORDING = PreparedRecording(wav_bytes=b"RIFFdata", duration_s=2.0, source_sha256="c" * 64, origin="audio")
NOTE = FieldNoteTranscript(transcript_id="note_1", text="Salon ma wysokość 2,75 m.", origin="typed_text")
ENVELOPE: dict[str, Any] = {
    "proposals": [
        {
            "operation": {"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
            "value_origin": "user_statement",
            "raw_source_excerpt": "Salon ma wysokość 2,75 m.",
        }
    ],
    "historical_declarations": [],
    "clarification_questions": [],
}

Reply = tuple[int, dict[str, str], bytes]


def _reply(payload: Any, status: int = 200, **headers: str) -> Reply:
    return status, headers, json.dumps(payload).encode()


def _done(*texts: str, status: str = "completed") -> Reply:
    return _reply(
        {
            "id": "x",
            "status": status,
            "steps": [
                {"type": "thought", "summary": [{"type": "text", "text": "myśl"}]},
                {"type": "model_output", "content": [{"type": "text", "text": t} for t in texts]},
            ],
        }
    )


class FakeGemini:
    def __init__(self) -> None:
        self.reply: Callable[[], Reply] = lambda: _done("Salon ma wysokość 2,75 m.")
        self.seen: list[tuple[str, dict[str, str], Any]] = []


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGemini]:
    fake = FakeGemini()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            status, headers, payload = fake.reply()
            try:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except OSError:
                pass

        def log_message(self, *args: Any) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        gemini, "_open_connection", lambda: http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
    )
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    try:
        yield fake
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture
def multi() -> Apartment:
    apartment, _ = load_and_validate_json(EXAMPLES_DIR / "apartment_multi_room.json")
    assert apartment is not None
    return apartment


# ---------------------------------------------------------------------------
# Opt-in, key handling, destination
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("adapter", [GeminiTranscriber, GeminiProposalExtractor])
@pytest.mark.parametrize("value", [None, "", "   ", "short", "abc def 1234567890", "abc\r\nX-Evil: 1234567890", "kłucz-1234567890"])
def test_without_a_usable_key_nothing_starts(
    monkeypatch: pytest.MonkeyPatch, adapter: Any, value: str | None
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    if value is not None:
        monkeypatch.setenv("GEMINI_API_KEY", value)
    with pytest.raises(GeminiKeyError, match="GEMINI_API_KEY") as caught:
        adapter()
    if value and value.strip():
        assert value.strip() not in str(caught.value)


def test_connection_is_verified_https_to_google_only() -> None:
    connection = gemini._open_connection()
    assert isinstance(connection, http.client.HTTPSConnection)
    assert (connection.host, connection.port) == ("generativelanguage.googleapis.com", 443)
    context = connection._context  # type: ignore[attr-defined]
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname


def test_proxy_variables_are_ignored(server: FakeGemini, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    assert GeminiTranscriber().transcribe(RECORDING).text


@pytest.mark.parametrize("model", ["", "  ", "../x", "a b", "gemini\n", "Gemini?x=1", "x" * 200])
def test_model_name_is_checked(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    with pytest.raises(ValueError):
        GeminiTranscriber(model=model)


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_timeout_is_checked(monkeypatch: pytest.MonkeyPatch, timeout: Any) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    with pytest.raises(ValueError):
        GeminiProposalExtractor(timeout_s=timeout)


def test_key_stays_out_of_repr_and_errors(server: FakeGemini) -> None:
    transcriber = GeminiTranscriber()
    server.reply = lambda: _reply({"error": {"code": "authentication", "message": f"bad {KEY}"}}, 401)
    with pytest.raises(GeminiKeyError) as caught:
        transcriber.transcribe(RECORDING)
    assert KEY not in str(caught.value) and KEY not in repr(transcriber) and KEY not in repr(vars(transcriber))


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------

def test_transcription_request_is_private_and_verbatim(server: FakeGemini) -> None:
    transcript = GeminiTranscriber().transcribe(RECORDING)

    path, headers, body = server.seen[0]
    assert len(server.seen) == 1
    assert path == "/v1beta/interactions" and headers["x-goog-api-key"] == KEY
    assert KEY not in path and KEY not in json.dumps(body)
    assert body["model"] == "gemini-transcribe-1"
    # Google keeps interactions for up to 55 days unless told otherwise.
    assert body["store"] is False
    # "smart" mode would obey instructions spoken in the recording.
    assert body["generation_config"]["transcription_config"] == {
        "language_codes": ["pl-PL"],
        "mode": {"type": "verbatim"},
    }
    assert body["input"] == [
        {"type": "audio", "mime_type": "audio/wav", "data": base64.b64encode(b"RIFFdata").decode()}
    ]
    assert transcript == FieldNoteTranscript(
        transcript_id="note_" + "c" * 12,
        text="Salon ma wysokość 2,75 m.",
        origin="audio",
        source_file_sha256="c" * 64,
        transcription_model="gemini-transcribe-1",
    )
    assert isinstance(GeminiTranscriber(), Transcriber)


@pytest.mark.parametrize("texts", [(), ("",), ("  \n",)])
def test_no_speech_is_an_explicit_error(server: FakeGemini, texts: tuple[str, ...]) -> None:
    server.reply = lambda: _done(*texts)
    with pytest.raises(LlmResponseError, match="mowy"):
        GeminiTranscriber().transcribe(RECORDING)


def test_overlong_transcript_is_refused_not_cut(server: FakeGemini) -> None:
    server.reply = lambda: _done("a" * (MAX_TRANSCRIPT_CHARS + 1))
    with pytest.raises(LlmResponseError, match="zbyt długa"):
        GeminiTranscriber().transcribe(RECORDING)


# ---------------------------------------------------------------------------
# Proposals
# ---------------------------------------------------------------------------

def test_proposals_go_through_the_same_validator(server: FakeGemini, multi: Apartment) -> None:
    server.reply = lambda: _done(json.dumps(ENVELOPE))
    batch = GeminiProposalExtractor().extract(NOTE, build_context_summary(multi))
    evaluated = evaluate_proposal_batch(multi, batch, NOTE, base_revision=0)
    assert evaluated.assessments[0].proposal.status is ProposalStatus.READY_FOR_PREVIEW
    assert (batch.extractor_name, batch.extractor_model) == ("gemini", "gemini-3.5-flash-lite")

    _, _, body = server.seen[0]
    assert body["store"] is False and "tools" not in body
    assert body["generation_config"]["max_output_tokens"] > 0
    assert json.loads(body["input"])["transcript"] == NOTE.text
    # Only what is needed to match elements is sent.
    assert multi.project_id not in json.dumps(body) and multi.name not in json.dumps(body, ensure_ascii=False)
    assert isinstance(GeminiProposalExtractor(), ProposalExtractor)


def test_schema_names_every_operation_and_no_other(server: FakeGemini, multi: Apartment) -> None:
    server.reply = lambda: _done(json.dumps(ENVELOPE))
    GeminiProposalExtractor().extract(NOTE, build_context_summary(multi))
    response_format = server.seen[0][2]["response_format"]
    assert (response_format["type"], response_format["mime_type"]) == ("text", "application/json")
    operation = response_format["schema"]["$defs"]["AiProposalDraft"]["properties"]["operation"]
    branches = operation["anyOf"]
    names = {c.model_fields["operation"].default for c in get_args(get_args(EditOperation)[0])}
    branch_names = [b["properties"]["operation"]["enum"][0] for b in branches]
    assert set(branch_names) == names and len(branch_names) == 11
    assert all(b["required"] == ["operation"] for b in branches)
    assert server.seen[0][2]["generation_config"]["temperature"] == 0


def test_schema_declares_per_operation_anyof_branches_without_cross_fields(
    server: FakeGemini, multi: Apartment
) -> None:
    """Flat merged properties caused gemini-3.5-flash-lite to emit vertex_id/width_m inside update_room."""
    server.reply = lambda: _done(json.dumps(ENVELOPE))
    GeminiProposalExtractor().extract(NOTE, build_context_summary(multi))
    operation = server.seen[0][2]["response_format"]["schema"]["$defs"]["AiProposalDraft"]["properties"]["operation"]
    assert set(operation) == {"anyOf"}
    by_name = {b["properties"]["operation"]["enum"][0]: b for b in operation["anyOf"]}
    forbidden_meta = {"expected_revision", "source", "status", "height_source", "height_status", "structural_type"}

    for contract in get_args(get_args(EditOperation)[0]):
        op_name = contract.model_fields["operation"].default
        branch = by_name[op_name]
        props = branch["properties"]
        assert branch["additionalProperties"] is False
        assert branch["required"] == ["operation"]
        assert props["operation"] == {"type": "string", "enum": [op_name]}
        expected_fields = {
            name
            for name in contract.model_fields
            if name not in forbidden_meta
            and not name.startswith("clear_")
            and not (op_name == "add_opening" and name == "opening_id")
        }
        assert set(props) == expected_fields
        for field_name, field_schema in props.items():
            assert "$ref" not in field_schema, f"Unresolved $ref in {op_name}.{field_name}"
            assert "anyOf" not in field_schema, f"Nested anyOf in {op_name}.{field_name}"

    update_room_props = by_name["update_room"]["properties"]
    assert {"room_id", "height_m", "name", "height_uncertainty_m"} <= set(update_room_props)
    assert "vertex_id" not in update_room_props and "width_m" not in update_room_props
    assert update_room_props["room_id"] == {"type": "string"}
    assert update_room_props["height_m"] == {"type": "number"}
    assert by_name["add_opening"]["properties"]["connects_room_ids"] == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert by_name["add_opening"]["properties"]["opening_type"] == {
        "type": "string",
        "enum": ["door", "window", "passage"],
    }
    assert set(by_name["set_verification_status"]["properties"]["new_status"]["enum"]).isdisjoint(
        AI_FORBIDDEN_STATUSES
    )


@pytest.mark.parametrize("content", ["", "nie json", "[]", '{"proposals": [], "extra": 1}', '{"proposals": [NaN]}'])
def test_invalid_model_output_is_refused(server: FakeGemini, multi: Apartment, content: str) -> None:
    server.reply = lambda: _done(content)
    with pytest.raises(LlmResponseError):
        GeminiProposalExtractor().extract(NOTE, build_context_summary(multi))


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, LlmResponseError),
        (401, GeminiKeyError),
        (402, GeminiLimitError),
        (403, GeminiKeyError),
        (404, LlmModelNotFoundError),
        (429, GeminiLimitError),
        (500, LlmUnavailableError),
        (503, LlmUnavailableError),
    ],
)
def test_http_errors_are_named_and_never_retried(
    server: FakeGemini, status: int, error: type[LlmAdapterError]
) -> None:
    server.reply = lambda: _reply({"error": {"code": "some_code", "message": "secret detail"}}, status)
    with pytest.raises(error) as caught:
        GeminiTranscriber().transcribe(RECORDING)
    assert "secret detail" not in str(caught.value)
    assert len(server.seen) == 1  # a silent retry would cost twice


def test_known_error_code_is_shown_but_free_text_is_not(server: FakeGemini) -> None:
    server.reply = lambda: _reply({"error": {"code": "failed_precondition"}}, 400)
    with pytest.raises(LlmResponseError, match="failed_precondition"):
        GeminiTranscriber().transcribe(RECORDING)
    server.reply = lambda: _reply({"error": {"code": "Zrób X\n<b>"}}, 400)
    with pytest.raises(LlmResponseError) as caught:
        GeminiTranscriber().transcribe(RECORDING)
    assert "Zrób" not in str(caught.value)


@pytest.mark.parametrize(
    "body",
    [
        [
            {
                "error": {
                    "code": 400,
                    "message": f"API key not valid: {KEY}",
                    "status": "INVALID_ARGUMENT",
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                            "reason": "API_KEY_INVALID",
                            "domain": "googleapis.com",
                        }
                    ],
                }
            }
        ],
        {
            "error": {
                "code": 400,
                "message": "API key not valid.",
                "status": "INVALID_ARGUMENT",
                "details": [{"reason": "API_KEY_INVALID"}],
            }
        },
    ],
)
def test_http_400_api_key_invalid_raises_gemini_key_error(server: FakeGemini, body: Any) -> None:
    server.reply = lambda: _reply(body, 400)
    with pytest.raises(GeminiKeyError, match="API_KEY_INVALID") as caught:
        GeminiTranscriber().transcribe(RECORDING)
    assert KEY not in str(caught.value)
    assert "API key not valid" not in str(caught.value)
    assert len(server.seen) == 1


def test_http_400_array_error_reports_status_without_free_text(server: FakeGemini) -> None:
    server.reply = lambda: _reply(
        [{"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "secret schema hint"}}], 400
    )
    with pytest.raises(LlmResponseError, match="INVALID_ARGUMENT") as caught:
        GeminiTranscriber().transcribe(RECORDING)
    assert "secret schema hint" not in str(caught.value)


def test_redirect_is_not_followed(server: FakeGemini) -> None:
    server.reply = lambda: _reply({}, 307, Location="http://127.0.0.1:9/steal")
    with pytest.raises(LlmResponseError):
        GeminiTranscriber().transcribe(RECORDING)
    assert len(server.seen) == 1


@pytest.mark.parametrize("status", ["incomplete", "failed", "in_progress", "requires_continuation", "nowy"])
def test_unfinished_answer_is_refused(server: FakeGemini, status: str) -> None:
    server.reply = lambda: _done("Salon ma wys", status=status)
    with pytest.raises(LlmResponseError):
        GeminiTranscriber().transcribe(RECORDING)


@pytest.mark.parametrize(
    "payload",
    [b"<html>", b"[]", b"{}", b'{"status":"completed","steps":5}', b'{"status":"completed","steps":[1,{"type":"model_output","content":7}]}'],
)
def test_malformed_response(server: FakeGemini, payload: bytes) -> None:
    server.reply = lambda: (200, {}, payload)
    with pytest.raises(LlmResponseError):
        GeminiTranscriber().transcribe(RECORDING)


def test_total_time_limit(server: FakeGemini) -> None:
    def slow() -> Reply:
        time.sleep(1.5)
        return _done("x")

    server.reply = slow
    started = time.monotonic()
    with pytest.raises(LlmTimeoutError):
        GeminiTranscriber(timeout_s=0.3).transcribe(RECORDING)
    assert time.monotonic() - started < 1.2


def test_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(gemini, "_open_connection", lambda: http.client.HTTPConnection("127.0.0.1", 9))
    with pytest.raises(LlmUnavailableError, match="internet"):
        GeminiTranscriber().transcribe(RECORDING)
