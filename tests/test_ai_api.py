"""TASK 005C tests: FastAPI endpoints for recordings, transcripts, and AI proposals.

All tests run 100% offline (zero network calls, no GEMINI_API_KEY required except when explicitly set).
Only the LLM / STT network boundary is replaced via ``create_app`` factories; ffmpeg decoding,
workspace confinement, EditSession preview binding, validation, and security middleware are real.
"""

from __future__ import annotations

import base64
import io
import shutil
import threading
import time
import wave
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import scan2plan.api as api_mod
import scan2plan.edit_history as edit_history_mod
from scan2plan.ai_proposals import (
    MAX_TRANSCRIPT_CHARS,
    AiProposalBatch,
    AiProposalDraft,
    FieldNoteTranscript,
    HistoricalDeclarationDraft,
    ProposalStatus,
)
from scan2plan.api import create_app
from scan2plan.audio import FfmpegMissingError, PreparedRecording, RecordingError, transcript_id_for
from scan2plan.gemini_adapter import GeminiKeyError, GeminiLimitError
from scan2plan.llm_adapter import (
    ContextSummary,
    LlmAdapterError,
    LlmModelNotFoundError,
    LlmResponseError,
    LlmTimeoutError,
    LlmUnavailableError,
    NonLocalLlmError,
)
from scan2plan.workspace import MAX_RECORDING_UPLOAD_BYTES

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
CLIENT_HEADERS = {"X-Scan2Plan-Client": "local-editor"}
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="Brak systemowego ffmpeg")


def _make_wav_bytes(*, duration_s: float = 0.6, sample_rate: int = 16_000, silent: bool = False) -> bytes:
    frames = int(duration_s * sample_rate)
    sample = b"\x00\x00" if silent else b"\x12\x34"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(sample * frames)
    return buf.getvalue()


class _FakeTranscriber:
    def __init__(self, text: str = "Wysokość salonu wynosi 2,75 m.", error: Exception | None = None) -> None:
        self._text = text
        self._error = error
        self.calls: list[str] = []

    def transcribe(self, recording: PreparedRecording) -> FieldNoteTranscript:
        tid = transcript_id_for(recording)
        self.calls.append(tid)
        if self._error is not None:
            raise self._error
        return FieldNoteTranscript(
            transcript_id=tid,
            text=self._text,
            origin=recording.origin,
            source_file_sha256=recording.source_sha256,
            transcription_model="fake-transcribe",
        )


class _FakeExtractor:
    name = "fake-extractor"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    def extract(self, transcript: FieldNoteTranscript, context_summary: ContextSummary) -> AiProposalBatch:
        self.calls.append((transcript.transcript_id, transcript.text))
        result = self._handler(transcript, context_summary)
        if isinstance(result, Exception):
            raise result
        return result


