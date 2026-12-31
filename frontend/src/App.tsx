import { AlertCircle, CheckCircle2, FilePlus2, FolderOpen, X } from "lucide-react";
import * as React from "react";
import { BottomDock, type BottomTabId } from "@/components/BottomDock";
import { CloneStateDialog } from "@/components/CloneStateDialog";
import {
  ExportDialog,
  ExternalConflictDialog,
  SaveAsDialog,
  UnsavedChangesDialog,
} from "@/components/Dialogs";
import { LeftSidebar } from "@/components/LeftSidebar";
import { LazyErrorBoundary } from "@/components/LazyErrorBoundary";
import { PropertiesPanel } from "@/components/PropertiesPanel";
import { StatusBar } from "@/components/StatusBar";
import { TopBar } from "@/components/TopBar";
import { ViewportSvg } from "@/components/ViewportSvg";
import { Button } from "@/components/ui/button";

const LazyCatalogDialog = React.lazy(() =>
  import("@/components/CatalogDialog").then((m) => ({ default: m.CatalogDialog })),
);
const LazyTakeoffDialog = React.lazy(() =>
  import("@/components/TakeoffDialog").then((m) => ({ default: m.TakeoffDialog })),
);
const LazyPilotDialog = React.lazy(() =>
  import("@/components/PilotDialog").then((m) => ({ default: m.PilotDialog })),
);
const LazyDiffPanel = React.lazy(() =>
  import("@/components/DiffPanel").then((m) => ({ default: m.DiffPanel })),
);
const LazyDossierDialog = React.lazy(() =>
  import("@/components/DossierDialog").then((m) => ({ default: m.DossierDialog })),
);
const LazyNewProjectWizard = React.lazy(() =>
  import("@/components/NewProjectWizard").then((m) => ({ default: m.NewProjectWizard })),
);
const LazyCaptureImportDialog = React.lazy(() =>
  import("@/components/CaptureImportDialog").then((m) => ({ default: m.CaptureImportDialog })),
);
import { ApiError, scan2planApi, triggerBlobDownload } from "@/lib/api";
import type {
  CloneStateRequest,
  DiffSourceRef,
  EditImpactPreview,
  EditOperation,
  EvaluatedProposalBatch,
  ExportDocsRequest,
  LayerVisibility,
  ProjectChangeLog,
  ProjectSummary,
  ProposalAssessment,
  SceneSegment,
  SelectedEntity,
  SessionResponse,
} from "@/types/api";

interface NoticeBanner {
  kind: "error" | "success";
  message: string;
}

const DEFAULT_LAYERS: LayerVisibility = {
  rooms: true,
  walls: true,
  wallAxes: false,
  segments: true,
  openings: true,
  dimensions: true,
  labels: true,
  vertices: true,
  grid: true,
  underlay: true,
  calibration: true,
  underlayOpacity: 0.45,
};

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
}

