import {
  AlertTriangle,
  Building2,
  Download,
  FileText,
  FolderOpen,
  Link2,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Unlink,
  Upload,
} from "lucide-react";
import * as React from "react";
import { SiteContextTab, formatAngleInput } from "@/components/SiteContextTab";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import {
  ApiError,
  fileToBase64,
  scan2planApi,
  triggerBlobDownload,
} from "@/lib/api";
import {
  DOCUMENT_CATEGORY_LABELS,
  OWNER_KIND_LABELS,
  SEARCH_RESULT_KIND_LABELS,
  STATE_LABELS,
} from "@/lib/labels";
import { formatArea, formatPlNumber, parseDecimalInput } from "@/lib/numbers";
import type {
  BuildingRecord,
  CatalogBackupPayload,
  CatalogStats,
  DocumentCategory,
  InventoryFileIndex,
  OwnerKind,
  PhotoIndexRecord,
  PropertyDocumentRecord,
  SearchResultItem,
  SearchResultKind,
  UnitRecord,
} from "@/types/api";

export const MAX_DOCUMENT_UPLOAD_BYTES = 25 * 1024 * 1024; // 25 MB
export const MAX_BACKUP_IMPORT_BYTES = 75 * 1024 * 1024; // 75 MB (matches backend body guard)
const ALLOWED_DOC_EXT_RE =
  /\.(pdf|png|jpe?g|webp|txt|md|csv|json|docx|xlsx|odt|ods|rtf|zip|dxf|dwg)$/i;

type CatalogTabId = "search" | "properties" | "documents" | "context";

interface CatalogDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onOpenProject: (relativePath: string) => void;
}

interface BuildingFormState {
  building_id: string;
  name: string;
  address: string;
  city: string;
  postal_code: string;
  year_built: string;
  floors_count: string;
  parcel_teryt_id: string;
  north_angle_deg: string;
  notes: string;
}

interface UnitFormState {
  unit_id: string;
  building_id: string;
  label: string;
  unit_number: string;
  floor_label: string;
  project_id: string;
  tags: string;
  notes: string;
}

const EMPTY_BUILDING_FORM: BuildingFormState = {
  building_id: "",
  name: "",
  address: "",
  city: "",
  postal_code: "",
  year_built: "",
  floors_count: "",
  parcel_teryt_id: "",
  north_angle_deg: "",
  notes: "",
};

const EMPTY_UNIT_FORM: UnitFormState = {
  unit_id: "",
  building_id: "",
  label: "",
  unit_number: "",
  floor_label: "",
  project_id: "",
  tags: "",
  notes: "",
};

const DOC_CATEGORIES: DocumentCategory[] = [
  "protocol",
  "permit",
  "project",
  "contract",
  "photo_archive",
  "note",
  "other",
];

const SEARCH_KINDS: SearchResultKind[] = [
  "building",
  "unit",
  "inventory_file",
  "photo",
  "document",
  "history",
  "site_context",
];

