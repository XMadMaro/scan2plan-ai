"""Local-only FastAPI backend for Scan2Plan AI interactive editor (v0.4 – TASK 004B).

Security & architectural guarantees:
- Binds strictly to local loopback (`127.0.0.1` by default); refuses non-loopback hosts.
- Host-header validation (defends against DNS rebinding).
- Explicit loopback-only CORS allow-list (wildcards and external domains rejected at startup).
- Cross-site CSRF / exfiltration defense on `/api/*` (`Origin`, `Referer`, `Sec-Fetch-Site`,
  plus JSON `Content-Type` or `X-Scan2Plan-Client` requirement on all mutating methods).
- Workspace-confined file access (`WorkspaceStore`) including underlay assets & symlink defense.
- Single Source of Truth: delegates 100% of editing, validation, scene generation, and verified
  DXF/PDF/SVG export to the deterministic Python core.
"""

from __future__ import annotations

import base64
import binascii
import io
import math
import os
import re
import sqlite3
import stat
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin
from urllib.parse import urlparse

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.middleware.base import BaseHTTPMiddleware

from scan2plan.ai_proposals import (
    MAX_TRANSCRIPT_CHARS,
    AiProposal,
    AiProposalError,
    EvaluatedProposalBatch,
    FieldNoteTranscript,
    ProposalAssessment,
    ProposalStatus,
    evaluate_proposal_batch,
    preview_ai_proposal,
)
from scan2plan.audio import (
    FfmpegMissingError,
    RecordingError,
    Transcriber,
    prepare_recording,
    transcript_id_for,
)
from scan2plan.calibration import CalibrationError
from scan2plan.change_history import ChangeHistoryError
from scan2plan.diff_api import create_diff_router
from scan2plan.diff_docs_export import DiffDocxVerificationError, DiffXlsxVerificationError
from scan2plan.diff_dxf_export import DiffDxfVerificationError
from scan2plan.diff_engine import DiffBlockedError
from scan2plan.diff_pdf_export import DiffPdfVerificationError
from scan2plan.diff_svg_export import DiffSvgVerificationError
from scan2plan.docs_api import create_docs_router
from scan2plan.documentation import DocsDependencyError, DocumentationError
from scan2plan.docx_export import DocxVerificationError
from scan2plan.draft import (
    DraftApartmentPreviewResponse,
    DraftCalibrateRequest,
    DraftIrregularRoomRequest,
    DraftRectRoomRequest,
    calibrate_underlay_draft,
    preview_irregular_draft,
    preview_rectangle_draft,
    preview_triangulate_draft,
    preview_vectorize_draft,
)
from scan2plan.dxf_export import DxfVerificationError, ExportBlockedError, export_dxf
from scan2plan.dxf_import import DxfImportError, extract_dxf_segments
from scan2plan.edit_history import (
    EditSession,
    HistoryEntry,
    HistoryTransitionResult,
    SessionStateSummary,
)
from scan2plan.edit_operations import (
    ApprovedElementProtectedError,
    EditApplyResult,
    EditBlockedError,
    EditImpactPreview,
    EditOperation,
    StaleRevisionError,
    parse_edit_operation,
)
from scan2plan.gemini_adapter import (
    DEFAULT_PROPOSAL_MODEL,
    DEFAULT_TRANSCRIPTION_MODEL,
    GeminiKeyError,
    GeminiLimitError,
    GeminiProposalExtractor,
    GeminiTranscriber,
)
from scan2plan.geometry import GeometryError, calculate_apartment_metrics
from scan2plan.llm_adapter import (
    DEFAULT_OLLAMA_URL,
    LlmAdapterError,
    LlmModelNotFoundError,
    LlmResponseError,
    LlmTimeoutError,
    LlmUnavailableError,
    NonLocalLlmError,
    OllamaProposalExtractor,
    ProposalExtractor,
    build_context_summary,
)
from scan2plan.models import (
    Apartment,
    ApartmentMetrics,
    NonBlankStr,
    PointUV,
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
    ValidationReport,
)
from scan2plan.package_export import ZipVerificationError
from scan2plan.pdf_export import (
    PdfFontError,
    PdfScaleOverflowError,
    PdfVerificationError,
    export_pdf,
)
from scan2plan.geoportal import (
    GeoportalError,
    GeoportalNetworkDisabledError,
    GeoportalResponseError,
    GeoportalSecurityError,
)
from scan2plan.property_api import create_property_router
from scan2plan.property_models import (
    PropertyCatalogError,
    PropertyConflictError,
    PropertyNotFoundError,
    PropertySecurityError,
)
from scan2plan.photo_pdf_export import PhotoPdfError, PhotoPdfVerificationError
from scan2plan.scene import SceneDTO
from scan2plan.svg_export import SvgVerificationError, export_svg
from scan2plan.capture_api import create_capture_router
from scan2plan.mobile_capture_models import MobileCaptureError
from scan2plan.pilot_api import create_pilot_router
from scan2plan.pilot_export import PilotExportVerificationError
from scan2plan.pilot_models import PilotError
from scan2plan.takeoff_api import create_takeoff_router
from scan2plan.takeoff_models import TakeoffError
from scan2plan.takeoff_xlsx_export import TakeoffExportVerificationError
from scan2plan.triangulation import RoomMeasurementInput, TriangulationError
from scan2plan.underlay_import import (
    DEFAULT_PDF_DPI,
    MAX_UNDERLAY_PIXELS,
    _PILLOW_LIMIT_LOCK,
    UnderlayImportError,
    compute_file_sha256,
    import_underlay,
)
from scan2plan.validation import report_with_rejected_errors, validate_apartment
from scan2plan.vectorization import VectorizationError, VectorizationInput
from scan2plan.workspace import (
    MAX_PROJECT_JSON_BYTES,
    MAX_RECORDING_UPLOAD_BYTES,
    MAX_UNDERLAY_UPLOAD_BYTES,
    ProjectSummary,
    RecordingSummary,
    TranscriptSummary,
    TranscriptWriteInProgressError,
    UnderlayFileSummary,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceSecurityError,
    WorkspaceStore,
    _write_atomic,
)
from scan2plan.xlsx_export import XlsxVerificationError

MAX_DXF_PREVIEW_SEGMENTS: int = 20_000
_ALLOWED_PREVIEW_RASTER_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LOOPBACK_HOST_RE = re.compile(
    r"^(?:\[(::1)\]|(127\.0\.0\.1|localhost))(?::(\d{1,5}))?$",
    re.IGNORECASE,
)


class ModelValidationBlockedError(ValueError):
    """Raised on non-export endpoints when an Apartment model has blocking validation errors."""

    def __init__(self, report: ValidationReport, message: str) -> None:
        self.report = report
        super().__init__(message)


