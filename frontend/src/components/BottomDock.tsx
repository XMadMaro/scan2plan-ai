import {
  AlertCircle,
  AlertTriangle,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  GitBranch,
  GitCompare,
  Info,
  Lock,
  ShieldAlert,
} from "lucide-react";
import * as React from "react";
import { AssistantPanel } from "@/components/AssistantPanel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import {
  CHANGE_EVENT_LABELS,
  SEVERITY_LABELS,
  STATE_LABELS,
  operationTypeLabel,
  severityBadgeVariant,
} from "@/lib/labels";
import { formatPlNumber, formatSignedPlNumber } from "@/lib/numbers";
import type {
  EditImpactPreview,
  EvaluatedProposalBatch,
  HistoryEntry,
  ProjectChangeLog,
  ProposalAssessment,
  SceneDTO,
  SelectedEntity,
} from "@/types/api";

export type BottomTabId = "validation" | "missing" | "preview" | "history" | "assistant";

interface MissingMeasurementItem {
  id: string;
  label: string;
  detail: string;
  entity: SelectedEntity;
}

interface BottomDockProps {
  visible?: boolean;
  activeTab: BottomTabId;
  onTabChange: (tab: BottomTabId) => void;
  sessionId: string | null;
  selectedElementId: string | null;
  scene: SceneDTO | null;
  preview: EditImpactPreview | null;
  history: HistoryEntry[];
  redoHistory: HistoryEntry[];
  changeLog?: ProjectChangeLog | null;
  changeLogPersisted?: boolean;
  onCreateSnapshot?: (label: string, note: string | null) => Promise<boolean>;
  onCompareSnapshot?: (snapshotId: string) => void;
  onCompareParent?: (parentRelativePath: string) => void;
  busy: boolean;
  aiBatch: EvaluatedProposalBatch | null;
  dismissedProposalIds: string[];
  onAiBatchChange: (
    batch: EvaluatedProposalBatch | null,
    meta?: { sourceText?: string; sourceTranscriptId?: string },
  ) => void;
  onDismissProposal: (proposalId: string) => void;
  onRestoreProposal: (proposalId: string) => void;
  onPreviewAiProposal: (assessment: ProposalAssessment) => void;
  onNotice: (kind: "error" | "success", message: string) => void;
  onAiBusyChange?: (busy: boolean) => void;
  onSelectEntity: (entity: SelectedEntity) => void;
  onJumpToElementId: (elementId: string) => void;
  onCancelPreview: () => void;
  onApplyPreview: () => void;
}

function collectMissingMeasurements(scene: SceneDTO): MissingMeasurementItem[] {
  const items: MissingMeasurementItem[] = [];
  for (const room of scene.rooms) {
    if (room.height_m === null) {
      items.push({
        id: `miss-rh-${room.id}`,
        label: `Brak wysokości pomieszczenia „${room.name}”`,
        detail: "Kubatura i powierzchnia ścian brutto pozostają nieokreślone (null).",
        entity: { kind: "room", id: room.id },
      });
    }
  }
  for (const wall of scene.walls) {
    if (wall.thickness_m === null) {
      items.push({
        id: `miss-wt-${wall.id}`,
        label: `Brak grubości ściany ${wall.id}`,
        detail: "Uzupełnij pomiar grubości lub pozostaw nieokreśloną.",
        entity: { kind: "wall", id: wall.id },
      });
    }
    if (wall.structural_type === "unknown") {
      items.push({
        id: `miss-ws-${wall.id}`,
        label: `Nieznana funkcja konstrukcyjna ściany ${wall.id}`,
        detail: "Wymaga weryfikacji specjalistycznej przed robotami konstrukcyjnymi.",
        entity: { kind: "wall", id: wall.id },
      });
    }
  }
  for (const op of scene.openings) {
    if (op.height_m === null) {
      items.push({
        id: `miss-oh-${op.id}`,
        label: `Brak wysokości otworu ${op.id}`,
        detail: "Powierzchnia ścian netto nie jest obliczana bez wysokości otworu.",
        entity: { kind: "opening", id: op.id },
      });
    }
  }
  for (const seg of scene.segments) {
    if (seg.status === "unverified" || seg.status === "unknown" || seg.status === "estimated") {
      items.push({
        id: `miss-ss-${seg.id}`,
        label: `Niezweryfikowany odcinek ${seg.id}`,
        detail: `Długość ${seg.length_label_pl} wymaga potwierdzenia pomiarowego.`,
        entity: { kind: "segment", id: seg.id },
      });
    }
  }
  return items;
}

