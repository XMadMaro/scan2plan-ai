import {
  AlertCircle,
  AlertTriangle,
  Calculator,
  CheckCircle2,
  Download,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import { ApiError, scan2planApi, triggerBlobDownload } from "@/lib/api";
import {
  CEILING_FINISH_LABELS,
  CHANGE_KIND_LABELS,
  DEFAULT_WASTE_RATES,
  DRAFT_TAKEOFF_NOTICE_PL,
  FLAT_CEILING_NOTE_PL,
  FLOOR_FINISH_LABELS,
  HEIGHT_NORM_NOTE_PL,
  OPENING_CHANGE_LABELS,
  OPENING_DEDUCTION_MODE_LABELS,
  STRUCTURAL_TAKEOFF_DISCLAIMER_PL,
  STRUCTURAL_TYPE_LABELS,
  TAKEOFF_UNIT_LABELS,
  TAKEOFF_WARNING_SEVERITY_LABELS,
  TYPICAL_WASTE_PRESET,
  WALL_FINISH_LABELS,
  changeKindBadgeVariant,
} from "@/lib/labels";
import {
  formatArea,
  formatMeters,
  formatPlNumber,
  formatVolume,
  parseDecimalInput,
  toInputValue,
} from "@/lib/numbers";
import type {
  CeilingFinishKind,
  DiffSourceRef,
  FloorFinishKind,
  OpeningDeductionMode,
  ProjectSummary,
  RoomFinishSpec,
  SceneDTO,
  SnapshotRecord,
  TakeoffExportFormat,
  TakeoffProfile,
  TakeoffReport,
  TakeoffWarningSeverity,
  WallFinishKind,
  WasteRates,
} from "@/types/api";

type TakeoffTabId = "config" | "results" | "demolition";

export interface TakeoffDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sessionId: string;
  sessionRelativePath: string;
  scene: SceneDTO;
  projects: ProjectSummary[];
  snapshots: SnapshotRecord[];
  onNotice?: (kind: "error" | "success", message: string) => void;
}

interface WasteInputs {
  tiles_pct: string;
  flooring_pct: string;
  baseboards_pct: string;
  paint_pct: string;
  plaster_pct: string;
  ceiling_pct: string;
}

interface RoomFinishInputs {
  room_id: string;
  floor_finish: FloorFinishKind;
  wall_finish: WallFinishKind;
  ceiling_finish: CeilingFinishKind;
  include_plaster: boolean;
  include_baseboard: boolean;
  tile_height_m: string;
  notes: string;
}

interface DialogNotice {
  kind: "error" | "success" | "warning";
  message: string;
}

const WASTE_FIELDS: Array<{ key: keyof WasteRates; label: string }> = [
  { key: "tiles_pct", label: "Płytki (podł. i śc.) [%]" },
  { key: "flooring_pct", label: "Okładziny podł. [%]" },
  { key: "baseboards_pct", label: "Listwy [%]" },
  { key: "paint_pct", label: "Malowanie [%]" },
  { key: "plaster_pct", label: "Tynki [%]" },
  { key: "ceiling_pct", label: "Sufity [%]" },
];

function wasteToInputs(w: WasteRates): WasteInputs {
  return {
    tiles_pct: toInputValue(w.tiles_pct, 2),
    flooring_pct: toInputValue(w.flooring_pct, 2),
    baseboards_pct: toInputValue(w.baseboards_pct, 2),
    paint_pct: toInputValue(w.paint_pct, 2),
    plaster_pct: toInputValue(w.plaster_pct, 2),
    ceiling_pct: toInputValue(w.ceiling_pct, 2),
  };
}

function formatWastePresetLabel(w: WasteRates): string {
  const formatted = [
    w.tiles_pct,
    w.flooring_pct,
    w.baseboards_pct,
    w.paint_pct,
    w.plaster_pct,
    w.ceiling_pct,
  ].map((v) => `+${toInputValue(v, 2)}%`);
  const unique = Array.from(new Set(formatted));
  return `Typowe zapasy (${unique.join("/")})`;
}

function formatWastePresetTitle(w: WasteRates): string {
  return [
    `Płytki +${toInputValue(w.tiles_pct, 2)}%`,
    `Okładziny podł. +${toInputValue(w.flooring_pct, 2)}%`,
    `Listwy +${toInputValue(w.baseboards_pct, 2)}%`,
    `Malowanie +${toInputValue(w.paint_pct, 2)}%`,
    `Tynki +${toInputValue(w.plaster_pct, 2)}%`,
    `Sufity +${toInputValue(w.ceiling_pct, 2)}%`,
  ].join(", ");
}

function defaultRoomInputs(
  roomId: string,
  profile: TakeoffProfile,
  existing?: RoomFinishSpec,
): RoomFinishInputs {
  if (existing) {
    return {
      room_id: roomId,
      floor_finish: existing.floor_finish,
      wall_finish: existing.wall_finish,
      ceiling_finish: existing.ceiling_finish,
      include_plaster: existing.include_plaster,
      include_baseboard: existing.include_baseboard,
      tile_height_m: existing.tile_height_m !== null ? toInputValue(existing.tile_height_m, 3) : "",
      notes: existing.notes ?? "",
    };
  }
  return {
    room_id: roomId,
    floor_finish: "none",
    wall_finish: "paint",
    ceiling_finish: "paint",
    include_plaster: profile.include_default_plaster,
    include_baseboard: profile.include_default_baseboard,
    tile_height_m: "",
    notes: "",
  };
}

function buildBaselineRef(value: string, sessionId: string): DiffSourceRef | null {
  if (!value) return null;
  if (value.startsWith("snap:")) {
    return {
      kind: "snapshot",
      session_id: sessionId,
      snapshot_id: value.slice(5),
    };
  }
  if (value.startsWith("file:")) {
    return {
      kind: "file",
      relative_path: value.slice(5),
    };
  }
  return null;
}

function formatQty(value: number | null | undefined, unit: "m2" | "m" | "m3" | "pcs"): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  if (unit === "pcs") {
    return formatPlNumber(value, 0);
  }
  return formatPlNumber(value, 2);
}

