import type {
  AiPreviewProposalRequest,
  AiProposeRequest,
  AiProposeResponse,
  ApiErrorEnvelope,
  ApplyResponse,
  BuildingCreate,
  BuildingRecord,
  BuildingUpdate,
  CalibrateUnderlayRequest,
  CalibrateUnderlayResponse,
  BleParseRequest,
  BleProfilesResponse,
  BleRangefinderReading,
  CaptureImportRequest,
  CaptureImportResponse,
  CapturePreviewRequest,
  CapturePreviewResponse,
  CatalogBackupPayload,
  CatalogDeleteResponse,
  CatalogStats,
  ChangeLogResponse,
  CloneStateRequest,
  CloneStateResponse,
  CreateProjectResponse,
  CreateSnapshotRequest,
  CreateSnapshotResponse,
  DiffCompareRequest,
  DiffCompareResponse,
  DiffExportRequest,
  DocumentCategory,
  DossierMetadata,
  DossierResponse,
  DraftApartmentPreviewResponse,
  DraftIrregularRoomRequest,
  DraftRectRoomRequest,
  EditImpactPreview,
  EditOperation,
  ExportDocsRequest,
  FetchOrthophotoRequest,
  FetchUldkRequest,
  FieldNoteTranscript,
  HealthResponse,
  HistoryTransitionResponse,
  ImportContextRequest,
  ImportRecordingRequest,
  ImportRecordingResponse,
  ImportUnderlayRequest,
  ImportUnderlayResponse,
  InventoryFileIndex,
  OwnerKind,
  PhotoIndexRecord,
  PhotoListResponse,
  ProjectListResponse,
  PropertyDocumentRecord,
  ProposalAssessment,
  RecordingListResponse,
  RoomMeasurementInput,
  SaveResponse,
  SceneDTO,
  SearchResponse,
  SearchResultKind,
  SessionResponse,
  SiteContextRecord,
  TakeoffCalculateRequest,
  TakeoffExportRequest,
  TakeoffProfileResponse,
  TakeoffReport,
  TranscribeRequest,
  TranscribeResponse,
  TranscriptListResponse,
  UnderlayListResponse,
  UnitCreate,
  UnitRecord,
  UnitUpdate,
  UpdatePhotoRequest,
  UpdateTakeoffProfileRequest,
  UploadDocumentRequest,
  UploadPhotoRequest,
  UploadPhotoResponse,
  ValidationReport,
  VectorizationInput,
  PilotCase,
  PilotCaseEvaluation,
  PilotEvaluateRequest,
  PilotExportRequest,
  PilotListResponse,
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
    method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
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

function stripControlChars(value: string): string {
  let out = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code >= 0x20 && code !== 0x7f) out += value[i];
  }
  return out;
}

function parseDispositionFilename(disposition: string, fallbackFilename: string): string {
  const starMatch = disposition.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
  if (starMatch?.[1]) {
    try {
      const decoded = stripControlChars(decodeURIComponent(starMatch[1].trim()));
      const leaf = (decoded.split(/[\\/]/).pop() ?? "").trim();
      if (leaf && leaf !== "." && leaf !== "..") {
        return leaf;
      }
    } catch {
      // Fall back to ASCII filename
    }
  }
  const match = disposition.match(/filename="?([^";]+)"?/i);
  const rawName = stripControlChars(match?.[1] ?? fallbackFilename);
  const candidate = (rawName.split(/[\\/]/).pop() ?? "").trim();
  return !candidate || candidate === "." || candidate === ".." ? fallbackFilename : candidate;
}

