"""TASK 005B tests: recording preparation with the real system ffmpeg, and transcript storage."""

from __future__ import annotations

import hashlib
import io
import math
import os
import shutil
import struct
import subprocess
import time
import wave
from pathlib import Path

import pytest

import scan2plan.audio as audio
from scan2plan.ai_proposals import FieldNoteTranscript
from scan2plan.audio import (
    FfmpegMissingError,
    PreparedRecording,
    RecordingError,
    prepare_recording,
    transcript_id_for,
)
from scan2plan.workspace import (
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceSecurityError,
    WorkspaceStore,
)

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="Brak systemowego ffmpeg")
SHA = "a" * 64


def _tone(seconds: float, rate: int = 44_100, channels: int = 2, amplitude: int = 12_000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(
            b"".join(
                struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 440 * i / rate))) * channels
                for i in range(int(seconds * rate))
            )
        )
    return buffer.getvalue()


@pytest.fixture
def store(tmp_path: Path) -> WorkspaceStore:
    return WorkspaceStore(tmp_path)


def _encode(store: WorkspaceStore, name: str, *options: str, seconds: float = 1.5) -> str:
    source = store.root / "source.wav"
    source.write_bytes(_tone(seconds))
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(source), *options, str(store.root / name)],
        check=True,
        timeout=60,
    )
    source.unlink()
    return name


def _fake_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "ffmpeg"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


# ---------------------------------------------------------------------------
# Real ffmpeg
# ---------------------------------------------------------------------------

@needs_ffmpeg
@pytest.mark.parametrize(
    ("name", "options"),
    [
        ("note.wav", ()),
        ("note.m4a", ("-c:a", "aac")),
        ("note.mp3", ("-c:a", "libmp3lame")),
        ("note.ogg", ("-c:a", "libopus")),
        ("note.flac", ("-c:a", "flac")),
        ("note.aac", ("-c:a", "aac", "-f", "adts")),
        ("note.webm", ("-c:a", "libopus")),
    ],
)
def test_common_formats_become_mono_16k_wav(
    store: WorkspaceStore, name: str, options: tuple[str, ...]
) -> None:
    rel = _encode(store, name, *options)
    original = (store.root / rel).read_bytes()

    recording = prepare_recording(store, rel)

    with wave.open(io.BytesIO(recording.wav_bytes)) as decoded:
        assert (decoded.getnchannels(), decoded.getsampwidth(), decoded.getframerate()) == (1, 2, 16_000)
        assert decoded.getnframes() / 16_000 == pytest.approx(recording.duration_s)
    assert recording.duration_s == pytest.approx(1.5, abs=0.15)
    assert recording.source_sha256 == hashlib.sha256(original).hexdigest()
    assert recording.origin == "audio"
    assert recording.warnings == ()
    # The original is neither changed nor removed, and nothing else is left in the workspace.
    assert [p.name for p in store.root.iterdir()] == [name]
    assert (store.root / rel).read_bytes() == original


@needs_ffmpeg
def test_video_gives_only_its_sound(store: WorkspaceStore) -> None:
    rel = _encode(
        store, "film.mp4", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1.5", "-c:v", "mpeg4", "-c:a", "aac", "-shortest"
    )
    recording = prepare_recording(store, rel)
    assert recording.origin == "video"
    assert recording.duration_s == pytest.approx(1.5, abs=0.2)


@needs_ffmpeg
def test_location_metadata_is_not_carried_over(store: WorkspaceStore) -> None:
    rel = _encode(store, "note.m4a", "-c:a", "aac", "-metadata", "comment=GPS+52.2297+021.0122", "-metadata", "title=TAJNE")
    assert b"52.2297" in (store.root / rel).read_bytes()
    wav = prepare_recording(store, rel).wav_bytes
    assert b"52.2297" not in wav and b"TAJNE" not in wav


@needs_ffmpeg
def test_recording_over_the_time_limit_is_refused_not_cut(
    store: WorkspaceStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = _encode(store, "long.wav", seconds=3.0)
    monkeypatch.setattr(audio, "MAX_RECORDING_DURATION_S", 2)
    with pytest.raises(RecordingError, match="dłuższe niż"):
        prepare_recording(store, rel)


@needs_ffmpeg
def test_exact_time_limit_is_accepted(store: WorkspaceStore, monkeypatch: pytest.MonkeyPatch) -> None:
    rel = _encode(store, "edge.wav", seconds=2.0)
    monkeypatch.setattr(audio, "MAX_RECORDING_DURATION_S", 2)
    assert prepare_recording(store, rel).duration_s == pytest.approx(2.0)


@needs_ffmpeg
def test_video_without_sound_is_refused(store: WorkspaceStore) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1",
         "-c:v", "mpeg4", str(store.root / "mute.mp4")],
        check=True, timeout=60,
    )
    with pytest.raises(RecordingError, match="nie zawiera dźwięku"):
        prepare_recording(store, "mute.mp4")


