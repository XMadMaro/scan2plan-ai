import type {
  AiPreviewProposalRequest,
  AiProposeRequest,
  AiProposeResponse,
  ApiErrorEnvelope,
  ApplyResponse,
  CalibrateUnderlayRequest,
  CalibrateUnderlayResponse,
  ChangeLogResponse,
  CloneStateRequest,
  CloneStateResponse,
  CreateProjectResponse,
  CreateSnapshotRequest,
  CreateSnapshotResponse,
  DiffCompareRequest,
  DiffCompareResponse,
  DiffExportRequest,
  DossierMetadata,
  DossierResponse,
  DraftApartmentPreviewResponse,
  DraftIrregularRoomRequest,
  DraftRectRoomRequest,
  EditImpactPreview,
  EditOperation,
  ExportDocsRequest,
  FieldNoteTranscript,
  HealthResponse,
  HistoryTransitionResponse,
  ImportRecordingRequest,
  ImportRecordingResponse,
  ImportUnderlayRequest,
  ImportUnderlayResponse,
  PhotoListResponse,
  ProjectListResponse,
  ProposalAssessment,
  RecordingListResponse,
  RoomMeasurementInput,
  SaveResponse,
  SceneDTO,
  SessionResponse,
  TranscribeRequest,
  TranscribeResponse,
  TranscriptListResponse,
  UnderlayListResponse,
  UpdatePhotoRequest,
  UploadPhotoRequest,
  UploadPhotoResponse,
  ValidationReport,
  VectorizationInput,
} from "@/types/api";

export const SCAN2PLAN_CLIENT_HEADER = "local-editor";

export class ApiError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly details?: unknown;

  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function parseErrorResponse(res: Response): Promise<ApiError> {
  try {
    const data = (await res.json()) as Partial<ApiErrorEnvelope>;
    if (data && data.error && typeof data.error.message === "string") {
      return new ApiError(
        res.status,
        data.error.code || `HTTP_${res.status}`,
        data.error.message,
        data.error.details,
      );
    }
  } catch {
    // Non-JSON error body
  }
  return new ApiError(res.status, `HTTP_${res.status}`, `Błąd serwera lokalnego (HTTP ${res.status}).`);
}

async function requestJson<T>(
  path: string,
  options: {
    method?: "GET" | "POST" | "PUT" | "DELETE";
    body?: unknown;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = {
    "X-Scan2Plan-Client": SCAN2PLAN_CLIENT_HEADER,
  };
  let body: string | undefined;
  if (method !== "GET" && method !== "DELETE") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body ?? {});
  }

  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers,
      body,
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      0,
      "NETWORK_ERROR",
      "Brak połączenia z lokalnym serwerem Scan2Plan AI (sprawdź czy działa backend na 127.0.0.1:8000).",
    );
  }

  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

async function downloadPostBlob(
  url: string,
  body: unknown,
  fallbackFilename: string,
): Promise<{ blob: Blob; filename: string; contentType: string }> {
  let res: Response;
  try {
    res = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Scan2Plan-Client": SCAN2PLAN_CLIENT_HEADER,
      },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(
      0,
      "NETWORK_ERROR",
      "Brak połączenia z lokalnym serwerem Scan2Plan AI podczas eksportu dokumentu.",
    );
  }
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const disposition = res.headers.get("content-disposition") ?? "";
  const match = disposition.match(/filename="?([^";]+)"?/i);
  const rawName = match?.[1] ?? fallbackFilename;
  const candidate = (rawName.split(/[\\/]/).pop() ?? "").trim();
  const filename =
    !candidate || candidate === "." || candidate === ".." ? fallbackFilename : candidate;
  return {
    blob: await res.blob(),
    filename,
    contentType: res.headers.get("content-type") ?? "application/octet-stream",
  };
}