def _setup_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "multi.json")
    shutil.copy(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    return ws


def _open_session(client: TestClient, rel_path: str = "multi.json") -> dict[str, Any]:
    resp = client.post("/api/sessions", json={"relative_path": rel_path}, headers=CLIENT_HEADERS)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_app_starts_offline_without_key_and_lists_empty_ai_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ws = _setup_workspace(tmp_path)
    app = create_app(ws)
    client = TestClient(app, base_url="http://127.0.0.1:8000")

    r_rec = client.get("/api/recordings")
    assert r_rec.status_code == 200, r_rec.text
    assert r_rec.json()["recordings"] == []

    r_tr = client.get("/api/transcripts")
    assert r_tr.status_code == 200, r_tr.text
    assert r_tr.json()["transcripts"] == []


@needs_ffmpeg
def test_recordings_list_import_validation_and_rollback(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    rec_dir = ws / "recordings"
    rec_dir.mkdir()
    wav_bytes = _make_wav_bytes()
    (rec_dir / "existing.wav").write_bytes(wav_bytes)
    outside = tmp_path / "outside.wav"
    outside.write_bytes(wav_bytes)
    (rec_dir / "evil_link.wav").symlink_to(outside)

    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    # Symlink outside workspace must be ignored in listing
    r_list = client.get("/api/recordings")
    assert r_list.status_code == 200
    listed = {item["relative_path"] for item in r_list.json()["recordings"]}
    assert "recordings/existing.wav" in listed
    assert "recordings/evil_link.wav" not in listed

    # Import via relative_path works and returns zero host paths
    r_imp_rel = client.post(
        "/api/recordings/import",
        json={"relative_path": "recordings/existing.wav"},
        headers=CLIENT_HEADERS,
    )
    assert r_imp_rel.status_code == 200, r_imp_rel.text
    data_rel = r_imp_rel.json()
    assert data_rel["relative_path"] == "recordings/existing.wav"
    assert data_rel["origin"] == "audio"
    assert data_rel["duration_s"] == pytest.approx(0.6, abs=0.05)
    assert data_rel["has_existing_transcript"] is False
    assert str(ws) not in r_imp_rel.text

    # Import via base64 JSON works without python-multipart
    r_imp_b64 = client.post(
        "/api/recordings/import",
        json={"filename": "phone note.wav", "data_base64": base64.b64encode(wav_bytes).decode("ascii")},
        headers=CLIENT_HEADERS,
    )
    assert r_imp_b64.status_code == 200, r_imp_b64.text
    saved_rel = r_imp_b64.json()["relative_path"]
    assert saved_rel.startswith("recordings/") and (ws / saved_rel).is_file()

    # Path traversal is rejected with 403
    r_trav = client.post(
        "/api/recordings/import",
        json={"relative_path": "../outside.wav"},
        headers=CLIENT_HEADERS,
    )
    assert r_trav.status_code == 403

    # Silent recording upload is rejected (422) and rolled back from disk
    before_files = sorted(p.name for p in rec_dir.iterdir())
    silent_b64 = base64.b64encode(_make_wav_bytes(silent=True)).decode("ascii")
    r_silent = client.post(
        "/api/recordings/import",
        json={"filename": "silent_upload.wav", "data_base64": silent_b64},
        headers=CLIENT_HEADERS,
    )
    assert r_silent.status_code == 422
    assert sorted(p.name for p in rec_dir.iterdir()) == before_files


@needs_ffmpeg
def test_transcribe_caches_and_handles_manual_edit_and_empty_file_race(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    (ws / "recordings").mkdir()
    (ws / "recordings" / "note.wav").write_bytes(_make_wav_bytes())

    fake_stt = _FakeTranscriber("Wysokość salonu wynosi 2,75 m. Otwór na pucek 13 cm.")
    client = TestClient(
        create_app(ws, transcriber_factory=lambda _model: fake_stt),
        base_url="http://127.0.0.1:8000",
    )

    # First call transcribes and persists atomically
    r1 = client.post(
        "/api/transcripts/transcribe",
        json={"relative_path": "recordings/note.wav", "provider": "gemini"},
        headers=CLIENT_HEADERS,
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["cached"] is False
    tid = d1["transcript"]["transcript_id"]
    assert fake_stt.calls == [tid]

    # Second call returns cached transcript without calling transcriber again
    r2 = client.post(
        "/api/transcripts/transcribe",
        json={"relative_path": "recordings/note.wav", "provider": "gemini"},
        headers=CLIENT_HEADERS,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["cached"] is True
    assert fake_stt.calls == [tid]

    # Human corrects transcript text via PUT; provenance fields stay intact
    r_put = client.put(
        f"/api/transcripts/{tid}",
        json={"text": "Wysokość salonu wynosi 2,75 m. Otwór na półcegły 13 cm."},
        headers=CLIENT_HEADERS,
    )
    assert r_put.status_code == 200, r_put.text
    updated = r_put.json()
    assert "półcegły" in updated["text"]
    assert updated["source_file_sha256"] == d1["transcript"]["source_file_sha256"]
    assert updated["transcription_model"] == "fake-transcribe"
    assert updated["origin"] == "audio"

    # Empty text rejected
    r_blank = client.put(f"/api/transcripts/{tid}", json={"text": "   "}, headers=CLIENT_HEADERS)
    assert r_blank.status_code == 422

    # 005B re-audit LOW fix: concurrent empty reserved transcript file returns 409, not 422,
    # and is skipped cleanly by GET /api/transcripts.
    empty_id = "note_000000000000"
    (ws / "transcripts" / f"{empty_id}.json").write_bytes(b"")
    r_get_empty = client.get(f"/api/transcripts/{empty_id}")
    assert r_get_empty.status_code == 409, r_get_empty.text
    assert r_get_empty.json()["error"]["code"] == "TRANSCRIPT_WRITE_IN_PROGRESS"

    r_list = client.get("/api/transcripts")
    assert r_list.status_code == 200
    listed_ids = {item["transcript_id"] for item in r_list.json()["transcripts"]}
    assert tid in listed_ids
    assert empty_id not in listed_ids


@needs_ffmpeg
def test_transcribe_missing_key_stops_with_401_before_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ws = _setup_workspace(tmp_path)
    (ws / "recordings").mkdir()
    # Intentionally corrupt file: key check must happen BEFORE decoding ffmpeg
    (ws / "recordings" / "bad.wav").write_bytes(b"corrupt-not-wav")

    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    resp = client.post(
        "/api/transcripts/transcribe",
        json={"relative_path": "recordings/bad.wav", "provider": "gemini"},
        headers=CLIENT_HEADERS,
    )
    assert resp.status_code == 401, resp.text
    assert resp.json()["error"]["code"] == "GEMINI_KEY_ERROR"
    assert not (ws / "transcripts").exists()


def test_ai_propose_uses_current_revision_binds_preview_and_never_auto_applies(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)

    def handle_extract(transcript: FieldNoteTranscript, context: ContextSummary) -> AiProposalBatch:
        return AiProposalBatch(
            source_transcript_id=transcript.transcript_id,
            extractor_name="fake-extractor",
            extractor_model="fake-1",
            proposals=(
                AiProposalDraft(
                    operation={"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
                    value_origin="user_statement",
                    raw_source_excerpt="Wysokość salonu wynosi 2,75 m.",
                    referenced_element_id="room_salon",
                ),
            ),
            historical_declarations=(
                HistoricalDeclarationDraft(
                    raw_source_excerpt="Tu kiedyś była ściana.",
                    subject="wall",
                ),
            ),
        )

    fake_ext = _FakeExtractor(handle_extract)
    client = TestClient(
        create_app(ws, extractor_factory=lambda _p, _m, _u: fake_ext),
        base_url="http://127.0.0.1:8000",
    )

    sess = _open_session(client)
    sid = sess["session_id"]

    # Advance session revision to 1 via a manual edit BEFORE calling ai/propose
    r_prev0 = client.post(
        f"/api/sessions/{sid}/preview",
        json={"operation": "update_room", "room_id": "room_kuchnia", "name": "Aneks"},
        headers=CLIENT_HEADERS,
    )
    assert r_prev0.status_code == 200
    r_app0 = client.post(
        f"/api/sessions/{sid}/apply",
        json={
            "operation": {"operation": "update_room", "room_id": "room_kuchnia", "name": "Aneks"},
            "preview_id": r_prev0.json()["preview_id"],
        },
        headers=CLIENT_HEADERS,
    )
    assert r_app0.status_code == 200
    assert r_app0.json()["result"]["new_revision"] == 1

    # XOR validation: neither or both text/transcript_id -> 422
    assert (
        client.post(
            f"/api/sessions/{sid}/ai/propose",
            json={"provider": "gemini"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/sessions/{sid}/ai/propose",
            json={"provider": "gemini", "text": "x", "transcript_id": "note_123456789012"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 422
    )

    # Call ai/propose on typed note -> base_revision MUST be 1, NOT 0, and session stays unchanged!
    r_prop = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={
            "provider": "gemini",
            "text": "Wysokość salonu wynosi 2,75 m. Tu kiedyś była ściana.",
            "include_proposed_scene": True,
        },
        headers=CLIENT_HEADERS,
    )
    assert r_prop.status_code == 200, r_prop.text
    payload = r_prop.json()
    assert payload["base_revision"] == 1
    assert payload["session_summary"]["current_revision"] == 1
    batch = payload["batch"]
    assert batch["base_revision"] == 1
    assert len(batch["historical_declarations"]) == 1
    assessment = batch["assessments"][0]
    assert assessment["proposal"]["status"] == ProposalStatus.READY_FOR_PREVIEW.value
    assert assessment["preview"] is not None
    assert assessment["preview"]["proposed_scene"] is not None
    preview_id = assessment["preview"]["preview_id"]
    proposed_op = assessment["proposal"]["proposed_operation"]

    # Human can apply directly through existing /apply endpoint using the bound preview_id!
    r_apply = client.post(
        f"/api/sessions/{sid}/apply",
        json={"operation": proposed_op, "preview_id": preview_id},
        headers=CLIENT_HEADERS,
    )
    assert r_apply.status_code == 200, r_apply.text
    assert r_apply.json()["result"]["new_revision"] == 2

    # Re-previewing the old revision-1 proposal against revision 2 MUST raise 409 STALE_REVISION
    r_stale = client.post(
        f"/api/sessions/{sid}/ai/preview",
        json={
            "proposal": assessment["proposal"],
            "text": "Wysokość salonu wynosi 2,75 m. Tu kiedyś była ściana.",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_stale.status_code == 409, r_stale.text
    assert r_stale.json()["error"]["code"] == "STALE_REVISION"


def test_ai_propose_detects_concurrent_revision_change_and_rejects_stale(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    app_holder: dict[str, TestClient] = {}
    sid_holder: dict[str, str] = {}
    thread_error: list[BaseException] = []

    def mutate_mid_flight(transcript: FieldNoteTranscript, context: ContextSummary) -> AiProposalBatch:
        def _worker() -> None:
            try:
                c = app_holder["client"]
                s = sid_holder["sid"]
                p = c.post(
                    f"/api/sessions/{s}/preview",
                    json={"operation": "update_room", "room_id": "room_kuchnia", "name": "Zmieniona"},
                    headers=CLIENT_HEADERS,
                )
                assert p.status_code == 200, p.text
                a = c.post(
                    f"/api/sessions/{s}/apply",
                    json={
                        "operation": {
                            "operation": "update_room",
                            "room_id": "room_kuchnia",
                            "name": "Zmieniona",
                        },
                        "preview_id": p.json()["preview_id"],
                    },
                    headers=CLIENT_HEADERS,
                )
                assert a.status_code == 200, a.text
            except BaseException as exc:  # pragma: no cover - surfaced below
                thread_error.append(exc)

        # Must run on a SEPARATE thread because RLock is re-entrant on the same thread.
        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=5.0)
        assert not t.is_alive(), "Deadlock: lock was held across extractor.extract()"
        assert not thread_error, f"Concurrent mutation failed: {thread_error[0]!r}"
        return AiProposalBatch(
            source_transcript_id=transcript.transcript_id,
            extractor_name="fake-extractor",
            proposals=(
                AiProposalDraft(
                    operation={"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
                    value_origin="user_statement",
                    raw_source_excerpt=transcript.text,
                ),
            ),
        )

    client = TestClient(
        create_app(ws, extractor_factory=lambda _p, _m, _u: _FakeExtractor(mutate_mid_flight)),
        base_url="http://127.0.0.1:8000",
    )
    app_holder["client"] = client
    sid = _open_session(client)["session_id"]
    sid_holder["sid"] = sid

    resp = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "gemini", "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "STALE_REVISION"


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (GeminiKeyError("bad key"), 401, "GEMINI_KEY_ERROR"),
        (GeminiLimitError("rate limit"), 429, "GEMINI_LIMIT_ERROR"),
        (NonLocalLlmError("blocked"), 403, "NON_LOCAL_LLM_FORBIDDEN"),
        (LlmUnavailableError("offline"), 503, "LLM_UNAVAILABLE"),
        (LlmTimeoutError("timeout"), 504, "LLM_TIMEOUT"),
        (LlmModelNotFoundError("missing"), 404, "LLM_MODEL_NOT_FOUND"),
        (LlmResponseError("bad json"), 502, "LLM_RESPONSE_ERROR"),
    ],
)
def test_ai_error_status_mapping_and_security_guards(
    tmp_path: Path,
    exc: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(
        create_app(ws, extractor_factory=lambda _p, _m, _u: _FakeExtractor(lambda _t, _c: exc)),
        base_url="http://127.0.0.1:8000",
    )
    sid = _open_session(client)["session_id"]
    resp = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "gemini", "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert resp.status_code == expected_status, resp.text
    assert resp.json()["error"]["code"] == expected_code

    # Cross-origin CSRF guard applies to new 005C endpoints
    r_csrf = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "gemini", "text": "x"},
        headers={**CLIENT_HEADERS, "Origin": "https://evil.example"},
    )
    assert r_csrf.status_code == 403


def test_ollama_non_loopback_and_cloud_model_and_invalid_project_rejected(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    sid = _open_session(client, "multi.json")["session_id"]

    r_url = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={
            "provider": "ollama",
            "model": "qwen2.5:7b",
            "ollama_url": "http://example.com:11434",
            "text": "Wysokość salonu wynosi 2,75 m.",
        },
        headers=CLIENT_HEADERS,
    )
    assert r_url.status_code == 403, r_url.text
    assert r_url.json()["error"]["code"] == "NON_LOCAL_LLM_FORBIDDEN"

    r_cloud = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "ollama", "model": "llama3-cloud:latest", "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert r_cloud.status_code == 403, r_cloud.text
    assert r_cloud.json()["error"]["code"] == "NON_LOCAL_LLM_FORBIDDEN"

    sid_bad = _open_session(client, "invalid.json")["session_id"]
    r_bad = client.post(
        f"/api/sessions/{sid_bad}/ai/propose",
        json={"provider": "gemini", "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert r_bad.status_code == 422, r_bad.text
    assert r_bad.json()["error"]["code"] == "MODEL_INVALID"


@needs_ffmpeg
def test_transcribe_concurrent_double_call_invokes_stt_once(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    (ws / "recordings").mkdir()
    (ws / "recordings" / "note.wav").write_bytes(_make_wav_bytes())

    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    calls_lock = threading.Lock()

    class _SlowTranscriber:
        def transcribe(self, recording: PreparedRecording) -> FieldNoteTranscript:
            tid = transcript_id_for(recording)
            with calls_lock:
                calls.append(tid)
            entered.set()
            release.wait(timeout=5.0)
            return FieldNoteTranscript(
                transcript_id=tid,
                text="Wysokość salonu wynosi 2,75 m.",
                origin=recording.origin,
                source_file_sha256=recording.source_sha256,
                transcription_model="slow-fake",
            )

    client = TestClient(
        create_app(ws, transcriber_factory=lambda _m: _SlowTranscriber()),
        base_url="http://127.0.0.1:8000",
    )
    results: list[tuple[int, dict[str, Any]]] = []
    res_lock = threading.Lock()

    def _run() -> None:
        r = client.post(
            "/api/transcripts/transcribe",
            json={"relative_path": "recordings/note.wav", "provider": "gemini"},
            headers=CLIENT_HEADERS,
        )
        with res_lock:
            results.append((r.status_code, r.json()))

    t1 = threading.Thread(target=_run)
    t1.start()
    assert entered.wait(timeout=5.0)
    t2 = threading.Thread(target=_run)
    t2.start()
    # Wait for t2 to finish WHILE t1 is still blocked inside transcribe() (no flaky sleep).
    t2.join(timeout=5.0)
    assert not t2.is_alive(), "Second concurrent transcribe should fail fast with 409"
    release.set()
    t1.join(timeout=5.0)

    statuses = sorted(status for status, _ in results)
    assert statuses == [200, 409], results
    conflict_body = next(body for status, body in results if status == 409)
    assert conflict_body["error"]["code"] == "TRANSCRIPT_WRITE_IN_PROGRESS"
    assert len(calls) == 1


@needs_ffmpeg
def test_import_recording_serializes_concurrent_upload_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    real_prepare = api_mod.prepare_recording
    active = 0
    max_active = 0
    counter_lock = threading.Lock()

    def _slow_prepare(store: Any, rel_path: str) -> PreparedRecording:
        nonlocal active, max_active
        with counter_lock:
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.15)
            return real_prepare(store, rel_path)
        finally:
            with counter_lock:
                active -= 1

    monkeypatch.setattr(api_mod, "prepare_recording", _slow_prepare)
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")
    silent_b64 = base64.b64encode(_make_wav_bytes(silent=True)).decode("ascii")
    statuses: list[int] = []
    s_lock = threading.Lock()

    def _upload() -> None:
        r = client.post(
            "/api/recordings/import",
            json={"filename": "silent_dup.wav", "data_base64": silent_b64},
            headers=CLIENT_HEADERS,
        )
        with s_lock:
            statuses.append(r.status_code)

    t1 = threading.Thread(target=_upload)
    t2 = threading.Thread(target=_upload)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert statuses == [422, 422], statuses
    assert max_active == 1


def test_ai_propose_and_preview_register_without_double_recompute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    real_preview_op = edit_history_mod.preview_operation
    edit_session_preview_calls = 0

    def _spy_preview_op(*args: Any, **kwargs: Any) -> Any:
        nonlocal edit_session_preview_calls
        edit_session_preview_calls += 1
        return real_preview_op(*args, **kwargs)

    monkeypatch.setattr(edit_history_mod, "preview_operation", _spy_preview_op)

    def _extract(transcript: FieldNoteTranscript, _ctx: ContextSummary) -> AiProposalBatch:
        return AiProposalBatch(
            source_transcript_id=transcript.transcript_id,
            extractor_name="fake-extractor",
            proposals=(
                AiProposalDraft(
                    operation={"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
                    value_origin="user_statement",
                    raw_source_excerpt=transcript.text,
                ),
            ),
        )

    client = TestClient(
        create_app(ws, extractor_factory=lambda _p, _m, _u: _FakeExtractor(_extract)),
        base_url="http://127.0.0.1:8000",
    )
    sid = _open_session(client)["session_id"]

    r_prop = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "gemini", "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert r_prop.status_code == 200, r_prop.text
    assert edit_session_preview_calls == 0
    assessment = r_prop.json()["batch"]["assessments"][0]
    tampered = {**assessment["proposal"], "warnings": ["fake-client-warning"]}

    r_prev = client.post(
        f"/api/sessions/{sid}/ai/preview",
        json={"proposal": tampered, "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert r_prev.status_code == 200, r_prev.text
    assert edit_session_preview_calls == 0
    re_eval = r_prev.json()
    assert re_eval["proposal"]["status"] == ProposalStatus.READY_FOR_PREVIEW.value
    assert "fake-client-warning" not in re_eval["proposal"]["warnings"]
    assert re_eval["can_apply"] is True

    # Bound preview_id must work directly in /apply
    r_apply = client.post(
        f"/api/sessions/{sid}/apply",
        json={
            "operation": re_eval["proposal"]["proposed_operation"],
            "preview_id": re_eval["preview"]["preview_id"],
        },
        headers=CLIENT_HEADERS,
    )
    assert r_apply.status_code == 200, r_apply.text


def test_ai_error_redacts_api_key_handles_base_error_and_whitespace_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "AIzaSyTestSecretKeyNeverLeak0123456789ABCDEF"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    ws = _setup_workspace(tmp_path)
    seen_models: list[str | None] = []

    def _factory(_provider: str, model: str | None, _url: str | None) -> _FakeExtractor:
        seen_models.append(model)
        return _FakeExtractor(lambda _t, _c: LlmAdapterError(f"upstream failed with key={secret}"))

    client = TestClient(create_app(ws, extractor_factory=_factory), base_url="http://127.0.0.1:8000")
    sid = _open_session(client)["session_id"]

    resp = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "gemini", "model": "   ", "text": "Wysokość salonu wynosi 2,75 m."},
        headers=CLIENT_HEADERS,
    )
    assert resp.status_code == 502, resp.text
    assert resp.json()["error"]["code"] == "LLM_ADAPTER_ERROR"
    assert secret not in resp.text
    assert seen_models == [None]


def test_symlink_rejected_across_recording_and_transcript_endpoints(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    rec_dir = ws / "recordings"
    tr_dir = ws / "transcripts"
    rec_dir.mkdir()
    tr_dir.mkdir()

    outside_wav = tmp_path / "outside.wav"
    outside_wav.write_bytes(_make_wav_bytes())
    (rec_dir / "link.wav").symlink_to(outside_wav)

    outside_tr = tmp_path / "note_111111111111.json"
    outside_tr.write_text(
        FieldNoteTranscript(
            transcript_id="note_111111111111",
            text="Wysokość salonu wynosi 2,75 m.",
            origin="audio",
            source_file_sha256="1" * 64,
            transcription_model="fake-transcribe",
        ).model_dump_json(),
        encoding="utf-8",
    )
    (tr_dir / "note_111111111111.json").symlink_to(outside_tr)

    client = TestClient(
        create_app(ws, transcriber_factory=lambda _m: _FakeTranscriber()),
        base_url="http://127.0.0.1:8000",
    )
    assert (
        client.post(
            "/api/recordings/import",
            json={"relative_path": "recordings/link.wav"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/transcripts/transcribe",
            json={"relative_path": "recordings/link.wav", "provider": "gemini"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 403
    )
    assert client.get("/api/transcripts/note_111111111111").status_code == 403
    assert (
        client.put(
            "/api/transcripts/note_111111111111",
            json={"text": "Zmiana"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 403
    )


@needs_ffmpeg
def test_transcript_edge_cases_cors_csrf_and_ffmpeg_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    (ws / "recordings").mkdir()
    (ws / "transcripts").mkdir()
    (ws / "recordings" / "note.wav").write_bytes(_make_wav_bytes())

    empty_id = "note_000000000000"
    (ws / "transcripts" / f"{empty_id}.json").write_bytes(b"")

    # Filename/ID mismatch must be skipped in list and rejected on PUT
    bad_id = "note_222222222222"
    (ws / "transcripts" / f"{bad_id}.json").write_text(
        FieldNoteTranscript(
            transcript_id="note_333333333333",
            text="Niezgodne ID.",
            origin="audio",
            source_file_sha256="3" * 64,
            transcription_model="fake-transcribe",
        ).model_dump_json(),
        encoding="utf-8",
    )

    fake_stt = _FakeTranscriber("Wysokość salonu wynosi 2,75 m.")
    client = TestClient(
        create_app(ws, transcriber_factory=lambda _m: fake_stt),
        base_url="http://127.0.0.1:8000",
    )

    assert client.put(f"/api/transcripts/{empty_id}", json={"text": "x"}, headers=CLIENT_HEADERS).status_code == 409
    assert client.put("/api/transcripts/note_999999999999", json={"text": "x"}, headers=CLIENT_HEADERS).status_code == 404
    assert client.put(f"/api/transcripts/{bad_id}", json={"text": "x"}, headers=CLIENT_HEADERS).status_code == 422
    assert (
        client.put(
            f"/api/transcripts/{empty_id}",
            json={"text": "x" * (MAX_TRANSCRIPT_CHARS + 1)},
            headers=CLIENT_HEADERS,
        ).status_code
        == 422
    )
    assert all(item["transcript_id"] != "note_333333333333" for item in client.get("/api/transcripts").json()["transcripts"])

    # CORS preflight allows PUT for local loopback origin, and raw PUT without client header/JSON fails with 415
    r_opt = client.options(
        f"/api/transcripts/{empty_id}",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "Content-Type,X-Scan2Plan-Client",
        },
    )
    assert r_opt.status_code == 200, r_opt.text
    assert "PUT" in r_opt.headers.get("access-control-allow-methods", "")

    r_csrf = client.put(f"/api/transcripts/{empty_id}", content=b"{}", headers={"Content-Type": "text/plain"})
    assert r_csrf.status_code == 415, r_csrf.text

    # Pre-create 0 B reserved transcript for the real recording: transcribe must return 409 WITHOUT calling STT
    real_rec = api_mod.prepare_recording(api_mod.WorkspaceStore(ws), "recordings/note.wav")
    real_tid = transcript_id_for(real_rec)
    (ws / "transcripts" / f"{real_tid}.json").write_bytes(b"")
    r_race = client.post(
        "/api/transcripts/transcribe",
        json={"relative_path": "recordings/note.wav", "provider": "gemini"},
        headers=CLIENT_HEADERS,
    )
    assert r_race.status_code == 409, r_race.text
    assert fake_stt.calls == []

    # FfmpegMissingError maps to 422 FFMPEG_MISSING
    monkeypatch.setattr(
        api_mod,
        "prepare_recording",
        lambda _s, _p: (_ for _ in ()).throw(FfmpegMissingError("brak ffmpeg")),
    )
    r_ff = client.post(
        "/api/recordings/import",
        json={"relative_path": "recordings/note.wav"},
        headers=CLIENT_HEADERS,
    )
    assert r_ff.status_code == 422, r_ff.text
    assert r_ff.json()["error"]["code"] == "FFMPEG_MISSING"


@needs_ffmpeg
def test_recording_upload_limits_bad_base64_and_dedup_keeps_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_workspace(tmp_path)
    wav_bytes = _make_wav_bytes()
    client = TestClient(create_app(ws), base_url="http://127.0.0.1:8000")

    r_first = client.post(
        "/api/recordings/import",
        json={"filename": "ok.wav", "data_base64": base64.b64encode(wav_bytes).decode("ascii")},
        headers=CLIENT_HEADERS,
    )
    assert r_first.status_code == 200, r_first.text
    existing_path = ws / r_first.json()["relative_path"]
    assert existing_path.is_file()

    # data: prefix and malformed base64 rejected with 422
    assert (
        client.post(
            "/api/recordings/import",
            json={"filename": "x.wav", "data_base64": "data:audio/wav;base64,AAAA"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/recordings/import",
            json={"filename": "x.wav", "data_base64": "!!!not-base64!!!"},
            headers=CLIENT_HEADERS,
        ).status_code
        == 422
    )

    # Oversized upload rejected with 403 FILE_TOO_LARGE
    huge_b64 = "A" * (((MAX_RECORDING_UPLOAD_BYTES + 3) // 3) * 4 + 4)
    r_big = client.post(
        "/api/recordings/import",
        json={"filename": "huge.wav", "data_base64": huge_b64},
        headers=CLIENT_HEADERS,
    )
    assert r_big.status_code == 403, r_big.text
    assert r_big.json()["error"]["code"] == "FILE_TOO_LARGE"

    # Failing second import of deduplicated file MUST NOT delete the pre-existing file
    monkeypatch.setattr(
        api_mod,
        "prepare_recording",
        lambda _s, _p: (_ for _ in ()).throw(RecordingError("uszkodzony nagłówek")),
    )
    r_dup_fail = client.post(
        "/api/recordings/import",
        json={"filename": "ok_copy.wav", "data_base64": base64.b64encode(wav_bytes).decode("ascii")},
        headers=CLIENT_HEADERS,
    )
    assert r_dup_fail.status_code == 422, r_dup_fail.text
    assert existing_path.is_file()


@needs_ffmpeg
def test_ai_propose_from_transcript_id_and_mismatched_preview_rejected(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    (ws / "recordings").mkdir()
    (ws / "recordings" / "note.wav").write_bytes(_make_wav_bytes())

    def _extract(transcript: FieldNoteTranscript, _ctx: ContextSummary) -> AiProposalBatch:
        return AiProposalBatch(
            source_transcript_id=transcript.transcript_id,
            extractor_name="fake-extractor",
            proposals=(
                AiProposalDraft(
                    operation={"operation": "update_room", "room_id": "room_salon", "height_m": 2.75},
                    value_origin="user_statement",
                    raw_source_excerpt=transcript.text,
                ),
            ),
        )

    client = TestClient(
        create_app(
            ws,
            transcriber_factory=lambda _m: _FakeTranscriber("Wysokość salonu wynosi 2,75 m."),
            extractor_factory=lambda _p, _m, _u: _FakeExtractor(_extract),
        ),
        base_url="http://127.0.0.1:8000",
    )
    r_tr = client.post(
        "/api/transcripts/transcribe",
        json={"relative_path": "recordings/note.wav", "provider": "gemini"},
        headers=CLIENT_HEADERS,
    )
    assert r_tr.status_code == 200, r_tr.text
    tid = r_tr.json()["transcript"]["transcript_id"]

    sid = _open_session(client)["session_id"]
    r_prop = client.post(
        f"/api/sessions/{sid}/ai/propose",
        json={"provider": "gemini", "transcript_id": tid},
        headers=CLIENT_HEADERS,
    )
    assert r_prop.status_code == 200, r_prop.text
    proposal = r_prop.json()["batch"]["assessments"][0]["proposal"]
    assert proposal["source_transcript_id"] == tid

    # Supplying synthetic text for a note_<sha> proposal must fail AiProposalError (422)
    r_mismatch = client.post(
        f"/api/sessions/{sid}/ai/preview",
        json={"proposal": proposal, "text": "Podmieniona treść bez zgody."},
        headers=CLIENT_HEADERS,
    )
    assert r_mismatch.status_code == 422, r_mismatch.text
    assert r_mismatch.json()["error"]["code"] == "AI_PROPOSAL_ERROR"
