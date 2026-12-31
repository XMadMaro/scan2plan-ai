import {
  AlertTriangle,
  CheckCircle2,
  FileArchive,
  Link2,
  Plus,
  Ruler,
  ShieldCheck,
  Smartphone,
  Trash2,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import { ApiError, fileToBase64, scan2planApi } from "@/lib/api";
import {
  BLE_PROFILE_LABELS,
  CAPTURE_PARKSIDE_NOTE_PL,
  CAPTURE_ROOM_MODE_LABELS,
  CAPTURE_TRANSFER_NOTE_PL,
  DRAFT_TAKEOFF_NOTICE_PL,
  SEVERITY_LABELS,
  SOURCE_LABELS,
  STATUS_LABELS,
  severityBadgeVariant,
} from "@/lib/labels";
import { formatPlNumber, parseDecimalInput } from "@/lib/numbers";
import type {
  BleProfileName,
  BleRangefinderReading,
  CapturePreviewRequest,
  CapturePreviewResponse,
  CapturedRoomInput,
  DiagonalMeasurementInput,
  MobileCaptureBundle,
  RoomStitchLink,
  SceneDTO,
  SessionResponse,
} from "@/types/api";

type CaptureTabId = "bundle" | "manual";

interface ManualRoomDraft {
  room_id: string;
  room_name: string;
  mode: "rectangle" | "triangulation";
  widthRaw: string;
  lengthRaw: string;
  heightRaw: string;
  sidesRaw: string;
  diagonalsRaw: string;
}

interface ManualLinkDraft {
  link_id: string;
  from_room_id: string;
  from_segment_index: string;
  to_room_id: string;
  to_segment_index: string;
  offsetRaw: string;
  thicknessRaw: string;
}

export interface CaptureImportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  hasUnsavedSession: boolean;
  onImported: (session: SessionResponse, relativePath: string) => void;
}

const MAX_ZIP_UPLOAD_BYTES = 50 * 1024 * 1024;
const MAX_JSON_UPLOAD_BYTES = 5 * 1024 * 1024;
const SAFE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

function readFileAsText(file: File): Promise<string> {
  if (typeof file.text === "function") {
    return file.text();
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(new Error("Nie udało się odczytać wybranego pliku."));
    reader.onabort = () => reject(new Error("Przerwano odczyt wybranego pliku."));
    reader.readAsText(file, "utf-8");
  });
}

function sanitizeCaptureFilename(raw: string): string {
  const cleaned = raw
    .trim()
    .replace(/[^A-Za-z0-9._-]+/g, "_")
    .replace(/^[._]+|[._]+$/g, "");
  if (!cleaned) return "import_android.json";
  return cleaned.toLowerCase().endsWith(".json") ? cleaned : `${cleaned}.json`;
}

function formatError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return `${err.message} [${err.code}]`;
  if (err instanceof Error && err.message.trim()) return err.message;
  return fallback;
}

function parseListNumbers(raw: string): number[] | null {
  const parts = raw
    .split(/[;\s]+/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0) return [];
  const out: number[] = [];
  for (const p of parts) {
    const val = parseDecimalInput(p);
    if (val === null || val <= 0) return null;
    out.push(val);
  }
  return out;
}

function parseDiagonals(raw: string): DiagonalMeasurementInput[] | null {
  const trimmed = raw.trim();
  if (!trimmed) return [];
  const parts = trimmed
    .split(";")
    .map((p) => p.trim())
    .filter(Boolean);
  const out: DiagonalMeasurementInput[] = [];
  for (const p of parts) {
    const match = /^(\d+)\s*-\s*(\d+)\s*[:=]\s*(.+)$/.exec(p);
    if (!match) return null;
    const fromIdx = Number.parseInt(match[1] ?? "", 10);
    const toIdx = Number.parseInt(match[2] ?? "", 10);
    const len = parseDecimalInput(match[3] ?? "");
    if (!Number.isInteger(fromIdx) || !Number.isInteger(toIdx) || len === null || len <= 0) {
      return null;
    }
    out.push({ from_vertex_index: fromIdx, to_vertex_index: toIdx, length_m: len });
  }
  return out;
}

function SceneStitchPreview({ scene }: { scene: SceneDTO }) {
  const { viewbox, rooms, segments } = scene;
  const vb = `${viewbox.x} ${viewbox.y} ${Math.max(viewbox.width, 10)} ${Math.max(viewbox.height, 10)}`;
  const fontSize = Math.max(viewbox.width, viewbox.height) * 0.032;
  const strokeW = Math.max(viewbox.width, viewbox.height) * 0.005;

  return (
    <svg
      viewBox={vb}
      className="h-48 w-full rounded border border-slate-300 bg-white"
      role="img"
      aria-label="Podgląd połączonych pomieszczeń"
      data-testid="capture-preview-svg"
    >
      {rooms.map((room) => {
        if (room.polygon_svg.length < 3) return null;
        const pts = room.polygon_svg.map((p) => `${p.x},${p.y}`).join(" ");
        const labelPt = room.label_point_svg;
        return (
          <g key={room.id}>
            <polygon
              points={pts}
              fill="#dbeafe"
              fillOpacity={0.5}
              stroke="#0f172a"
              strokeWidth={strokeW}
              strokeLinejoin="round"
            />
            {labelPt && (
              <text
                x={labelPt.x}
                y={labelPt.y}
                textAnchor="middle"
                dominantBaseline="middle"
                fontSize={fontSize}
                fill="#0f172a"
                fontWeight={600}
              >
                {room.name}
              </text>
            )}
          </g>
        );
      })}
      {segments.map((seg) => (
        <line
          key={seg.id}
          x1={seg.start_svg.x}
          y1={seg.start_svg.y}
          x2={seg.end_svg.x}
          y2={seg.end_svg.y}
          stroke={seg.status === "unverified" ? "#d97706" : "#1e293b"}
          strokeWidth={strokeW * 1.1}
        />
      ))}
    </svg>
  );
}

