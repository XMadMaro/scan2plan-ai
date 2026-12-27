import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Eye,
  FileAudio,
  FileText,
  HelpCircle,
  History,
  Mic,
  RefreshCw,
  Save,
  Sparkles,
  Undo2,
  Upload,
  X,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { ApiError, scan2planApi } from "@/lib/api";
import {
  HISTORICAL_SUBJECT_LABELS,
  PROPOSAL_STATUS_LABELS,
  TRANSCRIPT_ORIGIN_LABELS,
  VALUE_ORIGIN_LABELS,
  operationTypeLabel,
  proposalStatusBadgeVariant,
} from "@/lib/labels";
import { formatPlNumber } from "@/lib/numbers";
import type {
  AiProvider,
  EvaluatedProposalBatch,
  FieldNoteTranscript,
  ProposalAssessment,
  RecordingSummary,
  TranscriptSummary,
} from "@/types/api";

export const MAX_RECORDING_UPLOAD_BYTES = 50 * 1024 * 1024;
const MAX_TRANSCRIPT_CHARS = 20_000;
const DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434";
const RECORDING_ACCEPT =
  ".m4a,.mp3,.wav,.ogg,.opus,.flac,.aac,.amr,.webm,.mp4,.mov,.mkv,.3gp";

type NoteSourceMode = "text" | "recording" | "transcript";

interface AssistantPanelProps {
  visible: boolean;
  sessionId: string | null;
  currentRevision: number;
  modelIsValid: boolean;
  selectedElementId: string | null;
  appBusy: boolean;
  batch: EvaluatedProposalBatch | null;
  dismissedProposalIds: string[];
  onBatchChange: (
    batch: EvaluatedProposalBatch | null,
    meta?: { sourceText?: string; sourceTranscriptId?: string },
  ) => void;
  onDismissProposal: (proposalId: string) => void;
  onRestoreProposal: (proposalId: string) => void;
  onPreviewProposal: (assessment: ProposalAssessment) => void;
  onJumpToElementId: (elementId: string) => void;
  onNotice: (kind: "error" | "success", message: string) => void;
  onBusyChange?: (busy: boolean) => void;
}

function readFileAsRawBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const comma = result.indexOf(",");
      if (comma < 0) {
        reject(new Error("Nie udało się zakodować pliku w formacie base64."));
        return;
      }
      resolve(result.slice(comma + 1));
    };
    reader.onerror = () => reject(new Error("Nie udało się odczytać wybranego pliku."));
    reader.readAsDataURL(file);
  });
}

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1).replace(".", ",")} KB`;
  return `${(size / (1024 * 1024)).toFixed(2).replace(".", ",")} MB`;
}

function formatApiError(err: unknown): string {
  if (err instanceof ApiError) return `${err.message} [${err.code}]`;
  if (err instanceof Error) return err.message;
  return "Wystąpił nieoczekiwany błąd komunikacji.";
}

export function AssistantPanel({
  visible,
  sessionId,
  currentRevision,
  modelIsValid,
  selectedElementId,
  appBusy,
  batch,
  dismissedProposalIds,
  onBatchChange,
  onDismissProposal,
  onRestoreProposal,
  onPreviewProposal,
  onJumpToElementId,
  onNotice,
  onBusyChange,
}: AssistantPanelProps) {
  const [sourceMode, setSourceMode] = React.useState<NoteSourceMode>("text");
  const [noteText, setNoteText] = React.useState("");

  const [recordings, setRecordings] = React.useState<RecordingSummary[]>([]);
  const [selectedRecordingPath, setSelectedRecordingPath] = React.useState("");
  const [lastImportInfo, setLastImportInfo] = React.useState<{
    relative_path: string;
    duration_s: number;
    origin: "audio" | "video";
    warnings: string[];
    has_existing_transcript: boolean;
  } | null>(null);

  const [transcripts, setTranscripts] = React.useState<TranscriptSummary[]>([]);
  const [selectedTranscriptId, setSelectedTranscriptId] = React.useState("");
  const [activeTranscript, setActiveTranscript] = React.useState<FieldNoteTranscript | null>(null);
  const [transcriptDraft, setTranscriptDraft] = React.useState("");

  const [provider, setProvider] = React.useState<AiProvider>("gemini");
  const [geminiModel, setGeminiModel] = React.useState("");
  const [ollamaModel, setOllamaModel] = React.useState("");
  const [ollamaUrl, setOllamaUrl] = React.useState(DEFAULT_OLLAMA_URL);

  const [localBusy, setLocalBusy] = React.useState<string | null>(null);
  const [localError, setLocalError] = React.useState<string | null>(null);
  const [localInfo, setLocalInfo] = React.useState<string | null>(null);

  const busyRef = React.useRef(false);
  const refreshSeqRef = React.useRef(0);
  const loadedOnceRef = React.useRef(false);
  const sessionIdRef = React.useRef<string | null>(sessionId);
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);

  React.useEffect(() => {
    sessionIdRef.current = sessionId;
    setLocalError(null);
    setLocalInfo(null);
  }, [sessionId]);

  const activeModel = provider === "gemini" ? geminiModel : ollamaModel;
  const isBusy = appBusy || localBusy !== null;

  const setLocalBusySync = (label: string | null) => {
    const busyNow = label !== null;
    busyRef.current = busyNow;
    setLocalBusy(label);
    onBusyChange?.(busyNow);
  };

  const refreshWorkspaceLists = React.useCallback(async (opts?: { silent?: boolean }) => {
    const seq = ++refreshSeqRef.current;
    try {
      const [recRes, trRes] = await Promise.all([
        scan2planApi.listRecordings(),
        scan2planApi.listTranscripts(),
      ]);
      if (seq !== refreshSeqRef.current) return;
      setRecordings(recRes.recordings);
      setTranscripts(trRes.transcripts);
      setSelectedRecordingPath((prev) =>
        prev && recRes.recordings.some((r) => r.relative_path === prev)
          ? prev
          : (recRes.recordings[0]?.relative_path ?? ""),
      );
      setSelectedTranscriptId((prev) =>
        prev && trRes.transcripts.some((t) => t.transcript_id === prev)
          ? prev
          : (trRes.transcripts[0]?.transcript_id ?? ""),
      );
    } catch (err) {
      if (seq !== refreshSeqRef.current) return;
      if (!opts?.silent) setLocalError(formatApiError(err));
    }
  }, []);

  // Lazy-load workspace recordings/transcripts only when the user actually opens the Assistant tab.
  React.useEffect(() => {
    if (!visible || loadedOnceRef.current) return;
    loadedOnceRef.current = true;
    void refreshWorkspaceLists({ silent: true });
  }, [visible, refreshWorkspaceLists]);

  const transcriptDirty =
    activeTranscript !== null && transcriptDraft.trim() !== activeTranscript.text.trim();

  const loadTranscriptById = async (transcriptId: string) => {
    if (!transcriptId || appBusy || busyRef.current) return;
    if (transcriptDirty) {
      setLocalError("Zapisz lub cofnij poprawki transkrypcji przed wczytaniem innej.");
      return;
    }
    setLocalBusySync("Wczytywanie transkrypcji…");
    setLocalError(null);
    setLocalInfo(null);
    try {
      const tr = await scan2planApi.getTranscript(transcriptId);
      setActiveTranscript(tr);
      setTranscriptDraft(tr.text);
      setSelectedTranscriptId(tr.transcript_id);
    } catch (err) {
      setLocalError(formatApiError(err));
    } finally {
      setLocalBusySync(null);
    }
  };

  const handleUploadRecording = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || appBusy || busyRef.current) return;
    setLocalError(null);
    setLocalInfo(null);
    if (file.size === 0) {
      setLocalError(`Wybrany plik „${file.name}” jest pusty (0 B).`);
      return;
    }
    if (file.size > MAX_RECORDING_UPLOAD_BYTES) {
      setLocalError(
        `Plik „${file.name}” (${formatBytes(file.size)}) przekracza limit 50 MB. Większy plik umieść ręcznie w katalogu workspace/recordings i kliknij Odśwież.`,
      );
      return;
    }
    setLocalBusySync("Importowanie nagrania…");
    try {
      const dataBase64 = await readFileAsRawBase64(file);
      const res = await scan2planApi.importRecording({
        filename: file.name,
        data_base64: dataBase64,
      });
      setLastImportInfo(res);
      setSelectedRecordingPath(res.relative_path);
      setSourceMode("recording");
      setLocalInfo(
        `Zaimportowano „${res.relative_path}” (${formatPlNumber(res.duration_s, 1)} s, ${
          res.origin === "video" ? "audio z filmu" : "audio"
        }${res.has_existing_transcript ? ", istnieje zapisana transkrypcja" : ""}).`,
      );
      await refreshWorkspaceLists({ silent: true });
    } catch (err) {
      setLocalError(formatApiError(err));
    } finally {
      setLocalBusySync(null);
    }
  };

  const handleInspectSelectedRecording = async () => {
    if (!selectedRecordingPath || appBusy || busyRef.current) return;
    setLocalBusySync("Sprawdzanie nagrania…");
    setLocalError(null);
    setLocalInfo(null);
    try {
      const res = await scan2planApi.importRecording({ relative_path: selectedRecordingPath });
      setLastImportInfo(res);
      setLocalInfo(
        `Nagranie gotowe: ${formatPlNumber(res.duration_s, 1)} s (${
          res.origin === "video" ? "audio z filmu" : "audio"
        }${res.has_existing_transcript ? ", dostępna transkrypcja w cache" : ""}).`,
      );
    } catch (err) {
      setLocalError(formatApiError(err));
    } finally {
      setLocalBusySync(null);
    }
  };

  const handleTranscribe = async () => {
    if (!selectedRecordingPath || appBusy || busyRef.current) return;
    if (transcriptDirty) {
      setLocalError("Zapisz lub cofnij poprawki transkrypcji przed nową transkrypcją.");
      return;
    }
    setLocalBusySync("Transkrybowanie nagrania…");
    setLocalError(null);
    setLocalInfo(null);
    try {
      const res = await scan2planApi.transcribeRecording({
        relative_path: selectedRecordingPath,
        provider: "gemini",
        model: geminiModel.trim() || null,
      });
      setActiveTranscript(res.transcript);
      setTranscriptDraft(res.transcript.text);
      setSelectedTranscriptId(res.transcript.transcript_id);
      setSourceMode("transcript");
      setLocalInfo(
        res.cached
          ? `Wczytano zapisaną transkrypcję z cache (${res.transcript.transcript_id}) bez ponownej wysyłki.`
          : `Zapisano nową transkrypcję (${res.transcript.transcript_id}, ${formatPlNumber(res.duration_s, 1)} s). Sprawdź tekst przed wysłaniem do analizy.`,
      );
      onNotice(
        "success",
        res.cached
          ? "Wczytano transkrypcję z lokalnego cache."
          : "Zapisano transkrypcję. Zweryfikuj liczby i nazwy przed generowaniem propozycji.",
      );
      await refreshWorkspaceLists({ silent: true });
    } catch (err) {
      setLocalError(formatApiError(err));
    } finally {
      setLocalBusySync(null);
    }
  };

  const handleSaveTranscriptEdit = async () => {
    if (!activeTranscript || !transcriptDirty || appBusy || busyRef.current) return;
    const trimmed = transcriptDraft.trim();
    if (!trimmed) {
      setLocalError("Treść transkrypcji nie może być pusta.");
      return;
    }
    setLocalBusySync("Zapisywanie poprawek…");
    setLocalError(null);
    setLocalInfo(null);
    try {
      const updated = await scan2planApi.updateTranscript(activeTranscript.transcript_id, trimmed);
      setActiveTranscript(updated);
      setTranscriptDraft(updated.text);
      setLocalInfo("Zapisano poprawioną treść transkrypcji (pochodzenie pliku zachowane).");
      await refreshWorkspaceLists({ silent: true });
    } catch (err) {
      setLocalError(formatApiError(err));
    } finally {
      setLocalBusySync(null);
    }
  };

  const handlePropose = async () => {
    if (!sessionId || appBusy || busyRef.current) return;
    if (!modelIsValid) {
      setLocalError("Model zawiera błędy walidacji – popraw je przed wysłaniem notatki do AI.");
      return;
    }
    if (provider === "ollama" && !ollamaModel.trim()) {
      setLocalError("Dla lokalnego dostawcy Ollama podaj nazwę modelu (np. qwen2.5:7b).");
      return;
    }

    let sourceText: string | undefined;
    let sourceTranscriptId: string | undefined;
    if (sourceMode === "text") {
      const trimmed = noteText.trim();
      if (!trimmed) {
        setLocalError("Wpisz treść notatki tekstowej przed wygenerowaniem propozycji.");
        return;
      }
      sourceText = trimmed;
    } else if (sourceMode === "transcript") {
      if (!activeTranscript) {
        setLocalError("Wczytaj zapisaną transkrypcję przed wysłaniem do analizy.");
        return;
      }
      if (transcriptDirty) {
        setLocalError("Zapisz poprawki transkrypcji przed wysłaniem jej do analizy.");
        return;
      }
      sourceTranscriptId = activeTranscript.transcript_id;
    } else {
      setLocalError("Najpierw wykonaj transkrypcję nagrania lub wybierz tryb Tekst / Transkrypcje.");
      return;
    }

    const reqSessionId = sessionId;
    setLocalBusySync("Generowanie propozycji AI…");
    setLocalError(null);
    setLocalInfo(null);
    try {
      const res = await scan2planApi.aiPropose(reqSessionId, {
        provider,
        model: activeModel.trim() || null,
        ollama_url: provider === "ollama" ? ollamaUrl.trim() || DEFAULT_OLLAMA_URL : undefined,
        text: sourceText,
        transcript_id: sourceTranscriptId,
        selected_element_id: selectedElementId,
        include_proposed_scene: true,
      });
      if (sessionIdRef.current !== reqSessionId) return;
      onBatchChange(res.batch, { sourceText, sourceTranscriptId });
      const readyCount = res.batch.assessments.filter(
        (a) => a.proposal.status === "ready_for_preview",
      ).length;
      const qCount = res.batch.clarification_questions.length;
      setLocalInfo(
        `Otrzymano: ${readyCount} gotowych do podglądu, ${res.batch.assessments.length} propozycji łącznie, ${qCount} pytań, ${res.batch.historical_declarations.length} deklaracji historycznych.`,
      );
    } catch (err) {
      if (sessionIdRef.current === reqSessionId) setLocalError(formatApiError(err));
    } finally {
      setLocalBusySync(null);
    }
  };

  const canPropose =
    Boolean(sessionId) &&
    modelIsValid &&
    !isBusy &&
    (provider !== "ollama" || Boolean(ollamaModel.trim())) &&
    ((sourceMode === "text" && Boolean(noteText.trim())) ||
      (sourceMode === "transcript" && activeTranscript !== null && !transcriptDirty));

  const isStaleBatch = batch !== null && batch.base_revision !== currentRevision;
  const dismissedSet = React.useMemo(() => new Set(dismissedProposalIds), [dismissedProposalIds]);

  return (
    <div
      hidden={!visible}
      data-testid="assistant-panel"
      className={
        visible
          ? "grid h-full grid-cols-1 gap-3 @2xl:grid-cols-[minmax(300px,420px)_1fr]"
          : "hidden"
      }
    >
      {/* Left column: note source, recording/transcript tools, provider settings */}
      <div className="flex min-h-0 flex-col gap-2 overflow-y-auto pr-1 @2xl:border-r @2xl:border-slate-200 @2xl:pr-3">
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <div
            role="group"
            aria-label="Źródło notatki"
            className="inline-flex rounded border border-slate-300 bg-slate-50 p-0.5"
          >
            <button
              type="button"
              aria-pressed={sourceMode === "text"}
              disabled={isBusy}
              onClick={() => setSourceMode("text")}
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-medium cursor-pointer disabled:opacity-50 ${
                sourceMode === "text" ? "bg-white text-slate-950 shadow-sm" : "text-slate-600"
              }`}
            >
              <FileText className="h-3 w-3" />
              Tekst
            </button>
            <button
              type="button"
              aria-pressed={sourceMode === "recording"}
              disabled={isBusy}
              onClick={() => {
                setSourceMode("recording");
                if (recordings.length === 0) void refreshWorkspaceLists({ silent: true });
              }}
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-medium cursor-pointer disabled:opacity-50 ${
                sourceMode === "recording" ? "bg-white text-slate-950 shadow-sm" : "text-slate-600"
              }`}
            >
              <Mic className="h-3 w-3" />
              Nagranie
            </button>
            <button
              type="button"
              aria-pressed={sourceMode === "transcript"}
              disabled={isBusy}
              onClick={() => {
                setSourceMode("transcript");
                if (transcripts.length === 0) void refreshWorkspaceLists({ silent: true });
              }}
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-medium cursor-pointer disabled:opacity-50 ${
                sourceMode === "transcript" ? "bg-white text-slate-950 shadow-sm" : "text-slate-600"
              }`}
            >
              <FileAudio className="h-3 w-3" />
              Transkrypcje
            </button>
          </div>

          <Button
            variant="ghost"
            size="sm"
            onClick={() => void refreshWorkspaceLists()}
            disabled={isBusy}
            title="Odśwież listę nagrań i transkrypcji"
            className="h-6 px-1.5 text-[10px]"
          >
            <RefreshCw className="h-3 w-3" />
            Odśwież
          </Button>
        </div>

        {sourceMode === "text" && (
          <div className="space-y-1">
            <label htmlFor="assistant-note-text" className="text-[11px] font-medium text-slate-700">
              Notatka z pomiaru (nie zmienia modelu bez podglądu i zatwierdzenia)
            </label>
            <textarea
              id="assistant-note-text"
              data-testid="assistant-note-input"
              value={noteText}
              onChange={(e) => setNoteText(e.target.value)}
              maxLength={MAX_TRANSCRIPT_CHARS}
              rows={3}
              placeholder="np. Wysokość salonu wynosi 2,75 m. W kuchni była kiedyś ścianka."
              className="w-full resize-y rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-900 focus:border-blue-600 focus:outline-none focus:ring-1 focus:ring-blue-600"
            />
          </div>
        )}

        {sourceMode === "recording" && (
          <div className="space-y-2 rounded border border-slate-200 bg-slate-50/70 p-2">
            <div className="flex items-center gap-1.5">
              <input
                ref={fileInputRef}
                type="file"
                accept={RECORDING_ACCEPT}
                data-testid="recording-file-input"
                onChange={(e) => void handleUploadRecording(e)}
                className="hidden"
              />
              <Button
                variant="secondary"
                size="sm"
                onClick={() => fileInputRef.current?.click()}
                disabled={isBusy}
              >
                <Upload className="h-3 w-3" />
                Wgraj plik (max 50 MB)
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => void handleInspectSelectedRecording()}
                disabled={!selectedRecordingPath || isBusy}
              >
                Sprawdź
              </Button>
            </div>

            <div className="space-y-1">
              <label htmlFor="assistant-recording-select" className="text-[10px] font-medium text-slate-600">
                Nagrania w katalogu roboczym ({recordings.length})
              </label>
              <Select
                id="assistant-recording-select"
                value={selectedRecordingPath}
                onChange={(e) => {
                  setSelectedRecordingPath(e.target.value);
                  setLastImportInfo(null);
                }}
                disabled={recordings.length === 0 || isBusy}
              >
                {recordings.length === 0 ? (
                  <option value="">Brak nagrań w workspace</option>
                ) : (
                  recordings.map((r) => (
                    <option key={r.relative_path} value={r.relative_path}>
                      {r.filename} ({formatBytes(r.size_bytes)})
                    </option>
                  ))
                )}
              </Select>
            </div>

            {lastImportInfo && lastImportInfo.relative_path === selectedRecordingPath && (
              <div className="space-y-0.5 text-[11px] text-slate-700">
                <div>
                  Czas: <strong>{formatPlNumber(lastImportInfo.duration_s, 1)} s</strong> ·{" "}
                  {lastImportInfo.origin === "video" ? "Audio z filmu (obraz odrzucony)" : "Audio"}
                  {lastImportInfo.has_existing_transcript && (
                    <Badge variant="info" className="ml-1.5">
                      W cache
                    </Badge>
                  )}
                </div>
                {lastImportInfo.warnings.map((w, i) => (
                  <p key={i} className="text-amber-800">
                    • {w}
                  </p>
                ))}
              </div>
            )}

            <div className="space-y-1">
              <Button
                variant="default"
                size="sm"
                data-testid="transcribe-btn"
                onClick={() => void handleTranscribe()}
                disabled={!selectedRecordingPath || transcriptDirty || isBusy}
              >
                <Mic className="h-3 w-3" />
                Transkrybuj nagranie (Gemini)
              </Button>
              <p className="text-[10px] text-slate-500">
                {transcriptDirty
                  ? "Zapisz lub cofnij poprawki transkrypcji przed nową transkrypcją."
                  : "Transkrypcja wysyła audio do Gemini wyłącznie po kliknięciu (store: false, klucz w GEMINI_API_KEY)."}
              </p>
            </div>
          </div>
        )}

        {sourceMode === "transcript" && (
          <div className="space-y-1.5">
            <div className="flex items-end gap-1.5">
              <div className="min-w-0 flex-1 space-y-0.5">
                <label htmlFor="assistant-transcript-select" className="text-[10px] font-medium text-slate-600">
                  Zapisane transkrypcje ({transcripts.length})
                </label>
                <Select
                  id="assistant-transcript-select"
                  value={selectedTranscriptId}
                  onChange={(e) => setSelectedTranscriptId(e.target.value)}
                  disabled={transcripts.length === 0 || isBusy}
                >
                  {transcripts.length === 0 ? (
                    <option value="">Brak zapisanych transkrypcji</option>
                  ) : (
                    transcripts.map((t) => (
                      <option key={t.transcript_id} value={t.transcript_id}>
                        {t.transcript_id} — {t.preview_text.slice(0, 48)}
                      </option>
                    ))
                  )}
                </Select>
              </div>
              <Button
                variant="secondary"
                size="sm"
                data-testid="load-transcript-btn"
                onClick={() => void loadTranscriptById(selectedTranscriptId)}
                disabled={!selectedTranscriptId || transcriptDirty || isBusy}
              >
                Wczytaj
              </Button>
            </div>

            {activeTranscript && (
              <div className="space-y-1 rounded border border-slate-200 bg-slate-50/60 p-2">
                <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] text-slate-600">
                  <span className="font-mono font-semibold text-slate-800">
                    {activeTranscript.transcript_id}
                  </span>
                  <span>
                    {TRANSCRIPT_ORIGIN_LABELS[activeTranscript.origin]}
                    {activeTranscript.transcription_model
                      ? ` · ${activeTranscript.transcription_model}`
                      : ""}
                  </span>
                </div>
                <textarea
                  aria-label="Treść transkrypcji do weryfikacji"
                  data-testid="transcript-edit-input"
                  value={transcriptDraft}
                  onChange={(e) => setTranscriptDraft(e.target.value)}
                  maxLength={MAX_TRANSCRIPT_CHARS}
                  rows={3}
                  className="w-full resize-y rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900 focus:border-blue-600 focus:outline-none focus:ring-1 focus:ring-blue-600"
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[10px] text-slate-500">
                    {transcriptDirty
                      ? "Niezapisane poprawki – zapisz lub cofnij przed analizą AI."
                      : "SHA-256 i pochodzenie nagrania są chronione."}
                  </span>
                  <div className="flex items-center gap-1">
                    {transcriptDirty && (
                      <Button
                        variant="ghost"
                        size="sm"
                        data-testid="revert-transcript-btn"
                        onClick={() => {
                          setTranscriptDraft(activeTranscript.text);
                          setLocalError(null);
                        }}
                        disabled={isBusy}
                      >
                        <Undo2 className="h-3 w-3" />
                        Cofnij zmiany
                      </Button>
                    )}
                    <Button
                      variant="secondary"
                      size="sm"
                      data-testid="save-transcript-btn"
                      onClick={() => void handleSaveTranscriptEdit()}
                      disabled={!transcriptDirty || !transcriptDraft.trim() || isBusy}
                    >
                      <Save className="h-3 w-3" />
                      Zapisz poprawki
                    </Button>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Provider & action bar */}
        <div className="space-y-1.5 rounded border border-slate-200 bg-slate-50 p-2">
          <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            <div className="space-y-0.5">
              <label htmlFor="assistant-provider" className="text-[10px] font-medium text-slate-600">
                Dostawca AI
              </label>
              <Select
                id="assistant-provider"
                data-testid="assistant-provider-select"
                value={provider}
                onChange={(e) => setProvider(e.target.value as AiProvider)}
                disabled={isBusy}
              >
                <option value="gemini">Gemini (opcjonalne, GEMINI_API_KEY)</option>
                <option value="ollama">Ollama (lokalne loopback)</option>
              </Select>
            </div>
            <div className="space-y-0.5">
              <label htmlFor="assistant-model" className="text-[10px] font-medium text-slate-600">
                {provider === "ollama" ? "Model Ollama (wymagany)" : "Model Gemini (opcjonalny)"}
              </label>
              <Input
                id="assistant-model"
                data-testid="assistant-model-input"
                value={activeModel}
                onChange={(e) => {
                  if (provider === "gemini") setGeminiModel(e.target.value);
                  else setOllamaModel(e.target.value);
                }}
                placeholder={provider === "ollama" ? "np. qwen2.5:7b" : "domyślny z backendu"}
                disabled={isBusy}
              />
            </div>
          </div>

          {provider === "ollama" && (
            <div className="space-y-0.5">
              <label htmlFor="assistant-ollama-url" className="text-[10px] font-medium text-slate-600">
                Adres lokalny Ollama (wyłącznie loopback)
              </label>
              <Input
                id="assistant-ollama-url"
                value={ollamaUrl}
                onChange={(e) => setOllamaUrl(e.target.value)}
                placeholder={DEFAULT_OLLAMA_URL}
                disabled={isBusy}
              />
            </div>
          )}

          <p className="text-[10px] text-slate-500">
            {provider === "gemini"
              ? "Wysyłka wyłącznie po kliknięciu, zawsze z store: false; klucz tylko w zmiennej GEMINI_API_KEY."
              : "Połączenie wyłącznie przez lokalny loopback; modele chmurowe są blokowane."}
          </p>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
            <Button
              variant="default"
              size="sm"
              data-testid="ai-propose-btn"
              onClick={() => void handlePropose()}
              disabled={!canPropose}
            >
              <Sparkles className="h-3 w-3" />
              {localBusy === "Generowanie propozycji AI…" ? "Generowanie…" : "Generuj propozycje"}
            </Button>
            {localBusy && localBusy !== "Generowanie propozycji AI…" && (
              <span className="text-[10px] font-medium text-blue-700">{localBusy}</span>
            )}
            {!modelIsValid && sessionId && (
              <span className="text-[10px] font-medium text-red-700">
                Model ma błędy walidacji
              </span>
            )}
            {selectedElementId && modelIsValid && (
              <span className="font-mono text-[10px] text-slate-500">
                kontekst: {selectedElementId}
              </span>
            )}
          </div>
        </div>

        {localError && (
          <div
            role="alert"
            className="flex items-start justify-between gap-2 rounded border border-red-300 bg-red-50 px-2 py-1.5 text-[11px] text-red-900"
          >
            <span className="flex items-start gap-1.5">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{localError}</span>
            </span>
            <button
              type="button"
              aria-label="Zamknij błąd asystenta"
              onClick={() => setLocalError(null)}
              className="rounded p-0.5 hover:bg-black/5 cursor-pointer"
            >
              <X className="h-3 w-3" />
            </button>
          </div>
        )}

        {localInfo && !localError && (
          <div
            role="status"
            className="flex items-start gap-1.5 rounded border border-emerald-300 bg-emerald-50 px-2 py-1.5 text-[11px] text-emerald-900"
          >
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{localInfo}</span>
          </div>
        )}
      </div>

      {/* Right column: proposals, questions, historical declarations */}
      <div className="min-h-0 space-y-2 overflow-y-auto pr-1">
        {!batch ? (
          <div className="rounded border border-dashed border-slate-300 bg-slate-50/70 p-3 text-[11px] text-slate-600 space-y-1">
            <div className="font-semibold text-slate-800">
              Tryb human-in-the-loop (AI nigdy nie zapisuje ani nie zatwierdza zmian)
            </div>
            <p>
              1. Wpisz notatkę tekstową lub zaimportuj/wybierz nagranie i sprawdź transkrypcję.
            </p>
            <p>2. Kliknij <strong>Generuj propozycje</strong> (wymagany jawny wybór użytkownika).</p>
            <p>
              3. Sprawdź pytania i ostrzeżenia, użyj <strong>Podgląd na rzucie</strong>, a dopiero
              potem świadomie kliknij <strong>Zatwierdź zmianę</strong> lub <strong>Odrzuć</strong>.
            </p>
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-1">
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="font-semibold text-slate-900">Wynik analizy</span>
                <Badge variant="neutral">
                  {batch.extractor_name}
                  {batch.extractor_model ? ` · ${batch.extractor_model}` : ""}
                </Badge>
                <span className="font-mono text-[10px] text-slate-500 tabular-nums">
                  r{batch.base_revision}
                </span>
                {isStaleBatch && (
                  <Badge variant="danger">
                    Nieaktualna rewizja (bieżąca r{currentRevision}) – wygeneruj ponownie
                  </Badge>
                )}
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onBatchChange(null)}
                disabled={isBusy}
                className="h-6 px-1.5 text-[10px]"
              >
                Wyczyść wyniki
              </Button>
            </div>

            {batch.issues.length > 0 && (
              <div className="rounded border border-red-300 bg-red-50 px-2.5 py-1.5 space-y-0.5">
                <div className="flex items-center gap-1 text-[11px] font-semibold text-red-900">
                  <AlertCircle className="h-3.5 w-3.5" />
                  Problemy walidacji wsadowej
                </div>
                {batch.issues.map((issue, i) => (
                  <p key={`${issue.code}-${i}`} className="text-[11px] text-red-800">
                    • <span className="font-mono text-[10px]">[{issue.code}]</span> {issue.message_pl}
                  </p>
                ))}
              </div>
            )}

            {batch.clarification_questions.length > 0 && (
              <div className="rounded border border-amber-300 bg-amber-50/70 px-2.5 py-1.5 space-y-1">
                <div className="flex items-center gap-1 text-[11px] font-semibold text-amber-950">
                  <HelpCircle className="h-3.5 w-3.5" />
                  Pytania doprecyzowujące ({batch.clarification_questions.length})
                </div>
                {batch.clarification_questions.map((q) => (
                  <div key={q.question_id} className="text-[11px] text-amber-950">
                    • {q.text_pl}{" "}
                    {q.element_id && (
                      <button
                        type="button"
                        onClick={() => onJumpToElementId(q.element_id!)}
                        className="font-mono text-[10px] font-semibold text-blue-700 underline cursor-pointer"
                      >
                        {q.element_id}
                      </button>
                    )}
                    {q.missing_field && (
                      <span className="ml-1 font-mono text-[10px] text-amber-800">
                        (brak: {q.missing_field})
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}

            <div className="space-y-1.5">
              <div className="text-[10px] font-semibold uppercase text-slate-500">
                Propozycje operacji ({batch.assessments.length})
              </div>
              {batch.assessments.length === 0 ? (
                <p className="text-[11px] text-slate-500">
                  Brak propozycji zmian geometrii lub parametrów dla tej notatki.
                </p>
              ) : (
                batch.assessments.map((assessment) => {
                  const p = assessment.proposal;
                  const dismissed = dismissedSet.has(p.proposal_id);
                  const canPreview =
                    !dismissed &&
                    !isStaleBatch &&
                    !isBusy &&
                    p.status === "ready_for_preview" &&
                    p.proposed_operation !== null;

                  return (
                    <div
                      key={p.proposal_id}
                      data-testid={`proposal-card-${p.proposal_id}`}
                      className={`rounded border px-2.5 py-2 space-y-1 ${
                        dismissed
                          ? "border-slate-200 bg-slate-50 opacity-70"
                          : p.status === "ready_for_preview"
                            ? "border-emerald-300 bg-white"
                            : p.status === "requires_clarification"
                              ? "border-amber-300 bg-amber-50/30"
                              : "border-red-200 bg-red-50/30"
                      }`}
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge
                            variant={dismissed ? "neutral" : proposalStatusBadgeVariant(p.status)}
                          >
                            {dismissed ? "Odrzucone przez użytkownika" : PROPOSAL_STATUS_LABELS[p.status]}
                          </Badge>
                          <Badge variant="neutral">{VALUE_ORIGIN_LABELS[p.value_origin]}</Badge>
                          {p.proposed_operation && (
                            <span className="text-[11px] font-semibold text-slate-900">
                              {operationTypeLabel(p.proposed_operation.operation)}
                            </span>
                          )}
                          {p.referenced_element_id && (
                            <button
                              type="button"
                              onClick={() => onJumpToElementId(p.referenced_element_id!)}
                              className="font-mono text-[10px] font-semibold text-blue-700 underline cursor-pointer"
                            >
                              {p.referenced_element_id}
                            </button>
                          )}
                        </div>

                        <div className="flex items-center gap-1">
                          {dismissed ? (
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => onRestoreProposal(p.proposal_id)}
                              disabled={isBusy}
                              className="h-6 px-2 text-[10px]"
                            >
                              Przywróć
                            </Button>
                          ) : (
                            <>
                              {p.status === "ready_for_preview" && (
                                <Button
                                  variant="default"
                                  size="sm"
                                  data-testid={`preview-proposal-${p.proposal_id}`}
                                  onClick={() => onPreviewProposal(assessment)}
                                  disabled={!canPreview}
                                  className="h-6 px-2 text-[11px]"
                                >
                                  <Eye className="h-3 w-3" />
                                  Podgląd na rzucie
                                </Button>
                              )}
                              <Button
                                variant="secondary"
                                size="sm"
                                data-testid={`dismiss-proposal-${p.proposal_id}`}
                                onClick={() => onDismissProposal(p.proposal_id)}
                                disabled={isBusy}
                                className="h-6 px-2 text-[11px]"
                              >
                                Odrzuć
                              </Button>
                            </>
                          )}
                        </div>
                      </div>

                      <p className="text-[11px] italic text-slate-600">„{p.raw_source_excerpt}”</p>
                      {assessment.preview && (
                        <p className="text-[11px] text-slate-800">
                          {assessment.preview.operation_summary_pl}
                        </p>
                      )}

                      {p.clarification_questions.map((q) => (
                        <p key={q.question_id} className="text-[11px] text-amber-900">
                          • Pytanie: {q.text_pl}
                        </p>
                      ))}
                      {p.issues.map((issue, idx) => (
                        <p key={`${issue.code}-${idx}`} className="text-[11px] text-red-800">
                          • <span className="font-mono text-[10px]">[{issue.code}]</span>{" "}
                          {issue.message_pl}
                        </p>
                      ))}
                      {p.warnings.map((w, idx) => (
                        <p
                          key={idx}
                          className="flex items-start gap-1 text-[11px] text-amber-800"
                        >
                          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                          <span>{w}</span>
                        </p>
                      ))}
                    </div>
                  );
                })
              )}
            </div>

            {batch.historical_declarations.length > 0 && (
              <div className="space-y-1">
                <div className="flex items-center gap-1 text-[10px] font-semibold uppercase text-slate-500">
                  <History className="h-3 w-3" />
                  Deklaracje historyczne – tylko do odczytu ({batch.historical_declarations.length})
                </div>
                {batch.historical_declarations.map((h) => (
                  <div
                    key={h.declaration_id}
                    className="rounded border border-slate-300 bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-700 space-y-0.5"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="neutral">Stan historyczny</Badge>
                      <Badge variant="warning">Niezweryfikowany</Badge>
                      <span className="font-medium text-slate-800">
                        {HISTORICAL_SUBJECT_LABELS[h.subject]}
                      </span>
                      {h.referenced_element_id && (
                        <span className="font-mono text-[10px] text-slate-500">
                          {h.referenced_element_id}
                        </span>
                      )}
                    </div>
                    <p className="italic text-slate-600">„{h.raw_source_excerpt}”</p>
                    <p className="text-[10px] text-slate-500">
                      Nie zmienia bieżącej geometrii modelu.
                    </p>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
