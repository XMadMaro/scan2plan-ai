"""Business Pilot tracking, evaluation, and verified report export API router (v1.0 – TASK 010C)."""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from scan2plan.models import Apartment
from scan2plan.pilot_engine import evaluate_pilot_case, summarize_pilot_cohort
from scan2plan.pilot_export import (
    export_pilot_csv,
    export_pilot_json,
    export_pilot_pdf,
    export_pilot_xlsx,
)
from scan2plan.pilot_models import (
    PilotCase,
    PilotCaseEvaluation,
    PilotCohortSummary,
    PilotError,
    PilotEvaluationError,
)
from scan2plan.property_api import _content_disposition
from scan2plan.workspace import WorkspaceError, WorkspaceNotFoundError, WorkspaceStore


class PilotListResponse(BaseModel):
    """Response DTO listing all pilot cases alongside the aggregate cohort summary."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    cases: tuple[PilotCaseEvaluation, ...]
    cohort: PilotCohortSummary


class PilotEvaluateRequest(BaseModel):
    """Optional path overrides for explicit accuracy evaluation against workspace JSON files."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    project_relative_path: str | None = None
    reference_relative_path: str | None = None


class PilotExportRequest(BaseModel):
    """Request DTO for exporting one pilot case or the entire cohort."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    format: Literal["json", "csv", "pdf", "xlsx"]
    case_ids: tuple[str, ...] | None = None


def _sanitize_warning(text: str, workspace_root: Path) -> str:
    cleaned = text.replace(str(workspace_root), "<workspace>")
    cleaned = cleaned.replace(str(workspace_root.resolve()), "<workspace>")
    return cleaned


def _try_read_apartment(store: WorkspaceStore, rel_path: str | None) -> tuple[Apartment | None, str | None]:
    if not rel_path:
        return None, None
    try:
        _resolved, apt, _sha = store.read_apartment(rel_path)
        return apt, None
    except WorkspaceNotFoundError:
        return None, f"Nie znaleziono powiązanego pliku '{rel_path}'."
    except WorkspaceError as exc:
        return None, f"Nie udało się wczytać pliku '{rel_path}': {_sanitize_warning(str(exc), store.root)}"
    except OSError:
        return None, f"Błąd odczytu systemu plików dla '{rel_path}'."


def _evaluate_lenient(store: WorkspaceStore, case: PilotCase) -> PilotCaseEvaluation:
    """Evaluate a stored case, converting missing/broken linked files into explicit warnings."""
    extra_warnings: list[str] = []
    pilot_apt, p_err = _try_read_apartment(store, case.project_relative_path)
    if p_err:
        extra_warnings.append(p_err)
    ref_apt, r_err = _try_read_apartment(store, case.reference_relative_path)
    if r_err:
        extra_warnings.append(r_err)
    try:
        ev = evaluate_pilot_case(case, pilot_apt=pilot_apt, reference_apt=ref_apt)
    except PilotEvaluationError as exc:
        ev = evaluate_pilot_case(case, pilot_apt=None, reference_apt=None)
        extra_warnings.append(f"Porównanie z modelem referencyjnym zablokowane: {exc}")
    if extra_warnings:
        ev = ev.model_copy(update={"warnings_pl": (*ev.warnings_pl, *extra_warnings)})
    return ev


def _render_export_bytes(
    evaluations: list[PilotCaseEvaluation],
    fmt: Literal["json", "csv", "pdf", "xlsx"],
    stem: str,
) -> tuple[bytes, str, str]:
    with tempfile.TemporaryDirectory(prefix="scan2plan_pilot_api_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        if fmt == "json":
            filename = f"{stem}.json"
            out_file = tmp_dir / filename
            export_pilot_json(evaluations, out_file)
            media = "application/json; charset=utf-8"
        elif fmt == "csv":
            filename = f"{stem}.csv"
            out_file = tmp_dir / filename
            export_pilot_csv(evaluations, out_file)
            media = "text/csv; charset=utf-8"
        elif fmt == "pdf":
            filename = f"{stem}.pdf"
            out_file = tmp_dir / filename
            export_pilot_pdf(evaluations, out_file)
            media = "application/pdf"
        else:
            filename = f"{stem}.xlsx"
            out_file = tmp_dir / filename
            export_pilot_xlsx(evaluations, out_file)
            media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return out_file.read_bytes(), media, filename


def create_pilot_router(
    *,
    store: WorkspaceStore,
    lock: threading.RLock,
    sanitize_download_stem: Callable[[str], str],
) -> APIRouter:
    """Create the ``/api/pilots`` FastAPI router bound to the shared workspace store and lock."""
    router = APIRouter()
    pilot_lock = threading.RLock()

    @router.get("/api/pilots", response_model=PilotListResponse)
    def list_pilots() -> PilotListResponse:
        with lock, pilot_lock:
            cases = store.list_pilot_cases()
            evaluations = tuple(_evaluate_lenient(store, c) for c in cases)
            cohort = summarize_pilot_cohort(evaluations)
        return PilotListResponse(cases=evaluations, cohort=cohort)

    @router.post("/api/pilots", response_model=PilotCaseEvaluation, status_code=201)
    def create_pilot(case: PilotCase) -> PilotCaseEvaluation:
        with lock, pilot_lock:
            _path, saved = store.save_pilot_case(case, overwrite=False)
            return _evaluate_lenient(store, saved)

    @router.get("/api/pilots/{case_id}", response_model=PilotCaseEvaluation)
    def get_pilot(case_id: str) -> PilotCaseEvaluation:
        with lock, pilot_lock:
            case = store.read_pilot_case(case_id)
            return _evaluate_lenient(store, case)

    @router.put("/api/pilots/{case_id}", response_model=PilotCaseEvaluation)
    def update_pilot(case_id: str, case: PilotCase) -> PilotCaseEvaluation:
        if case.case_id != case_id:
            raise PilotError("Identyfikator case_id w treści żądania różni się od parametru ścieżki.")
        with lock, pilot_lock:
            existing = store.read_pilot_case(case_id)
            preserved = case.model_copy(update={"created_at_utc": existing.created_at_utc})
            _path, saved = store.save_pilot_case(preserved, overwrite=True)
            return _evaluate_lenient(store, saved)

    @router.delete("/api/pilots/{case_id}", status_code=204)
    def delete_pilot(case_id: str) -> Response:
        with lock, pilot_lock:
            store.delete_pilot_case(case_id)
        return Response(status_code=204)

    @router.post("/api/pilots/{case_id}/evaluate", response_model=PilotCaseEvaluation)
    def evaluate_pilot(case_id: str, req: PilotEvaluateRequest) -> PilotCaseEvaluation:
        with lock, pilot_lock:
            case = store.read_pilot_case(case_id)
            proj_rel = req.project_relative_path if req.project_relative_path is not None else case.project_relative_path
            ref_rel = (
                req.reference_relative_path
                if req.reference_relative_path is not None
                else case.reference_relative_path
            )
            pilot_apt: Apartment | None = None
            ref_apt: Apartment | None = None
            if proj_rel:
                _p, pilot_apt, _sha = store.read_apartment(proj_rel)
            if ref_rel:
                _rp, ref_apt, _rsha = store.read_apartment(ref_rel)
            return evaluate_pilot_case(case, pilot_apt=pilot_apt, reference_apt=ref_apt)

    @router.post("/api/pilots/export")
    def export_pilot_cohort_endpoint(req: PilotExportRequest) -> Response:
        if req.format == "xlsx":
            from scan2plan.xlsx_export import _require_openpyxl

            _require_openpyxl()

        with lock, pilot_lock:
            if req.case_ids is not None:
                unique_ids = list(dict.fromkeys(req.case_ids))
                cases = [store.read_pilot_case(cid) for cid in unique_ids]
            else:
                cases = store.list_pilot_cases()
            evaluations = [_evaluate_lenient(store, c) for c in cases]

        stem = sanitize_download_stem("raport_pilotazowy_zbiorczy")
        payload, media, filename = _render_export_bytes(evaluations, req.format, stem)
        return Response(
            content=payload,
            media_type=media,
            headers={
                "Content-Disposition": _content_disposition("attachment", filename),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/api/pilots/{case_id}/export")
    def export_single_pilot_endpoint(case_id: str, req: PilotExportRequest) -> Response:
        if req.format == "xlsx":
            from scan2plan.xlsx_export import _require_openpyxl

            _require_openpyxl()

        with lock, pilot_lock:
            case = store.read_pilot_case(case_id)
            ev = _evaluate_lenient(store, case)

        stem = sanitize_download_stem(f"pilot_{case.case_id}")
        payload, media, filename = _render_export_bytes([ev], req.format, stem)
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
