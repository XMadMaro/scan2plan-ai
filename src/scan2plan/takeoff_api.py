"""Quantity Takeoff profile sidecar, calculation, and XLSX/CSV/JSON export API router (v0.9 – TASK 009C).

Extracted into a dedicated ``APIRouter`` mirroring ``docs_api.py`` and ``diff_api.py`` while
reusing the shared session lock, ``WorkspaceStore``, ``DiffSourceRef`` resolver, and RFC 5987
``Content-Disposition`` helper.
"""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from scan2plan.diff_api import DiffSourceRef, _resolve_diff_source
from scan2plan.diff_engine import DiffOptions, compare_apartments
from scan2plan.dxf_export import ExportBlockedError
from scan2plan.models import Apartment
from scan2plan.property_api import _content_disposition
from scan2plan.takeoff_engine import calculate_takeoff
from scan2plan.takeoff_models import (
    PRESET_TYPICAL_WASTE,
    TakeoffProfile,
    TakeoffReport,
    WasteRates,
)
from scan2plan.takeoff_xlsx_export import (
    export_takeoff_csv,
    export_takeoff_json,
    export_takeoff_xlsx,
)
from scan2plan.validation import report_with_rejected_errors, validate_apartment
from scan2plan.workspace import WorkspaceStore


class TakeoffProfileResponse(BaseModel):
    """Response DTO for ``GET/PUT /api/sessions/{id}/takeoff-profile``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    profile: TakeoffProfile
    persisted: bool
    preset_typical_waste: WasteRates = PRESET_TYPICAL_WASTE
    updated_at_utc: str | None = None


class UpdateTakeoffProfileRequest(BaseModel):
    """Request DTO for persisting a session's sidecar ``TakeoffProfile``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    profile: TakeoffProfile


class TakeoffCalculateRequest(BaseModel):
    """Request DTO for deterministic quantity takeoff calculation."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    profile: TakeoffProfile | None = None
    baseline: DiffSourceRef | None = None
    diff_options: DiffOptions | None = None


class TakeoffExportRequest(BaseModel):
    """Request DTO for verified ``json`` / ``csv`` / ``xlsx`` quantity takeoff export."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    format: Literal["json", "csv", "xlsx"]
    profile: TakeoffProfile | None = None
    baseline: DiffSourceRef | None = None
    diff_options: DiffOptions | None = None


def _compute_report(
    apt: Apartment,
    active_profile: TakeoffProfile,
    *,
    baseline_apt: Apartment | None,
    baseline_label: str | None,
    baseline_rel: str | None,
    target_label: str,
    target_rel: str,
    diff_options: DiffOptions | None,
) -> TakeoffReport:
    """Validate target & optional baseline (incl. REJECTED guard) and calculate ``TakeoffReport``."""
    t_report = report_with_rejected_errors(validate_apartment(apt))
    if not t_report.is_valid:
        raise ExportBlockedError(
            t_report,
            "Nie można wyliczyć przedmiaru – model mieszkania zawiera błędy blokujące lub elementy odrzucone.",
        )
    diff = None
    if baseline_apt is not None:
        b_report = report_with_rejected_errors(validate_apartment(baseline_apt))
        if not b_report.is_valid:
            raise ExportBlockedError(
                b_report,
                "Nie można wyliczyć przedmiaru rozbiórek – stan bazowy zawiera błędy blokujące lub elementy odrzucone.",
            )
        diff = compare_apartments(
            baseline_apt,
            apt,
            options=diff_options,
            baseline_label=baseline_label,
            target_label=target_label,
            baseline_path=baseline_rel,
            target_path=target_rel,
        )
    return calculate_takeoff(apt, profile=active_profile, baseline=baseline_apt, diff=diff)


