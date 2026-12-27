import { AlertTriangle, Download, GitCompare, Loader2 } from "lucide-react";
import * as React from "react";
import { DiffViewportSvg } from "@/components/DiffViewportSvg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { ApiError, scan2planApi, triggerBlobDownload } from "@/lib/api";
import {
  CHANGE_KIND_LABELS,
  DIFF_EXPORT_FORMAT_LABELS,
  DIFF_VIEW_LABELS,
  DIFF_WARNING_SEVERITY_LABELS,
  MATCH_METHOD_LABELS,
  OPENING_CHANGE_LABELS,
  STATE_LABELS,
  STRUCTURAL_TYPE_LABELS,
  changeKindBadgeVariant,
} from "@/lib/labels";
import { formatArea, formatMeters, formatPlNumber, formatSignedPlNumber, formatVolume, parseDecimalInput } from "@/lib/numbers";
import type {
  DiffCompareResponse,
  DiffExportFormat,
  DiffMode,
  DiffSourceRef,
  DiffViewMode,
  MetricDelta,
  ProjectSummary,
  SessionResponse,
  SnapshotRecord,
} from "@/types/api";

type DiffTabId = "summary" | "warnings" | "elements" | "export";

interface DiffPanelProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projects: ProjectSummary[];
  session: SessionResponse | null;
  snapshots: SnapshotRecord[];
  initialBaseline?: DiffSourceRef | null;
  initialTarget?: DiffSourceRef | null;
  onNotice?: (kind: "error" | "success", message: string) => void;
}

const DIFF_EXPORT_FORMATS: DiffExportFormat[] = [
  "json",
  "svg",
  "dxf",
  "pdf",
  "report_pdf",
  "xlsx",
  "docx",
  "zip",
];

function encodeSourceRef(ref: DiffSourceRef | null | undefined): string {
  if (!ref) return "";
  if (ref.kind === "file" && ref.relative_path) return `file:${ref.relative_path}`;
  if (ref.kind === "session" && ref.session_id) return `session:${ref.session_id}`;
  if (ref.kind === "snapshot" && ref.snapshot_id) return `snapshot:${ref.snapshot_id}`;
  return "";
}

function decodeSourceRef(encoded: string, sessionId: string | null): DiffSourceRef | null {
  if (!encoded) return null;
  if (encoded.startsWith("file:")) {
    return { kind: "file", relative_path: encoded.slice("file:".length) };
  }
  if (encoded.startsWith("session:")) {
    return { kind: "session", session_id: encoded.slice("session:".length) };
  }
  if (encoded.startsWith("snapshot:") && sessionId) {
    return {
      kind: "snapshot",
      session_id: sessionId,
      snapshot_id: encoded.slice("snapshot:".length),
    };
  }
  return null;
}

function MetricDeltaRow({
  label,
  metric,
  unit,
  formatter,
}: {
  label: string;
  metric: MetricDelta;
  unit: string;
  formatter: (val: number | null) => string;
}) {
  return (
    <tr className="border-t border-slate-100 first:border-t-0">
      <td className="px-2 py-1 text-slate-700">{label}</td>
      <td className="px-2 py-1 text-right text-slate-600">{formatter(metric.baseline)}</td>
      <td className="px-2 py-1 text-right text-slate-900 font-medium">{formatter(metric.target)}</td>
      <td className="px-2 py-1 text-right font-semibold text-blue-700">
        {metric.delta === null ? "brak danych" : `${formatSignedPlNumber(metric.delta, 2)} ${unit}`}
      </td>
    </tr>
  );
}