function optStr(val: string): string | null {
  const t = val.trim();
  return t ? t : null;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${formatPlNumber(bytes / 1024, 1)} KB`;
  return `${formatPlNumber(bytes / (1024 * 1024), 2)} MB`;
}

function parseOptionalInt(raw: string, min: number, max: number, label: string): { value: number | null; error?: string } {
  const t = raw.trim();
  if (!t) return { value: null };
  if (!/^-?\d+$/.test(t)) return { value: null, error: `${label} musi być liczbą całkowitą.` };
  const n = Number.parseInt(t, 10);
  if (!Number.isFinite(n) || n < min || n > max) {
    return { value: null, error: `${label} musi mieścić się w zakresie ${min}–${max}.` };
  }
  return { value: n };
}

export function CatalogDialog({
  open,
  onOpenChange,
  onOpenProject,
}: CatalogDialogProps) {
  const [tab, setTab] = React.useState<CatalogTabId>("properties");
  const [stats, setStats] = React.useState<CatalogStats | null>(null);
  const [buildings, setBuildings] = React.useState<BuildingRecord[]>([]);
  const [units, setUnits] = React.useState<UnitRecord[]>([]);
  const [invFiles, setInvFiles] = React.useState<InventoryFileIndex[]>([]);
  const [photos, setPhotos] = React.useState<PhotoIndexRecord[]>([]);
  const [documents, setDocuments] = React.useState<PropertyDocumentRecord[]>([]);

  const [selectedBuildingId, setSelectedBuildingId] = React.useState<string>("");
  const [selectedUnitId, setSelectedUnitId] = React.useState<string>("");

  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [statusMsg, setStatusMsg] = React.useState<string | null>(null);
  const [cleanupWarnings, setCleanupWarnings] = React.useState<string[]>([]);

  // Search state
  const [searchQuery, setSearchQuery] = React.useState("");
  const [searchKind, setSearchKind] = React.useState<SearchResultKind | "">("");
  const [searchResults, setSearchResults] = React.useState<SearchResultItem[] | null>(null);
  const [searchEngine, setSearchEngine] = React.useState<"fts5" | "like" | null>(null);

  // Building form state
  const [buildingFormOpen, setBuildingFormOpen] = React.useState(false);
  const [editingBuildingId, setEditingBuildingId] = React.useState<string | null>(null);
  const [buildingForm, setBuildingForm] = React.useState<BuildingFormState>(EMPTY_BUILDING_FORM);

  // Unit form state
  const [unitFormOpen, setUnitFormOpen] = React.useState(false);
  const [editingUnitId, setEditingUnitId] = React.useState<string | null>(null);
  const [unitForm, setUnitForm] = React.useState<UnitFormState>(EMPTY_UNIT_FORM);

  // Link file select
  const [linkFileCandidate, setLinkFileCandidate] = React.useState("");

  // Documents tab state
  const [docOwnerKind, setDocOwnerKind] = React.useState<OwnerKind>("building");
  const [docOwnerId, setDocOwnerId] = React.useState("");
  const [docCategoryFilter, setDocCategoryFilter] = React.useState<DocumentCategory | "">("");
  const [docTitle, setDocTitle] = React.useState("");
  const [docCategory, setDocCategory] = React.useState<DocumentCategory>("other");
  const [docNotes, setDocNotes] = React.useState("");
  const docFileInputRef = React.useRef<HTMLInputElement | null>(null);

  // Site context owner target
  const [ctxOwnerKind, setCtxOwnerKind] = React.useState<OwnerKind>("building");
  const [ctxOwnerId, setCtxOwnerId] = React.useState("");

  // Backup import state
  const [backupOverwrite, setBackupOverwrite] = React.useState(false);
  const backupInputRef = React.useRef<HTMLInputElement | null>(null);

  // Force-delete confirmation state on 409
  const [pendingForceDelete, setPendingForceDelete] = React.useState<{
    kind: "building" | "unit";
    id: string;
    label: string;
    message: string;
  } | null>(null);

  const loadSeqRef = React.useRef(0);
  const searchSeqRef = React.useRef(0);
  const busyRef = React.useRef(false);
  const docOwnerInitRef = React.useRef(false);
  const ctxOwnerInitRef = React.useRef(false);

  const setBusySync = React.useCallback((next: boolean) => {
    busyRef.current = next;
    setBusy(next);
  }, []);

  const showError = React.useCallback((message: string) => {
    setError(message);
    setStatusMsg(null);
  }, []);

  const showStatus = React.useCallback((message: string, warnings?: string[]) => {
    setError(null);
    setStatusMsg(message);
    setCleanupWarnings(warnings ?? []);
  }, []);

  const loadCatalog = React.useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const [s, blds, uns, files, phs, docs] = await Promise.all([
        scan2planApi.catalogStats(),
        scan2planApi.catalogListBuildings(),
        scan2planApi.catalogListUnits(),
        scan2planApi.catalogListInventoryFiles(),
        scan2planApi.catalogListPhotos(),
        scan2planApi.catalogListDocuments(),
      ]);
      if (seq !== loadSeqRef.current) return;
      setStats(s);
      setBuildings(blds);
      setUnits(uns);
      setInvFiles(files);
      setPhotos(phs);
      setDocuments(docs);

      setSelectedBuildingId((prev) =>
        prev && blds.some((b) => b.building_id === prev) ? prev : blds[0]?.building_id ?? "",
      );
      setSelectedUnitId((prev) =>
        prev && uns.some((u) => u.unit_id === prev) ? prev : "",
      );
      if (!docOwnerInitRef.current && blds.length > 0) {
        docOwnerInitRef.current = true;
        setDocOwnerId((prev) => prev || blds[0]!.building_id);
      }
      if (!ctxOwnerInitRef.current && blds.length > 0) {
        ctxOwnerInitRef.current = true;
        setCtxOwnerId((prev) => prev || blds[0]!.building_id);
      }
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      showError(
        err instanceof ApiError ? `${err.message} [${err.code}]` : "Nie udało się wczytać kartoteki.",
      );
    }
  }, [showError]);

  React.useEffect(() => {
    setDocOwnerId((prev) => {
      if (!prev) return "";
      if (docOwnerKind === "building") {
        return buildings.some((b) => b.building_id === prev) ? prev : "";
      }
      return units.some((u) => u.unit_id === prev) ? prev : "";
    });
  }, [docOwnerKind, buildings, units]);

  React.useEffect(() => {
    setCtxOwnerId((prev) => {
      if (!prev) return "";
      if (ctxOwnerKind === "building") {
        return buildings.some((b) => b.building_id === prev) ? prev : "";
      }
      return units.some((u) => u.unit_id === prev) ? prev : "";
    });
  }, [ctxOwnerKind, buildings, units]);

  React.useEffect(() => {
    if (!open) return;
    setError(null);
    setTab("properties");
    setStatusMsg(null);
    setCleanupWarnings([]);
    setPendingForceDelete(null);
    setBuildingFormOpen(false);
    setEditingBuildingId(null);
    setBuildingForm(EMPTY_BUILDING_FORM);
    setUnitFormOpen(false);
    setEditingUnitId(null);
    setUnitForm(EMPTY_UNIT_FORM);
    setSearchQuery("");
    setSearchKind("");
    setSearchResults(null);
    setSearchEngine(null);
    setDocCategoryFilter("");
    setDocTitle("");
    setDocNotes("");
    setLinkFileCandidate("");
    setBackupOverwrite(false);
    setDocOwnerKind("building");
    setDocOwnerId("");
    setCtxOwnerKind("building");
    setCtxOwnerId("");
    docOwnerInitRef.current = false;
    ctxOwnerInitRef.current = false;
    void loadCatalog();
  }, [open, loadCatalog]);

  const handleReindex = async () => {
    if (busyRef.current) return;
    setBusySync(true);
    try {
      const next = await scan2planApi.catalogReindex();
      setStats(next);
      showStatus(
        `Odbudowano indeks: ${next.inventory_file_count} plików, ${next.photo_count} zdjęć, ${next.change_event_count} zdarzeń.`,
      );
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Nie udało się odbudować indeksu.");
    } finally {
      setBusySync(false);
    }
  };

  const handleExportBackup = async () => {
    if (busyRef.current) return;
    setBusySync(true);
    try {
      const res = await scan2planApi.catalogExportBackup();
      triggerBlobDownload(res.blob, res.filename);
      showStatus(`Wyeksportowano kopię katalogu: ${res.filename}`);
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Nie udało się wyeksportować kopii.");
    } finally {
      setBusySync(false);
    }
  };

  const handleImportBackupFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || busyRef.current) return;
    if (file.size === 0 || file.size > MAX_BACKUP_IMPORT_BYTES) {
      showError("Plik kopii katalogu jest pusty lub przekracza limit 75 MB.");
      return;
    }
    setBusySync(true);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as CatalogBackupPayload;
      const next = await scan2planApi.catalogImportBackup(parsed, backupOverwrite);
      setBackupOverwrite(false);
      showStatus(
        `Zaimportowano kopię katalogu (${next.building_count} budynków, ${next.unit_count} lokali, ${next.document_count} dokumentów).`,
      );
      await loadCatalog();
    } catch (err) {
      showError(
        err instanceof ApiError
          ? `${err.message} [${err.code}]`
          : err instanceof SyntaxError
            ? "Wybrany plik kopii nie jest poprawnym plikiem JSON."
            : "Nie udało się zaimportować kopii katalogu.",
      );
    } finally {
      setBusySync(false);
    }
  };

  const handleRunSearch = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (busyRef.current) return;
    const seq = ++searchSeqRef.current;
    const q = searchQuery.trim();
    if (!q) {
      setSearchResults([]);
      setSearchEngine(stats?.search_engine ?? null);
      return;
    }
    try {
      const res = await scan2planApi.catalogSearch(q, {
        kind: searchKind || null,
        limit: 50,
      });
      if (seq !== searchSeqRef.current) return;
      setSearchResults(res.items);
      setSearchEngine(res.engine);
      setError(null);
    } catch (err) {
      if (seq !== searchSeqRef.current) return;
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd wyszukiwania w kartotece.");
    }
  };

  const openNewBuilding = () => {
    setEditingBuildingId(null);
    setBuildingForm(EMPTY_BUILDING_FORM);
    setBuildingFormOpen(true);
  };

  const openEditBuilding = (b: BuildingRecord) => {
    setEditingBuildingId(b.building_id);
    setBuildingForm({
      building_id: b.building_id,
      name: b.name,
      address: b.address ?? "",
      city: b.city ?? "",
      postal_code: b.postal_code ?? "",
      year_built: b.year_built !== null ? String(b.year_built) : "",
      floors_count: b.floors_count !== null ? String(b.floors_count) : "",
      parcel_teryt_id: b.parcel_teryt_id ?? "",
      north_angle_deg: formatAngleInput(b.north_angle_deg),
      notes: b.notes ?? "",
    });
    setBuildingFormOpen(true);
  };

  const handleSaveBuilding = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!buildingForm.name.trim()) {
      showError("Nazwa budynku jest wymagana.");
      return;
    }
    const yearRes = parseOptionalInt(buildingForm.year_built, 1000, 2200, "Rok budowy");
    if (yearRes.error) return showError(yearRes.error);
    const floorsRes = parseOptionalInt(buildingForm.floors_count, 1, 200, "Liczba kondygnacji");
    if (floorsRes.error) return showError(floorsRes.error);

    let north: number | null = null;
    if (buildingForm.north_angle_deg.trim() !== "") {
      const parsed = parseDecimalInput(buildingForm.north_angle_deg);
      if (parsed === null || parsed < 0 || parsed >= 360) {
        return showError("Kąt północy musi mieścić się w zakresie [0, 360) lub być pusty.");
      }
      north = parsed;
    }

    if (busyRef.current) return;
    setBusySync(true);
    try {
      if (editingBuildingId) {
        const updated = await scan2planApi.catalogUpdateBuilding(editingBuildingId, {
          name: buildingForm.name.trim(),
          address: optStr(buildingForm.address),
          city: optStr(buildingForm.city),
          postal_code: optStr(buildingForm.postal_code),
          year_built: yearRes.value,
          floors_count: floorsRes.value,
          parcel_teryt_id: optStr(buildingForm.parcel_teryt_id),
          north_angle_deg: north,
          notes: optStr(buildingForm.notes),
        });
        showStatus(`Zaktualizowano budynek '${updated.name}'.`);
      } else {
        const created = await scan2planApi.catalogCreateBuilding({
          building_id: optStr(buildingForm.building_id),
          name: buildingForm.name.trim(),
          address: optStr(buildingForm.address),
          city: optStr(buildingForm.city),
          postal_code: optStr(buildingForm.postal_code),
          year_built: yearRes.value,
          floors_count: floorsRes.value,
          parcel_teryt_id: optStr(buildingForm.parcel_teryt_id),
          north_angle_deg: north,
          notes: optStr(buildingForm.notes),
        });
        setSelectedBuildingId(created.building_id);
        setDocOwnerKind("building");
        setDocOwnerId(created.building_id);
        setCtxOwnerKind("building");
        setCtxOwnerId(created.building_id);
        showStatus(`Dodano budynek '${created.name}'.`);
      }
      setBuildingFormOpen(false);
      setEditingBuildingId(null);
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Nie udało się zapisać budynku.");
    } finally {
      setBusySync(false);
    }
  };

  const handleDeleteBuilding = async (b: BuildingRecord, force = false) => {
    if (busyRef.current) return;
    setBusySync(true);
    try {
      const res = await scan2planApi.catalogDeleteBuilding(b.building_id, force);
      setPendingForceDelete(null);
      if (selectedBuildingId === b.building_id) {
        setSelectedBuildingId("");
        setSelectedUnitId("");
      }
      showStatus(`Usunięto budynek '${b.name}'.`, res.cleanup_warnings);
      await loadCatalog();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && !force) {
        setPendingForceDelete({
          kind: "building",
          id: b.building_id,
          label: b.name,
          message: err.message,
        });
      } else {
        showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd usuwania budynku.");
      }
    } finally {
      setBusySync(false);
    }
  };

  const openNewUnit = () => {
    setEditingUnitId(null);
    setUnitForm({
      ...EMPTY_UNIT_FORM,
      building_id: selectedBuildingId || buildings[0]?.building_id || "",
    });
    setUnitFormOpen(true);
  };

  const openEditUnit = (u: UnitRecord) => {
    setEditingUnitId(u.unit_id);
    setUnitForm({
      unit_id: u.unit_id,
      building_id: u.building_id,
      label: u.label,
      unit_number: u.unit_number ?? "",
      floor_label: u.floor_label ?? "",
      project_id: u.project_id ?? "",
      tags: u.tags.join(", "),
      notes: u.notes ?? "",
    });
    setUnitFormOpen(true);
  };

  const handleSaveUnit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!unitForm.building_id) return showError("Wybierz budynek dla lokalu.");
    if (!unitForm.label.trim()) return showError("Etykieta lokalu jest wymagana.");
    const tags = unitForm.tags
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);

    if (busyRef.current) return;
    setBusySync(true);
    try {
      if (editingUnitId) {
        const updated = await scan2planApi.catalogUpdateUnit(editingUnitId, {
          building_id: unitForm.building_id,
          label: unitForm.label.trim(),
          unit_number: optStr(unitForm.unit_number),
          floor_label: optStr(unitForm.floor_label),
          project_id: optStr(unitForm.project_id),
          tags,
          notes: optStr(unitForm.notes),
        });
        showStatus(`Zaktualizowano lokal '${updated.label}'.`);
      } else {
        const created = await scan2planApi.catalogCreateUnit({
          unit_id: optStr(unitForm.unit_id),
          building_id: unitForm.building_id,
          label: unitForm.label.trim(),
          unit_number: optStr(unitForm.unit_number),
          floor_label: optStr(unitForm.floor_label),
          project_id: optStr(unitForm.project_id),
          tags,
          notes: optStr(unitForm.notes),
        });
        setSelectedUnitId(created.unit_id);
        showStatus(`Dodano lokal '${created.label}'.`);
      }
      setUnitFormOpen(false);
      setEditingUnitId(null);
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Nie udało się zapisać lokalu.");
    } finally {
      setBusySync(false);
    }
  };

  const handleDeleteUnit = async (u: UnitRecord, force = false) => {
    if (busyRef.current) return;
    setBusySync(true);
    try {
      const res = await scan2planApi.catalogDeleteUnit(u.unit_id, force);
      setPendingForceDelete(null);
      if (selectedUnitId === u.unit_id) setSelectedUnitId("");
      showStatus(`Usunięto lokal '${u.label}'.`, res.cleanup_warnings);
      await loadCatalog();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && !force) {
        setPendingForceDelete({
          kind: "unit",
          id: u.unit_id,
          label: u.label,
          message: err.message,
        });
      } else {
        showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd usuwania lokalu.");
      }
    } finally {
      setBusySync(false);
    }
  };

  const handleLinkFile = async () => {
    if (!selectedUnitId || !linkFileCandidate || busyRef.current) return;
    setBusySync(true);
    try {
      await scan2planApi.catalogLinkInventoryFile(linkFileCandidate, selectedUnitId);
      setLinkFileCandidate("");
      showStatus(`Powiązano plik '${linkFileCandidate}' z wybranym lokalem.`);
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd powiązania pliku.");
    } finally {
      setBusySync(false);
    }
  };

  const handleUnlinkFile = async (relPath: string) => {
    if (busyRef.current) return;
    setBusySync(true);
    try {
      await scan2planApi.catalogUnlinkInventoryFile(relPath);
      showStatus(`Odpięto plik '${relPath}'.`);
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd odpinania pliku.");
    } finally {
      setBusySync(false);
    }
  };

  const handleUploadDocument = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || busyRef.current) return;
    if (!docOwnerId) {
      return showError("Wybierz budynek lub lokal przed wgraniem dokumentu.");
    }
    if (!ALLOWED_DOC_EXT_RE.test(file.name)) {
      return showError("Nieobsługiwane rozszerzenie dokumentu (zablokowano m.in. .html/.svg/.js/.exe).");
    }
    if (file.size === 0 || file.size > MAX_DOCUMENT_UPLOAD_BYTES) {
      return showError("Plik dokumentu jest pusty lub przekracza limit 25 MB.");
    }
    setBusySync(true);
    try {
      const b64 = await fileToBase64(file);
      const rec = await scan2planApi.catalogUploadDocument({
        owner_kind: docOwnerKind,
        owner_id: docOwnerId,
        title: (docTitle.trim() || file.name).slice(0, 240),
        category: docCategory,
        filename: file.name,
        data_base64: b64,
        notes: optStr(docNotes),
      });
      setDocTitle("");
      setDocNotes("");
      showStatus(`Zapisano dokument '${rec.title}'.`);
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd przesyłania dokumentu.");
    } finally {
      setBusySync(false);
    }
  };

  const handleDeleteDocument = async (doc: PropertyDocumentRecord) => {
    if (busyRef.current) return;
    setBusySync(true);
    try {
      const res = await scan2planApi.catalogDeleteDocument(doc.document_id);
      showStatus(`Usunięto dokument '${doc.title}'.`, res.cleanup_warnings);
      await loadCatalog();
    } catch (err) {
      showError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd usuwania dokumentu.");
    } finally {
      setBusySync(false);
    }
  };

  const handleOpenFileInEditor = (relPath: string) => {
    if (busyRef.current) return;
    onOpenChange(false);
    onOpenProject(relPath);
  };

  const visibleUnits = selectedBuildingId
    ? units.filter((u) => u.building_id === selectedBuildingId)
    : units;
  const selectedUnit = units.find((u) => u.unit_id === selectedUnitId) ?? null;
  const unitFiles = selectedUnit ? invFiles.filter((f) => f.unit_id === selectedUnit.unit_id) : [];
  const unitPhotos = selectedUnit ? photos.filter((p) => p.unit_id === selectedUnit.unit_id) : [];
  const unlinkedFiles = invFiles.filter((f) => f.unit_id === null);

  const visibleDocuments = documents.filter((d) => {
    if (docCategoryFilter && d.category !== docCategoryFilter) return false;
    return true;
  });

  const tabs: TabItem<CatalogTabId>[] = [
    { id: "properties", label: "Budynki i lokale", badge: `${buildings.length}/${units.length}` },
    { id: "search", label: "Szukaj", badge: stats ? stats.search_engine.toUpperCase() : undefined },
    { id: "documents", label: "Dokumenty", badge: documents.length },
    { id: "context", label: "Kontekst działki", badge: stats?.site_context_count ?? 0 },
  ];

  const docOwnerOptions = docOwnerKind === "building" ? buildings : units;

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Kartoteka nieruchomości (SQLite lokalny)"
      description="Budynki, lokale, dokumenty, wyszukiwanie FTS5 i opcjonalny kontekst działki GUGiK / Geoportal."
      className="flex h-[90vh] w-[96vw] max-w-[1280px] flex-col overflow-hidden"
      bodyClassName="flex min-h-0 flex-1 flex-col p-0 overflow-hidden"
    >
      {/* Stats & Maintenance Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-3 py-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-2 text-slate-700">
          {stats ? (
            <>
              <span className="tabular-nums">
                Budynki: <strong>{stats.building_count}</strong>
              </span>
              <span className="tabular-nums">
                Lokale: <strong>{stats.unit_count}</strong>
              </span>
              <span className="tabular-nums">
                Pliki: <strong>{stats.inventory_file_count}</strong> (powiązane: {stats.linked_inventory_file_count})
              </span>
              <span className="tabular-nums">
                Dokumenty: <strong>{stats.document_count}</strong>
              </span>
              <span className="tabular-nums">
                Zdjęcia: <strong>{stats.photo_count}</strong>
              </span>
              <Badge variant="default" title="Silnik wyszukiwania lokalnego">
                {stats.search_engine === "fts5" ? "FTS5" : "LIKE"}
              </Badge>
            </>
          ) : (
            <span className="text-slate-500">Wczytywanie statystyk…</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            size="sm"
            variant="secondary"
            data-testid="catalog-reindex-btn"
            disabled={busy}
            onClick={() => void handleReindex()}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Odbuduj indeks
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() => void handleExportBackup()}
          >
            <Download className="h-3.5 w-3.5" />
            Kopia JSON
          </Button>
          <label className="inline-flex items-center gap-1 text-[10px] text-slate-600">
            <input
              type="checkbox"
              checked={backupOverwrite}
              disabled={busy}
              onChange={(e) => setBackupOverwrite(e.target.checked)}
            />
            nadpisz
          </label>
          <input
            ref={backupInputRef}
            type="file"
            accept=".json"
            className="hidden"
            onChange={(e) => void handleImportBackupFile(e)}
          />
          <Button
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() => backupInputRef.current?.click()}
          >
            <Upload className="h-3.5 w-3.5" />
            Import kopii
          </Button>
        </div>
      </div>

      {/* Tabs Header */}
      <div className="border-b border-slate-200 bg-slate-100/80 px-2">
        <Tabs items={tabs} value={tab} onValueChange={setTab} disabled={busy} />
      </div>

      {/* Inline Feedback Banners */}
      {(error || statusMsg || cleanupWarnings.length > 0 || pendingForceDelete) && (
        <div className="space-y-1.5 border-b border-slate-200 bg-white px-3 py-2 text-[11px]">
          {error && (
            <div role="alert" className="rounded border border-red-300 bg-red-50 px-2.5 py-1.5 text-red-900">
              {error}
            </div>
          )}
          {statusMsg && (
            <div role="status" className="rounded border border-emerald-300 bg-emerald-50 px-2.5 py-1.5 text-emerald-900">
              {statusMsg}
            </div>
          )}
          {cleanupWarnings.length > 0 && (
            <div
              role="alert"
              data-testid="catalog-cleanup-warnings"
              className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-amber-950"
            >
              <div className="flex items-center gap-1 font-semibold">
                <AlertTriangle className="h-3.5 w-3.5 text-amber-700" />
                Ostrzeżenia podczas czyszczenia plików:
              </div>
              <ul className="mt-1 list-disc pl-4">
                {cleanupWarnings.map((w, i) => (
                  <li key={`${i}-${w}`}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          {pendingForceDelete && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-red-300 bg-red-50 px-2.5 py-2 text-red-950">
              <div>
                <strong>Wymagane potwierdzenie usunięcia kaskadowego:</strong> {pendingForceDelete.message}{" "}
                ({pendingForceDelete.label})
              </div>
              <div className="flex gap-1.5">
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => setPendingForceDelete(null)}
                >
                  Anuluj
                </Button>
                <Button
                  size="sm"
                  variant="destructive"
                  data-testid="catalog-confirm-force-delete-btn"
                  disabled={busy}
                  onClick={() => {
                    if (pendingForceDelete.kind === "building") {
                      const b = buildings.find((x) => x.building_id === pendingForceDelete.id);
                      if (b) void handleDeleteBuilding(b, true);
                    } else {
                      const u = units.find((x) => x.unit_id === pendingForceDelete.id);
                      if (u) void handleDeleteUnit(u, true);
                    }
                  }}
                >
                  Usuń trwale wraz z powiązaniami
                </Button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Tab Body */}
      {tab === "search" && (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 text-xs">
          <form onSubmit={(e) => void handleRunSearch(e)} className="flex flex-wrap items-end gap-2">
            <div className="min-w-[240px] flex-1 space-y-0.5 text-[11px]">
              <label htmlFor="catalog-search-input" className="font-medium text-slate-700">
                Fraza (obsługa polskich znaków, np. „lodz” znajdzie „Łódź”)
              </label>
              <Input
                id="catalog-search-input"
                data-testid="catalog-search-input"
                maxLength={200}
                disabled={busy}
                placeholder="Wpisz nazwę, adres, ID projektu, pomieszczenie, notatkę…"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </div>
            <div className="w-44 space-y-0.5 text-[11px]">
              <label htmlFor="catalog-search-kind" className="font-medium text-slate-700">
                Kategoria
              </label>
              <Select
                id="catalog-search-kind"
                disabled={busy}
                value={searchKind}
                onChange={(e) => setSearchKind(e.target.value as SearchResultKind | "")}
              >
                <option value="">Wszystkie</option>
                {SEARCH_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {SEARCH_RESULT_KIND_LABELS[k]}
                  </option>
                ))}
              </Select>
            </div>
            <Button type="submit" size="sm" data-testid="catalog-search-submit-btn" disabled={busy}>
              <Search className="h-3.5 w-3.5" />
              Szukaj
            </Button>
          </form>

          {searchResults !== null && (
            <div className="space-y-1.5">
              <div className="text-[11px] text-slate-600">
                Wyniki: <strong>{searchResults.length}</strong>
                {searchEngine ? ` (silnik: ${searchEngine.toUpperCase()})` : ""}
              </div>
              {searchResults.length === 0 ? (
                <div className="rounded border border-dashed border-slate-300 bg-slate-50 p-4 text-center text-[11px] text-slate-500">
                  Brak wyników pasujących do zapytania.
                </div>
              ) : (
                <ul className="divide-y divide-slate-200 rounded border border-slate-200 bg-white">
                  {searchResults.map((item) => (
                    <li
                      key={`${item.kind}:${item.entity_id}`}
                      className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[11px]"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant="info">{SEARCH_RESULT_KIND_LABELS[item.kind]}</Badge>
                          <span className="font-semibold text-slate-900">{item.title}</span>
                          {item.owner_label && (
                            <span className="text-slate-500">· {item.owner_label}</span>
                          )}
                        </div>
                        <p className="mt-0.5 truncate text-slate-600">{item.snippet}</p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {item.linked_relative_path &&
                          (item.kind === "inventory_file" ||
                            item.kind === "photo" ||
                            item.kind === "history") && (
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={busy}
                              onClick={() => handleOpenFileInEditor(item.linked_relative_path!)}
                            >
                              <FolderOpen className="h-3 w-3" />
                              Otwórz plik
                            </Button>
                          )}
                        {item.kind === "document" && (
                          <a
                            href={scan2planApi.catalogDocumentFileUrl(item.entity_id)}
                            download
                            aria-disabled={busy}
                            className={`inline-flex h-7 items-center gap-1 rounded border border-slate-300 bg-white px-2 text-[11px] font-medium text-slate-700 hover:bg-slate-50 ${
                              busy ? "pointer-events-none opacity-50" : ""
                            }`}
                          >
                            <Download className="h-3 w-3" />
                            Pobierz
                          </a>
                        )}
                        {item.kind === "site_context" && (item.building_id || item.unit_id) && (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            onClick={() => {
                              setCtxOwnerKind(item.unit_id ? "unit" : "building");
                              setCtxOwnerId(item.unit_id ?? item.building_id!);
                              setTab("context");
                            }}
                          >
                            Kontekst
                          </Button>
                        )}
                        {(item.kind === "building" || item.kind === "unit") && (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            onClick={() => {
                              if (item.building_id) setSelectedBuildingId(item.building_id);
                              if (item.unit_id) setSelectedUnitId(item.unit_id);
                              setTab("properties");
                            }}
                          >
                            Pokaż
                          </Button>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}

      {tab === "properties" && (
        <div className="grid min-h-0 flex-1 gap-3 overflow-y-auto p-3 text-xs lg:grid-cols-2">
          {/* Buildings Column */}
          <section className="flex min-h-0 flex-col gap-2">
            <div className="flex items-center justify-between">
              <h3 className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                <Building2 className="h-4 w-4 text-slate-600" />
                Budynki ({buildings.length})
              </h3>
              <Button size="sm" data-testid="catalog-new-building-btn" disabled={busy} onClick={openNewBuilding}>
                <Plus className="h-3.5 w-3.5" />
                Dodaj budynek
              </Button>
            </div>

            {buildingFormOpen && (
              <form
                onSubmit={(e) => void handleSaveBuilding(e)}
                className="space-y-2 rounded border border-blue-200 bg-blue-50/40 p-2.5 text-[11px]"
              >
                <div className="font-semibold text-slate-900">
                  {editingBuildingId ? `Edycja budynku (${editingBuildingId})` : "Nowy budynek"}
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <Input
                    required
                    disabled={busy}
                    placeholder="Nazwa budynku *"
                    aria-label="Nazwa budynku"
                    data-testid="building-name-input"
                    value={buildingForm.name}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, name: e.target.value }))}
                  />
                  {!editingBuildingId && (
                    <Input
                      disabled={busy}
                      placeholder="ID (opcjonalnie)"
                      aria-label="ID budynku"
                      value={buildingForm.building_id}
                      onChange={(e) => setBuildingForm((p) => ({ ...p, building_id: e.target.value }))}
                    />
                  )}
                  <Input
                    disabled={busy}
                    placeholder="Adres (ulica, nr)"
                    aria-label="Adres"
                    value={buildingForm.address}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, address: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Miasto"
                    aria-label="Miasto"
                    data-testid="building-city-input"
                    value={buildingForm.city}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, city: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Kod pocztowy"
                    aria-label="Kod pocztowy"
                    value={buildingForm.postal_code}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, postal_code: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Rok budowy (puste = brak)"
                    aria-label="Rok budowy"
                    value={buildingForm.year_built}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, year_built: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Liczba kondygnacji"
                    aria-label="Liczba kondygnacji"
                    value={buildingForm.floors_count}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, floors_count: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Działka TERYT"
                    aria-label="Działka TERYT"
                    value={buildingForm.parcel_teryt_id}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, parcel_teryt_id: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Kąt północy [0–360)"
                    aria-label="Kąt północy budynku"
                    value={buildingForm.north_angle_deg}
                    onChange={(e) => setBuildingForm((p) => ({ ...p, north_angle_deg: e.target.value }))}
                  />
                </div>
                <Input
                  disabled={busy}
                  placeholder="Notatki"
                  aria-label="Notatki budynku"
                  value={buildingForm.notes}
                  onChange={(e) => setBuildingForm((p) => ({ ...p, notes: e.target.value }))}
                />
                <div className="flex justify-end gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => {
                      setBuildingFormOpen(false);
                      setEditingBuildingId(null);
                    }}
                  >
                    Anuluj
                  </Button>
                  <Button type="submit" size="sm" data-testid="building-save-btn" disabled={busy}>
                    Zapisz budynek
                  </Button>
                </div>
              </form>
            )}

            <div className="space-y-1.5">
              {buildings.length === 0 ? (
                <div className="rounded border border-dashed border-slate-300 bg-slate-50 p-4 text-center text-[11px] text-slate-500">
                  Brak budynków w kartotece.
                </div>
              ) : (
                buildings.map((b) => {
                  const selected = b.building_id === selectedBuildingId;
                  return (
                    <div
                      key={b.building_id}
                      data-testid={`building-row-${b.building_id}`}
                      className={`rounded border p-2.5 text-[11px] transition-colors ${
                        selected
                          ? "border-blue-500 bg-blue-50/50"
                          : "border-slate-200 bg-white hover:bg-slate-50"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <button
                          type="button"
                          disabled={busy}
                          className="min-w-0 flex-1 text-left cursor-pointer disabled:opacity-50"
                          onClick={() => {
                            setSelectedBuildingId(b.building_id);
                            setSelectedUnitId("");
                          }}
                        >
                          <div className="truncate font-semibold text-slate-900">{b.name}</div>
                          <div className="text-[10px] text-slate-600">
                            {[b.address, b.postal_code, b.city].filter(Boolean).join(", ") || "brak adresu"}
                          </div>
                          <div className="mt-1 flex flex-wrap gap-1.5 text-[10px] text-slate-500 tabular-nums">
                            <span>Rok: {b.year_built ?? "brak danych"}</span>
                            <span>· Piętra: {b.floors_count ?? "brak danych"}</span>
                            <span>· Lokale: {b.unit_count}</span>
                            <span>· Dok.: {b.document_count}</span>
                            <span>· Kontekst: {b.context_count}</span>
                          </div>
                        </button>
                        <div className="flex shrink-0 items-center gap-0.5">
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            title="Kontekst działki tego budynku"
                            onClick={() => {
                              setCtxOwnerKind("building");
                              setCtxOwnerId(b.building_id);
                              setTab("context");
                            }}
                          >
                            Działka
                          </Button>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={`Edytuj budynek ${b.name}`}
                            disabled={busy}
                            onClick={() => openEditBuilding(b)}
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={`Usuń budynek ${b.name}`}
                            disabled={busy}
                            onClick={() => void handleDeleteBuilding(b, false)}
                          >
                            <Trash2 className="h-3.5 w-3.5 text-red-600" />
                          </Button>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </section>

          {/* Units & Linked Inventory Files Column */}
          <section className="flex min-h-0 flex-col gap-2">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold text-slate-900">
                Lokale ({visibleUnits.length})
              </h3>
              <Button
                size="sm"
                data-testid="catalog-new-unit-btn"
                disabled={busy || buildings.length === 0}
                onClick={openNewUnit}
              >
                <Plus className="h-3.5 w-3.5" />
                Dodaj lokal
              </Button>
            </div>

            {unitFormOpen && (
              <form
                onSubmit={(e) => void handleSaveUnit(e)}
                className="space-y-2 rounded border border-blue-200 bg-blue-50/40 p-2.5 text-[11px]"
              >
                <div className="font-semibold text-slate-900">
                  {editingUnitId ? `Edycja lokalu (${editingUnitId})` : "Nowy lokal"}
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <Select
                    aria-label="Budynek lokalu"
                    disabled={busy}
                    value={unitForm.building_id}
                    onChange={(e) => setUnitForm((p) => ({ ...p, building_id: e.target.value }))}
                  >
                    <option value="">— wybierz budynek —</option>
                    {buildings.map((b) => (
                      <option key={b.building_id} value={b.building_id}>
                        {b.name}
                      </option>
                    ))}
                  </Select>
                  <Input
                    required
                    disabled={busy}
                    placeholder="Etykieta lokalu *"
                    aria-label="Etykieta lokalu"
                    data-testid="unit-label-input"
                    value={unitForm.label}
                    onChange={(e) => setUnitForm((p) => ({ ...p, label: e.target.value }))}
                  />
                  {!editingUnitId && (
                    <Input
                      disabled={busy}
                      placeholder="ID (opcjonalnie)"
                      aria-label="ID lokalu"
                      value={unitForm.unit_id}
                      onChange={(e) => setUnitForm((p) => ({ ...p, unit_id: e.target.value }))}
                    />
                  )}
                  <Input
                    disabled={busy}
                    placeholder="Numer lokalu"
                    aria-label="Numer lokalu"
                    value={unitForm.unit_number}
                    onChange={(e) => setUnitForm((p) => ({ ...p, unit_number: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Kondygnacja"
                    aria-label="Kondygnacja"
                    value={unitForm.floor_label}
                    onChange={(e) => setUnitForm((p) => ({ ...p, floor_label: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="ID projektu (opcjonalnie)"
                    aria-label="ID projektu lokalu"
                    data-testid="unit-project-id-input"
                    value={unitForm.project_id}
                    onChange={(e) => setUnitForm((p) => ({ ...p, project_id: e.target.value }))}
                  />
                  <Input
                    disabled={busy}
                    placeholder="Tagi (po przecinku)"
                    aria-label="Tagi lokalu"
                    value={unitForm.tags}
                    onChange={(e) => setUnitForm((p) => ({ ...p, tags: e.target.value }))}
                  />
                </div>
                <Input
                  disabled={busy}
                  placeholder="Notatki"
                  aria-label="Notatki lokalu"
                  value={unitForm.notes}
                  onChange={(e) => setUnitForm((p) => ({ ...p, notes: e.target.value }))}
                />
                <div className="flex justify-end gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => {
                      setUnitFormOpen(false);
                      setEditingUnitId(null);
                    }}
                  >
                    Anuluj
                  </Button>
                  <Button type="submit" size="sm" data-testid="unit-save-btn" disabled={busy}>
                    Zapisz lokal
                  </Button>
                </div>
              </form>
            )}

            <div className="space-y-1.5">
              {visibleUnits.length === 0 ? (
                <div className="rounded border border-dashed border-slate-300 bg-slate-50 p-4 text-center text-[11px] text-slate-500">
                  {buildings.length === 0
                    ? "Najpierw dodaj budynek."
                    : "Brak lokali w wybranym budynku."}
                </div>
              ) : (
                visibleUnits.map((u) => {
                  const active = u.unit_id === selectedUnitId;
                  return (
                    <div
                      key={u.unit_id}
                      data-testid={`unit-row-${u.unit_id}`}
                      className={`rounded border p-2.5 text-[11px] ${
                        active ? "border-blue-500 bg-blue-50/50" : "border-slate-200 bg-white hover:bg-slate-50"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <button
                          type="button"
                          disabled={busy}
                          className="min-w-0 flex-1 text-left cursor-pointer disabled:opacity-50"
                          onClick={() => setSelectedUnitId(u.unit_id)}
                        >
                          <div className="truncate font-semibold text-slate-900">
                            {u.label} {u.unit_number ? `(${u.unit_number})` : ""}
                          </div>
                          <div className="mt-0.5 flex flex-wrap gap-1.5 text-[10px] text-slate-500 tabular-nums">
                            <span>Pliki: {u.inventory_file_count}</span>
                            <span>· Dok.: {u.document_count}</span>
                            <span>· Zdjęcia: {u.photo_count}</span>
                            <span>· Kontekst: {u.context_count}</span>
                          </div>
                          {u.tags.length > 0 && (
                            <div className="mt-1 flex flex-wrap gap-1">
                              {u.tags.map((t) => (
                                <Badge key={t} variant="neutral">
                                  {t}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </button>
                        <div className="flex shrink-0 items-center gap-0.5">
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={`Edytuj lokal ${u.label}`}
                            disabled={busy}
                            onClick={() => openEditUnit(u)}
                          >
                            <Pencil className="h-3.5 w-3.5" />
                          </Button>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={`Usuń lokal ${u.label}`}
                            disabled={busy}
                            onClick={() => void handleDeleteUnit(u, false)}
                          >
                            <Trash2 className="h-3.5 w-3.5 text-red-600" />
                          </Button>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            {/* Linked Inventory Files for selected unit */}
            {selectedUnit && (
              <div className="mt-2 space-y-2 rounded border border-slate-200 bg-slate-50 p-2.5 text-[11px]">
                <div className="font-semibold text-slate-900">
                  Powiązane pliki inwentaryzacji: {selectedUnit.label}
                </div>
                {unlinkedFiles.length > 0 && (
                  <div className="flex gap-1.5">
                    <Select
                      className="flex-1"
                      aria-label="Plik do powiązania"
                      value={linkFileCandidate}
                      disabled={busy}
                      onChange={(e) => setLinkFileCandidate(e.target.value)}
                    >
                      <option value="">— wybierz niepowiązany plik JSON —</option>
                      {unlinkedFiles.map((f) => (
                        <option key={f.relative_path} value={f.relative_path}>
                          {f.relative_path} ({STATE_LABELS[f.state] ?? f.state})
                        </option>
                      ))}
                    </Select>
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy || !linkFileCandidate}
                      onClick={() => void handleLinkFile()}
                    >
                      <Link2 className="h-3.5 w-3.5" />
                      Powiąż
                    </Button>
                  </div>
                )}
                {unitFiles.length === 0 ? (
                  <div className="text-slate-500">Brak powiązanych plików JSON.</div>
                ) : (
                  <ul className="space-y-1">
                    {unitFiles.map((f) => (
                      <li
                        key={f.relative_path}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-white px-2 py-1.5"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-medium text-slate-900">{f.relative_path}</div>
                          <div className="text-[10px] text-slate-500 tabular-nums">
                            {STATE_LABELS[f.state] ?? f.state} · {formatArea(f.geometric_floor_area_m2)} · pokoje:{" "}
                            {f.room_count} · snapshoty: {f.snapshot_count}
                          </div>
                        </div>
                        <div className="flex items-center gap-1">
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={busy}
                            onClick={() => handleOpenFileInEditor(f.relative_path)}
                          >
                            <FolderOpen className="h-3 w-3" />
                            Otwórz
                          </Button>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={`Odepnij ${f.relative_path}`}
                            disabled={busy}
                            onClick={() => void handleUnlinkFile(f.relative_path)}
                          >
                            <Unlink className="h-3.5 w-3.5 text-slate-600" />
                          </Button>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
                {unitPhotos.length > 0 && (
                  <div className="border-t border-slate-200 pt-1.5 text-[10px] text-slate-600">
                    Zaindeksowane zdjęcia z dossiers: <strong>{unitPhotos.length}</strong>
                  </div>
                )}
              </div>
            )}
          </section>
        </div>
      )}

      {tab === "documents" && (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 text-xs">
          {/* Upload document form */}
          <section className="space-y-2 rounded border border-slate-200 bg-slate-50 p-3 text-[11px]">
            <div className="font-semibold text-slate-900">Dodaj dokument do kartoteki</div>
            <div className="grid gap-2 md:grid-cols-4">
              <Select
                aria-label="Typ właściciela dokumentu"
                value={docOwnerKind}
                disabled={busy}
                onChange={(e) => {
                  const nextKind = e.target.value as OwnerKind;
                  setDocOwnerKind(nextKind);
                  const first =
                    nextKind === "building" ? buildings[0]?.building_id ?? "" : units[0]?.unit_id ?? "";
                  setDocOwnerId(first);
                }}
              >
                <option value="building">{OWNER_KIND_LABELS.building}</option>
                <option value="unit">{OWNER_KIND_LABELS.unit}</option>
              </Select>
              <Select
                aria-label="Właściciel dokumentu"
                value={docOwnerId}
                disabled={busy}
                onChange={(e) => setDocOwnerId(e.target.value)}
              >
                <option value="">— wybierz właściciela —</option>
                {docOwnerOptions.map((item) => {
                  const id = docOwnerKind === "building" ? (item as BuildingRecord).building_id : (item as UnitRecord).unit_id;
                  const lbl = docOwnerKind === "building" ? (item as BuildingRecord).name : (item as UnitRecord).label;
                  return (
                    <option key={id} value={id}>
                      {lbl} [{id}]
                    </option>
                  );
                })}
              </Select>
              <Select
                aria-label="Kategoria dokumentu"
                value={docCategory}
                disabled={busy}
                onChange={(e) => setDocCategory(e.target.value as DocumentCategory)}
              >
                {DOC_CATEGORIES.map((c) => (
                  <option key={c} value={c}>
                    {DOCUMENT_CATEGORY_LABELS[c]}
                  </option>
                ))}
              </Select>
              <Input
                placeholder="Tytuł dokumentu (domyślnie nazwa pliku)"
                aria-label="Tytuł dokumentu"
                value={docTitle}
                disabled={busy}
                onChange={(e) => setDocTitle(e.target.value)}
              />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                className="flex-1"
                placeholder="Notatki (opcjonalnie)"
                aria-label="Notatki dokumentu"
                value={docNotes}
                disabled={busy}
                onChange={(e) => setDocNotes(e.target.value)}
              />
              <input
                ref={docFileInputRef}
                type="file"
                accept=".pdf,.png,.jpg,.jpeg,.webp,.txt,.md,.csv,.json,.docx,.xlsx,.odt,.ods,.rtf,.zip,.dxf,.dwg"
                className="hidden"
                data-testid="doc-file-input"
                onChange={(e) => void handleUploadDocument(e)}
              />
              <Button
                size="sm"
                disabled={busy || !docOwnerId}
                onClick={() => docFileInputRef.current?.click()}
              >
                <Upload className="h-3.5 w-3.5" />
                Wgraj dokument (maks. 25 MB)
              </Button>
            </div>
          </section>

          {/* Filter & list */}
          <div className="flex items-center justify-between gap-2 text-[11px]">
            <h3 className="flex items-center gap-1.5 font-semibold text-slate-900">
              <FileText className="h-3.5 w-3.5 text-slate-600" />
              Dokumenty ({visibleDocuments.length})
            </h3>
            <Select
              className="w-48"
              aria-label="Filtruj dokumenty po kategorii"
              disabled={busy}
              value={docCategoryFilter}
              onChange={(e) => setDocCategoryFilter(e.target.value as DocumentCategory | "")}
            >
              <option value="">Wszystkie kategorie</option>
              {DOC_CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {DOCUMENT_CATEGORY_LABELS[c]}
                </option>
              ))}
            </Select>
          </div>
          {visibleDocuments.length === 0 ? (
            <div className="rounded border border-dashed border-slate-300 bg-slate-50 p-4 text-center text-[11px] text-slate-500">
              Brak dokumentów w wybranym widoku.
            </div>
          ) : (
            <ul className="divide-y divide-slate-200 rounded border border-slate-200 bg-white">
              {visibleDocuments.map((d) => (
                <li
                  key={d.document_id}
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[11px]"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="neutral">{DOCUMENT_CATEGORY_LABELS[d.category]}</Badge>
                      <span className="font-semibold text-slate-900">{d.title}</span>
                      <span className="font-mono text-[10px] text-slate-500">
                        {OWNER_KIND_LABELS[d.owner_kind]}: {d.owner_id}
                      </span>
                    </div>
                    <div className="mt-0.5 text-[10px] text-slate-500">
                      {d.filename} · {formatBytes(d.size_bytes)} · SHA-256:{" "}
                      <span className="font-mono">{d.sha256.slice(0, 12)}</span>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <a
                      href={scan2planApi.catalogDocumentFileUrl(d.document_id)}
                      download
                      className="inline-flex h-7 items-center gap-1 rounded border border-slate-300 bg-white px-2 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                    >
                      <Download className="h-3 w-3" />
                      Pobierz
                    </a>
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={`Usuń dokument ${d.title}`}
                      disabled={busy}
                      onClick={() => void handleDeleteDocument(d)}
                    >
                      <Trash2 className="h-3.5 w-3.5 text-red-600" />
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {tab === "context" && (
        <SiteContextTab
          buildings={buildings}
          units={units}
          ownerKind={ctxOwnerKind}
          ownerId={ctxOwnerId}
          onOwnerChange={(k, id) => {
            setCtxOwnerKind(k);
            setCtxOwnerId(id);
          }}
          busy={busy}
          onBusyChange={setBusySync}
          onContextsChanged={() => void loadCatalog()}
          onError={showError}
          onStatus={showStatus}
        />
      )}
    </Dialog>
  );
}