export function BottomDock({
  visible = true,
  activeTab,
  onTabChange,
  sessionId,
  selectedElementId,
  scene,
  preview,
  history,
  redoHistory,
  changeLog = null,
  changeLogPersisted = false,
  onCreateSnapshot,
  onCompareSnapshot,
  onCompareParent,
  busy,
  aiBatch,
  dismissedProposalIds,
  onAiBatchChange,
  onDismissProposal,
  onRestoreProposal,
  onPreviewAiProposal,
  onNotice,
  onAiBusyChange,
  onSelectEntity,
  onJumpToElementId,
  onCancelPreview,
  onApplyPreview,
}: BottomDockProps) {
  const [expanded, setExpanded] = React.useState(false);
  const [snapLabel, setSnapLabel] = React.useState("");
  const [snapNote, setSnapNote] = React.useState("");
  const [snapBusy, setSnapBusy] = React.useState(false);
  React.useEffect(() => {
    setSnapLabel("");
    setSnapNote("");
  }, [sessionId]);
  const issues = scene?.validation.issues ?? [];
  const missing = scene ? collectMissingMeasurements(scene) : [];
  const activeProposalCount = aiBatch
    ? aiBatch.assessments.filter((a) => !dismissedProposalIds.includes(a.proposal.proposal_id))
        .length
    : 0;
  const aiBadge =
    activeProposalCount > 0 || (aiBatch?.clarification_questions.length ?? 0) > 0
      ? activeProposalCount + (aiBatch?.clarification_questions.length ?? 0)
      : undefined;

  const totalHistoryBadge =
    history.length + (changeLog?.entries.length ?? 0) + (changeLog?.snapshots.length ?? 0);

  const tabs: TabItem<BottomTabId>[] = [
    {
      id: "validation",
      label: "Walidacja",
      badge: issues.length > 0 ? issues.length : undefined,
      badgeVariant: (scene?.validation.error_count ?? 0) > 0 ? "danger" : "warning",
    },
    {
      id: "missing",
      label: "Brakujące pomiary",
      badge: missing.length > 0 ? missing.length : undefined,
      badgeVariant: "warning",
    },
    {
      id: "preview",
      label: "Podgląd zmian",
      badge: preview ? (preview.can_apply ? "OK" : "Blok.") : undefined,
      badgeVariant: preview ? (preview.can_apply ? "default" : "danger") : undefined,
    },
    {
      id: "history",
      label: "Historia",
      badge: totalHistoryBadge > 0 ? totalHistoryBadge : undefined,
    },
    {
      id: "assistant",
      label: "Notatki / Asystent",
      badge: aiBadge,
      badgeVariant:
        aiBatch && (aiBatch.clarification_questions.length > 0) ? "warning" : "default",
    },
  ];

  const dockHeightClass =
    activeTab === "assistant" ? (expanded ? "h-[460px]" : "h-80") : expanded ? "h-80" : "h-48";

  return (
    <section
      hidden={!visible}
      className={
        visible
          ? `flex ${dockHeightClass} shrink-0 flex-col border-t border-slate-300 bg-white`
          : "hidden"
      }
    >
      <div className="flex items-center justify-between border-b border-slate-200 bg-slate-100 px-2">
        <Tabs items={tabs} value={activeTab} onValueChange={onTabChange} />
        <div className="flex items-center gap-1.5 py-1">
          {preview && activeTab === "preview" && (
            <>
              <Button variant="secondary" size="sm" onClick={onCancelPreview} disabled={busy}>
                Anuluj
              </Button>
              <Button
                variant="default"
                size="sm"
                data-testid="apply-preview-btn"
                onClick={onApplyPreview}
                disabled={!preview.can_apply || busy}
              >
                Zatwierdź zmianę
              </Button>
            </>
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setExpanded((v) => !v)}
            title={expanded ? "Zmniejsz panel dolny" : "Powiększ panel dolny"}
            aria-label={expanded ? "Zmniejsz panel dolny" : "Powiększ panel dolny"}
            className="h-6 px-1.5 text-[10px]"
          >
            {expanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronUp className="h-3.5 w-3.5" />}
          </Button>
        </div>
      </div>

      <div className="@container flex-1 overflow-y-auto px-3 py-2 text-xs">
        <AssistantPanel
          visible={activeTab === "assistant"}
          sessionId={sessionId}
          currentRevision={scene?.revision ?? 0}
          modelIsValid={scene?.validation.is_valid ?? false}
          selectedElementId={selectedElementId}
          appBusy={busy}
          batch={aiBatch}
          dismissedProposalIds={dismissedProposalIds}
          onBatchChange={onAiBatchChange}
          onDismissProposal={onDismissProposal}
          onRestoreProposal={onRestoreProposal}
          onPreviewProposal={onPreviewAiProposal}
          onJumpToElementId={onJumpToElementId}
          onNotice={onNotice}
          onBusyChange={onAiBusyChange}
        />
        {activeTab === "validation" && (
          <div className="space-y-1">
            {issues.length === 0 ? (
              <div className="flex items-center gap-2 text-emerald-700 py-2">
                <CheckCircle2 className="h-4 w-4" />
                <span>Brak błędów i ostrzeżeń walidacji.</span>
              </div>
            ) : (
              issues.map((issue, idx) => (
                <button
                  key={`${issue.code}-${issue.affected_element_id ?? "none"}-${idx}`}
                  type="button"
                  onClick={() => {
                    if (issue.affected_element_id) onJumpToElementId(issue.affected_element_id);
                  }}
                  disabled={!issue.affected_element_id}
                  className="flex w-full items-start gap-2 rounded border border-slate-200 px-2.5 py-1.5 text-left hover:bg-slate-50 disabled:cursor-default cursor-pointer"
                >
                  {issue.severity === "ERROR" ? (
                    <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600" />
                  ) : issue.severity === "WARNING" ? (
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                  ) : (
                    <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-600" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={severityBadgeVariant(issue.severity)}>
                        {SEVERITY_LABELS[issue.severity]}
                      </Badge>
                      <span className="font-mono text-[10px] text-slate-500">{issue.code}</span>
                      {issue.affected_element_id && (
                        <span className="font-mono text-[10px] font-semibold text-blue-700 underline decoration-blue-300">
                          {issue.affected_element_id}
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 text-[11px] text-slate-800">{issue.message}</p>
                  </div>
                </button>
              ))
            )}
          </div>
        )}

        {activeTab === "missing" && (
          <div className="space-y-1">
            {missing.length === 0 ? (
              <p className="text-slate-500 py-2">
                Wszystkie podstawowe wymiary i statusy są uzupełnione.
              </p>
            ) : (
              missing.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectEntity(item.entity)}
                  className="flex w-full items-start justify-between gap-2 rounded border border-amber-200/80 bg-amber-50/40 px-2.5 py-1.5 text-left hover:bg-amber-50 cursor-pointer"
                >
                  <div>
                    <div className="text-[11px] font-semibold text-slate-900">{item.label}</div>
                    <div className="text-[11px] text-slate-600">{item.detail}</div>
                  </div>
                  <span className="font-mono text-[10px] text-blue-700 shrink-0">{item.entity.id}</span>
                </button>
              ))
            )}
          </div>
        )}

        {activeTab === "preview" && (
          <div>
            {!preview ? (
              <p className="text-slate-500 py-2">
                Zmień parametr w panelu właściwości i kliknij <strong>Podgląd zmiany</strong>, aby
                zobaczyć konsekwencje przed zatwierdzeniem.
              </p>
            ) : (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-1.5">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-slate-900">
                        {operationTypeLabel(preview.operation_type)}
                      </span>
                      <Badge variant={preview.can_apply ? "success" : "danger"}>
                        {preview.can_apply ? "Gotowe do zatwierdzenia" : "Zablokowane"}
                      </Badge>
                      <span className="font-mono text-[10px] text-slate-500 tabular-nums">
                        rewizja bazowa r{preview.base_revision}
                      </span>
                    </div>
                    <p className="text-[11px] text-slate-700">{preview.operation_summary_pl}</p>
                  </div>
                </div>

                {preview.blocking_reasons_pl.length > 0 && (
                  <div className="rounded border border-red-300 bg-red-50 px-2.5 py-1.5 space-y-0.5">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold text-red-900">
                      <ShieldAlert className="h-3.5 w-3.5" />
                      Przyczyny blokady zatwierdzenia
                    </div>
                    {preview.blocking_reasons_pl.map((r, i) => (
                      <p key={i} className="text-[11px] text-red-800">
                        • {r}
                      </p>
                    ))}
                  </div>
                )}

                {preview.approved_violations.length > 0 && (
                  <div className="rounded border border-red-300 bg-red-50/70 px-2.5 py-1.5 space-y-0.5">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold text-red-900">
                      <Lock className="h-3.5 w-3.5" />
                      Naruszone zatwierdzone elementy (wymagane osobne odblokowanie)
                    </div>
                    {preview.approved_violations.map((av, i) => (
                      <p key={i} className="text-[11px] text-red-800">
                        • {av.message_pl}{" "}
                        <span className="font-mono text-[10px]">
                          ({av.element_id}
                          {av.indirect ? ", pośrednio" : ""})
                        </span>
                      </p>
                    ))}
                  </div>
                )}

                <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                  {preview.room_deltas.length > 0 && (
                    <div className="rounded border border-slate-200 overflow-hidden">
                      <div className="bg-slate-50 px-2 py-1 text-[10px] font-semibold uppercase text-slate-600 border-b border-slate-200">
                        Wpływ na pomieszczenia
                      </div>
                      <table className="w-full text-[11px] tabular-nums">
                        <tbody>
                          {preview.room_deltas.map((rd) => (
                            <tr key={rd.room_id} className="border-t border-slate-100 first:border-t-0">
                              <td className="px-2 py-1 font-medium text-slate-800">{rd.room_name}</td>
                              <td className="px-2 py-1 text-right text-slate-700">
                                {rd.old_area_m2 !== null ? `${formatPlNumber(rd.old_area_m2, 2)} m²` : "brak"} →{" "}
                                {rd.new_area_m2 !== null ? `${formatPlNumber(rd.new_area_m2, 2)} m²` : "brak"}
                              </td>
                              <td className="px-2 py-1 text-right font-semibold text-blue-700">
                                {rd.delta_area_m2 !== null
                                  ? `${formatSignedPlNumber(rd.delta_area_m2, 2)} m²`
                                  : "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  {preview.segment_deltas.length > 0 && (
                    <div className="rounded border border-slate-200 overflow-hidden">
                      <div className="bg-slate-50 px-2 py-1 text-[10px] font-semibold uppercase text-slate-600 border-b border-slate-200">
                        Zmienione odcinki
                      </div>
                      <table className="w-full text-[11px] tabular-nums">
                        <tbody>
                          {preview.segment_deltas.map((sd) => (
                            <tr key={sd.segment_id} className="border-t border-slate-100 first:border-t-0">
                              <td className="px-2 py-1 font-mono text-[10px] text-slate-800">
                                {sd.segment_id}
                              </td>
                              <td className="px-2 py-1 text-right text-slate-700">
                                {formatPlNumber(sd.old_length_m, 2)} → {formatPlNumber(sd.new_length_m, 2)} m
                              </td>
                              <td className="px-2 py-1 text-right font-semibold text-blue-700">
                                {formatSignedPlNumber(sd.delta_length_m, 2)} m
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                {preview.safety_warnings.length > 0 && (
                  <div className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1.5 space-y-0.5">
                    {preview.safety_warnings.map((w, i) => (
                      <p key={i} className="text-[11px] text-amber-900">
                        • {w}
                      </p>
                    ))}
                  </div>
                )}

                {preview.opening_impacts.length > 0 && (
                  <div className="space-y-0.5 text-[11px] text-slate-700">
                    <span className="font-semibold text-slate-800">Otwory:</span>{" "}
                    {preview.opening_impacts.map((oi) => (
                      <span
                        key={oi.opening_id}
                        className={oi.valid_after ? "text-slate-700 mr-2" : "text-red-700 font-semibold mr-2"}
                      >
                        [{oi.opening_id}] {oi.message_pl}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {activeTab === "history" && (
          <div className="space-y-3">
            {changeLog?.lineage && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-[11px] text-sky-950">
                <div className="flex items-center gap-1.5 min-w-0">
                  <GitBranch className="h-3.5 w-3.5 shrink-0 text-sky-700" />
                  <span className="truncate">
                    Rodowód: utworzono z <strong>{changeLog.lineage.parent_relative_path}</strong>{" "}
                    ({STATE_LABELS[changeLog.lineage.parent_state] ?? changeLog.lineage.parent_state}, r
                    {changeLog.lineage.parent_revision})
                    {changeLog.lineage.note ? ` — „${changeLog.lineage.note}”` : ""}
                  </span>
                </div>
                {onCompareParent && (
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy}
                    onClick={() => onCompareParent(changeLog.lineage!.parent_relative_path)}
                    className="h-6 px-2 text-[10px]"
                  >
                    <GitCompare className="h-3 w-3" />
                    Porównaj ze źródłem
                  </Button>
                )}
              </div>
            )}

            {sessionId && onCreateSnapshot && (
              <div className="space-y-1.5 rounded border border-slate-200 bg-slate-50 p-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[10px] font-semibold uppercase text-slate-600 flex items-center gap-1">
                    <Camera className="h-3 w-3" />
                    Snapshoty projektu ({changeLog?.snapshots.length ?? 0})
                  </span>
                  <form
                    className="flex flex-wrap items-center gap-1.5"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (!snapLabel.trim() || busy || snapBusy) return;
                      setSnapBusy(true);
                      void onCreateSnapshot(snapLabel.trim(), snapNote.trim() || null)
                        .then((ok) => {
                          if (ok) {
                            setSnapLabel("");
                            setSnapNote("");
                          }
                        })
                        .finally(() => setSnapBusy(false));
                    }}
                  >
                    <Input
                      aria-label="Etykieta snapshotu"
                      data-testid="snapshot-label-input"
                      value={snapLabel}
                      onChange={(e) => setSnapLabel(e.target.value)}
                      placeholder="Etykieta (np. Stan przed wyburzeniem)"
                      className="h-6 w-52 text-[11px]"
                    />
                    <Input
                      aria-label="Notatka snapshotu"
                      value={snapNote}
                      onChange={(e) => setSnapNote(e.target.value)}
                      placeholder="Notatka (opcj.)"
                      className="h-6 w-36 text-[11px]"
                    />
                    <Button
                      variant="default"
                      size="sm"
                      type="submit"
                      data-testid="create-snapshot-btn"
                      disabled={!snapLabel.trim() || busy || snapBusy}
                      className="h-6 px-2 text-[10px]"
                    >
                      Utwórz snapshot
                    </Button>
                  </form>
                </div>

                {changeLog && changeLog.snapshots.length > 0 && (
                  <div className="space-y-1 pt-1">
                    {[...changeLog.snapshots].reverse().map((snap) => (
                      <div
                        key={snap.snapshot_id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
                      >
                        <div className="min-w-0">
                          <span className="font-semibold text-slate-900">{snap.label}</span>{" "}
                          <span className="font-mono text-[10px] text-slate-500">
                            {snap.snapshot_id} · r{snap.revision} ·{" "}
                            {STATE_LABELS[snap.state] ?? snap.state}
                          </span>
                          {snap.note && (
                            <span className="ml-1.5 text-[10px] text-slate-600">— {snap.note}</span>
                          )}
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <span className="text-[10px] text-slate-400 tabular-nums">
                            {new Date(snap.created_at_utc).toLocaleString("pl-PL")}
                          </span>
                          {onCompareSnapshot && (
                            <Button
                              variant="secondary"
                              size="sm"
                              data-testid={`compare-snapshot-${snap.snapshot_id}`}
                              disabled={busy}
                              onClick={() => onCompareSnapshot(snap.snapshot_id)}
                              className="h-6 px-2 text-[10px]"
                            >
                              <GitCompare className="h-3 w-3" />
                              Porównaj z sesją
                            </Button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
              <div className="space-y-1">
                <div className="text-[10px] font-semibold uppercase text-slate-500">
                  Historia bieżącej sesji (Undo/Redo)
                </div>
                {history.length === 0 && redoHistory.length === 0 ? (
                  <p className="text-slate-500 py-1">Brak operacji w historii sesji.</p>
                ) : (
                  <>
                    {[...history].reverse().map((entry) => (
                      <div
                        key={entry.entry_id}
                        className="flex items-start justify-between gap-2 rounded border border-slate-200 px-2.5 py-1.5"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <Clock className="h-3 w-3 text-slate-400" />
                            <span className="font-mono text-[10px] font-semibold text-slate-600 tabular-nums">
                              r{entry.revision}
                            </span>
                            <span className="text-[11px] font-semibold text-slate-900">
                              {operationTypeLabel(entry.operation_type)}
                            </span>
                          </div>
                          <p className="text-[11px] text-slate-600 pl-4.5">{entry.summary_pl}</p>
                        </div>
                        <span className="text-[10px] text-slate-400 tabular-nums shrink-0">
                          {new Date(entry.timestamp_utc).toLocaleTimeString("pl-PL")}
                        </span>
                      </div>
                    ))}
                    {redoHistory.length > 0 && (
                      <div className="pt-1">
                        <div className="text-[10px] font-semibold uppercase text-slate-400 mb-1">
                          Do ponowienia (Redo)
                        </div>
                        {redoHistory.map((entry) => (
                          <div
                            key={`redo-${entry.entry_id}`}
                            className="flex items-center justify-between rounded border border-dashed border-slate-300 bg-slate-50 px-2.5 py-1 text-[11px] text-slate-500"
                          >
                            <span>
                              r{entry.revision} · {operationTypeLabel(entry.operation_type)} – {entry.summary_pl}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </div>

              <div className="space-y-1">
                <div className="text-[10px] font-semibold uppercase text-slate-500">
                  Historia zapisów na dysku {changeLogPersisted ? "" : "(brak pliku dziennika)"}
                </div>
                {!changeLog || changeLog.entries.length === 0 ? (
                  <p className="text-slate-500 py-1">Brak trwałych wpisów historii zapisu.</p>
                ) : (
                  [...changeLog.entries].reverse().map((entry) => (
                    <div
                      key={entry.entry_id}
                      className="flex items-start justify-between gap-2 rounded border border-slate-200 bg-slate-50/70 px-2.5 py-1.5"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-[10px] font-semibold text-slate-600 tabular-nums">
                            r{entry.revision}
                          </span>
                          <Badge variant="neutral">
                            {CHANGE_EVENT_LABELS[entry.event_kind] ?? entry.event_kind}
                          </Badge>
                        </div>
                        <p className="text-[11px] text-slate-700 mt-0.5">{entry.summary_pl}</p>
                      </div>
                      <span className="text-[10px] text-slate-400 tabular-nums shrink-0">
                        {new Date(entry.timestamp_utc).toLocaleString("pl-PL")}
                      </span>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