export function App() {
  const [backendConnected, setBackendConnected] = React.useState(false);
  const [projects, setProjects] = React.useState<ProjectSummary[]>([]);
  const [loadingProjects, setLoadingProjects] = React.useState(false);
  const [session, setSession] = React.useState<SessionResponse | null>(null);
  const [selected, setSelected] = React.useState<SelectedEntity | null>(null);
  const [preview, setPreview] = React.useState<EditImpactPreview | null>(null);
  const [pendingOp, setPendingOp] = React.useState<EditOperation | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [notice, setNotice] = React.useState<NoticeBanner | null>(null);

  const [leftOpen, setLeftOpen] = React.useState(true);
  const [rightOpen, setRightOpen] = React.useState(true);
  const [bottomOpen, setBottomOpen] = React.useState(true);
  const [bottomTab, setBottomTab] = React.useState<BottomTabId>("validation");
  const [layers, setLayers] = React.useState<LayerVisibility>(DEFAULT_LAYERS);
  const [fitSignal, setFitSignal] = React.useState(0);

  const [pickingAnchorSegment, setPickingAnchorSegment] = React.useState<SceneSegment | null>(null);
  const [pickedAnchorVertexId, setPickedAnchorVertexId] = React.useState<{
    segmentId: string;
    vertexId: string;
    seq: number;
  } | null>(null);

  const [exportOpen, setExportOpen] = React.useState(false);
  const [exportError, setExportError] = React.useState<string | null>(null);
  const [dossierOpen, setDossierOpen] = React.useState(false);
  const [cloneStateOpen, setCloneStateOpen] = React.useState(false);
  const [cloneStateError, setCloneStateError] = React.useState<string | null>(null);
  const [diffOpen, setDiffOpen] = React.useState(false);
  const [catalogOpen, setCatalogOpen] = React.useState(false);
  const [takeoffOpen, setTakeoffOpen] = React.useState(false);
  const [pilotOpen, setPilotOpen] = React.useState(false);
  const [diffInitialBaseline, setDiffInitialBaseline] = React.useState<DiffSourceRef | null>(null);
  const [diffInitialTarget, setDiffInitialTarget] = React.useState<DiffSourceRef | null>(null);
  const [changeLog, setChangeLog] = React.useState<ProjectChangeLog | null>(null);
  const [changeLogPersisted, setChangeLogPersisted] = React.useState(false);
  const [saveAsOpen, setSaveAsOpen] = React.useState(false);
  const [conflictOpen, setConflictOpen] = React.useState(false);
  const [wizardOpen, setWizardOpen] = React.useState(false);
  const [captureOpen, setCaptureOpen] = React.useState(false);
  const [pendingSwitchPath, setPendingSwitchPath] = React.useState<string | null>(null);
  const [aiBatch, setAiBatch] = React.useState<EvaluatedProposalBatch | null>(null);
  const [aiBatchMeta, setAiBatchMeta] = React.useState<{
    sourceText?: string;
    sourceTranscriptId?: string;
  }>({});
  const [dismissedProposalIds, setDismissedProposalIds] = React.useState<string[]>([]);
  const [previewSourceProposalId, setPreviewSourceProposalId] = React.useState<string | null>(null);
  const [aiBusy, setAiBusy] = React.useState(false);
  const [dossierBusy, setDossierBusy] = React.useState(false);

  const clearAiState = React.useCallback(() => {
    setAiBatch(null);
    setAiBatchMeta({});
    setDismissedProposalIds([]);
    setPreviewSourceProposalId(null);
  }, []);

  // Synchronous guards against double-clicks, stale cross-session responses, and leaked sessions
  const busyRef = React.useRef(false);
  const aiBusyRef = React.useRef(false);
  const dossierBusyRef = React.useRef(false);
  const sessionIdRef = React.useRef<string | null>(null);
  const openSeqRef = React.useRef(0);
  const loadSeqRef = React.useRef(0);

  React.useEffect(() => {
    sessionIdRef.current = session?.session_id ?? null;
  }, [session?.session_id]);

  const setBusySync = React.useCallback((next: boolean) => {
    busyRef.current = next;
    setBusy(next);
  }, []);

  const handleDossierBusyChange = React.useCallback((next: boolean) => {
    dossierBusyRef.current = next;
    setDossierBusy(next);
  }, []);

  const anyDialogOpen =
    exportOpen ||
    dossierOpen ||
    cloneStateOpen ||
    diffOpen ||
    catalogOpen ||
    takeoffOpen ||
    pilotOpen ||
    saveAsOpen ||
    conflictOpen ||
    wizardOpen ||
    pendingSwitchPath !== null;

  const showError = React.useCallback((err: unknown) => {
    if (err instanceof ApiError) {
      setNotice({ kind: "error", message: `${err.message} [${err.code}]` });
    } else if (err instanceof Error) {
      setNotice({ kind: "error", message: err.message });
    } else {
      setNotice({ kind: "error", message: "Wystąpił nieoczekiwany błąd komunikacji." });
    }
  }, []);

  const loadProjects = React.useCallback(
    async (opts?: { silentError?: boolean }) => {
      const seq = ++loadSeqRef.current;
      setLoadingProjects(true);
      try {
        const [health, list] = await Promise.all([
          scan2planApi.getHealth(),
          scan2planApi.listProjects(),
        ]);
        if (seq !== loadSeqRef.current) return [];
        setBackendConnected(health.status === "ok");
        setProjects(list.projects);
        return list.projects;
      } catch (err) {
        if (seq !== loadSeqRef.current) return [];
        setBackendConnected(false);
        if (!opts?.silentError) showError(err);
        return [];
      } finally {
        if (seq === loadSeqRef.current) {
          setLoadingProjects(false);
        }
      }
    },
    [showError],
  );

  const loadChangeLog = React.useCallback(
    async (targetSessionId: string) => {
      try {
        const res = await scan2planApi.getChangeLog(targetSessionId);
        if (sessionIdRef.current !== targetSessionId) return;
        setChangeLog(res.change_log);
        setChangeLogPersisted(res.persisted);
      } catch (err) {
        if (sessionIdRef.current === targetSessionId) {
          setChangeLog(null);
          setChangeLogPersisted(false);
          if (err instanceof ApiError && (err.status === 403 || err.status === 409 || err.status === 422)) {
            showError(err);
          }
        }
      }
    },
    [showError],
  );

  const openProjectNow = React.useCallback(
    async (relativePath: string, opts?: { closePreviousFirst?: boolean }): Promise<boolean> => {
      if (busyRef.current || dossierBusyRef.current) return false;
      const seq = ++openSeqRef.current;
      const prevSessionId = sessionIdRef.current;
      setBusySync(true);
      setNotice(null);
      try {
        if (opts?.closePreviousFirst && prevSessionId) {
          await scan2planApi.closeSession(prevSessionId).catch(() => {});
          if (sessionIdRef.current === prevSessionId) {
            sessionIdRef.current = null;
          }
          setSession(null);
          setDossierOpen(false);
          setTakeoffOpen(false);
          setChangeLog(null);
          setChangeLogPersisted(false);
          setSelected(null);
          setPreview(null);
          setPendingOp(null);
          setPickingAnchorSegment(null);
          setPickedAnchorVertexId(null);
          clearAiState();
        }
        const opened = await scan2planApi.openSession(relativePath);
        if (seq !== openSeqRef.current) {
          void scan2planApi.closeSession(opened.session_id).catch(() => {});
          return false;
        }
        sessionIdRef.current = opened.session_id;
        setSession(opened);
        setDossierOpen(false);
        setTakeoffOpen(false);
        setChangeLog(null);
        setChangeLogPersisted(false);
        setSelected(null);
        setPreview(null);
        setPendingOp(null);
        setPickingAnchorSegment(null);
        setPickedAnchorVertexId(null);
        clearAiState();
        setBottomTab("validation");
        void loadChangeLog(opened.session_id);
        if (!opts?.closePreviousFirst && prevSessionId && prevSessionId !== opened.session_id) {
          void scan2planApi.closeSession(prevSessionId).catch(() => {});
        }
        return true;
      } catch (err) {
        if (seq === openSeqRef.current) showError(err);
        return false;
      } finally {
        if (seq === openSeqRef.current) setBusySync(false);
      }
    },
    [setBusySync, showError, clearAiState, loadChangeLog],
  );

  // Initial load: fetch project list and open apartment_multi_room.json if present
  const bootedRef = React.useRef(false);
  React.useEffect(() => {
    if (bootedRef.current) return;
    bootedRef.current = true;
    void (async () => {
      const list = await loadProjects();
      const preferred =
        list.find((p) => p.relative_path === "apartment_multi_room.json") ??
        list.find((p) => p.is_valid_apartment) ??
        list[0];
      if (preferred) {
        await openProjectNow(preferred.relative_path);
      }
    })();
  }, [loadProjects, openProjectNow]);

  // Warn before closing tab with unsaved changes
  React.useEffect(() => {
    const handler = (e: BeforeUnloadEvent) => {
      if (session?.summary.is_dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [session?.summary.is_dirty]);

  const handleRequestSelectProject = (relativePath: string) => {
    if (busyRef.current || aiBusyRef.current || dossierBusyRef.current) return;
    if (session && session.relative_path === relativePath) return;
    if (session?.summary.is_dirty) {
      setPendingSwitchPath(relativePath);
      return;
    }
    void openProjectNow(relativePath);
  };

  const handlePreview = React.useCallback(
    async (op: EditOperation) => {
      if (!session || busyRef.current || aiBusyRef.current || dossierBusyRef.current) return;
      const reqSessionId = session.session_id;
      setBusySync(true);
      setNotice(null);
      try {
        const res = await scan2planApi.previewEdit(reqSessionId, op);
        if (sessionIdRef.current !== reqSessionId) return;
        setPreview(res);
        setPendingOp(op);
        setPreviewSourceProposalId(null);
        setBottomOpen(true);
        setBottomTab("preview");
      } catch (err) {
        if (sessionIdRef.current === reqSessionId) showError(err);
      } finally {
        setBusySync(false);
      }
    },
    [session, setBusySync, showError],
  );

  const handlePreviewAiProposal = React.useCallback(
    async (assessment: ProposalAssessment) => {
      if (!session || busyRef.current || aiBusyRef.current || dossierBusyRef.current) return;
      const op = assessment.proposal.proposed_operation;
      if (!op || assessment.proposal.status !== "ready_for_preview") return;
      const reqSessionId = session.session_id;

      // Never auto-apply: bind preview onto ViewportSvg and switch to "Podgląd zmian" for explicit human approval.
      if (
        assessment.preview !== null &&
        assessment.preview.base_revision === session.summary.current_revision
      ) {
        setPreview(assessment.preview);
        setPendingOp(op);
        setPreviewSourceProposalId(assessment.proposal.proposal_id);
        setBottomOpen(true);
        setBottomTab("preview");
        return;
      }

      setBusySync(true);
      setNotice(null);
      try {
        const res = await scan2planApi.aiPreviewProposal(reqSessionId, {
          proposal: assessment.proposal,
          text: aiBatchMeta.sourceText,
          transcript_id: aiBatchMeta.sourceTranscriptId,
          include_proposed_scene: true,
        });
        if (sessionIdRef.current !== reqSessionId) return;
        if (!res.preview || !res.proposal.proposed_operation) {
          setNotice({
            kind: "error",
            message: "Propozycja nie jest już gotowa do podglądu. Wygeneruj propozycje ponownie.",
          });
          return;
        }
        setPreview(res.preview);
        setPendingOp(res.proposal.proposed_operation);
        setPreviewSourceProposalId(assessment.proposal.proposal_id);
        setBottomOpen(true);
        setBottomTab("preview");
      } catch (err) {
        if (sessionIdRef.current === reqSessionId) showError(err);
      } finally {
        setBusySync(false);
      }
    },
    [session, aiBatchMeta, setBusySync, showError],
  );

  const handleApplyPreview = React.useCallback(async () => {
    if (
      !session ||
      !preview ||
      !preview.can_apply ||
      busyRef.current ||
      aiBusyRef.current ||
      dossierBusyRef.current
    ) {
      return;
    }
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    try {
      const res = await scan2planApi.applyEdit(reqSessionId, {
        preview_id: preview.preview_id,
        operation: pendingOp ?? undefined,
      });
      if (sessionIdRef.current !== reqSessionId) return;
      setSession((prev) =>
        prev && prev.session_id === reqSessionId
          ? {
              ...prev,
              apartment: res.result.apartment,
              scene: res.result.scene,
              metrics: res.result.scene.metrics,
              validation: res.result.scene.validation,
              summary: res.summary,
              history: res.history,
              redo_history: res.redo_history,
              external_change_detected: res.external_change_detected,
            }
          : prev,
      );
      setPreview(null);
      setPendingOp(null);
      setPreviewSourceProposalId(null);
      setPickingAnchorSegment(null);
      setNotice({
        kind: "success",
        message: `Zatwierdzono zmianę (rewizja r${res.result.new_revision}).`,
      });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) {
        if (err instanceof ApiError && err.code === "STALE_REVISION") {
          setPreview(null);
          setPendingOp(null);
          setPreviewSourceProposalId(null);
        }
        showError(err);
      }
    } finally {
      setBusySync(false);
    }
  }, [session, preview, pendingOp, setBusySync, showError]);

  const handleUndo = React.useCallback(async () => {
    if (
      !session ||
      !session.summary.can_undo ||
      busyRef.current ||
      aiBusyRef.current ||
      dossierBusyRef.current
    ) {
      return;
    }
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    try {
      const res = await scan2planApi.undo(reqSessionId);
      if (sessionIdRef.current !== reqSessionId) return;
      setSession((prev) =>
        prev && prev.session_id === reqSessionId
          ? {
              ...prev,
              apartment: res.transition.apartment,
              scene: res.transition.scene,
              metrics: res.transition.scene.metrics,
              validation: res.transition.scene.validation,
              summary: res.summary,
              history: res.history,
              redo_history: res.redo_history,
              external_change_detected: res.external_change_detected,
            }
          : prev,
      );
      setPreview(null);
      setPendingOp(null);
      setPreviewSourceProposalId(null);
      setPickingAnchorSegment(null);
      setNotice({ kind: "success", message: `Cofnięto operację (rewizja r${res.transition.new_revision}).` });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) showError(err);
    } finally {
      setBusySync(false);
    }
  }, [session, setBusySync, showError]);

  const handleRedo = React.useCallback(async () => {
    if (
      !session ||
      !session.summary.can_redo ||
      busyRef.current ||
      aiBusyRef.current ||
      dossierBusyRef.current
    ) {
      return;
    }
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    try {
      const res = await scan2planApi.redo(reqSessionId);
      if (sessionIdRef.current !== reqSessionId) return;
      setSession((prev) =>
        prev && prev.session_id === reqSessionId
          ? {
              ...prev,
              apartment: res.transition.apartment,
              scene: res.transition.scene,
              metrics: res.transition.scene.metrics,
              validation: res.transition.scene.validation,
              summary: res.summary,
              history: res.history,
              redo_history: res.redo_history,
              external_change_detected: res.external_change_detected,
            }
          : prev,
      );
      setPreview(null);
      setPendingOp(null);
      setPreviewSourceProposalId(null);
      setPickingAnchorSegment(null);
      setNotice({ kind: "success", message: `Ponowiono operację (rewizja r${res.transition.new_revision}).` });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) showError(err);
    } finally {
      setBusySync(false);
    }
  }, [session, setBusySync, showError]);

  const handleSave = React.useCallback(
    async (forceOverwrite = false): Promise<boolean> => {
      if (!session || busyRef.current || aiBusyRef.current || dossierBusyRef.current) return false;
      const reqSessionId = session.session_id;
      setBusySync(true);
      setNotice(null);
      try {
        const res = await scan2planApi.save(reqSessionId, forceOverwrite);
        if (sessionIdRef.current !== reqSessionId) return false;
        setSession((prev) =>
          prev && prev.session_id === reqSessionId
            ? {
                ...prev,
                disk_sha256: res.sha256,
                external_change_detected: res.external_change_detected,
                summary: { ...prev.summary, is_dirty: res.is_dirty },
              }
            : prev,
        );
        setConflictOpen(false);
        setNotice({ kind: "success", message: `Zapisano projekt „${res.relative_path}”.` });
        void loadChangeLog(reqSessionId);
        void loadProjects({ silentError: true });
        return true;
      } catch (err) {
        if (sessionIdRef.current !== reqSessionId) return false;
        if (err instanceof ApiError && err.code === "EXTERNAL_FILE_CONFLICT") {
          setPendingSwitchPath(null);
          setConflictOpen(true);
        } else {
          showError(err);
        }
        return false;
      } finally {
        setBusySync(false);
      }
    },
    [session, setBusySync, showError, loadProjects, loadChangeLog],
  );

  const handleSaveAs = async (relativePath: string, overwrite: boolean) => {
    if (!session || busyRef.current || aiBusyRef.current || dossierBusyRef.current) return;
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    try {
      const res = await scan2planApi.saveAs(reqSessionId, relativePath, overwrite);
      if (sessionIdRef.current !== reqSessionId) return;
      setSession((prev) =>
        prev && prev.session_id === reqSessionId
          ? {
              ...prev,
              relative_path: res.relative_path,
              disk_sha256: res.sha256,
              external_change_detected: false,
              summary: { ...prev.summary, is_dirty: res.is_dirty },
            }
          : prev,
      );
      setSaveAsOpen(false);
      setConflictOpen(false);
      setNotice({ kind: "success", message: `Zapisano kopię jako „${res.relative_path}”.` });
      void loadChangeLog(reqSessionId);
      void loadProjects({ silentError: true });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) showError(err);
    } finally {
      setBusySync(false);
    }
  };

  const handleCloneState = async (payload: CloneStateRequest) => {
    if (!session || busyRef.current || aiBusyRef.current || dossierBusyRef.current) return;
    const reqSessionId = session.session_id;
    setBusySync(true);
    setCloneStateError(null);
    setNotice(null);
    try {
      const res = await scan2planApi.cloneState(reqSessionId, payload);
      if (sessionIdRef.current !== reqSessionId) {
        if (res.session) {
          void scan2planApi.closeSession(res.session.session_id).catch(() => {});
        }
        return;
      }
      if (res.session) {
        if (reqSessionId !== res.session.session_id) {
          void scan2planApi.closeSession(reqSessionId).catch(() => {});
        }
        sessionIdRef.current = res.session.session_id;
        setSession(res.session);
        setDossierOpen(false);
        setTakeoffOpen(false);
        setSelected(null);
        setPreview(null);
        setPendingOp(null);
        setPickingAnchorSegment(null);
        setPickedAnchorVertexId(null);
        clearAiState();
        setChangeLog(res.change_log);
        setChangeLogPersisted(true);
        setBottomOpen(true);
        setBottomTab("history");
      }
      setCloneStateOpen(false);
      setCloneStateError(null);
      setNotice({
        kind: "success",
        message: `Utworzono nowy stan „${res.project.relative_path}” (${res.project.state}).`,
      });
      void loadProjects({ silentError: true });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) {
        const msg =
          err instanceof ApiError
            ? `${err.message} [${err.code}]`
            : err instanceof Error
              ? err.message
              : "Nie udało się sklonować stanu projektu.";
        setCloneStateError(msg);
        showError(err);
      }
    } finally {
      setBusySync(false);
    }
  };

  const handleCreateSnapshot = async (label: string, note: string | null): Promise<boolean> => {
    if (!session || busyRef.current || aiBusyRef.current || dossierBusyRef.current) return false;
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    try {
      const res = await scan2planApi.createSnapshot(reqSessionId, { label, note });
      if (sessionIdRef.current !== reqSessionId) return false;
      setChangeLog(res.change_log);
      setChangeLogPersisted(true);
      setNotice({
        kind: "success",
        message: `Utworzono snapshot „${res.snapshot.label}” (${res.snapshot.snapshot_id}).`,
      });
      return true;
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) showError(err);
      return false;
    } finally {
      setBusySync(false);
    }
  };

  const handleExport = async (params: {
    format: "dxf" | "pdf" | "svg" | "json";
    scale: 20 | 50 | 100 | null;
    paper: "A4" | "A3";
    include_underlay: boolean;
  }) => {
    if (!session || busyRef.current || dossierBusyRef.current) return;
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    setExportError(null);
    try {
      const artifact = await scan2planApi.exportArtifact(reqSessionId, params);
      if (sessionIdRef.current !== reqSessionId) return;
      triggerBlobDownload(artifact.blob, artifact.filename);
      setExportOpen(false);
      setExportError(null);
      setNotice({ kind: "success", message: `Wygenerowano i pobrano plik „${artifact.filename}”.` });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) {
        const msg =
          err instanceof ApiError
            ? `${err.message} [${err.code}]`
            : err instanceof Error
              ? err.message
              : "Nie udało się wyeksportować pliku.";
        setExportError(msg);
        showError(err);
      }
    } finally {
      setBusySync(false);
    }
  };

  const handleExportDocs = async (params: ExportDocsRequest) => {
    if (!session || busyRef.current || dossierBusyRef.current) return;
    const reqSessionId = session.session_id;
    setBusySync(true);
    setNotice(null);
    setExportError(null);
    try {
      const artifact = await scan2planApi.exportDocsArtifact(reqSessionId, params);
      if (sessionIdRef.current !== reqSessionId) return;
      triggerBlobDownload(artifact.blob, artifact.filename);
      setExportOpen(false);
      setExportError(null);
      setNotice({ kind: "success", message: `Wygenerowano i pobrano dokument „${artifact.filename}”.` });
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) {
        const msg =
          err instanceof ApiError
            ? `${err.message} [${err.code}]`
            : err instanceof Error
              ? err.message
              : "Nie udało się wyeksportować dokumentu.";
        setExportError(msg);
        showError(err);
      }
    } finally {
      setBusySync(false);
    }
  };

  const handleJumpToElementId = (elementId: string) => {
    if (!session) return;
    const s = session.scene;
    if (s.rooms.some((x) => x.id === elementId)) {
      setSelected({ kind: "room", id: elementId });
    } else if (s.walls.some((x) => x.id === elementId)) {
      setSelected({ kind: "wall", id: elementId });
    } else if (s.segments.some((x) => x.id === elementId)) {
      setSelected({ kind: "segment", id: elementId });
    } else if (s.openings.some((x) => x.id === elementId)) {
      setSelected({ kind: "opening", id: elementId });
    } else if (s.vertices.some((x) => x.id === elementId)) {
      setSelected({ kind: "vertex", id: elementId });
    } else {
      setNotice({ kind: "error", message: `Element „${elementId}” nie występuje w bieżącej scenie.` });
      return;
    }
    setRightOpen(true);
  };

  // Global keyboard shortcuts (never hijack dialogs or text editing inside inputs/selects)
  React.useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (anyDialogOpen) return;

      const hasMod = e.ctrlKey || e.metaKey;
      const key = e.key.toLowerCase();

      if (hasMod && key === "s") {
        e.preventDefault();
        if (
          session &&
          !busyRef.current &&
          !aiBusyRef.current &&
          !dossierBusyRef.current &&
          !isEditableElement(e.target)
        ) {
          void handleSave(false);
        }
        return;
      }

      if (isEditableElement(e.target)) return;

      if (hasMod && key === "z" && !e.shiftKey) {
        e.preventDefault();
        if (
          session?.summary.can_undo &&
          !busyRef.current &&
          !aiBusyRef.current &&
          !dossierBusyRef.current
        ) {
          void handleUndo();
        }
        return;
      }
      if (hasMod && ((key === "z" && e.shiftKey) || key === "y")) {
        e.preventDefault();
        if (
          session?.summary.can_redo &&
          !busyRef.current &&
          !aiBusyRef.current &&
          !dossierBusyRef.current
        ) {
          void handleRedo();
        }
        return;
      }
      if (key === "f" && !hasMod && !e.altKey) {
        e.preventDefault();
        setFitSignal((n) => n + 1);
        return;
      }
      if (key === "escape") {
        if (pickingAnchorSegment) {
          setPickingAnchorSegment(null);
        } else if (preview) {
          setPreview(null);
          setPendingOp(null);
          setPreviewSourceProposalId(null);
        } else {
          setSelected(null);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [anyDialogOpen, session, handleSave, handleUndo, handleRedo, pickingAnchorSegment, preview]);

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-slate-100 text-slate-900">
      <TopBar
        session={session}
        busy={busy || aiBusy || dossierBusy}
        leftOpen={leftOpen}
        rightOpen={rightOpen}
        bottomOpen={bottomOpen}
        onToggleLeft={() => setLeftOpen((v) => !v)}
        onToggleRight={() => setRightOpen((v) => !v)}
        onToggleBottom={() => setBottomOpen((v) => !v)}
        onUndo={() => void handleUndo()}
        onRedo={() => void handleRedo()}
        onSave={() => void handleSave(false)}
        onOpenSaveAs={() => setSaveAsOpen(true)}
        onOpenCloneState={() => {
          setCloneStateError(null);
          setCloneStateOpen(true);
        }}
        onOpenCatalog={() => setCatalogOpen(true)}
        onOpenTakeoff={() => setTakeoffOpen(true)}
        onOpenPilot={() => setPilotOpen(true)}
        onOpenDiff={() => {
          setDiffInitialBaseline(null);
          setDiffInitialTarget(null);
          setDiffOpen(true);
        }}
        onOpenDossier={() => setDossierOpen(true)}
        onOpenExport={() => {
          setExportError(null);
          setExportOpen(true);
        }}
        onOpenNewProject={() => setWizardOpen(true)}
      />

      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={
            notice.kind === "error"
              ? "flex items-center justify-between border-b border-red-300 bg-red-50 px-3 py-1.5 text-xs text-red-900"
              : "flex items-center justify-between border-b border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs text-emerald-900"
          }
        >
          <span className="flex items-center gap-1.5">
            {notice.kind === "error" ? (
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            ) : (
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
            )}
            {notice.message}
          </span>
          <button
            type="button"
            aria-label="Zamknij komunikat"
            onClick={() => setNotice(null)}
            className="rounded p-0.5 hover:bg-black/5 cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      <div className="flex min-h-0 flex-1 overflow-hidden">
        {leftOpen && (
          <LeftSidebar
            projects={projects}
            activeProjectPath={session?.relative_path ?? null}
            loadingProjects={loadingProjects}
            busy={busy || aiBusy || dossierBusy}
            onRefreshProjects={() => void loadProjects()}
            onSelectProject={handleRequestSelectProject}
            scene={session?.scene ?? null}
            selected={selected}
            onSelectEntity={(ent) => {
              setSelected(ent);
              setRightOpen(true);
            }}
            layers={layers}
            onUpdateLayers={(patch) => setLayers((prev) => ({ ...prev, ...patch }))}
          />
        )}

        <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
          {session ? (
            <ViewportSvg
              sessionId={session.session_id}
              scene={session.scene}
              preview={preview}
              selected={selected}
              onSelect={(ent) => {
                setSelected(ent);
                if (ent) setRightOpen(true);
              }}
              layers={layers}
              onToggleGrid={() => setLayers((prev) => ({ ...prev, grid: !prev.grid }))}
              fitSignal={fitSignal}
              pickingAnchorSegment={pickingAnchorSegment}
              onPickAnchorVertex={(vertexId) => {
                if (!pickingAnchorSegment) return;
                setPickedAnchorVertexId((prev) => ({
                  segmentId: pickingAnchorSegment.id,
                  vertexId,
                  seq: (prev?.seq ?? 0) + 1,
                }));
                setPickingAnchorSegment(null);
              }}
              onCancelAnchorPick={() => setPickingAnchorSegment(null)}
            />
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 bg-white p-8 text-center">
              <FolderOpen className="h-8 w-8 text-slate-400" />
              <div className="space-y-1">
                <h1 className="text-sm font-semibold text-slate-900">Brak otwartego projektu</h1>
                <p className="text-xs text-slate-600">
                  Wybierz projekt JSON z panelu po lewej stronie, aby otworzyć interaktywny rzut 2D.
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Button variant="default" onClick={() => setWizardOpen(true)}>
                  <FilePlus2 className="h-3.5 w-3.5" />
                  Nowy projekt
                </Button>
                <Button variant="secondary" onClick={() => void loadProjects()}>
                  Odśwież listę projektów
                </Button>
              </div>
            </div>
          )}

          <BottomDock
            visible={bottomOpen}
            activeTab={bottomTab}
            onTabChange={setBottomTab}
            sessionId={session?.session_id ?? null}
            selectedElementId={selected?.id ?? null}
            scene={session?.scene ?? null}
            preview={preview}
            history={session?.history ?? []}
            redoHistory={session?.redo_history ?? []}
            changeLog={changeLog}
            changeLogPersisted={changeLogPersisted}
            onCreateSnapshot={handleCreateSnapshot}
            onCompareSnapshot={(snapshotId) => {
              if (!session) return;
              setDiffInitialBaseline({
                kind: "snapshot",
                session_id: session.session_id,
                snapshot_id: snapshotId,
              });
              setDiffInitialTarget({ kind: "session", session_id: session.session_id });
              setDiffOpen(true);
            }}
            onCompareParent={(parentRelPath) => {
              if (!session) return;
              setDiffInitialBaseline({ kind: "file", relative_path: parentRelPath });
              setDiffInitialTarget({ kind: "session", session_id: session.session_id });
              setDiffOpen(true);
            }}
            busy={busy || dossierBusy}
            aiBatch={aiBatch}
            dismissedProposalIds={dismissedProposalIds}
            onAiBatchChange={(nextBatch, meta) => {
              setAiBatch(nextBatch);
              setAiBatchMeta(meta ?? {});
              setDismissedProposalIds([]);
              if (previewSourceProposalId !== null) {
                setPreview(null);
                setPendingOp(null);
                setPreviewSourceProposalId(null);
              }
            }}
            onDismissProposal={(proposalId) => {
              setDismissedProposalIds((prev) =>
                prev.includes(proposalId) ? prev : [...prev, proposalId],
              );
              if (previewSourceProposalId === proposalId) {
                setPreview(null);
                setPendingOp(null);
                setPreviewSourceProposalId(null);
              }
            }}
            onRestoreProposal={(proposalId) =>
              setDismissedProposalIds((prev) => prev.filter((id) => id !== proposalId))
            }
            onPreviewAiProposal={(assessment) => void handlePreviewAiProposal(assessment)}
            onNotice={(kind, message) => setNotice({ kind, message })}
            onAiBusyChange={(next) => {
              aiBusyRef.current = next;
              setAiBusy(next);
            }}
            onSelectEntity={(ent) => {
              setSelected(ent);
              setRightOpen(true);
            }}
            onJumpToElementId={handleJumpToElementId}
            onCancelPreview={() => {
              setPreview(null);
              setPendingOp(null);
              setPreviewSourceProposalId(null);
            }}
            onApplyPreview={() => void handleApplyPreview()}
          />
        </main>

        {rightOpen && session && (
          <PropertiesPanel
            scene={session.scene}
            selected={selected}
            busy={busy || aiBusy || dossierBusy}
            onPreview={(op) => void handlePreview(op)}
            onSelectEntity={(ent) => setSelected(ent)}
            onStartAnchorPick={(seg) => setPickingAnchorSegment(seg)}
            pickedAnchorVertexId={pickedAnchorVertexId}
          />
        )}
      </div>

      <StatusBar scene={session?.scene ?? null} backendConnected={backendConnected} />

      <ExportDialog
        open={exportOpen}
        onOpenChange={(nextOpen) => {
          setExportOpen(nextOpen);
          if (!nextOpen) setExportError(null);
        }}
        canExport={session?.validation.is_valid ?? false}
        hasUnderlay={
          session?.scene.underlay !== null &&
          session?.scene.underlay?.calibrated === true &&
          !(
            session.scene.underlay.source_format === "pdf" &&
            session.scene.underlay.render_image_path === null
          )
        }
        busy={busy || dossierBusy}
        error={exportError}
        onClearError={() => setExportError(null)}
        onExport={(params) => void handleExport(params)}
        onExportDocs={(params) => void handleExportDocs(params)}
      />

      {dossierOpen && session && (
        <LazyErrorBoundary
          title="Dokumentacja i zdjęcia lokalu"
          onClose={() => setDossierOpen(false)}
        >
          <React.Suspense fallback={null}>
            <LazyDossierDialog
              open={dossierOpen}
              onOpenChange={setDossierOpen}
              sessionId={session.session_id}
              scene={session.scene}
              appBusy={busy || aiBusy}
              onBusyChange={handleDossierBusyChange}
              onJumpToElementId={handleJumpToElementId}
              onNotice={(kind, message) => setNotice({ kind, message })}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}

      {session && (
        <CloneStateDialog
          open={cloneStateOpen}
          onOpenChange={(nextOpen) => {
            setCloneStateOpen(nextOpen);
            if (!nextOpen) setCloneStateError(null);
          }}
          sourcePath={session.relative_path}
          sourceState={session.scene.state}
          sourceName={session.scene.project_name}
          modelIsValid={session.validation.is_valid}
          hasUnsavedSession={session.summary.is_dirty}
          busy={busy || aiBusy || dossierBusy}
          error={cloneStateError}
          onClearError={() => setCloneStateError(null)}
          onSubmit={(payload) => void handleCloneState(payload)}
        />
      )}

      {diffOpen && (
        <LazyErrorBoundary title="Porównanie stanów" onClose={() => setDiffOpen(false)}>
          <React.Suspense fallback={null}>
            <LazyDiffPanel
              open={diffOpen}
              onOpenChange={setDiffOpen}
              projects={projects}
              session={session}
              snapshots={changeLog?.snapshots ?? []}
              initialBaseline={diffInitialBaseline}
              initialTarget={diffInitialTarget}
              onNotice={(kind, message) => setNotice({ kind, message })}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}

      {catalogOpen && (
        <LazyErrorBoundary title="Kartoteka nieruchomości" onClose={() => setCatalogOpen(false)}>
          <React.Suspense fallback={null}>
            <LazyCatalogDialog
              open={catalogOpen}
              onOpenChange={setCatalogOpen}
              onOpenProject={(relPath) => handleRequestSelectProject(relPath)}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}

      {takeoffOpen && session && (
        <LazyErrorBoundary title="Przedmiar ilościowy" onClose={() => setTakeoffOpen(false)}>
          <React.Suspense fallback={null}>
            <LazyTakeoffDialog
              open={takeoffOpen}
              onOpenChange={setTakeoffOpen}
              sessionId={session.session_id}
              sessionRelativePath={session.relative_path}
              scene={session.scene}
              projects={projects}
              snapshots={changeLog?.snapshots ?? []}
              onNotice={(kind, message) => setNotice({ kind, message })}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}

      {pilotOpen && (
        <LazyErrorBoundary title="Pilotaż mieszkań" onClose={() => setPilotOpen(false)}>
          <React.Suspense fallback={null}>
            <LazyPilotDialog
              open={pilotOpen}
              onOpenChange={setPilotOpen}
              activeProjectPath={session?.relative_path ?? null}
              projects={projects}
              onNotice={(kind, message) => setNotice({ kind, message })}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}

      <SaveAsDialog
        open={saveAsOpen}
        onOpenChange={setSaveAsOpen}
        defaultPath={
          session
            ? session.relative_path.replace(/\.json$/i, "_kopia.json")
            : "nowy_projekt.json"
        }
        busy={busy || aiBusy || dossierBusy}
        onSaveAs={(p, ow) => void handleSaveAs(p, ow)}
      />

      <UnsavedChangesDialog
        open={pendingSwitchPath !== null}
        onOpenChange={(open) => {
          if (!open) setPendingSwitchPath(null);
        }}
        targetPath={pendingSwitchPath}
        busy={busy || aiBusy || dossierBusy}
        onDiscard={() => {
          const target = pendingSwitchPath;
          setPendingSwitchPath(null);
          if (target) void openProjectNow(target, { closePreviousFirst: true });
        }}
        onSaveAndContinue={() => {
          void (async () => {
            const target = pendingSwitchPath;
            const saved = await handleSave(false);
            if (saved && target) {
              setPendingSwitchPath(null);
              await openProjectNow(target);
            }
          })();
        }}
      />

      <ExternalConflictDialog
        open={conflictOpen}
        onOpenChange={setConflictOpen}
        busy={busy || aiBusy || dossierBusy}
        onSaveAsNew={() => {
          setConflictOpen(false);
          setSaveAsOpen(true);
        }}
        onForceOverwrite={() => void handleSave(true)}
      />

      {wizardOpen && (
        <LazyErrorBoundary title="Nowy projekt" onClose={() => setWizardOpen(false)}>
          <React.Suspense fallback={null}>
            <LazyNewProjectWizard
              open={wizardOpen}
              onOpenChange={setWizardOpen}
              hasUnsavedSession={Boolean(session?.summary.is_dirty)}
              onOpenCaptureImport={() => {
                setWizardOpen(false);
                setCaptureOpen(true);
              }}
              onProjectCreated={(createdSession, relativePath) => {
                if (busyRef.current || dossierBusyRef.current) return;
                const prevSessionId = sessionIdRef.current;
                if (createdSession) {
                  if (prevSessionId && prevSessionId !== createdSession.session_id) {
                    void scan2planApi.closeSession(prevSessionId).catch(() => {});
                  }
                  sessionIdRef.current = createdSession.session_id;
                  setSession(createdSession);
                  setDossierOpen(false);
                  setTakeoffOpen(false);
                  setChangeLog(null);
                  setChangeLogPersisted(false);
                  setSelected(null);
                  setPreview(null);
                  setPendingOp(null);
                  setPickingAnchorSegment(null);
                  setPickedAnchorVertexId(null);
                  clearAiState();
                  setBottomTab("validation");
                  setRightOpen(true);
                  void loadChangeLog(createdSession.session_id);
                  setNotice({
                    kind: "success",
                    message: `Utworzono i otwarto projekt „${relativePath}”.`,
                  });
                } else {
                  void (async () => {
                    const ok = await openProjectNow(relativePath, {
                      closePreviousFirst: Boolean(prevSessionId),
                    });
                    if (ok) {
                      setNotice({
                        kind: "success",
                        message: `Utworzono i otwarto projekt „${relativePath}”.`,
                      });
                    }
                  })();
                }
                void loadProjects({ silentError: true });
              }}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}

      {captureOpen && (
        <LazyErrorBoundary title="Import z Androida" onClose={() => setCaptureOpen(false)}>
          <React.Suspense fallback={null}>
            <LazyCaptureImportDialog
              open={captureOpen}
              onOpenChange={setCaptureOpen}
              hasUnsavedSession={Boolean(session?.summary.is_dirty)}
              onImported={(createdSession, relativePath) => {
                if (busyRef.current || dossierBusyRef.current) {
                  void scan2planApi.closeSession(createdSession.session_id).catch(() => {});
                  void loadProjects({ silentError: true });
                  setNotice({
                    kind: "error",
                    message: `Zapisano projekt „${relativePath}”, ale trwa inna operacja. Otwórz go ręcznie po jej zakończeniu.`,
                  });
                  return;
                }
                const prevSessionId = sessionIdRef.current;
                if (prevSessionId && prevSessionId !== createdSession.session_id) {
                  void scan2planApi.closeSession(prevSessionId).catch(() => {});
                }
                sessionIdRef.current = createdSession.session_id;
                setSession(createdSession);
                setDossierOpen(false);
                setTakeoffOpen(false);
                setChangeLog(null);
                setChangeLogPersisted(false);
                setSelected(null);
                setPreview(null);
                setPendingOp(null);
                setPickingAnchorSegment(null);
                setPickedAnchorVertexId(null);
                clearAiState();
                setBottomTab("validation");
                setRightOpen(true);
                void loadChangeLog(createdSession.session_id);
                setNotice({
                  kind: "success",
                  message: `Zaimportowano i otwarto projekt „${relativePath}”.`,
                });
                void loadProjects({ silentError: true });
              }}
            />
          </React.Suspense>
        </LazyErrorBoundary>
      )}
    </div>
  );
}

export default App;
