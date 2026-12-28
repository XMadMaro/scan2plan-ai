import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Download,
  Plus,
  RefreshCw,
  Save,
  Trash2,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import { ApiError, scan2planApi, triggerBlobDownload } from "@/lib/api";
import {
  CAPTURE_METHOD_LABELS,
  CHECKLIST_STATUS_LABELS,
  EQUIPMENT_LABELS,
  FEEDBACK_SEVERITY_LABELS,
  PARTICIPANT_ROLE_LABELS,
  PILOT_DISCLAIMER_PL,
  PILOT_DRAFT_NOTICE_PL,
  PILOT_STATUS_LABELS,
  TIME_PHASE_LABELS,
} from "@/lib/labels";
import { formatPlNumber, parseDecimalInput } from "@/lib/numbers";
import type {
  CaptureMethod,
  ChecklistStatus,
  EquipmentKind,
  FeedbackSeverity,
  ParticipantRole,
  PilotCase,
  PilotCaseEvaluation,
  PilotCohortSummary,
  PilotExportFormat,
  PilotStatus,
  ProjectSummary,
  TimePhase,
} from "@/types/api";

type PilotTabId = "cases" | "accuracy" | "time" | "feedback";

export interface PilotDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  activeProjectPath: string | null;
  projects: ProjectSummary[];
  onNotice?: (kind: "error" | "success", message: string) => void;
}

interface DialogNotice {
  kind: "error" | "success" | "warning";
  message: string;
}

function fmtOpt(value: number | null | undefined, decimals = 1, suffix = ""): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  const formatted = formatPlNumber(value, decimals);
  return suffix ? `${formatted} ${suffix}` : formatted;
}

const PL_TRANSLIT: Record<string, string> = {
  ą: "a",
  ć: "c",
  ę: "e",
  ł: "l",
  ń: "n",
  ó: "o",
  ś: "s",
  ź: "z",
  ż: "z",
};

function slugifyId(raw: string): string {
  const translit = raw
    .trim()
    .toLowerCase()
    .replace(/[ąćęłńóśźż]/g, (ch) => PL_TRANSLIT[ch] ?? ch);
  const cleaned = translit
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^[_-]+|[_-]+$/g, "")
    .slice(0, 60);
  if (cleaned && /^[a-z0-9]/.test(cleaned)) return cleaned;
  return `pilot_${Date.now().toString(36)}`;
}

function formatError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return `${err.message} [${err.code}]`;
  if (err instanceof Error && err.message.trim()) return err.message;
  return fallback;
}

