"""Differential inventory, state cloning, persistent history, and snapshot API router (v0.7 – TASK 007C).

Extracted into a dedicated ``APIRouter`` mirroring ``docs_api.py`` so ``api.py`` stays concise
while sharing the exact same session lock, ``WorkspaceStore``, and local security middleware.
"""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from scan2plan.change_history import (
    MAX_LABEL_LENGTH,
    MAX_NOTE_LENGTH,
    ProjectChangeLog,
    SnapshotRecord,
    create_empty_change_log,
)
from scan2plan.diff_dxf_export import export_diff_dxf
from scan2plan.diff_engine import (
    ApartmentDiff,
    DiffOptions,
    DiffSceneDTO,
    DiffViewMode,
    build_diff_scene,
    compare_apartments,
)
from scan2plan.diff_pdf_export import export_diff_pdf, export_diff_report_pdf
from scan2plan.diff_svg_export import export_diff_svg
from scan2plan.models import Apartment, ApartmentState, NonBlankStr
from scan2plan.package_export import export_diff_package
from scan2plan.scene import _reject_bool
from scan2plan.validation import validate_apartment
from scan2plan.workspace import (
    ProjectSummary,
    WorkspaceConflictError,
    WorkspaceStore,
)


class DiffSourceRef(BaseModel):
    """Typed reference to a comparison input inside the workspace or active sessions."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    kind: Literal["file", "session", "snapshot"]
    relative_path: str | None = Field(default=None, max_length=512)
    session_id: str | None = Field(default=None, max_length=120)
    snapshot_id: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def _validate_fields(self) -> DiffSourceRef:
        if self.kind == "file":
            if not self.relative_path or not self.relative_path.strip():
                raise ValueError("Źródło typu 'file' wymaga pola 'relative_path'.")
            if self.session_id is not None or self.snapshot_id is not None:
                raise ValueError("Źródło typu 'file' nie może zawierać 'session_id' ani 'snapshot_id'.")
        elif self.kind == "session":
            if not self.session_id or not self.session_id.strip():
                raise ValueError("Źródło typu 'session' wymaga pola 'session_id'.")
            if self.relative_path is not None or self.snapshot_id is not None:
                raise ValueError("Źródło typu 'session' nie może zawierać 'relative_path' ani 'snapshot_id'.")
        else:
            if not self.session_id or not self.session_id.strip():
                raise ValueError("Źródło typu 'snapshot' wymaga pola 'session_id'.")
            if not self.snapshot_id or not self.snapshot_id.strip():
                raise ValueError("Źródło typu 'snapshot' wymaga pola 'snapshot_id'.")
            if self.relative_path is not None:
                raise ValueError("Źródło typu 'snapshot' nie może zawierać 'relative_path'.")
        return self


class CloneStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    target_relative_path: NonBlankStr = Field(max_length=512)
    target_state: ApartmentState
    new_name: str | None = Field(default=None, max_length=240)
    note: str | None = Field(default=None, max_length=MAX_NOTE_LENGTH)
    overwrite: bool = False
    open_session: bool = False


class CloneStateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    source_relative_path: str
    project: ProjectSummary
    change_log: ProjectChangeLog
    session: Any | None = None


class ChangeLogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    change_log: ProjectChangeLog
    persisted: bool


class CreateSnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    label: NonBlankStr = Field(max_length=MAX_LABEL_LENGTH)
    note: str | None = Field(default=None, max_length=MAX_NOTE_LENGTH)
    snapshot_id: str | None = Field(default=None, max_length=80)


class CreateSnapshotResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    snapshot: SnapshotRecord
    change_log: ProjectChangeLog


class DiffCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    baseline: DiffSourceRef
    target: DiffSourceRef
    options: DiffOptions | None = None
    include_scene: bool = True
    view_mode: DiffViewMode = DiffViewMode.COMBINED


class DiffCompareResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff: ApartmentDiff
    scene: DiffSceneDTO | None = None


class DiffExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    baseline: DiffSourceRef
    target: DiffSourceRef
    options: DiffOptions | None = None
    format: Literal["json", "svg", "dxf", "pdf", "report_pdf", "xlsx", "docx", "zip"]
    view_mode: DiffViewMode = DiffViewMode.COMBINED
    scale: Annotated[Literal[20, 50, 100] | None, BeforeValidator(_reject_bool)] = None
    paper: Literal["A4", "A3"] = "A4"
    include_docs: bool = True


def _resolve_diff_source(
    ref: DiffSourceRef,
    *,
    store: WorkspaceStore,
    get_session_or_404: Callable[[str], Any],
) -> tuple[Apartment, str, str]:
    """Resolve one comparison input strictly under session lock (relative labels only)."""
    if ref.kind == "file":
        assert ref.relative_path is not None
        resolved, apt, _ = store.read_apartment(ref.relative_path)
        rel = store.to_relative_posix(resolved)
        return apt, rel, rel
    if ref.kind == "session":
        assert ref.session_id is not None
        rec = get_session_or_404(ref.session_id)
        rev = rec.edit_session.current_revision
        return rec.edit_session.apartment, f"{rec.relative_path} (r{rev})", rec.relative_path
    assert ref.session_id is not None and ref.snapshot_id is not None
    rec = get_session_or_404(ref.session_id)
    _, apt, snap = store.read_snapshot(
        rec.relative_path,
        ref.snapshot_id,
        expected_project_id=rec.edit_session.apartment.project_id,
    )
    return apt, f"{snap.label} ({snap.snapshot_id})", snap.relative_path


def create_diff_router(
    *,
    store: WorkspaceStore,
    lock: threading.RLock,
    get_session_or_404: Callable[[str], Any],
    ensure_session_capacity: Callable[[], None],
    register_session: Callable[[str, Path, Apartment, str], Any],
    build_session_response: Callable[[WorkspaceStore, Any], Any],
    sanitize_download_stem: Callable[[str], str],
    model_blocked_error_cls: type[Exception],
) -> APIRouter:
    """Create the `/api/sessions/{id}/(clone-state|change-log|snapshots)` and `/api/diff/*` APIRouter."""
    router = APIRouter()

    @router.post("/api/sessions/{session_id}/clone-state", response_model=CloneStateResponse, status_code=201)
    def clone_state_endpoint(session_id: str, req: CloneStateRequest) -> CloneStateResponse:
        with lock:
            rec = get_session_or_404(session_id)
            src_apt = rec.edit_session.apartment
            report = validate_apartment(src_apt)
            if not report.is_valid:
                raise model_blocked_error_cls(
                    report,
                    "Klonowanie stanu zostało zablokowane: model źródłowy zawiera błędy walidacji.",
                )
            if req.open_session:
                ensure_session_capacity()
            saved_path, cloned_apt, disk_sha, change_log = store.clone_project_state(
                rec.relative_path,
                req.target_relative_path,
                req.target_state,
                source_apartment=src_apt,
                source_revision=rec.edit_session.current_revision,
                new_name=req.new_name,
                note=req.note,
                overwrite=req.overwrite,
            )
            new_rel = store.to_relative_posix(saved_path)
            summary = store._inspect_project_file(saved_path)
            if summary is None:
                raise WorkspaceConflictError(
                    "CLONE_READBACK_ERROR",
                    "Nie udało się ponownie odczytać sklonowanego pliku projektu.",
                )
            new_sess_dto: Any | None = None
            if req.open_session:
                new_rec = register_session(new_rel, saved_path, cloned_apt, disk_sha)
                new_sess_dto = build_session_response(store, new_rec)
            return CloneStateResponse(
                source_relative_path=rec.relative_path,
                project=summary,
                change_log=change_log,
                session=new_sess_dto,
            )

    @router.get("/api/sessions/{session_id}/change-log", response_model=ChangeLogResponse)
    def get_change_log_endpoint(session_id: str) -> ChangeLogResponse:
        with lock:
            rec = get_session_or_404(session_id)
            existing = store.read_change_log(rec.relative_path)
            if existing is not None:
                if existing.project_id != rec.edit_session.apartment.project_id:
                    raise WorkspaceConflictError(
                        "PROJECT_ID_MISMATCH",
                        "Zapisany dziennik zmian dotyczy innego identyfikatora projektu niż otwarta sesja.",
                    )
                return ChangeLogResponse(change_log=existing, persisted=True)
            empty = create_empty_change_log(rec.edit_session.apartment, rec.relative_path)
            return ChangeLogResponse(change_log=empty, persisted=False)

    @router.post("/api/sessions/{session_id}/snapshots", response_model=CreateSnapshotResponse, status_code=201)
    def create_snapshot_endpoint(session_id: str, req: CreateSnapshotRequest) -> CreateSnapshotResponse:
        with lock:
            rec = get_session_or_404(session_id)
            record, log = store.create_snapshot(
                rec.edit_session.apartment,
                rec.relative_path,
                revision=rec.edit_session.current_revision,
                label=req.label,
                note=req.note,
                snapshot_id=req.snapshot_id,
            )
            return CreateSnapshotResponse(snapshot=record, change_log=log)

    @router.post("/api/diff/compare", response_model=DiffCompareResponse)
    def compare_diff_endpoint(req: DiffCompareRequest) -> DiffCompareResponse:
        with lock:
            b_apt, b_label, b_rel = _resolve_diff_source(
                req.baseline, store=store, get_session_or_404=get_session_or_404
            )
            t_apt, t_label, t_rel = _resolve_diff_source(
                req.target, store=store, get_session_or_404=get_session_or_404
            )
        diff = compare_apartments(
            b_apt,
            t_apt,
            options=req.options,
            baseline_label=b_label,
            target_label=t_label,
            baseline_path=b_rel,
            target_path=t_rel,
        )
        scene = build_diff_scene(diff, b_apt, t_apt, view_mode=req.view_mode) if req.include_scene else None
        return DiffCompareResponse(diff=diff, scene=scene)

    @router.post("/api/diff/export")
    def export_diff_endpoint(req: DiffExportRequest) -> Response:
        # Fail fast for missing optional [docs] before resolving or creating any temp files.
        if req.format == "xlsx" or (req.format == "zip" and req.include_docs):
            from scan2plan.xlsx_export import _require_openpyxl

            _require_openpyxl()
        if req.format == "docx" or (req.format == "zip" and req.include_docs):
            from scan2plan.docx_export import _require_python_docx

            _require_python_docx()

        with lock:
            b_apt, b_label, b_rel = _resolve_diff_source(
                req.baseline, store=store, get_session_or_404=get_session_or_404
            )
            t_apt, t_label, t_rel = _resolve_diff_source(
                req.target, store=store, get_session_or_404=get_session_or_404
            )

        diff = compare_apartments(
            b_apt,
            t_apt,
            options=req.options,
            baseline_label=b_label,
            target_label=t_label,
            baseline_path=b_rel,
            target_path=t_rel,
        )
        stem = sanitize_download_stem(f"{diff.baseline_project_id}_{diff.baseline_state.value}_vs_{diff.target_state.value}")

        if req.format == "json":
            payload = (diff.model_dump_json(indent=2) + "\n").encode("utf-8")
            filename = f"{stem}_diff.json"
            media = "application/json; charset=utf-8"
        else:
            with tempfile.TemporaryDirectory(prefix="scan2plan_diff_api_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                if req.format == "svg":
                    filename = f"{stem}_{req.view_mode.value}.svg"
                    out_file = tmp_dir / filename
                    export_diff_svg(diff, b_apt, t_apt, out_file, view_mode=req.view_mode)
                    media = "image/svg+xml; charset=utf-8"
                elif req.format == "dxf":
                    filename = f"{stem}_{req.view_mode.value}.dxf"
                    out_file = tmp_dir / filename
                    export_diff_dxf(diff, b_apt, t_apt, out_file, view_mode=req.view_mode)
                    media = "application/dxf"
                elif req.format == "pdf":
                    scale_suffix = f"_1_{req.scale}_{req.paper}" if req.scale is not None else "_preview"
                    filename = f"{stem}_{req.view_mode.value}{scale_suffix}.pdf"
                    out_file = tmp_dir / filename
                    export_diff_pdf(
                        diff, b_apt, t_apt, out_file, view_mode=req.view_mode, scale=req.scale, paper=req.paper
                    )
                    media = "application/pdf"
                elif req.format == "report_pdf":
                    filename = f"{stem}_raport_roznic.pdf"
                    out_file = tmp_dir / filename
                    export_diff_report_pdf(diff, b_apt, t_apt, out_file, paper=req.paper)
                    media = "application/pdf"
                elif req.format == "xlsx":
                    from scan2plan.diff_docs_export import export_diff_xlsx

                    filename = f"{stem}_raport_roznic.xlsx"
                    out_file = tmp_dir / filename
                    export_diff_xlsx(diff, out_file)
                    media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                elif req.format == "docx":
                    from scan2plan.diff_docs_export import export_diff_docx

                    filename = f"{stem}_raport_roznic.docx"
                    out_file = tmp_dir / filename
                    export_diff_docx(diff, b_apt, t_apt, out_file)
                    media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                else:
                    filename = f"{stem}_roznice.zip"
                    out_file = tmp_dir / filename
                    export_diff_package(
                        diff,
                        b_apt,
                        t_apt,
                        out_file,
                        scale=req.scale,
                        paper=req.paper,
                        include_docs=req.include_docs,
                    )
                    media = "application/zip"
                payload = out_file.read_bytes()

        return Response(
            content=payload,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    return router