export function DiffPanel({
  open,
  onOpenChange,
  projects,
  session,
  snapshots,
  initialBaseline = null,
  initialTarget = null,
  onNotice,
}: DiffPanelProps) {
  const sessionId = session?.session_id ?? null;
  const [baselineKey, setBaselineKey] = React.useState("");
  const [targetKey, setTargetKey] = React.useState("");
  const [mode, setMode] = React.useState<DiffMode>("id_and_geometry");
  const [toleranceRaw, setToleranceRaw] = React.useState("0,01");
  const [viewMode, setViewMode] = React.useState<DiffViewMode>("combined");
  const [activeTab, setActiveTab] = React.useState<DiffTabId>("summary");
  const [selectedDiffId, setSelectedDiffId] = React.useState<string | null>(null);

  const [result, setResult] = React.useState<DiffCompareResponse | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const [exportFormat, setExportFormat] = React.useState<DiffExportFormat>("report_pdf");
  const [exportScale, setExportScale] = React.useState<string>("preview");
  const [exportPaper, setExportPaper] = React.useState<"A4" | "A3">("A4");
  const [includeDocs, setIncludeDocs] = React.useState(true);
  const [exporting, setExporting] = React.useState(false);
  const [exportError, setExportError] = React.useState<string | null>(null);

  const seqRef = React.useRef(0);

  const runCompare = React.useCallback(
    async (
      bKey: string,
      tKey: string,
      nextMode: DiffMode,
      nextTolRaw: string,
      nextView: DiffViewMode,
    ) => {
      const bRef = decodeSourceRef(bKey, sessionId);
      const tRef = decodeSourceRef(tKey, sessionId);
      if (!bRef || !tRef) {
        setError("Wybierz oba stany do porównania (bazowy i docelowy).");
        return;
      }
      const tol = parseDecimalInput(nextTolRaw);
      if (tol === null || tol <= 0) {
        setError("Tolerancja geometryczna musi być dodatnią liczbą (np. 0,01 m).");
        return;
      }
      const seq = ++seqRef.current;
      setLoading(true);
      setError(null);
      setExportError(null);
      try {
        const res = await scan2planApi.compareDiff({
          baseline: bRef,
          target: tRef,
          options: { mode: nextMode, tolerance_m: tol },
          include_scene: true,
          view_mode: nextView,
        });
        if (seq !== seqRef.current) return;
        setResult(res);
      } catch (err) {
        if (seq !== seqRef.current) return;
        setResult(null);
        if (err instanceof ApiError) {
          setError(`${err.message} [${err.code}]`);
        } else if (err instanceof Error) {
          setError(err.message);
        } else {
          setError("Nie udało się porównać wybranych stanów.");
        }
      } finally {
        if (seq === seqRef.current) setLoading(false);
      }
    },
    [sessionId],
  );

  // Initialize selections on dialog open; cancel in-flight requests on close so stale responses never appear.
  React.useEffect(() => {
    if (!open) {
      seqRef.current += 1;
      setLoading(false);
      return;
    }
    setError(null);
    setExportError(null);
    setSelectedDiffId(null);
    setActiveTab("summary");
    setResult(null);

    const defaultTarget =
      encodeSourceRef(initialTarget) ||
      (session ? `session:${session.session_id}` : projects[0] ? `file:${projects[0].relative_path}` : "");
    const latestSnap = snapshots[snapshots.length - 1];
    const otherProj = projects.find((p) => p.relative_path !== session?.relative_path);
    const defaultBase =
      encodeSourceRef(initialBaseline) ||
      (latestSnap
        ? `snapshot:${latestSnap.snapshot_id}`
        : otherProj
          ? `file:${otherProj.relative_path}`
          : projects[0]
            ? `file:${projects[0].relative_path}`
            : "");

    setBaselineKey(defaultBase);
    setTargetKey(defaultTarget);

    if (initialBaseline && initialTarget && defaultBase && defaultTarget) {
      void runCompare(defaultBase, defaultTarget, mode, toleranceRaw, viewMode);
    }
    return () => {
      seqRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialBaseline, initialTarget]);

  const invalidateResult = React.useCallback(() => {
    seqRef.current += 1;
    setLoading(false);
    setResult(null);
    setSelectedDiffId(null);
    setExportError(null);
  }, []);

  const handleViewModeChange = (nextView: DiffViewMode) => {
    setViewMode(nextView);
    if (result && baselineKey && targetKey) {
      void runCompare(baselineKey, targetKey, mode, toleranceRaw, nextView);
    }
  };

  const handleExport = async () => {
    const bRef = decodeSourceRef(baselineKey, sessionId);
    const tRef = decodeSourceRef(targetKey, sessionId);
    if (!bRef || !tRef) {
      setExportError("Wybierz prawidłowe źródła porównania (snapshot wymaga aktywnej sesji).");
      return;
    }
    if (!result || exporting) return;
    const tol = parseDecimalInput(toleranceRaw);
    if (tol === null || tol <= 0) {
      setExportError("Tolerancja geometryczna musi być dodatnią liczbą (np. 0,01 m).");
      return;
    }
    setExporting(true);
    setExportError(null);
    try {
      const scale =
        exportScale === "preview" ? null : (Number(exportScale) as 20 | 50 | 100);
      const artifact = await scan2planApi.exportDiffArtifact({
        baseline: bRef,
        target: tRef,
        options: { mode, tolerance_m: tol },
        format: exportFormat,
        view_mode: viewMode,
        scale: exportFormat === "pdf" || exportFormat === "zip" ? scale : null,
        paper:
          exportFormat === "pdf" || exportFormat === "report_pdf" || exportFormat === "zip"
            ? exportPaper
            : "A4",
        include_docs: exportFormat === "zip" ? includeDocs : true,
      });
      triggerBlobDownload(artifact.blob, artifact.filename);
      onNotice?.("success", `Wygenerowano i pobrano „${artifact.filename}”.`);
    } catch (err) {
      if (err instanceof ApiError) {
        const suffix =
          err.code === "DOCS_DEPENDENCY_MISSING"
            ? " Zainstaluj opcjonalną grupę .[docs] albo wyłącz DOCX/XLSX w paczce ZIP."
            : "";
        setExportError(`${err.message} [${err.code}]${suffix}`);
      } else if (err instanceof Error) {
        setExportError(err.message);
      } else {
        setExportError("Nie udało się wyeksportować dokumentu różnicowego.");
      }
    } finally {
      setExporting(false);
    }
  };

  const diff = result?.diff ?? null;
  const scene = result?.scene ?? null;

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={exporting}
      title="Porównanie stanów (inwentaryzacja różnicowa)"
      description="Deterministyczne porównanie archiwalnych, obserwowanych, projektowanych i powykonawczych modeli lokalu."
      className="flex h-[90vh] w-[96vw] max-w-[1280px] flex-col overflow-hidden"
      bodyClassName="flex min-h-0 flex-1 flex-col p-0 overflow-hidden"
    >
      {/* Controls Bar */}
      <div className="flex flex-wrap items-end gap-2 border-b border-slate-200 bg-slate-50 px-3 py-2 text-[11px]">
        <div className="min-w-[200px] flex-1 space-y-0.5">
          <label htmlFor="diff-baseline-select" className="font-medium text-slate-700">
            Stan bazowy
          </label>
          <Select
            id="diff-baseline-select"
            data-testid="diff-baseline-select"
            value={baselineKey}
            onChange={(e) => {
              setBaselineKey(e.target.value);
              invalidateResult();
            }}
          >
            <option value="">— wybierz stan bazowy —</option>
            {session && (
              <optgroup label="Bieżąca sesja">
                <option value={`session:${session.session_id}`}>
                  Sesja: {session.relative_path} (r{session.summary.current_revision})
                </option>
              </optgroup>
            )}
            {snapshots.length > 0 && (
              <optgroup label="Snapshoty bieżącego projektu">
                {snapshots.map((snap) => (
                  <option key={snap.snapshot_id} value={`snapshot:${snap.snapshot_id}`}>
                    Snapshot: {snap.label} (r{snap.revision}, {STATE_LABELS[snap.state] ?? snap.state})
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="Pliki w katalogu roboczym">
              {projects.map((p) => (
                <option key={p.relative_path} value={`file:${p.relative_path}`}>
                  {p.relative_path} ({STATE_LABELS[p.state] ?? p.state})
                </option>
              ))}
            </optgroup>
          </Select>
        </div>

        <div className="min-w-[200px] flex-1 space-y-0.5">
          <label htmlFor="diff-target-select" className="font-medium text-slate-700">
            Stan docelowy
          </label>
          <Select
            id="diff-target-select"
            data-testid="diff-target-select"
            value={targetKey}
            onChange={(e) => {
              setTargetKey(e.target.value);
              invalidateResult();
            }}
          >
            <option value="">— wybierz stan docelowy —</option>
            {session && (
              <optgroup label="Bieżąca sesja">
                <option value={`session:${session.session_id}`}>
                  Sesja: {session.relative_path} (r{session.summary.current_revision})
                </option>
              </optgroup>
            )}
            {snapshots.length > 0 && (
              <optgroup label="Snapshoty bieżącego projektu">
                {snapshots.map((snap) => (
                  <option key={snap.snapshot_id} value={`snapshot:${snap.snapshot_id}`}>
                    Snapshot: {snap.label} (r{snap.revision}, {STATE_LABELS[snap.state] ?? snap.state})
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="Pliki w katalogu roboczym">
              {projects.map((p) => (
                <option key={p.relative_path} value={`file:${p.relative_path}`}>
                  {p.relative_path} ({STATE_LABELS[p.state] ?? p.state})
                </option>
              ))}
            </optgroup>
          </Select>
        </div>

        <div className="w-[170px] space-y-0.5">
          <label htmlFor="diff-mode-select" className="font-medium text-slate-700">
            Tryb parowania
          </label>
          <Select
            id="diff-mode-select"
            data-testid="diff-mode-select"
            value={mode}
            onChange={(e) => {
              setMode(e.target.value as DiffMode);
              invalidateResult();
            }}
          >
            <option value="id_and_geometry">ID + geometria</option>
            <option value="id_only">Tylko po ID</option>
          </Select>
        </div>

        <div className="w-[90px] space-y-0.5">
          <label htmlFor="diff-tol-input" className="font-medium text-slate-700">
            Tolerancja [m]
          </label>
          <Input
            id="diff-tol-input"
            value={toleranceRaw}
            onChange={(e) => {
              setToleranceRaw(e.target.value);
              invalidateResult();
            }}
            className="h-8 text-xs tabular-nums"
          />
        </div>

        <Button
          variant="default"
          size="sm"
          data-testid="diff-compare-btn"
          disabled={loading || !baselineKey || !targetKey}
          onClick={() => void runCompare(baselineKey, targetKey, mode, toleranceRaw, viewMode)}
          className="h-8"
        >
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <GitCompare className="h-3.5 w-3.5" />}
          Porównaj
        </Button>

        <div className="flex items-center gap-1 rounded border border-slate-300 bg-white p-0.5">
          {(["demolition", "new_elements", "combined"] as DiffViewMode[]).map((vm) => (
            <button
              key={vm}
              type="button"
              aria-pressed={viewMode === vm}
              data-testid={`diff-view-${vm}`}
              onClick={() => handleViewModeChange(vm)}
              className={`rounded px-2 py-1 text-[10px] font-semibold cursor-pointer ${
                viewMode === vm
                  ? "bg-slate-900 text-white"
                  : "text-slate-600 hover:bg-slate-100"
              }`}
            >
              {vm === "demolition" ? "Wyburzenia" : vm === "new_elements" ? "Nowe" : "Łączny"}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="border-b border-red-300 bg-red-50 px-3 py-2 text-xs text-red-900"
        >
          {error}
        </div>
      )}

      {/* Main Split Workspace */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
          {scene ? (
            <DiffViewportSvg
              scene={scene}
              selectedDiffId={selectedDiffId}
              onSelectDiffId={(id) => {
                setSelectedDiffId(id);
                if (id) setActiveTab("elements");
              }}
            />
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center gap-2 bg-slate-50 p-6 text-center text-xs text-slate-500">
              <GitCompare className="h-7 w-7 text-slate-400" />
              <p>
                {loading
                  ? "Obliczanie różnic geometrycznych w backendzie Pythona…"
                  : "Wybierz stan bazowy i docelowy, a następnie kliknij „Porównaj”."}
              </p>
            </div>
          )}
        </div>

        {/* Right Details Panel */}
        <aside className="flex w-[420px] shrink-0 flex-col border-l border-slate-200 bg-white overflow-hidden">
          <div role="tablist" aria-label="Szczegóły porównania" className="flex border-b border-slate-200 bg-slate-100 px-1 pt-1">
            {(
              [
                ["summary", "Podsumowanie"],
                [
                  "warnings",
                  diff && diff.summary.structural_warning_count > 0
                    ? `Ostrzeżenia (${diff.summary.structural_warning_count})`
                    : "Ostrzeżenia",
                ],
                ["elements", "Elementy"],
                ["export", "Eksport"],
              ] as [DiffTabId, string][]
            ).map(([tid, label]) => (
              <button
                key={tid}
                type="button"
                role="tab"
                aria-selected={activeTab === tid}
                data-testid={`diff-tab-${tid}`}
                onClick={() => setActiveTab(tid)}
                className={`rounded-t px-2.5 py-1.5 text-[11px] font-semibold cursor-pointer ${
                  activeTab === tid
                    ? "border border-b-0 border-slate-200 bg-white text-slate-900"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex-1 overflow-y-auto p-3 text-xs space-y-3">
            {activeTab === "summary" && (
              <>
                {!diff ? (
                  <p className="text-slate-500">Brak wyników porównania.</p>
                ) : (
                  <>
                    <div className="space-y-1 rounded border border-slate-200 bg-slate-50 p-2 text-[11px]">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-slate-500">Baza:</span>
                        <span className="font-medium text-slate-900 truncate">
                          {diff.baseline_label ?? diff.baseline_project_id} ({STATE_LABELS[diff.baseline_state]})
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-slate-500">Cel:</span>
                        <span className="font-medium text-slate-900 truncate">
                          {diff.target_label ?? diff.target_project_id} ({STATE_LABELS[diff.target_state]})
                        </span>
                      </div>
                      {!diff.same_project_id && (
                        <div className="pt-1 text-[10px] font-semibold text-amber-800">
                          Uwaga: różne identyfikatory project_id ({diff.baseline_project_id} vs {diff.target_project_id}).
                        </div>
                      )}
                      {diff.summary.geometry_matched_count > 0 && (
                        <div className="pt-1">
                          <Badge variant="info">
                            Dopasowane po geometrii: {diff.summary.geometry_matched_count}
                          </Badge>
                        </div>
                      )}
                    </div>

                    <div className="rounded border border-slate-200 overflow-hidden">
                      <div className="bg-slate-50 px-2 py-1 text-[10px] font-semibold uppercase text-slate-600 border-b border-slate-200">
                        Metryki zbiorcze (brak danych gdy nieznane)
                      </div>
                      <table className="w-full text-[11px] tabular-nums">
                        <thead className="bg-slate-50/70 text-[10px] text-slate-500">
                          <tr>
                            <th className="px-2 py-1 text-left font-medium">Metryka</th>
                            <th className="px-2 py-1 text-right font-medium">Baza</th>
                            <th className="px-2 py-1 text-right font-medium">Cel</th>
                            <th className="px-2 py-1 text-right font-medium">Delta</th>
                          </tr>
                        </thead>
                        <tbody>
                          <MetricDeltaRow
                            label="Pow. podłogi"
                            metric={diff.summary.total_floor_area_m2}
                            unit="m²"
                            formatter={formatArea}
                          />
                          <MetricDeltaRow
                            label="Kubatura"
                            metric={diff.summary.total_volume_m3}
                            unit="m³"
                            formatter={formatVolume}
                          />
                          <MetricDeltaRow
                            label="Ściany brutto"
                            metric={diff.summary.total_gross_wall_surface_m2}
                            unit="m²"
                            formatter={formatArea}
                          />
                          <MetricDeltaRow
                            label="Otwory"
                            metric={diff.summary.total_openings_area_m2}
                            unit="m²"
                            formatter={formatArea}
                          />
                          <MetricDeltaRow
                            label="Ściany netto"
                            metric={diff.summary.total_net_wall_surface_m2}
                            unit="m²"
                            formatter={formatArea}
                          />
                        </tbody>
                      </table>
                    </div>

                    <div className="grid grid-cols-2 gap-2 text-[11px]">
                      <div className="rounded border border-red-200 bg-red-50/60 p-2">
                        <div className="text-[10px] font-semibold uppercase text-red-800">Wyburzenia ścian</div>
                        <div className="font-semibold text-red-900 tabular-nums">
                          {formatMeters(diff.summary.total_demolished_wall_length_m, 2)}
                        </div>
                        <div className="text-[10px] text-red-800 tabular-nums">
                          Pow.: {formatArea(diff.summary.total_demolished_wall_area_m2)}
                        </div>
                      </div>
                      <div className="rounded border border-emerald-200 bg-emerald-50/60 p-2">
                        <div className="text-[10px] font-semibold uppercase text-emerald-800">Nowe ściany</div>
                        <div className="font-semibold text-emerald-900 tabular-nums">
                          {formatMeters(diff.summary.total_added_wall_length_m, 2)}
                        </div>
                        <div className="text-[10px] text-emerald-800 tabular-nums">
                          Pow.: {formatArea(diff.summary.total_added_wall_area_m2)}
                        </div>
                      </div>
                    </div>

                    <div className="rounded border border-slate-200 p-2 text-[11px] space-y-1 tabular-nums">
                      <div className="flex justify-between">
                        <span className="text-slate-600">Pomieszczenia (bez zm. / zm. / + / −):</span>
                        <span className="font-medium">
                          {diff.summary.rooms_unchanged} / {diff.summary.rooms_modified} /{" "}
                          {diff.summary.rooms_added} / {diff.summary.rooms_removed}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-600">Ściany (bez zm. / zm. / + / −):</span>
                        <span className="font-medium">
                          {diff.summary.walls_unchanged} / {diff.summary.walls_modified} /{" "}
                          {diff.summary.walls_added} / {diff.summary.walls_removed}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-600">Otwory (bez zm. / zm. / + / −):</span>
                        <span className="font-medium">
                          {diff.summary.openings_unchanged} / {diff.summary.openings_modified} /{" "}
                          {diff.summary.openings_added} / {diff.summary.openings_removed}
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-600">Otwory (zamurowane / wykute):</span>
                        <span className="font-medium">
                          {diff.summary.openings_bricked_up} / {diff.summary.openings_pierced}
                        </span>
                      </div>
                    </div>
                  </>
                )}
              </>
            )}

            {activeTab === "warnings" && (
              <div className="space-y-2">
                {!diff ? (
                  <p className="text-slate-500">Brak wyników porównania.</p>
                ) : (
                  <>
                    {diff.coordinate_frame_warning && (
                      <div className="rounded border border-amber-300 bg-amber-50 p-2 text-[11px] text-amber-950 flex gap-2">
                        <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700" />
                        <span>{diff.coordinate_frame_warning}</span>
                      </div>
                    )}
                    {diff.structural_warnings.length === 0 ? (
                      <p className="text-slate-600">Brak ostrzeżeń konstrukcyjnych dla tego porównania.</p>
                    ) : (
                      diff.structural_warnings.map((w, idx) => (
                        <div
                          key={`${w.code}-${w.element_id}-${idx}`}
                          className={`rounded border p-2 text-[11px] space-y-1 ${
                            w.severity === "CRITICAL"
                              ? "border-red-300 bg-red-50 text-red-950"
                              : "border-amber-300 bg-amber-50 text-amber-950"
                          }`}
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant={w.severity === "CRITICAL" ? "danger" : "warning"}>
                              {DIFF_WARNING_SEVERITY_LABELS[w.severity]}
                            </Badge>
                            <span className="font-mono text-[10px]">{w.code}</span>
                            <span className="font-mono text-[10px] font-semibold">{w.element_id}</span>
                          </div>
                          <p>{w.message_pl}</p>
                        </div>
                      ))
                    )}
                  </>
                )}
              </div>
            )}

            {activeTab === "elements" && (
              <div className="space-y-3">
                {!diff ? (
                  <p className="text-slate-500">Brak wyników porównania.</p>
                ) : (
                  <>
                    <div className="space-y-1">
                      <div className="text-[10px] font-semibold uppercase text-slate-500">
                        Pomieszczenia ({diff.rooms.length})
                      </div>
                      {diff.rooms.map((r) => (
                        <button
                          key={r.diff_id}
                          type="button"
                          onClick={() => setSelectedDiffId(r.diff_id)}
                          className={`w-full rounded border px-2 py-1.5 text-left text-[11px] cursor-pointer ${
                            selectedDiffId === r.diff_id
                              ? "border-blue-500 bg-blue-50"
                              : "border-slate-200 hover:bg-slate-50"
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1">
                            <span className="font-semibold text-slate-900">
                              {r.target_name ?? r.baseline_name ?? r.diff_id}
                            </span>
                            <div className="flex items-center gap-1">
                              {r.matched_by === "geometry" && (
                                <Badge variant="info">{MATCH_METHOD_LABELS.geometry}</Badge>
                              )}
                              <Badge variant={changeKindBadgeVariant(r.change_kind)}>
                                {CHANGE_KIND_LABELS[r.change_kind]}
                              </Badge>
                            </div>
                          </div>
                          <div className="text-[10px] text-slate-600 tabular-nums mt-0.5">
                            Pow.: {formatArea(r.area_m2.baseline)} → {formatArea(r.area_m2.target)}
                            {r.area_m2.delta !== null && ` (${formatSignedPlNumber(r.area_m2.delta, 2)} m²)`}
                          </div>
                        </button>
                      ))}
                    </div>

                    <div className="space-y-1">
                      <div className="text-[10px] font-semibold uppercase text-slate-500">
                        Ściany ({diff.walls.length})
                      </div>
                      {diff.walls.map((w) => (
                        <button
                          key={w.diff_id}
                          type="button"
                          onClick={() => setSelectedDiffId(w.diff_id)}
                          className={`w-full rounded border px-2 py-1.5 text-left text-[11px] cursor-pointer ${
                            selectedDiffId === w.diff_id
                              ? "border-blue-500 bg-blue-50"
                              : "border-slate-200 hover:bg-slate-50"
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1">
                            <span className="font-mono text-[10px] font-semibold text-slate-900">
                              {w.target_id ?? w.baseline_id ?? w.diff_id}
                            </span>
                            <div className="flex items-center gap-1">
                              {w.matched_by === "geometry" && (
                                <Badge variant="info">{MATCH_METHOD_LABELS.geometry}</Badge>
                              )}
                              <Badge variant={changeKindBadgeVariant(w.change_kind)}>
                                {CHANGE_KIND_LABELS[w.change_kind]}
                              </Badge>
                            </div>
                          </div>
                          <div className="text-[10px] text-slate-600 mt-0.5 tabular-nums">
                            Typ: {STRUCTURAL_TYPE_LABELS[w.target_structural_type ?? w.baseline_structural_type ?? "unknown"]}
                            {" · "}Grubość dekl.:{" "}
                            {(() => {
                              const th =
                                w.change_kind === "removed"
                                  ? w.thickness_m.baseline
                                  : (w.thickness_m.target ?? w.thickness_m.baseline);
                              return th !== null ? `${formatPlNumber(th, 2)} m` : "brak danych";
                            })()}
                            {(() => {
                              const gap =
                                w.change_kind === "removed"
                                  ? w.measured_gap_m.baseline
                                  : (w.measured_gap_m.target ?? w.measured_gap_m.baseline);
                              return gap !== null
                                ? ` (rozstaw lico-lico: ${formatPlNumber(gap, 2)} m)`
                                : "";
                            })()}
                          </div>
                        </button>
                      ))}
                    </div>

                    <div className="space-y-1">
                      <div className="text-[10px] font-semibold uppercase text-slate-500">
                        Otwory ({diff.openings.length})
                      </div>
                      {diff.openings.map((o) => (
                        <button
                          key={o.diff_id}
                          type="button"
                          onClick={() => setSelectedDiffId(o.diff_id)}
                          className={`w-full rounded border px-2 py-1.5 text-left text-[11px] cursor-pointer ${
                            selectedDiffId === o.diff_id
                              ? "border-blue-500 bg-blue-50"
                              : "border-slate-200 hover:bg-slate-50"
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1">
                            <span className="font-mono text-[10px] font-semibold text-slate-900">
                              {o.target_id ?? o.baseline_id ?? o.diff_id}
                            </span>
                            <div className="flex items-center gap-1">
                              {o.matched_by === "geometry" && (
                                <Badge variant="info">{MATCH_METHOD_LABELS.geometry}</Badge>
                              )}
                              <Badge variant={changeKindBadgeVariant(o.change_kind)}>
                                {OPENING_CHANGE_LABELS[o.change_kind]}
                              </Badge>
                            </div>
                          </div>
                          <div className="text-[10px] text-slate-600 mt-0.5 tabular-nums">
                            Szer.: {formatMeters(o.width_m.baseline, 2)} → {formatMeters(o.width_m.target, 2)}
                          </div>
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </div>
            )}

            {activeTab === "export" && (
              <div className="space-y-3">
                {exportError && (
                  <div
                    role="alert"
                    data-testid="diff-export-error"
                    className="rounded border border-red-300 bg-red-50 px-2.5 py-2 text-[11px] text-red-900"
                  >
                    {exportError}
                  </div>
                )}

                <div className="space-y-1">
                  <label htmlFor="diff-export-format" className="text-[11px] font-medium text-slate-700">
                    Format eksportu różnicowego
                  </label>
                  <Select
                    id="diff-export-format"
                    data-testid="diff-export-format"
                    value={exportFormat}
                    onChange={(e) => {
                      setExportError(null);
                      setExportFormat(e.target.value as DiffExportFormat);
                    }}
                  >
                    {DIFF_EXPORT_FORMATS.map((fmt) => (
                      <option key={fmt} value={fmt}>
                        {DIFF_EXPORT_FORMAT_LABELS[fmt]}
                      </option>
                    ))}
                  </Select>
                </div>

                {(exportFormat === "pdf" || exportFormat === "zip") && (
                  <div className="space-y-1">
                    <label htmlFor="diff-export-scale" className="text-[11px] font-medium text-slate-700">
                      Skala wydruku PDF
                    </label>
                    <Select
                      id="diff-export-scale"
                      value={exportScale}
                      onChange={(e) => setExportScale(e.target.value)}
                    >
                      <option value="preview">Rzut poglądowy</option>
                      <option value="20">1:20</option>
                      <option value="50">1:50</option>
                      <option value="100">1:100</option>
                    </Select>
                  </div>
                )}

                {(exportFormat === "pdf" || exportFormat === "report_pdf" || exportFormat === "zip") && (
                  <div className="space-y-1">
                    <label htmlFor="diff-export-paper" className="text-[11px] font-medium text-slate-700">
                      Format arkusza
                    </label>
                    <Select
                      id="diff-export-paper"
                      value={exportPaper}
                      onChange={(e) => setExportPaper(e.target.value as "A4" | "A3")}
                    >
                      <option value="A4">A4</option>
                      <option value="A3">A3</option>
                    </Select>
                  </div>
                )}

                {exportFormat === "zip" && (
                  <label className="flex items-center justify-between rounded border border-slate-200 bg-slate-50 px-2.5 py-2 text-[11px] text-slate-700 cursor-pointer">
                    <span>Dołącz raporty DOCX i XLSX (wymaga <code>.[docs]</code>)</span>
                    <Switch checked={includeDocs} onCheckedChange={setIncludeDocs} />
                  </label>
                )}

                <p className="text-[10px] text-slate-500">
                  Aktywny widok eksportowanego rzutu (SVG/DXF/PDF):{" "}
                  <strong>{DIFF_VIEW_LABELS[viewMode]}</strong>. Każdy plik zawiera oznaczenie
                  „DOKUMENTACJA ROBOCZA – DO WERYFIKACJI”.
                </p>

                <Button
                  variant="default"
                  data-testid="diff-export-btn"
                  disabled={!result || !baselineKey || !targetKey || exporting}
                  onClick={() => void handleExport()}
                  className="w-full"
                >
                  {exporting ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Download className="h-3.5 w-3.5" />
                  )}
                  Pobierz eksport różnicowy
                </Button>
              </div>
            )}
          </div>
        </aside>
      </div>
    </Dialog>
  );
}
