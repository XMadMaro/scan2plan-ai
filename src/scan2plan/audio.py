"""Preparation of voice notes for transcription (v0.5 – TASK 005B).

The original recording is only read. The system ``ffmpeg`` decodes its first audio track to mono
16 kHz PCM through a pipe, so no temporary file is written, and the metadata a phone may add (such
as the place of recording) and any video track are left behind.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import threading
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from scan2plan.ai_proposals import FieldNoteTranscript
from scan2plan.underlay_import import compute_file_sha256
from scan2plan.workspace import WorkspaceStore

try:
    import resource
except ImportError:  # not available outside Unix
    resource = None  # type: ignore[assignment]

MAX_RECORDING_BYTES: int = 500 * 1024 * 1024
MAX_RECORDING_DURATION_S: int = 600
SAMPLE_RATE_HZ: int = 16_000
FFMPEG_TIMEOUT_S: float = 120.0
FFMPEG_MEMORY_BYTES: int = 2 * 1024 * 1024 * 1024
MAX_FFMPEG_MESSAGE_BYTES: int = 64 * 1024

_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".3gp"})


class RecordingError(ValueError):
    """The recording cannot be used (message in Polish)."""


class FfmpegMissingError(RecordingError):
    """The system ``ffmpeg`` is not installed."""


@dataclass(frozen=True)
class PreparedRecording:
    """Validated mono 16 kHz WAV together with the origin of the source file."""

    wav_bytes: bytes = field(repr=False)
    duration_s: float
    source_sha256: str
    origin: Literal["audio", "video"]
    warnings: tuple[str, ...] = ()


@runtime_checkable
class Transcriber(Protocol):
    """Replaceable speech-to-text engine. Its text is untrusted data."""

    def transcribe(self, recording: PreparedRecording) -> FieldNoteTranscript:
        """Return the transcript or raise ``LlmAdapterError``."""
        ...


def transcript_id_for(recording: PreparedRecording) -> str:
    """Stable id, so the same recording is not transcribed (and paid for) twice by accident."""
    return f"note_{recording.source_sha256[:12]}"


def _detect_demuxer(header: bytes) -> str | None:
    """Pick the ffmpeg demuxer from the file signature.

    Forcing it stops ffmpeg from guessing a playlist format, which could open other files or URLs.
    """
    if header[4:8] == b"ftyp":
        return "mov"
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "wav"
    if header[:4] == b"OggS":
        return "ogg"
    if header[:4] == b"fLaC":
        return "flac"
    if header[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if header[:5] == b"#!AMR":
        return "amr"
    if header[:3] == b"ID3":
        return "mp3"
    if len(header) > 1 and header[0] == 0xFF:
        if header[1] & 0xF6 == 0xF0:
            return "aac"
        if header[1] & 0xE0 == 0xE0:
            return "mp3"
    return None


def _run_ffmpeg(command: list[str]) -> tuple[int, bytes, bytes]:
    messages = bytearray()
    read_fd, write_fd = os.pipe()

    def keep_first_messages() -> None:
        # A damaged file can cause endless messages: read them all, so ffmpeg does not block, but keep few.
        with open(read_fd, "rb", buffering=0) as stream:
            while chunk := stream.read(65536):
                messages.extend(chunk[: MAX_FFMPEG_MESSAGE_BYTES - len(messages)])

    reader = threading.Thread(target=keep_first_messages, daemon=True)
    reader.start()
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=write_fd, shell=False
        )
    finally:
        os.close(write_fd)  # the reader ends when ffmpeg closes the last copy
    with process:
        try:
            if resource is not None and hasattr(resource, "prlimit"):
                try:
                    # Set just after the start: ffmpeg allocates nothing large before it, and
                    # ``preexec_fn`` is not safe in a program with threads.
                    resource.prlimit(
                        process.pid, resource.RLIMIT_AS, (FFMPEG_MEMORY_BYTES, FFMPEG_MEMORY_BYTES)
                    )
                except ProcessLookupError:
                    pass  # already finished
            stdout, _ = process.communicate(timeout=FFMPEG_TIMEOUT_S)
        except BaseException:
            process.kill()
            raise
    reader.join()
    return process.returncode, stdout, bytes(messages)


def _decode(path: Path, demuxer: str) -> tuple[bytes, bool]:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise FfmpegMissingError(
            "Brak programu ffmpeg, który odczytuje nagrania. W systemie Linux Mint zainstaluj go poleceniem: "
            "sudo apt install ffmpeg. Notatkę możesz też wpisać ręcznie."
        )
    command = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-protocol_whitelist", "file", "-threads", "1", "-f", demuxer, "-i", f"file:{path}",
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(SAMPLE_RATE_HZ),
        # One extra second is enough to tell "at the limit" from "over the limit".
        "-t", str(MAX_RECORDING_DURATION_S + 1), "-f", "s16le", "pipe:1",
    ]  # fmt: skip
    try:
        returncode, pcm, stderr = _run_ffmpeg(command)
    except subprocess.TimeoutExpired as exc:
        raise RecordingError("Przekroczono czas odczytu nagrania. Plik może być uszkodzony.") from exc
    except OSError as exc:
        raise RecordingError("Nie udało się uruchomić programu ffmpeg.") from exc
    if returncode != 0 or not pcm:
        raise RecordingError("Nie można odczytać nagrania: plik jest uszkodzony albo nie zawiera dźwięku.")
    return pcm, bool(stderr.strip())


def prepare_recording(store: WorkspaceStore, relative_path: str) -> PreparedRecording:
    """Read a recording from the workspace, check its limits, and decode it."""
    path = store.resolve_workspace_path(relative_path, must_exist=True)
    try:
        if not path.is_file():
            raise RecordingError("Wskazana ścieżka nie jest plikiem nagrania.")
        if path.stat().st_size > MAX_RECORDING_BYTES:
            raise RecordingError(
                f"Plik nagrania jest zbyt duży (limit: {MAX_RECORDING_BYTES // (1024 * 1024)} MB)."
            )
        with path.open("rb") as stream:
            demuxer = _detect_demuxer(stream.read(16))
        sha256 = compute_file_sha256(path)
    except OSError as exc:
        raise RecordingError("Nie udało się odczytać pliku nagrania.") from exc
    if demuxer is None:
        raise RecordingError(
            "Nieobsługiwany format nagrania. Dozwolone: M4A, MP3, WAV, OGG/Opus, FLAC, AAC, AMR, WebM, MP4, MOV."
        )

    pcm, damaged = _decode(path, demuxer)
    duration_s = len(pcm) / (2 * SAMPLE_RATE_HZ)
    if duration_s > MAX_RECORDING_DURATION_S:
        raise RecordingError(
            f"Nagranie jest dłuższe niż {MAX_RECORDING_DURATION_S / 60:g} min. Podziel je na krótsze notatki."
        )
    if not pcm.strip(b"\0"):
        raise RecordingError("Nagranie zawiera wyłącznie ciszę.")

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE_HZ)
        out.writeframes(pcm)
    return PreparedRecording(
        wav_bytes=buffer.getvalue(),
        duration_s=duration_s,
        source_sha256=sha256,
        origin="video" if path.suffix.lower() in _VIDEO_EXTENSIONS else "audio",
        warnings=("Plik ma uszkodzone fragmenty – część wypowiedzi mogła zostać pominięta.",) if damaged else (),
    )