export const scan2planApi = {
  getHealth: (signal?: AbortSignal) => requestJson<HealthResponse>("/api/health", { signal }),

  listProjects: (signal?: AbortSignal) =>
    requestJson<ProjectListResponse>("/api/projects", { signal }),

  openSession: (relativePath: string) =>
    requestJson<SessionResponse>("/api/sessions", {
      method: "POST",
      body: { relative_path: relativePath },
    }),

  getSession: (sessionId: string, signal?: AbortSignal) =>
    requestJson<SessionResponse>(`/api/sessions/${encodeURIComponent(sessionId)}`, { signal }),

  closeSession: (sessionId: string) =>
    requestJson<void>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    }),

  getScene: (sessionId: string, signal?: AbortSignal) =>
    requestJson<SceneDTO>(`/api/sessions/${encodeURIComponent(sessionId)}/scene`, { signal }),

  getValidation: (sessionId: string, signal?: AbortSignal) =>
    requestJson<ValidationReport>(`/api/sessions/${encodeURIComponent(sessionId)}/validation`, {
      signal,
    }),

  previewEdit: (sessionId: string, operation: EditOperation) =>
    requestJson<EditImpactPreview>(`/api/sessions/${encodeURIComponent(sessionId)}/preview`, {
      method: "POST",
      body: operation,
    }),

  applyEdit: (sessionId: string, payload: { operation?: EditOperation; preview_id?: string }) =>
    requestJson<ApplyResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/apply`, {
      method: "POST",
      body: payload,
    }),

  undo: (sessionId: string) =>
    requestJson<HistoryTransitionResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/undo`, {
      method: "POST",
      body: {},
    }),

  redo: (sessionId: string) =>
    requestJson<HistoryTransitionResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/redo`, {
      method: "POST",
      body: {},
    }),

  save: (sessionId: string, forceOverwrite = false) =>
    requestJson<SaveResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/save`, {
      method: "POST",
      body: { force_overwrite: forceOverwrite },
    }),

  saveAs: (sessionId: string, relativePath: string, overwrite = false) =>
    requestJson<SaveResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/save-as`, {
      method: "POST",
      body: { relative_path: relativePath, overwrite },
    }),

  underlayImageUrl: (sessionId: string, cacheKey: string | number) =>
    `/api/sessions/${encodeURIComponent(sessionId)}/underlay/image?k=${encodeURIComponent(String(cacheKey))}`,

  createProject: (
    relativePath: string,
    apartment: Record<string, unknown>,
    overwrite = false,
    openSession = true,
  ) =>
    requestJson<CreateProjectResponse>("/api/projects", {
      method: "POST",
      body: {
        relative_path: relativePath,
        apartment,
        overwrite,
        open_session: openSession,
      },
    }),

  listUnderlays: (signal?: AbortSignal) =>
    requestJson<UnderlayListResponse>("/api/underlays", { signal }),

  importUnderlay: (payload: ImportUnderlayRequest) =>
    requestJson<ImportUnderlayResponse>("/api/underlays/import", {
      method: "POST",
      body: payload,
    }),

  underlayPreviewUrl: (relativePath: string, cacheKey?: string | number) =>
    `/api/underlays/preview?path=${encodeURIComponent(relativePath)}${
      cacheKey !== undefined ? `&k=${encodeURIComponent(String(cacheKey))}` : ""
    }`,

  calibrateUnderlay: (payload: CalibrateUnderlayRequest) =>
    requestJson<CalibrateUnderlayResponse>("/api/underlays/calibrate", {
      method: "POST",
      body: payload,
    }),

  previewRectangleDraft: (payload: DraftRectRoomRequest) =>
    requestJson<DraftApartmentPreviewResponse>("/api/draft/preview/rectangle", {
      method: "POST",
      body: payload,
    }),

  previewIrregularDraft: (payload: DraftIrregularRoomRequest) =>
    requestJson<DraftApartmentPreviewResponse>("/api/draft/preview/irregular", {
      method: "POST",
      body: payload,
    }),

  previewTriangulateDraft: (payload: RoomMeasurementInput) =>
    requestJson<DraftApartmentPreviewResponse>("/api/draft/preview/triangulate", {
      method: "POST",
      body: payload,
    }),

  previewVectorizeDraft: (payload: VectorizationInput) =>
    requestJson<DraftApartmentPreviewResponse>("/api/draft/preview/vectorize", {
      method: "POST",
      body: payload,
    }),

  listRecordings: (signal?: AbortSignal) =>
    requestJson<RecordingListResponse>("/api/recordings", { signal }),

  importRecording: (payload: ImportRecordingRequest) =>
    requestJson<ImportRecordingResponse>("/api/recordings/import", {
      method: "POST",
      body: payload,
    }),

  listTranscripts: (signal?: AbortSignal) =>
    requestJson<TranscriptListResponse>("/api/transcripts", { signal }),

  getTranscript: (transcriptId: string, signal?: AbortSignal) =>
    requestJson<FieldNoteTranscript>(`/api/transcripts/${encodeURIComponent(transcriptId)}`, {
      signal,
    }),

  updateTranscript: (transcriptId: string, text: string) =>
    requestJson<FieldNoteTranscript>(`/api/transcripts/${encodeURIComponent(transcriptId)}`, {
      method: "PUT",
      body: { text },
    }),

  transcribeRecording: (payload: TranscribeRequest) =>
    requestJson<TranscribeResponse>("/api/transcripts/transcribe", {
      method: "POST",
      body: payload,
    }),

  aiPropose: (sessionId: string, payload: AiProposeRequest) =>
    requestJson<AiProposeResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/ai/propose`, {
      method: "POST",
      body: payload,
    }),

  aiPreviewProposal: (sessionId: string, payload: AiPreviewProposalRequest) =>
    requestJson<ProposalAssessment>(`/api/sessions/${encodeURIComponent(sessionId)}/ai/preview`, {
      method: "POST",
      body: payload,
    }),

  getDossier: (sessionId: string, signal?: AbortSignal) =>
    requestJson<DossierResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/dossier`, {
      signal,
    }),

  updateDossier: (sessionId: string, metadata: DossierMetadata) =>
    requestJson<DossierResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/dossier`, {
      method: "PUT",
      body: { metadata },
    }),

  listPhotos: (sessionId: string, signal?: AbortSignal) =>
    requestJson<PhotoListResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/photos`, {
      signal,
    }),

  uploadPhoto: (sessionId: string, payload: UploadPhotoRequest) =>
    requestJson<UploadPhotoResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/photos`, {
      method: "POST",
      body: payload,
    }),

  updatePhoto: (sessionId: string, photoId: string, payload: UpdatePhotoRequest) =>
    requestJson<PhotoListResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/photos/${encodeURIComponent(photoId)}`,
      {
        method: "PUT",
        body: payload,
      },
    ),

  deletePhoto: (sessionId: string, photoId: string) =>
    requestJson<PhotoListResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/photos/${encodeURIComponent(photoId)}`,
      {
        method: "DELETE",
      },
    ),

  photoImageUrl: (sessionId: string, photoId: string, cacheKey?: string | number) =>
    `/api/sessions/${encodeURIComponent(sessionId)}/photos/${encodeURIComponent(photoId)}/image${
      cacheKey !== undefined ? `?k=${encodeURIComponent(String(cacheKey))}` : ""
    }`,

  exportArtifact(
    sessionId: string,
    params: {
      format: "dxf" | "pdf" | "svg" | "json";
      scale: 20 | 50 | 100 | null;
      paper: "A4" | "A3";
      include_underlay: boolean;
    },
  ): Promise<{ blob: Blob; filename: string; contentType: string }> {
    return downloadPostBlob(
      `/api/sessions/${encodeURIComponent(sessionId)}/export`,
      params,
      `scan2plan_export.${params.format}`,
    );
  },

  exportDocsArtifact(
    sessionId: string,
    params: ExportDocsRequest,
  ): Promise<{ blob: Blob; filename: string; contentType: string }> {
    const ext = params.format === "photos_pdf" ? "pdf" : params.format;
    const suffix = params.format === "photos_pdf" ? "_dokumentacja_foto" : "";
    return downloadPostBlob(
      `/api/sessions/${encodeURIComponent(sessionId)}/export-docs`,
      params,
      `scan2plan_export${suffix}.${ext}`,
    );
  },

  cloneState: (sessionId: string, payload: CloneStateRequest) =>
    requestJson<CloneStateResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/clone-state`, {
      method: "POST",
      body: payload,
    }),

  getChangeLog: (sessionId: string, signal?: AbortSignal) =>
    requestJson<ChangeLogResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/change-log`, {
      signal,
    }),

  createSnapshot: (sessionId: string, payload: CreateSnapshotRequest) =>
    requestJson<CreateSnapshotResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/snapshots`, {
      method: "POST",
      body: payload,
    }),

  compareDiff: (payload: DiffCompareRequest) =>
    requestJson<DiffCompareResponse>("/api/diff/compare", {
      method: "POST",
      body: payload,
    }),

  exportDiffArtifact(
    params: DiffExportRequest,
  ): Promise<{ blob: Blob; filename: string; contentType: string }> {
    const ext = params.format === "report_pdf" ? "pdf" : params.format;
    const suffix = params.format === "report_pdf" ? "_raport_roznic" : "_roznice";
    return downloadPostBlob("/api/diff/export", params, `scan2plan${suffix}.${ext}`);
  },
};

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