@needs_ffmpeg
def test_digital_silence_is_refused_before_anything_is_sent(store: WorkspaceStore) -> None:
    (store.root / "silent.wav").write_bytes(_tone(1.0, amplitude=0))
    with pytest.raises(RecordingError, match="cisz"):
        prepare_recording(store, "silent.wav")


@needs_ffmpeg
def test_damaged_file_is_refused(store: WorkspaceStore) -> None:
    (store.root / "broken.m4a").write_bytes(b"\x00\x00\x00\x20ftypM4A " + b"\x11" * 500)
    with pytest.raises(RecordingError) as caught:
        prepare_recording(store, "broken.m4a")
    assert str(store.root) not in str(caught.value)


@needs_ffmpeg
def test_partly_damaged_recording_carries_a_warning(store: WorkspaceStore) -> None:
    rel = _encode(store, "note.flac", "-c:a", "flac", seconds=3.0)
    data = bytearray((store.root / rel).read_bytes())
    middle = len(data) // 2
    data[middle : middle + 400] = b"\x55" * 400
    (store.root / rel).write_bytes(data)
    assert any("uszkodzone" in w for w in prepare_recording(store, rel).warnings)


@needs_ffmpeg
def test_playlist_cannot_pull_in_other_files(store: WorkspaceStore, tmp_path_factory: pytest.TempPathFactory) -> None:
    secret = tmp_path_factory.mktemp("outside") / "secret.wav"
    secret.write_bytes(_tone(1.0))
    for name, text in (
        ("list.m3u8", f"#EXTM3U\n#EXTINF:1,\nfile://{secret}\n#EXT-X-ENDLIST\n"),
        ("list.wav", f"ffconcat version 1.0\nfile '{secret}'\n"),
    ):
        (store.root / name).write_text(text)
        with pytest.raises(RecordingError, match="Nieobsługiwany format"):
            prepare_recording(store, name)


@needs_ffmpeg
def test_option_like_and_unusual_names_are_plain_files(store: WorkspaceStore) -> None:
    for name in ("-i.wav", "notatka z łazienki; rm -rf $(x).wav", "http:x.wav"):
        (store.root / name).write_bytes(_tone(0.5))
        assert prepare_recording(store, name).duration_s == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# File checks and process limits
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("content", [b"", b"abc", b"%PDF-1.7 not audio", b"RIFF\x00\x00\x00\x00AVI LIST"])
def test_other_file_types_are_refused(store: WorkspaceStore, content: bytes) -> None:
    (store.root / "x.mp3").write_bytes(content)
    with pytest.raises(RecordingError):
        prepare_recording(store, "x.mp3")


def test_size_limit(store: WorkspaceStore, monkeypatch: pytest.MonkeyPatch) -> None:
    (store.root / "big.wav").write_bytes(_tone(0.1))
    monkeypatch.setattr(audio, "MAX_RECORDING_BYTES", 100)
    with pytest.raises(RecordingError, match="zbyt duż"):
        prepare_recording(store, "big.wav")


@pytest.mark.parametrize("path", ["../x.wav", "/etc/passwd", "a/../../x.wav", "http://example.com/x.wav"])
def test_paths_outside_the_workspace_are_refused(store: WorkspaceStore, path: str) -> None:
    with pytest.raises(WorkspaceSecurityError):
        prepare_recording(store, path)