const DEFAULT_ROOMS: ManualRoomDraft[] = [
  {
    room_id: "salon",
    room_name: "Salon",
    mode: "rectangle",
    widthRaw: "4,00",
    lengthRaw: "3,00",
    heightRaw: "",
    sidesRaw: "",
    diagonalsRaw: "",
  },
  {
    room_id: "kuchnia",
    room_name: "Kuchnia",
    mode: "rectangle",
    widthRaw: "3,00",
    lengthRaw: "3,00",
    heightRaw: "",
    sidesRaw: "",
    diagonalsRaw: "",
  },
];

const DEFAULT_LINKS: ManualLinkDraft[] = [
  {
    link_id: "l1",
    from_room_id: "salon",
    from_segment_index: "1",
    to_room_id: "kuchnia",
    to_segment_index: "3",
    offsetRaw: "0",
    thicknessRaw: "",
  },
];

export function CaptureImportDialog({
  open,
  onOpenChange,
  hasUnsavedSession,
  onImported,
}: CaptureImportDialogProps) {
  const [tab, setTab] = React.useState<CaptureTabId>("bundle");
  const [busy, setBusy] = React.useState(false);
  const busyRef = React.useRef(false);
  const seqRef = React.useRef(0);
  const abortRef = React.useRef<AbortController | null>(null);

  const [error, setError] = React.useState<string | null>(null);
  const [preview, setPreview] = React.useState<CapturePreviewResponse | null>(null);
  const [previewRequest, setPreviewRequest] = React.useState<CapturePreviewRequest | null>(null);
  const [previewSig, setPreviewSig] = React.useState<string | null>(null);

  // Target save options
  const [targetFilename, setTargetFilename] = React.useState("import_android.json");
  const [allowOverwrite, setAllowOverwrite] = React.useState(false);
  const [confirmDiscardDirty, setConfirmDiscardDirty] = React.useState(false);

  // Tab 1: Bundle upload (.s2p-capture.zip / .json)
  const [selectedFileName, setSelectedFileName] = React.useState<string | null>(null);
  const [selectedFileSize, setSelectedFileSize] = React.useState<number | null>(null);
  const [selectedFileMtime, setSelectedFileMtime] = React.useState<number | null>(null);
  const [fileUploadReq, setFileUploadReq] = React.useState<CapturePreviewRequest | null>(null);

  // Tab 2: Manual multi-room builder (Parkside non-BLE primary flow)
  const [projectId, setProjectId] = React.useState("MOB-001");
  const [apartmentName, setApartmentName] = React.useState("Inwentaryzacja z dalmierza");
  const [deviceModel, setDeviceModel] = React.useState("Redmi Note 15");
  const [rangefinderModel, setRangefinderModel] = React.useState("Parkside");
  const [rooms, setRooms] = React.useState<ManualRoomDraft[]>(DEFAULT_ROOMS);
  const [links, setLinks] = React.useState<ManualLinkDraft[]>(DEFAULT_LINKS);

  // Optional BLE decoder helper (explicitly marked non-Parkside)
  const [bleOpen, setBleOpen] = React.useState(false);
  const [bleProfile, setBleProfile] = React.useState<BleProfileName>("generic_ascii");
  const [bleText, setBleText] = React.useState("");
  const [bleHex, setBleHex] = React.useState("");
  const [bleResult, setBleResult] = React.useState<BleRangefinderReading | null>(null);
  const [bleError, setBleError] = React.useState<string | null>(null);
  const [bleBusy, setBleBusy] = React.useState(false);
  const bleSeqRef = React.useRef(0);

  const currentSig = React.useMemo(
    () =>
      tab === "bundle"
        ? JSON.stringify({
            tab,
            file: selectedFileName,
            size: selectedFileSize,
            mtime: selectedFileMtime,
          })
        : JSON.stringify({
            tab,
            projectId,
            apartmentName,
            deviceModel,
            rangefinderModel,
            rooms,
            links,
          }),
    [
      tab,
      selectedFileName,
      selectedFileSize,
      selectedFileMtime,
      projectId,
      apartmentName,
      deviceModel,
      rangefinderModel,
      rooms,
      links,
    ],
  );
  const activePreview = preview && previewSig === currentSig ? preview : null;

  const setBusySync = (val: boolean) => {
    busyRef.current = val;
    setBusy(val);
  };

  const resetOnClose = React.useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    seqRef.current += 1;
    bleSeqRef.current += 1;
    setBleBusy(false);
    setBusySync(false);
    setError(null);
    setConfirmDiscardDirty(false);
  }, []);

  React.useEffect(() => {
    if (!open) {
      resetOnClose();
    }
  }, [open, resetOnClose]);

  React.useEffect(() => () => abortRef.current?.abort(), []);

  const runPreview = React.useCallback(
    async (req: CapturePreviewRequest, sig: string) => {
      if (busyRef.current) return;
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      const mySeq = ++seqRef.current;
      setBusySync(true);
      setError(null);
      try {
        const res = await scan2planApi.previewCapture(req, ctrl.signal);
        if (mySeq !== seqRef.current) return;
        setPreview(res);
        setPreviewRequest(req);
        setPreviewSig(sig);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (mySeq !== seqRef.current) return;
        setPreview(null);
        setPreviewRequest(null);
        setPreviewSig(null);
        setError(formatError(err, "Nie udało się przygotować podglądu paczki."));
      } finally {
        if (mySeq === seqRef.current) {
          setBusySync(false);
        }
      }
    },
    [],
  );

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || busyRef.current) return;
    setError(null);
    setPreview(null);
    setPreviewRequest(null);
    setPreviewSig(null);

    const lower = file.name.toLowerCase();
    const isJson = lower.endsWith(".json");
    const isZip = lower.endsWith(".zip");
    if (!isJson && !isZip) {
      setError("Wybierz plik .s2p-capture.zip lub .json.");
      return;
    }
    const maxBytes = isZip ? MAX_ZIP_UPLOAD_BYTES : MAX_JSON_UPLOAD_BYTES;
    if (file.size <= 0 || file.size > maxBytes) {
      setError(`Nieprawidłowy rozmiar pliku (limit: ${isZip ? "50 MB" : "5 MB"}).`);
      return;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    const mySeq = ++seqRef.current;
    setBusySync(true);

    const sig = JSON.stringify({
      tab: "bundle",
      file: file.name,
      size: file.size,
      mtime: file.lastModified,
    });
    setSelectedFileName(file.name);
    setSelectedFileSize(file.size);
    setSelectedFileMtime(file.lastModified);
    const stem = file.name.replace(/\.s2p-capture\.zip$/i, "").replace(/\.(zip|json)$/i, "");
    setTargetFilename(sanitizeCaptureFilename(stem || "import_android"));

    try {
      let req: CapturePreviewRequest;
      if (isJson) {
        const text = await readFileAsText(file);
        if (mySeq !== seqRef.current) return;
        let parsed: unknown;
        try {
          parsed = JSON.parse(text);
        } catch {
          setError("Wybrany plik JSON jest uszkodzony lub ma niepoprawną składnię.");
          return;
        }
        req = { format: "json", bundle: parsed as MobileCaptureBundle };
      } else {
        const b64 = await fileToBase64(file);
        if (mySeq !== seqRef.current) return;
        req = { format: "zip_base64", content_base64: b64 };
      }
      setFileUploadReq(req);
      const res = await scan2planApi.previewCapture(req, ctrl.signal);
      if (mySeq !== seqRef.current) return;
      setPreview(res);
      setPreviewRequest(req);
      setPreviewSig(sig);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (mySeq !== seqRef.current) return;
      setPreview(null);
      setPreviewRequest(null);
      setPreviewSig(null);
      setError(formatError(err, "Nie udało się odczytać wybranego pliku."));
    } finally {
      if (mySeq === seqRef.current) {
        setBusySync(false);
      }
    }
  };

  const buildManualBundle = (): { bundle?: MobileCaptureBundle; error?: string } => {
    const pid = projectId.trim();
    if (!pid) return { error: "Podaj identyfikator projektu." };
    if (rooms.length === 0) return { error: "Dodaj co najmniej jedno pomieszczenie." };

    const builtRooms: CapturedRoomInput[] = [];
    const ids = new Set<string>();
    for (const r of rooms) {
      const rid = r.room_id.trim();
      if (!SAFE_ID_RE.test(rid)) {
        return { error: `Nieprawidłowe room_id „${rid}” (użyj [A-Za-z0-9_-]).` };
      }
      if (ids.has(rid)) {
        return { error: `Zduplikowane room_id: „${rid}”.` };
      }
      ids.add(rid);
      const name = r.room_name.trim();
      if (!name) return { error: `Podaj nazwę pokoju „${rid}”.` };

      const height = r.heightRaw.trim() ? parseDecimalInput(r.heightRaw) : null;
      if (r.heightRaw.trim() && (height === null || height <= 0)) {
        return { error: `Nieprawidłowa wysokość w pokoju „${rid}”.` };
      }

      if (r.mode === "rectangle") {
        const width = parseDecimalInput(r.widthRaw);
        const length = parseDecimalInput(r.lengthRaw);
        if (width === null || width <= 0 || length === null || length <= 0) {
          return { error: `Nieprawidłowa szerokość lub długość w pokoju „${rid}”.` };
        }
        builtRooms.push({
          room_id: rid,
          room_name: name,
          mode: "rectangle",
          width_m: width,
          length_m: length,
          height_m: height,
          source: "laser_measurement",
        });
      } else {
        const sides = parseListNumbers(r.sidesRaw);
        if (sides === null || sides.length < 3) {
          return { error: `Pokój „${rid}” (triangulacja): podaj min. 3 dodatnie boki oddzielone spacją lub średnikiem.` };
        }
        const diags = parseDiagonals(r.diagonalsRaw);
        if (diags === null) {
          return { error: `Pokój „${rid}”: niepoprawny format przekątnych (np. 0-2:5,52; 1-3:5,50).` };
        }
        builtRooms.push({
          room_id: rid,
          room_name: name,
          mode: "triangulation",
          side_lengths_m: sides,
          diagonals: diags,
          height_m: height,
          source: "laser_measurement",
        });
      }
    }

    const builtLinks: RoomStitchLink[] = [];
    const linkIds = new Set<string>();
    for (const lk of links) {
      const lid = lk.link_id.trim();
      if (!SAFE_ID_RE.test(lid)) return { error: `Nieprawidłowe link_id „${lid}”.` };
      if (linkIds.has(lid)) return { error: `Zduplikowane link_id: „${lid}”.` };
      linkIds.add(lid);
      if (!ids.has(lk.from_room_id) || !ids.has(lk.to_room_id)) {
        return { error: `Połączenie „${lid}” wskazuje nieznany pokój.` };
      }
      if (lk.from_room_id === lk.to_room_id) {
        return { error: `Połączenie „${lid}” musi łączyć dwa różne pokoje.` };
      }
      const fRaw = lk.from_segment_index.trim();
      const tRaw = lk.to_segment_index.trim();
      if (!/^\d+$/.test(fRaw) || !/^\d+$/.test(tRaw)) {
        return { error: `Indeksy odcinków w połączeniu „${lid}” muszą być liczbami całkowitymi >= 0.` };
      }
      const fIdx = Number(fRaw);
      const tIdx = Number(tRaw);
      const offset = lk.offsetRaw.trim() ? parseDecimalInput(lk.offsetRaw) : 0;
      if (offset === null) return { error: `Nieprawidłowe przesunięcie w połączeniu „${lid}”.` };
      const thick = lk.thicknessRaw.trim() ? parseDecimalInput(lk.thicknessRaw) : null;
      if (lk.thicknessRaw.trim() && (thick === null || thick <= 0)) {
        return { error: `Nieprawidłowa grubość ściany w połączeniu „${lid}”.` };
      }
      builtLinks.push({
        link_id: lid,
        from_room_id: lk.from_room_id,
        from_segment_index: fIdx,
        to_room_id: lk.to_room_id,
        to_segment_index: tIdx,
        offset_along_m: offset,
        wall_thickness_m: thick,
        alignment: "collinear_opposite",
      });
    }

    return {
      bundle: {
        schema_version: "1.0",
        project_id: pid,
        apartment_name: apartmentName.trim() || "Inwentaryzacja z dalmierza",
        device: {
          platform: "desktop_manual",
          device_model: deviceModel.trim() || null,
          has_lidar: false,
          rangefinder_model: rangefinderModel.trim() || null,
          rangefinder_has_bluetooth: false,
        },
        rooms: builtRooms,
        stitch_links: builtLinks,
      },
    };
  };

  const handleManualPreview = async () => {
    const built = buildManualBundle();
    if (!built.bundle) {
      setError(built.error ?? "Niepoprawne dane pomieszczeń.");
      return;
    }
    const req: CapturePreviewRequest = { format: "json", bundle: built.bundle };
    await runPreview(req, currentSig);
  };

  const handleBleTest = async () => {
    const myBleSeq = ++bleSeqRef.current;
    setBleError(null);
    setBleResult(null);
    if (!bleHex.trim() && !bleText.trim()) {
      setBleError("Podaj tekst ASCII lub ciąg szesnastkowy (HEX).");
      return;
    }
    setBleBusy(true);
    try {
      const res = await scan2planApi.parseBleFrame({
        profile: bleProfile,
        frame_hex: bleHex.trim() || null,
        text_ascii: bleHex.trim() ? null : bleText.trim(),
      });
      if (myBleSeq !== bleSeqRef.current) return;
      setBleResult(res);
    } catch (err) {
      if (myBleSeq !== bleSeqRef.current) return;
      setBleError(formatError(err, "Nie udało się zdekodować ramki BLE."));
    } finally {
      if (myBleSeq === bleSeqRef.current) {
        setBleBusy(false);
      }
    }
  };

  const handleImport = async () => {
    if (busyRef.current || !activePreview || !previewRequest || !activePreview.validation.is_valid) {
      return;
    }
    if (hasUnsavedSession && !confirmDiscardDirty) return;

    const mySeq = ++seqRef.current;
    setBusySync(true);
    setError(null);
    try {
      const safeName = sanitizeCaptureFilename(targetFilename);
      const res = await scan2planApi.importCapture({
        ...previewRequest,
        target_relative_path: safeName,
        allow_overwrite: allowOverwrite,
      });
      if (mySeq !== seqRef.current) return;
      onImported(res.session, res.relative_path);
      onOpenChange(false);
    } catch (err) {
      if (mySeq !== seqRef.current) return;
      setError(formatError(err, "Import paczki do workspace nie powiódł się."));
    } finally {
      if (mySeq === seqRef.current) {
        setBusySync(false);
      }
    }
  };

  const tabItems: TabItem<CaptureTabId>[] = [
    { id: "bundle", label: "Paczka z Androida (.zip / .json)" },
    { id: "manual", label: "Ręczne łączenie pokoi (Parkside)" },
  ];

  const canImport =
    !busy &&
    activePreview !== null &&
    activePreview.validation.is_valid &&
    (!hasUnsavedSession || confirmDiscardDirty);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!busyRef.current) onOpenChange(next);
      }}
      disableDismiss={busy}
      title="Import z Androida i łączenie pokoi (v1.2)"
      description="Obsługa telefonów bez LiDAR (np. Redmi Note 15) i dalmierzy ręcznych bez Bluetooth (Parkside)."
      className="max-w-5xl"
      bodyClassName="flex max-h-[82vh] flex-col gap-3 overflow-hidden p-0"
    >
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-4 py-2">
        <Tabs
          items={tabItems}
          value={tab}
          disabled={busy}
          onValueChange={(id) => {
            if (busyRef.current) return;
            setTab(id);
            setError(null);
          }}
        />
        <Badge variant="warning">{DRAFT_TAKEOFF_NOTICE_PL}</Badge>
      </div>

      <div className="grid min-h-0 flex-1 grid-cols-1 overflow-hidden lg:grid-cols-[1fr_360px]">
        {/* Left pane */}
        <div className="min-h-0 space-y-3 overflow-y-auto border-r border-slate-200 p-4 text-xs">
          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded border border-red-300 bg-red-50 px-3 py-2 text-red-900"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {tab === "bundle" && (
            <div className="space-y-3">
              <div className="rounded border border-slate-200 bg-slate-50 p-3 text-[11px] text-slate-700 space-y-1">
                <div className="flex items-center gap-1.5 font-semibold text-slate-900">
                  <Smartphone className="h-3.5 w-3.5 text-blue-600" />
                  Tryb offline (USB / Dysk Google)
                </div>
                <p>{CAPTURE_TRANSFER_NOTE_PL}</p>
                <p className="text-amber-800">{CAPTURE_PARKSIDE_NOTE_PL}</p>
              </div>

              <div className="rounded border border-dashed border-slate-300 bg-white p-4">
                <label className="flex flex-col items-start gap-2">
                  <span className="flex items-center gap-1.5 font-medium text-slate-800">
                    <FileArchive className="h-4 w-4 text-slate-600" />
                    Wybierz plik .s2p-capture.zip (maks. 50 MB) lub .json (maks. 5 MB)
                  </span>
                  <input
                    type="file"
                    accept=".zip,.json"
                    disabled={busy}
                    onChange={(e) => void handleFileChange(e)}
                    aria-label="Wybierz paczkę capture ZIP lub JSON"
                    className="block w-full text-xs text-slate-700 file:mr-3 file:rounded file:border file:border-slate-300 file:bg-slate-100 file:px-3 file:py-1.5 file:text-xs file:font-medium hover:file:bg-slate-200"
                  />
                </label>
                {selectedFileName && (
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600">
                    <span>
                      Plik: <strong className="font-mono text-slate-900">{selectedFileName}</strong>
                      {selectedFileSize !== null && ` (${formatPlNumber(selectedFileSize / 1024, 1)} KB)`}
                    </span>
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy || !fileUploadReq}
                      onClick={() => {
                        if (fileUploadReq) void runPreview(fileUploadReq, currentSig);
                      }}
                    >
                      Odśwież podgląd
                    </Button>
                  </div>
                )}
              </div>

              <div className="flex items-start gap-2 rounded border border-emerald-200 bg-emerald-50 p-2.5 text-[11px] text-emerald-900">
                <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  Przy imporcie paczki ZIP program weryfikuje manifest SHA-256, blokuje Zip Slip / Zip Bomb oraz usuwa metadane EXIF i GPS ze zdjęć.
                </span>
              </div>
            </div>
          )}

          {tab === "manual" && (
            <div className="space-y-3">
              <div className="rounded border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-950">
                {CAPTURE_PARKSIDE_NOTE_PL}
              </div>

              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <label className="space-y-1">
                  <span className="font-medium text-slate-700">ID projektu</span>
                  <Input
                    aria-label="ID projektu capture"
                    value={projectId}
                    onChange={(e) => setProjectId(e.target.value)}
                    className="h-7 font-mono text-xs"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-medium text-slate-700">Nazwa lokalu</span>
                  <Input
                    aria-label="Nazwa lokalu capture"
                    value={apartmentName}
                    onChange={(e) => setApartmentName(e.target.value)}
                    className="h-7 text-xs"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-medium text-slate-700">Telefon</span>
                  <Input
                    aria-label="Model telefonu"
                    value={deviceModel}
                    onChange={(e) => setDeviceModel(e.target.value)}
                    className="h-7 text-xs"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-medium text-slate-700">Dalmierz</span>
                  <Input
                    aria-label="Model dalmierza"
                    value={rangefinderModel}
                    onChange={(e) => setRangefinderModel(e.target.value)}
                    className="h-7 text-xs"
                  />
                </label>
              </div>

              {/* Rooms list */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1.5 font-semibold text-slate-900">
                    <Ruler className="h-3.5 w-3.5 text-blue-600" />
                    Pomieszczenia ({rooms.length})
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => {
                      const nextIdx = rooms.length + 1;
                      setRooms((prev) => [
                        ...prev,
                        {
                          room_id: `pokoj_${nextIdx}`,
                          room_name: `Pokój ${nextIdx}`,
                          mode: "rectangle",
                          widthRaw: "3,00",
                          lengthRaw: "3,00",
                          heightRaw: "",
                          sidesRaw: "",
                          diagonalsRaw: "",
                        },
                      ]);
                    }}
                  >
                    <Plus className="h-3 w-3" />
                    Dodaj pokój
                  </Button>
                </div>

                {rooms.map((room, idx) => (
                  <div key={idx} className="space-y-2 rounded border border-slate-200 bg-slate-50/70 p-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Input
                        aria-label={`ID pokoju ${idx + 1}`}
                        value={room.room_id}
                        onChange={(e) =>
                          setRooms((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, room_id: e.target.value } : r)),
                          )
                        }
                        className="h-7 w-28 font-mono text-xs"
                        placeholder="room_id"
                      />
                      <Input
                        aria-label={`Nazwa pokoju ${idx + 1}`}
                        value={room.room_name}
                        onChange={(e) =>
                          setRooms((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, room_name: e.target.value } : r)),
                          )
                        }
                        className="h-7 w-36 text-xs"
                        placeholder="Nazwa"
                      />
                      <Select
                        aria-label={`Tryb pokoju ${idx + 1}`}
                        value={room.mode}
                        onChange={(e) =>
                          setRooms((prev) =>
                            prev.map((r, i) =>
                              i === idx
                                ? { ...r, mode: e.target.value as "rectangle" | "triangulation" }
                                : r,
                            ),
                          )
                        }
                        className="h-7 text-xs"
                      >
                        <option value="rectangle">{CAPTURE_ROOM_MODE_LABELS.rectangle}</option>
                        <option value="triangulation">{CAPTURE_ROOM_MODE_LABELS.triangulation}</option>
                      </Select>
                      <Input
                        aria-label={`Wysokość pokoju ${idx + 1}`}
                        value={room.heightRaw}
                        onChange={(e) =>
                          setRooms((prev) =>
                            prev.map((r, i) => (i === idx ? { ...r, heightRaw: e.target.value } : r)),
                          )
                        }
                        className="h-7 w-24 text-xs"
                        placeholder="h [m] opcj."
                      />
                      <button
                        type="button"
                        aria-label={`Usuń pokój ${idx + 1}`}
                        disabled={rooms.length <= 1 || busy}
                        onClick={() => setRooms((prev) => prev.filter((_, i) => i !== idx))}
                        className="ml-auto rounded p-1 text-slate-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-40 cursor-pointer"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>

                    {room.mode === "rectangle" ? (
                      <div className="grid grid-cols-2 gap-2 max-w-xs">
                        <label className="space-y-0.5">
                          <span className="text-[11px] text-slate-600">Szerokość [m]</span>
                          <Input
                            aria-label={`Szerokość pokoju ${idx + 1}`}
                            value={room.widthRaw}
                            onChange={(e) =>
                              setRooms((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, widthRaw: e.target.value } : r)),
                              )
                            }
                            className="h-7 text-xs"
                          />
                        </label>
                        <label className="space-y-0.5">
                          <span className="text-[11px] text-slate-600">Długość [m]</span>
                          <Input
                            aria-label={`Długość pokoju ${idx + 1}`}
                            value={room.lengthRaw}
                            onChange={(e) =>
                              setRooms((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, lengthRaw: e.target.value } : r)),
                              )
                            }
                            className="h-7 text-xs"
                          />
                        </label>
                      </div>
                    ) : (
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        <label className="space-y-0.5">
                          <span className="text-[11px] text-slate-600">
                            Boki [m] (oddzielone spacją lub ;)
                          </span>
                          <Input
                            aria-label={`Boki pokoju ${idx + 1}`}
                            value={room.sidesRaw}
                            placeholder="np. 4,5; 3,2; 4,5; 3,2"
                            onChange={(e) =>
                              setRooms((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, sidesRaw: e.target.value } : r)),
                              )
                            }
                            className="h-7 text-xs"
                          />
                        </label>
                        <label className="space-y-0.5">
                          <span className="text-[11px] text-slate-600">
                            Przekątne (i-j:długość; ...)
                          </span>
                          <Input
                            aria-label={`Przekątne pokoju ${idx + 1}`}
                            value={room.diagonalsRaw}
                            placeholder="np. 0-2:5,52; 1-3:5,52"
                            onChange={(e) =>
                              setRooms((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, diagonalsRaw: e.target.value } : r)),
                              )
                            }
                            className="h-7 text-xs"
                          />
                        </label>
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {/* Stitch links */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1.5 font-semibold text-slate-900">
                    <Link2 className="h-3.5 w-3.5 text-blue-600" />
                    Połączenia SE(2) między pokojami ({links.length})
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busy || rooms.length < 2}
                    onClick={() => {
                      const nextIdx = links.length + 1;
                      setLinks((prev) => [
                        ...prev,
                        {
                          link_id: `l${nextIdx}`,
                          from_room_id: rooms[0]?.room_id ?? "",
                          from_segment_index: "1",
                          to_room_id: rooms[1]?.room_id ?? rooms[0]?.room_id ?? "",
                          to_segment_index: "3",
                          offsetRaw: "0",
                          thicknessRaw: "",
                        },
                      ]);
                    }}
                  >
                    <Plus className="h-3 w-3" />
                    Dodaj połączenie
                  </Button>
                </div>
                <p className="text-[11px] text-slate-600">
                  Pusta grubość ściany zestawia pokoje na styk (0,0 m) tylko do podglądu — walidator wymaga podania zmierzonej grubości ściany przed importem (nie zgadujemy grubości).
                </p>

                {links.map((lk, idx) => (
                  <div
                    key={idx}
                    className="grid grid-cols-2 items-end gap-1.5 rounded border border-slate-200 bg-white p-2 sm:grid-cols-7"
                  >
                    <Input
                      aria-label={`ID połączenia ${idx + 1}`}
                      value={lk.link_id}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, link_id: e.target.value } : x)),
                        )
                      }
                      className="h-7 font-mono text-[11px]"
                      placeholder="id"
                    />
                    <Select
                      aria-label={`Pokój źródłowy ${idx + 1}`}
                      value={lk.from_room_id}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, from_room_id: e.target.value } : x)),
                        )
                      }
                      className="h-7 text-[11px]"
                    >
                      {rooms.map((r, rIdx) => (
                        <option key={`${rIdx}_${r.room_id}`} value={r.room_id}>
                          {r.room_id}
                        </option>
                      ))}
                    </Select>
                    <Input
                      aria-label={`Odcinek źródłowy ${idx + 1}`}
                      value={lk.from_segment_index}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, from_segment_index: e.target.value } : x)),
                        )
                      }
                      className="h-7 text-[11px]"
                      placeholder="odc."
                    />
                    <Select
                      aria-label={`Pokój docelowy ${idx + 1}`}
                      value={lk.to_room_id}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, to_room_id: e.target.value } : x)),
                        )
                      }
                      className="h-7 text-[11px]"
                    >
                      {rooms.map((r, rIdx) => (
                        <option key={`${rIdx}_${r.room_id}`} value={r.room_id}>
                          {r.room_id}
                        </option>
                      ))}
                    </Select>
                    <Input
                      aria-label={`Odcinek docelowy ${idx + 1}`}
                      value={lk.to_segment_index}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, to_segment_index: e.target.value } : x)),
                        )
                      }
                      className="h-7 text-[11px]"
                      placeholder="odc."
                    />
                    <Input
                      aria-label={`Grubość ściany ${idx + 1}`}
                      value={lk.thicknessRaw}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, i) => (i === idx ? { ...x, thicknessRaw: e.target.value } : x)),
                        )
                      }
                      className="h-7 text-[11px]"
                      placeholder="gr. [m] *"
                    />
                    <div className="flex items-center gap-1">
                      <Input
                        aria-label={`Przesunięcie ${idx + 1}`}
                        value={lk.offsetRaw}
                        onChange={(e) =>
                          setLinks((prev) =>
                            prev.map((x, i) => (i === idx ? { ...x, offsetRaw: e.target.value } : x)),
                          )
                        }
                        className="h-7 text-[11px]"
                        placeholder="offs."
                      />
                      <button
                        type="button"
                        aria-label={`Usuń połączenie ${idx + 1}`}
                        disabled={busy}
                        onClick={() => setLinks((prev) => prev.filter((_, i) => i !== idx))}
                        className="rounded p-1 text-slate-500 hover:bg-red-50 hover:text-red-700 cursor-pointer"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              <Button variant="default" disabled={busy} onClick={() => void handleManualPreview()}>
                Przelicz podgląd łączenia
              </Button>

              {/* Optional BLE frame decoder helper */}
              <div className="border-t border-slate-200 pt-2">
                <button
                  type="button"
                  aria-expanded={bleOpen}
                  onClick={() => setBleOpen((v) => !v)}
                  className="text-[11px] font-medium text-slate-600 hover:text-slate-900 cursor-pointer"
                >
                  {bleOpen ? "▾" : "▸"} Opcjonalny dekoder ramek BLE (nie dotyczy Parkside bez Bluetooth)
                </button>
                {bleOpen && (
                  <div className="mt-2 space-y-2 rounded border border-slate-200 bg-slate-50 p-2.5 text-[11px]">
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                      <Select
                        aria-label="Profil dekodera BLE"
                        value={bleProfile}
                        onChange={(e) => setBleProfile(e.target.value as BleProfileName)}
                        className="h-7 text-[11px]"
                      >
                        {(Object.keys(BLE_PROFILE_LABELS) as BleProfileName[]).map((k) => (
                          <option key={k} value={k}>
                            {BLE_PROFILE_LABELS[k]}
                          </option>
                        ))}
                      </Select>
                      <Input
                        aria-label="Tekst ASCII z dalmierza BLE"
                        value={bleText}
                        onChange={(e) => setBleText(e.target.value)}
                        placeholder="np. 3,45 m"
                        className="h-7 text-[11px]"
                      />
                      <Input
                        aria-label="Ramka HEX BLE"
                        value={bleHex}
                        onChange={(e) => setBleHex(e.target.value)}
                        placeholder="HEX (opcj.)"
                        className="h-7 font-mono text-[11px]"
                      />
                    </div>
                    <Button size="sm" variant="secondary" disabled={bleBusy} onClick={() => void handleBleTest()}>
                      {bleBusy ? "Dekodowanie..." : "Zdekoduj ramkę"}
                    </Button>
                    {bleError && <p className="text-red-700">{bleError}</p>}
                    {bleResult && (
                      <p className="text-emerald-800">
                        Wynik: <strong>{formatPlNumber(bleResult.distance_m, 3)} m</strong> (jednostka:{" "}
                        {bleResult.unit_detected}, raw: <code>{bleResult.raw_hex}</code>)
                      </p>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>

        {/* Right preview & import sidebar */}
        <aside className="flex min-h-0 flex-col justify-between overflow-y-auto bg-slate-50 p-4 text-xs">
          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600">
              Podgląd i diagnostyka
            </h3>

            {!activePreview ? (
              <div className="flex h-48 items-center justify-center rounded border border-dashed border-slate-300 bg-white p-3 text-center text-[11px] text-slate-500">
                Wybierz plik .s2p-capture.zip / .json lub kliknij „Przelicz podgląd łączenia”.
              </div>
            ) : (
              <>
                <SceneStitchPreview scene={activePreview.scene} />

                <div className="flex flex-wrap gap-1.5 text-[11px]">
                  <Badge variant="default">Pokoje: {activePreview.diagnostics.rooms.length}</Badge>
                  <Badge variant="neutral">Zdjęcia: {activePreview.photo_count}</Badge>
                  {activePreview.exif_stripped_count > 0 && (
                    <Badge variant="success">Usunięto EXIF/GPS: {activePreview.exif_stripped_count}</Badge>
                  )}
                  {activePreview.recording_count > 0 && (
                    <Badge variant="neutral">Nagrania: {activePreview.recording_count}</Badge>
                  )}
                  {activePreview.diagnostics.control_measurement_count > 0 && (
                    <Badge variant="info">
                      Kontrolne: {activePreview.diagnostics.control_measurement_count}
                    </Badge>
                  )}
                </div>

                {/* Per-room provenance summary */}
                <div className="space-y-1">
                  {activePreview.diagnostics.rooms.map((rm) => (
                    <div
                      key={rm.room_id}
                      className="space-y-0.5 rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-medium text-slate-800">{rm.room_name}</span>
                        <Badge variant={rm.status === "unverified" ? "warning" : "info"}>
                          {STATUS_LABELS[rm.status]}
                        </Badge>
                      </div>
                      <div className="flex flex-wrap gap-1.5 text-[10px] text-slate-500">
                        <span>{SOURCE_LABELS[rm.source]}</span>
                        {rm.disconnected && <span className="text-amber-700">· niepołączony</span>}
                        {rm.convexity_unverified && (
                          <span className="text-amber-700">· wypukłość niezweryfikowana</span>
                        )}
                        {rm.max_diagonal_discrepancy_m !== null && (
                          <span>
                            · odchyłka przek.: {formatPlNumber(rm.max_diagonal_discrepancy_m * 1000, 1)} mm
                          </span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>

                {/* Loop closure diagnostics */}
                {activePreview.diagnostics.loop_closures.length > 0 && (
                  <div className="space-y-1">
                    <div className="text-[11px] font-semibold text-slate-700">Domknięcie pętli</div>
                    {activePreview.diagnostics.loop_closures.map((lc) => (
                      <div
                        key={lc.link_id}
                        className="rounded border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-950"
                      >
                        {lc.link_id}: <strong>{formatPlNumber(lc.position_error_mm, 1)} mm</strong> /{" "}
                        {formatPlNumber(lc.angle_error_deg, 2)}°
                      </div>
                    ))}
                  </div>
                )}

                {/* Stitch warnings */}
                {activePreview.diagnostics.warnings_pl.length > 0 && (
                  <div className="max-h-28 space-y-1 overflow-y-auto">
                    {activePreview.diagnostics.warnings_pl.map((w, i) => (
                      <div
                        key={i}
                        className="rounded border border-amber-300 bg-amber-50 px-2 py-1 text-[11px] text-amber-950"
                      >
                        {w}
                      </div>
                    ))}
                  </div>
                )}

                {/* Validation */}
                <div className="space-y-1">
                  <div className="flex items-center justify-between text-[11px] font-semibold text-slate-700">
                    <span>Walidacja ({activePreview.validation.issues.length})</span>
                    {activePreview.validation.is_valid ? (
                      <span className="inline-flex items-center gap-1 text-emerald-700">
                        <CheckCircle2 className="h-3 w-3" />
                        Gotowe do importu
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-red-700">
                        <AlertTriangle className="h-3 w-3" />
                        Zablokowane
                      </span>
                    )}
                  </div>
                  {activePreview.validation.issues.length > 0 && (
                    <div className="max-h-32 space-y-1 overflow-y-auto">
                      {activePreview.validation.issues.map((issue, idx) => (
                        <div
                          key={`${issue.code}_${idx}`}
                          className="rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
                        >
                          <Badge variant={severityBadgeVariant(issue.severity)}>
                            {SEVERITY_LABELS[issue.severity]}
                          </Badge>
                          <p className="mt-0.5 text-slate-700">{issue.message}</p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </>
            )}
          </div>

          <div className="mt-3 space-y-2 border-t border-slate-200 pt-3">
            <label className="block space-y-1 text-[11px]">
              <span className="font-medium text-slate-700">Docelowy plik w workspace</span>
              <Input
                aria-label="Docelowy plik JSON"
                disabled={busy}
                value={targetFilename}
                onChange={(e) => setTargetFilename(e.target.value)}
                className="h-7 font-mono text-[11px]"
              />
            </label>
            <label className="flex items-center gap-1.5 text-[11px] text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                disabled={busy}
                checked={allowOverwrite}
                onChange={(e) => setAllowOverwrite(e.target.checked)}
              />
              Nadpisz istniejący plik „{sanitizeCaptureFilename(targetFilename)}”
            </label>
            {hasUnsavedSession && (
              <label className="flex items-start gap-1.5 rounded border border-amber-300 bg-amber-50 p-2 text-[11px] text-amber-950 cursor-pointer">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  disabled={busy}
                  checked={confirmDiscardDirty}
                  onChange={(e) => setConfirmDiscardDirty(e.target.checked)}
                />
                <span>
                  Bieżący projekt ma niezapisane zmiany. Odrzuć je i otwórz zaimportowany projekt.
                </span>
              </label>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
                Anuluj
              </Button>
              <Button variant="default" disabled={!canImport} onClick={() => void handleImport()}>
                {busy ? "Przetwarzanie..." : "Importuj i otwórz"}
              </Button>
            </div>
          </div>
        </aside>
      </div>
    </Dialog>
  );
}
