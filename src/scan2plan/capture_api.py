"""Android / non-LiDAR capture import & BLE decoder API router (v1.2 – TASK 012B)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from scan2plan.ble_rangefinder import decode_ble_frame, list_ble_profiles
from scan2plan.capture_io import (
    MAX_CAPTURE_ZIP_COMPRESSED_BYTES,
    ParsedCaptureBundle,
    import_capture_into_workspace,
    read_and_verify_capture_zip,
)
from scan2plan.mobile_capture_models import (
    BleProfileName,
    BleRangefinderReading,
    MobileCaptureBundle,
    MobileCaptureError,
)
from scan2plan.models import Apartment, ValidationReport
from scan2plan.room_stitching import StitchDiagnostics, stitch_capture_bundle
from scan2plan.scene import SceneDTO, build_scene
from scan2plan.workspace import WorkspaceStore


class BleParseRequest(BaseModel):
    """Request DTO for decoding one raw BLE hex frame or ASCII string."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    profile: BleProfileName = "generic_ascii"
    frame_hex: str | None = None
    text_ascii: str | None = None


class CapturePreviewRequest(BaseModel):
    """Request DTO for non-mutating preview of a JSON capture bundle or base64 ``.s2p-capture.zip``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    format: Literal["json", "zip_base64"]
    bundle: MobileCaptureBundle | None = None
    content_base64: str | None = None


class CaptureImportRequest(CapturePreviewRequest):
    """Request DTO for atomically importing a verified capture bundle into the workspace."""

    target_relative_path: str
    allow_overwrite: bool = False


class CapturePreviewResponse(BaseModel):
    """Non-mutating preview DTO returned before the user approves importing the mobile bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    scene: SceneDTO
    diagnostics: StitchDiagnostics
    validation: ValidationReport
    photo_count: int
    recording_count: int
    exif_stripped_count: int


class CaptureImportResponse(BaseModel):
    """Response DTO after atomically importing a capture bundle and opening its editor session."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    relative_path: str
    session: Any
    diagnostics: StitchDiagnostics
    validation: ValidationReport
    imported_photos: int
    imported_recordings: int
    exif_stripped_count: int


def _parse_request_bundle(
    req: CapturePreviewRequest,
    decode_base64_upload: Callable[..., bytes],
) -> ParsedCaptureBundle:
    if req.format == "json":
        if req.bundle is None:
            raise MobileCaptureError("Brak pola 'bundle' dla formatu 'json'.")
        return ParsedCaptureBundle(
            bundle=req.bundle,
            photos_bytes={},
            photo_dims={},
            recordings_bytes={},
            exif_stripped_paths=(),
            manifest=None,
        )
    if not req.content_base64:
        raise MobileCaptureError("Brak pola 'content_base64' dla formatu 'zip_base64'.")
    raw_zip = decode_base64_upload(
        req.content_base64,
        max_bytes=MAX_CAPTURE_ZIP_COMPRESSED_BYTES,
        label="paczki capture ZIP",
        code_prefix="CAPTURE",
    )
    return read_and_verify_capture_zip(raw_zip)


def create_capture_router(
    *,
    store: WorkspaceStore,
    lock: threading.RLock,
    decode_base64_upload: Callable[..., bytes],
    ensure_session_capacity: Callable[[], None],
    register_session: Callable[[str, Path, Apartment, str], Any],
    build_session_response: Callable[[WorkspaceStore, Any], Any],
) -> APIRouter:
    """Create the ``/api/captures`` FastAPI router bound to the shared workspace store and lock."""
    router = APIRouter()

    @router.get("/api/captures/ble-profiles")
    def get_ble_profiles() -> dict[str, Any]:
        return {
            "profiles": list(list_ble_profiles()),
            "parkside_note_pl": (
                "Standardowe dalmierze Parkside (seria PLEM/PLEMM/PLEMP) nie posiadają Bluetooth — "
                "użyj ręcznego wpisywania wymiarów."
            ),
        }

    @router.post("/api/captures/parse-ble", response_model=BleRangefinderReading)
    def parse_ble_endpoint(req: BleParseRequest) -> BleRangefinderReading:
        if req.frame_hex is not None:
            try:
                raw = bytes.fromhex(req.frame_hex.strip().replace(" ", ""))
            except ValueError as exc:
                raise MobileCaptureError(f"Nieprawidłowy ciąg szesnastkowy frame_hex: {exc}") from exc
            return decode_ble_frame(raw, req.profile)
        if req.text_ascii is not None:
            try:
                raw = req.text_ascii.encode("ascii")
            except UnicodeEncodeError as exc:
                raise MobileCaptureError("Pole text_ascii może zawierać wyłącznie znaki ASCII.") from exc
            return decode_ble_frame(raw, req.profile)
        raise MobileCaptureError("Podaj frame_hex lub text_ascii.")

    @router.post("/api/captures/preview", response_model=CapturePreviewResponse)
    def preview_capture_endpoint(req: CapturePreviewRequest) -> CapturePreviewResponse:
        parsed = _parse_request_bundle(req, decode_base64_upload)
        apt, diag, report = stitch_capture_bundle(parsed.bundle)
        scene = build_scene(apt, allow_invalid=True)
        return CapturePreviewResponse(
            scene=scene,
            diagnostics=diag,
            validation=report,
            photo_count=len(parsed.bundle.photos),
            recording_count=len(parsed.bundle.recordings),
            exif_stripped_count=len(parsed.exif_stripped_paths),
        )

    @router.post("/api/captures/import", response_model=CaptureImportResponse, status_code=201)
    def import_capture_endpoint(req: CaptureImportRequest) -> CaptureImportResponse:
        parsed = _parse_request_bundle(req, decode_base64_upload)
        with lock:
            ensure_session_capacity()

            def _open_session_hook(norm_rel: str) -> Any:
                resolved, apt, sha = store.read_apartment(norm_rel)
                rec = register_session(norm_rel, resolved, apt, sha)
                return build_session_response(store, rec)

            result = import_capture_into_workspace(
                parsed,
                store,
                req.target_relative_path,
                allow_overwrite=req.allow_overwrite,
                post_commit_hook=_open_session_hook,
            )
        return CaptureImportResponse(
            relative_path=result.relative_path,
            session=result.hook_result,
            diagnostics=result.diagnostics,
            validation=result.validation,
            imported_photos=result.imported_photos,
            imported_recordings=result.imported_recordings,
            exif_stripped_count=result.exif_stripped_count,
        )

    return router