def _sanitize_download_stem(project_id: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", project_id.strip()).strip("._")[:80].rstrip("._")
    return cleaned or "scan2plan_export"


def _sanitize_json_value(obj: Any) -> Any:
    """Recursively convert non-JSON-safe objects (NaN/Inf, bytes, Exceptions, Paths) for JSONResponse."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else str(obj)
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if isinstance(obj, BaseException):
        return str(obj)
    if isinstance(obj, Path):
        return obj.name
    if isinstance(obj, dict):
        return {str(k): _sanitize_json_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_sanitize_json_value(item) for item in obj]
    return str(obj)


def _is_valid_loopback_host(raw_host: str) -> bool:
    cleaned = raw_host.strip()
    m = _LOOPBACK_HOST_RE.fullmatch(cleaned)
    if m is None:
        return False
    port_str = m.group(3)
    if port_str is not None:
        if len(port_str) > 1 and port_str.startswith("0"):
            return False
        port_val = int(port_str)
        if not (1 <= port_val <= 65535):
            return False
    return True


def _normalize_origin_from_url(raw_url: str, *, allow_path: bool = False) -> str | None:
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if not allow_path and (parsed.path != "" or parsed.query or parsed.fragment):
        return None
    try:
        port_val = parsed.port
    except ValueError:
        return None
    if port_val is not None and not (1 <= port_val <= 65535):
        return None
    host = parsed.hostname.lower()
    formatted_host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{formatted_host}:{port_val}" if port_val is not None else f"{scheme}://{formatted_host}"


def _validate_loopback_origin(origin: str) -> str:
    cleaned = origin.strip().rstrip("/")
    if not cleaned or cleaned == "*":
        raise ValueError("Wildcard '*' oraz puste origin w CORS są zabronione.")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Nieprawidłowy adres origin CORS: '{origin}'.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"Origin CORS nie może zawierać danych uwierzytelniania (userinfo): '{origin}'.")
    host = parsed.hostname.lower()
    if host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Dozwolone są wyłącznie lokalne originy loopback (127.0.0.1 / localhost / ::1), "
            f"otrzymano: '{origin}'."
        )
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError(f"Origin CORS nie może zawierać ścieżki ani parametrów: '{origin}'.")
    try:
        port_val = parsed.port
    except ValueError as exc:
        raise ValueError(f"Nieprawidłowy numer portu w origin CORS: '{origin}'.") from exc
    if port_val is not None and not (1 <= port_val <= 65535):
        raise ValueError(f"Nieprawidłowy numer portu w origin CORS: '{origin}'.")
    formatted_host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{formatted_host}:{port_val}" if port_val is not None else f"{scheme}://{formatted_host}"


def _reject_non_finite_recursive(value: Any, path: str = "body") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Nieskończona wartość liczbowa (NaN/Infinity) w polu '{path}' jest zabroniona.")
    if isinstance(value, dict):
        for k, v in value.items():
            _reject_non_finite_recursive(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _reject_non_finite_recursive(item, f"{path}[{idx}]")


def _unwrap_annotation(ann: Any) -> Any:
    while get_origin(ann) is Annotated:
        ann = get_args(ann)[0]
    return ann


def _reject_bool_for_annotation(ann: Any, value: Any, path: str) -> None:
    if value is None:
        return
    ann = _unwrap_annotation(ann)
    origin = get_origin(ann)
    args = get_args(ann)

    if origin is Union or str(origin) == "types.UnionType" or (hasattr(ann, "__class__") and ann.__class__.__name__ == "UnionType"):
        non_none = [_unwrap_annotation(a) for a in args if a is not type(None)]
        if bool in non_none:
            return
        if any(a in (int, float) for a in non_none) and isinstance(value, bool):
            raise ValueError(f"Pole liczbowe '{path}' nie akceptuje wartości logicznej (bool).")
        for sub_ann in non_none:
            if isinstance(sub_ann, type) and issubclass(sub_ann, BaseModel) and isinstance(value, dict):
                _reject_bool_in_numeric_model(sub_ann, value, path)
                continue
            sub_origin = get_origin(sub_ann)
            if sub_origin in (tuple, list, Sequence) and isinstance(value, (list, tuple)):
                _reject_bool_for_annotation(sub_ann, value, path)
                continue
            if sub_origin in (dict, Mapping) and isinstance(value, dict):
                _reject_bool_for_annotation(sub_ann, value, path)
                continue
        return

    if ann in (int, float) and isinstance(value, bool):
        raise ValueError(f"Pole liczbowe '{path}' nie akceptuje wartości logicznej (bool).")

    if isinstance(ann, type) and issubclass(ann, BaseModel):
        if isinstance(value, dict):
            _reject_bool_in_numeric_model(ann, value, path)
        return

    if origin in (tuple, list, Sequence) and isinstance(value, (list, tuple)):
        elem_ann = args[0] if args else Any
        for idx, item in enumerate(value):
            _reject_bool_for_annotation(elem_ann, item, f"{path}[{idx}]")
        return

    if origin in (dict, Mapping) and isinstance(value, dict):
        val_ann = args[1] if len(args) >= 2 else Any
        for k, v in value.items():
            _reject_bool_for_annotation(val_ann, v, f"{path}.{k}")


def _reject_bool_in_numeric_model(model_cls: type[BaseModel], data: dict[str, Any], path: str) -> None:
    for fname, finfo in model_cls.model_fields.items():
        if fname in data:
            _reject_bool_for_annotation(finfo.annotation, data[fname], f"{path}.{fname}")


def _build_allowed_origins(port: int, custom_origins: Sequence[str] | None) -> tuple[str, ...]:
    if custom_origins is not None:
        validated = [_validate_loopback_origin(o) for o in custom_origins]
        if not validated:
            raise ValueError("Lista allowed_origins nie może być pusta.")
        return tuple(dict.fromkeys(validated))

    defaults = [
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://[::1]:5173",
    ]
    return tuple(dict.fromkeys(defaults))


def _error_json(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
) -> JSONResponse:
    payload: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
        }
    }
    if details is not None:
        payload["error"]["details"] = _sanitize_json_value(details)
    return JSONResponse(status_code=status_code, content=payload)


# ---------------------------------------------------------------------------
# Request / Response DTOs
# ---------------------------------------------------------------------------

class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"] = "ok"
    mode: Literal["local_offline"] = "local_offline"
    workspace_name: str
    version: str
    session_count: int


class ProjectListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    projects: tuple[ProjectSummary, ...]


class OpenSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_path: NonBlankStr


class CreateProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: NonBlankStr
    apartment: Apartment
    overwrite: bool = False
    open_session: bool = True

    @model_validator(mode="before")
    @classmethod
    def _validate_strict_numbers(cls, data: Any) -> Any:
        if isinstance(data, dict):
            _reject_non_finite_recursive(data, "request")
            apt_raw = data.get("apartment")
            if isinstance(apt_raw, dict):
                _reject_bool_in_numeric_model(Apartment, apt_raw, "apartment")
        return data

    @model_validator(mode="after")
    def _validate_post_coercion_finite(self) -> CreateProjectRequest:
        _reject_non_finite_recursive(self.apartment.model_dump(mode="python"), "apartment")
        return self


class SessionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: NonBlankStr
    relative_path: NonBlankStr
    disk_sha256: NonBlankStr
    external_change_detected: bool
    apartment: Apartment
    scene: SceneDTO
    metrics: ApartmentMetrics | None = None
    validation: ValidationReport
    summary: SessionStateSummary
    history: tuple[HistoryEntry, ...] = ()
    redo_history: tuple[HistoryEntry, ...] = ()


class CreateProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    project: ProjectSummary
    session: SessionResponse | None = None


class ApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    operation: EditOperation | None = None
    preview_id: NonBlankStr | None = None


class ApplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    result: EditApplyResult
    summary: SessionStateSummary
    history: tuple[HistoryEntry, ...]
    redo_history: tuple[HistoryEntry, ...]
    external_change_detected: bool


class HistoryTransitionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    transition: HistoryTransitionResult
    summary: SessionStateSummary
    history: tuple[HistoryEntry, ...]
    redo_history: tuple[HistoryEntry, ...]
    external_change_detected: bool


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    force_overwrite: bool = False


class SaveAsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_path: NonBlankStr
    overwrite: bool = False


class SaveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: NonBlankStr
    relative_path: NonBlankStr
    sha256: NonBlankStr
    revision: int
    is_dirty: bool
    external_change_detected: bool


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["dxf", "pdf", "svg", "json"]
    scale: Literal[20, 50, 100] | None = None
    paper: Literal["A4", "A3"] = "A4"
    include_underlay: bool = False


class UnderlayListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    underlays: tuple[UnderlayFileSummary, ...]


class ImportUnderlayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: NonBlankStr | None = None
    filename: NonBlankStr | None = None
    data_base64: str | None = None
    underlay_id: NonBlankStr | None = None
    pdf_page: int = Field(default=1, ge=1)
    pdf_dpi: float = DEFAULT_PDF_DPI
    declared_scale: int | None = Field(default=None, ge=1)
    dxf_units: NonBlankStr | None = None
    dxf_layer: NonBlankStr | None = None

    @model_validator(mode="before")
    @classmethod
    def _validate_strict_numbers(cls, data: Any) -> Any:
        if isinstance(data, dict):
            _reject_non_finite_recursive(data, "import_underlay")
            _reject_bool_in_numeric_model(cls, data, "import_underlay")
        return data

    @model_validator(mode="after")
    def _validate_source_choice(self) -> ImportUnderlayRequest:
        has_rel = self.relative_path is not None
        has_upload = self.filename is not None or self.data_base64 is not None
        if has_rel == has_upload:
            raise ValueError(
                "Podaj dokładnie jedno źródło podkładu: 'relative_path' albo parę ('filename' + 'data_base64')."
            )
        if has_upload and (self.filename is None or not self.data_base64):
            raise ValueError("Przesyłanie podkładu wymaga obu pól: 'filename' oraz 'data_base64'.")
        if not math.isfinite(self.pdf_dpi) or self.pdf_dpi <= 0.0:
            raise ValueError("Pole 'pdf_dpi' musi być dodatnią skończoną liczbą.")
        return self


class DxfSegmentPreviewDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    layer: str
    start: PointUV
    end: PointUV
    entity_type: str


class ImportUnderlayResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    underlay: UnderlayReference
    preview_image_path: str | None = None
    dxf_segments: tuple[DxfSegmentPreviewDTO, ...] = ()
    dxf_segment_count: int = 0
    dxf_segments_truncated: bool = False


class CalibrateUnderlayResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    underlay: UnderlayReference


class RecordingListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    recordings: tuple[RecordingSummary, ...]


class ImportRecordingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: str | None = None
    filename: str | None = None
    data_base64: str | None = None

    @model_validator(mode="after")
    def _validate_source_choice(self) -> ImportRecordingRequest:
        has_path = self.relative_path is not None and bool(self.relative_path.strip())
        has_upload = self.filename is not None or self.data_base64 is not None
        if has_path == has_upload:
            raise ValueError(
                "Podaj albo istniejącą ścieżkę 'relative_path' w katalogu roboczym, "
                "albo parę 'filename' + 'data_base64' (dokładnie jedno źródło)."
            )
        if has_upload and (
            not self.filename
            or not self.filename.strip()
            or self.data_base64 is None
            or not self.data_base64.strip()
        ):
            raise ValueError("Przy przesyłaniu pliku wymagane są oba pola: 'filename' i 'data_base64'.")
        return self


class ImportRecordingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: str
    transcript_id: str
    duration_s: float
    origin: Literal["audio", "video"]
    warnings: tuple[str, ...] = ()
    has_existing_transcript: bool


class TranscriptListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    transcripts: tuple[TranscriptSummary, ...]


class TranscribeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: NonBlankStr
    provider: Literal["gemini"] = "gemini"
    model: str | None = None


class TranscribeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    transcript: FieldNoteTranscript
    relative_path: str
    cached: bool
    duration_s: float
    warnings: tuple[str, ...] = ()


class UpdateTranscriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    text: NonBlankStr = Field(max_length=MAX_TRANSCRIPT_CHARS)


class AiProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    provider: Literal["gemini", "ollama"] = "gemini"
    model: str | None = None
    ollama_url: str = DEFAULT_OLLAMA_URL
    transcript_id: str | None = None
    text: str | None = Field(default=None, max_length=MAX_TRANSCRIPT_CHARS)
    selected_element_id: str | None = None
    include_proposed_scene: bool = True

    @model_validator(mode="after")
    def _validate_note_source(self) -> AiProposeRequest:
        has_id = self.transcript_id is not None and bool(self.transcript_id.strip())
        has_text = self.text is not None
        if has_id == has_text:
            raise ValueError("Podaj dokładnie jedno źródło notatki: 'transcript_id' albo 'text'.")
        if has_text and (self.text is None or not self.text.strip()):
            raise ValueError("Treść notatki w polu 'text' nie może być pusta.")
        return self


class AiProposeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    session_id: str
    base_revision: int
    batch: EvaluatedProposalBatch
    session_summary: SessionStateSummary


class AiPreviewProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    proposal: AiProposal
    transcript_id: str | None = None
    text: str | None = Field(default=None, max_length=MAX_TRANSCRIPT_CHARS)
    include_proposed_scene: bool = True

    @model_validator(mode="after")
    def _validate_note_source(self) -> AiPreviewProposalRequest:
        has_id = self.transcript_id is not None and bool(self.transcript_id.strip())
        has_text = self.text is not None
        if has_id == has_text:
            raise ValueError("Podaj dokładnie jedno źródło notatki: 'transcript_id' albo 'text'.")
        if has_text and (self.text is None or not self.text.strip()):
            raise ValueError("Treść notatki w polu 'text' nie może być pusta.")
        return self


MAX_HTTP_REQUEST_BYTES: int = 75 * 1024 * 1024  # 75 MB pre-body DoS guard


def _sanitize_error_message(message: str, workspace_root: Path) -> str:
    """Strip host workspace root, Unix/Windows paths, and any configured API key from HTTP errors."""
    cleaned = message.replace(str(workspace_root), "<workspace>")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        cleaned = cleaned.replace(api_key, "<redacted>")
    cleaned = re.sub(
        r"/(?:tmp|var|home|opt|srv|mnt|data|root|etc|usr|Users|private|run)/[^\s'\"]+",
        "<path>",
        cleaned,
    )
    return re.sub(r"[A-Za-z]:[\\/][^\s'\"]+", "<path>", cleaned)


def _decode_base64_upload(
    raw_b64: str,
    *,
    max_bytes: int = MAX_UNDERLAY_UPLOAD_BYTES,
    label: str = "podkładu",
    code_prefix: str = "UNDERLAY",
) -> bytes:
    """Strictly decode a base64 upload while enforcing `max_bytes` before decode."""
    max_encoded_len = ((max_bytes + 2) // 3) * 4
    # Cheap pre-check BEFORE regex compaction so whitespace padding cannot force big allocations.
    if len(raw_b64) > max_encoded_len * 2:
        raise WorkspaceSecurityError(
            "FILE_TOO_LARGE",
            f"Plik {label} przekracza maksymalny limit rozmiaru ({max_bytes // (1024 * 1024)} MB).",
        )
    compact = re.sub(r"\s+", "", raw_b64)
    if not compact:
        raise WorkspaceError(f"{code_prefix}_EMPTY_FILE", f"Przesłany plik {label} jest pusty.")
    if compact.lower().startswith("data:") or "," in compact:
        raise WorkspaceError(
            f"{code_prefix}_INVALID_BASE64",
            "Pole 'data_base64' musi zawierać czysty ciąg base64 (bez prefiksu data:).",
        )
    if len(compact) > max_encoded_len:
        raise WorkspaceSecurityError(
            "FILE_TOO_LARGE",
            f"Plik {label} przekracza maksymalny limit rozmiaru ({max_bytes // (1024 * 1024)} MB).",
        )
    try:
        decoded = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WorkspaceError(
            f"{code_prefix}_INVALID_BASE64",
            f"Nieprawidłowe kodowanie base64 przesłanego pliku {label}.",
        ) from exc
    if not decoded:
        raise WorkspaceError(f"{code_prefix}_EMPTY_FILE", f"Przesłany plik {label} jest pusty.")
    if len(decoded) > max_bytes:
        raise WorkspaceSecurityError(
            "FILE_TOO_LARGE",
            f"Plik {label} przekracza maksymalny limit rozmiaru ({max_bytes // (1024 * 1024)} MB).",
        )
    return decoded


def _render_safe_png_bytes(asset_path: Path) -> bytes:
    """Decode an image safely under Pillow pixel guard and return normalized EXIF-transposed PNG bytes."""
    with _PILLOW_LIMIT_LOCK:
        old_limit = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = MAX_UNDERLAY_PIXELS
        try:
            with Image.open(asset_path) as im:
                if im.size[0] * im.size[1] > MAX_UNDERLAY_PIXELS:
                    raise WorkspaceError(
                        "UNDERLAY_IMAGE_TOO_LARGE",
                        "Obraz podkładu przekracza dopuszczalny limit pikseli.",
                    )
                transposed = ImageOps.exif_transpose(im)
                if transposed.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                    transposed = transposed.convert("RGB")
                buf = io.BytesIO()
                transposed.save(buf, format="PNG")
            return buf.getvalue()
        except WorkspaceError:
            raise
        except Image.DecompressionBombError as exc:
            raise WorkspaceError(
                "UNDERLAY_IMAGE_TOO_LARGE",
                "Obraz podkładu przekracza dopuszczalny limit pikseli.",
            ) from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise WorkspaceError(
                "UNDERLAY_IMAGE_INVALID",
                "Nie można bezpiecznie zdekodować obrazu podkładu (uszkodzony lub nieobsługiwany plik).",
            ) from exc
        finally:
            Image.MAX_IMAGE_PIXELS = old_limit


def _parse_strict_model(model_cls: type[BaseModel], payload: dict[str, Any], label: str) -> Any:
    """Validate raw JSON dict rejecting non-finite numbers and booleans in numeric slots pre & post coercion."""
    _reject_non_finite_recursive(payload, label)
    _reject_bool_in_numeric_model(model_cls, payload, label)
    instance = model_cls.model_validate(payload)
    _reject_non_finite_recursive(instance.model_dump(mode="python"), label)
    return instance


# ---------------------------------------------------------------------------
# Security Middleware
# ---------------------------------------------------------------------------

class _LocalSecurityMiddleware(BaseHTTPMiddleware):
    """Enforce loopback Host header, strict Origin/Referer/Sec-Fetch-Site, and CSRF protections."""

    def __init__(self, app: Any, *, allowed_origins: frozenset[str]) -> None:
        super().__init__(app)
        self._allowed_origins = allowed_origins

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        raw_host = request.headers.get("host", "")
        if not _is_valid_loopback_host(raw_host):
            return _error_json(
                403,
                "FORBIDDEN_HOST",
                f"Odrzucono żądanie dla niedozwolonego nagłówka Host: '{raw_host}'. "
                f"Serwer akceptuje wyłącznie lokalne wywołania loopback.",
            )

        is_api = request.url.path.startswith("/api/")
        origin = request.headers.get("origin")
        norm_origin: str | None = None
        if origin is not None:
            norm_origin = _normalize_origin_from_url(origin, allow_path=False)
            if norm_origin is None or norm_origin not in self._allowed_origins:
                return _error_json(
                    403,
                    "FORBIDDEN_ORIGIN",
                    f"Niedozwolony origin żądania: '{origin}'.",
                )

        if is_api:
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site" and (
                norm_origin is None or norm_origin not in self._allowed_origins
            ):
                return _error_json(
                    403,
                    "FORBIDDEN_CROSS_SITE",
                    "Zablokowano żądanie cross-site do lokalnego API Scan2Plan AI.",
                )

            referer = request.headers.get("referer")
            if referer is not None:
                ref_origin = _normalize_origin_from_url(referer, allow_path=True)
                if ref_origin is None or ref_origin not in self._allowed_origins:
                    return _error_json(
                        403,
                        "FORBIDDEN_REFERER",
                        "Zablokowano żądanie do lokalnego API z obcego nagłówka Referer.",
                    )

            if request.method.upper() in _MUTATING_METHODS:
                cl_values = request.headers.getlist("content-length")
                if len(cl_values) > 1 and len(set(cl_values)) > 1:
                    return _error_json(400, "INVALID_CONTENT_LENGTH", "Sprzeczne nagłówki Content-Length.")
                raw_cl = cl_values[0] if cl_values else None
                if raw_cl is not None:
                    if not re.fullmatch(r"[0-9]+", raw_cl):
                        return _error_json(400, "INVALID_CONTENT_LENGTH", "Nieprawidłowy nagłówek Content-Length.")
                    if int(raw_cl) > MAX_HTTP_REQUEST_BYTES:
                        return _error_json(
                            413,
                            "PAYLOAD_TOO_LARGE",
                            f"Żądanie przekracza maksymalny dopuszczalny rozmiar ({MAX_HTTP_REQUEST_BYTES // (1024 * 1024)} MB).",
                        )
                else:
                    # Streaming byte guard for chunked requests without Content-Length.
                    buffered = bytearray()
                    async for chunk in request.stream():
                        buffered.extend(chunk)
                        if len(buffered) > MAX_HTTP_REQUEST_BYTES:
                            return _error_json(
                                413,
                                "PAYLOAD_TOO_LARGE",
                                f"Żądanie przekracza maksymalny dopuszczalny rozmiar ({MAX_HTTP_REQUEST_BYTES // (1024 * 1024)} MB).",
                            )
                    body_bytes = bytes(buffered)
                    sent = False

                    async def _replay_receive() -> dict[str, Any]:
                        nonlocal sent
                        if not sent:
                            sent = True
                            return {"type": "http.request", "body": body_bytes, "more_body": False}
                        return {"type": "http.disconnect"}

                    request = Request(request.scope, receive=_replay_receive)
                raw_ct = (request.headers.get("content-type") or "").strip().lower()
                media_type = raw_ct.split(";", 1)[0].strip()
                client_hdr = (request.headers.get("x-scan2plan-client") or "").strip()
                is_json_ct = media_type == "application/json"
                if not is_json_ct and not client_hdr:
                    return _error_json(
                        415,
                        "CSRF_HEADER_REQUIRED",
                        "Operacje modyfikujące wymagają Content-Type: application/json lub nagłówka X-Scan2Plan-Client.",
                    )

        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if is_api:
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
        return response


# ---------------------------------------------------------------------------
# In-memory Session Registry
# ---------------------------------------------------------------------------

@dataclass
class _SessionRecord:
    session_id: str
    relative_path: str
    resolved_path: Path
    initial_underlay_base_dir: Path
    disk_sha256: str
    edit_session: EditSession
    saved_history_entry_ids: set[str] = field(default_factory=set)
    saved_revision: int = 0


def _build_session_response(store: WorkspaceStore, rec: _SessionRecord) -> SessionResponse:
    apt = rec.edit_session.apartment
    report = validate_apartment(apt)
    metrics: ApartmentMetrics | None = None
    if report.is_valid:
        try:
            metrics = calculate_apartment_metrics(apt)
        except GeometryError:
            metrics = None
    scene = rec.edit_session.get_scene(allow_invalid=True)
    return SessionResponse(
        session_id=rec.session_id,
        relative_path=rec.relative_path,
        disk_sha256=rec.disk_sha256,
        external_change_detected=store.check_external_change(rec.resolved_path, rec.disk_sha256),
        apartment=apt,
        scene=scene,
        metrics=metrics,
        validation=report,
        summary=rec.edit_session.summary(),
        history=rec.edit_session.history,
        redo_history=rec.edit_session.redo_history,
    )


def _export_bytes_for_session(
    store: WorkspaceStore,
    rec: _SessionRecord,
    *,
    fmt: Literal["dxf", "pdf", "svg", "json"],
    scale: Literal[20, 50, 100] | None,
    paper: Literal["A4", "A3"],
    include_underlay: bool,
) -> tuple[bytes, str, str]:
    """Generate verified export artifact in a temporary directory and return (bytes, media_type, filename)."""
    apt = rec.edit_session.apartment
    report = report_with_rejected_errors(validate_apartment(apt))
    if not report.is_valid:
        raise ExportBlockedError(report)

    stem = _sanitize_download_stem(apt.project_id)

    if fmt == "json":
        data = (apt.model_dump_json(indent=2) + "\n").encode("utf-8")
        return data, "application/json; charset=utf-8", f"{stem}.json"

    with tempfile.TemporaryDirectory(prefix="scan2plan_export_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        if fmt == "dxf":
            out_path = tmp_dir / f"{stem}.dxf"
            export_dxf(apt, out_path)
            return out_path.read_bytes(), "application/dxf", f"{stem}.dxf"

        if fmt == "pdf":
            out_path = tmp_dir / f"{stem}.pdf"
            export_pdf(apt, out_path, scale=scale, paper_size=paper)
            suffix = f"_1_{scale}_{paper}" if scale is not None else "_preview"
            return out_path.read_bytes(), "application/pdf", f"{stem}{suffix}.pdf"

        # SVG
        out_path = tmp_dir / f"{stem}.svg"
        underlay_base_dir = rec.resolved_path.parent
        resolved_asset: Path | None = None
        if (
            include_underlay
            and apt.underlay is not None
            and apt.underlay.calibration is not None
        ):
            if (
                (
                    apt.underlay.source_format == UnderlayFormat.PDF
                    or apt.underlay.calibration.coordinate_space == UnderlayCoordinateSpace.PDF_PT
                )
                and apt.underlay.render_image_path is None
            ):
                raise WorkspaceError(
                    "UNDERLAY_NOT_RASTER",
                    "Podkład PDF nie posiada zrasteryzowanego obrazu PNG (zaimportuj z --render-png przed eksportem SVG z podkładem).",
                )
            raw_asset = apt.underlay.render_image_path or apt.underlay.source_path
            resolved_asset = store.resolve_underlay_asset(
                raw_asset,
                project_file=rec.resolved_path,
                fallback_base_dir=rec.initial_underlay_base_dir,
            )
            underlay_base_dir = resolved_asset.parent
        try:
            export_svg(
                apt,
                out_path,
                include_underlay=include_underlay,
                underlay_base_dir=underlay_base_dir,
                allowed_root=store.root,
                embed_underlay_image=True,
                resolved_underlay_path=resolved_asset,
            )
        except (WorkspaceError, ExportBlockedError, SvgVerificationError):
            raise
        except Image.DecompressionBombError as exc:
            raise WorkspaceError(
                "UNDERLAY_IMAGE_TOO_LARGE",
                "Obraz podkładu przekracza dopuszczalny limit pikseli podczas eksportu SVG.",
            ) from exc
        except (UnidentifiedImageError, OSError) as exc:
            raise WorkspaceError(
                "UNDERLAY_IMAGE_INVALID",
                "Nie można bezpiecznie zdekodować pliku obrazu podkładu podczas eksportu SVG.",
            ) from exc
        except DxfImportError as exc:
            raise WorkspaceError(
                "UNDERLAY_DXF_INVALID",
                "Nie można odczytać wektorowego podkładu DXF podczas eksportu SVG.",
            ) from exc
        except ValueError as exc:
            raise WorkspaceError(
                "UNDERLAY_EXPORT_INVALID",
                "Nie można osadzić podkładu archiwalnego w eksporcie SVG.",
            ) from exc
        return out_path.read_bytes(), "image/svg+xml; charset=utf-8", f"{stem}.svg"


def create_app(
    workspace: Path,
    *,
    port: int = 8000,
    allowed_origins: Sequence[str] | None = None,
    frontend_dist: Path | None = None,
    max_sessions: int = 32,
    transcriber_factory: Callable[[str | None], Transcriber] | None = None,
    extractor_factory: Callable[[str, str | None, str | None], ProposalExtractor] | None = None,
) -> FastAPI:
    """Create the local FastAPI backend bound strictly to `workspace`."""
    from scan2plan import __version__

    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"port musi być liczbą całkowitą z zakresu 1–65535 (podano {port!r}).")
    if isinstance(max_sessions, bool) or max_sessions < 1:
        raise ValueError(f"max_sessions musi być >= 1 (podano {max_sessions}).")

    store = WorkspaceStore(workspace)
    origins = _build_allowed_origins(port, allowed_origins)
    origins_set = frozenset(origins)

    dist_root: Path | None = None
    if frontend_dist is not None:
        if not frontend_dist.exists() or not frontend_dist.is_dir():
            raise WorkspaceNotFoundError(
                f"Katalog zbudowanego frontendu nie istnieje: '{frontend_dist}'."
            )
        dist_root = frontend_dist.resolve(strict=True)

    app = FastAPI(
        title="Scan2Plan AI – Local Editor API",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    # Middleware order: CORSMiddleware inner, LocalSecurityMiddleware outer
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Scan2Plan-Client"],
    )
    app.add_middleware(_LocalSecurityMiddleware, allowed_origins=origins_set)

    lock = threading.RLock()
    underlay_lock = threading.Lock()
    recording_lock = threading.Lock()
    ffmpeg_semaphore = threading.Semaphore(2)
    transcript_flight_lock = threading.Lock()
    in_flight_transcripts: set[str] = set()
    sessions: dict[str, _SessionRecord] = {}

    def _get_session_or_404(session_id: str) -> _SessionRecord:
        rec = sessions.get(session_id)
        if rec is None:
            raise WorkspaceNotFoundError(f"Nie znaleziono otwartej sesji edycji '{session_id}'.")
        return rec

    def _ensure_session_capacity() -> None:
        if len(sessions) < max_sessions:
            return
        has_clean = any(not v.edit_session.is_dirty for v in sessions.values())
        if not has_clean:
            raise WorkspaceConflictError(
                "MAX_SESSIONS_REACHED",
                f"Osiągnięto limit otwartych sesji z niezapisanymi zmianami ({max_sessions}). "
                f"Zamknij lub zapisz jedną z sesji przed otwarciem kolejnej.",
            )

    def _register_session(rel_path: str, resolved_path: Path, apt: Apartment, sha256: str) -> _SessionRecord:
        _ensure_session_capacity()
        if len(sessions) >= max_sessions:
            clean_key = next(
                (k for k, v in sessions.items() if not v.edit_session.is_dirty),
                None,
            )
            if clean_key is not None:
                del sessions[clean_key]
        sid = f"sess_{uuid.uuid4().hex[:12]}"
        edit_sess = EditSession(
            apt,
            mark_saved=True,
            underlay_base_dir=resolved_path.parent,
            allowed_root=store.root,
        )
        rec = _SessionRecord(
            session_id=sid,
            relative_path=rel_path,
            resolved_path=resolved_path,
            initial_underlay_base_dir=resolved_path.parent,
            disk_sha256=sha256,
            edit_session=edit_sess,
        )
        sessions[sid] = rec
        return rec

    # Exception handlers (structured Polish JSON, zero host path / traceback leaks)
    @app.exception_handler(WorkspaceSecurityError)
    async def _handle_ws_security(_request: Request, exc: WorkspaceSecurityError) -> JSONResponse:
        return _error_json(403, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(WorkspaceConflictError)
    async def _handle_ws_conflict(_request: Request, exc: WorkspaceConflictError) -> JSONResponse:
        return _error_json(409, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(WorkspaceNotFoundError)
    async def _handle_ws_not_found(_request: Request, exc: WorkspaceNotFoundError) -> JSONResponse:
        return _error_json(404, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(WorkspaceError)
    async def _handle_ws_error(_request: Request, exc: WorkspaceError) -> JSONResponse:
        return _error_json(422, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(StaleRevisionError)
    async def _handle_stale(_request: Request, exc: StaleRevisionError) -> JSONResponse:
        details = exc.preview.model_dump(mode="json") if exc.preview is not None else None
        return _error_json(409, "STALE_REVISION", _sanitize_error_message(str(exc), store.root), details=details)

    @app.exception_handler(ApprovedElementProtectedError)
    async def _handle_approved(_request: Request, exc: ApprovedElementProtectedError) -> JSONResponse:
        details = exc.preview.model_dump(mode="json") if exc.preview is not None else None
        return _error_json(409, "APPROVED_ELEMENT_PROTECTED", _sanitize_error_message(str(exc), store.root), details=details)

    @app.exception_handler(EditBlockedError)
    async def _handle_edit_blocked(_request: Request, exc: EditBlockedError) -> JSONResponse:
        details = exc.preview.model_dump(mode="json") if exc.preview is not None else None
        return _error_json(422, "EDIT_BLOCKED", _sanitize_error_message(str(exc), store.root), details=details)

    @app.exception_handler(ModelValidationBlockedError)
    async def _handle_model_invalid(_request: Request, exc: ModelValidationBlockedError) -> JSONResponse:
        return _error_json(
            422,
            "MODEL_INVALID",
            _sanitize_error_message(str(exc), store.root),
            details=exc.report.model_dump(mode="json"),
        )

    @app.exception_handler(ExportBlockedError)
    async def _handle_export_blocked(_request: Request, exc: ExportBlockedError) -> JSONResponse:
        return _error_json(
            422,
            "EXPORT_BLOCKED",
            "Eksport został zablokowany przez błędy walidacji modelu.",
            details=exc.report.model_dump(mode="json"),
        )

    @app.exception_handler(PdfScaleOverflowError)
    async def _handle_pdf_overflow(_request: Request, exc: PdfScaleOverflowError) -> JSONResponse:
        return _error_json(422, "PDF_SCALE_OVERFLOW", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PdfVerificationError)
    async def _handle_pdf_verify(_request: Request, exc: PdfVerificationError) -> JSONResponse:
        return _error_json(
            422,
            "PDF_VERIFICATION_ERROR",
            "Wygenerowany plik PDF nie przeszedł weryfikacji integralności.",
            details=list(exc.result.failure_reasons),
        )

    @app.exception_handler(DxfVerificationError)
    async def _handle_dxf_verify(_request: Request, exc: DxfVerificationError) -> JSONResponse:
        return _error_json(
            422,
            "DXF_VERIFICATION_ERROR",
            "Wygenerowany plik DXF nie przeszedł kontroli integralności.",
            details=list(exc.result.failure_reasons),
        )

    @app.exception_handler(SvgVerificationError)
    async def _handle_svg_verify(_request: Request, exc: SvgVerificationError) -> JSONResponse:
        return _error_json(
            422,
            "SVG_VERIFICATION_ERROR",
            "Wygenerowany plik SVG nie przeszedł weryfikacji.",
            details=list(exc.result.failure_reasons),
        )

    @app.exception_handler(DxfImportError)
    async def _handle_dxf_import(_request: Request, _exc: DxfImportError) -> JSONResponse:
        return _error_json(
            422,
            "UNDERLAY_DXF_INVALID",
            "Nie można odczytać pliku podkładu DXF.",
        )

    @app.exception_handler(UnderlayImportError)
    async def _handle_underlay_import(_request: Request, exc: UnderlayImportError) -> JSONResponse:
        return _error_json(
            422,
            "UNDERLAY_IMPORT_ERROR",
            _sanitize_error_message(str(exc), store.root),
        )

    @app.exception_handler(CalibrationError)
    async def _handle_calibration_error(_request: Request, exc: CalibrationError) -> JSONResponse:
        return _error_json(
            422,
            "CALIBRATION_ERROR",
            _sanitize_error_message(str(exc), store.root),
        )

    @app.exception_handler(TriangulationError)
    async def _handle_triangulation_error(_request: Request, exc: TriangulationError) -> JSONResponse:
        return _error_json(
            422,
            "TRIANGULATION_ERROR",
            _sanitize_error_message(str(exc), store.root),
        )

    @app.exception_handler(VectorizationError)
    async def _handle_vectorization_error(_request: Request, exc: VectorizationError) -> JSONResponse:
        return _error_json(
            422,
            "VECTORIZATION_ERROR",
            _sanitize_error_message(str(exc), store.root),
        )

    @app.exception_handler(FfmpegMissingError)
    async def _handle_ffmpeg_missing(_request: Request, exc: FfmpegMissingError) -> JSONResponse:
        return _error_json(422, "FFMPEG_MISSING", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(RecordingError)
    async def _handle_recording_error(_request: Request, exc: RecordingError) -> JSONResponse:
        return _error_json(422, "RECORDING_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(AiProposalError)
    async def _handle_ai_proposal_error(_request: Request, exc: AiProposalError) -> JSONResponse:
        return _error_json(422, "AI_PROPOSAL_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(GeminiKeyError)
    async def _handle_gemini_key(_request: Request, exc: GeminiKeyError) -> JSONResponse:
        return _error_json(401, "GEMINI_KEY_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(GeminiLimitError)
    async def _handle_gemini_limit(_request: Request, exc: GeminiLimitError) -> JSONResponse:
        return _error_json(429, "GEMINI_LIMIT_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(NonLocalLlmError)
    async def _handle_non_local_llm(_request: Request, exc: NonLocalLlmError) -> JSONResponse:
        return _error_json(403, "NON_LOCAL_LLM_FORBIDDEN", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(LlmUnavailableError)
    async def _handle_llm_unavailable(_request: Request, exc: LlmUnavailableError) -> JSONResponse:
        return _error_json(503, "LLM_UNAVAILABLE", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(LlmTimeoutError)
    async def _handle_llm_timeout(_request: Request, exc: LlmTimeoutError) -> JSONResponse:
        return _error_json(504, "LLM_TIMEOUT", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(LlmModelNotFoundError)
    async def _handle_llm_model_missing(_request: Request, exc: LlmModelNotFoundError) -> JSONResponse:
        return _error_json(404, "LLM_MODEL_NOT_FOUND", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(LlmResponseError)
    async def _handle_llm_response(_request: Request, exc: LlmResponseError) -> JSONResponse:
        return _error_json(502, "LLM_RESPONSE_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(LlmAdapterError)
    async def _handle_llm_adapter(_request: Request, exc: LlmAdapterError) -> JSONResponse:
        return _error_json(502, "LLM_ADAPTER_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(DocsDependencyError)
    async def _handle_docs_dep(_request: Request, exc: DocsDependencyError) -> JSONResponse:
        return _error_json(501, "DOCS_DEPENDENCY_MISSING", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(DocumentationError)
    async def _handle_documentation_error(_request: Request, exc: DocumentationError) -> JSONResponse:
        return _error_json(422, "DOCUMENTATION_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PhotoPdfError)
    async def _handle_photo_pdf_error(_request: Request, exc: PhotoPdfError) -> JSONResponse:
        return _error_json(422, "PHOTO_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(XlsxVerificationError)
    async def _handle_xlsx_verify(_request: Request, exc: XlsxVerificationError) -> JSONResponse:
        return _error_json(500, "XLSX_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(DocxVerificationError)
    async def _handle_docx_verify(_request: Request, exc: DocxVerificationError) -> JSONResponse:
        return _error_json(500, "DOCX_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PhotoPdfVerificationError)
    async def _handle_photo_pdf_verify(_request: Request, exc: PhotoPdfVerificationError) -> JSONResponse:
        return _error_json(500, "PHOTO_PDF_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(ZipVerificationError)
    async def _handle_zip_verify(_request: Request, exc: ZipVerificationError) -> JSONResponse:
        return _error_json(500, "ZIP_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(DiffBlockedError)
    async def _handle_diff_blocked(_request: Request, exc: DiffBlockedError) -> JSONResponse:
        details: dict[str, Any] = {}
        if exc.baseline_report is not None:
            details["baseline_report"] = exc.baseline_report.model_dump(mode="json")
        if exc.target_report is not None:
            details["target_report"] = exc.target_report.model_dump(mode="json")
        return _error_json(
            422,
            "DIFF_BLOCKED",
            _sanitize_error_message(str(exc), store.root),
            details=details or None,
        )

    @app.exception_handler(ChangeHistoryError)
    async def _handle_change_history_error(_request: Request, exc: ChangeHistoryError) -> JSONResponse:
        return _error_json(
            422, "CHANGE_HISTORY_ERROR", _sanitize_error_message(str(exc), store.root)
        )

    @app.exception_handler(DiffSvgVerificationError)
    async def _handle_diff_svg_verify(_request: Request, exc: DiffSvgVerificationError) -> JSONResponse:
        return _error_json(
            500, "DIFF_SVG_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root)
        )

    @app.exception_handler(DiffDxfVerificationError)
    async def _handle_diff_dxf_verify(_request: Request, exc: DiffDxfVerificationError) -> JSONResponse:
        return _error_json(
            500, "DIFF_DXF_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root)
        )

    @app.exception_handler(DiffPdfVerificationError)
    async def _handle_diff_pdf_verify(_request: Request, exc: DiffPdfVerificationError) -> JSONResponse:
        return _error_json(
            500, "DIFF_PDF_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root)
        )

    @app.exception_handler(DiffXlsxVerificationError)
    async def _handle_diff_xlsx_verify(_request: Request, exc: DiffXlsxVerificationError) -> JSONResponse:
        return _error_json(
            500, "DIFF_XLSX_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root)
        )

    @app.exception_handler(TakeoffError)
    async def _handle_takeoff_error(_request: Request, exc: TakeoffError) -> JSONResponse:
        return _error_json(422, "TAKEOFF_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(TakeoffExportVerificationError)
    async def _handle_takeoff_verify(_request: Request, exc: TakeoffExportVerificationError) -> JSONResponse:
        return _error_json(
            500,
            "TAKEOFF_EXPORT_VERIFICATION_FAILED",
            _sanitize_error_message(str(exc), store.root),
            details=(
                [_sanitize_error_message(r, store.root) for r in exc.failure_reasons]
                if exc.failure_reasons
                else None
            ),
        )

    @app.exception_handler(PilotError)
    async def _handle_pilot_error(_request: Request, exc: PilotError) -> JSONResponse:
        return _error_json(422, "PILOT_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PilotExportVerificationError)
    async def _handle_pilot_verify(_request: Request, exc: PilotExportVerificationError) -> JSONResponse:
        return _error_json(
            500,
            "PILOT_EXPORT_VERIFICATION_FAILED",
            _sanitize_error_message(str(exc), store.root),
            details=(
                [_sanitize_error_message(r, store.root) for r in exc.result.failure_reasons]
                if exc.result.failure_reasons
                else None
            ),
        )

    @app.exception_handler(MobileCaptureError)
    async def _handle_capture_error(_request: Request, exc: MobileCaptureError) -> JSONResponse:
        return _error_json(422, "CAPTURE_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(DiffDocxVerificationError)
    async def _handle_diff_docx_verify(_request: Request, exc: DiffDocxVerificationError) -> JSONResponse:
        return _error_json(
            500, "DIFF_DOCX_VERIFICATION_FAILED", _sanitize_error_message(str(exc), store.root)
        )

    @app.exception_handler(PropertyNotFoundError)
    async def _handle_prop_not_found(_request: Request, exc: PropertyNotFoundError) -> JSONResponse:
        return _error_json(404, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PropertyConflictError)
    async def _handle_prop_conflict(_request: Request, exc: PropertyConflictError) -> JSONResponse:
        return _error_json(409, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PropertySecurityError)
    async def _handle_prop_security(_request: Request, exc: PropertySecurityError) -> JSONResponse:
        return _error_json(403, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PropertyCatalogError)
    async def _handle_prop_error(_request: Request, exc: PropertyCatalogError) -> JSONResponse:
        return _error_json(422, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(GeoportalNetworkDisabledError)
    async def _handle_geo_disabled(_request: Request, exc: GeoportalNetworkDisabledError) -> JSONResponse:
        return _error_json(403, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(GeoportalSecurityError)
    async def _handle_geo_security(_request: Request, exc: GeoportalSecurityError) -> JSONResponse:
        return _error_json(403, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(GeoportalResponseError)
    async def _handle_geo_response(_request: Request, exc: GeoportalResponseError) -> JSONResponse:
        return _error_json(502, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(GeoportalError)
    async def _handle_geo_error(_request: Request, exc: GeoportalError) -> JSONResponse:
        return _error_json(422, exc.code, _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(sqlite3.Error)
    async def _handle_sqlite_error(_request: Request, _exc: sqlite3.Error) -> JSONResponse:
        return _error_json(
            500,
            "CATALOG_DB_ERROR",
            "Błąd lokalnej bazy katalogu SQLite. Sprawdź integralność pliku catalog/scan2plan.sqlite3.",
        )

    @app.exception_handler(ValueError)
    async def _handle_value_error(_request: Request, exc: ValueError) -> JSONResponse:
        return _error_json(
            422,
            "VALIDATION_ERROR",
            _sanitize_error_message(str(exc), store.root),
        )

    @app.exception_handler(GeometryError)
    async def _handle_geometry_error(_request: Request, exc: GeometryError) -> JSONResponse:
        return _error_json(422, "GEOMETRY_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(PdfFontError)
    async def _handle_pdf_font(_request: Request, exc: PdfFontError) -> JSONResponse:
        return _error_json(500, "PDF_FONT_ERROR", _sanitize_error_message(str(exc), store.root))

    @app.exception_handler(RequestValidationError)
    async def _handle_req_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_json(
            422,
            "VALIDATION_ERROR",
            "Nieprawidłowa struktura lub wartości danych żądania.",
            details=exc.errors(),
        )

    @app.exception_handler(ValidationError)
    async def _handle_pydantic_validation(_request: Request, exc: ValidationError) -> JSONResponse:
        return _error_json(
            422,
            "VALIDATION_ERROR",
            "Nieprawidłowe dane modelu lub operacji.",
            details=exc.errors(),
        )

    # -----------------------------------------------------------------------
    # API Routes
    # -----------------------------------------------------------------------

    @app.get("/api/health", response_model=HealthResponse)
    def get_health() -> HealthResponse:
        with lock:
            return HealthResponse(
                workspace_name=store.root.name,
                version=__version__,
                session_count=len(sessions),
            )

    @app.get("/api/projects", response_model=ProjectListResponse)
    def list_projects() -> ProjectListResponse:
        return ProjectListResponse(projects=tuple(store.list_projects()))

    @app.post("/api/projects", response_model=CreateProjectResponse, status_code=201)
    def create_project(req: CreateProjectRequest) -> CreateProjectResponse:
        report = validate_apartment(req.apartment)
        if not report.is_valid:
            raise ModelValidationBlockedError(
                report,
                "Model mieszkania zawiera błędy walidacji i nie może zostać zapisany.",
            )
        with lock:
            if req.open_session:
                _ensure_session_capacity()
            target, sha = store.write_apartment_atomic(
                req.relative_path,
                req.apartment,
                create_only=True,
                allow_overwrite=req.overwrite,
            )
            rel = store.to_relative_posix(target)
            proj_summary = store._inspect_project_file(target)
            if proj_summary is None:
                raise WorkspaceError(
                    "IO_ERROR",
                    "Nie udało się odczytać metadanych utworzonego pliku projektu.",
                )
            sess_resp: SessionResponse | None = None
            if req.open_session:
                rec = _register_session(rel, target, req.apartment, sha)
                sess_resp = _build_session_response(store, rec)
            return CreateProjectResponse(project=proj_summary, session=sess_resp)

    @app.post("/api/sessions", response_model=SessionResponse, status_code=201)
    def open_session(req: OpenSessionRequest) -> SessionResponse:
        with lock:
            resolved, apt, sha = store.read_apartment(req.relative_path)
            rel = store.to_relative_posix(resolved)
            rec = _register_session(rel, resolved, apt, sha)
            return _build_session_response(store, rec)

    @app.get("/api/sessions/{session_id}", response_model=SessionResponse)
    def get_session(session_id: str) -> SessionResponse:
        with lock:
            rec = _get_session_or_404(session_id)
            return _build_session_response(store, rec)

    @app.delete("/api/sessions/{session_id}", status_code=204)
    def close_session(session_id: str) -> Response:
        with lock:
            _get_session_or_404(session_id)
            del sessions[session_id]
        return Response(status_code=204)

    @app.get("/api/sessions/{session_id}/scene", response_model=SceneDTO)
    def get_scene(session_id: str) -> SceneDTO:
        with lock:
            rec = _get_session_or_404(session_id)
            return rec.edit_session.get_scene(allow_invalid=True)

    @app.get("/api/sessions/{session_id}/metrics", response_model=ApartmentMetrics)
    def get_metrics(session_id: str) -> ApartmentMetrics:
        with lock:
            rec = _get_session_or_404(session_id)
            apt = rec.edit_session.apartment
            report = validate_apartment(apt)
            if not report.is_valid:
                raise ModelValidationBlockedError(
                    report,
                    "Nie można obliczyć metryk: model mieszkania zawiera błędy walidacji.",
                )
            return calculate_apartment_metrics(apt)

    @app.get("/api/sessions/{session_id}/validation", response_model=ValidationReport)
    def get_validation(session_id: str) -> ValidationReport:
        with lock:
            rec = _get_session_or_404(session_id)
            return validate_apartment(rec.edit_session.apartment)

    @app.post("/api/sessions/{session_id}/preview", response_model=EditImpactPreview)
    def preview_edit(session_id: str, payload: dict[str, Any]) -> EditImpactPreview:
        op = parse_edit_operation(payload)
        with lock:
            rec = _get_session_or_404(session_id)
            return rec.edit_session.preview(op, include_proposed_scene=True)

    @app.post("/api/sessions/{session_id}/apply", response_model=ApplyResponse)
    def apply_edit(session_id: str, req: ApplyRequest) -> ApplyResponse:
        if req.operation is None and req.preview_id is None:
            raise EditBlockedError("Wymagane jest podanie 'operation' lub 'preview_id'.")
        if req.preview_id is None and req.operation is not None and req.operation.expected_revision is None:
            raise EditBlockedError(
                "Zatwierdzenie operacji (apply) wymaga podania 'preview_id' lub jawnego 'expected_revision'."
            )
        with lock:
            rec = _get_session_or_404(session_id)
            if req.operation is not None:
                result = rec.edit_session.apply(req.operation, preview_id=req.preview_id)
            else:
                if req.preview_id is None:
                    raise EditBlockedError("Wymagane jest podanie 'operation' lub 'preview_id'.")
                result = rec.edit_session.apply_preview(req.preview_id)
            return ApplyResponse(
                result=result,
                summary=rec.edit_session.summary(),
                history=rec.edit_session.history,
                redo_history=rec.edit_session.redo_history,
                external_change_detected=store.check_external_change(
                    rec.resolved_path, rec.disk_sha256
                ),
            )

    @app.post("/api/sessions/{session_id}/undo", response_model=HistoryTransitionResponse)
    def undo_edit(session_id: str) -> HistoryTransitionResponse:
        with lock:
            rec = _get_session_or_404(session_id)
            if not rec.edit_session.can_undo:
                raise WorkspaceConflictError(
                    "NOTHING_TO_UNDO", "Brak operacji w historii do cofnięcia (Undo)."
                )
            transition = rec.edit_session.undo()
            return HistoryTransitionResponse(
                transition=transition,
                summary=rec.edit_session.summary(),
                history=rec.edit_session.history,
                redo_history=rec.edit_session.redo_history,
                external_change_detected=store.check_external_change(
                    rec.resolved_path, rec.disk_sha256
                ),
            )

    @app.post("/api/sessions/{session_id}/redo", response_model=HistoryTransitionResponse)
    def redo_edit(session_id: str) -> HistoryTransitionResponse:
        with lock:
            rec = _get_session_or_404(session_id)
            if not rec.edit_session.can_redo:
                raise WorkspaceConflictError(
                    "NOTHING_TO_REDO", "Brak cofniętych operacji do ponowienia (Redo)."
                )
            transition = rec.edit_session.redo()
            return HistoryTransitionResponse(
                transition=transition,
                summary=rec.edit_session.summary(),
                history=rec.edit_session.history,
                redo_history=rec.edit_session.redo_history,
                external_change_detected=store.check_external_change(
                    rec.resolved_path, rec.disk_sha256
                ),
            )

    @app.post("/api/sessions/{session_id}/save", response_model=SaveResponse)
    def save_session(session_id: str, req: SaveRequest = SaveRequest()) -> SaveResponse:
        with lock:
            rec = _get_session_or_404(session_id)
            apt = rec.edit_session.apartment
            report = validate_apartment(apt)
            if not report.is_valid:
                raise ModelValidationBlockedError(
                    report,
                    "Zapis został zablokowany: model mieszkania zawiera błędy walidacji.",
                )
            # Pre-build & validate history sidecar (symlink, schema, project_id, size) BEFORE mutating project file.
            unsaved_entries = [
                e for e in rec.edit_session.history if e.entry_id not in rec.saved_history_entry_ids
            ]
            op_types = tuple(e.operation_type for e in unsaved_entries)
            affected: list[str] = []
            for e in unsaved_entries:
                for eid in e.affected_element_ids:
                    if eid not in affected:
                        affected.append(eid)
            cur_rev = rec.edit_session.current_revision
            if unsaved_entries:
                summary_pl = f"Zapisano zmiany (r{cur_rev}, operacji: {len(unsaved_entries)})."
            elif cur_rev != rec.saved_revision:
                summary_pl = f"Zapisano stan po cofnięciu/ponowieniu operacji (r{cur_rev})."
            else:
                summary_pl = f"Zapisano plik projektu (r{cur_rev})."
            prepared_log = store.prepare_change_event(
                apt,
                rec.relative_path,
                event_kind="saved",
                revision=cur_rev,
                summary_pl=summary_pl,
                operation_types=op_types,
                affected_element_ids=tuple(affected),
            )
            backup_bytes: bytes | None = None
            if rec.resolved_path.is_file() and rec.resolved_path.stat().st_size <= MAX_PROJECT_JSON_BYTES:
                backup_bytes = rec.resolved_path.read_bytes()
            saved_path, new_sha = store.write_apartment_atomic(
                rec.relative_path,
                apt,
                expected_sha256=rec.disk_sha256,
                force_external_conflict=req.force_overwrite,
            )
            try:
                store.write_change_log(prepared_log)
            except BaseException:
                if backup_bytes is not None:
                    try:
                        _write_atomic(saved_path, backup_bytes, "Przywracanie pliku po błędzie zapisu historii.")
                    except WorkspaceError:
                        pass
                raise
            rec.resolved_path = saved_path
            rec.disk_sha256 = new_sha
            rec.saved_revision = cur_rev
            rec.saved_history_entry_ids = {e.entry_id for e in rec.edit_session.history}
            rec.edit_session.mark_saved()
            return SaveResponse(
                session_id=rec.session_id,
                relative_path=rec.relative_path,
                sha256=new_sha,
                revision=cur_rev,
                is_dirty=rec.edit_session.is_dirty,
                external_change_detected=False,
            )

    @app.post("/api/sessions/{session_id}/save-as", response_model=SaveResponse)
    def save_session_as(session_id: str, req: SaveAsRequest) -> SaveResponse:
        with lock:
            rec = _get_session_or_404(session_id)
            apt = rec.edit_session.apartment
            report = validate_apartment(apt)
            if not report.is_valid:
                raise ModelValidationBlockedError(
                    report,
                    "Zapis jako nowy plik został zablokowany: model mieszkania zawiera błędy walidacji.",
                )
            old_rel = rec.relative_path
            cur_rev = rec.edit_session.current_revision
            unsaved_entries = [
                e for e in rec.edit_session.history if e.entry_id not in rec.saved_history_entry_ids
            ]
            affected: list[str] = []
            for e in unsaved_entries:
                for eid in e.affected_element_ids:
                    if eid not in affected:
                        affected.append(eid)
            # Pre-validate destination path & history sidecar BEFORE writing project file!
            dest_resolved = store.resolve_workspace_path(
                req.relative_path, require_json=True, must_exist=False, forbid_final_symlink=True
            )
            dest_rel = store.to_relative_posix(dest_resolved)
            prepared_log = store.prepare_change_event(
                apt,
                dest_rel,
                event_kind="saved_as",
                revision=cur_rev,
                summary_pl=f"Zapisano jako nowy plik z '{old_rel}' (r{cur_rev}).",
                operation_types=tuple(e.operation_type for e in unsaved_entries),
                affected_element_ids=tuple(affected),
            )
            target_existed = dest_resolved.exists()
            backup_bytes: bytes | None = None
            if (
                target_existed
                and req.overwrite
                and dest_resolved.is_file()
                and dest_resolved.stat().st_size <= MAX_PROJECT_JSON_BYTES
            ):
                backup_bytes = dest_resolved.read_bytes()
            saved_path, new_sha = store.write_apartment_atomic(
                dest_rel,
                apt,
                create_only=True,
                allow_overwrite=req.overwrite,
            )
            try:
                store.write_change_log(prepared_log)
            except BaseException:
                if not target_existed:
                    saved_path.unlink(missing_ok=True)
                elif backup_bytes is not None:
                    try:
                        _write_atomic(saved_path, backup_bytes, "Przywracanie pliku po błędzie zapisu historii.")
                    except WorkspaceError:
                        pass
                raise
            rec.relative_path = store.to_relative_posix(saved_path)
            rec.resolved_path = saved_path
            rec.disk_sha256 = new_sha
            rec.saved_revision = cur_rev
            rec.saved_history_entry_ids = {e.entry_id for e in rec.edit_session.history}
            rec.edit_session.mark_saved()
            return SaveResponse(
                session_id=rec.session_id,
                relative_path=rec.relative_path,
                sha256=new_sha,
                revision=cur_rev,
                is_dirty=rec.edit_session.is_dirty,
                external_change_detected=False,
            )

    @app.post("/api/sessions/{session_id}/export")
    def export_post(session_id: str, req: ExportRequest) -> Response:
        with lock:
            rec = _get_session_or_404(session_id)
            data, media_type, filename = _export_bytes_for_session(
                store,
                rec,
                fmt=req.format,
                scale=req.scale,
                paper=req.paper,
                include_underlay=req.include_underlay,
            )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/sessions/{session_id}/export/{fmt}")
    def export_get(
        session_id: str,
        fmt: Literal["dxf", "pdf", "svg", "json"],
        scale: int | None = Query(default=None),
        paper: Literal["A4", "A3"] = Query(default="A4"),
        include_underlay: bool = Query(default=False),
    ) -> Response:
        if scale is not None and scale not in (20, 50, 100):
            raise WorkspaceError(
                "INVALID_PDF_SCALE",
                f"Nieobsługiwana skala PDF: 1:{scale}. Dozwolone: 20, 50, 100 lub brak (tryb poglądowy).",
            )
        scale_lit: Literal[20, 50, 100] | None = scale  # type: ignore[assignment]
        with lock:
            rec = _get_session_or_404(session_id)
            data, media_type, filename = _export_bytes_for_session(
                store,
                rec,
                fmt=fmt,
                scale=scale_lit,
                paper=paper,
                include_underlay=include_underlay,
            )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/underlays", response_model=UnderlayListResponse)
    def list_underlays() -> UnderlayListResponse:
        return UnderlayListResponse(underlays=tuple(store.list_underlay_files()))

    @app.post("/api/underlays/import", response_model=ImportUnderlayResponse)
    def import_underlay_endpoint(req: ImportUnderlayRequest) -> ImportUnderlayResponse:
        with underlay_lock:
            upload_created = False
            if req.relative_path is not None:
                src_path = store.resolve_workspace_path(
                    req.relative_path,
                    require_json=False,
                    must_exist=True,
                )
                ext = src_path.suffix.lower()
                if ext == ".dwg":
                    raise UnderlayImportError(
                        "Format DWG nie jest obsługiwany. Wyeksportuj plik do formatu DXF (R2010+) lub PDF."
                    )
                if ext not in (".pdf", ".png", ".jpg", ".jpeg", ".dxf"):
                    raise UnderlayImportError(
                        f"Nieobsługiwany format podkładu '{ext or '(brak)'}'. Dozwolone: PDF, PNG, JPG, DXF."
                    )
            else:
                assert req.filename is not None and req.data_base64 is not None
                decoded = _decode_base64_upload(req.data_base64)
                src_path, upload_created = store.save_underlay_upload_tracked(req.filename, decoded)
                ext = src_path.suffix.lower()

            render_png_path: Path | None = None
            render_created = False
            try:
                if ext == ".pdf":
                    sha_prefix = compute_file_sha256(src_path)[:8]
                    safe_stem = _SAFE_FILENAME_RE.sub("_", src_path.stem).strip("._")[:80] or "underlay"
                    dpi_tag = f"{req.pdf_dpi:.6g}".replace(".", "p")
                    render_rel = f"underlays/{safe_stem}_{sha_prefix}_p{req.pdf_page}_{dpi_tag}.png"
                    render_png_path = store.resolve_workspace_path(
                        render_rel, require_json=False, forbid_final_symlink=True
                    )
                    try:
                        render_created = not render_png_path.exists()
                        render_png_path.parent.mkdir(parents=True, exist_ok=True)
                    except FileExistsError as exc:
                        raise WorkspaceSecurityError(
                            "INVALID_FILE_TYPE",
                            "Katalog 'underlays' w katalogu roboczym jest zwykłym plikiem.",
                        ) from exc
                    except OSError as exc:
                        raise WorkspaceError(
                            "IO_ERROR",
                            "Nie udało się utworzyć katalogu na wyrenderowane podkłady.",
                        ) from exc

                underlay = import_underlay(
                    src_path,
                    underlay_id=req.underlay_id,
                    pdf_page=req.pdf_page,
                    pdf_dpi=req.pdf_dpi,
                    render_png_path=render_png_path,
                    declared_scale=req.declared_scale,
                    dxf_units=req.dxf_units,
                    dxf_layer=req.dxf_layer,
                )

                # Normalize paths to workspace-relative POSIX so saved JSON is portable & leaks zero host paths.
                rel_source = store.to_relative_posix(src_path)
                rel_render = (
                    store.to_relative_posix(Path(underlay.render_image_path))
                    if underlay.render_image_path is not None
                    else None
                )
                normalized_underlay = underlay.model_copy(
                    update={"source_path": rel_source, "render_image_path": rel_render}
                )

                preview_image_path: str | None = None
                dxf_segments: tuple[DxfSegmentPreviewDTO, ...] = ()
                dxf_segment_count = 0
                dxf_segments_truncated = False

                if normalized_underlay.source_format == UnderlayFormat.DXF:
                    extracted = extract_dxf_segments(src_path, layer_filter=req.dxf_layer)
                    dxf_segment_count = len(extracted)
                    if dxf_segment_count > MAX_DXF_PREVIEW_SEGMENTS:
                        dxf_segments_truncated = True
                        extracted = extracted[:MAX_DXF_PREVIEW_SEGMENTS]
                    dxf_segments = tuple(
                        DxfSegmentPreviewDTO(
                            layer=seg.layer,
                            start=seg.start,
                            end=seg.end,
                            entity_type=seg.entity_type,
                        )
                        for seg in extracted
                    )
                else:
                    preview_image_path = rel_render or rel_source
            except BaseException:
                # Roll back only files created by THIS request (never pre-existing / deduplicated ones).
                if render_created and render_png_path is not None:
                    try:
                        render_png_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if req.relative_path is None and upload_created:
                    try:
                        src_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise

        return ImportUnderlayResponse(
            underlay=normalized_underlay,
            preview_image_path=preview_image_path,
            dxf_segments=dxf_segments,
            dxf_segment_count=dxf_segment_count,
            dxf_segments_truncated=dxf_segments_truncated,
        )

    @app.get("/api/underlays/preview")
    def get_underlay_preview(path: str = Query(..., min_length=1)) -> Response:
        asset_path = store.resolve_workspace_path(path, require_json=False, must_exist=True)
        if asset_path.suffix.lower() not in _ALLOWED_PREVIEW_RASTER_EXTENSIONS:
            raise WorkspaceError(
                "UNDERLAY_NOT_RASTER",
                "Podgląd rastrowy jest dostępny wyłącznie dla obrazów PNG/JPG lub zrasteryzowanych stron PDF.",
            )
        png_bytes = _render_safe_png_bytes(asset_path)
        return Response(content=png_bytes, media_type="image/png")

    @app.post("/api/underlays/calibrate", response_model=CalibrateUnderlayResponse)
    def calibrate_underlay_endpoint(payload: dict[str, Any]) -> CalibrateUnderlayResponse:
        req: DraftCalibrateRequest = _parse_strict_model(DraftCalibrateRequest, payload, "calibrate")
        draft_anchor = store.root / "__draft__.json"
        store.resolve_underlay_asset(req.underlay.source_path, project_file=draft_anchor)
        if req.underlay.render_image_path is not None:
            store.resolve_underlay_asset(req.underlay.render_image_path, project_file=draft_anchor)
        updated = calibrate_underlay_draft(req)
        return CalibrateUnderlayResponse(underlay=updated)

    @app.post("/api/draft/preview/rectangle", response_model=DraftApartmentPreviewResponse)
    def preview_draft_rectangle(req: DraftRectRoomRequest) -> DraftApartmentPreviewResponse:
        return preview_rectangle_draft(req)

    @app.post("/api/draft/preview/irregular", response_model=DraftApartmentPreviewResponse)
    def preview_draft_irregular(req: DraftIrregularRoomRequest) -> DraftApartmentPreviewResponse:
        return preview_irregular_draft(req)

    @app.post("/api/draft/preview/triangulate", response_model=DraftApartmentPreviewResponse)
    def preview_draft_triangulate(payload: dict[str, Any]) -> DraftApartmentPreviewResponse:
        req: RoomMeasurementInput = _parse_strict_model(RoomMeasurementInput, payload, "triangulate")
        return preview_triangulate_draft(req)

    @app.post("/api/draft/preview/vectorize", response_model=DraftApartmentPreviewResponse)
    def preview_draft_vectorize(payload: dict[str, Any]) -> DraftApartmentPreviewResponse:
        spec: VectorizationInput = _parse_strict_model(VectorizationInput, payload, "vectorize")
        if spec.underlay_path is not None:
            raise VectorizationError(
                "Interaktywny kreator wymaga przekazania obiektu 'underlay' zamiast 'underlay_path'."
            )
        if spec.underlay is not None:
            draft_anchor = store.root / "__draft__.json"
            store.resolve_underlay_asset(spec.underlay.source_path, project_file=draft_anchor)
            if spec.underlay.render_image_path is not None:
                store.resolve_underlay_asset(spec.underlay.render_image_path, project_file=draft_anchor)
        return preview_vectorize_draft(spec)

    @app.get("/api/sessions/{session_id}/underlay/image")
    def get_underlay_image(session_id: str) -> Response:
        with lock:
            rec = _get_session_or_404(session_id)
            und = rec.edit_session.apartment.underlay
            if und is None:
                raise WorkspaceNotFoundError("Model nie zawiera podkładu archiwalnego.")
            if und.source_format == UnderlayFormat.DXF:
                raise WorkspaceError(
                    "UNDERLAY_NOT_RASTER",
                    "Podkład w formacie DXF jest wektorowy – brak obrazu rastrowego.",
                )
            if und.source_format == UnderlayFormat.PDF and und.render_image_path is None:
                raise WorkspaceError(
                    "UNDERLAY_NOT_RASTER",
                    "Podkład PDF nie posiada zrasteryzowanego obrazu PNG (zaimportuj z --render-png).",
                )
            raw_asset = und.render_image_path or und.source_path
            asset_path = store.resolve_underlay_asset(
                raw_asset,
                project_file=rec.resolved_path,
                fallback_base_dir=rec.initial_underlay_base_dir,
            )

        png_bytes = _render_safe_png_bytes(asset_path)
        return Response(content=png_bytes, media_type="image/png")

    # -----------------------------------------------------------------------
    # Recordings, Transcripts & AI Proposals (v0.5 – TASK 005C)
    # -----------------------------------------------------------------------

    def _make_transcriber(model: str | None) -> Transcriber:
        clean_model = model.strip() or None if model is not None else None
        if transcriber_factory is not None:
            return transcriber_factory(clean_model)
        return GeminiTranscriber(clean_model or DEFAULT_TRANSCRIPTION_MODEL)

    def _make_extractor(provider: str, model: str | None, ollama_url: str | None) -> ProposalExtractor:
        clean_model = model.strip() or None if model is not None else None
        if extractor_factory is not None:
            return extractor_factory(provider, clean_model, ollama_url)
        if provider == "gemini":
            return GeminiProposalExtractor(clean_model or DEFAULT_PROPOSAL_MODEL)
        if clean_model is None:
            raise ValueError("Dla lokalnego dostawcy Ollama podaj nazwę modelu w polu 'model'.")
        return OllamaProposalExtractor(clean_model, base_url=ollama_url or DEFAULT_OLLAMA_URL)

    def _resolve_transcript_input(
        transcript_id: str | None,
        text: str | None,
        *,
        fallback_id: str | None = None,
    ) -> FieldNoteTranscript:
        if transcript_id is not None and transcript_id.strip():
            tpath = store.transcript_path(transcript_id.strip())
            if not tpath.exists():
                raise WorkspaceNotFoundError(
                    f"Nie znaleziono transkrypcji '{transcript_id.strip()}' w katalogu roboczym."
                )
            return store.read_transcript(store.to_relative_posix(tpath))
        assert text is not None
        return FieldNoteTranscript(
            transcript_id=fallback_id or f"note_typed_{uuid.uuid4().hex[:12]}",
            text=text,
            origin="typed_text",
        )

    @app.get("/api/recordings", response_model=RecordingListResponse)
    def list_recordings() -> RecordingListResponse:
        return RecordingListResponse(recordings=tuple(store.list_recording_files()))

    @app.post("/api/recordings/import", response_model=ImportRecordingResponse)
    def import_recording_endpoint(req: ImportRecordingRequest) -> ImportRecordingResponse:
        decoded: bytes | None = None
        if req.relative_path is None or not req.relative_path.strip():
            assert req.filename is not None and req.data_base64 is not None
            decoded = _decode_base64_upload(
                req.data_base64,
                max_bytes=MAX_RECORDING_UPLOAD_BYTES,
                label="nagrania",
                code_prefix="RECORDING",
            )

        with recording_lock:
            upload_created = False
            src_path: Path | None = None
            if req.relative_path is not None and req.relative_path.strip():
                rel_path = store.to_relative_posix(
                    store.resolve_workspace_path(req.relative_path, require_json=False, must_exist=True)
                )
            else:
                assert req.filename is not None and decoded is not None
                src_path, upload_created = store.save_recording_upload_tracked(req.filename, decoded)
                rel_path = store.to_relative_posix(src_path)

            try:
                if not ffmpeg_semaphore.acquire(blocking=False):
                    raise WorkspaceConflictError(
                        "FFMPEG_BUSY",
                        "Zbyt wiele równoległych dekodowań audio. Spróbuj ponownie za chwilę.",
                    )
                try:
                    recording = prepare_recording(store, rel_path)
                finally:
                    ffmpeg_semaphore.release()
                tid = transcript_id_for(recording)
                existing = store.transcript_path(tid).exists()
            except BaseException:
                if upload_created and src_path is not None:
                    try:
                        src_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise

        return ImportRecordingResponse(
            relative_path=rel_path,
            transcript_id=tid,
            duration_s=round(recording.duration_s, 2),
            origin=recording.origin,
            warnings=recording.warnings,
            has_existing_transcript=existing,
        )

    @app.get("/api/transcripts", response_model=TranscriptListResponse)
    def list_transcripts_endpoint() -> TranscriptListResponse:
        return TranscriptListResponse(transcripts=tuple(store.list_transcripts()))

    @app.get("/api/transcripts/{transcript_id}", response_model=FieldNoteTranscript)
    def get_transcript_endpoint(transcript_id: str) -> FieldNoteTranscript:
        tpath = store.transcript_path(transcript_id)
        if not tpath.exists():
            raise WorkspaceNotFoundError(
                f"Nie znaleziono transkrypcji '{transcript_id}' w katalogu roboczym."
            )
        return store.read_transcript(store.to_relative_posix(tpath))

    @app.put("/api/transcripts/{transcript_id}", response_model=FieldNoteTranscript)
    def update_transcript_endpoint(
        transcript_id: str, req: UpdateTranscriptRequest
    ) -> FieldNoteTranscript:
        _, updated = store.update_transcript_text(transcript_id, req.text)
        return updated

    @app.post("/api/transcripts/transcribe", response_model=TranscribeResponse)
    def transcribe_endpoint(req: TranscribeRequest) -> TranscribeResponse:
        # Validate provider/API key BEFORE touching or decoding the recording (same order as CLI 005B).
        transcriber = _make_transcriber(req.model)
        if not ffmpeg_semaphore.acquire(blocking=False):
            raise WorkspaceConflictError(
                "FFMPEG_BUSY",
                "Zbyt wiele równoległych dekodowań audio. Spróbuj ponownie za chwilę.",
            )
        try:
            recording = prepare_recording(store, req.relative_path)
        finally:
            ffmpeg_semaphore.release()
        tid = transcript_id_for(recording)
        tpath = store.transcript_path(tid)
        rel_tpath = store.to_relative_posix(tpath)
        with transcript_flight_lock:
            if tid in in_flight_transcripts:
                raise TranscriptWriteInProgressError(
                    "Transkrypcja tego nagrania jest już w trakcie wykonywania. Poczekaj na jej zakończenie."
                )
            if tpath.exists():
                cached_hit = True
            else:
                cached_hit = False
                in_flight_transcripts.add(tid)
        if cached_hit:
            existing = store.read_transcript(rel_tpath)
            return TranscribeResponse(
                transcript=existing,
                relative_path=rel_tpath,
                cached=True,
                duration_s=round(recording.duration_s, 2),
                warnings=recording.warnings,
            )
        try:
            transcript = transcriber.transcribe(recording)
            saved = store.write_transcript(transcript)
        finally:
            with transcript_flight_lock:
                in_flight_transcripts.discard(tid)
        return TranscribeResponse(
            transcript=transcript,
            relative_path=store.to_relative_posix(saved),
            cached=False,
            duration_s=round(recording.duration_s, 2),
            warnings=recording.warnings,
        )

    @app.post("/api/sessions/{session_id}/ai/propose", response_model=AiProposeResponse)
    def ai_propose_endpoint(session_id: str, req: AiProposeRequest) -> AiProposeResponse:
        with lock:
            rec = _get_session_or_404(session_id)
            apartment_snapshot = rec.edit_session.apartment
            base_revision = rec.edit_session.current_revision
            report = validate_apartment(apartment_snapshot)
            if not report.is_valid:
                raise ModelValidationBlockedError(
                    report,
                    "Model zawiera błędy walidacji – popraw je przed wysłaniem notatki do AI.",
                )
            context = build_context_summary(apartment_snapshot, selected_element_id=req.selected_element_id)

        transcript = _resolve_transcript_input(req.transcript_id, req.text)
        extractor = _make_extractor(req.provider, req.model, req.ollama_url)
        batch = extractor.extract(transcript, context)

        with lock:
            rec = _get_session_or_404(session_id)
            if rec.edit_session.current_revision != base_revision:
                raise StaleRevisionError(
                    f"Model zmienił się w trakcie analizy notatki (oczekiwano rewizji {base_revision}, "
                    f"bieżąca to {rec.edit_session.current_revision}). Ponów generowanie propozycji."
                )
            evaluated = evaluate_proposal_batch(
                rec.edit_session.apartment,
                batch,
                transcript,
                base_revision=base_revision,
                include_proposed_scene=req.include_proposed_scene,
                underlay_base_dir=rec.resolved_path.parent,
                allowed_root=store.root,
            )
            bound_assessments: list[ProposalAssessment] = []
            for assessment in evaluated.assessments:
                op = assessment.proposal.proposed_operation
                if assessment.proposal.status is ProposalStatus.READY_FOR_PREVIEW and op is not None:
                    # Register the already-computed preview_id directly without recomputing geometry/scene.
                    bound_preview = (
                        rec.edit_session.register_preview(op, assessment.preview)
                        if assessment.preview is not None
                        else rec.edit_session.preview(
                            op, include_proposed_scene=req.include_proposed_scene
                        )
                    )
                    bound_assessments.append(
                        ProposalAssessment(
                            proposal=assessment.proposal,
                            preview=bound_preview,
                            can_apply=bound_preview.can_apply,
                        )
                    )
                else:
                    bound_assessments.append(assessment)
            bound_batch = evaluated.model_copy(update={"assessments": tuple(bound_assessments)})
            return AiProposeResponse(
                session_id=session_id,
                base_revision=base_revision,
                batch=bound_batch,
                session_summary=rec.edit_session.summary(),
            )

    @app.post("/api/sessions/{session_id}/ai/preview", response_model=ProposalAssessment)
    def ai_preview_endpoint(session_id: str, req: AiPreviewProposalRequest) -> ProposalAssessment:
        fallback_id = (
            req.proposal.source_transcript_id
            if req.proposal.source_transcript_id.startswith("note_typed_")
            else None
        )
        transcript = _resolve_transcript_input(
            req.transcript_id,
            req.text,
            fallback_id=fallback_id,
        )
        with lock:
            rec = _get_session_or_404(session_id)
            assessment = preview_ai_proposal(
                rec.edit_session.apartment,
                req.proposal,
                transcript,
                current_revision=rec.edit_session.current_revision,
                include_proposed_scene=req.include_proposed_scene,
                underlay_base_dir=rec.resolved_path.parent,
                allowed_root=store.root,
            )
            op = assessment.proposal.proposed_operation
            if assessment.proposal.status is ProposalStatus.READY_FOR_PREVIEW and op is not None:
                bound_preview = (
                    rec.edit_session.register_preview(op, assessment.preview)
                    if assessment.preview is not None
                    else rec.edit_session.preview(
                        op, include_proposed_scene=req.include_proposed_scene
                    )
                )
                return ProposalAssessment(
                    proposal=assessment.proposal,
                    preview=bound_preview,
                    can_apply=bound_preview.can_apply,
                )
            return assessment

    # Documentation dossier, sanitized photo attachments & DOCX/XLSX/photo-PDF/ZIP exports (v0.6 – TASK 006C)
    app.include_router(
        create_docs_router(
            store=store,
            lock=lock,
            get_session_or_404=_get_session_or_404,
            decode_base64_upload=_decode_base64_upload,
            sanitize_download_stem=_sanitize_download_stem,
        )
    )

    # Differential inventory, state cloning, persistent history & snapshots (v0.7 – TASK 007C)
    app.include_router(
        create_diff_router(
            store=store,
            lock=lock,
            get_session_or_404=_get_session_or_404,
            ensure_session_capacity=_ensure_session_capacity,
            register_session=_register_session,
            build_session_response=_build_session_response,
            sanitize_download_stem=_sanitize_download_stem,
            model_blocked_error_cls=ModelValidationBlockedError,
        )
    )

    # Property catalog, document vault & site context (v0.8 – TASK 008C)
    app.include_router(
        create_property_router(
            store=store,
            lock=lock,
            decode_base64_upload=_decode_base64_upload,
        )
    )

    # Quantity takeoff profile sidecars, calculation & XLSX/CSV/JSON exports (v0.9 – TASK 009C)
    app.include_router(
        create_takeoff_router(
            store=store,
            lock=lock,
            get_session_or_404=_get_session_or_404,
            sanitize_download_stem=_sanitize_download_stem,
        )
    )

    # Business Pilot tracking, evaluation & verified PDF/CSV/JSON/XLSX reports (v1.0 – TASK 010C)
    app.include_router(
        create_pilot_router(
            store=store,
            lock=lock,
            sanitize_download_stem=_sanitize_download_stem,
        )
    )

    # Android / non-LiDAR capture bundle import, multi-room stitching & BLE decoders (v1.2 – TASK 012B)
    app.include_router(
        create_capture_router(
            store=store,
            lock=lock,
            decode_base64_upload=_decode_base64_upload,
            ensure_session_capacity=_ensure_session_capacity,
            register_session=_register_session,
            build_session_response=_build_session_response,
        )
    )

    # Optional static frontend SPA serving (for 004C built bundle; never shadows /api/*)
    if dist_root is not None:
        index_html = dist_root / "index.html"

        def _safe_dist_file(target: Path) -> tuple[Path | None, bool]:
            """Return (resolved_regular_file, escaped_symlink_or_path) strictly inside dist_root."""
            try:
                rel_parts = target.relative_to(dist_root).parts
            except ValueError:
                return None, True
            cur = dist_root
            for part in rel_parts:
                if part in ("", ".", ".."):
                    return None, True
                cur = cur / part
                try:
                    if cur.is_symlink():
                        if not cur.resolve().is_relative_to(dist_root):
                            return None, True
                except RuntimeError:
                    return None, True
                except OSError:
                    return None, False
            try:
                resolved = target.resolve()
                if not resolved.is_relative_to(dist_root):
                    return None, True
                if not resolved.exists():
                    return None, False
                st = resolved.stat()
                if not stat.S_ISREG(st.st_mode):
                    return None, False
                return resolved, False
            except RuntimeError:
                return None, True
            except OSError:
                return None, False

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> Response:
            if full_path == "api" or full_path.startswith("api/"):
                return _error_json(404, "NOT_FOUND", f"Nie znaleziono endpointu '/{full_path}'.")
            cleaned = full_path.lstrip("/")
            if cleaned:
                if "\x00" in cleaned or "\r" in cleaned or "\n" in cleaned or "\\" in cleaned:
                    return _error_json(403, "PATH_TRAVERSAL", "Niedozwolona ścieżka zasobu frontendu.")
                parts = cleaned.split("/")
                if any(p == ".." for p in parts):
                    return _error_json(403, "PATH_TRAVERSAL", "Niedozwolona ścieżka zasobu frontendu.")
                safe_asset, escaped = _safe_dist_file(dist_root.joinpath(*parts))
                if escaped:
                    return _error_json(
                        403,
                        "SYMLINK_ESCAPE",
                        "Zasób frontendu prowadzi poza dozwolony katalog --frontend-dist.",
                    )
                if safe_asset is not None:
                    return FileResponse(safe_asset)

            safe_index, idx_escaped = _safe_dist_file(index_html)
            if idx_escaped:
                return _error_json(
                    403,
                    "SYMLINK_ESCAPE",
                    "Plik index.html frontendu prowadzi poza dozwolony katalog --frontend-dist.",
                )
            if safe_index is not None:
                return FileResponse(safe_index)
            return _error_json(404, "FRONTEND_NOT_BUILT", "Brak zbudowanego interfejsu frontend/dist.")

    return app
