"""Workspace-jailed project storage with symlink defense, atomic saves, and conflict detection (v0.4 – TASK 004B).

Security guarantees:
- All project reads, writes, directory listings, and archival underlay asset resolutions
  are strictly confined to the configured `--workspace` directory.
- External URLs, absolute escape paths, null bytes, path traversal (`..`), and symlinks
  pointing outside the workspace are rejected with `WorkspaceSecurityError`.
- Writes are atomic (`tmp` in target directory -> `fsync` -> `os.replace`) and refuse to
  write through symlinks, overwrite existing files without consent, or silently clobber
  files modified outside the editor (`EXTERNAL_FILE_CONFLICT`).
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import posixpath
import re
import stat
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timezone
from pathlib import Path
from typing import Literal

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows fallback
    _fcntl = None  # type: ignore[assignment]

from pydantic import BaseModel, ConfigDict, ValidationError

from scan2plan.ai_proposals import FieldNoteTranscript
from scan2plan.change_history import (
    MAX_CHANGE_LOG_ENTRIES,
    MAX_EVENT_IDS,
    MAX_PROJECT_SNAPSHOTS,
    ChangeEventKind,
    ChangeHistoryError,
    PersistentChangeEntry,
    ProjectChangeLog,
    ProjectLineage,
    SnapshotRecord,
    apartment_sha256,
    append_change_entry,
    append_snapshot_record,
    clone_apartment_to_state,
    create_empty_change_log,
    sidecar_filename_for_path,
    snapshot_dir_name_for_path,
)
from scan2plan.documentation import (
    ALLOWED_PHOTO_EXTENSIONS,
    MAX_PHOTO_UPLOAD_BYTES,
    DocumentationDossier,
    DocumentationError,
    dossier_filename_for_path,
)
from scan2plan.models import Apartment, ApartmentState, NonBlankStr
from scan2plan.pilot_models import SAFE_PILOT_ID_RE, PilotCase, utc_now_iso
from scan2plan.takeoff_models import TakeoffProfile
from scan2plan.underlay_import import compute_file_sha256
from scan2plan.validation import validate_apartment

MAX_PROJECT_JSON_BYTES: int = 20 * 1024 * 1024  # 20 MB safety guard
MAX_UNDERLAY_UPLOAD_BYTES: int = 25 * 1024 * 1024  # 25 MB safety guard
MAX_RECORDING_UPLOAD_BYTES: int = 50 * 1024 * 1024  # 50 MB safety guard for JSON base64 upload
MAX_TRANSCRIPT_JSON_BYTES: int = 5 * 1024 * 1024  # 5 MB safety guard
MAX_DOSSIER_JSON_BYTES: int = 5 * 1024 * 1024  # 5 MB safety guard
MAX_CHANGE_LOG_JSON_BYTES: int = 10 * 1024 * 1024  # 10 MB safety guard
MAX_TAKEOFF_PROFILE_JSON_BYTES: int = 2 * 1024 * 1024  # 2 MB safety guard
MAX_PILOT_JSON_BYTES: int = 2 * 1024 * 1024  # 2 MB safety guard
MAX_DOCUMENT_FILE_BYTES: int = 25 * 1024 * 1024  # 25 MB safety guard
MAX_CONTEXT_ASSET_BYTES: int = 10 * 1024 * 1024  # 10 MB safety guard
_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
_SAFE_ENTITY_SEG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
ALLOWED_UNDERLAY_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".dxf"})
ALLOWED_RECORDING_EXTENSIONS: frozenset[str] = frozenset(
    {".m4a", ".mp3", ".wav", ".ogg", ".opus", ".flac", ".aac", ".amr", ".webm", ".mp4", ".mov", ".mkv", ".3gp"}
)
_SAFE_UNDERLAY_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_TRANSCRIPT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SAFE_SNAPSHOT_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_IGNORED_DIR_NAMES = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"})
_PROJECT_LIST_EXCLUDED_DIRS = frozenset(
    {
        "history",
        "snapshots",
        "dossiers",
        "transcripts",
        "takeoffs",
        "pilots",
        "catalog",
        "documents",
        "context",
        ".locks",
    }
)
_EXTERNAL_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://|^(?:data|javascript|file):", re.IGNORECASE)
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class WorkspaceError(ValueError):
    """Base error for workspace operations."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class WorkspaceSecurityError(WorkspaceError):
    """Raised on path traversal, symlink escape, external URL, or forbidden path access."""


class WorkspaceConflictError(WorkspaceError):
    """Raised on accidental overwrite or external on-disk file modification conflict."""


class TranscriptWriteInProgressError(WorkspaceConflictError):
    """Raised when reading a transcript file that is currently being created atomically."""

    def __init__(self, message: str) -> None:
        super().__init__("TRANSCRIPT_WRITE_IN_PROGRESS", message)


class WorkspaceNotFoundError(FileNotFoundError):
    """Raised when a requested project or asset does not exist inside the workspace."""

    def __init__(self, message: str) -> None:
        self.code = "FILE_NOT_FOUND"
        super().__init__(message)


class TakeoffProfileSidecar(BaseModel):
    """Sidecar wrapper binding a ``TakeoffProfile`` to one workspace project path and project_id."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    project_id: NonBlankStr
    linked_relative_path: NonBlankStr
    profile: TakeoffProfile
    updated_at_utc: str


class UnderlayFileSummary(BaseModel):
    """Metadata summary of an archival underlay file inside the workspace."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: str
    filename: str
    extension: str
    size_bytes: int
    modified_at_utc: str


class RecordingSummary(BaseModel):
    """Metadata summary of an audio/video recording file inside the workspace."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: str
    filename: str
    extension: str
    size_bytes: int
    modified_at_utc: str


class TranscriptSummary(BaseModel):
    """Metadata summary of a saved voice-note transcript inside the workspace."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    transcript_id: str
    relative_path: str
    origin: str
    language: str
    preview_text: str
    size_bytes: int
    modified_at_utc: str


class ProjectSummary(BaseModel):
    """Metadata summary of a single Apartment JSON file inside the workspace."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: str
    filename: str
    project_id: str
    name: str
    schema_version: str
    state: str
    room_count: int
    has_underlay: bool
    is_valid_apartment: bool
    size_bytes: int
    modified_at_utc: str
    sha256: str


def _reject_unsafe_raw_string(raw_path: str, label: str = "ścieżka") -> str:
    if "\x00" in raw_path or "\r" in raw_path or "\n" in raw_path:
        raise WorkspaceSecurityError("PATH_TRAVERSAL", f"Niedozwolone znaki sterujące w {label}.")
    cleaned = raw_path.strip()
    if not cleaned:
        raise WorkspaceSecurityError("INVALID_PATH", f"Pusta {label} pliku.")
    if _EXTERNAL_URL_RE.match(cleaned) or cleaned.startswith("//") or cleaned.startswith("\\\\"):
        raise WorkspaceSecurityError(
            "EXTERNAL_URL_FORBIDDEN",
            f"Zewnętrzne adresy URL i ścieżki sieciowe są zabronione ({label}).",
        )
    return cleaned


def _check_no_symlink_escape(root: Path, candidate: Path, *, forbid_final_symlink: bool = False) -> Path:
    """Verify every existing prefix component and the resolved target stay inside `root`."""
    try:
        rel_parts = candidate.relative_to(root).parts
    except ValueError as exc:
        raise WorkspaceSecurityError(
            "PATH_TRAVERSAL",
            "Ścieżka wykracza poza dozwolony katalog roboczy (--workspace).",
        ) from exc

    current = root
    for idx, part in enumerate(rel_parts):
        if part in ("", ".", ".."):
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Niedozwolony segment ścieżki ('..') poza katalogiem roboczym.",
            )
        current = current / part
        is_last = idx == len(rel_parts) - 1
        try:
            is_link = current.is_symlink()
        except NotADirectoryError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE",
                "Element ścieżki nadrzędnej jest zwykłym plikiem, a nie katalogiem.",
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "INVALID_PATH",
                "Nieprawidłowa lub zbyt długa ścieżka pliku w katalogu roboczym.",
            ) from exc
        if is_link:
            if is_last and forbid_final_symlink:
                raise WorkspaceSecurityError(
                    "SYMLINK_ESCAPE",
                    "Zapis bezpośrednio przez link symboliczny jest zabroniony ze względów bezpieczeństwa.",
                )
            try:
                resolved_step = current.resolve()
            except RuntimeError as exc:
                raise WorkspaceSecurityError(
                    "SYMLINK_ESCAPE",
                    "Wykryto pętlę linków symbolicznych w ścieżce pliku.",
                ) from exc
            except OSError as exc:
                raise WorkspaceError(
                    "INVALID_PATH",
                    "Nie udało się bezpiecznie rozwiązać linku symbolicznego.",
                ) from exc
            if not resolved_step.is_relative_to(root):
                raise WorkspaceSecurityError(
                    "SYMLINK_ESCAPE",
                    "Link symboliczny prowadzi poza dozwolony katalog roboczy (--workspace).",
                )

    try:
        resolved = candidate.resolve()
    except RuntimeError as exc:
        raise WorkspaceSecurityError(
            "SYMLINK_ESCAPE",
            "Wykryto pętlę linków symbolicznych w ścieżce pliku.",
        ) from exc
    except NotADirectoryError as exc:
        raise WorkspaceSecurityError(
            "INVALID_FILE_TYPE",
            "Element ścieżki nadrzędnej jest zwykłym plikiem, a nie katalogiem.",
        ) from exc
    except OSError as exc:
        raise WorkspaceError(
            "INVALID_PATH",
            "Nieprawidłowa lub zbyt długa ścieżka pliku w katalogu roboczym.",
        ) from exc
    if not resolved.is_relative_to(root):
        raise WorkspaceSecurityError(
            "SYMLINK_ESCAPE",
            "Docelowa ścieżka po rozwinięciu linków wykracza poza katalog roboczy (--workspace).",
        )
    return resolved


def _write_atomic(target: Path, payload_bytes: bytes, error_message: str) -> None:
    """Write next to ``target``, flush to disk, then swap; a failure leaves the old file intact."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=".scan2plan_tmp_",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(payload_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise WorkspaceError("IO_ERROR", error_message) from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


