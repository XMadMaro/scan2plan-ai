import type {
  ApartmentState,
  HistoricalSubject,
  MeasurementSource,
  OpeningType,
  PhotoElementKind,
  ProposalStatus,
  StructuralType,
  SwingDirection,
  TranscriptOrigin,
  ValidationSeverity,
  ValueOrigin,
  VerificationStatus,
} from "@/types/api";

export const SOURCE_LABELS: Record<MeasurementSource, string> = {
  manual_measurement: "Pomiar ręczny",
  laser_measurement: "Dalmierz laserowy",
  roomplan: "Apple RoomPlan",
  arkit: "ARKit",
  arcore: "ARCore",
  imported_pdf: "Importowany PDF",
  imported_dxf: "Importowany DXF",
  archived_document: "Dokument archiwalny",
  user_statement: "Deklaracja użytkownika",
  video_estimation: "Estymacja z filmu",
  ai_estimation: "Propozycja AI",
  calculated: "Wyliczone przez program",
};

export const STATUS_LABELS: Record<VerificationStatus, string> = {
  unknown: "Nieokreślony",
  estimated: "Szacowany",
  unverified: "Niezweryfikowany",
  measured: "Zmierzony",
  cross_checked: "Zweryfikowany krzyżowo",
  approved: "Zatwierdzony (w aplikacji)",
  rejected: "Odrzucony",
};

export const STRUCTURAL_TYPE_LABELS: Record<StructuralType, string> = {
  unknown: "Nieznany (do weryfikacji)",
  partition: "Działowa",
  load_bearing: "Nośna (wymaga oceny)",
  other: "Inna",
};

export const OPENING_TYPE_LABELS: Record<OpeningType, string> = {
  door: "Drzwi",
  window: "Okno",
  passage: "Przejście",
};

export const SWING_LABELS: Record<SwingDirection, string> = {
  unknown: "Nieznany",
  inward_left: "Do środka – lewe",
  inward_right: "Do środka – prawe",
  outward_left: "Na zewnątrz – lewe",
  outward_right: "Na zewnątrz – prawe",
  sliding: "Przesuwne",
  none: "Brak skrzydła",
};

export const STATE_LABELS: Record<ApartmentState | string, string> = {
  archival: "Archiwalny",
  observed: "Zaobserwowany",
  proposed: "Projektowany",
  as_built: "Powykonawczy",
};

export const SEVERITY_LABELS: Record<ValidationSeverity, string> = {
  ERROR: "Błąd blokujący",
  WARNING: "Ostrzeżenie",
  INFO: "Informacja",
};

export const EDIT_SOURCE_OPTIONS: MeasurementSource[] = [
  "manual_measurement",
  "laser_measurement",
  "roomplan",
  "arkit",
  "arcore",
  "imported_pdf",
  "imported_dxf",
  "archived_document",
  "user_statement",
  "video_estimation",
  "ai_estimation",
  "calculated",
];

export const EDIT_STATUS_OPTIONS: VerificationStatus[] = [
  "unknown",
  "estimated",
  "unverified",
  "measured",
  "cross_checked",
  "rejected",
];

export const ALL_STATUS_OPTIONS: VerificationStatus[] = [
  "unknown",
  "estimated",
  "unverified",
  "measured",
  "cross_checked",
  "approved",
  "rejected",
];

export const STRUCTURAL_OPTIONS: StructuralType[] = ["unknown", "partition", "load_bearing", "other"];
export const OPENING_OPTIONS: OpeningType[] = ["door", "window", "passage"];
export const SWING_OPTIONS: SwingDirection[] = [
  "unknown",
  "inward_left",
  "inward_right",
  "outward_left",
  "outward_right",
  "sliding",
  "none",
];

export function statusBadgeVariant(
  status: VerificationStatus,
): "default" | "success" | "warning" | "danger" | "neutral" | "info" {
  switch (status) {
    case "approved":
      return "success";
    case "cross_checked":
      return "info";
    case "measured":
      return "default";
    case "estimated":
    case "unverified":
    case "unknown":
      return "warning";
    case "rejected":
      return "danger";
  }
}

export function severityBadgeVariant(
  severity: ValidationSeverity,
): "danger" | "warning" | "info" {
  if (severity === "ERROR") return "danger";
  if (severity === "WARNING") return "warning";
  return "info";
}

export function operationTypeLabel(op: string): string {
  const map: Record<string, string> = {
    move_vertex: "Przesunięcie narożnika",
    resize_segment: "Zmiana długości odcinka",
    move_coupled_wall_end: "Korekta wspólnej ściany",
    translate_wall_rigid: "Sztywne przesunięcie ściany",
    update_room: "Właściwości pomieszczenia",
    update_segment: "Właściwości odcinka",
    update_wall: "Właściwości ściany",
    add_opening: "Dodanie otworu",
    update_opening: "Edycja otworu",
    delete_opening: "Usunięcie otworu",
    set_verification_status: "Status weryfikacji",
    undo: "Cofnięcie (Undo)",
    redo: "Ponowienie (Redo)",
  };
  return map[op] ?? op;
}

export const PROPOSAL_STATUS_LABELS: Record<ProposalStatus, string> = {
  ready_for_preview: "Gotowe do podglądu",
  requires_clarification: "Wymaga doprecyzowania",
  blocked_policy: "Zablokowane polityką",
  rejected: "Odrzucone",
};

export function proposalStatusBadgeVariant(
  status: ProposalStatus,
): "default" | "success" | "warning" | "danger" | "neutral" | "info" {
  switch (status) {
    case "ready_for_preview":
      return "success";
    case "requires_clarification":
      return "warning";
    case "blocked_policy":
    case "rejected":
      return "danger";
  }
}

export const VALUE_ORIGIN_LABELS: Record<ValueOrigin, string> = {
  user_statement: "Deklaracja użytkownika",
  ai_estimation: "Propozycja AI",
};

export const HISTORICAL_SUBJECT_LABELS: Record<HistoricalSubject, string> = {
  wall: "Ściana",
  opening: "Otwór",
  room: "Pomieszczenie",
  other: "Inny element",
};

export const TRANSCRIPT_ORIGIN_LABELS: Record<TranscriptOrigin, string> = {
  audio: "Nagranie audio",
  video: "Audio z filmu",
  typed_text: "Notatka tekstowa",
};

export const PHOTO_ELEMENT_KIND_LABELS: Record<PhotoElementKind, string> = {
  general: "Ogólne (cały lokal)",
  room: "Pomieszczenie",
  wall: "Ściana",
  opening: "Otwór",
  segment: "Odcinek",
};
