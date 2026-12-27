import { AlertTriangle, Camera, CheckCircle2, FileText, Pencil, Trash2, Upload } from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import { ApiError, scan2planApi } from "@/lib/api";
import { OPENING_TYPE_LABELS, PHOTO_ELEMENT_KIND_LABELS, STRUCTURAL_TYPE_LABELS } from "@/lib/labels";
import type {
  DossierMetadata,
  MissingDataItem,
  OrphanedPhotoLink,
  PhotoAttachment,
  PhotoElementKind,
  SceneDTO,
} from "@/types/api";

export const MAX_PHOTO_UPLOAD_BYTES = 15 * 1024 * 1024; // 15 MB
export const MAX_DOSSIER_PHOTOS = 50;
const ALLOWED_EXT_RE = /\.(jpe?g|png|webp)$/i;
const HEIC_EXT_RE = /\.(heic|heif)$/i;

type DossierTabId = "card" | "photos" | "missing";

interface DossierDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sessionId: string;
  scene: SceneDTO;
  appBusy: boolean;
  onBusyChange: (busy: boolean) => void;
  onJumpToElementId: (elementId: string) => void;
  onNotice: (kind: "error" | "success", message: string) => void;
}

interface MetadataFormState {
  address: string;
  city: string;
  postal_code: string;
  building_year: string;
  floor_label: string;
  apartment_number: string;
  client_name: string;
  prepared_by: string;
  inspection_date: string;
  building_notes: string;
  general_notes: string;
}

const EMPTY_META_FORM: MetadataFormState = {
  address: "",
  city: "",
  postal_code: "",
  building_year: "",
  floor_label: "",
  apartment_number: "",
  client_name: "",
  prepared_by: "",
  inspection_date: "",
  building_notes: "",
  general_notes: "",
};

const PHOTO_KINDS: PhotoElementKind[] = ["general", "room", "wall", "opening", "segment"];

function metadataToForm(meta: DossierMetadata): MetadataFormState {
  return {
    address: meta.address ?? "",
    city: meta.city ?? "",
    postal_code: meta.postal_code ?? "",
    building_year: meta.building_year ?? "",
    floor_label: meta.floor_label ?? "",
    apartment_number: meta.apartment_number ?? "",
    client_name: meta.client_name ?? "",
    prepared_by: meta.prepared_by ?? "",
    inspection_date: meta.inspection_date ?? "",
    building_notes: meta.building_notes ?? "",
    general_notes: meta.general_notes ?? "",
  };
}

function formToMetadata(form: MetadataFormState): DossierMetadata {
  const norm = (val: string): string | null => {
    const trimmed = val.trim();
    return trimmed ? trimmed : null;
  };
  return {
    address: norm(form.address),
    city: norm(form.city),
    postal_code: norm(form.postal_code),
    building_year: norm(form.building_year),
    floor_label: norm(form.floor_label),
    apartment_number: norm(form.apartment_number),
    client_name: norm(form.client_name),
    prepared_by: norm(form.prepared_by),
    inspection_date: norm(form.inspection_date),
    building_notes: norm(form.building_notes),
    general_notes: norm(form.general_notes),
  };
}

function formsEqual(a: MetadataFormState, b: MetadataFormState): boolean {
  return (Object.keys(EMPTY_META_FORM) as Array<keyof MetadataFormState>).every((k) => a[k] === b[k]);
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result ?? "");
      const idx = result.indexOf(",");
      if (idx < 0) {
        reject(new Error("Nie udało się zakodować wybranego pliku zdjęcia (brak nagłówka base64)."));
        return;
      }
      resolve(result.slice(idx + 1));
    };
    reader.onerror = () => reject(new Error("Nie udało się odczytać wybranego pliku zdjęcia."));
    reader.readAsDataURL(file);
  });
}

function elementOptionsForKind(
  scene: SceneDTO,
  kind: PhotoElementKind,
): Array<{ id: string; label: string }> {
  switch (kind) {
    case "room":
      return scene.rooms.map((r) => ({ id: r.id, label: `${r.name} (${r.id})` }));
    case "wall":
      return scene.walls.map((w) => ({
        id: w.id,
        label: `${w.id} – ${STRUCTURAL_TYPE_LABELS[w.structural_type]}`,
      }));
    case "opening":
      return scene.openings.map((o) => ({
        id: o.id,
        label: `${o.id} – ${OPENING_TYPE_LABELS[o.opening_type]}`,
      }));
    case "segment":
      return scene.segments.map((s) => ({
        id: s.id,
        label: `${s.id} (${s.length_label_pl})`,
      }));
    default:
      return [];
  }
}