function warningBadgeVariant(
  severity: TakeoffWarningSeverity | null,
): "info" | "warning" | "danger" | "neutral" {
  if (severity === "CRITICAL") return "danger";
  if (severity === "WARNING") return "warning";
  if (severity === "INFO") return "info";
  return "neutral";
}

function changeLabel(elementKind: "wall" | "opening", changeKind: string): string {
  if (elementKind === "opening") {
    return OPENING_CHANGE_LABELS[changeKind as keyof typeof OPENING_CHANGE_LABELS] ?? changeKind;
  }
  return CHANGE_KIND_LABELS[changeKind as keyof typeof CHANGE_KIND_LABELS] ?? changeKind;
}

function formatApiErrorMessage(err: ApiError): string {
  const base = `${err.message} [${err.code}]`;
  if (err.code === "EXPORT_BLOCKED" && err.details && typeof err.details === "object") {
    const issues = (err.details as { issues?: Array<{ severity?: string; message?: string }> }).issues;
    if (Array.isArray(issues)) {
      const blocking = issues
        .filter((i) => i && i.severity === "ERROR" && typeof i.message === "string")
        .slice(0, 3)
        .map((i) => i.message as string);
      if (blocking.length > 0) {
        return `${base}: ${blocking.join(" | ")}`;
      }
    }
  }
  return base;
}