def create_takeoff_router(
    *,
    store: WorkspaceStore,
    lock: threading.RLock,
    get_session_or_404: Callable[[str], Any],
    sanitize_download_stem: Callable[[str], str],
) -> APIRouter:
    """Create ``/api/sessions/{session_id}/takeoff*`` endpoints."""
    router = APIRouter()
    takeoff_lock = threading.Lock()

    def _load_effective_profile(rec: Any, override: TakeoffProfile | None) -> TakeoffProfile:
        if override is not None:
            return override
        sidecar = store.read_takeoff_profile(
            rec.relative_path,
            expected_project_id=rec.edit_session.apartment.project_id,
        )
        return sidecar.profile if sidecar is not None else TakeoffProfile()

    @router.get("/api/sessions/{session_id}/takeoff-profile", response_model=TakeoffProfileResponse)
    def get_takeoff_profile_endpoint(session_id: str) -> TakeoffProfileResponse:
        with lock, takeoff_lock:
            rec = get_session_or_404(session_id)
            sidecar = store.read_takeoff_profile(
                rec.relative_path,
                expected_project_id=rec.edit_session.apartment.project_id,
            )
            if sidecar is None:
                return TakeoffProfileResponse(
                    profile=TakeoffProfile(),
                    persisted=False,
                    preset_typical_waste=PRESET_TYPICAL_WASTE,
                    updated_at_utc=None,
                )
            return TakeoffProfileResponse(
                profile=sidecar.profile,
                persisted=True,
                preset_typical_waste=PRESET_TYPICAL_WASTE,
                updated_at_utc=sidecar.updated_at_utc,
            )

    @router.put("/api/sessions/{session_id}/takeoff-profile", response_model=TakeoffProfileResponse)
    def update_takeoff_profile_endpoint(
        session_id: str, req: UpdateTakeoffProfileRequest
    ) -> TakeoffProfileResponse:
        with lock, takeoff_lock:
            rec = get_session_or_404(session_id)
            _, sidecar = store.write_takeoff_profile(
                rec.relative_path,
                rec.edit_session.apartment.project_id,
                req.profile,
            )
            return TakeoffProfileResponse(
                profile=sidecar.profile,
                persisted=True,
                preset_typical_waste=PRESET_TYPICAL_WASTE,
                updated_at_utc=sidecar.updated_at_utc,
            )

    @router.post("/api/sessions/{session_id}/takeoff/calculate", response_model=TakeoffReport)
    def calculate_takeoff_endpoint(session_id: str, req: TakeoffCalculateRequest) -> TakeoffReport:
        with lock, takeoff_lock:
            rec = get_session_or_404(session_id)
            apt = rec.edit_session.apartment
            target_label = f"{rec.relative_path} (r{rec.edit_session.current_revision})"
            target_rel = rec.relative_path
            active_profile = _load_effective_profile(rec, req.profile)
            b_apt: Apartment | None = None
            b_label: str | None = None
            b_rel: str | None = None
            if req.baseline is not None:
                b_apt, b_label, b_rel = _resolve_diff_source(
                    req.baseline, store=store, get_session_or_404=get_session_or_404
                )
        return _compute_report(
            apt,
            active_profile,
            baseline_apt=b_apt,
            baseline_label=b_label,
            baseline_rel=b_rel,
            target_label=target_label,
            target_rel=target_rel,
            diff_options=req.diff_options,
        )

    @router.post("/api/sessions/{session_id}/takeoff/export")
    def export_takeoff_endpoint(session_id: str, req: TakeoffExportRequest) -> Response:
        # Fail fast with HTTP 501 DOCS_DEPENDENCY_MISSING before resolving files or touching temp dirs.
        if req.format == "xlsx":
            from scan2plan.xlsx_export import _require_openpyxl

            _require_openpyxl()

        with lock, takeoff_lock:
            rec = get_session_or_404(session_id)
            apt = rec.edit_session.apartment
            target_label = f"{rec.relative_path} (r{rec.edit_session.current_revision})"
            target_rel = rec.relative_path
            active_profile = _load_effective_profile(rec, req.profile)
            b_apt: Apartment | None = None
            b_label: str | None = None
            b_rel: str | None = None
            if req.baseline is not None:
                b_apt, b_label, b_rel = _resolve_diff_source(
                    req.baseline, store=store, get_session_or_404=get_session_or_404
                )

        report = _compute_report(
            apt,
            active_profile,
            baseline_apt=b_apt,
            baseline_label=b_label,
            baseline_rel=b_rel,
            target_label=target_label,
            target_rel=target_rel,
            diff_options=req.diff_options,
        )
        stem = sanitize_download_stem(report.project_id)
        if b_apt is not None:
            stem = sanitize_download_stem(f"{report.project_id}_{b_apt.state.value}_vs_{report.state.value}")

        with tempfile.TemporaryDirectory(prefix="scan2plan_takeoff_api_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            if req.format == "json":
                filename = f"{stem}_przedmiar.json"
                out_file = tmp_dir / filename
                export_takeoff_json(report, out_file)
                media = "application/json; charset=utf-8"
            elif req.format == "csv":
                filename = f"{stem}_przedmiar.csv"
                out_file = tmp_dir / filename
                export_takeoff_csv(report, out_file)
                media = "text/csv; charset=utf-8"
            else:
                filename = f"{stem}_przedmiar.xlsx"
                out_file = tmp_dir / filename
                export_takeoff_xlsx(report, out_file)
                media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            payload = out_file.read_bytes()

        return Response(
            content=payload,
            media_type=media,
            headers={
                "Content-Disposition": _content_disposition("attachment", filename),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
