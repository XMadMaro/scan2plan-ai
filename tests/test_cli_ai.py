"""TASK 005B tests: `transcribe` and `propose` commands (Gemini adapters replaced in tests only)."""

from __future__ import annotations

import io
import json
import shutil
import wave
from pathlib import Path
from typing import Any

import pytest

import scan2plan.gemini_adapter as gemini
from scan2plan import cli
from scan2plan.ai_proposals import FieldNoteTranscript
from scan2plan.llm_adapter import LlmUnavailableError
from scan2plan.workspace import WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="Brak systemowego ffmpeg")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", tmp_path / "flat.json")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16_000)
        out.writeframes(b"\x10\x20" * 16_000)
    (tmp_path / "note.wav").write_bytes(buffer.getvalue())
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-1234567890")
    return tmp_path


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> list[dict[str, Any]]:
    """Replace only the network call; parsing and validation stay real."""
    sent: list[dict[str, Any]] = []
    queue = list(answers)

    def fake(self: Any, payload: dict[str, Any]) -> str:
        sent.append({**payload, "model": self.model})
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)

    monkeypatch.setattr(gemini._GeminiClient, "generate", fake)
    return sent


def _proposal(quote: str, **operation: Any) -> dict[str, Any]:
    return {"operation": operation, "value_origin": "user_statement", "raw_source_excerpt": quote}


@needs_ffmpeg
def test_recording_to_proposal(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "Salon ma wysokość 2,75 m. Tu kiedyś była ściana."
    before = (workspace / "flat.json").read_bytes()
    sent = _answers(
        monkeypatch,
        text,
        {
            "proposals": [
                _proposal("Salon ma wysokość 2,75 m.", operation="update_room", room_id="room_salon", height_m=2.75),
                _proposal("Salon ma wysokość 2,75 m.", operation="update_room", room_id="room_x", height_m=2.75),
            ],
            "historical_declarations": [{"raw_source_excerpt": "Tu kiedyś była ściana.", "subject": "wall"}],
            "clarification_questions": [],
        },
    )
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace)]) == 0
    out = capsys.readouterr().out
    assert text in out and "Google" in out and "Sprawdź" in out
    saved = [p.relative_to(workspace).as_posix() for p in (workspace / "transcripts").iterdir()]
    assert len(saved) == 1 and saved[0] in out

    assert cli.main(["propose", "flat.json", saved[0], "--workspace", str(workspace)]) == 0
    out = capsys.readouterr().out
    assert "gotowa do podglądu" in out and "wymaga doprecyzowania" in out
    assert "Tu kiedyś była ściana." in out and "niczego nie zmienił" in out
    assert len(sent) == 2
    assert (workspace / "flat.json").read_bytes() == before


@needs_ffmpeg
def test_same_recording_is_not_paid_for_twice(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent = _answers(monkeypatch, "Notatka.", "Druga odpowiedź.")
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace)]) == 0
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace)]) == 1
    assert "już istnieje" in capsys.readouterr().err
    assert len(sent) == 1


def test_missing_key_stops_before_the_recording_is_touched(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace)]) == 1
    assert cli.main(["propose", "flat.json", "--text", "x", "--workspace", str(workspace)]) == 1
    assert capsys.readouterr().err.count("GEMINI_API_KEY") == 2
    assert not (workspace / "transcripts").exists()


@needs_ffmpeg
def test_failed_request_saves_nothing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _answers(monkeypatch, LlmUnavailableError("Brak połączenia"))
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace)]) == 1
    assert "Brak połączenia" in capsys.readouterr().err
    assert not (workspace / "transcripts").exists()


def test_typed_note_works_without_audio(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quote = "Salon ma wysokość 2,75 m."
    sent = _answers(
        monkeypatch,
        {"proposals": [_proposal(quote, operation="update_room", room_id="room_salon", height_m=2.75)]},
    )
    args = ["propose", "flat.json", "--text", quote, "--workspace", str(workspace), "--model", "gemini-3.1-flash-lite"]
    assert cli.main(args) == 0
    assert "gotowa do podglądu" in capsys.readouterr().out
    assert sent[0]["model"] == "gemini-3.1-flash-lite"


def test_too_long_note_gives_a_polish_message(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent = _answers(monkeypatch)
    assert cli.main(["propose", "flat.json", "--text", "a" * 20_001, "--workspace", str(workspace)]) == 1
    err = capsys.readouterr().err
    assert "zbyt długa" in err and "validation error" not in err and sent == []


@needs_ffmpeg
def test_paid_text_is_shown_even_when_it_cannot_be_saved(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (workspace / "transcripts").write_text("plik zamiast katalogu")
    monkeypatch.setattr(WorkspaceStore, "transcript_path", lambda self, _id: self.root / "transcripts2" / "n.json")
    (workspace / "transcripts2").symlink_to(workspace / "none")
    _answers(monkeypatch, "Opłacona treść.")
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace)]) == 1
    captured = capsys.readouterr()
    assert "Opłacona treść." in captured.out and "BŁĄD" in captured.err


def test_control_characters_from_the_model_do_not_reach_the_terminal(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _answers(monkeypatch, {"clarification_questions": [{"text_pl": "Czy\x1b[2J drzwi?"}]})
    assert cli.main(["propose", "flat.json", "--text", "Drzwi.", "--workspace", str(workspace)]) == 0
    out = capsys.readouterr().out
    assert "drzwi?" in out and "\x1b" not in out


@pytest.mark.parametrize("extra", [[], ["transcripts/a.json", "--text", "x"], ["--text", "  "]])
def test_note_must_be_given_exactly_once(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    sent = _answers(monkeypatch)
    assert cli.main(["propose", "flat.json", *extra, "--workspace", str(workspace)]) == 1
    assert "BŁĄD" in capsys.readouterr().err and sent == []


def test_invalid_project_is_not_sent(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copy(EXAMPLES_DIR / "apartment_invalid.json", workspace / "bad.json")
    sent = _answers(monkeypatch)
    assert cli.main(["propose", "bad.json", "--text", "Notatka.", "--workspace", str(workspace)]) == 1
    assert "BŁĄD" in capsys.readouterr().err and sent == []


def test_wrong_workspace_and_model(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace / "none")]) == 1
    assert cli.main(["transcribe", "../note.wav", "--workspace", str(workspace)]) == 1
    assert cli.main(["transcribe", "note.wav", "--workspace", str(workspace), "--model", "a b"]) == 1
    assert capsys.readouterr().err.count("BŁĄD") == 3


def test_stored_note_must_be_a_transcript(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["propose", "flat.json", "flat.json", "--workspace", str(workspace)]) == 1
    assert "transkrypc" in capsys.readouterr().err


def test_transcript_edited_by_hand_is_used(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = WorkspaceStore(workspace)
    store.write_transcript(FieldNoteTranscript(transcript_id="n", text="Poprawione.", origin="typed_text"))
    sent = _answers(monkeypatch, {})
    assert cli.main(["propose", "flat.json", "transcripts/n.json", "--workspace", str(workspace)]) == 0
    assert json.loads(sent[0]["input"])["transcript"] == "Poprawione."


def test_core_import_needs_no_optional_package_or_key() -> None:
    import subprocess
    import sys

    code = (
        "import os, sys; os.environ.pop('GEMINI_API_KEY', None); import scan2plan, scan2plan.cli; "
        "print('google' in sys.modules, 'faster_whisper' in sys.modules, 'fastapi' in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.split() == ["False", "False", "False"]