async function downloadGetBlob(
  url: string,
  fallbackFilename: string,
): Promise<{ blob: Blob; filename: string; contentType: string }> {
  let res: Response;
  try {
    res = await fetch(url, {
      method: "GET",
      headers: {
        "X-Scan2Plan-Client": SCAN2PLAN_CLIENT_HEADER,
      },
    });
  } catch {
    throw new ApiError(
      0,
      "NETWORK_ERROR",
      "Brak połączenia z lokalnym serwerem Scan2Plan AI podczas pobierania pliku.",
    );
  }
  if (!res.ok) {
    throw await parseErrorResponse(res);
  }
  const filename = parseDispositionFilename(
    res.headers.get("content-disposition") ?? "",
    fallbackFilename,
  );
  return {
    blob: await res.blob(),
    filename,
    contentType: res.headers.get("content-type") ?? "application/octet-stream",
  };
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
  const filename = parseDispositionFilename(
    res.headers.get("content-disposition") ?? "",
    fallbackFilename,
  );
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

  // ---- Local Property Catalog (v0.8 – TASK 008D) -------------------------

  catalogStats: (signal?: AbortSignal) =>
    requestJson<CatalogStats>("/api/catalog/stats", { signal }),

  catalogReindex: () =>
    requestJson<CatalogStats>("/api/catalog/reindex", { method: "POST", body: {} }),

  catalogSearch: (
    query: string,
    opts?: { kind?: SearchResultKind | null; limit?: number },
    signal?: AbortSignal,
  ) => {
    const params = new URLSearchParams();
    params.set("q", query);
    if (opts?.kind) params.set("kind", opts.kind);
    if (opts?.limit !== undefined) params.set("limit", String(opts.limit));
    return requestJson<SearchResponse>(`/api/catalog/search?${params.toString()}`, { signal });
  },

  catalogExportBackup: () =>
    downloadGetBlob("/api/catalog/backup", "scan2plan_catalog_backup.json"),

  catalogImportBackup: (payload: CatalogBackupPayload, overwriteExisting = false) =>
    requestJson<CatalogStats>("/api/catalog/backup/import", {
      method: "POST",
      body: { payload, overwrite_existing: overwriteExisting },
    }),

  catalogListBuildings: (signal?: AbortSignal) =>
    requestJson<BuildingRecord[]>("/api/catalog/buildings", { signal }),

  catalogCreateBuilding: (payload: BuildingCreate) =>
    requestJson<BuildingRecord>("/api/catalog/buildings", { method: "POST", body: payload }),

  catalogUpdateBuilding: (buildingId: string, payload: BuildingUpdate) =>
    requestJson<BuildingRecord>(
      `/api/catalog/buildings/${encodeURIComponent(buildingId)}`,
      { method: "PATCH", body: payload },
    ),

  catalogDeleteBuilding: (buildingId: string, force = false) =>
    requestJson<CatalogDeleteResponse>(
      `/api/catalog/buildings/${encodeURIComponent(buildingId)}?force=${force ? "true" : "false"}`,
      { method: "DELETE" },
    ),

  catalogListUnits: (buildingId?: string | null, signal?: AbortSignal) => {
    const qs = buildingId ? `?building_id=${encodeURIComponent(buildingId)}` : "";
    return requestJson<UnitRecord[]>(`/api/catalog/units${qs}`, { signal });
  },

  catalogCreateUnit: (payload: UnitCreate) =>
    requestJson<UnitRecord>("/api/catalog/units", { method: "POST", body: payload }),

  catalogUpdateUnit: (unitId: string, payload: UnitUpdate) =>
    requestJson<UnitRecord>(`/api/catalog/units/${encodeURIComponent(unitId)}`, {
      method: "PATCH",
      body: payload,
    }),

  catalogDeleteUnit: (unitId: string, force = false) =>
    requestJson<CatalogDeleteResponse>(
      `/api/catalog/units/${encodeURIComponent(unitId)}?force=${force ? "true" : "false"}`,
      { method: "DELETE" },
    ),

  catalogListInventoryFiles: (unitId?: string | null, signal?: AbortSignal) => {
    const qs = unitId ? `?unit_id=${encodeURIComponent(unitId)}` : "";
    return requestJson<InventoryFileIndex[]>(`/api/catalog/inventory-files${qs}`, { signal });
  },

  catalogLinkInventoryFile: (relativePath: string, unitId: string) =>
    requestJson<{ linked: boolean; relative_path: string; unit_id: string }>(
      "/api/catalog/inventory-files/link",
      { method: "POST", body: { relative_path: relativePath, unit_id: unitId } },
    ),

  catalogUnlinkInventoryFile: (relativePath: string) =>
    requestJson<{ unlinked: boolean; relative_path: string }>(
      "/api/catalog/inventory-files/unlink",
      { method: "POST", body: { relative_path: relativePath } },
    ),

  catalogListPhotos: (unitId?: string | null, signal?: AbortSignal) => {
    const qs = unitId ? `?unit_id=${encodeURIComponent(unitId)}` : "";
    return requestJson<PhotoIndexRecord[]>(`/api/catalog/photos${qs}`, { signal });
  },

  catalogListDocuments: (
    opts?: { ownerKind?: OwnerKind | null; ownerId?: string | null; category?: DocumentCategory | null },
    signal?: AbortSignal,
  ) => {
    const params = new URLSearchParams();
    if (opts?.ownerKind) params.set("owner_kind", opts.ownerKind);
    if (opts?.ownerId) params.set("owner_id", opts.ownerId);
    if (opts?.category) params.set("category", opts.category);
    const qs = params.toString();
    return requestJson<PropertyDocumentRecord[]>(`/api/catalog/documents${qs ? `?${qs}` : ""}`, {
      signal,
    });
  },

  catalogUploadDocument: (payload: UploadDocumentRequest) =>
    requestJson<PropertyDocumentRecord>("/api/catalog/documents", {
      method: "POST",
      body: payload,
    }),

  catalogDeleteDocument: (documentId: string) =>
    requestJson<CatalogDeleteResponse>(
      `/api/catalog/documents/${encodeURIComponent(documentId)}`,
      { method: "DELETE" },
    ),

  catalogDocumentFileUrl: (documentId: string) =>
    `/api/catalog/documents/${encodeURIComponent(documentId)}/file`,

  catalogListContexts: (
    opts?: { ownerKind?: OwnerKind | null; ownerId?: string | null },
    signal?: AbortSignal,
  ) => {
    const params = new URLSearchParams();
    if (opts?.ownerKind) params.set("owner_kind", opts.ownerKind);
    if (opts?.ownerId) params.set("owner_id", opts.ownerId);
    const qs = params.toString();
    return requestJson<SiteContextRecord[]>(`/api/catalog/contexts${qs ? `?${qs}` : ""}`, {
      signal,
    });
  },

  catalogImportContext: (payload: ImportContextRequest) =>
    requestJson<SiteContextRecord>("/api/catalog/contexts/import", {
      method: "POST",
      body: payload,
    }),

  catalogFetchUldk: (payload: FetchUldkRequest) =>
    requestJson<SiteContextRecord>("/api/catalog/contexts/fetch-uldk", {
      method: "POST",
      body: payload,
    }),

  catalogFetchOrthophoto: (payload: FetchOrthophotoRequest) =>
    requestJson<SiteContextRecord>("/api/catalog/contexts/fetch-orthophoto", {
      method: "POST",
      body: payload,
    }),

  catalogUpdateContextNorthAngle: (contextId: string, northAngleDeg: number | null) =>
    requestJson<SiteContextRecord>(
      `/api/catalog/contexts/${encodeURIComponent(contextId)}/north-angle`,
      { method: "PATCH", body: { north_angle_deg: northAngleDeg } },
    ),

  catalogDeleteContext: (contextId: string) =>
    requestJson<CatalogDeleteResponse>(
      `/api/catalog/contexts/${encodeURIComponent(contextId)}`,
      { method: "DELETE" },
    ),

  catalogContextAssetUrl: (contextId: string) =>
    `/api/catalog/contexts/${encodeURIComponent(contextId)}/asset`,

  getTakeoffProfile: (sessionId: string) =>
    requestJson<TakeoffProfileResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/takeoff-profile`,
    ),

  updateTakeoffProfile: (sessionId: string, body: UpdateTakeoffProfileRequest) =>
    requestJson<TakeoffProfileResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/takeoff-profile`,
      { method: "PUT", body },
    ),

  calculateTakeoff: (sessionId: string, body: TakeoffCalculateRequest) =>
    requestJson<TakeoffReport>(
      `/api/sessions/${encodeURIComponent(sessionId)}/takeoff/calculate`,
      { method: "POST", body },
    ),

  exportTakeoff: (sessionId: string, body: TakeoffExportRequest) =>
    downloadPostBlob(
      `/api/sessions/${encodeURIComponent(sessionId)}/takeoff/export`,
      body,
      `przedmiar.${body.format}`,
    ),

  listPilots: (signal?: AbortSignal) =>
    requestJson<PilotListResponse>("/api/pilots", { signal }),

  createPilot: (pilotCase: Partial<PilotCase> & Pick<PilotCase, "case_id" | "title">) =>
    requestJson<PilotCaseEvaluation>("/api/pilots", {
      method: "POST",
      body: pilotCase,
    }),

  getPilot: (caseId: string, signal?: AbortSignal) =>
    requestJson<PilotCaseEvaluation>(`/api/pilots/${encodeURIComponent(caseId)}`, { signal }),

  updatePilot: (caseId: string, pilotCase: PilotCase) =>
    requestJson<PilotCaseEvaluation>(`/api/pilots/${encodeURIComponent(caseId)}`, {
      method: "PUT",
      body: pilotCase,
    }),

  deletePilot: (caseId: string) =>
    requestJson<void>(`/api/pilots/${encodeURIComponent(caseId)}`, {
      method: "DELETE",
    }),

  evaluatePilot: (caseId: string, body: PilotEvaluateRequest) =>
    requestJson<PilotCaseEvaluation>(`/api/pilots/${encodeURIComponent(caseId)}/evaluate`, {
      method: "POST",
      body,
    }),

  exportPilotCohort: (body: PilotExportRequest) =>
    downloadPostBlob("/api/pilots/export", body, `raport_pilotazowy_zbiorczy.${body.format}`),

  exportSinglePilot: (caseId: string, body: PilotExportRequest) =>
    downloadPostBlob(
      `/api/pilots/${encodeURIComponent(caseId)}/export`,
      body,
      `pilot_${caseId}.${body.format}`,
    ),

  getBleProfiles: (signal?: AbortSignal) =>
    requestJson<BleProfilesResponse>("/api/captures/ble-profiles", { signal }),

  parseBleFrame: (body: BleParseRequest) =>
    requestJson<BleRangefinderReading>("/api/captures/parse-ble", {
      method: "POST",
      body,
    }),

  previewCapture: (body: CapturePreviewRequest, signal?: AbortSignal) =>
    requestJson<CapturePreviewResponse>("/api/captures/preview", {
      method: "POST",
      body,
      signal,
    }),

  importCapture: (body: CaptureImportRequest) =>
    requestJson<CaptureImportResponse>("/api/captures/import", {
      method: "POST",
      body,
    }),
};

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result ?? "");
      const idx = result.indexOf(",");
      if (idx < 0) {
        reject(new Error("Nie udało się zakodować wybranego pliku (brak nagłówka base64)."));
        return;
      }
      resolve(result.slice(idx + 1));
    };
    reader.onerror = () => reject(new Error("Nie udało się odczytać wybranego pliku."));
    reader.onabort = () => reject(new Error("Przerwano odczyt wybranego pliku."));
    reader.readAsDataURL(file);
  });
}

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
