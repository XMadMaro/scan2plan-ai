import type {
  ApartmentState,
  BleProfileName,
  CaptureMethod,
  CaptureRoomMode,
  CeilingFinishKind,
  ChangeEventKind,
  ChangeKind,
  ChecklistStatus,
  DiffExportFormat,
  DiffViewMode,
  DocumentCategory,
  EquipmentKind,
  FeedbackSeverity,
  FloorFinishKind,
  HistoricalSubject,
  MatchMethod,
  MaterialCategory,
  MaterialUnit,
  MeasurementSource,
  OfflineContextSourceKind,
  OpeningChangeKind,
  OpeningDeductionMode,
  OpeningType,
  OwnerKind,
  ParticipantRole,
  PhotoElementKind,
  PilotStatus,
  ProposalStatus,
  SearchResultKind,
  SiteContextSourceKind,
  StructuralType,
  StructuralWarningSeverity,
  SwingDirection,
  TakeoffWarningSeverity,
  TimePhase,
  TranscriptOrigin,
  ValidationSeverity,
  ValueOrigin,
  VerificationStatus,
  WallFinishKind,
  WasteRates,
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

export const DIFF_VIEW_LABELS: Record<DiffViewMode, string> = {
  demolition: "Rzut wyburzeń",
  new_elements: "Rzut nowych elementów",
  combined: "Porównanie łączne",
};

export const CHANGE_KIND_LABELS: Record<ChangeKind, string> = {
  unchanged: "Bez zmian",
  modified: "Zmodyfikowano",
  added: "Nowy",
  removed: "Usunięty / wyburzony",
};

export const OPENING_CHANGE_LABELS: Record<OpeningChangeKind, string> = {
  unchanged: "Bez zmian",
  modified: "Zmodyfikowano",
  added: "Nowy (w nowej ścianie)",
  removed: "Usunięty (ze ścianą)",
  bricked_up: "Zamurowany",
  pierced: "Wykuty (w istniejącej ścianie)",
};

export const MATCH_METHOD_LABELS: Record<MatchMethod, string> = {
  id: "ID",
  geometry: "Geometria",
  none: "Brak pary",
};

export const DIFF_WARNING_SEVERITY_LABELS: Record<StructuralWarningSeverity, string> = {
  WARNING: "Ostrzeżenie",
  CRITICAL: "Krytyczne",
};

export const CHANGE_EVENT_LABELS: Record<ChangeEventKind, string> = {
  saved: "Zapis pliku",
  saved_as: "Zapis jako nowy plik",
  cloned_from: "Klon stanu",
  snapshot_created: "Utworzenie snapshotu",
  restored_notice: "Przywrócenie",
};

export const DIFF_EXPORT_FORMAT_LABELS: Record<DiffExportFormat, string> = {
  json: "JSON – Dane porównania (ApartmentDiff)",
  svg: "SVG – Rzut różnicowy (szrafury B&W)",
  dxf: "DXF R2010 – Warstwy wyburzeń i nowych elementów (mm)",
  pdf: "PDF – Rzut różnicowy (poglądowy lub w skali)",
  report_pdf: "PDF – Raport różnic i ostrzeżeń",
  xlsx: "XLSX – Zestawienie różnic (5 arkuszy, .[docs])",
  docx: "DOCX – Opis różnic z podglądami PNG (.[docs])",
  zip: "ZIP – Kompletna paczka różnicowa SHA-256",
};

export function changeKindBadgeVariant(
  kind: ChangeKind | OpeningChangeKind,
): "neutral" | "warning" | "success" | "danger" {
  switch (kind) {
    case "added":
    case "pierced":
      return "success";
    case "removed":
    case "bricked_up":
      return "danger";
    case "modified":
      return "warning";
    case "unchanged":
      return "neutral";
  }
}

export const GEOPORTAL_DISCLAIMER_PL =
  "Dane poglądowe GUGiK / Geoportal – nie zastępują pomiaru geodezyjnego ani dokumentacji projektowej.";

export const OWNER_KIND_LABELS: Record<OwnerKind, string> = {
  building: "Budynek",
  unit: "Lokal",
};

export const DOCUMENT_CATEGORY_LABELS: Record<DocumentCategory, string> = {
  protocol: "Protokół",
  permit: "Pozwolenie / decyzja",
  project: "Projekt / rzut",
  contract: "Umowa",
  photo_archive: "Archiwum zdjęć",
  note: "Notatka",
  other: "Inny",
};

export const SITE_CONTEXT_SOURCE_LABELS: Record<SiteContextSourceKind, string> = {
  uldk: "GUGiK ULDK (działka)",
  bdot10k: "BDOT10k (import lokalny)",
  orthophoto: "Ortofotomapa (ORTO WMS 1.1.1)",
  local_import: "Import lokalny (offline)",
};

export const OFFLINE_CONTEXT_SOURCE_LABELS: Record<OfflineContextSourceKind, string> = {
  local_import: "Import lokalny (offline)",
  bdot10k: "BDOT10k (plik lokalny)",
  orthophoto: "Ortofotomapa (plik lokalny)",
};

export const SEARCH_RESULT_KIND_LABELS: Record<SearchResultKind, string> = {
  building: "Budynek",
  unit: "Lokal",
  inventory_file: "Plik inwentaryzacji",
  photo: "Zdjęcie",
  document: "Dokument",
  history: "Historia zmian",
  site_context: "Kontekst działki",
};

export const DRAFT_TAKEOFF_NOTICE_PL = "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI";

export const FLAT_CEILING_NOTE_PL = "Sufit płaski (model 2.5D bez skosów i podciągów).";

export const HEIGHT_NORM_NOTE_PL =
  "Wskaźnik redukcji wysokości ma charakter wyłącznie informacyjny (model 2.5D przyjmuje płaski strop bez skosów; nie zastępuje formalnego obliczenia wg PN-ISO 9836 / PN-70/B-02365).";

export const STRUCTURAL_TAKEOFF_DISCLAIMER_PL =
  "Typ konstrukcyjny 'unknown' nie oznacza ściany działowej – przed wyburzeniem lub wykuciem wymagana jest ocena uprawnionego specjalisty.";

export const DEFAULT_WASTE_RATES: WasteRates = {
  tiles_pct: 0,
  flooring_pct: 0,
  baseboards_pct: 0,
  paint_pct: 0,
  plaster_pct: 0,
  ceiling_pct: 0,
};

export const TYPICAL_WASTE_PRESET: WasteRates = {
  tiles_pct: 10,
  flooring_pct: 7,
  baseboards_pct: 10,
  paint_pct: 5,
  plaster_pct: 5,
  ceiling_pct: 5,
};

export const FLOOR_FINISH_LABELS: Record<FloorFinishKind, string> = {
  none: "Brak (nieprzypisane)",
  panels: "Panele",
  parquet: "Parkiet",
  tiles: "Płytki",
  screed: "Wylewka / posadzka",
  carpet: "Wykładzina",
  other: "Inne",
};

export const WALL_FINISH_LABELS: Record<WallFinishKind, string> = {
  none: "Brak (nieprzypisane)",
  paint: "Malowanie",
  plaster: "Tynk",
  tiles: "Płytki",
  wallpaper: "Tapeta",
  other: "Inne",
};

export const CEILING_FINISH_LABELS: Record<CeilingFinishKind, string> = {
  none: "Brak (nieprzypisane)",
  paint: "Malowanie",
  plaster: "Tynk",
  suspended_flat: "Sufit podwieszany płaski",
  other: "Inne",
};

export const OPENING_DEDUCTION_MODE_LABELS: Record<OpeningDeductionMode, string> = {
  exact_net: "Dokładna geometria netto (wszystkie otwory odliczone)",
  knr_threshold: "Próg KNR (małe otwory nieodliczane z tynku/malowania)",
};

export const MATERIAL_CATEGORY_LABELS: Record<MaterialCategory, string> = {
  flooring: "Okładzina podłogowa",
  floor_tiles: "Płytki podłogowe",
  ceiling: "Sufit płaski",
  wall_plaster: "Tynk ścienny",
  wall_paint: "Malowanie ścian",
  wall_tiles: "Płytki ścienne",
  baseboard: "Listwy przypodłogowe",
  demolition_wall: "Rozbiórka ścian",
  new_wall: "Nowe ściany",
  bricked_up_opening: "Zamurowane otwory",
  pierced_opening: "Wykute otwory",
};

export const TAKEOFF_UNIT_LABELS: Record<MaterialUnit, string> = {
  m2: "m²",
  m: "m",
  m3: "m³",
  pcs: "szt.",
};

export const TAKEOFF_WARNING_SEVERITY_LABELS: Record<TakeoffWarningSeverity, string> = {
  INFO: "Informacja",
  WARNING: "Ostrzeżenie",
  CRITICAL: "Krytyczne",
};

export const PILOT_DRAFT_NOTICE_PL = "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI";

export const PILOT_DISCLAIMER_PL =
  "RAPORT PILOTAŻOWY – NIE ZASTĘPUJE FORMALNEGO ODBIORU BUDOWLANEGO ANI PROJEKTU. Progi tolerancji i wskaźnik gotowości mają charakter wyłącznie informacyjny.";

export const PILOT_STATUS_LABELS: Record<PilotStatus, string> = {
  draft: "Szkic",
  in_progress: "W toku",
  completed: "Zakończony",
  archived: "Zarchiwizowany",
};

export const PARTICIPANT_ROLE_LABELS: Record<ParticipantRole, string> = {
  operator: "Operator",
  architect: "Architekt",
  inspector: "Inspektor",
  owner: "Właściciel",
  other: "Inny",
};

export const EQUIPMENT_LABELS: Record<EquipmentKind, string> = {
  laser_rangefinder: "Dalmierz laserowy",
  tape_measure: "Taśma stalowa",
  android_camera: "Aparat Android",
  ios_lidar: "iOS LiDAR",
  archival_underlay: "Podkład archiwalny",
  voice_recorder: "Nagranie głosowe",
  other: "Inny",
};

export const CAPTURE_METHOD_LABELS: Record<CaptureMethod, string> = {
  triangulation: "Triangulacja (dalmierz)",
  underlay_vectorization: "Wektoryzacja podkładu",
  editor_manual: "Ręcznie w edytorze",
  imported_scan: "Import skanu",
  mixed: "Mieszana",
};

export const TIME_PHASE_LABELS: Record<TimePhase, string> = {
  field_measurement: "Pomiar w terenie",
  underlay_calibration: "Kalibracja podkładu",
  vectorization_editing: "Wektoryzacja i edycja",
  documentation_photos: "Dokumentacja i zdjęcia",
  takeoff_export: "Przedmiar i eksport",
  review_qa: "Przegląd i kontrola jakości",
  other: "Inne",
};

export const CHECKLIST_STATUS_LABELS: Record<ChecklistStatus, string> = {
  pending: "Do wykonania",
  passed: "Zaliczone",
  failed: "Niezaliczone",
  not_applicable: "Nie dotyczy",
};

export const FEEDBACK_SEVERITY_LABELS: Record<FeedbackSeverity, string> = {
  BLOCKER: "Krytyczne (BLOCKER)",
  HIGH: "Wysokie",
  MEDIUM: "Średnie",
  LOW: "Niskie",
  PRAISE: "Pozytywne",
};

export const CAPTURE_ROOM_MODE_LABELS: Record<CaptureRoomMode, string> = {
  rectangle: "Prostokąt (dalmierz ręczny)",
  triangulation: "Triangulacja (boki + przekątne)",
  arcore_corners: "ARCore (opcjonalne narożniki)",
};

export const BLE_PROFILE_LABELS: Record<BleProfileName, string> = {
  generic_ascii: "Ogólny tekst ASCII (m / cm / mm)",
  leica_disto_float32_le: "Float32 LE (format Leica DISTO)",
  bosch_mt_float32_le: "Float32 LE (format Bosch MT)",
};

export const CAPTURE_PARKSIDE_NOTE_PL =
  "Standardowe dalmierze Parkside (seria PLEM/PLEMM/PLEMP) nie posiadają Bluetooth — użyj zakładki ręcznego wpisywania wymiarów.";

export const CAPTURE_TRANSFER_NOTE_PL =
  "Przesyłaj paczkę .s2p-capture.zip z telefonu (np. Redmi Note 15) przez kabel USB lub ręcznie przez Dysk Google. Aplikacja działa w pełni offline i nie łączy się z chmurą.";