export function PilotDialog({
  open,
  onOpenChange,
  activeProjectPath,
  projects,
  onNotice,
}: PilotDialogProps) {
  const [tab, setTab] = React.useState<PilotTabId>("cases");
  const [busy, setBusy] = React.useState(false);
  const [loading, setLoading] = React.useState(false);
  const [listLoaded, setListLoaded] = React.useState(false);
  const [reloadNonce, setReloadNonce] = React.useState(0);
  const [notice, setNotice] = React.useState<DialogNotice | null>(null);
  const [docsMissingHint, setDocsMissingHint] = React.useState(false);

  const [evaluations, setEvaluations] = React.useState<PilotCaseEvaluation[]>([]);
  const [cohort, setCohort] = React.useState<PilotCohortSummary | null>(null);
  const [selectedCaseId, setSelectedCaseId] = React.useState<string | null>(null);
  const [draftCase, setDraftCase] = React.useState<PilotCase | null>(null);
  const [confirmDelete, setConfirmDelete] = React.useState(false);
  const [pendingSwitchCaseId, setPendingSwitchCaseId] = React.useState<string | null>(null);
  const [pendingCloseConfirm, setPendingCloseConfirm] = React.useState(false);

  // New case form
  const [newCaseId, setNewCaseId] = React.useState("");
  const [newTitle, setNewTitle] = React.useState("");
  const [newMethod, setNewMethod] = React.useState<CaptureMethod>("triangulation");
  const [newProjectPath, setNewProjectPath] = React.useState(activeProjectPath ?? "");
  const [newRefPath, setNewRefPath] = React.useState("");

  // Add control sample form
  const [sampleLabel, setSampleLabel] = React.useState("");
  const [sampleRefM, setSampleRefM] = React.useState("");
  const [sampleMeasM, setSampleMeasM] = React.useState("");
  const [sampleElId, setSampleElId] = React.useState("");

  // Add time entry form
  const [timePhase, setTimePhase] = React.useState<TimePhase>("field_measurement");
  const [timeRole, setTimeRole] = React.useState<ParticipantRole>("operator");
  const [timeActual, setTimeActual] = React.useState("");
  const [timeBaseline, setTimeBaseline] = React.useState("");
  const [timeBaselineSource, setTimeBaselineSource] = React.useState("");

  // Add feedback form
  const [fbRole, setFbRole] = React.useState<ParticipantRole>("architect");
  const [fbSeverity, setFbSeverity] = React.useState<FeedbackSeverity>("MEDIUM");
  const [fbArea, setFbArea] = React.useState("");
  const [fbMessage, setFbMessage] = React.useState("");

  const busyRef = React.useRef(false);
  const seqRef = React.useRef(0);
  const activeProjectPathRef = React.useRef(activeProjectPath);
  activeProjectPathRef.current = activeProjectPath;

  const setBusySync = React.useCallback((next: boolean) => {
    busyRef.current = next;
    setBusy(next);
  }, []);

  const selectedEval = React.useMemo(
    () => evaluations.find((ev) => ev.case.case_id === selectedCaseId) ?? null,
    [evaluations, selectedCaseId],
  );

  const isDirty = React.useMemo(() => {
    if (!draftCase || !selectedEval) return false;
    return JSON.stringify(draftCase) !== JSON.stringify(selectedEval.case);
  }, [draftCase, selectedEval]);

  React.useEffect(() => {
    if (!open) {
      setBusySync(false);
      setConfirmDelete(false);
      setPendingSwitchCaseId(null);
      setPendingCloseConfirm(false);
      return;
    }
    const seq = ++seqRef.current;
    setBusySync(false);
    setLoading(true);
    setListLoaded(false);
    setNotice(null);
    setDocsMissingHint(false);
    setConfirmDelete(false);
    setPendingSwitchCaseId(null);
    setPendingCloseConfirm(false);
    setNewProjectPath(activeProjectPathRef.current ?? "");

    void (async () => {
      try {
        const res = await scan2planApi.listPilots();
        if (seq !== seqRef.current) return;
        setEvaluations(res.cases);
        setCohort(res.cohort);
        setListLoaded(true);
        const firstId = res.cases[0]?.case.case_id ?? null;
        setSelectedCaseId((prev) =>
          prev && res.cases.some((c) => c.case.case_id === prev) ? prev : firstId,
        );
      } catch (err) {
        if (seq !== seqRef.current) return;
        setEvaluations([]);
        setCohort(null);
        setSelectedCaseId(null);
        setDraftCase(null);
        setNotice({
          kind: "error",
          message: formatError(err, "Nie udało się wczytać listy przypadków pilotażowych."),
        });
      } finally {
        if (seq === seqRef.current) setLoading(false);
      }
    })();

    return () => {
      seqRef.current += 1;
      busyRef.current = false;
    };
  }, [open, reloadNonce, setBusySync]);

  React.useEffect(() => {
    setDraftCase(selectedEval ? selectedEval.case : null);
    setConfirmDelete(false);
  }, [selectedEval]);

  const upsertEvaluation = (ev: PilotCaseEvaluation, nextCohort?: PilotCohortSummary) => {
    setEvaluations((prev) => {
      const idx = prev.findIndex((item) => item.case.case_id === ev.case.case_id);
      if (idx >= 0) {
        const copy = [...prev];
        copy[idx] = ev;
        return copy;
      }
      return [...prev, ev];
    });
    if (nextCohort) setCohort(nextCohort);
  };

  const refreshCohort = async (seq: number) => {
    const res = await scan2planApi.listPilots();
    if (seq !== seqRef.current) return;
    setEvaluations(res.cases);
    setCohort(res.cohort);
  };

  const handleCreate = async () => {
    if (busyRef.current || !listLoaded) return;
    const title = newTitle.trim();
    if (!title) {
      setNotice({ kind: "error", message: "Tytuł przypadku pilotażowego nie może być pusty." });
      return;
    }
    const cid = newCaseId.trim() ? slugifyId(newCaseId) : slugifyId(title);
    const seq = seqRef.current;
    setBusySync(true);
    setNotice(null);
    try {
      const created = await scan2planApi.createPilot({
        case_id: cid,
        title,
        capture_method: newMethod,
        equipment: ["laser_rangefinder", "android_camera"],
        project_relative_path: newProjectPath || null,
        reference_relative_path: newRefPath || null,
      });
      if (seq !== seqRef.current) return;
      upsertEvaluation(created);
      setSelectedCaseId(created.case.case_id);
      setDraftCase(created.case);
      setNewCaseId("");
      setNewTitle("");
      await refreshCohort(seq);
      if (seq !== seqRef.current) return;
      setNotice({ kind: "success", message: `Utworzono przypadek pilotażowy „${created.case.title}”.` });
      onNotice?.("success", `Utworzono pilotaż „${created.case.title}”.`);
    } catch (err) {
      if (seq !== seqRef.current) return;
      setNotice({ kind: "error", message: formatError(err, "Nie udało się utworzyć przypadku.") });
    } finally {
      if (seq === seqRef.current) setBusySync(false);
    }
  };

  const persistCase = async (nextCase: PilotCase, successMsg: string): Promise<boolean> => {
    if (busyRef.current || !listLoaded) return false;
    const seq = seqRef.current;
    setBusySync(true);
    setNotice(null);
    try {
      const updated = await scan2planApi.updatePilot(nextCase.case_id, nextCase);
      if (seq !== seqRef.current) return false;
      upsertEvaluation(updated);
      setDraftCase(updated.case);
      await refreshCohort(seq);
      if (seq !== seqRef.current) return false;
      setNotice({ kind: "success", message: successMsg });
      return true;
    } catch (err) {
      if (seq !== seqRef.current) return false;
      setNotice({ kind: "error", message: formatError(err, "Nie udało się zapisać zmian pilotażu.") });
      return false;
    } finally {
      if (seq === seqRef.current) setBusySync(false);
    }
  };

  const handleDelete = async () => {
    if (busyRef.current || !draftCase) return;
    const targetId = draftCase.case_id;
    const seq = seqRef.current;
    setBusySync(true);
    setNotice(null);
    setConfirmDelete(false);
    try {
      await scan2planApi.deletePilot(targetId);
      if (seq !== seqRef.current) return;
      const res = await scan2planApi.listPilots();
      if (seq !== seqRef.current) return;
      setEvaluations(res.cases);
      setCohort(res.cohort);
      setSelectedCaseId(res.cases[0]?.case.case_id ?? null);
      setNotice({ kind: "success", message: `Usunięto przypadek „${targetId}” (plik Apartment nietknięty).` });
    } catch (err) {
      if (seq !== seqRef.current) return;
      setNotice({ kind: "error", message: formatError(err, "Nie udało się usunąć przypadku.") });
    } finally {
      if (seq === seqRef.current) setBusySync(false);
    }
  };

  const handleEvaluateModel = async () => {
    if (busyRef.current || !draftCase || !listLoaded) return;
    const seq = seqRef.current;
    setBusySync(true);
    setNotice(null);
    try {
      const updated = await scan2planApi.updatePilot(draftCase.case_id, draftCase);
      if (seq !== seqRef.current) return;
      const evaluated = await scan2planApi.evaluatePilot(updated.case.case_id, {
        project_relative_path: updated.case.project_relative_path,
        reference_relative_path: updated.case.reference_relative_path,
      });
      if (seq !== seqRef.current) return;
      upsertEvaluation(evaluated);
      setDraftCase(evaluated.case);
      await refreshCohort(seq);
      if (seq !== seqRef.current) return;
      setNotice({ kind: "success", message: "Przeliczono porównanie dokładności." });
    } catch (err) {
      if (seq !== seqRef.current) return;
      setNotice({ kind: "error", message: formatError(err, "Nie udało się ocenić dokładności modelu.") });
    } finally {
      if (seq === seqRef.current) setBusySync(false);
    }
  };

  const handleAddSample = async () => {
    if (busyRef.current || !listLoaded || !draftCase) return;
    const label = sampleLabel.trim();
    const refM = parseDecimalInput(sampleRefM);
    const measM = parseDecimalInput(sampleMeasM);
    if (!label || refM === null || refM <= 0 || measM === null || measM <= 0) {
      setNotice({
        kind: "error",
        message: "Podaj opis próbki oraz dodatnie długości referencyjną i zmierzoną [m].",
      });
      return;
    }
    const sampleId = `s_${Date.now().toString(36)}_${draftCase.control_samples.length + 1}`;
    const nextCase: PilotCase = {
      ...draftCase,
      control_samples: [
        ...draftCase.control_samples,
        {
          sample_id: sampleId,
          label,
          element_id: sampleElId.trim() || null,
          reference_m: refM,
          measured_m: measM,
          source: "laser_measurement",
          note: null,
        },
      ],
    };
    const ok = await persistCase(nextCase, "Dodano próbkę kontrolną.");
    if (ok) {
      setSampleLabel("");
      setSampleRefM("");
      setSampleMeasM("");
      setSampleElId("");
    }
  };

  const handleAddTime = async () => {
    if (busyRef.current || !listLoaded || !draftCase) return;
    const actual = parseDecimalInput(timeActual);
    if (actual === null || actual <= 0) {
      setNotice({ kind: "error", message: "Podaj dodatni czas rzeczywisty [min]." });
      return;
    }
    let baseline: number | null = null;
    if (timeBaseline.trim() !== "") {
      const parsed = parseDecimalInput(timeBaseline);
      if (parsed === null || parsed <= 0) {
        setNotice({ kind: "error", message: "Czas bazowy [min] musi być dodatni lub pusty." });
        return;
      }
      if (!timeBaselineSource.trim()) {
        setNotice({
          kind: "error",
          message: "Podanie czasu bazowego wymaga wpisania jego źródła (np. pomiar taśmą).",
        });
        return;
      }
      baseline = parsed;
    }
    const entryId = `t_${Date.now().toString(36)}_${draftCase.time_entries.length + 1}`;
    const nextCase: PilotCase = {
      ...draftCase,
      time_entries: [
        ...draftCase.time_entries,
        {
          entry_id: entryId,
          phase: timePhase,
          actor_role: timeRole,
          actual_minutes: actual,
          baseline_minutes: baseline,
          baseline_source: timeBaselineSource.trim() || null,
          note: null,
          recorded_at_utc: new Date().toISOString(),
        },
      ],
    };
    const ok = await persistCase(nextCase, "Dodano wpis czasu pracy.");
    if (ok) {
      setTimeActual("");
      setTimeBaseline("");
      setTimeBaselineSource("");
    }
  };

  const handleAddFeedback = async () => {
    if (busyRef.current || !listLoaded || !draftCase) return;
    const area = fbArea.trim();
    const message = fbMessage.trim();
    if (!area || !message) {
      setNotice({ kind: "error", message: "Podaj obszar i treść uwagi." });
      return;
    }
    const fbId = `f_${Date.now().toString(36)}_${draftCase.feedback.length + 1}`;
    const nextCase: PilotCase = {
      ...draftCase,
      feedback: [
        ...draftCase.feedback,
        {
          feedback_id: fbId,
          actor_role: fbRole,
          severity: fbSeverity,
          area,
          message_pl: message,
          element_id: null,
          created_at_utc: new Date().toISOString(),
        },
      ],
    };
    const ok = await persistCase(nextCase, "Dodano uwagę uczestnika pilotażu.");
    if (ok) {
      setFbArea("");
      setFbMessage("");
    }
  };

  const handleRequestOpenChange = (nextOpen: boolean) => {
    if (!nextOpen && isDirty) {
      setPendingCloseConfirm(true);
      return;
    }
    onOpenChange(nextOpen);
  };

  const handleSelectCase = (nextId: string | null) => {
    if (nextId === selectedCaseId) return;
    if (isDirty) {
      setPendingSwitchCaseId(nextId);
      return;
    }
    setSelectedCaseId(nextId);
  };

  const handleExport = async (format: PilotExportFormat, scope: "cohort" | "single") => {
    if (busyRef.current || !listLoaded) return;
    if (scope === "single" && !draftCase) return;
    const seq = seqRef.current;
    setBusySync(true);
    setNotice(null);
    if (format !== "xlsx") setDocsMissingHint(false);
    try {
      const { blob, filename } =
        scope === "single" && draftCase
          ? await scan2planApi.exportSinglePilot(draftCase.case_id, { format })
          : await scan2planApi.exportPilotCohort({ format });
      if (seq !== seqRef.current) return;
      triggerBlobDownload(blob, filename);
      setNotice({ kind: "success", message: `Wyeksportowano i zweryfikowano raport „${filename}”.` });
    } catch (err) {
      if (seq !== seqRef.current) return;
      if (err instanceof ApiError && (err.status === 501 || err.code === "DOCS_DEPENDENCY_MISSING")) {
        setDocsMissingHint(true);
        setNotice({
          kind: "warning",
          message:
            "Eksport XLSX wymaga opcjonalnej grupy .[docs] (openpyxl). Eksport PDF, CSV i JSON działa bez niej.",
        });
      } else {
        setNotice({ kind: "error", message: formatError(err, "Nie udało się wyeksportować raportu.") });
      }
    } finally {
      if (seq === seqRef.current) setBusySync(false);
    }
  };

  const tabItems: TabItem<PilotTabId>[] = [
    { id: "cases", label: "Przypadki i checklista" },
    {
      id: "accuracy",
      label: "Dokładność pomiaru",
      badge: draftCase ? draftCase.control_samples.length : undefined,
    },
    {
      id: "time",
      label: "Czas i oszczędności",
      badge: draftCase ? draftCase.time_entries.length : undefined,
    },
    {
      id: "feedback",
      label: "Uwagi i raport",
      badge: selectedEval?.feedback_summary.blocker_count || undefined,
      badgeVariant: "danger",
    },
  ];

  const toggleEquipment = (kind: EquipmentKind) => {
    if (!draftCase) return;
    const has = draftCase.equipment.includes(kind);
    const nextEq = has
      ? draftCase.equipment.filter((k) => k !== kind)
      : [...draftCase.equipment, kind];
    setDraftCase({ ...draftCase, equipment: nextEq });
  };

  return (
    <Dialog
      open={open}
      onOpenChange={handleRequestOpenChange}
      disableDismiss={busy}
      title="Pilotaż mieszkań (Business Pilot v1.0)"
      description={PILOT_DRAFT_NOTICE_PL}
      className="flex max-h-[90vh] max-w-6xl flex-col"
      bodyClassName="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-950">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="danger">{PILOT_DRAFT_NOTICE_PL}</Badge>
          <span className="font-medium">
            Progi informacyjne: ±{formatPlNumber(draftCase?.tolerances.length_tolerance_mm ?? 20, 1)} mm, ±
            {formatPlNumber(draftCase?.tolerances.area_tolerance_pct ?? 1, 1)}% pow. (nie norma prawna)
          </span>
          {isDirty && <Badge variant="warning">Niezapisane zmiany</Badge>}
        </div>
        <span>{PILOT_DISCLAIMER_PL}</span>
      </div>

      {(pendingCloseConfirm || pendingSwitchCaseId !== null) && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-400 bg-amber-100 px-3 py-2 text-xs text-amber-950"
        >
          <span>Masz niezapisane zmiany w przypadku pilotażowym. Odrzucić je?</span>
          <div className="flex items-center gap-1.5">
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                setPendingCloseConfirm(false);
                setPendingSwitchCaseId(null);
              }}
            >
              Anuluj
            </Button>
            <Button
              variant="default"
              size="sm"
              data-testid="pilot-discard-confirm-btn"
              onClick={() => {
                if (pendingCloseConfirm) {
                  setPendingCloseConfirm(false);
                  onOpenChange(false);
                } else {
                  const target = pendingSwitchCaseId;
                  setPendingSwitchCaseId(null);
                  setSelectedCaseId(target);
                }
              }}
            >
              Odrzuć zmiany
            </Button>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-slate-50 px-3 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="pilot-case-select" className="text-[11px] font-medium text-slate-700">
            Przypadek pilotażowy:
          </label>
          <Select
            id="pilot-case-select"
            className="w-64"
            value={selectedCaseId ?? ""}
            disabled={busy || loading || !listLoaded}
            onChange={(e) => handleSelectCase(e.target.value || null)}
          >
            {evaluations.length === 0 ? (
              <option value="">— brak przypadków —</option>
            ) : (
              evaluations.map((ev) => (
                <option key={ev.case.case_id} value={ev.case.case_id}>
                  {ev.case.title} ({ev.case.case_id})
                </option>
              ))
            )}
          </Select>
          {draftCase && (
            <>
              <Button
                variant="secondary"
                size="sm"
                disabled={busy || !listLoaded}
                data-testid="pilot-save-btn"
                onClick={() => void persistCase(draftCase, "Zapisano zmiany przypadku pilotażowego.")}
              >
                <Save className="h-3.5 w-3.5" />
                Zapisz przypadek
              </Button>
              {confirmDelete ? (
                <div className="flex items-center gap-1">
                  <Button
                    variant="default"
                    size="sm"
                    disabled={busy || !listLoaded}
                    data-testid="pilot-delete-confirm-btn"
                    onClick={() => void handleDelete()}
                  >
                    Potwierdź usunięcie
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy}
                    onClick={() => setConfirmDelete(false)}
                  >
                    Anuluj
                  </Button>
                </div>
              ) : (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy || !listLoaded}
                  data-testid="pilot-delete-btn"
                  onClick={() => setConfirmDelete(true)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Usuń
                </Button>
              )}
            </>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            variant="default"
            size="sm"
            disabled={busy || !listLoaded}
            data-testid="pilot-export-pdf-btn"
            onClick={() => void handleExport("pdf", "cohort")}
          >
            <Download className="h-3.5 w-3.5" />
            Raport PDF
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || !listLoaded}
            data-testid="pilot-export-csv-btn"
            onClick={() => void handleExport("csv", "cohort")}
          >
            <Download className="h-3.5 w-3.5" />
            CSV
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || !listLoaded}
            data-testid="pilot-export-json-btn"
            onClick={() => void handleExport("json", "cohort")}
          >
            <Download className="h-3.5 w-3.5" />
            JSON
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || !listLoaded}
            data-testid="pilot-export-xlsx-btn"
            onClick={() => void handleExport("xlsx", "cohort")}
          >
            <Download className="h-3.5 w-3.5" />
            XLSX
          </Button>
        </div>
      </div>

      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={
            notice.kind === "error"
              ? "flex items-start gap-2 rounded border border-red-300 bg-red-50 px-3 py-1.5 text-xs text-red-900"
              : notice.kind === "warning"
                ? "flex items-start gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs text-amber-950"
                : "flex items-start gap-2 rounded border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs text-emerald-900"
          }
        >
          {notice.kind === "error" ? (
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : notice.kind === "warning" ? (
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : (
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          )}
          <div className="space-y-0.5">
            <div>{notice.message}</div>
            {docsMissingHint && (
              <div className="font-mono text-[11px] text-amber-900">
                Instalacja opcjonalna: pip install -e ".[docs]"
              </div>
            )}
          </div>
        </div>
      )}

      <div className="border-b border-slate-200">
        <Tabs items={tabItems} value={tab} onValueChange={setTab} disabled={busy || !listLoaded} />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto pr-1">
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-600">
            <RefreshCw className="h-4 w-4 animate-spin" />
            Wczytywanie przypadków pilotażowych…
          </div>
        ) : !listLoaded ? (
          <div className="flex flex-col items-center justify-center gap-3 rounded border border-red-200 bg-red-50/50 px-4 py-10 text-center text-xs text-slate-700">
            <p className="max-w-md">
              Nie udało się wczytać danych pilotażu. Zapis i eksport zostały zablokowane, aby
              chronić istniejące pliki sidecar w <code>pilots/</code>.
            </p>
            <Button
              variant="secondary"
              size="sm"
              data-testid="pilot-retry-load-btn"
              onClick={() => setReloadNonce((n) => n + 1)}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Ponów wczytanie
            </Button>
          </div>
        ) : tab === "cases" ? (
          <div className="space-y-4">
            <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
              <h3 className="text-xs font-semibold text-slate-900">Nowy przypadek pilotażowy</h3>
              <div className="grid grid-cols-1 gap-2 md:grid-cols-5">
                <Input
                  placeholder="Tytuł mieszkania (np. Kamienica 42m²)"
                  aria-label="Tytuł przypadku"
                  data-testid="pilot-new-title-input"
                  value={newTitle}
                  onChange={(e) => setNewTitle(e.target.value)}
                />
                <Input
                  placeholder="ID (opcjonalnie)"
                  aria-label="ID przypadku"
                  value={newCaseId}
                  onChange={(e) => setNewCaseId(e.target.value)}
                />
                <Select
                  aria-label="Metoda pozyskania"
                  value={newMethod}
                  onChange={(e) => setNewMethod(e.target.value as CaptureMethod)}
                >
                  {(Object.keys(CAPTURE_METHOD_LABELS) as CaptureMethod[]).map((k) => (
                    <option key={k} value={k}>
                      {CAPTURE_METHOD_LABELS[k]}
                    </option>
                  ))}
                </Select>
                <Select
                  aria-label="Model pilotażowy"
                  value={newProjectPath}
                  onChange={(e) => setNewProjectPath(e.target.value)}
                >
                  <option value="">— bez powiązanego projektu —</option>
                  {projects.map((p) => (
                    <option key={p.relative_path} value={p.relative_path}>
                      {p.relative_path}
                    </option>
                  ))}
                </Select>
                <Button
                  variant="default"
                  size="sm"
                  disabled={busy}
                  data-testid="pilot-create-btn"
                  onClick={() => void handleCreate()}
                >
                  <Plus className="h-3.5 w-3.5" />
                  Utwórz
                </Button>
              </div>
              <div className="flex items-center gap-2 text-[11px]">
                <label htmlFor="pilot-new-ref" className="text-slate-600">
                  Model referencyjny (opcjonalnie):
                </label>
                <Select
                  id="pilot-new-ref"
                  className="w-64"
                  value={newRefPath}
                  onChange={(e) => setNewRefPath(e.target.value)}
                >
                  <option value="">— brak —</option>
                  {projects.map((p) => (
                    <option key={p.relative_path} value={p.relative_path}>
                      {p.relative_path}
                    </option>
                  ))}
                </Select>
              </div>
            </section>

            {draftCase ? (
              <section className="space-y-3 rounded border border-slate-200 bg-white p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <ClipboardCheck className="h-4 w-4 text-blue-600" />
                    <h3 className="text-xs font-semibold text-slate-900">
                      {draftCase.title} — status i checklista terenowa
                    </h3>
                  </div>
                  <Select
                    aria-label="Status przypadku"
                    className="w-40"
                    value={draftCase.status}
                    onChange={(e) =>
                      setDraftCase({ ...draftCase, status: e.target.value as PilotStatus })
                    }
                  >
                    {(Object.keys(PILOT_STATUS_LABELS) as PilotStatus[]).map((k) => (
                      <option key={k} value={k}>
                        {PILOT_STATUS_LABELS[k]}
                      </option>
                    ))}
                  </Select>
                </div>

                <div className="flex flex-wrap gap-2 text-[11px]">
                  {(Object.keys(EQUIPMENT_LABELS) as EquipmentKind[]).map((eq) => (
                    <label key={eq} className="flex items-center gap-1 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={draftCase.equipment.includes(eq)}
                        onChange={() => toggleEquipment(eq)}
                      />
                      {EQUIPMENT_LABELS[eq]}
                    </label>
                  ))}
                </div>

                <table className="w-full border-collapse text-left text-[11px]">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50">
                      <th className="px-2 py-1.5 font-semibold">Kategoria</th>
                      <th className="px-2 py-1.5 font-semibold">Punkt kontrolny</th>
                      <th className="px-2 py-1.5 font-semibold w-40">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {draftCase.checklist.map((item) => (
                      <tr key={item.item_id} className="border-b border-slate-100">
                        <td className="px-2 py-1.5 text-slate-600">{item.category}</td>
                        <td className="px-2 py-1.5 text-slate-900">{item.label_pl}</td>
                        <td className="px-2 py-1.5">
                          <Select
                            className="h-7 text-[11px]"
                            aria-label={`Status dla ${item.item_id}`}
                            value={item.status}
                            onChange={(e) => {
                              const nextStatus = e.target.value as ChecklistStatus;
                              setDraftCase({
                                ...draftCase,
                                checklist: draftCase.checklist.map((ci) =>
                                  ci.item_id === item.item_id
                                    ? { ...ci, status: nextStatus, updated_at_utc: new Date().toISOString() }
                                    : ci,
                                ),
                              });
                            }}
                          >
                            {(Object.keys(CHECKLIST_STATUS_LABELS) as ChecklistStatus[]).map((k) => (
                              <option key={k} value={k}>
                                {CHECKLIST_STATUS_LABELS[k]}
                              </option>
                            ))}
                          </Select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            ) : (
              <p className="py-6 text-center text-xs text-slate-500">
                Utwórz pierwszy przypadek pilotażowy powyżej, aby rozpocząć zbieranie pomiarów i uwag.
              </p>
            )}
          </div>
        ) : tab === "accuracy" ? (
          draftCase && selectedEval ? (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                <KpiCard label="Próbki kontrolne (n)" value={String(selectedEval.control_accuracy.sample_count)} />
                <KpiCard label="MAE długości" value={fmtOpt(selectedEval.control_accuracy.mae_mm, 1, "mm")} />
                <KpiCard label="Max |błąd| długości" value={fmtOpt(selectedEval.control_accuracy.max_abs_error_mm, 1, "mm")} />
                <KpiCard
                  label="MAE pow. (vs ref)"
                  value={fmtOpt(selectedEval.model_accuracy?.area_mae_m2 ?? null, 3, "m²")}
                />
              </div>

              <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold text-slate-900">
                    Porównanie modeli Apartment (referencja vs pilotaż)
                  </h3>
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy}
                    data-testid="pilot-evaluate-btn"
                    onClick={() => void handleEvaluateModel()}
                  >
                    Przelicz porównanie
                  </Button>
                </div>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                  <Select
                    aria-label="Przypisany model pilotażowy"
                    value={draftCase.project_relative_path ?? ""}
                    onChange={(e) =>
                      setDraftCase({ ...draftCase, project_relative_path: e.target.value || null })
                    }
                  >
                    <option value="">— model pilotażowy —</option>
                    {projects.map((p) => (
                      <option key={p.relative_path} value={p.relative_path}>
                        {p.relative_path}
                      </option>
                    ))}
                  </Select>
                  <Select
                    aria-label="Przypisany model referencyjny"
                    value={draftCase.reference_relative_path ?? ""}
                    onChange={(e) =>
                      setDraftCase({ ...draftCase, reference_relative_path: e.target.value || null })
                    }
                  >
                    <option value="">— model referencyjny —</option>
                    {projects.map((p) => (
                      <option key={p.relative_path} value={p.relative_path}>
                        {p.relative_path}
                      </option>
                    ))}
                  </Select>
                </div>
                {selectedEval.model_accuracy ? (
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50">
                        <th className="px-2 py-1">Pomieszczenie</th>
                        <th className="px-2 py-1">Ref [m²]</th>
                        <th className="px-2 py-1">Pilot [m²]</th>
                        <th className="px-2 py-1">Δ [m²] / [%]</th>
                        <th className="px-2 py-1">Δ wys. [mm]</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedEval.model_accuracy.rooms.map((rm) => (
                        <tr key={rm.diff_id} className="border-b border-slate-100">
                          <td className="px-2 py-1">{rm.room_name}</td>
                          <td className="px-2 py-1">{fmtOpt(rm.ref_area_m2, 3)}</td>
                          <td className="px-2 py-1">{fmtOpt(rm.pilot_area_m2, 3)}</td>
                          <td className="px-2 py-1">
                            {fmtOpt(rm.delta_area_m2, 3)} / {fmtOpt(rm.delta_area_pct, 2, "%")}
                          </td>
                          <td className="px-2 py-1">{fmtOpt(rm.delta_height_mm, 1)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="text-[11px] text-slate-500">
                    brak danych — wybierz oba pliki JSON i kliknij „Przelicz porównanie”.
                  </p>
                )}
              </section>

              <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
                <h3 className="text-xs font-semibold text-slate-900">
                  Próbki kontrolne (dalmierz / taśma)
                </h3>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-5">
                  <Input
                    placeholder="Opis (np. Przekątna salonu)"
                    aria-label="Opis próbki"
                    value={sampleLabel}
                    onChange={(e) => setSampleLabel(e.target.value)}
                  />
                  <Input
                    inputMode="decimal"
                    placeholder="Referencja [m]"
                    aria-label="Długość referencyjna"
                    data-testid="pilot-sample-ref-input"
                    value={sampleRefM}
                    onChange={(e) => setSampleRefM(e.target.value)}
                  />
                  <Input
                    inputMode="decimal"
                    placeholder="Pomiar [m]"
                    aria-label="Długość zmierzona"
                    data-testid="pilot-sample-meas-input"
                    value={sampleMeasM}
                    onChange={(e) => setSampleMeasM(e.target.value)}
                  />
                  <Input
                    placeholder="ID elementu (opc.)"
                    aria-label="ID elementu próbki"
                    value={sampleElId}
                    onChange={(e) => setSampleElId(e.target.value)}
                  />
                  <Button
                    variant="default"
                    size="sm"
                    disabled={busy}
                    data-testid="pilot-add-sample-btn"
                    onClick={() => void handleAddSample()}
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Dodaj próbkę
                  </Button>
                </div>
                {selectedEval.control_accuracy.samples.length > 0 && (
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50">
                        <th className="px-2 py-1">Opis</th>
                        <th className="px-2 py-1">Ref [m]</th>
                        <th className="px-2 py-1">Pomiar [m]</th>
                        <th className="px-2 py-1">Błąd [mm]</th>
                        <th className="px-2 py-1">Status</th>
                        <th className="px-2 py-1 w-10">Usuń</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedEval.control_accuracy.samples.map((s) => (
                        <tr key={s.sample_id} className="border-b border-slate-100">
                          <td className="px-2 py-1">{s.label}</td>
                          <td className="px-2 py-1">{fmtOpt(s.reference_m, 3)}</td>
                          <td className="px-2 py-1">{fmtOpt(s.measured_m, 3)}</td>
                          <td className="px-2 py-1">{fmtOpt(s.error_mm, 1)}</td>
                          <td className="px-2 py-1">
                            <Badge variant={s.within_tolerance ? "success" : "danger"}>
                              {s.within_tolerance ? "W tolerancji info." : "Przekroczenie"}
                            </Badge>
                          </td>
                          <td className="px-2 py-1">
                            <Button
                              variant="secondary"
                              size="icon"
                              aria-label={`Usuń próbkę ${s.label}`}
                              disabled={busy}
                              onClick={() =>
                                void persistCase(
                                  {
                                    ...draftCase,
                                    control_samples: draftCase.control_samples.filter(
                                      (row) => row.sample_id !== s.sample_id,
                                    ),
                                  },
                                  "Usunięto próbkę kontrolną.",
                                )
                              }
                            >
                              <Trash2 className="h-3 w-3" />
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            </div>
          ) : (
            <p className="py-6 text-center text-xs text-slate-500">Wybierz lub utwórz przypadek pilotażowy.</p>
          )
        ) : tab === "time" ? (
          draftCase && selectedEval ? (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                <KpiCard
                  label="Czas rzeczywisty"
                  value={fmtOpt(selectedEval.time_summary.total_actual_minutes, 1, "min")}
                />
                <KpiCard
                  label="Pokrycie bazą"
                  value={`${selectedEval.time_summary.baseline_coverage_count}/${selectedEval.time_summary.total_entry_count}`}
                />
                <KpiCard
                  label="Oszczędność (parowane)"
                  value={fmtOpt(selectedEval.time_summary.total_saved_minutes, 1, "min")}
                />
                <KpiCard
                  label="Oszczędność [%]"
                  value={fmtOpt(selectedEval.time_summary.total_saved_pct, 1, "%")}
                />
              </div>

              <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
                <h3 className="text-xs font-semibold text-slate-900">Dodaj wpis czasu pracy</h3>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-6">
                  <Select
                    aria-label="Faza"
                    value={timePhase}
                    onChange={(e) => setTimePhase(e.target.value as TimePhase)}
                  >
                    {(Object.keys(TIME_PHASE_LABELS) as TimePhase[]).map((k) => (
                      <option key={k} value={k}>
                        {TIME_PHASE_LABELS[k]}
                      </option>
                    ))}
                  </Select>
                  <Select
                    aria-label="Rola czasu"
                    value={timeRole}
                    onChange={(e) => setTimeRole(e.target.value as ParticipantRole)}
                  >
                    {(Object.keys(PARTICIPANT_ROLE_LABELS) as ParticipantRole[]).map((k) => (
                      <option key={k} value={k}>
                        {PARTICIPANT_ROLE_LABELS[k]}
                      </option>
                    ))}
                  </Select>
                  <Input
                    inputMode="decimal"
                    placeholder="Czas [min]"
                    aria-label="Czas rzeczywisty"
                    data-testid="pilot-time-actual-input"
                    value={timeActual}
                    onChange={(e) => setTimeActual(e.target.value)}
                  />
                  <Input
                    inputMode="decimal"
                    placeholder="Baza [min] (opc.)"
                    aria-label="Czas bazowy"
                    data-testid="pilot-time-base-input"
                    value={timeBaseline}
                    onChange={(e) => setTimeBaseline(e.target.value)}
                  />
                  <Input
                    placeholder="Źródło bazy"
                    aria-label="Źródło czasu bazowego"
                    value={timeBaselineSource}
                    onChange={(e) => setTimeBaselineSource(e.target.value)}
                  />
                  <Button
                    variant="default"
                    size="sm"
                    disabled={busy}
                    data-testid="pilot-add-time-btn"
                    onClick={() => void handleAddTime()}
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Dodaj czas
                  </Button>
                </div>
                <p className="text-[11px] text-slate-600">{selectedEval.time_summary.note_pl}</p>
                {draftCase.time_entries.length > 0 && (
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50">
                        <th className="px-2 py-1">Faza</th>
                        <th className="px-2 py-1">Rola</th>
                        <th className="px-2 py-1">Czas [min]</th>
                        <th className="px-2 py-1">Baza [min]</th>
                        <th className="px-2 py-1">Źródło bazy</th>
                        <th className="px-2 py-1 w-10">Usuń</th>
                      </tr>
                    </thead>
                    <tbody>
                      {draftCase.time_entries.map((te) => (
                        <tr key={te.entry_id} className="border-b border-slate-100">
                          <td className="px-2 py-1">{TIME_PHASE_LABELS[te.phase]}</td>
                          <td className="px-2 py-1">{PARTICIPANT_ROLE_LABELS[te.actor_role]}</td>
                          <td className="px-2 py-1">{fmtOpt(te.actual_minutes, 1)}</td>
                          <td className="px-2 py-1">{fmtOpt(te.baseline_minutes, 1)}</td>
                          <td className="px-2 py-1">{te.baseline_source ?? "brak danych"}</td>
                          <td className="px-2 py-1">
                            <Button
                              variant="secondary"
                              size="icon"
                              aria-label={`Usuń wpis czasu ${te.entry_id}`}
                              disabled={busy}
                              onClick={() =>
                                void persistCase(
                                  {
                                    ...draftCase,
                                    time_entries: draftCase.time_entries.filter(
                                      (row) => row.entry_id !== te.entry_id,
                                    ),
                                  },
                                  "Usunięto wpis czasu pracy.",
                                )
                              }
                            >
                              <Trash2 className="h-3 w-3" />
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            </div>
          ) : (
            <p className="py-6 text-center text-xs text-slate-500">Wybierz lub utwórz przypadek pilotażowy.</p>
          )
        ) : (
          <div className="space-y-4">
            {cohort && (
              <div className="grid grid-cols-2 gap-2 md:grid-cols-5">
                <KpiCard label="Mieszkania" value={String(cohort.case_count)} />
                <KpiCard label="Gotowe (info.)" value={String(cohort.ready_for_rollout_review_count)} />
                <KpiCard label="Ważone MAE" value={fmtOpt(cohort.control_mae_mm, 1, "mm")} />
                <KpiCard label="Oszcz. (parowane)" value={fmtOpt(cohort.paired_saved_pct, 1, "%")} />
                <KpiCard label="BLOCKER / HIGH" value={`${cohort.total_blocker_count} / ${cohort.total_high_count}`} />
              </div>
            )}

            {draftCase && selectedEval ? (
              <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
                <h3 className="text-xs font-semibold text-slate-900">
                  Uwagi architekta / inspektora / operatora
                </h3>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-5">
                  <Select
                    aria-label="Rola uwagi"
                    value={fbRole}
                    onChange={(e) => setFbRole(e.target.value as ParticipantRole)}
                  >
                    {(Object.keys(PARTICIPANT_ROLE_LABELS) as ParticipantRole[]).map((k) => (
                      <option key={k} value={k}>
                        {PARTICIPANT_ROLE_LABELS[k]}
                      </option>
                    ))}
                  </Select>
                  <Select
                    aria-label="Ważność uwagi"
                    value={fbSeverity}
                    onChange={(e) => setFbSeverity(e.target.value as FeedbackSeverity)}
                  >
                    {(Object.keys(FEEDBACK_SEVERITY_LABELS) as FeedbackSeverity[]).map((k) => (
                      <option key={k} value={k}>
                        {FEEDBACK_SEVERITY_LABELS[k]}
                      </option>
                    ))}
                  </Select>
                  <Input
                    placeholder="Obszar (np. Przedmiar / DXF)"
                    aria-label="Obszar uwagi"
                    value={fbArea}
                    onChange={(e) => setFbArea(e.target.value)}
                  />
                  <Input
                    placeholder="Treść uwagi"
                    aria-label="Treść uwagi"
                    data-testid="pilot-fb-message-input"
                    value={fbMessage}
                    onChange={(e) => setFbMessage(e.target.value)}
                  />
                  <Button
                    variant="default"
                    size="sm"
                    disabled={busy}
                    data-testid="pilot-add-fb-btn"
                    onClick={() => void handleAddFeedback()}
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Dodaj uwagę
                  </Button>
                </div>
                {draftCase.feedback.length > 0 && (
                  <ul className="space-y-1.5 pt-1 text-[11px]">
                    {draftCase.feedback.map((fb) => (
                      <li
                        key={fb.feedback_id}
                        className="flex items-start justify-between gap-2 rounded border border-slate-100 bg-slate-50 px-2 py-1.5"
                      >
                        <div>
                          <Badge
                            variant={
                              fb.severity === "BLOCKER" || fb.severity === "HIGH"
                                ? "danger"
                                : fb.severity === "PRAISE"
                                  ? "success"
                                  : "warning"
                            }
                          >
                            {FEEDBACK_SEVERITY_LABELS[fb.severity]}
                          </Badge>{" "}
                          <span className="font-medium">
                            {PARTICIPANT_ROLE_LABELS[fb.actor_role]} · {fb.area}:
                          </span>{" "}
                          {fb.message_pl}
                        </div>
                        <Button
                          variant="secondary"
                          size="icon"
                          aria-label={`Usuń uwagę ${fb.feedback_id}`}
                          disabled={busy}
                          onClick={() =>
                            void persistCase(
                              {
                                ...draftCase,
                                feedback: draftCase.feedback.filter(
                                  (row) => row.feedback_id !== fb.feedback_id,
                                ),
                              },
                              "Usunięto uwagę.",
                            )
                          }
                        >
                          <Trash2 className="h-3 w-3" />
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ) : (
              <p className="py-6 text-center text-xs text-slate-500">Wybierz lub utwórz przypadek pilotażowy.</p>
            )}
          </div>
        )}
      </div>
    </Dialog>
  );
}

function KpiCard({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-slate-200 bg-white px-3 py-2">
      <div className="text-[10px] font-medium text-slate-500">{label}</div>
      <div className="text-sm font-semibold text-slate-900">{value}</div>
    </div>
  );
}