export function DossierDialog({
  open,
  onOpenChange,
  sessionId,
  scene,
  appBusy,
  onBusyChange,
  onJumpToElementId,
  onNotice,
}: DossierDialogProps) {
  const [tab, setTab] = React.useState<DossierTabId>("card");
  const [loading, setLoading] = React.useState(false);
  const [localBusy, setLocalBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [statusMsg, setStatusMsg] = React.useState<string | null>(null);

  const [persisted, setPersisted] = React.useState(false);
  const [updatedAtUtc, setUpdatedAtUtc] = React.useState<string | null>(null);
  const [savedForm, setSavedForm] = React.useState<MetadataFormState>(EMPTY_META_FORM);
  const [draftForm, setDraftForm] = React.useState<MetadataFormState>(EMPTY_META_FORM);
  const [photos, setPhotos] = React.useState<PhotoAttachment[]>([]);
  const [missingItems, setMissingItems] = React.useState<MissingDataItem[]>([]);
  const [orphanedPhotos, setOrphanedPhotos] = React.useState<OrphanedPhotoLink[]>([]);
  const [confirmDiscardOpen, setConfirmDiscardOpen] = React.useState(false);

  // Upload form state
  const [uploadCaption, setUploadCaption] = React.useState("");
  const [uploadTakenAt, setUploadTakenAt] = React.useState("");
  const [uploadKind, setUploadKind] = React.useState<PhotoElementKind>("general");
  const [uploadElementId, setUploadElementId] = React.useState("");

  // Edit / delete state per photo
  const [editingPhotoId, setEditingPhotoId] = React.useState<string | null>(null);
  const [editCaption, setEditCaption] = React.useState("");
  const [editTakenAt, setEditTakenAt] = React.useState("");
  const [editKind, setEditKind] = React.useState<PhotoElementKind>("general");
  const [editElementId, setEditElementId] = React.useState("");
  const [confirmDeleteId, setConfirmDeleteId] = React.useState<string | null>(null);
  const [failedThumbIds, setFailedThumbIds] = React.useState<Record<string, boolean>>({});

  const loadSeqRef = React.useRef(0);
  const opSeqRef = React.useRef(0);
  const localBusyRef = React.useRef(false);
  const sessionIdRef = React.useRef(sessionId);
  const onBusyChangeRef = React.useRef(onBusyChange);
  const busy = localBusy || appBusy;
  const metadataDirty = !formsEqual(draftForm, savedForm);

  React.useEffect(() => {
    onBusyChangeRef.current = onBusyChange;
  }, [onBusyChange]);

  React.useEffect(() => {
    sessionIdRef.current = sessionId;
    opSeqRef.current += 1;
    localBusyRef.current = false;
    setLocalBusy(false);
    setFailedThumbIds({});
    onBusyChangeRef.current(false);
  }, [sessionId]);

  const setLocalBusySync = React.useCallback((next: boolean) => {
    localBusyRef.current = next;
    setLocalBusy(next);
    onBusyChangeRef.current(next);
  }, []);

  React.useEffect(() => {
    return () => {
      opSeqRef.current += 1;
      localBusyRef.current = false;
      onBusyChangeRef.current(false);
    };
  }, []);

  const applyDossierError = React.useCallback((err: unknown) => {
    if (err instanceof ApiError) {
      setError(`${err.message} [${err.code}]`);
    } else if (err instanceof Error) {
      setError(err.message);
    } else {
      setError("Nie udało się przetworzyć żądania dokumentacji.");
    }
  }, []);

  const fetchDossier = React.useCallback(
    async (sid: string) => {
      const seq = ++loadSeqRef.current;
      setLoading(true);
      setError(null);
      try {
        const res = await scan2planApi.getDossier(sid);
        if (seq !== loadSeqRef.current || sessionIdRef.current !== sid) return;
        const form = metadataToForm(res.dossier.metadata);
        setSavedForm(form);
        setDraftForm(form);
        setPersisted(res.persisted);
        setUpdatedAtUtc(res.dossier.updated_at_utc);
        setPhotos(res.dossier.photos);
        setMissingItems(res.missing_items);
        setOrphanedPhotos(res.orphaned_photos);
      } catch (err) {
        if (seq === loadSeqRef.current && sessionIdRef.current === sid) {
          applyDossierError(err);
        }
      } finally {
        if (seq === loadSeqRef.current && sessionIdRef.current === sid) {
          setLoading(false);
        }
      }
    },
    [applyDossierError],
  );

  React.useEffect(() => {
    if (!open) {
      setConfirmDiscardOpen(false);
      setConfirmDeleteId(null);
      setEditingPhotoId(null);
      return;
    }
    setStatusMsg(null);
    setConfirmDiscardOpen(false);
    setConfirmDeleteId(null);
    setEditingPhotoId(null);
    setFailedThumbIds({});
    void fetchDossier(sessionId);
  }, [open, sessionId, fetchDossier]);

  const requestClose = (nextOpen: boolean) => {
    if (nextOpen || localBusyRef.current || appBusy) return;
    if (metadataDirty) {
      setConfirmDiscardOpen(true);
      return;
    }
    onOpenChange(false);
  };

  const handleSaveCard = async (e: React.FormEvent) => {
    e.preventDefault();
    if (localBusyRef.current || appBusy || loading) return;
    const reqSid = sessionId;
    const opSeq = ++opSeqRef.current;
    setLocalBusySync(true);
    setError(null);
    setStatusMsg(null);
    try {
      const res = await scan2planApi.updateDossier(reqSid, formToMetadata(draftForm));
      if (opSeq !== opSeqRef.current || sessionIdRef.current !== reqSid) return;
      const form = metadataToForm(res.dossier.metadata);
      setSavedForm(form);
      setDraftForm(form);
      setPersisted(res.persisted);
      setUpdatedAtUtc(res.dossier.updated_at_utc);
      setPhotos(res.dossier.photos);
      setMissingItems(res.missing_items);
      setOrphanedPhotos(res.orphaned_photos);
      setConfirmDiscardOpen(false);
      setStatusMsg("Zapisano kartę lokalu w osobnym pliku dossier.");
      onNotice("success", "Zapisano kartę lokalu.");
    } catch (err) {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) applyDossierError(err);
    } finally {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) setLocalBusySync(false);
    }
  };

  const handleUploadKindChange = (nextKind: PhotoElementKind) => {
    setUploadKind(nextKind);
    if (nextKind === "general") {
      setUploadElementId("");
    } else {
      const opts = elementOptionsForKind(scene, nextKind);
      setUploadElementId(opts[0]?.id ?? "");
    }
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || localBusyRef.current || appBusy || loading) return;

    setError(null);
    setStatusMsg(null);

    if (photos.length >= MAX_DOSSIER_PHOTOS) {
      setError(`Osiągnięto maksymalny limit zdjęć w karcie lokalu (${MAX_DOSSIER_PHOTOS}).`);
      return;
    }
    if (HEIC_EXT_RE.test(file.name)) {
      setError("Format HEIC/HEIF nie jest obsługiwany w v0.6. Przekonwertuj zdjęcie do JPG, PNG lub WEBP.");
      return;
    }
    if (!ALLOWED_EXT_RE.test(file.name)) {
      setError("Nieobsługiwany format zdjęcia. Dozwolone: JPG, JPEG, PNG, WEBP.");
      return;
    }
    if (file.size <= 0) {
      setError("Wybrany plik zdjęcia jest pusty (0 B).");
      return;
    }
    if (file.size > MAX_PHOTO_UPLOAD_BYTES) {
      setError("Wybrane zdjęcie przekracza limit 15 MB.");
      return;
    }
    if (uploadKind !== "general" && !uploadElementId.trim()) {
      setError("Wybierz element, do którego chcesz przypiąć zdjęcie, albo ustaw typ „Ogólne”.");
      return;
    }

    const reqSid = sessionId;
    const opSeq = ++opSeqRef.current;
    setLocalBusySync(true);
    try {
      const dataBase64 = await fileToBase64(file);
      if (opSeq !== opSeqRef.current || sessionIdRef.current !== reqSid) return;
      const res = await scan2planApi.uploadPhoto(reqSid, {
        filename: file.name,
        data_base64: dataBase64,
        caption: uploadCaption.trim() || null,
        taken_at: uploadTakenAt.trim() || null,
        linked_element_kind: uploadKind,
        linked_element_id: uploadKind === "general" ? null : uploadElementId.trim(),
      });
      if (opSeq !== opSeqRef.current || sessionIdRef.current !== reqSid) return;
      setPhotos((prev) => [...prev, res.photo]);
      setOrphanedPhotos(res.orphaned_photos);
      setUploadCaption("");
      setUploadTakenAt("");
      const msg = res.had_exif_stripped
        ? "Zdjęcie zapisane — usunięto metadane EXIF/GPS/XMP/IPTC."
        : "Zdjęcie zapisane i zweryfikowane (bez metadanych EXIF/GPS/XMP/IPTC).";
      setStatusMsg(msg);
      onNotice("success", msg);
    } catch (err) {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) applyDossierError(err);
    } finally {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) setLocalBusySync(false);
    }
  };

  const startEditPhoto = (photo: PhotoAttachment) => {
    setEditingPhotoId(photo.photo_id);
    setConfirmDeleteId(null);
    setEditCaption(photo.caption ?? "");
    setEditTakenAt(photo.taken_at ?? "");
    setEditKind(photo.linked_element_kind);
    setEditElementId(photo.linked_element_id ?? "");
    setError(null);
  };

  const handleEditKindChange = (nextKind: PhotoElementKind) => {
    setEditKind(nextKind);
    if (nextKind === "general") {
      setEditElementId("");
    } else {
      const opts = elementOptionsForKind(scene, nextKind);
      setEditElementId(opts[0]?.id ?? "");
    }
  };

  const handleSavePhotoEdit = async (photoId: string) => {
    if (localBusyRef.current || appBusy || loading) return;
    if (editKind !== "general" && !editElementId.trim()) {
      setError("Zdjęcie przypięte do elementu wymaga wskazania elementu.");
      return;
    }
    const reqSid = sessionId;
    const opSeq = ++opSeqRef.current;
    setLocalBusySync(true);
    setError(null);
    setStatusMsg(null);
    try {
      const res = await scan2planApi.updatePhoto(reqSid, photoId, {
        caption: editCaption.trim() || null,
        taken_at: editTakenAt.trim() || null,
        linked_element_kind: editKind,
        linked_element_id: editKind === "general" ? null : editElementId.trim(),
      });
      if (opSeq !== opSeqRef.current || sessionIdRef.current !== reqSid) return;
      setPhotos(res.photos);
      setOrphanedPhotos(res.orphaned_photos);
      setEditingPhotoId(null);
      setStatusMsg("Zaktualizowano opis i powiązanie zdjęcia.");
    } catch (err) {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) applyDossierError(err);
    } finally {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) setLocalBusySync(false);
    }
  };

  const handleDeletePhoto = async (photoId: string) => {
    if (localBusyRef.current || appBusy || loading) return;
    const reqSid = sessionId;
    const opSeq = ++opSeqRef.current;
    setLocalBusySync(true);
    setError(null);
    setStatusMsg(null);
    try {
      const res = await scan2planApi.deletePhoto(reqSid, photoId);
      if (opSeq !== opSeqRef.current || sessionIdRef.current !== reqSid) return;
      setPhotos(res.photos);
      setOrphanedPhotos(res.orphaned_photos);
      setConfirmDeleteId(null);
      if (editingPhotoId === photoId) setEditingPhotoId(null);
      setStatusMsg("Usunięto zdjęcie z karty lokalu.");
    } catch (err) {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) applyDossierError(err);
    } finally {
      if (opSeq === opSeqRef.current && sessionIdRef.current === reqSid) setLocalBusySync(false);
    }
  };

  const orphanByPhotoId = React.useMemo(() => {
    const map = new Map<string, OrphanedPhotoLink>();
    for (const o of orphanedPhotos) map.set(o.photo_id, o);
    return map;
  }, [orphanedPhotos]);

  const missingCount = missingItems.length + orphanedPhotos.length;
  const tabItems: TabItem<DossierTabId>[] = [
    {
      id: "card",
      label: metadataDirty ? "Karta lokalu *" : "Karta lokalu",
    },
    {
      id: "photos",
      label: `Zdjęcia (${photos.length}/${MAX_DOSSIER_PHOTOS})`,
      badge: orphanedPhotos.length > 0 ? orphanedPhotos.length : undefined,
      badgeVariant: "danger",
    },
    {
      id: "missing",
      label: "Braki i powiązania",
      badge: missingCount > 0 ? missingCount : undefined,
      badgeVariant: orphanedPhotos.length > 0 ? "danger" : "warning",
    },
  ];

  const uploadOptions = elementOptionsForKind(scene, uploadKind);
  const editOptions = elementOptionsForKind(scene, editKind);
  const editOptionHasCurrent =
    editKind === "general" ||
    !editElementId ||
    editOptions.some((o) => o.id === editElementId);

  return (
    <Dialog
      open={open}
      onOpenChange={requestClose}
      disableDismiss={busy || confirmDiscardOpen}
      title="Dokumentacja i zdjęcia lokalu"
      description={`Projekt: ${scene.project_name} (${scene.project_id}) · rewizja r${scene.revision}`}
      className="max-w-4xl"
    >
      <div className="flex max-h-[75vh] flex-col gap-3">
        <div className="flex items-center justify-between border-b border-slate-200">
          <Tabs items={tabItems} value={tab} onValueChange={setTab} disabled={busy || loading} />
          <div className="pb-1 text-[10px] text-slate-500 whitespace-nowrap">
            {persisted
              ? `Zapisano${updatedAtUtc ? `: ${updatedAtUtc}` : ""}`
              : "Domyślne (niezapisane dossier)"}
          </div>
        </div>

        {confirmDiscardOpen && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950"
          >
            <span>Masz niezapisane zmiany w karcie lokalu. Zamknąć okno bez zapisu?</span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" onClick={() => setConfirmDiscardOpen(false)}>
                Zostań
              </Button>
              <Button
                size="sm"
                variant="outlineDanger"
                onClick={() => {
                  setDraftForm(savedForm);
                  setConfirmDiscardOpen(false);
                  onOpenChange(false);
                }}
              >
                Odrzuć zmiany
              </Button>
            </div>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-900"
          >
            {error}
          </div>
        )}

        {statusMsg && (
          <div
            role="status"
            className="flex items-center gap-1.5 rounded border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-900"
          >
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
            <span>{statusMsg}</span>
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-y-auto pr-1">
          {loading ? (
            <p className="py-8 text-center text-xs text-slate-500">Wczytywanie dossier…</p>
          ) : tab === "card" ? (
            <form onSubmit={(e) => void handleSaveCard(e)} className="space-y-3">
              <div className="rounded border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-700">
                <p>
                  Dane karty lokalu zapisywane są w osobnym pliku <code>dossier</code> poza modelem geometrycznym <strong>Apartment</strong>. Puste pola trafiają do dokumentów jako <strong>„brak danych”</strong>.
                </p>
                <p className="mt-1 text-[10px] text-slate-500">
                  Dokumenty mają charakter roboczy i nie zawierają wygenerowanych podpisów, pieczątek ani numerów uprawnień.
                </p>
              </div>

              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div className="space-y-1 sm:col-span-2">
                  <label htmlFor="dossier-address" className="text-[11px] font-medium text-slate-700">
                    Adres lokalu / budynku
                  </label>
                  <Input
                    id="dossier-address"
                    value={draftForm.address}
                    onChange={(e) => setDraftForm((f) => ({ ...f, address: e.target.value }))}
                    placeholder="np. ul. Kamieniczna 7"
                    maxLength={240}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-city" className="text-[11px] font-medium text-slate-700">
                    Miasto
                  </label>
                  <Input
                    id="dossier-city"
                    value={draftForm.city}
                    onChange={(e) => setDraftForm((f) => ({ ...f, city: e.target.value }))}
                    placeholder="brak danych"
                    maxLength={240}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-postal" className="text-[11px] font-medium text-slate-700">
                    Kod pocztowy
                  </label>
                  <Input
                    id="dossier-postal"
                    value={draftForm.postal_code}
                    onChange={(e) => setDraftForm((f) => ({ ...f, postal_code: e.target.value }))}
                    placeholder="np. 00-001"
                    maxLength={32}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-apt-num" className="text-[11px] font-medium text-slate-700">
                    Numer lokalu
                  </label>
                  <Input
                    id="dossier-apt-num"
                    value={draftForm.apartment_number}
                    onChange={(e) => setDraftForm((f) => ({ ...f, apartment_number: e.target.value }))}
                    placeholder="brak danych"
                    maxLength={64}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-floor" className="text-[11px] font-medium text-slate-700">
                    Kondygnacja / piętro
                  </label>
                  <Input
                    id="dossier-floor"
                    value={draftForm.floor_label}
                    onChange={(e) => setDraftForm((f) => ({ ...f, floor_label: e.target.value }))}
                    placeholder="np. II piętro"
                    maxLength={64}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-year" className="text-[11px] font-medium text-slate-700">
                    Rok budowy
                  </label>
                  <Input
                    id="dossier-year"
                    value={draftForm.building_year}
                    onChange={(e) => setDraftForm((f) => ({ ...f, building_year: e.target.value }))}
                    placeholder="np. ok. 1910 (niezweryfikowany)"
                    maxLength={32}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-date" className="text-[11px] font-medium text-slate-700">
                    Data oględzin / pomiaru
                  </label>
                  <Input
                    id="dossier-date"
                    value={draftForm.inspection_date}
                    onChange={(e) => setDraftForm((f) => ({ ...f, inspection_date: e.target.value }))}
                    placeholder="np. 2026-12-27"
                    maxLength={32}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-client" className="text-[11px] font-medium text-slate-700">
                    Zleceniodawca
                  </label>
                  <Input
                    id="dossier-client"
                    value={draftForm.client_name}
                    onChange={(e) => setDraftForm((f) => ({ ...f, client_name: e.target.value }))}
                    placeholder="brak danych"
                    maxLength={240}
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor="dossier-prepared" className="text-[11px] font-medium text-slate-700">
                    Sporządził(a)
                  </label>
                  <Input
                    id="dossier-prepared"
                    value={draftForm.prepared_by}
                    onChange={(e) => setDraftForm((f) => ({ ...f, prepared_by: e.target.value }))}
                    placeholder="brak danych"
                    maxLength={240}
                  />
                </div>
                <div className="space-y-1 sm:col-span-2">
                  <label htmlFor="dossier-building-notes" className="text-[11px] font-medium text-slate-700">
                    Uwagi o budynku / konstrukcji
                  </label>
                  <textarea
                    id="dossier-building-notes"
                    rows={2}
                    maxLength={4000}
                    value={draftForm.building_notes}
                    onChange={(e) => setDraftForm((f) => ({ ...f, building_notes: e.target.value }))}
                    placeholder="Opis stanu technicznego, materiałów, widocznych spękań…"
                    className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none"
                  />
                </div>
                <div className="space-y-1 sm:col-span-2">
                  <label htmlFor="dossier-general-notes" className="text-[11px] font-medium text-slate-700">
                    Uwagi ogólne do dokumentacji
                  </label>
                  <textarea
                    id="dossier-general-notes"
                    rows={2}
                    maxLength={4000}
                    value={draftForm.general_notes}
                    onChange={(e) => setDraftForm((f) => ({ ...f, general_notes: e.target.value }))}
                    placeholder="Dodatkowe ustalenia, ograniczenia pomiaru…"
                    className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none"
                  />
                </div>
              </div>

              <div className="flex items-center justify-between border-t border-slate-200 pt-3">
                <span className="text-[11px] text-slate-500">
                  {metadataDirty ? "Niezapisane zmiany w karcie lokalu." : "Brak niezapisanych zmian."}
                </span>
                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={!metadataDirty || busy}
                    onClick={() => setDraftForm(savedForm)}
                  >
                    Cofnij zmiany
                  </Button>
                  <Button
                    type="submit"
                    variant="default"
                    data-testid="save-dossier-btn"
                    disabled={busy || (!metadataDirty && persisted)}
                  >
                    <FileText className="h-3.5 w-3.5" />
                    Zapisz kartę
                  </Button>
                </div>
              </div>
            </form>
          ) : tab === "photos" ? (
            <div className="space-y-3">
              <div className="rounded border border-slate-200 bg-slate-50 p-3 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-medium text-slate-800">
                    <Upload className="h-3.5 w-3.5 text-blue-600" />
                    <span>Dodaj zdjęcie (JPG, PNG, WEBP · maks. 15 MB · maks. 50 zdjęć)</span>
                  </div>
                  <Badge variant="info">Strip EXIF / GPS / XMP / IPTC / ICC</Badge>
                </div>
                <p className="text-[10px] text-slate-600">
                  Obrazy są automatycznie obracane wg EXIF i odbudowywane z czystych pikseli RGB — metadane GPS, XMP, IPTC, ICC i komentarze są usuwane przed zapisem na dysku.
                </p>

                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="space-y-1">
                    <label htmlFor="photo-upload-kind" className="text-[10px] font-medium text-slate-600">
                      Powiązanie
                    </label>
                    <Select
                      id="photo-upload-kind"
                      value={uploadKind}
                      onChange={(e) => handleUploadKindChange(e.target.value as PhotoElementKind)}
                    >
                      {PHOTO_KINDS.map((k) => (
                        <option key={k} value={k}>
                          {PHOTO_ELEMENT_KIND_LABELS[k]}
                        </option>
                      ))}
                    </Select>
                  </div>
                  <div className="space-y-1">
                    <label htmlFor="photo-upload-el" className="text-[10px] font-medium text-slate-600">
                      Element
                    </label>
                    <Select
                      id="photo-upload-el"
                      value={uploadElementId}
                      disabled={uploadKind === "general" || uploadOptions.length === 0}
                      onChange={(e) => setUploadElementId(e.target.value)}
                    >
                      {uploadKind === "general" ? (
                        <option value="">— cały lokal —</option>
                      ) : uploadOptions.length === 0 ? (
                        <option value="">Brak elementów tego typu</option>
                      ) : (
                        uploadOptions.map((o) => (
                          <option key={o.id} value={o.id}>
                            {o.label}
                          </option>
                        ))
                      )}
                    </Select>
                  </div>
                  <div className="space-y-1">
                    <label htmlFor="photo-upload-taken" className="text-[10px] font-medium text-slate-600">
                      Data wykonania (opcjonalnie)
                    </label>
                    <Input
                      id="photo-upload-taken"
                      value={uploadTakenAt}
                      onChange={(e) => setUploadTakenAt(e.target.value)}
                      placeholder="np. 2026-12-27"
                      maxLength={64}
                    />
                  </div>
                  <div className="space-y-1">
                    <label htmlFor="photo-upload-caption" className="text-[10px] font-medium text-slate-600">
                      Opis (opcjonalnie)
                    </label>
                    <Input
                      id="photo-upload-caption"
                      value={uploadCaption}
                      onChange={(e) => setUploadCaption(e.target.value)}
                      placeholder="np. Pęknięcie nadproża"
                      maxLength={1000}
                    />
                  </div>
                </div>

                <div className="flex items-center gap-2 pt-0.5">
                  <label className="inline-flex cursor-pointer items-center gap-1.5 rounded border border-blue-600 bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 has-[:disabled]:pointer-events-none has-[:disabled]:opacity-50 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-blue-500 has-[:focus-visible]:ring-offset-1">
                    <Camera className="h-3.5 w-3.5" />
                    <span>Wybierz plik zdjęcia…</span>
                    <input
                      data-testid="photo-file-input"
                      type="file"
                      accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
                      disabled={busy || photos.length >= MAX_DOSSIER_PHOTOS}
                      onChange={(e) => void handleFileChange(e)}
                      className="sr-only"
                    />
                  </label>
                  {photos.length >= MAX_DOSSIER_PHOTOS && (
                    <span className="text-[11px] font-medium text-amber-800">
                      Osiągnięto limit {MAX_DOSSIER_PHOTOS} zdjęć.
                    </span>
                  )}
                </div>
              </div>

              {photos.length === 0 ? (
                <div className="rounded border border-dashed border-slate-300 bg-white px-4 py-8 text-center text-xs text-slate-500">
                  Brak załączonych zdjęć. Dodaj pierwsze zdjęcie powyżej, aby uwzględnić je w dokumentacji foto PDF, DOCX i paczce ZIP.
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                  {photos.map((photo) => {
                    const orphan = orphanByPhotoId.get(photo.photo_id);
                    const isEditing = editingPhotoId === photo.photo_id;
                    const isConfirmingDelete = confirmDeleteId === photo.photo_id;
                    return (
                      <div
                        key={photo.photo_id}
                        data-testid={`photo-card-${photo.photo_id}`}
                        className="flex flex-col gap-2 rounded border border-slate-200 bg-white p-2.5"
                      >
                        <div className="flex gap-2.5">
                          {failedThumbIds[photo.photo_id] ? (
                            <div className="flex h-20 w-24 shrink-0 items-center justify-center rounded border border-slate-200 bg-slate-100 px-1 text-center text-[10px] text-slate-600">
                              Brak podglądu
                            </div>
                          ) : (
                            <img
                              src={scan2planApi.photoImageUrl(sessionId, photo.photo_id, photo.sha256)}
                              alt={photo.caption || photo.filename}
                              loading="lazy"
                              onError={() =>
                                setFailedThumbIds((prev) => ({ ...prev, [photo.photo_id]: true }))
                              }
                              className="h-20 w-24 shrink-0 rounded border border-slate-200 bg-slate-100 object-cover"
                            />
                          )}
                          <div className="min-w-0 flex-1 space-y-1 text-[11px]">
                            <div className="flex items-start justify-between gap-1">
                              <span className="truncate font-semibold text-slate-900" title={photo.filename}>
                                {photo.filename}
                              </span>
                              <span className="shrink-0 font-mono text-[10px] text-slate-600">
                                {photo.photo_id}
                              </span>
                            </div>
                            <div className="flex flex-wrap items-center gap-1">
                              <Badge variant={orphan ? "danger" : "neutral"}>
                                {PHOTO_ELEMENT_KIND_LABELS[photo.linked_element_kind]}
                                {photo.linked_element_id ? `: ${photo.linked_element_id}` : ""}
                              </Badge>
                              {orphan && <Badge variant="danger">Osierocone powiązanie</Badge>}
                            </div>
                            <p className="text-slate-700 break-words">
                              {photo.caption || <span className="text-slate-600">Brak opisu</span>}
                            </p>
                            <p className="text-[10px] text-slate-500 font-mono">
                              {photo.width_px && photo.height_px
                                ? `${photo.width_px}×${photo.height_px} px`
                                : "brak danych"}
                              {photo.taken_at ? ` · ${photo.taken_at}` : ""}
                              {` · SHA-256: ${photo.sha256.slice(0, 12)}`}
                            </p>
                          </div>
                        </div>

                        {orphan && (
                          <p className="rounded border border-red-200 bg-red-50 px-2 py-1 text-[10px] text-red-800">
                            {orphan.message_pl}
                          </p>
                        )}

                        {isEditing ? (
                          <div className="space-y-2 border-t border-slate-100 pt-2">
                            <div className="grid grid-cols-2 gap-2">
                              <Select
                                aria-label="Typ powiązania zdjęcia"
                                value={editKind}
                                onChange={(e) => handleEditKindChange(e.target.value as PhotoElementKind)}
                              >
                                {PHOTO_KINDS.map((k) => (
                                  <option key={k} value={k}>
                                    {PHOTO_ELEMENT_KIND_LABELS[k]}
                                  </option>
                                ))}
                              </Select>
                              <Select
                                aria-label="Element powiązany ze zdjęciem"
                                value={editElementId}
                                disabled={
                                  editKind === "general" ||
                                  (editOptions.length === 0 && !editElementId)
                                }
                                onChange={(e) => setEditElementId(e.target.value)}
                              >
                                {editKind === "general" ? (
                                  <option value="">— cały lokal —</option>
                                ) : editOptions.length === 0 && editOptionHasCurrent ? (
                                  <option value="">Brak elementów tego typu</option>
                                ) : (
                                  <>
                                    {!editOptionHasCurrent && (
                                      <option value={editElementId}>
                                        {editElementId} (nie istnieje w bieżącej rewizji)
                                      </option>
                                    )}
                                    {editOptions.map((o) => (
                                      <option key={o.id} value={o.id}>
                                        {o.label}
                                      </option>
                                    ))}
                                  </>
                                )}
                              </Select>
                            </div>
                            <Input
                              aria-label="Edycja opisu zdjęcia"
                              value={editCaption}
                              onChange={(e) => setEditCaption(e.target.value)}
                              placeholder="Opis zdjęcia"
                              maxLength={1000}
                            />
                            <Input
                              aria-label="Edycja daty wykonania zdjęcia"
                              value={editTakenAt}
                              onChange={(e) => setEditTakenAt(e.target.value)}
                              placeholder="Data wykonania (np. 2026-12-27)"
                              maxLength={64}
                            />
                            <div className="flex justify-end gap-1.5">
                              <Button
                                size="sm"
                                variant="secondary"
                                disabled={busy}
                                onClick={() => setEditingPhotoId(null)}
                              >
                                Anuluj
                              </Button>
                              <Button
                                size="sm"
                                variant="default"
                                data-testid={`save-photo-${photo.photo_id}`}
                                disabled={busy}
                                onClick={() => void handleSavePhotoEdit(photo.photo_id)}
                              >
                                Zapisz
                              </Button>
                            </div>
                          </div>
                        ) : (
                          <div className="flex items-center justify-end gap-1.5 border-t border-slate-100 pt-1.5">
                            {isConfirmingDelete ? (
                              <>
                                <span className="mr-auto text-[10px] text-red-700">
                                  Usunąć to zdjęcie z karty?
                                </span>
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  disabled={busy}
                                  onClick={() => setConfirmDeleteId(null)}
                                >
                                  Anuluj
                                </Button>
                                <Button
                                  size="sm"
                                  variant="destructive"
                                  data-testid={`confirm-delete-photo-${photo.photo_id}`}
                                  disabled={busy}
                                  onClick={() => void handleDeletePhoto(photo.photo_id)}
                                >
                                  Potwierdź usunięcie
                                </Button>
                              </>
                            ) : (
                              <>
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  data-testid={`edit-photo-${photo.photo_id}`}
                                  disabled={busy}
                                  onClick={() => startEditPhoto(photo)}
                                >
                                  <Pencil className="h-3 w-3" />
                                  Edytuj
                                </Button>
                                <Button
                                  size="sm"
                                  variant="outlineDanger"
                                  data-testid={`delete-photo-${photo.photo_id}`}
                                  disabled={busy}
                                  onClick={() => setConfirmDeleteId(photo.photo_id)}
                                >
                                  <Trash2 className="h-3 w-3" />
                                  Usuń
                                </Button>
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              <div className="rounded border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-700">
                Brakujące wymiary pozostają jako <strong>„brak danych”</strong> i nigdy nie są zastępowane zerem w zestawieniach XLSX, karcie DOCX ani foto PDF.
              </div>

              {orphanedPhotos.length > 0 && (
                <div className="space-y-1.5">
                  <h3 className="flex items-center gap-1.5 text-xs font-semibold text-red-800">
                    <AlertTriangle className="h-3.5 w-3.5" />
                    Osierocone powiązania zdjęć ({orphanedPhotos.length})
                  </h3>
                  {orphanedPhotos.map((o) => (
                    <div
                      key={`${o.photo_id}:${o.linked_element_id}`}
                      className="flex flex-wrap items-center justify-between gap-2 rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900"
                    >
                      <span>
                        <strong>{o.photo_id}</strong> → <code>{o.linked_element_id}</code>: {o.message_pl}
                      </span>
                      <Button size="sm" variant="secondary" onClick={() => setTab("photos")}>
                        Popraw w Zdjęciach
                      </Button>
                    </div>
                  ))}
                </div>
              )}

              <div className="space-y-1.5">
                <h3 className="text-xs font-semibold text-slate-800">
                  Brakujące lub niezweryfikowane dane pomiarowe ({missingItems.length})
                </h3>
                {missingItems.length === 0 ? (
                  <p className="rounded border border-emerald-200 bg-emerald-50 px-3 py-3 text-xs text-emerald-900">
                    Brak wykrytych braków pomiarowych w bieżącej rewizji.
                  </p>
                ) : (
                  <div className="space-y-1.5">
                    {missingItems.map((item, idx) => (
                      <div
                        key={`${item.element_id}:${item.field}:${idx}`}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-slate-800"
                      >
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-1.5">
                            <Badge variant="warning">{item.category}</Badge>
                            <code className="text-[10px] text-slate-600">{item.element_id}</code>
                          </div>
                          <p className="text-[11px]">{item.message_pl}</p>
                        </div>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => {
                            if (metadataDirty) {
                              setConfirmDiscardOpen(true);
                              return;
                            }
                            onOpenChange(false);
                            onJumpToElementId(item.element_id);
                          }}
                        >
                          Pokaż element
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>

        <div className="flex justify-end border-t border-slate-200 pt-2">
          <Button variant="secondary" disabled={busy} onClick={() => requestClose(false)}>
            Zamknij
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