class WorkspaceStore:
    """Workspace-confined project and underlay asset store."""

    def __init__(self, root: Path) -> None:
        if not root.exists() or not root.is_dir():
            raise WorkspaceNotFoundError(
                f"Katalog roboczy (--workspace) nie istnieje lub nie jest katalogiem: '{root}'."
            )
        self._root: Path = root.resolve(strict=True)

    @property
    def root(self) -> Path:
        return self._root

    def to_relative_posix(self, path: Path) -> str:
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError) as exc:
            raise WorkspaceSecurityError(
                "SYMLINK_ESCAPE",
                "Nie można bezpiecznie rozwiązać ścieżki w katalogu roboczym.",
            ) from exc
        if not resolved.is_relative_to(self._root):
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Ścieżka znajduje się poza katalogiem roboczym (--workspace).",
            )
        return resolved.relative_to(self._root).as_posix()

    def resolve_workspace_path(
        self,
        raw_path: str,
        *,
        require_json: bool = False,
        must_exist: bool = False,
        forbid_final_symlink: bool = False,
    ) -> Path:
        """Validate a client-supplied relative path strictly inside `self.root`."""
        cleaned = _reject_unsafe_raw_string(raw_path, "ścieżka projektu")
        normalized = cleaned.replace("\\", "/")

        if normalized.startswith("/") or _WIN_DRIVE_RE.match(normalized) or Path(normalized).is_absolute():
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Wymagana jest ścieżka względna wewnątrz katalogu roboczego (--workspace).",
            )
        if normalized.endswith("/"):
            raise WorkspaceSecurityError(
                "INVALID_PATH",
                "Ścieżka pliku projektu nie może kończyć się znakiem '/'.",
            )

        parts = [p for p in normalized.split("/") if p != ""]
        if not parts or any(p in (".", "..") for p in parts):
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Ścieżka projektu zawiera niedozwolone odwołania względne ('..').",
            )

        candidate = self._root.joinpath(*parts)
        resolved = _check_no_symlink_escape(
            self._root, candidate, forbid_final_symlink=forbid_final_symlink
        )

        if require_json and resolved.suffix.lower() != ".json":
            raise WorkspaceSecurityError(
                "INVALID_PROJECT_EXTENSION",
                "Plik projektu musi mieć rozszerzenie '.json'.",
            )

        if must_exist:
            try:
                exists = resolved.exists()
            except OSError as exc:
                raise WorkspaceError(
                    "INVALID_PATH",
                    "Nieprawidłowa ścieżka pliku w katalogu roboczym.",
                ) from exc
            if not exists:
                raise WorkspaceNotFoundError(
                    f"Nie znaleziono pliku '{'/'.join(parts)}' w katalogu roboczym."
                )
            try:
                st = resolved.stat()
            except OSError as exc:
                raise WorkspaceError(
                    "INVALID_PATH",
                    "Nie można odczytać metadanych pliku w katalogu roboczym.",
                ) from exc
            if not stat.S_ISREG(st.st_mode):
                raise WorkspaceSecurityError(
                    "INVALID_FILE_TYPE",
                    "Wskazana ścieżka nie jest zwykłym plikiem.",
                )

        return resolved

    def resolve_underlay_asset(
        self,
        raw_path: str,
        *,
        project_file: Path,
        fallback_base_dir: Path | None = None,
    ) -> Path:
        """Resolve an underlay asset strictly inside `self.root`, rejecting symlinks/URLs outside."""
        cleaned = _reject_unsafe_raw_string(raw_path, "ścieżka podkładu")
        normalized = cleaned.replace("\\", "/")
        if _WIN_DRIVE_RE.match(normalized):
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Ścieżka podkładu zawiera niedozwolony identyfikator dysku.",
            )
        if normalized.endswith("/"):
            raise WorkspaceSecurityError(
                "INVALID_PATH",
                "Ścieżka podkładu nie może kończyć się znakiem '/'.",
            )
        p = Path(normalized)

        candidates: list[Path] = []
        if p.is_absolute():
            candidates.append(p)
        else:
            candidates.append(project_file.parent / p)
            if fallback_base_dir is not None and fallback_base_dir != project_file.parent:
                candidates.append(fallback_base_dir / p)
            candidates.append(self._root / p)

        # Evaluate candidates in priority order; try fallback_base_dir if project_file.parent
        # is shallower after save-as, while still blocking any symlink escape immediately.
        last_missing: Path | None = None
        saw_escape = False
        had_safe_candidate = False
        for cand in candidates:
            if p.is_absolute():
                try:
                    resolved_abs = cand.resolve()
                except RuntimeError as exc:
                    raise WorkspaceSecurityError(
                        "SYMLINK_ESCAPE",
                        "Wykryto pętlę linków symbolicznych w ścieżce pliku podkładu.",
                    ) from exc
                except OSError as exc:
                    raise WorkspaceError(
                        "INVALID_PATH",
                        "Nieprawidłowa ścieżka pliku podkładu.",
                    ) from exc
                if not resolved_abs.is_relative_to(self._root):
                    saw_escape = True
                    continue
                had_safe_candidate = True
                try:
                    exists_abs = resolved_abs.exists()
                except OSError as exc:
                    raise WorkspaceError(
                        "INVALID_PATH",
                        "Nieprawidłowa ścieżka pliku podkładu.",
                    ) from exc
                if not exists_abs:
                    last_missing = resolved_abs
                    continue
                try:
                    st = resolved_abs.stat()
                except OSError as exc:
                    raise WorkspaceError(
                        "INVALID_PATH",
                        "Nie można odczytać metadanych zasobu podkładu.",
                    ) from exc
                if not stat.S_ISREG(st.st_mode):
                    raise WorkspaceSecurityError(
                        "INVALID_FILE_TYPE",
                        "Zasób podkładu nie jest zwykłym plikiem.",
                    )
                return resolved_abs

            # Relative path: allow sibling relative refs like "../images/plan.png" ONLY if inside self._root
            norm_path = Path(os.path.normpath(str(cand)))
            if not norm_path.is_relative_to(self._root):
                saw_escape = True
                continue
            resolved_rel = _check_no_symlink_escape(self._root, norm_path)
            had_safe_candidate = True
            try:
                exists_rel = resolved_rel.exists()
            except OSError as exc:
                raise WorkspaceError(
                    "INVALID_PATH",
                    "Nieprawidłowa ścieżka pliku podkładu.",
                ) from exc
            if exists_rel:
                try:
                    st = resolved_rel.stat()
                except OSError as exc:
                    raise WorkspaceError(
                        "INVALID_PATH",
                        "Nie można odczytać metadanych zasobu podkładu.",
                    ) from exc
                if not stat.S_ISREG(st.st_mode):
                    raise WorkspaceSecurityError(
                        "INVALID_FILE_TYPE",
                        "Zasób podkładu nie jest zwykłym plikiem.",
                    )
                return resolved_rel
            last_missing = resolved_rel

        if saw_escape and not had_safe_candidate:
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Ścieżka podkładu wykracza poza katalog roboczy (--workspace).",
            )

        raise WorkspaceNotFoundError(
            f"Nie znaleziono pliku podkładu '{cleaned}' wewnątrz katalogu roboczego"
            + (f" ({last_missing.name})." if last_missing is not None else ".")
        )

    def _inspect_project_file(self, path: Path) -> ProjectSummary | None:
        try:
            st = path.stat()
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_PROJECT_JSON_BYTES:
                return None
            raw_bytes = path.read_bytes()
            data = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None

        if not isinstance(data, dict):
            return None
        # Distinguish Apartment JSON files from auxiliary specs (calibration/vectorization/measurements)
        required_keys = {"project_id", "vertices", "boundary_segments", "rooms"}
        if not required_keys.issubset(data.keys()):
            return None

        try:
            apt = Apartment.model_validate(data)
        except ValidationError:
            return None

        report = validate_apartment(apt)
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
        return ProjectSummary(
            relative_path=self.to_relative_posix(path),
            filename=path.name,
            project_id=apt.project_id,
            name=apt.name,
            schema_version=apt.schema_version,
            state=apt.state.value,
            room_count=len(apt.rooms),
            has_underlay=apt.underlay is not None,
            is_valid_apartment=report.is_valid,
            size_bytes=st.st_size,
            modified_at_utc=mtime,
            sha256=sha256,
        )

    def list_projects(self) -> list[ProjectSummary]:
        """List all Apartment JSON files strictly inside the workspace without following symlinks."""
        results: list[ProjectSummary] = []
        for dirpath, dirnames, filenames in os.walk(self._root, followlinks=False):
            # Prune hidden/ignored dirs and symlinked directories
            current_dir = Path(dirpath)
            pruned: list[str] = []
            for dname in sorted(dirnames):
                if dname in _IGNORED_DIR_NAMES or dname.startswith("."):
                    continue
                if current_dir == self._root and dname.lower() in _PROJECT_LIST_EXCLUDED_DIRS:
                    continue
                sub = current_dir / dname
                if sub.is_symlink():
                    continue
                pruned.append(dname)
            dirnames[:] = pruned

            for fname in sorted(filenames):
                if not fname.lower().endswith(".json") or fname.startswith("."):
                    continue
                fpath = current_dir / fname
                if fpath.is_symlink():
                    continue
                summary = self._inspect_project_file(fpath)
                if summary is not None:
                    results.append(summary)

        results.sort(key=lambda item: item.relative_path)
        return results

    def _read_regular_file_bounded(self, path: Path, max_bytes: int, label: str) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise WorkspaceSecurityError(
                    "SYMLINK_ESCAPE",
                    f"Odczyt {label} przez link symboliczny jest zabroniony.",
                ) from exc
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise WorkspaceSecurityError(
                    "INVALID_FILE_TYPE",
                    f"Ścieżka {label} nie wskazuje na zwykły plik.",
                )
            if st.st_size > max_bytes:
                raise WorkspaceSecurityError(
                    "FILE_TOO_LARGE",
                    f"Plik {label} przekracza dopuszczalny limit rozmiaru ({max_bytes} B).",
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise WorkspaceSecurityError(
                        "FILE_TOO_LARGE",
                        f"Plik {label} przekracza dopuszczalny limit rozmiaru ({max_bytes} B).",
                    )
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    @contextmanager
    def _file_lock(self, lock_key: str) -> Iterator[None]:
        if _fcntl is None:
            yield
            return
        lock_dir = self._root / ".locks"
        if lock_dir.is_symlink() or (lock_dir.exists() and not lock_dir.is_dir()):
            raise WorkspaceSecurityError(
                "SYMLINK_ESCAPE", "Katalog blokad '.locks' nie jest zwykłym katalogiem."
            )
        lock_dir.mkdir(parents=True, exist_ok=True)
        _check_no_symlink_escape(self._root, lock_dir, forbid_final_symlink=True)
        digest = hashlib.sha256(lock_key.encode("utf-8")).hexdigest()[:24]
        lock_path = lock_dir / f"{digest}.lock"
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise WorkspaceSecurityError(
                    "SYMLINK_ESCAPE", "Plik blokady nie może być linkiem symbolicznym."
                ) from exc
            raise
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX)
            yield
        finally:
            try:
                _fcntl.flock(fd, _fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def read_apartment(self, rel_path: str) -> tuple[Path, Apartment, str]:
        """Read and parse an Apartment JSON file strictly inside the workspace."""
        resolved = self.resolve_workspace_path(rel_path, require_json=True, must_exist=True)
        try:
            raw_bytes = self._read_regular_file_bounded(resolved, MAX_PROJECT_JSON_BYTES, "projektu")
        except FileNotFoundError as exc:
            raise WorkspaceNotFoundError(
                f"Nie znaleziono pliku projektu '{rel_path}' w przestrzeni roboczej."
            ) from exc
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się odczytać pliku projektu.") from exc
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        try:
            text = raw_bytes.decode("utf-8")
            apt = Apartment.model_validate_json(text)
        except (UnicodeDecodeError, ValidationError, ValueError) as exc:
            raise WorkspaceError(
                "INVALID_PROJECT_JSON",
                f"Nie można wczytać pliku projektu jako modelu Apartment: {exc}",
            ) from exc
        return resolved, apt, sha256

    def check_external_change(self, resolved_path: Path, expected_sha256: str) -> bool:
        """Return True if the file was deleted or modified on disk since expected_sha256."""
        if not resolved_path.is_file():
            return True
        try:
            return compute_file_sha256(resolved_path) != expected_sha256
        except OSError:
            return True

    def write_apartment_atomic(
        self,
        rel_path: str,
        apartment: Apartment,
        *,
        expected_sha256: str | None = None,
        create_only: bool = False,
        allow_overwrite: bool = False,
        force_external_conflict: bool = False,
        _allow_reserved_dir: bool = False,
    ) -> tuple[Path, str]:
        """Atomically write an Apartment JSON file inside the workspace with overwrite & conflict guards."""
        target = self.resolve_workspace_path(
            rel_path,
            require_json=True,
            must_exist=False,
            forbid_final_symlink=True,
        )
        top_dir = self.to_relative_posix(target).split("/", 1)[0]
        if not _allow_reserved_dir and top_dir.lower() in _PROJECT_LIST_EXCLUDED_DIRS:
            raise WorkspaceSecurityError(
                "RESERVED_DIRECTORY",
                f"Nie można zapisać projektu w zastrzeżonym katalogu pomocniczym '{top_dir}'.",
            )

        # Verify parent path components are not existing regular files
        rel_parent_parts = target.parent.relative_to(self._root).parts
        cur_prefix = self._root
        for part in rel_parent_parts:
            cur_prefix = cur_prefix / part
            try:
                if cur_prefix.exists() and not cur_prefix.is_dir():
                    raise WorkspaceSecurityError(
                        "INVALID_FILE_TYPE",
                        "Element ścieżki nadrzędnej istnieje i nie jest katalogiem.",
                    )
            except WorkspaceError:
                raise
            except OSError as exc:
                raise WorkspaceError(
                    "INVALID_PATH",
                    "Nieprawidłowa ścieżka katalogu docelowego w przestrzeni roboczej.",
                ) from exc

        # Double-check target itself isn't a symlink or non-regular file (directory, FIFO, socket)
        try:
            is_target_link = target.is_symlink()
            target_exists = target.exists()
        except NotADirectoryError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE",
                "Element ścieżki nadrzędnej jest zwykłym plikiem, a nie katalogiem.",
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "INVALID_PATH",
                "Nieprawidłowa lub zbyt długa ścieżka docelowego pliku projektu.",
            ) from exc

        if is_target_link:
            raise WorkspaceSecurityError(
                "SYMLINK_ESCAPE",
                "Zapis bezpośrednio przez link symboliczny jest zabroniony.",
            )
        if target_exists:
            try:
                st = target.stat()
            except OSError as exc:
                raise WorkspaceError(
                    "IO_ERROR",
                    "Nie można sprawdzić metadanych pliku docelowego.",
                ) from exc
            if not stat.S_ISREG(st.st_mode):
                raise WorkspaceSecurityError(
                    "INVALID_FILE_TYPE",
                    "Docelowa ścieżka nie jest zwykłym plikiem JSON.",
                )

        if create_only and target_exists and not allow_overwrite:
            raise WorkspaceConflictError(
                "FILE_ALREADY_EXISTS",
                f"Plik '{self.to_relative_posix(target)}' już istnieje. "
                f"Zatwierdź nadpisanie (overwrite=True) lub wybierz inną nazwę.",
            )

        if expected_sha256 is not None:
            if not target_exists:
                if not force_external_conflict:
                    raise WorkspaceConflictError(
                        "EXTERNAL_FILE_CONFLICT",
                        f"Plik '{self.to_relative_posix(target)}' został usunięty lub przeniesiony poza edytorem.",
                    )
            else:
                try:
                    current_sha = compute_file_sha256(target)
                except OSError as exc:
                    raise WorkspaceError(
                        "IO_ERROR",
                        "Nie można odczytać istniejącego pliku projektu przed zapisem.",
                    ) from exc
                if current_sha != expected_sha256 and not force_external_conflict:
                    raise WorkspaceConflictError(
                        "EXTERNAL_FILE_CONFLICT",
                        f"Plik '{self.to_relative_posix(target)}' został zmodyfikowany na dysku poza edytorem. "
                        f"Zapisz jako nowy plik lub jawnie wymuś nadpisanie (force_overwrite=True).",
                    )

        payload_bytes = (apartment.model_dump_json(indent=2) + "\n").encode("utf-8")
        if len(payload_bytes) > MAX_PROJECT_JSON_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Serializowany plik projektu przekracza dopuszczalny limit rozmiaru ({MAX_PROJECT_JSON_BYTES} B).",
            )
        new_sha = hashlib.sha256(payload_bytes).hexdigest()

        # Safely create parent directories inside workspace
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE",
                "Nie można utworzyć katalogu docelowego: element ścieżki nadrzędnej jest plikiem.",
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "IO_ERROR",
                "Nie udało się utworzyć katalogu docelowego w przestrzeni roboczej.",
            ) from exc

        # Re-verify parent containment after mkdir
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)

        _write_atomic(
            target,
            payload_bytes,
            "Nie udało się bezpiecznie zapisać pliku projektu na dysku (błąd systemu plików).",
        )

        return target, new_sha

    def list_underlay_files(self) -> list[UnderlayFileSummary]:
        """List PDF/PNG/JPG/DXF underlay candidates strictly inside workspace without following symlinks."""
        results: list[UnderlayFileSummary] = []
        for dirpath, dirnames, filenames in os.walk(self._root, followlinks=False):
            current_dir = Path(dirpath)
            pruned: list[str] = []
            for dname in sorted(dirnames):
                if dname in _IGNORED_DIR_NAMES or dname.startswith("."):
                    continue
                if (current_dir / dname).is_symlink():
                    continue
                pruned.append(dname)
            dirnames[:] = pruned

            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                ext = Path(fname).suffix.lower()
                if ext not in ALLOWED_UNDERLAY_EXTENSIONS:
                    continue
                fpath = current_dir / fname
                if fpath.is_symlink():
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                results.append(
                    UnderlayFileSummary(
                        relative_path=self.to_relative_posix(fpath),
                        filename=fname,
                        extension=ext.lstrip("."),
                        size_bytes=st.st_size,
                        modified_at_utc=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                    )
                )
        results.sort(key=lambda item: item.relative_path)
        return results

    def save_underlay_upload(
        self,
        raw_filename: str,
        payload_bytes: bytes,
        *,
        subdir: str = "underlays",
    ) -> Path:
        """Atomically save a validated underlay upload strictly inside `workspace/<subdir>/`."""
        return self.save_underlay_upload_tracked(raw_filename, payload_bytes, subdir=subdir)[0]

    def save_underlay_upload_tracked(
        self,
        raw_filename: str,
        payload_bytes: bytes,
        *,
        subdir: str = "underlays",
    ) -> tuple[Path, bool]:
        """Like `save_underlay_upload` but also reports whether a NEW file was created (vs dedup)."""
        cleaned = _reject_unsafe_raw_string(raw_filename, "nazwa pliku podkładu")
        if "/" in cleaned or "\\" in cleaned or ".." in cleaned or ":" in cleaned:
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                "Nazwa przesyłanego pliku podkładu nie może zawierać ścieżek ani '..'.",
            )
        ext = Path(cleaned).suffix.lower()
        if ext == ".dwg":
            raise WorkspaceError(
                "UNDERLAY_UNSUPPORTED_FORMAT",
                "Format DWG nie jest obsługiwany. Wyeksportuj plik do formatu DXF (R2010+) lub PDF.",
            )
        if ext not in ALLOWED_UNDERLAY_EXTENSIONS:
            raise WorkspaceError(
                "UNDERLAY_UNSUPPORTED_FORMAT",
                f"Nieobsługiwany format podkładu '{ext or '(brak)'}'. Dozwolone: PDF, PNG, JPG, DXF.",
            )
        if not payload_bytes:
            raise WorkspaceError("UNDERLAY_EMPTY_FILE", "Przesłany plik podkładu jest pusty.")
        if len(payload_bytes) > MAX_UNDERLAY_UPLOAD_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik podkładu przekracza maksymalny limit rozmiaru ({MAX_UNDERLAY_UPLOAD_BYTES // (1024 * 1024)} MB).",
            )

        stem = _SAFE_UNDERLAY_NAME_RE.sub("_", Path(cleaned).stem).strip("._") or "underlay"
        safe_stem = stem[:80]
        sha_prefix = hashlib.sha256(payload_bytes).hexdigest()[:8]
        safe_name = f"{safe_stem}_{sha_prefix}{ext}"
        rel_target = f"{subdir}/{safe_name}"
        target = self.resolve_workspace_path(rel_target, require_json=False, forbid_final_symlink=True)

        # Ensure parent directory is safe (no file pretending to be directory / symlink escape)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE",
                "Katalog docelowy na podkłady w przestrzeni roboczej jest zwykłym plikiem.",
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "IO_ERROR",
                "Nie udało się utworzyć katalogu na podkłady w przestrzeni roboczej.",
            ) from exc
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)

        # Deduplicate identical content upload cleanly without overwriting unrelated files
        if target.exists():
            try:
                if target.is_file() and compute_file_sha256(target) == hashlib.sha256(payload_bytes).hexdigest():
                    return target, False
            except OSError:
                pass
            unique_name = f"{safe_stem}_{hashlib.sha256(payload_bytes).hexdigest()[:12]}{ext}"
            target = self.resolve_workspace_path(
                f"{subdir}/{unique_name}", require_json=False, forbid_final_symlink=True
            )

        _write_atomic(
            target,
            payload_bytes,
            "Nie udało się bezpiecznie zapisać pliku podkładu w katalogu roboczym.",
        )
        return target, True

    def write_transcript(self, transcript: FieldNoteTranscript) -> Path:
        """Save a new transcript as ``transcripts/<id>.json``.

        An existing file is never replaced: the user may have corrected its text.
        """
        target = self.transcript_path(transcript.transcript_id)
        payload_bytes = (transcript.model_dump_json(indent=2) + "\n").encode("utf-8")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się utworzyć katalogu na transkrypcje.") from exc
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
        try:
            # Exclusive creation reserves the name, so of two simultaneous writers only one can win.
            target.open("xb").close()
        except FileExistsError as exc:
            raise WorkspaceConflictError(
                "FILE_ALREADY_EXISTS", f"Transkrypcja '{self.to_relative_posix(target)}' już istnieje."
            ) from exc
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się utworzyć pliku transkrypcji.") from exc
        try:
            _write_atomic(target, payload_bytes, "Nie udało się zapisać transkrypcji w katalogu roboczym.")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target

    def transcript_path(self, transcript_id: str) -> Path:
        """Location of a transcript inside the workspace; the file may not exist yet."""
        if not _SAFE_TRANSCRIPT_ID_RE.fullmatch(transcript_id):
            raise WorkspaceError("INVALID_TRANSCRIPT_ID", "Niedozwolony identyfikator transkrypcji.")
        return self.resolve_workspace_path(
            f"transcripts/{transcript_id}.json", require_json=True, forbid_final_symlink=True
        )

    def list_recording_files(self) -> list[RecordingSummary]:
        """List audio/video recordings strictly inside workspace without following symlinks."""
        results: list[RecordingSummary] = []
        for dirpath, dirnames, filenames in os.walk(self._root, followlinks=False):
            current_dir = Path(dirpath)
            pruned: list[str] = []
            for dname in sorted(dirnames):
                if dname in _IGNORED_DIR_NAMES or dname.startswith("."):
                    continue
                if (current_dir / dname).is_symlink():
                    continue
                pruned.append(dname)
            dirnames[:] = pruned

            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                ext = Path(fname).suffix.lower()
                if ext not in ALLOWED_RECORDING_EXTENSIONS:
                    continue
                fpath = current_dir / fname
                if fpath.is_symlink():
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                results.append(
                    RecordingSummary(
                        relative_path=self.to_relative_posix(fpath),
                        filename=fname,
                        extension=ext.lstrip("."),
                        size_bytes=st.st_size,
                        modified_at_utc=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                    )
                )
        results.sort(key=lambda item: item.relative_path)
        return results

    def _save_binary_upload_tracked(
        self,
        raw_filename: str,
        payload_bytes: bytes,
        *,
        subdir: str,
        allowed_extensions: frozenset[str],
        max_bytes: int,
        label_genitive: str,
        code_prefix: str,
        unsupported_hint: str,
        fallback_stem: str,
        too_large_hint: str = "",
    ) -> tuple[Path, bool]:
        """Shared atomic, deduplicated, symlink-safe binary upload helper for recordings/photos."""
        cleaned = _reject_unsafe_raw_string(raw_filename, f"nazwa pliku {label_genitive}")
        if "/" in cleaned or "\\" in cleaned or ".." in cleaned or ":" in cleaned:
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL",
                f"Nazwa przesyłanego pliku {label_genitive} nie może zawierać ścieżek ani '..'.",
            )
        ext = Path(cleaned).suffix.lower()
        if ext not in allowed_extensions:
            raise WorkspaceError(
                f"{code_prefix}_UNSUPPORTED_FORMAT",
                f"Nieobsługiwany format {label_genitive} '{ext or '(brak)'}'. {unsupported_hint}",
            )
        if not payload_bytes:
            raise WorkspaceError(
                f"{code_prefix}_EMPTY_FILE",
                f"Przesłany plik {label_genitive} jest pusty.",
            )
        if len(payload_bytes) > max_bytes:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik {label_genitive} przekracza maksymalny limit przesyłania przez API "
                f"({max_bytes // (1024 * 1024)} MB).{too_large_hint}",
            )

        stem = _SAFE_UNDERLAY_NAME_RE.sub("_", Path(cleaned).stem).strip("._") or fallback_stem
        safe_stem = stem[:80]
        full_sha = hashlib.sha256(payload_bytes).hexdigest()
        safe_name = f"{safe_stem}_{full_sha[:8]}{ext}"
        target = self.resolve_workspace_path(
            f"{subdir}/{safe_name}", require_json=False, forbid_final_symlink=True
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE",
                f"Katalog docelowy '{subdir}' w przestrzeni roboczej jest zwykłym plikiem.",
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "IO_ERROR",
                f"Nie udało się utworzyć katalogu '{subdir}' w przestrzeni roboczej.",
            ) from exc
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)

        if target.exists():
            try:
                if target.is_file() and compute_file_sha256(target) == full_sha:
                    return target, False
            except OSError:
                pass
            target = self.resolve_workspace_path(
                f"{subdir}/{safe_stem}_{full_sha[:12]}{ext}",
                require_json=False,
                forbid_final_symlink=True,
            )

        _write_atomic(
            target,
            payload_bytes,
            f"Nie udało się bezpiecznie zapisać pliku {label_genitive} w katalogu roboczym.",
        )
        return target, True

    def save_recording_upload_tracked(
        self,
        raw_filename: str,
        payload_bytes: bytes,
        *,
        subdir: str = "recordings",
    ) -> tuple[Path, bool]:
        """Atomically save a recording upload strictly inside `workspace/<subdir>/`."""
        return self._save_binary_upload_tracked(
            raw_filename,
            payload_bytes,
            subdir=subdir,
            allowed_extensions=ALLOWED_RECORDING_EXTENSIONS,
            max_bytes=MAX_RECORDING_UPLOAD_BYTES,
            label_genitive="nagrania",
            code_prefix="RECORDING",
            unsupported_hint="Dozwolone: M4A, MP3, WAV, OGG/Opus, FLAC, AAC, AMR, WebM, MP4, MOV, MKV, 3GP.",
            fallback_stem="recording",
            too_large_hint=" Większy plik umieść w katalogu roboczym i zaimportuj przez ścieżkę.",
        )

    def save_photo_upload_tracked(
        self,
        raw_filename: str,
        payload_bytes: bytes,
        *,
        subdir: str = "photos",
    ) -> tuple[Path, bool]:
        """Atomically save a sanitized photo strictly inside `workspace/<subdir>/`."""
        return self._save_binary_upload_tracked(
            raw_filename,
            payload_bytes,
            subdir=subdir,
            allowed_extensions=ALLOWED_PHOTO_EXTENSIONS,
            max_bytes=MAX_PHOTO_UPLOAD_BYTES,
            label_genitive="zdjęcia",
            code_prefix="PHOTO",
            unsupported_hint="Dozwolone: JPG, JPEG, PNG, WEBP.",
            fallback_stem="photo",
        )

    def list_transcripts(self) -> list[TranscriptSummary]:
        """List saved transcripts inside `workspace/transcripts/`, skipping 0-byte reserved files."""
        tdir = self._root / "transcripts"
        if not tdir.exists() or tdir.is_symlink() or not tdir.is_dir():
            return []
        _check_no_symlink_escape(self._root, tdir)
        results: list[TranscriptSummary] = []
        for fpath in sorted(tdir.iterdir()):
            if fpath.name.startswith(".") or fpath.suffix.lower() != ".json" or fpath.is_symlink():
                continue
            try:
                st = fpath.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_size == 0 or st.st_size > MAX_TRANSCRIPT_JSON_BYTES:
                continue
            try:
                transcript = FieldNoteTranscript.model_validate_json(fpath.read_bytes())
            except (OSError, ValidationError):
                continue
            if transcript.transcript_id != fpath.stem:
                continue
            preview = " ".join(transcript.text.split())
            if len(preview) > 160:
                preview = preview[:157] + "..."
            results.append(
                TranscriptSummary(
                    transcript_id=transcript.transcript_id,
                    relative_path=self.to_relative_posix(fpath),
                    origin=transcript.origin,
                    language=transcript.language,
                    preview_text=preview,
                    size_bytes=st.st_size,
                    modified_at_utc=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                )
            )
        results.sort(key=lambda item: item.modified_at_utc, reverse=True)
        return results

    def read_transcript(self, rel_path: str) -> FieldNoteTranscript:
        """Read a transcript, including one corrected by hand."""
        path = self.resolve_workspace_path(rel_path, require_json=True, must_exist=True)
        try:
            raw = self._read_regular_file_bounded(path, MAX_TRANSCRIPT_JSON_BYTES, "transkrypcji")
            if len(raw) == 0:
                raise TranscriptWriteInProgressError(
                    "Transkrypcja jest właśnie zapisywana. Spróbuj ponownie za chwilę."
                )
            return FieldNoteTranscript.model_validate_json(raw)
        except FileNotFoundError as exc:
            raise WorkspaceNotFoundError(
                f"Nie znaleziono pliku transkrypcji '{rel_path}' w katalogu roboczym."
            ) from exc
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się odczytać pliku transkrypcji.") from exc
        except ValidationError as exc:
            raise WorkspaceError(
                "INVALID_TRANSCRIPT_JSON", "Wskazany plik nie jest poprawną transkrypcją notatki."
            ) from exc

    def update_transcript_text(self, transcript_id: str, new_text: str) -> tuple[Path, FieldNoteTranscript]:
        """Atomically update only the editable text of an existing transcript, preserving provenance."""
        target = self.transcript_path(transcript_id)
        if not target.exists():
            raise WorkspaceNotFoundError(
                f"Nie znaleziono transkrypcji '{transcript_id}' w katalogu roboczym."
            )
        with self._file_lock(f"transcript:{transcript_id}"):
            existing = self.read_transcript(self.to_relative_posix(target))
            if existing.transcript_id != transcript_id:
                raise WorkspaceError(
                    "INVALID_TRANSCRIPT_JSON",
                    "Identyfikator wewnątrz pliku transkrypcji nie zgadza się z nazwą pliku.",
                )
            try:
                updated = FieldNoteTranscript.model_validate({**existing.model_dump(), "text": new_text})
            except ValidationError as exc:
                raise WorkspaceError(
                    "INVALID_TRANSCRIPT_TEXT",
                    "Treść transkrypcji jest pusta, zbyt długa lub niepoprawna.",
                ) from exc
            payload_bytes = (updated.model_dump_json(indent=2) + "\n").encode("utf-8")
            _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
            _write_atomic(target, payload_bytes, "Nie udało się zapisać poprawionej transkrypcji.")
            return target, updated

    # -----------------------------------------------------------------------
    # Documentation dossiers & photo cleanup (v0.6 – TASK 006C)
    # -----------------------------------------------------------------------

    def dossier_path(self, linked_relative_path: str) -> Path:
        """Return the symlink-safe path inside `workspace/dossiers/` for a project file."""
        fname = dossier_filename_for_path(linked_relative_path)
        return self.resolve_workspace_path(
            f"dossiers/{fname}", require_json=True, forbid_final_symlink=True
        )

    def read_dossier(self, linked_relative_path: str) -> DocumentationDossier | None:
        """Read the sidecar DocumentationDossier for a project file, or None when absent."""
        norm_expected = posixpath.normpath(linked_relative_path.strip().replace("\\", "/"))
        target = self.dossier_path(linked_relative_path)
        if not target.exists():
            return None
        try:
            raw = self._read_regular_file_bounded(target, MAX_DOSSIER_JSON_BYTES, "dossier")
            if len(raw) == 0:
                return None
            dossier = DocumentationDossier.model_validate_json(raw)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się odczytać pliku dossier.") from exc
        except ValidationError as exc:
            raise WorkspaceError(
                "INVALID_DOSSIER_JSON", "Zapisany plik dossier jest uszkodzony lub niezgodny ze schematem."
            ) from exc
        norm_actual = posixpath.normpath(dossier.linked_relative_path.strip().replace("\\", "/"))
        if norm_actual != norm_expected:
            raise WorkspaceError(
                "INVALID_DOSSIER_JSON",
                "Zapisany plik dossier odwołuje się do innej ścieżki projektu.",
            )
        return dossier

    def write_dossier(self, dossier: DocumentationDossier) -> Path:
        """Atomically persist a DocumentationDossier inside `workspace/dossiers/`."""
        target = self.dossier_path(dossier.linked_relative_path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE", "Katalog docelowy 'dossiers' jest zwykłym plikiem."
            ) from exc
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się utworzyć katalogu 'dossiers'.") from exc
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
        payload = (dossier.model_dump_json(indent=2) + "\n").encode("utf-8")
        _write_atomic(target, payload, "Nie udało się zapisać pliku dossier.")
        return target

    def _scan_dossiers_strict(self) -> tuple[list[DocumentationDossier], bool]:
        """Return (valid_dossiers, saw_unreadable_or_unsafe_entry) for fail-safe photo deletion."""
        ddir = self._root / "dossiers"
        if not ddir.exists():
            return [], False
        if ddir.is_symlink() or not ddir.is_dir():
            return [], True
        try:
            _check_no_symlink_escape(self._root, ddir)
        except WorkspaceError:
            return [], True
        out: list[DocumentationDossier] = []
        had_error = False
        for fpath in sorted(ddir.iterdir()):
            if fpath.name.startswith(".") or fpath.suffix.lower() != ".json":
                continue
            if fpath.is_symlink():
                had_error = True
                continue
            try:
                st = fpath.stat()
                if not stat.S_ISREG(st.st_mode) or st.st_size == 0 or st.st_size > MAX_DOSSIER_JSON_BYTES:
                    had_error = True
                    continue
                out.append(DocumentationDossier.model_validate_json(fpath.read_bytes()))
            except (OSError, ValidationError):
                had_error = True
        return out, had_error

    def list_dossiers(self) -> list[DocumentationDossier]:
        """Return all valid dossiers inside `workspace/dossiers/` (skips symlinks/corrupt JSON)."""
        dossiers, _ = self._scan_dossiers_strict()
        return dossiers

    def delete_photo_if_unreferenced(self, relative_path: str) -> bool:
        """Remove a photo file only when every dossier is readable and none references it (fail-safe)."""
        norm = posixpath.normpath(relative_path.strip().replace("\\", "/"))
        if not norm.startswith("photos/") or ".." in norm.split("/"):
            return False
        dossiers, had_unreadable = self._scan_dossiers_strict()
        if had_unreadable:
            return False
        for dossier in dossiers:
            for p in dossier.photos:
                ref_norm = posixpath.normpath(p.relative_path.strip().replace("\\", "/"))
                if ref_norm == norm:
                    return False
        try:
            target = self.resolve_workspace_path(
                norm, require_json=False, must_exist=False, forbid_final_symlink=True
            )
            if target.exists() and target.is_file():
                target.unlink(missing_ok=True)
                return True
        except (WorkspaceError, OSError):
            return False
        return False

    # -----------------------------------------------------------------------
    # Persistent change history, snapshots & state cloning (v0.7 – TASK 007C)
    # -----------------------------------------------------------------------

    def _check_unresolved_sidecar_chain(self, *parts: str) -> None:
        """Reject ANY symlink (including in-workspace) or non-directory file in a sidecar dir chain."""
        cur = self._root
        for part in parts:
            cur = cur / part
            try:
                if cur.is_symlink():
                    raise WorkspaceSecurityError(
                        "SYMLINK_ESCAPE",
                        f"Katalog pomocniczy '{'/'.join(parts)}' nie może zawierać linków symbolicznych.",
                    )
                if cur.exists() and not cur.is_dir():
                    raise WorkspaceSecurityError(
                        "INVALID_FILE_TYPE",
                        f"Ścieżka '{'/'.join(parts)}' w przestrzeni roboczej jest zwykłym plikiem.",
                    )
            except WorkspaceError:
                raise
            except OSError as exc:
                raise WorkspaceError(
                    "INVALID_PATH",
                    f"Nieprawidłowa ścieżka katalogu pomocniczego '{'/'.join(parts)}'.",
                ) from exc

    def _ensure_safe_sidecar_dir(self, *parts: str) -> Path:
        self._check_unresolved_sidecar_chain(*parts)
        dir_path = self._root.joinpath(*parts)
        try:
            dir_path.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise WorkspaceSecurityError(
                "INVALID_FILE_TYPE",
                f"Ścieżka '{'/'.join(parts)}' w przestrzeni roboczej jest zwykłym plikiem.",
            ) from exc
        except OSError as exc:
            raise WorkspaceError(
                "IO_ERROR", f"Nie udało się utworzyć katalogu '{'/'.join(parts)}'."
            ) from exc
        self._check_unresolved_sidecar_chain(*parts)
        _check_no_symlink_escape(self._root, dir_path)
        return dir_path

    def change_log_path(self, linked_relative_path: str) -> Path:
        """Return symlink-safe path inside `workspace/history/` for a project file."""
        try:
            fname = sidecar_filename_for_path(linked_relative_path)
        except ChangeHistoryError as exc:
            raise WorkspaceSecurityError("INVALID_PATH", str(exc)) from exc
        self._check_unresolved_sidecar_chain("history")
        return self.resolve_workspace_path(
            f"history/{fname}", require_json=True, forbid_final_symlink=True
        )

    def snapshot_path(self, linked_relative_path: str, snapshot_id: str) -> Path:
        """Return symlink-safe path inside `workspace/snapshots/<project_key>/`."""
        if not _SAFE_SNAPSHOT_ID_RE.fullmatch(snapshot_id):
            raise WorkspaceError(
                "INVALID_SNAPSHOT_ID",
                f"Nieprawidłowy identyfikator snapshotu '{snapshot_id}'. "
                "Dozwolone znaki: A-Z, a-z, 0-9, '_', '-' (1–80 znaków).",
            )
        try:
            sdir = snapshot_dir_name_for_path(linked_relative_path)
        except ChangeHistoryError as exc:
            raise WorkspaceSecurityError("INVALID_PATH", str(exc)) from exc
        self._check_unresolved_sidecar_chain("snapshots", sdir)
        return self.resolve_workspace_path(
            f"snapshots/{sdir}/{snapshot_id}.json", require_json=True, forbid_final_symlink=True
        )

    def read_change_log(self, linked_relative_path: str) -> ProjectChangeLog | None:
        """Read sidecar ``ProjectChangeLog`` for one workspace project file, or None when absent."""
        norm_expected = posixpath.normpath(linked_relative_path.strip().replace("\\", "/"))
        target = self.change_log_path(linked_relative_path)
        if not target.exists():
            return None
        try:
            raw = self._read_regular_file_bounded(target, MAX_CHANGE_LOG_JSON_BYTES, "dziennika zmian")
            if len(raw) == 0:
                return None
            log = ProjectChangeLog.model_validate_json(raw)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się odczytać pliku dziennika zmian.") from exc
        except ValidationError as exc:
            raise WorkspaceError(
                "INVALID_CHANGE_LOG_JSON",
                "Zapisany plik dziennika zmian jest uszkodzony lub niezgodny ze schematem.",
            ) from exc
        norm_actual = posixpath.normpath(log.linked_relative_path.strip().replace("\\", "/"))
        if norm_actual != norm_expected:
            raise WorkspaceError(
                "INVALID_CHANGE_LOG_JSON",
                "Zapisany plik dziennika zmian odwołuje się do innej ścieżki projektu.",
            )
        return log

    def write_change_log(self, log: ProjectChangeLog) -> Path:
        """Atomically persist a ``ProjectChangeLog`` inside `workspace/history/` (size-bounded)."""
        payload = (log.model_dump_json(indent=2) + "\n").encode("utf-8")
        if len(payload) > MAX_CHANGE_LOG_JSON_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik dziennika zmian przekracza maksymalny limit rozmiaru ({MAX_CHANGE_LOG_JSON_BYTES} B).",
            )
        target = self.change_log_path(log.linked_relative_path)
        self._ensure_safe_sidecar_dir("history")
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
        _write_atomic(target, payload, "Nie udało się zapisać pliku dziennika zmian.")
        return target

    def prepare_change_event(
        self,
        apartment: Apartment,
        linked_relative_path: str,
        *,
        event_kind: ChangeEventKind,
        revision: int,
        summary_pl: str,
        operation_types: tuple[str, ...] = (),
        affected_element_ids: tuple[str, ...] = (),
        lineage: ProjectLineage | None = None,
        author_label: str | None = None,
        max_entries: int = MAX_CHANGE_LOG_ENTRIES,
    ) -> ProjectChangeLog:
        """Validate sidecar dir, existing JSON, `project_id`, and payload size BEFORE mutating disk."""
        norm_rel = self.to_relative_posix(
            self.resolve_workspace_path(linked_relative_path, require_json=True, forbid_final_symlink=False)
        )
        # Validate history dir chain + existing sidecar JSON + project_id match.
        existing = self.read_change_log(norm_rel)
        if existing is not None and existing.project_id != apartment.project_id:
            raise WorkspaceConflictError(
                "PROJECT_ID_MISMATCH",
                "Identyfikator projektu w dzienniku zmian nie zgadza się z zapisywanym modelem.",
            )
        now_utc = datetime.now(UTC).isoformat()
        if existing is None:
            log = create_empty_change_log(apartment, norm_rel, lineage=lineage, updated_at_utc=now_utc)
        else:
            updates: dict[str, object] = {"state": apartment.state}
            if lineage is not None:
                updates["lineage"] = lineage
            log = ProjectChangeLog.model_validate({**existing.model_dump(mode="python"), **updates})

        clean_summary = " ".join(summary_pl.replace("\r", " ").replace("\n", " ").split())[:1000]
        if not clean_summary:
            clean_summary = f"Zdarzenie: {event_kind}"
        entry = PersistentChangeEntry(
            entry_id=f"chg_{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}",
            timestamp_utc=now_utc,
            event_kind=event_kind,
            revision=revision,
            sha256=apartment_sha256(apartment),
            summary_pl=clean_summary,
            operation_types=tuple(operation_types[:MAX_EVENT_IDS]),
            affected_element_ids=tuple(affected_element_ids[:MAX_EVENT_IDS]),
            author_label=author_label,
        )
        updated = append_change_entry(log, entry, max_entries=max_entries)
        encoded_size = len((updated.model_dump_json(indent=2) + "\n").encode("utf-8"))
        if encoded_size > MAX_CHANGE_LOG_JSON_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik dziennika zmian przekracza maksymalny limit rozmiaru ({MAX_CHANGE_LOG_JSON_BYTES} B).",
            )
        return updated

    def record_change_event(
        self,
        apartment: Apartment,
        linked_relative_path: str,
        *,
        event_kind: ChangeEventKind,
        revision: int,
        summary_pl: str,
        operation_types: tuple[str, ...] = (),
        affected_element_ids: tuple[str, ...] = (),
        lineage: ProjectLineage | None = None,
        author_label: str | None = None,
        max_entries: int = MAX_CHANGE_LOG_ENTRIES,
    ) -> ProjectChangeLog:
        """Append one audit entry to a project's sidecar ``ProjectChangeLog`` atomically."""
        updated = self.prepare_change_event(
            apartment,
            linked_relative_path,
            event_kind=event_kind,
            revision=revision,
            summary_pl=summary_pl,
            operation_types=operation_types,
            affected_element_ids=affected_element_ids,
            lineage=lineage,
            author_label=author_label,
            max_entries=max_entries,
        )
        self.write_change_log(updated)
        return updated

    def create_snapshot(
        self,
        apartment: Apartment,
        linked_relative_path: str,
        *,
        revision: int,
        label: str,
        note: str | None = None,
        snapshot_id: str | None = None,
        max_snapshots: int = MAX_PROJECT_SNAPSHOTS,
    ) -> tuple[SnapshotRecord, ProjectChangeLog]:
        """Atomically persist an immutable ``Apartment`` snapshot and register it in ``ProjectChangeLog``."""
        norm_rel = self.to_relative_posix(
            self.resolve_workspace_path(linked_relative_path, require_json=True, forbid_final_symlink=False)
        )
        self.change_log_path(norm_rel)
        existing = self.read_change_log(norm_rel)
        if existing is not None and len(existing.snapshots) >= max_snapshots:
            raise WorkspaceConflictError(
                "MAX_SNAPSHOTS_REACHED",
                f"Osiągnięto maksymalny limit snapshotów ({max_snapshots}) dla pliku '{norm_rel}'.",
            )
        if existing is not None and existing.project_id != apartment.project_id:
            raise WorkspaceConflictError(
                "PROJECT_ID_MISMATCH",
                "Identyfikator projektu w dzienniku zmian nie zgadza się z otwartą sesją.",
            )

        now_dt = datetime.now(UTC)
        now_utc = now_dt.isoformat()
        sid = (
            f"snap_{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
            if snapshot_id is None
            else snapshot_id
        )
        sdir = snapshot_dir_name_for_path(norm_rel)
        snap_target = self.snapshot_path(norm_rel, sid)
        if existing is not None and any(s.snapshot_id == sid for s in existing.snapshots):
            raise WorkspaceConflictError(
                "SNAPSHOT_ALREADY_EXISTS", f"Snapshot o identyfikatorze '{sid}' już istnieje."
            )
        if snap_target.exists():
            raise WorkspaceConflictError(
                "SNAPSHOT_ALREADY_EXISTS", f"Plik snapshotu '{sid}.json' już istnieje na dysku."
            )

        # Pre-validate metadata & log size BEFORE creating any directory or file on disk.
        snap_rel = f"snapshots/{sdir}/{sid}.json"
        canonical_sha = apartment_sha256(apartment)
        est_size = len((apartment.model_dump_json(indent=2) + "\n").encode("utf-8"))
        preview_record = SnapshotRecord(
            snapshot_id=sid,
            label=label,
            note=note,
            state=apartment.state,
            revision=revision,
            sha256=canonical_sha,
            relative_path=snap_rel,
            created_at_utc=now_utc,
            size_bytes=est_size,
        )
        preview_log = existing or create_empty_change_log(apartment, norm_rel, updated_at_utc=now_utc)
        preview_log = append_snapshot_record(preview_log, preview_record, max_snapshots=max_snapshots)
        preview_entry = PersistentChangeEntry(
            entry_id=f"chg_{now_dt.strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}",
            timestamp_utc=now_utc,
            event_kind="snapshot_created",
            revision=revision,
            sha256=canonical_sha,
            summary_pl=f"Utworzono snapshot '{preview_record.label}' ({sid}, r{revision})."[:1000],
        )
        preview_log = append_change_entry(preview_log, preview_entry)
        if len((preview_log.model_dump_json(indent=2) + "\n").encode("utf-8")) > MAX_CHANGE_LOG_JSON_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik dziennika zmian przekracza maksymalny limit rozmiaru ({MAX_CHANGE_LOG_JSON_BYTES} B).",
            )

        self._ensure_safe_sidecar_dir("snapshots", sdir)
        saved_path, _ = self.write_apartment_atomic(
            snap_rel,
            apartment,
            create_only=True,
            allow_overwrite=False,
            _allow_reserved_dir=True,
        )
        try:
            st = saved_path.stat()
            record = SnapshotRecord.model_validate({**preview_record.model_dump(), "size_bytes": st.st_size})
            log = existing or create_empty_change_log(apartment, norm_rel, updated_at_utc=now_utc)
            log = append_snapshot_record(log, record, max_snapshots=max_snapshots)
            log = append_change_entry(log, preview_entry)
            self.write_change_log(log)
        except BaseException:
            saved_path.unlink(missing_ok=True)
            raise
        return record, log

    def read_snapshot(
        self,
        linked_relative_path: str,
        snapshot_id: str,
        *,
        expected_project_id: str | None = None,
    ) -> tuple[Path, Apartment, SnapshotRecord]:
        """Load and SHA-256 verify one immutable snapshot belonging to ``linked_relative_path``."""
        if not _SAFE_SNAPSHOT_ID_RE.fullmatch(snapshot_id):
            raise WorkspaceError(
                "INVALID_SNAPSHOT_ID", f"Nieprawidłowy identyfikator snapshotu '{snapshot_id}'."
            )
        norm_rel = self.to_relative_posix(
            self.resolve_workspace_path(linked_relative_path, require_json=True, forbid_final_symlink=False)
        )
        log = self.read_change_log(norm_rel)
        if log is None:
            raise WorkspaceNotFoundError(
                f"Brak dziennika zmian i snapshotów dla pliku '{norm_rel}'."
            )
        if expected_project_id is not None and log.project_id != expected_project_id:
            raise WorkspaceConflictError(
                "PROJECT_ID_MISMATCH",
                "Dziennik zmian snapshotu dotyczy innego identyfikatora projektu niż otwarta sesja.",
            )
        record = next((s for s in log.snapshots if s.snapshot_id == snapshot_id), None)
        if record is None:
            raise WorkspaceNotFoundError(
                f"Nie znaleziono snapshotu '{snapshot_id}' dla pliku '{norm_rel}'."
            )
        sdir = snapshot_dir_name_for_path(norm_rel)
        self._check_unresolved_sidecar_chain("snapshots", sdir)
        expected_rel = f"snapshots/{sdir}/{snapshot_id}.json"
        if posixpath.normpath(record.relative_path.replace("\\", "/")) != expected_rel:
            raise WorkspaceSecurityError(
                "PATH_TRAVERSAL", "Ścieżka snapshotu nie pasuje do oczekiwanego katalogu projektu."
            )
        resolved = self.resolve_workspace_path(
            expected_rel, require_json=True, must_exist=True, forbid_final_symlink=True
        )
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(resolved, flags)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise WorkspaceSecurityError(
                        "INVALID_FILE_TYPE", "Plik snapshotu nie jest zwykłym plikiem JSON."
                    )
                if st.st_size > MAX_PROJECT_JSON_BYTES:
                    raise WorkspaceSecurityError(
                        "FILE_TOO_LARGE", "Plik snapshotu przekracza limit rozmiaru."
                    )
                with os.fdopen(fd, "rb") as fh:
                    fd = -1
                    raw_bytes = fh.read(MAX_PROJECT_JSON_BYTES + 1)
            finally:
                if fd >= 0:
                    os.close(fd)
            if len(raw_bytes) > MAX_PROJECT_JSON_BYTES:
                raise WorkspaceSecurityError(
                    "FILE_TOO_LARGE", "Plik snapshotu przekracza limit rozmiaru."
                )
            apt = Apartment.model_validate_json(raw_bytes)
        except WorkspaceError:
            raise
        except OSError as exc:
            raise WorkspaceSecurityError(
                "SYMLINK_ESCAPE", "Nie udało się bezpiecznie odczytać pliku snapshotu."
            ) from exc
        except ValidationError as exc:
            raise WorkspaceError(
                "INVALID_SNAPSHOT_JSON", "Zapisany plik snapshotu jest uszkodzony."
            ) from exc
        if apt.project_id != log.project_id:
            raise WorkspaceConflictError(
                "PROJECT_ID_MISMATCH",
                "Identyfikator projektu wewnątrz snapshotu nie zgadza się z dziennikiem zmian.",
            )
        if apartment_sha256(apt) != record.sha256:
            raise WorkspaceSecurityError(
                "SNAPSHOT_INTEGRITY_ERROR",
                f"Snapshot '{snapshot_id}' został zmodyfikowany poza aplikacją (niezgodny skrót SHA-256).",
            )
        return resolved, apt, record

    def clone_project_state(
        self,
        source_relative_path: str,
        target_relative_path: str,
        target_state: ApartmentState,
        *,
        source_apartment: Apartment | None = None,
        source_revision: int = 0,
        new_name: str | None = None,
        note: str | None = None,
        overwrite: bool = False,
    ) -> tuple[Path, Apartment, str, ProjectChangeLog]:
        """Clone a project file to a new lifecycle state file with sidecar ``ProjectLineage``."""
        src_resolved = self.resolve_workspace_path(
            source_relative_path, require_json=True, must_exist=False
        )
        src_norm = self.to_relative_posix(src_resolved)
        tgt_resolved = self.resolve_workspace_path(
            target_relative_path, require_json=True, must_exist=False, forbid_final_symlink=True
        )
        tgt_norm = self.to_relative_posix(tgt_resolved)
        if src_norm == tgt_norm:
            raise WorkspaceConflictError(
                "CLONE_SELF_FORBIDDEN",
                "Nie można sklonować projektu na tę samą ścieżkę docelową.",
            )
        if tgt_norm.split("/", 1)[0].lower() in _PROJECT_LIST_EXCLUDED_DIRS:
            raise WorkspaceSecurityError(
                "RESERVED_DIRECTORY",
                f"Nie można zapisać projektu w zastrzeżonym katalogu pomocniczym '{tgt_norm.split('/', 1)[0]}'.",
            )

        # Pre-check sidecar log path chain BEFORE touching disk.
        self.change_log_path(tgt_norm)

        if source_apartment is None:
            _, src_apt, _ = self.read_apartment(src_norm)
        else:
            src_apt = source_apartment

        report = validate_apartment(src_apt)
        if not report.is_valid:
            raise WorkspaceError(
                "MODEL_INVALID",
                f"Klonowanie stanu zablokowane: model źródłowy zawiera błędy walidacji ({report.error_count}).",
            )

        # Pre-build & validate cloned model, lineage, entry, and change_log BEFORE touching disk!
        cloned = clone_apartment_to_state(src_apt, target_state, new_name=new_name)
        now_dt = datetime.now(UTC)
        now_utc = now_dt.isoformat()
        lineage = ProjectLineage(
            parent_relative_path=src_norm,
            parent_state=src_apt.state,
            parent_sha256=apartment_sha256(src_apt),
            parent_revision=source_revision,
            cloned_at_utc=now_utc,
            note=note,
        )
        existing_dest_log = self.read_change_log(tgt_norm) if overwrite else None
        if overwrite and tgt_resolved.exists():
            try:
                _, existing_dest_apt, _ = self.read_apartment(tgt_norm)
            except WorkspaceNotFoundError:
                existing_dest_apt = None
            if existing_dest_apt is not None and existing_dest_apt.project_id != cloned.project_id:
                raise WorkspaceConflictError(
                    "CLONE_TARGET_PROJECT_MISMATCH",
                    f"Plik docelowy '{tgt_norm}' należy do innego projektu "
                    f"('{existing_dest_apt.project_id}' != '{cloned.project_id}'). "
                    f"Wybierz inną ścieżkę docelową.",
                )
        if existing_dest_log is not None and existing_dest_log.project_id != cloned.project_id:
            raise WorkspaceConflictError(
                "CLONE_TARGET_PROJECT_MISMATCH",
                f"Dziennik zmian pliku '{tgt_norm}' należy do innego projektu "
                f"('{existing_dest_log.project_id}' != '{cloned.project_id}').",
            )
        if existing_dest_log is not None and existing_dest_log.project_id == cloned.project_id:
            log = ProjectChangeLog.model_validate(
                {**existing_dest_log.model_dump(mode="python"), "state": cloned.state, "lineage": lineage}
            )
        else:
            log = create_empty_change_log(cloned, tgt_norm, lineage=lineage, updated_at_utc=now_utc)
        entry = PersistentChangeEntry(
            entry_id=f"chg_{now_dt.strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}",
            timestamp_utc=now_utc,
            event_kind="cloned_from",
            revision=0,
            sha256=apartment_sha256(cloned),
            summary_pl=(
                f"Sklonowano ze stanu '{src_apt.state.value}' ({src_norm}, r{source_revision}) "
                f"do stanu '{target_state.value}'."
            )[:1000],
        )
        log = append_change_entry(log, entry)
        if len((log.model_dump_json(indent=2) + "\n").encode("utf-8")) > MAX_CHANGE_LOG_JSON_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik dziennika zmian przekracza maksymalny limit rozmiaru ({MAX_CHANGE_LOG_JSON_BYTES} B).",
            )

        backup_bytes: bytes | None = None
        target_existed = tgt_resolved.exists()
        if target_existed and overwrite and tgt_resolved.is_file():
            try:
                if tgt_resolved.stat().st_size <= MAX_PROJECT_JSON_BYTES:
                    backup_bytes = tgt_resolved.read_bytes()
            except OSError:
                backup_bytes = None

        saved_path, disk_sha = self.write_apartment_atomic(
            tgt_norm,
            cloned,
            create_only=True,
            allow_overwrite=overwrite,
        )
        try:
            self.write_change_log(log)
        except BaseException:
            if not target_existed:
                saved_path.unlink(missing_ok=True)
            elif backup_bytes is not None:
                try:
                    _write_atomic(saved_path, backup_bytes, "Przywracanie poprzedniego pliku po błędzie.")
                except WorkspaceError:
                    pass
            raise
        return saved_path, cloned, disk_sha, log

    # -----------------------------------------------------------------------
    # Property catalog, documents & site-context storage (v0.8 – TASK 008B)
    # -----------------------------------------------------------------------

    def _validate_sidecar_filename(self, filename: str) -> str:
        if not filename or not filename.strip():
            raise WorkspaceSecurityError("INVALID_FILENAME", "Nazwa pliku nie może być pusta.")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in ':*?"<>|' for ch in filename):
            raise WorkspaceSecurityError("INVALID_FILENAME", "Nazwa pliku zawiera niedozwolone znaki.")
        if "/" in filename or "\\" in filename or filename in (".", "..") or filename.endswith((" ", ".")):
            raise WorkspaceSecurityError("INVALID_FILENAME", "Nieprawidłowa nazwa pliku w katalogu pomocniczym.")
        stem = filename.split(".", 1)[0].strip().upper()
        if stem in _WINDOWS_RESERVED_STEMS:
            raise WorkspaceSecurityError(
                "RESERVED_FILENAME",
                f"Nazwa pliku '{filename}' jest zastrzeżona przez system operacyjny.",
            )
        return filename

    def _validate_strict_sidecar_rel_path(self, rel_path: str, expected_root: str, exact_depth: int) -> list[str]:
        if not rel_path or rel_path != rel_path.strip() or "\\" in rel_path:
            raise WorkspaceSecurityError("INVALID_PATH", "Nieprawidłowa ścieżka w katalogu pomocniczym.")
        if rel_path.startswith("/") or rel_path.endswith("/"):
            raise WorkspaceSecurityError("INVALID_PATH", "Nieprawidłowa ścieżka w katalogu pomocniczym.")
        parts = rel_path.split("/")
        if len(parts) != exact_depth or parts[0] != expected_root or any(p in ("", ".", "..") for p in parts):
            raise WorkspaceSecurityError("INVALID_PATH", "Nieprawidłowa ścieżka w katalogu pomocniczym.")
        return parts

    def _validate_entity_segment(self, value: str, label: str) -> str:
        if not _SAFE_ENTITY_SEG_RE.fullmatch(value):
            raise WorkspaceSecurityError(
                "INVALID_ENTITY_ID",
                f"Nieprawidłowy identyfikator {label}: '{value}'.",
            )
        return value

    def catalog_db_path(self) -> Path:
        """Return symlink-safe path ``workspace/catalog/scan2plan.sqlite3``."""
        cat_dir = self._ensure_safe_sidecar_dir("catalog")
        db_path = cat_dir / "scan2plan.sqlite3"
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = cat_dir / f"scan2plan.sqlite3{suffix}"
            if candidate.is_symlink():
                raise WorkspaceSecurityError(
                    "SYMLINK_ESCAPE",
                    f"Plik bazy katalogu '{candidate.name}' nie może być linkiem symbolicznym.",
                )
            if candidate.exists() and not candidate.is_file():
                raise WorkspaceSecurityError(
                    "INVALID_FILE_TYPE",
                    f"Ścieżka bazy katalogu '{candidate.name}' nie wskazuje na zwykły plik.",
                )
        return db_path

    def save_document_bytes_tracked(
        self,
        owner_kind: str,
        owner_id: str,
        filename: str,
        data: bytes,
    ) -> tuple[str, Path, str, bool]:
        """Atomically persist a document, returning ``(rel, abs_path, sha256, created_new)``.

        Never overwrites an existing document with different bytes; returns ``created_new=False``
        when the exact same path already exists so callers avoid deleting pre-existing files on 409.
        """
        if owner_kind not in ("building", "unit"):
            raise WorkspaceError("INVALID_OWNER_KIND", f"Nieprawidłowy typ właściciela: '{owner_kind}'.")
        safe_id = self._validate_entity_segment(owner_id, "właściciela dokumentu")
        safe_name = self._validate_sidecar_filename(filename)
        if not data:
            raise WorkspaceError("EMPTY_FILE", "Przesyłany plik dokumentu jest pusty.")
        if len(data) > MAX_DOCUMENT_FILE_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik dokumentu przekracza limit rozmiaru ({MAX_DOCUMENT_FILE_BYTES} B).",
            )
        ext = Path(safe_name).suffix.lower()
        sha = hashlib.sha256(data).hexdigest()
        stored_name = f"{sha[:16]}_{re.sub(r'[^A-Za-z0-9._-]+', '_', safe_name).strip('._-')[:80] or 'dok'}"
        if ext and not stored_name.lower().endswith(ext):
            stored_name = f"{stored_name}{ext}"
        stored_name = self._validate_sidecar_filename(stored_name)
        target_dir = self._ensure_safe_sidecar_dir("documents", owner_kind, safe_id)
        target = target_dir / stored_name
        if target.is_symlink():
            raise WorkspaceSecurityError("SYMLINK_ESCAPE", "Zapis dokumentu przez link symboliczny jest zabroniony.")
        if target.exists():
            if not target.is_file():
                raise WorkspaceSecurityError("INVALID_FILE_TYPE", "Ścieżka docelowa dokumentu nie jest zwykłym plikiem.")
            existing_sha = hashlib.sha256(
                self._read_regular_file_bounded(target, MAX_DOCUMENT_FILE_BYTES, "dokumentu")
            ).hexdigest()
            if existing_sha != sha:
                raise WorkspaceConflictError(
                    "DOCUMENT_FILE_COLLISION",
                    "Plik o tej samej nazwie docelowej już istnieje i ma inną zawartość.",
                )
            return self.to_relative_posix(target), target, sha, False
        _write_atomic(target, data, "Nie udało się zapisać pliku dokumentu.")
        return self.to_relative_posix(target), target, sha, True

    def save_document_bytes(
        self,
        owner_kind: str,
        owner_id: str,
        filename: str,
        data: bytes,
    ) -> tuple[str, Path, str]:
        """Atomically persist an owner document under ``workspace/documents/<kind>/<id>/``."""
        rel, target, sha, _ = self.save_document_bytes_tracked(owner_kind, owner_id, filename, data)
        return rel, target, sha

    def resolve_document_path(self, rel_path: str) -> Path:
        """Resolve a stored document path strictly inside ``workspace/documents/`` without symlinks."""
        parts = self._validate_strict_sidecar_rel_path(rel_path, "documents", 4)
        if parts[1] not in ("building", "unit"):
            raise WorkspaceSecurityError("INVALID_PATH", "Nieprawidłowa ścieżka dokumentu w katalogu roboczym.")
        self._validate_entity_segment(parts[2], "właściciela dokumentu")
        self._validate_sidecar_filename(parts[3])
        self._check_unresolved_sidecar_chain(*parts[:-1])
        resolved = self.resolve_workspace_path(rel_path, require_json=False, must_exist=True, forbid_final_symlink=True)
        if not resolved.is_file():
            raise WorkspaceSecurityError("INVALID_FILE_TYPE", "Wskazany dokument nie jest zwykłym plikiem.")
        return resolved

    def save_context_asset_bytes_tracked(
        self,
        context_id: str,
        filename: str,
        data: bytes,
    ) -> tuple[str, Path, str, bool]:
        """Atomically persist a site-context artifact returning ``(rel, abs_path, sha256, created_new)``."""
        safe_ctx = self._validate_entity_segment(context_id, "kontekstu działki")
        safe_name = self._validate_sidecar_filename(filename)
        if not data:
            raise WorkspaceError("EMPTY_FILE", "Plik kontekstu działki jest pusty.")
        if len(data) > MAX_CONTEXT_ASSET_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik kontekstu działki przekracza limit rozmiaru ({MAX_CONTEXT_ASSET_BYTES} B).",
            )
        ext = Path(safe_name).suffix.lower()
        sha = hashlib.sha256(data).hexdigest()
        stem_safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(safe_name).stem).strip("._-")[:64] or "kontekst"
        stored_name = self._validate_sidecar_filename(f"{sha[:12]}_{stem_safe}{ext}")
        target_dir = self._ensure_safe_sidecar_dir("context", safe_ctx)
        target = target_dir / stored_name
        if target.is_symlink():
            raise WorkspaceSecurityError("SYMLINK_ESCAPE", "Zapis pliku kontekstu przez link symboliczny jest zabroniony.")
        if target.exists():
            if not target.is_file():
                raise WorkspaceSecurityError("INVALID_FILE_TYPE", "Ścieżka docelowa kontekstu nie jest zwykłym plikiem.")
            existing_sha = hashlib.sha256(
                self._read_regular_file_bounded(target, MAX_CONTEXT_ASSET_BYTES, "kontekstu działki")
            ).hexdigest()
            if existing_sha != sha:
                raise WorkspaceConflictError(
                    "CONTEXT_FILE_COLLISION",
                    "Plik kontekstu o tej samej nazwie docelowej już istnieje i ma inną zawartość.",
                )
            return self.to_relative_posix(target), target, sha, False
        _write_atomic(target, data, "Nie udało się zapisać pliku kontekstu działki.")
        return self.to_relative_posix(target), target, sha, True

    def save_context_asset_bytes(
        self,
        context_id: str,
        filename: str,
        data: bytes,
    ) -> tuple[str, Path, str]:
        """Atomically persist a site-context artifact under ``workspace/context/<context_id>/``."""
        rel, target, sha, _ = self.save_context_asset_bytes_tracked(context_id, filename, data)
        return rel, target, sha

    def resolve_context_asset_path(self, rel_path: str) -> Path:
        """Resolve a site-context asset strictly inside ``workspace/context/`` without symlinks."""
        parts = self._validate_strict_sidecar_rel_path(rel_path, "context", 3)
        self._validate_entity_segment(parts[1], "kontekstu działki")
        self._validate_sidecar_filename(parts[2])
        self._check_unresolved_sidecar_chain(*parts[:-1])
        resolved = self.resolve_workspace_path(rel_path, require_json=False, must_exist=True, forbid_final_symlink=True)
        if not resolved.is_file():
            raise WorkspaceSecurityError("INVALID_FILE_TYPE", "Zasób kontekstu nie jest zwykłym plikiem.")
        return resolved

    # -----------------------------------------------------------------------
    # Quantity Takeoff profile sidecars (v0.9 – TASK 009C)
    # -----------------------------------------------------------------------

    def takeoff_profile_path(self, linked_relative_path: str) -> Path:
        """Return symlink-safe sidecar path inside ``workspace/takeoffs/`` for a project file."""
        try:
            fname = dossier_filename_for_path(linked_relative_path)
        except DocumentationError as exc:
            raise WorkspaceSecurityError("INVALID_PATH", str(exc)) from exc
        self._check_unresolved_sidecar_chain("takeoffs")
        return self.resolve_workspace_path(
            f"takeoffs/{fname}", require_json=True, forbid_final_symlink=True
        )

    def read_takeoff_profile(
        self,
        linked_relative_path: str,
        *,
        expected_project_id: str | None = None,
    ) -> TakeoffProfileSidecar | None:
        """Read the sidecar ``TakeoffProfileSidecar`` for one workspace project, or None when absent."""
        norm_expected = self.to_relative_posix(
            self.resolve_workspace_path(linked_relative_path, require_json=True, forbid_final_symlink=False)
        )
        target = self.takeoff_profile_path(norm_expected)
        if not target.exists():
            return None
        try:
            raw = self._read_regular_file_bounded(
                target, MAX_TAKEOFF_PROFILE_JSON_BYTES, "profilu przedmiaru"
            )
            if len(raw) == 0:
                return None
            sidecar = TakeoffProfileSidecar.model_validate_json(raw)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się odczytać pliku profilu przedmiaru.") from exc
        except ValidationError as exc:
            raise WorkspaceError(
                "INVALID_TAKEOFF_PROFILE_JSON",
                "Zapisany plik profilu przedmiaru jest uszkodzony lub niezgodny ze schematem.",
            ) from exc
        norm_actual = posixpath.normpath(sidecar.linked_relative_path.strip().replace("\\", "/"))
        if norm_actual != norm_expected:
            raise WorkspaceError(
                "INVALID_TAKEOFF_PROFILE_JSON",
                "Zapisany plik profilu przedmiaru odwołuje się do innej ścieżki projektu.",
            )
        if expected_project_id is not None and sidecar.project_id != expected_project_id:
            raise WorkspaceConflictError(
                "PROJECT_ID_MISMATCH",
                "Zapisany profil przedmiaru dotyczy innego identyfikatora projektu niż otwarta sesja.",
            )
        return sidecar

    def write_takeoff_profile(
        self,
        linked_relative_path: str,
        project_id: str,
        profile: TakeoffProfile,
        *,
        updated_at_utc: str | None = None,
    ) -> tuple[Path, TakeoffProfileSidecar]:
        """Atomically persist a ``TakeoffProfileSidecar`` inside ``workspace/takeoffs/``."""
        norm_rel = self.to_relative_posix(
            self.resolve_workspace_path(linked_relative_path, require_json=True, forbid_final_symlink=False)
        )
        sidecar = TakeoffProfileSidecar(
            schema_version="1.0",
            project_id=project_id,
            linked_relative_path=norm_rel,
            profile=profile,
            updated_at_utc=updated_at_utc or datetime.now(UTC).isoformat(timespec="seconds"),
        )
        payload = (sidecar.model_dump_json(indent=2) + "\n").encode("utf-8")
        if len(payload) > MAX_TAKEOFF_PROFILE_JSON_BYTES:
            raise WorkspaceSecurityError(
                "FILE_TOO_LARGE",
                f"Plik profilu przedmiaru przekracza limit rozmiaru ({MAX_TAKEOFF_PROFILE_JSON_BYTES} B).",
            )
        target = self.takeoff_profile_path(norm_rel)
        self._ensure_safe_sidecar_dir("takeoffs")
        _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
        _write_atomic(target, payload, "Nie udało się zapisać pliku profilu przedmiaru.")
        return target, sidecar

    # -----------------------------------------------------------------------
    # Business Pilot sidecars (v1.0 – TASK 010C)
    # -----------------------------------------------------------------------

    def pilot_case_path(self, case_id: str) -> Path:
        """Return symlink-safe sidecar path inside ``workspace/pilots/`` for one ``PilotCase``."""
        if (
            not isinstance(case_id, str)
            or not SAFE_PILOT_ID_RE.match(case_id)
            or case_id.upper() in _WINDOWS_RESERVED_STEMS
        ):
            raise WorkspaceSecurityError(
                "INVALID_PATH",
                "Identyfikator przypadku pilotażowego zawiera niedozwolone znaki lub nazwę zastrzeżoną.",
            )
        self._check_unresolved_sidecar_chain("pilots")
        return self.resolve_workspace_path(
            f"pilots/{case_id}.json", require_json=True, forbid_final_symlink=True
        )

    def read_pilot_case(self, case_id: str) -> PilotCase:
        """Read and validate one ``PilotCase`` sidecar from ``workspace/pilots/``."""
        target = self.pilot_case_path(case_id)
        if not target.exists():
            raise WorkspaceNotFoundError(f"Nie znaleziono przypadku pilotażowego '{case_id}'.")
        try:
            raw = self._read_regular_file_bounded(
                target, MAX_PILOT_JSON_BYTES, "przypadku pilotażowego"
            )
            case = PilotCase.model_validate_json(raw)
        except FileNotFoundError as exc:
            raise WorkspaceNotFoundError(f"Nie znaleziono przypadku pilotażowego '{case_id}'.") from exc
        except OSError as exc:
            raise WorkspaceError("IO_ERROR", "Nie udało się odczytać pliku przypadku pilotażowego.") from exc
        except ValidationError as exc:
            raise WorkspaceError(
                "INVALID_PILOT_CASE_JSON",
                "Zapisany plik przypadku pilotażowego jest uszkodzony lub niezgodny ze schematem.",
            ) from exc
        if case.case_id != case_id:
            raise WorkspaceError(
                "INVALID_PILOT_CASE_JSON",
                "Identyfikator w pliku przypadku pilotażowego nie odpowiada nazwie pliku.",
            )
        return case

    def list_pilot_cases(self) -> list[PilotCase]:
        """List all valid ``PilotCase`` sidecars sorted by ``case_id`` (symlink-safe)."""
        self._check_unresolved_sidecar_chain("pilots")
        pilots_dir = self._root / "pilots"
        if not pilots_dir.exists():
            return []
        if pilots_dir.is_symlink() or not pilots_dir.is_dir():
            raise WorkspaceSecurityError("INVALID_FILE_TYPE", "Katalog pilots/ nie jest zwykłym katalogiem.")
        cases: list[PilotCase] = []
        seen_lower: set[str] = set()
        for entry in sorted(pilots_dir.iterdir(), key=lambda p: p.name):
            # Strict lowercase .json prevents Linux *.JSON mismatch with pilot_case_path().
            if entry.suffix != ".json":
                continue
            if entry.is_symlink():
                raise WorkspaceSecurityError(
                    "SYMLINK_FORBIDDEN", "Wykryto dowiązanie symboliczne w katalogu pilots/."
                )
            cid = entry.stem
            if not SAFE_PILOT_ID_RE.match(cid) or cid.upper() in _WINDOWS_RESERVED_STEMS:
                continue
            lower_key = cid.lower()
            if lower_key in seen_lower:
                raise WorkspaceConflictError(
                    "PILOT_CASE_EXISTS",
                    f"Kolizja wielkości liter identyfikatora przypadku pilotażowego '{cid}'.",
                )
            seen_lower.add(lower_key)
            cases.append(self.read_pilot_case(cid))
        return cases

    def save_pilot_case(self, case: PilotCase, *, overwrite: bool = True) -> tuple[Path, PilotCase]:
        """Atomically persist a ``PilotCase`` sidecar inside ``workspace/pilots/`` (file-locked)."""
        target = self.pilot_case_path(case.case_id)
        with self._file_lock(f"pilot:{case.case_id.lower()}"):
            if not overwrite and target.exists():
                raise WorkspaceConflictError(
                    "PILOT_CASE_EXISTS",
                    f"Przypadek pilotażowy '{case.case_id}' już istnieje.",
                )
            stamped = case.model_copy(update={"updated_at_utc": utc_now_iso()})
            payload = (stamped.model_dump_json(indent=2) + "\n").encode("utf-8")
            if len(payload) > MAX_PILOT_JSON_BYTES:
                raise WorkspaceSecurityError(
                    "FILE_TOO_LARGE",
                    f"Plik przypadku pilotażowego przekracza limit rozmiaru ({MAX_PILOT_JSON_BYTES} B).",
                )
            self._ensure_safe_sidecar_dir("pilots")
            _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
            _write_atomic(target, payload, "Nie udało się zapisać pliku przypadku pilotażowego.")
            return target, stamped

    def delete_pilot_case(self, case_id: str) -> None:
        """Delete one ``PilotCase`` sidecar without touching any ``Apartment`` files (file-locked)."""
        target = self.pilot_case_path(case_id)
        with self._file_lock(f"pilot:{case_id.lower()}"):
            if not target.exists():
                raise WorkspaceNotFoundError(f"Nie znaleziono przypadku pilotażowego '{case_id}'.")
            _check_no_symlink_escape(self._root, target, forbid_final_symlink=True)
            try:
                target.unlink()
            except FileNotFoundError as exc:
                raise WorkspaceNotFoundError(f"Nie znaleziono przypadku pilotażowego '{case_id}'.") from exc
            except OSError as exc:
                raise WorkspaceError("IO_ERROR", "Nie udało się usunąć pliku przypadku pilotażowego.") from exc