export function TakeoffDialog({
  open,
  onOpenChange,
  sessionId,
  sessionRelativePath,
  scene,
  projects,
  snapshots,
  onNotice,
}: TakeoffDialogProps) {
  const [tab, setTab] = React.useState<TakeoffTabId>("config");
  const [busy, setBusy] = React.useState(false);
  const [loadingInitial, setLoadingInitial] = React.useState(false);
  const [profileLoaded, setProfileLoaded] = React.useState(false);
  const [reloadNonce, setReloadNonce] = React.useState(0);
  const [reportStale, setReportStale] = React.useState(false);
  const [notice, setNotice] = React.useState<DialogNotice | null>(null);
  const [docsMissingHint, setDocsMissingHint] = React.useState(false);

  const [persisted, setPersisted] = React.useState(false);
  const [updatedAtUtc, setUpdatedAtUtc] = React.useState<string | null>(null);
  const [presetWaste, setPresetWaste] = React.useState<WasteRates>(TYPICAL_WASTE_PRESET);

  const [profileName, setProfileName] = React.useState("Domyślny (geometria netto, zapas 0%)");
  const [wasteInputs, setWasteInputs] = React.useState<WasteInputs>(() =>
    wasteToInputs(DEFAULT_WASTE_RATES),
  );
  const [deductionMode, setDeductionMode] = React.useState<OpeningDeductionMode>("exact_net");
  const [deductionThreshold, setDeductionThreshold] = React.useState("1");
  const [paintAboveTiles, setPaintAboveTiles] = React.useState(true);
  const [includeCeilingPaint, setIncludeCeilingPaint] = React.useState(true);
  const [includeDefaultPlaster, setIncludeDefaultPlaster] = React.useState(true);
  const [includeDefaultBaseboard, setIncludeDefaultBaseboard] = React.useState(true);
  const [profileNotes, setProfileNotes] = React.useState("");
  const [roomInputs, setRoomInputs] = React.useState<Record<string, RoomFinishInputs>>({});

  const [baselineKey, setBaselineKey] = React.useState("");
  const [report, setReport] = React.useState<TakeoffReport | null>(null);

  const busyRef = React.useRef(false);
  const loadSeqRef = React.useRef(0);
  const sceneRoomsRef = React.useRef(scene.rooms);
  sceneRoomsRef.current = scene.rooms;
  const lastValidThresholdRef = React.useRef(1.0);
  const unknownRoomFinishesRef = React.useRef<RoomFinishSpec[]>([]);

  const setBusySync = React.useCallback((next: boolean) => {
    busyRef.current = next;
    setBusy(next);
  }, []);

  const applyProfileToForm = React.useCallback((profile: TakeoffProfile) => {
    setProfileName(profile.profile_name);
    setWasteInputs(wasteToInputs(profile.waste_rates));
    setDeductionMode(profile.opening_deduction_mode);
    lastValidThresholdRef.current = profile.deduction_threshold_m2;
    setDeductionThreshold(toInputValue(profile.deduction_threshold_m2, 2));
    setPaintAboveTiles(profile.paint_above_tiles);
    setIncludeCeilingPaint(profile.include_ceiling_paint);
    setIncludeDefaultPlaster(profile.include_default_plaster);
    setIncludeDefaultBaseboard(profile.include_default_baseboard);
    setProfileNotes(profile.notes ?? "");

    const rooms = sceneRoomsRef.current;
    const validIds = new Set(rooms.map((r) => r.id));
    unknownRoomFinishesRef.current = profile.room_finishes.filter((s) => !validIds.has(s.room_id));
    const byId = new Map(profile.room_finishes.map((s) => [s.room_id, s]));
    const nextRooms: Record<string, RoomFinishInputs> = {};
    for (const room of rooms) {
      nextRooms[room.id] = defaultRoomInputs(room.id, profile, byId.get(room.id));
    }
    setRoomInputs(nextRooms);
  }, []);

  React.useEffect(() => {
    if (!open) {
      setBusySync(false);
      return;
    }
    const seq = ++loadSeqRef.current;
    setBusySync(false);
    setTab("config");
    setNotice(null);
    setDocsMissingHint(false);
    setPersisted(false);
    setUpdatedAtUtc(null);
    setPresetWaste(TYPICAL_WASTE_PRESET);
    setProfileName("Domyślny (geometria netto, zapas 0%)");
    setWasteInputs(wasteToInputs(DEFAULT_WASTE_RATES));
    setDeductionMode("exact_net");
    setDeductionThreshold("1");
    setPaintAboveTiles(true);
    setIncludeCeilingPaint(true);
    setIncludeDefaultPlaster(true);
    setIncludeDefaultBaseboard(true);
    setProfileNotes("");
    setRoomInputs({});
    lastValidThresholdRef.current = 1.0;
    unknownRoomFinishesRef.current = [];
    setBaselineKey("");
    setReport(null);
    setReportStale(false);
    setProfileLoaded(false);
    setLoadingInitial(true);

    void (async () => {
      try {
        const res = await scan2planApi.getTakeoffProfile(sessionId);
        if (seq !== loadSeqRef.current) return;
        setPersisted(res.persisted);
        setUpdatedAtUtc(res.updated_at_utc);
        setPresetWaste(res.preset_typical_waste);
        applyProfileToForm(res.profile);
        setProfileLoaded(true);

        const calc = await scan2planApi.calculateTakeoff(sessionId, { profile: res.profile });
        if (seq !== loadSeqRef.current) return;
        setReport(calc);
        setReportStale(false);
      } catch (err) {
        if (seq !== loadSeqRef.current) return;
        if (err instanceof ApiError) {
          setNotice({ kind: "error", message: formatApiErrorMessage(err) });
        } else {
          setNotice({
            kind: "error",
            message: "Nie udało się wczytać profilu przedmiaru.",
          });
        }
      } finally {
        if (seq === loadSeqRef.current) {
          setLoadingInitial(false);
        }
      }
    })();

    return () => {
      loadSeqRef.current += 1;
      busyRef.current = false;
    };
  }, [open, sessionId, reloadNonce, applyProfileToForm, setBusySync]);

  const buildProfileFromForm = React.useCallback((): TakeoffProfile | null => {
    const cleanName = profileName.trim();
    if (!cleanName) {
      setNotice({ kind: "error", message: "Nazwa profilu przedmiarowego nie może być pusta." });
      return null;
    }

    const parsedWaste: WasteRates = { ...DEFAULT_WASTE_RATES };
    for (const field of WASTE_FIELDS) {
      const val = parseDecimalInput(wasteInputs[field.key]);
      if (val === null || val < 0 || val > 100) {
        setNotice({
          kind: "error",
          message: `Pole „${field.label}” musi być liczbą z zakresu 0–100.`,
        });
        return null;
      }
      parsedWaste[field.key] = val;
    }

    let thresholdVal = lastValidThresholdRef.current;
    if (deductionMode === "knr_threshold") {
      const parsedThreshold = parseDecimalInput(deductionThreshold);
      if (parsedThreshold === null || parsedThreshold <= 0 || parsedThreshold > 50) {
        setNotice({
          kind: "error",
          message: "Próg KNR musi być liczbą dodatnią z zakresu (0; 50] m².",
        });
        return null;
      }
      thresholdVal = parsedThreshold;
      lastValidThresholdRef.current = parsedThreshold;
    }

    const finishes: RoomFinishSpec[] = [];
    for (const room of scene.rooms) {
      const row = roomInputs[room.id];
      if (!row) continue;
      let tileHeight: number | null = null;
      if (row.wall_finish === "tiles" && row.tile_height_m.trim() !== "") {
        const parsedTile = parseDecimalInput(row.tile_height_m);
        if (parsedTile === null || parsedTile <= 0 || parsedTile > 20) {
          setNotice({
            kind: "error",
            message: `Wysokość płytek w pomieszczeniu „${room.name}” musi być liczbą z zakresu (0; 20] m lub pusta.`,
          });
          return null;
        }
        tileHeight = parsedTile;
      }
      finishes.push({
        room_id: room.id,
        floor_finish: row.floor_finish,
        wall_finish: row.wall_finish,
        ceiling_finish: row.ceiling_finish,
        include_plaster: row.include_plaster,
        include_baseboard: row.include_baseboard,
        tile_height_m: tileHeight,
        notes: row.notes.trim() ? row.notes.trim() : null,
      });
    }
    if (unknownRoomFinishesRef.current.length > 0) {
      finishes.push(...unknownRoomFinishesRef.current);
    }

    return {
      schema_version: "1.0",
      profile_name: cleanName,
      waste_rates: parsedWaste,
      opening_deduction_mode: deductionMode,
      deduction_threshold_m2: thresholdVal,
      paint_above_tiles: paintAboveTiles,
      include_ceiling_paint: includeCeilingPaint,
      include_default_plaster: includeDefaultPlaster,
      include_default_baseboard: includeDefaultBaseboard,
      room_finishes: finishes,
      notes: profileNotes.trim() ? profileNotes.trim() : null,
    };
  }, [
    profileName,
    wasteInputs,
    deductionThreshold,
    deductionMode,
    paintAboveTiles,
    includeCeilingPaint,
    includeDefaultPlaster,
    includeDefaultBaseboard,
    profileNotes,
    roomInputs,
    scene.rooms,
  ]);

  const handleCalculate = async (opts?: { switchToResults?: boolean }) => {
    if (busyRef.current || !profileLoaded) return;
    const profile = buildProfileFromForm();
    if (!profile) return;
    const seq = loadSeqRef.current;
    setBusySync(true);
    setNotice(null);
    setDocsMissingHint(false);
    try {
      const baseline = buildBaselineRef(baselineKey, sessionId);
      const calc = await scan2planApi.calculateTakeoff(sessionId, { profile, baseline });
      if (seq !== loadSeqRef.current) return;
      setReport(calc);
      setReportStale(false);
      if (opts?.switchToResults) {
        setTab("results");
      }
      setNotice({
        kind: "success",
        message: baseline
          ? `Przeliczono przedmiar (w tym rozbiórki/nowe: ${calc.demolition_and_new.length} poz.).`
          : `Przeliczono przedmiar (${calc.room_count} pom., ${calc.materials.length} poz. materiałów).`,
      });
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      if (err instanceof ApiError) {
        setNotice({ kind: "error", message: formatApiErrorMessage(err) });
      } else {
        setNotice({ kind: "error", message: "Nie udało się obliczyć przedmiaru." });
      }
    } finally {
      if (seq === loadSeqRef.current) {
        setBusySync(false);
      }
    }
  };

  const handleSaveProfile = async () => {
    if (busyRef.current || !profileLoaded) return;
    const profile = buildProfileFromForm();
    if (!profile) return;
    const seq = loadSeqRef.current;
    setBusySync(true);
    setNotice(null);
    try {
      const saved = await scan2planApi.updateTakeoffProfile(sessionId, { profile });
      if (seq !== loadSeqRef.current) return;
      setPersisted(saved.persisted);
      setUpdatedAtUtc(saved.updated_at_utc);
      applyProfileToForm(saved.profile);
      setReportStale((prev) => prev || report !== null);
      setNotice({
        kind: "success",
        message: "Zapisano profil przedmiaru w katalogu takeoffs/ (bez zmiany pliku Apartment).",
      });
      onNotice?.("success", "Zapisano profil wykończeń przedmiaru.");
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      if (err instanceof ApiError) {
        setNotice({ kind: "error", message: formatApiErrorMessage(err) });
      } else {
        setNotice({ kind: "error", message: "Nie udało się zapisać profilu przedmiaru." });
      }
    } finally {
      if (seq === loadSeqRef.current) {
        setBusySync(false);
      }
    }
  };

  const handleExport = async (format: TakeoffExportFormat) => {
    if (busyRef.current || !profileLoaded) return;
    const profile = buildProfileFromForm();
    if (!profile) return;
    const seq = loadSeqRef.current;
    setBusySync(true);
    setNotice(null);
    if (format !== "xlsx") setDocsMissingHint(false);
    try {
      const baseline = buildBaselineRef(baselineKey, sessionId);
      const { blob, filename } = await scan2planApi.exportTakeoff(sessionId, {
        format,
        profile,
        baseline,
      });
      if (seq !== loadSeqRef.current) return;
      triggerBlobDownload(blob, filename);
      setNotice({ kind: "success", message: `Wyeksportowano i zweryfikowano plik „${filename}”.` });
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      if (err instanceof ApiError) {
        if (err.status === 501 || err.code === "DOCS_DEPENDENCY_MISSING") {
          setDocsMissingHint(true);
          setNotice({
            kind: "warning",
            message:
              "Eksport XLSX wymaga opcjonalnej grupy .[docs] (openpyxl). Eksport CSV i JSON działa bez niej.",
          });
        } else {
          setNotice({ kind: "error", message: formatApiErrorMessage(err) });
        }
      } else {
        setNotice({ kind: "error", message: "Nie udało się wyeksportować przedmiaru." });
      }
    } finally {
      if (seq === loadSeqRef.current) {
        setBusySync(false);
      }
    }
  };

  const totalWarnings =
    (report?.warnings.length ?? 0) + (report?.structural_warnings.length ?? 0);

  const tabItems: TabItem<TakeoffTabId>[] = [
    { id: "config", label: "Wykończenia i reguły" },
    {
      id: "results",
      label: "Powierzchnie i materiały",
      badge: totalWarnings > 0 ? totalWarnings : undefined,
      badgeVariant:
        report?.structural_warnings.some((w) => w.severity === "CRITICAL") ||
        report?.warnings.some((w) => w.severity === "CRITICAL")
          ? "danger"
          : "warning",
    },
    {
      id: "demolition",
      label: "Rozbiórki i nowe",
      badge: report?.has_diff ? report.demolition_and_new.length : undefined,
      badgeVariant: report?.structural_warnings.some((w) => w.severity === "CRITICAL")
        ? "danger"
        : "default",
    },
  ];

  const updateRoomField = <K extends keyof RoomFinishInputs>(
    roomId: string,
    key: K,
    value: RoomFinishInputs[K],
  ) => {
    setRoomInputs((prev) => {
      const current = prev[roomId];
      if (!current) return prev;
      return {
        ...prev,
        [roomId]: { ...current, [key]: value },
      };
    });
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Przedmiar ilościowy (Quantity Takeoff)"
      description={`${DRAFT_TAKEOFF_NOTICE_PL} · Czysty przedmiar ilościowy bez cen jednostkowych`}
      className="flex max-h-[90vh] max-w-6xl flex-col"
      bodyClassName="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-950">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="danger">{DRAFT_TAKEOFF_NOTICE_PL}</Badge>
          <span className="font-medium">
            {persisted
              ? `Zapisany profil sidecar (${updatedAtUtc ?? "takeoffs/"})`
              : "Profil domyślny (zapas 0%, niezapisany)"}
          </span>
        </div>
        <span className="text-amber-900">Brak cen jednostkowych w modelu — puste kolumny PLN w XLSX/CSV.</span>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-slate-50 px-3 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <label className="text-[11px] font-medium text-slate-700" htmlFor="takeoff-baseline-select">
            Stan bazowy (rozbiórki):
          </label>
          <Select
            id="takeoff-baseline-select"
            className="w-64"
            value={baselineKey}
            disabled={busy || loadingInitial}
            onChange={(e) => setBaselineKey(e.target.value)}
          >
            <option value="">— bez porównania rozbiórek —</option>
            {snapshots.map((snap) => (
              <option key={`snap:${snap.snapshot_id}`} value={`snap:${snap.snapshot_id}`}>
                Snapshot: {snap.label} ({snap.snapshot_id})
              </option>
            ))}
            {projects.map((p) => (
              <option key={`file:${p.relative_path}`} value={`file:${p.relative_path}`}>
                Plik: {p.relative_path}
                {p.relative_path === sessionRelativePath ? " (zapisany na dysku)" : ""}
              </option>
            ))}
          </Select>

          <Button
            variant="default"
            size="sm"
            disabled={busy || loadingInitial || !profileLoaded}
            onClick={() => void handleCalculate({ switchToResults: true })}
            data-testid="takeoff-calc-btn"
          >
            <Calculator className="h-3.5 w-3.5" />
            Przelicz
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || loadingInitial || !profileLoaded}
            onClick={() => void handleSaveProfile()}
            data-testid="takeoff-save-profile-btn"
          >
            <Save className="h-3.5 w-3.5" />
            Zapisz profil
          </Button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || loadingInitial || !profileLoaded}
            onClick={() => void handleExport("xlsx")}
            data-testid="takeoff-export-xlsx-btn"
            title="Wymaga opcjonalnej grupy .[docs] (openpyxl)"
          >
            <Download className="h-3.5 w-3.5" />
            XLSX (5 arkuszy)
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || loadingInitial || !profileLoaded}
            onClick={() => void handleExport("csv")}
            data-testid="takeoff-export-csv-btn"
          >
            <Download className="h-3.5 w-3.5" />
            CSV (UTF-8 BOM)
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || loadingInitial || !profileLoaded}
            onClick={() => void handleExport("json")}
            data-testid="takeoff-export-json-btn"
          >
            <Download className="h-3.5 w-3.5" />
            JSON
          </Button>
        </div>
      </div>

      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={
            notice.kind === "error"
              ? "flex items-start gap-2 rounded border border-red-300 bg-red-50 px-3 py-1.5 text-xs text-red-900"
              : notice.kind === "warning"
                ? "flex items-start gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs text-amber-950"
                : "flex items-start gap-2 rounded border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs text-emerald-900"
          }
        >
          {notice.kind === "error" ? (
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : notice.kind === "warning" ? (
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : (
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          )}
          <div className="space-y-0.5">
            <div>{notice.message}</div>
            {docsMissingHint && (
              <div className="font-mono text-[11px] text-amber-900">
                Instalacja opcjonalna: pip install -e ".[docs]"
              </div>
            )}
          </div>
        </div>
      )}

      <div className="border-b border-slate-200">
        <Tabs items={tabItems} value={tab} onValueChange={setTab} disabled={busy} />
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto pr-1">
        {reportStale && tab !== "config" && (
          <div
            role="status"
            className="mb-3 flex items-center gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-950"
          >
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            Profil został zapisany po ostatnim obliczeniu — kliknij „Przelicz”, aby zaktualizować wyniki.
          </div>
        )}
        {loadingInitial ? (
          <div className="flex items-center justify-center gap-2 py-12 text-xs text-slate-600">
            <RefreshCw className="h-4 w-4 animate-spin" />
            Wczytywanie profilu i obliczenie przedmiaru…
          </div>
        ) : !profileLoaded ? (
          <div className="flex flex-col items-center justify-center gap-3 rounded border border-red-200 bg-red-50/50 px-4 py-10 text-center text-xs text-slate-700">
            <p className="max-w-md">
              Nie udało się wczytać bieżącego profilu przedmiaru. Zapis, przeliczenie i eksport
              zostały zablokowane, aby nie nadpisać istniejącego pliku sidecar domyślnymi wartościami.
            </p>
            <Button
              variant="secondary"
              size="sm"
              data-testid="takeoff-retry-load-btn"
              onClick={() => setReloadNonce((n) => n + 1)}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Ponów wczytanie
            </Button>
          </div>
        ) : tab === "config" ? (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <div className="space-y-1">
                <label className="text-[11px] font-semibold text-slate-700" htmlFor="takeoff-profile-name">
                  Nazwa profilu przedmiarowego
                </label>
                <Input
                  id="takeoff-profile-name"
                  value={profileName}
                  disabled={busy}
                  onChange={(e) => setProfileName(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] font-semibold text-slate-700" htmlFor="takeoff-profile-notes">
                  Notatki do profilu (opcjonalnie)
                </label>
                <Input
                  id="takeoff-profile-notes"
                  value={profileNotes}
                  disabled={busy}
                  onChange={(e) => setProfileNotes(e.target.value)}
                  placeholder="np. standard wykończenia deweloperskiego"
                />
              </div>
            </div>

            <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-semibold text-slate-900">Zapas materiałowy [%]</h3>
                  <p className="text-[11px] text-slate-600">
                    Domyślnie 0% (czysta geometria). Preset: {formatWastePresetTitle(presetWaste)}.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy}
                    data-testid="takeoff-preset-waste-btn"
                    title={formatWastePresetTitle(presetWaste)}
                    onClick={() => {
                      setWasteInputs(wasteToInputs(presetWaste));
                      setNotice(null);
                    }}
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    {formatWastePresetLabel(presetWaste)}
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy}
                    data-testid="takeoff-reset-waste-btn"
                    onClick={() => {
                      setWasteInputs(wasteToInputs(DEFAULT_WASTE_RATES));
                      setNotice(null);
                    }}
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Wyzeruj (0%)
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
                {WASTE_FIELDS.map(({ key, label }) => (
                  <label key={key} className="space-y-1">
                    <span className="block text-[10px] font-medium text-slate-600">{label}</span>
                    <Input
                      inputMode="decimal"
                      disabled={busy}
                      data-testid={`waste-input-${key}`}
                      value={wasteInputs[key]}
                      onChange={(e) =>
                        setWasteInputs((prev) => ({ ...prev, [key]: e.target.value }))
                      }
                    />
                  </label>
                ))}
              </div>
            </section>

            <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
              <h3 className="text-xs font-semibold text-slate-900">Reguły odliczania otworów i domyślne roboty</h3>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                <label className="space-y-1 md:col-span-2">
                  <span className="block text-[10px] font-medium text-slate-600">Tryb odliczania otworów</span>
                  <Select
                    disabled={busy}
                    data-testid="takeoff-deduction-mode-select"
                    value={deductionMode}
                    onChange={(e) => {
                      const nextMode = e.target.value as OpeningDeductionMode;
                      setDeductionMode(nextMode);
                      if (nextMode !== "knr_threshold") {
                        setDeductionThreshold(toInputValue(lastValidThresholdRef.current, 2));
                      }
                    }}
                  >
                    {(Object.keys(OPENING_DEDUCTION_MODE_LABELS) as OpeningDeductionMode[]).map(
                      (mode) => (
                        <option key={mode} value={mode}>
                          {OPENING_DEDUCTION_MODE_LABELS[mode]}
                        </option>
                      ),
                    )}
                  </Select>
                </label>
                <label className="space-y-1">
                  <span className="block text-[10px] font-medium text-slate-600">
                    Próg KNR [m²] (gdy aktywny)
                  </span>
                  <Input
                    inputMode="decimal"
                    disabled={busy || deductionMode !== "knr_threshold"}
                    data-testid="takeoff-deduction-threshold-input"
                    value={deductionThreshold}
                    onChange={(e) => setDeductionThreshold(e.target.value)}
                  />
                </label>
              </div>
              <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1 text-xs text-slate-700">
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={paintAboveTiles}
                    disabled={busy}
                    onChange={(e) => setPaintAboveTiles(e.target.checked)}
                  />
                  Malowanie nad pasem płytek
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={includeCeilingPaint}
                    disabled={busy}
                    onChange={(e) => setIncludeCeilingPaint(e.target.checked)}
                  />
                  Malowanie sufitów płaskich
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={includeDefaultPlaster}
                    disabled={busy}
                    onChange={(e) => setIncludeDefaultPlaster(e.target.checked)}
                  />
                  Domyślny tynk ścian
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={includeDefaultBaseboard}
                    disabled={busy}
                    onChange={(e) => setIncludeDefaultBaseboard(e.target.checked)}
                  />
                  Domyślne listwy przypodłogowe
                </label>
              </div>
            </section>

            <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
              <div>
                <h3 className="text-xs font-semibold text-slate-900">
                  Wykończenia pomieszczeń ({scene.rooms.length})
                </h3>
                <p className="text-[11px] text-slate-600">
                  Zapisywane w osobnym pliku sidecar (bez modyfikacji geometrii Apartment). Pusta wysokość płytek = pełna wysokość ściany.
                </p>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[11px]">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50 text-slate-700">
                      <th className="px-2 py-1.5 font-semibold">Pomieszczenie</th>
                      <th className="px-2 py-1.5 font-semibold">Podłoga</th>
                      <th className="px-2 py-1.5 font-semibold">Ściany</th>
                      <th className="px-2 py-1.5 font-semibold">Sufit płaski</th>
                      <th className="px-2 py-1.5 font-semibold">Wys. płytek [m]</th>
                      <th className="px-2 py-1.5 text-center font-semibold">Tynk</th>
                      <th className="px-2 py-1.5 text-center font-semibold">Listwy</th>
                    </tr>
                  </thead>
                  <tbody>
                    {scene.rooms.map((room) => {
                      const row = roomInputs[room.id];
                      if (!row) return null;
                      return (
                        <tr key={room.id} className="border-b border-slate-100">
                          <td className="px-2 py-1.5 font-medium text-slate-900">
                            <div>{room.name}</div>
                            <div className="font-mono text-[10px] text-slate-500">{room.id}</div>
                          </td>
                          <td className="px-2 py-1.5">
                            <Select
                              className="h-7 text-[11px]"
                              disabled={busy}
                              aria-label={`Podłoga dla ${room.name}`}
                              value={row.floor_finish}
                              onChange={(e) =>
                                updateRoomField(
                                  room.id,
                                  "floor_finish",
                                  e.target.value as FloorFinishKind,
                                )
                              }
                            >
                              {(Object.keys(FLOOR_FINISH_LABELS) as FloorFinishKind[]).map((k) => (
                                <option key={k} value={k}>
                                  {FLOOR_FINISH_LABELS[k]}
                                </option>
                              ))}
                            </Select>
                          </td>
                          <td className="px-2 py-1.5">
                            <Select
                              className="h-7 text-[11px]"
                              disabled={busy}
                              aria-label={`Ściany dla ${room.name}`}
                              value={row.wall_finish}
                              onChange={(e) => {
                                const next = e.target.value as WallFinishKind;
                                setRoomInputs((prev) => {
                                  const current = prev[room.id];
                                  if (!current) return prev;
                                  return {
                                    ...prev,
                                    [room.id]: {
                                      ...current,
                                      wall_finish: next,
                                      tile_height_m: next === "tiles" ? current.tile_height_m : "",
                                    },
                                  };
                                });
                              }}
                            >
                              {(Object.keys(WALL_FINISH_LABELS) as WallFinishKind[]).map((k) => (
                                <option key={k} value={k}>
                                  {WALL_FINISH_LABELS[k]}
                                </option>
                              ))}
                            </Select>
                          </td>
                          <td className="px-2 py-1.5">
                            <Select
                              className="h-7 text-[11px]"
                              disabled={busy}
                              aria-label={`Sufit dla ${room.name}`}
                              value={row.ceiling_finish}
                              onChange={(e) =>
                                updateRoomField(
                                  room.id,
                                  "ceiling_finish",
                                  e.target.value as CeilingFinishKind,
                                )
                              }
                            >
                              {(Object.keys(CEILING_FINISH_LABELS) as CeilingFinishKind[]).map(
                                (k) => (
                                  <option key={k} value={k}>
                                    {CEILING_FINISH_LABELS[k]}
                                  </option>
                                ),
                              )}
                            </Select>
                          </td>
                          <td className="px-2 py-1.5 w-28">
                            <Input
                              className="h-7 text-[11px]"
                              inputMode="decimal"
                              placeholder="brak"
                              aria-label={`Wysokość płytek dla ${room.name}`}
                              disabled={busy || row.wall_finish !== "tiles"}
                              value={row.tile_height_m}
                              onChange={(e) =>
                                updateRoomField(room.id, "tile_height_m", e.target.value)
                              }
                            />
                          </td>
                          <td className="px-2 py-1.5 text-center">
                            <input
                              type="checkbox"
                              aria-label={`Tynk dla ${room.name}`}
                              checked={row.include_plaster}
                              disabled={busy}
                              onChange={(e) =>
                                updateRoomField(room.id, "include_plaster", e.target.checked)
                              }
                            />
                          </td>
                          <td className="px-2 py-1.5 text-center">
                            <input
                              type="checkbox"
                              aria-label={`Listwy dla ${room.name}`}
                              checked={row.include_baseboard}
                              disabled={busy}
                              onChange={(e) =>
                                updateRoomField(room.id, "include_baseboard", e.target.checked)
                              }
                            />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        ) : tab === "results" ? (
          report ? (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
                <SummaryCard label="Podłogi łącznie" value={formatArea(report.total_floor_area_m2)} />
                <SummaryCard
                  label="Sufity płaskie"
                  value={formatArea(report.total_ceiling_area_flat_m2)}
                />
                <SummaryCard label="Kubatura" value={formatVolume(report.total_volume_m3)} />
                <SummaryCard
                  label="Ściany netto"
                  value={formatArea(report.total_net_wall_surface_m2)}
                />
                <SummaryCard
                  label="Malowanie ścian"
                  value={formatArea(report.total_paint_wall_area_m2)}
                />
                <SummaryCard
                  label="Listwy przypodł."
                  value={formatMeters(report.total_baseboard_length_m)}
                />
              </div>

              <div className="rounded border border-sky-200 bg-sky-50 px-3 py-2 text-[11px] text-sky-950 space-y-0.5">
                <div>{report.flat_ceiling_note_pl || FLAT_CEILING_NOTE_PL}</div>
                <div>{report.height_norm_note_pl || HEIGHT_NORM_NOTE_PL}</div>
              </div>

              <section className="space-y-1.5">
                <h3 className="text-xs font-semibold text-slate-900">Zestawienie materiałów i robót</h3>
                <div className="overflow-x-auto rounded border border-slate-200">
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50 text-slate-700">
                        <th className="px-2 py-1.5 font-semibold">Pozycja</th>
                        <th className="px-2 py-1.5 font-semibold">Jedn.</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Netto</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Zapas [%]</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Brutto</th>
                        <th className="px-2 py-1.5 font-semibold">Kompletność</th>
                        <th className="px-2 py-1.5 font-semibold">Uwagi</th>
                      </tr>
                    </thead>
                    <tbody>
                      {report.materials.map((m) => (
                        <tr key={m.line_id} className="border-b border-slate-100">
                          <td className="px-2 py-1.5 font-medium text-slate-900">{m.label_pl}</td>
                          <td className="px-2 py-1.5 text-slate-600">
                            {TAKEOFF_UNIT_LABELS[m.unit]}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatQty(m.quantity.net, m.unit)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatPlNumber(m.quantity.waste_pct, m.quantity.waste_pct % 1 === 0 ? 1 : 2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono font-semibold tabular-nums">
                            {formatQty(m.quantity.gross, m.unit)}
                          </td>
                          <td className="px-2 py-1.5">
                            <Badge variant={m.is_complete ? "success" : "warning"}>
                              {m.is_complete ? "Kompletne" : "Niekompletne"}
                            </Badge>
                            {m.missing_room_ids.length > 0 && (
                              <span className="ml-1 text-[10px] text-slate-500">
                                ({m.missing_room_ids.join(", ")})
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-1.5 text-slate-600">{m.note_pl ?? ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="space-y-1.5">
                <h3 className="text-xs font-semibold text-slate-900">Rozbicie według pomieszczeń</h3>
                <div className="overflow-x-auto rounded border border-slate-200">
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50 text-slate-700">
                        <th className="px-2 py-1.5 font-semibold">Pomieszczenie</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Podłoga</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Sufit pł.</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Wys.</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Kubatura</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Śc. netto</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Tynki</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Malow.</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Płytki śc.</th>
                        <th className="px-2 py-1.5 text-right font-semibold">Listwy</th>
                        <th className="px-2 py-1.5 text-right font-semibold">PN-70</th>
                        <th className="px-2 py-1.5 text-right font-semibold">PN-ISO</th>
                      </tr>
                    </thead>
                    <tbody>
                      {report.rooms.map((rt) => (
                        <tr key={rt.room_id} className="border-b border-slate-100">
                          <td className="px-2 py-1.5 font-medium text-slate-900">{rt.room_name}</td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.floor_area_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.ceiling_area_flat_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatMeters(rt.height_m)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatVolume(rt.volume_m3)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.net_wall_surface_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.plaster_wall_area_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.paint_wall_area_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.tile_wall_area_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatMeters(rt.baseboard_length_m)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.norm_indicators.pn_70_b_02365_area_m2)}
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                            {formatArea(rt.norm_indicators.pn_iso_9836_area_m2)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              {(report.warnings.length > 0 || report.structural_warnings.length > 0) && (
                <section className="space-y-1.5">
                  <h3 className="text-xs font-semibold text-slate-900">Braki i ostrzeżenia</h3>
                  <div className="space-y-1">
                    {report.warnings.map((w, idx) => (
                      <div
                        key={`tw-${w.code}-${w.affected_element_id ?? idx}`}
                        className="flex items-start gap-2 rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px]"
                      >
                        <Badge variant={warningBadgeVariant(w.severity)}>
                          {TAKEOFF_WARNING_SEVERITY_LABELS[w.severity]}
                        </Badge>
                        <span className="font-mono text-[10px] text-slate-500">{w.code}</span>
                        <span className="text-slate-800">{w.message_pl}</span>
                      </div>
                    ))}
                    {report.structural_warnings.map((sw, idx) => (
                      <div
                        key={`sw-${sw.code}-${sw.element_id}-${idx}`}
                        className="flex items-start gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px]"
                      >
                        <Badge variant={sw.severity === "CRITICAL" ? "danger" : "warning"}>
                          {sw.severity === "CRITICAL" ? "Krytyczne" : "Ostrzeżenie"}
                        </Badge>
                        <span className="font-mono text-[10px] text-red-700">{sw.code}</span>
                        <span className="text-red-900">{sw.message_pl}</span>
                      </div>
                    ))}
                  </div>
                </section>
              )}
            </div>
          ) : (
            <div className="py-10 text-center text-xs text-slate-600">
              Brak obliczonego raportu. Kliknij „Przelicz”.
            </div>
          )
        ) : (
          <div className="space-y-4">
            <div className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-950">
              {report?.structural_disclaimer_pl || STRUCTURAL_TAKEOFF_DISCLAIMER_PL}
            </div>

            {!report?.has_diff ? (
              <div className="rounded border border-dashed border-slate-300 bg-slate-50 px-4 py-8 text-center text-xs text-slate-600">
                Wybierz stan bazowy (np. archiwalny lub zaobserwowany) w polu „Stan bazowy (rozbiórki)” powyżej i kliknij „Przelicz”, aby zobaczyć przedmiar wyburzeń, nowych ścian, zamurowań i wykuć.
              </div>
            ) : (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
                  <SummaryCard
                    label="Rozbiórki – dł."
                    value={formatMeters(report.total_demolished_wall_length_m)}
                  />
                  <SummaryCard
                    label="Rozbiórki – rzut"
                    value={formatArea(report.total_demolished_wall_area_footprint_m2)}
                  />
                  <SummaryCard
                    label="Rozbiórki – obj."
                    value={formatVolume(report.total_demolished_wall_volume_m3)}
                  />
                  <SummaryCard
                    label="Nowe – dł."
                    value={formatMeters(report.total_added_wall_length_m)}
                  />
                  <SummaryCard
                    label="Nowe – rzut"
                    value={formatArea(report.total_added_wall_area_footprint_m2)}
                  />
                  <SummaryCard
                    label="Nowe – obj."
                    value={formatVolume(report.total_added_wall_volume_m3)}
                  />
                </div>

                {report.demolition_and_new.length === 0 ? (
                  <div className="py-6 text-center text-xs text-slate-600">
                    Brak zmian ścian lub otworów względem wybranego stanu bazowego.
                  </div>
                ) : (
                  <div className="overflow-x-auto rounded border border-slate-200">
                    <table className="w-full border-collapse text-left text-[11px]">
                      <thead>
                        <tr className="border-b border-slate-200 bg-slate-50 text-slate-700">
                          <th className="px-2 py-1.5 font-semibold">Element</th>
                          <th className="px-2 py-1.5 font-semibold">Zmiana</th>
                          <th className="px-2 py-1.5 font-semibold">ID baza / cel</th>
                          <th className="px-2 py-1.5 font-semibold">Typ konstrukcyjny</th>
                          <th className="px-2 py-1.5 text-right font-semibold">Dł./szer.</th>
                          <th className="px-2 py-1.5 text-right font-semibold">Grubość</th>
                          <th className="px-2 py-1.5 text-right font-semibold">Wysokość</th>
                          <th className="px-2 py-1.5 text-right font-semibold">Rzut</th>
                          <th className="px-2 py-1.5 text-right font-semibold">Objętość</th>
                          <th className="px-2 py-1.5 font-semibold">Ostrzeżenia</th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.demolition_and_new.map((item) => (
                          <tr key={item.diff_id} className="border-b border-slate-100">
                            <td className="px-2 py-1.5 text-slate-800">
                              {item.element_kind === "wall" ? "Ściana" : "Otwór"}
                            </td>
                            <td className="px-2 py-1.5">
                              <Badge
                                variant={changeKindBadgeVariant(
                                  item.change_kind as Parameters<typeof changeKindBadgeVariant>[0],
                                )}
                              >
                                {changeLabel(item.element_kind, item.change_kind)}
                              </Badge>
                            </td>
                            <td className="px-2 py-1.5 font-mono text-[10px] text-slate-600">
                              {item.baseline_id ?? "—"} / {item.target_id ?? "—"}
                            </td>
                            <td className="px-2 py-1.5">
                              <Badge
                                variant={
                                  item.structural_type === "load_bearing"
                                    ? "danger"
                                    : item.structural_type === "unknown"
                                      ? "warning"
                                      : "neutral"
                                }
                              >
                                {STRUCTURAL_TYPE_LABELS[item.structural_type]}
                              </Badge>
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                              {formatMeters(item.length_m)}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                              {formatMeters(item.thickness_m)}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                              {formatMeters(item.height_m)}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                              {formatArea(item.area_footprint_m2)}
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                              {formatVolume(item.volume_m3)}
                            </td>
                            <td className="px-2 py-1.5">
                              {item.warning_severity && (
                                <Badge variant={warningBadgeVariant(item.warning_severity)}>
                                  {TAKEOFF_WARNING_SEVERITY_LABELS[item.warning_severity]}
                                </Badge>
                              )}
                              {item.warning_codes.length > 0 && (
                                <span className="ml-1 font-mono text-[10px] text-slate-500">
                                  {item.warning_codes.join(", ")}
                                </span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {report.structural_warnings.length > 0 && (
                  <section className="space-y-1.5">
                    <h3 className="text-xs font-semibold text-red-900">
                      Ostrzeżenia konstrukcyjne ({report.structural_warnings.length})
                    </h3>
                    <div className="space-y-1">
                      {report.structural_warnings.map((sw, idx) => (
                        <div
                          key={`demo-sw-${sw.code}-${sw.element_id}-${idx}`}
                          className="flex items-start gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px]"
                        >
                          <Badge variant={sw.severity === "CRITICAL" ? "danger" : "warning"}>
                            {sw.severity === "CRITICAL" ? "Krytyczne" : "Ostrzeżenie"}
                          </Badge>
                          <span className="font-mono text-[10px] text-red-700">{sw.code}</span>
                          <span className="text-red-900">{sw.message_pl}</span>
                        </div>
                      ))}
                    </div>
                  </section>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </Dialog>
  );
}

function SummaryCard({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-slate-200 bg-white px-2.5 py-2">
      <div className="text-[10px] font-medium text-slate-500">{label}</div>
      <div
        className={
          value === "brak danych"
            ? "mt-0.5 text-xs font-medium italic text-slate-500"
            : "mt-0.5 font-mono text-xs font-semibold tabular-nums text-slate-900"
        }
      >
        {value}
      </div>
    </div>
  );
}

export default TakeoffDialog;