def test_symlink_leaving_the_workspace_is_refused(
    store: WorkspaceStore, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "x.wav"
    outside.write_bytes(_tone(0.1))
    (store.root / "link.wav").symlink_to(outside)
    with pytest.raises(WorkspaceSecurityError):
        prepare_recording(store, "link.wav")


def test_missing_file_and_directory(store: WorkspaceStore) -> None:
    with pytest.raises(WorkspaceNotFoundError):
        prepare_recording(store, "none.wav")
    (store.root / "dir.wav").mkdir()
    with pytest.raises((WorkspaceError, RecordingError)):
        prepare_recording(store, "dir.wav")


def test_missing_ffmpeg_is_an_explicit_error(store: WorkspaceStore, monkeypatch: pytest.MonkeyPatch) -> None:
    (store.root / "x.wav").write_bytes(_tone(0.1))
    monkeypatch.setenv("PATH", str(store.root / "empty"))
    with pytest.raises(FfmpegMissingError, match="ffmpeg"):
        prepare_recording(store, "x.wav")


def test_hanging_ffmpeg_is_stopped(
    store: WorkspaceStore, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_ffmpeg(tmp_path_factory.mktemp("fake"), monkeypatch, "exec sleep 30")
    monkeypatch.setattr(audio, "FFMPEG_TIMEOUT_S", 0.3)
    (store.root / "x.wav").write_bytes(_tone(0.1))
    started = time.monotonic()
    with pytest.raises(RecordingError, match="czas"):
        prepare_recording(store, "x.wav")
    assert time.monotonic() - started < 5


@needs_ffmpeg
@pytest.mark.skipif(not hasattr(__import__("resource"), "prlimit"), reason="prlimit tylko w systemie Linux")
def test_memory_limit_is_applied_to_ffmpeg(
    store: WorkspaceStore, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_ffmpeg(tmp_path_factory.mktemp("fake"), monkeypatch, "sleep 0.3; ulimit -v >&2; printf '\\001\\002'")
    monkeypatch.setattr(audio, "FFMPEG_MEMORY_BYTES", 512 * 1024 * 1024)
    (store.root / "x.wav").write_bytes(_tone(0.1))
    seen: list[bytes] = []
    real = audio._run_ffmpeg

    def spy(command: list[str]) -> tuple[int, bytes, bytes]:
        result = real(command)
        seen.append(result[2])
        return result

    monkeypatch.setattr(audio, "_run_ffmpeg", spy)
    prepare_recording(store, "x.wav")
    assert seen[0].strip() == str(512 * 1024).encode()


def test_recording_bytes_stay_out_of_repr() -> None:
    recording = PreparedRecording(wav_bytes=b"SEKRET", duration_s=1.0, source_sha256=SHA, origin="audio")
    assert "SEKRET" not in repr(recording)


# ---------------------------------------------------------------------------
# Transcript storage
# ---------------------------------------------------------------------------

def _transcript(transcript_id: str = "note_1", text: str = "Salon ma wysokość 2,75 m.") -> FieldNoteTranscript:
    return FieldNoteTranscript(
        transcript_id=transcript_id, text=text, origin="audio", source_file_sha256=SHA, transcription_model="m"
    )


def test_transcript_roundtrip(store: WorkspaceStore) -> None:
    path = store.write_transcript(_transcript())
    assert store.to_relative_posix(path) == "transcripts/note_1.json"
    assert store.read_transcript("transcripts/note_1.json") == _transcript()
    assert store.list_projects() == []
    assert [p.name for p in path.parent.iterdir()] == ["note_1.json"]


def test_corrected_transcript_is_never_overwritten(store: WorkspaceStore) -> None:
    path = store.write_transcript(_transcript())
    path.write_text(_transcript(text="Poprawione ręcznie 2,85 m.").model_dump_json())
    with pytest.raises(WorkspaceConflictError):
        store.write_transcript(_transcript())
    assert store.read_transcript("transcripts/note_1.json").text == "Poprawione ręcznie 2,85 m."


@pytest.mark.parametrize("bad_id", ["../evil", "a/b", ".hidden", "x" * 200, "ą"])
def test_transcript_id_cannot_choose_the_path(store: WorkspaceStore, bad_id: str) -> None:
    with pytest.raises(WorkspaceError):
        store.write_transcript(_transcript(bad_id))
    assert list(store.root.rglob("*.json")) == []


def test_transcripts_symlink_out_of_the_workspace_is_refused(
    store: WorkspaceStore, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (store.root / "transcripts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorkspaceSecurityError):
        store.write_transcript(_transcript())
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("content", [b"{", b"\xff\xfe", b"{}", b'{"transcript_id":"a","text":"b","origin":"audio"}'])
def test_invalid_transcript_file(store: WorkspaceStore, content: bytes) -> None:
    (store.root / "t.json").write_bytes(content)
    with pytest.raises(WorkspaceError) as caught:
        store.read_transcript("t.json")
    assert caught.value.code == "INVALID_TRANSCRIPT_JSON"


def test_transcript_id_depends_only_on_the_recording() -> None:
    one = PreparedRecording(wav_bytes=b"1", duration_s=1.0, source_sha256="ab" * 32, origin="audio")
    assert transcript_id_for(one) == "note_" + "ab" * 6
