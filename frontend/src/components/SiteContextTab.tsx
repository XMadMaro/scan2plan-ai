import {
  AlertTriangle,
  Compass,
  Download,
  Globe,
  MapPin,
  Trash2,
  Upload,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { ApiError, fileToBase64, scan2planApi } from "@/lib/api";
import {
  GEOPORTAL_DISCLAIMER_PL,
  OFFLINE_CONTEXT_SOURCE_LABELS,
  OWNER_KIND_LABELS,
  SITE_CONTEXT_SOURCE_LABELS,
} from "@/lib/labels";
import { formatPlNumber, parseDecimalInput, toInputValue } from "@/lib/numbers";
import type {
  BuildingRecord,
  OfflineContextSourceKind,
  OwnerKind,
  SiteContextRecord,
  UnitRecord,
} from "@/types/api";

export const MAX_CONTEXT_UPLOAD_BYTES = 10 * 1024 * 1024; // 10 MB
const ALLOWED_CONTEXT_EXT_RE = /\.(geojson|json|gml|xml|wkt|png|jpe?g|pdf)$/i;
const RASTER_EXT_RE = /\.(png|jpe?g)$/i;
const OFFLINE_SOURCE_KINDS: OfflineContextSourceKind[] = [
  "local_import",
  "bdot10k",
  "orthophoto",
];

interface NorthCompassRoseProps {
  northAngleDeg: number | null;
  size?: number;
}

/**
 * Pure presentation SVG compass rose for EPSG:2180 grid north (+Y).
 * Convention matches backend `compute_epsg2180_north_angle_deg`:
 * clockwise bearing [0, 360) from grid +Y to true north (N).
 */
export function NorthCompassRose({ northAngleDeg, size = 76 }: NorthCompassRoseProps) {
  const hasAngle = northAngleDeg !== null && Number.isFinite(northAngleDeg);
  const cx = 40;
  const cy = 40;
  const r = 28;
  return (
    <div
      className="flex flex-col items-center gap-1"
      data-testid="north-compass-rose"
      aria-label={
        hasAngle
          ? `Róża wiatrów: północ geograficzna ${formatPlNumber(northAngleDeg, 2)}° od północy siatki`
          : "Róża wiatrów: brak danych kąta północy"
      }
    >
      <svg
        width={size}
        height={size}
        viewBox="0 0 80 80"
        className="shrink-0 select-none"
        role="img"
      >
        <circle cx={cx} cy={cy} r={r} fill="#f8fafc" stroke="#94a3b8" strokeWidth="1.25" />
        {/* Grid reference ticks (+Y up) */}
        <line x1={cx} y1={cy - r} x2={cx} y2={cy - r + 4} stroke="#94a3b8" strokeWidth="1" />
        <line x1={cx} y1={cy + r - 4} x2={cx} y2={cy + r} stroke="#94a3b8" strokeWidth="1" />
        <line x1={cx - r} y1={cy} x2={cx - r + 4} y2={cy} stroke="#94a3b8" strokeWidth="1" />
        <line x1={cx + r - 4} y1={cy} x2={cx + r} y2={cy} stroke="#94a3b8" strokeWidth="1" />
        {hasAngle ? (
          <g transform={`rotate(${northAngleDeg} ${cx} ${cy})`}>
            {/* North needle (red) */}
            <polygon points={`${cx},${cy - 20} ${cx - 4.5},${cy} ${cx + 4.5},${cy}`} fill="#dc2626" />
            {/* South needle (slate) */}
            <polygon points={`${cx},${cy + 20} ${cx - 4.5},${cy} ${cx + 4.5},${cy}`} fill="#334155" />
            <text
              x={cx}
              y={cy - 22}
              textAnchor="middle"
              fontSize="8"
              fontWeight="700"
              fill="#b91c1c"
            >
              N
            </text>
            <text
              x={cx}
              y={cy + 27}
              textAnchor="middle"
              fontSize="7"
              fontWeight="600"
              fill="#475569"
            >
              S
            </text>
          </g>
        ) : (
          <g>
            <line
              x1={cx}
              y1={cy - 16}
              x2={cx}
              y2={cy + 16}
              stroke="#94a3b8"
              strokeWidth="1.5"
              strokeDasharray="3 3"
            />
            <text x={cx} y={cy - 18} textAnchor="middle" fontSize="7" fill="#64748b">
              N?
            </text>
          </g>
        )}
        <circle cx={cx} cy={cy} r="2.2" fill="#0f172a" />
      </svg>
      <span className="text-[10px] font-medium text-slate-600 tabular-nums">
        {hasAngle ? `N: ${formatPlNumber(northAngleDeg, 2)}°` : "brak danych"}
      </span>
    </div>
  );
}

export function formatAngleInput(angle: number | null | undefined): string {
  if (angle === null || angle === undefined || !Number.isFinite(angle)) return "";
  const raw = String(angle);
  const plain = /[eE]/.test(raw) ? angle.toFixed(8).replace(/\.?0+$/, "") : raw;
  return plain.replace(".", ",");
}

interface SiteContextTabProps {
  buildings: BuildingRecord[];
  units: UnitRecord[];
  ownerKind: OwnerKind;
  ownerId: string;
  onOwnerChange: (kind: OwnerKind, id: string) => void;
  busy: boolean;
  onBusyChange: (busy: boolean) => void;
  onContextsChanged: () => void;
  onError: (message: string) => void;
  onStatus: (message: string, warnings?: string[]) => void;
}

export function SiteContextTab({
  buildings,
  units,
  ownerKind,
  ownerId,
  onOwnerChange,
  busy,
  onBusyChange,
  onContextsChanged,
  onError,
  onStatus,
}: SiteContextTabProps) {
  const [contexts, setContexts] = React.useState<SiteContextRecord[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [failedAssets, setFailedAssets] = React.useState<Record<string, boolean>>({});

  // Offline import form
  const [offlineSourceKind, setOfflineSourceKind] =
    React.useState<OfflineContextSourceKind>("local_import");
  const [offlineCrs, setOfflineCrs] = React.useState("");
  const [offlineTeryt, setOfflineTeryt] = React.useState("");
  const [offlineAttribution, setOfflineAttribution] = React.useState("Import lokalny (offline)");
  const [offlineNotes, setOfflineNotes] = React.useState("");
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);

  // Explicit opt-in network toggle (STRICTLY false by default!)
  const [allowNetwork, setAllowNetwork] = React.useState(false);
  const [uldkMode, setUldkMode] = React.useState<"by_id" | "by_xy">("by_id");
  const [uldkTeryt, setUldkTeryt] = React.useState("");
  const [uldkX, setUldkX] = React.useState("");
  const [uldkY, setUldkY] = React.useState("");
  const [uldkSrid, setUldkSrid] = React.useState<2180 | 4326>(2180);

  const [orthoMinX, setOrthoMinX] = React.useState("");
  const [orthoMinY, setOrthoMinY] = React.useState("");
  const [orthoMaxX, setOrthoMaxX] = React.useState("");
  const [orthoMaxY, setOrthoMaxY] = React.useState("");
  const [orthoSizePx, setOrthoSizePx] = React.useState("512");
  const [orthoTeryt, setOrthoTeryt] = React.useState("");

  // North angle editing per context card
  const [northDrafts, setNorthDrafts] = React.useState<Record<string, string>>({});

  const seqRef = React.useRef(0);
  const localBusyRef = React.useRef(false);
  const ownerOptions = ownerKind === "building" ? buildings : units;

  React.useEffect(() => {
    localBusyRef.current = busy;
  }, [busy]);

  const setBusySync = React.useCallback(
    (next: boolean) => {
      localBusyRef.current = next;
      onBusyChange(next);
    },
    [onBusyChange],
  );

  // Reset opt-in network consent whenever owner changes
  React.useEffect(() => {
    setAllowNetwork(false);
  }, [ownerKind, ownerId]);

  const loadContexts = React.useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    try {
      const list = await scan2planApi.catalogListContexts({
        ownerKind,
        ownerId: ownerId || null,
      });
      if (seq !== seqRef.current) return;
      setContexts(list);
      setFailedAssets({});
      const drafts: Record<string, string> = {};
      for (const c of list) {
        drafts[c.context_id] = formatAngleInput(c.north_angle_deg);
      }
      setNorthDrafts(drafts);
    } catch (err) {
      if (seq !== seqRef.current) return;
      onError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Nie udało się pobrać kontekstu działki.");
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [ownerKind, ownerId, onError]);

  React.useEffect(() => {
    void loadContexts();
  }, [loadContexts]);

  const handleOfflineFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || busy || localBusyRef.current) return;
    if (!ownerId) {
      onError("Wybierz najpierw budynek lub lokal, do którego przypisać kontekst działki.");
      return;
    }
    if (!ALLOWED_CONTEXT_EXT_RE.test(file.name)) {
      onError("Nieobsługiwany format pliku. Dozwolone: .geojson, .json, .gml, .xml, .wkt, .png, .jpg, .jpeg, .pdf.");
      return;
    }
    if (file.size === 0 || file.size > MAX_CONTEXT_UPLOAD_BYTES) {
      onError("Plik kontekstu działki jest pusty lub przekracza limit 10 MB.");
      return;
    }
    setBusySync(true);
    try {
      const b64 = await fileToBase64(file);
      const rec = await scan2planApi.catalogImportContext({
        owner_kind: ownerKind,
        owner_id: ownerId,
        filename: file.name,
        data_base64: b64,
        source_kind: offlineSourceKind,
        crs: offlineCrs.trim() || null,
        parcel_teryt_id: offlineTeryt.trim() || null,
        attribution_pl: offlineAttribution.trim() || "Import lokalny (offline)",
        notes: offlineNotes.trim() || null,
      });
      setOfflineNotes("");
      onStatus(`Zaimportowano kontekst offline '${rec.context_id}' (status: niezweryfikowane).`);
      onContextsChanged();
      await loadContexts();
    } catch (err) {
      onError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd importu pliku kontekstu.");
    } finally {
      setBusySync(false);
    }
  };

  const handleFetchUldk = async () => {
    if (busy || localBusyRef.current) return;
    if (!allowNetwork) {
      onError("Najpierw jawnie zaznacz zgodę na połączenie HTTPS z GUGiK / Geoportal.");
      return;
    }
    if (!ownerId) {
      onError("Wybierz budynek lub lokal przed pobraniem danych ULDK.");
      return;
    }
    const payload: Parameters<typeof scan2planApi.catalogFetchUldk>[0] =
      uldkMode === "by_id"
        ? {
            owner_kind: ownerKind,
            owner_id: ownerId,
            mode: "by_id",
            teryt_id: uldkTeryt.trim(),
            allow_network: true,
          }
        : {
            owner_kind: ownerKind,
            owner_id: ownerId,
            mode: "by_xy",
            x: parseDecimalInput(uldkX),
            y: parseDecimalInput(uldkY),
            srid: uldkSrid,
            allow_network: true,
          };
    if (uldkMode === "by_id" && !payload.teryt_id) {
      onError("Podaj identyfikator działki TERYT (np. 146501_1.0001.1/2).");
      return;
    }
    if (uldkMode === "by_xy" && (payload.x === null || payload.y === null)) {
      onError("Podaj poprawne współrzędne liczbowe X i Y (z przecinkiem lub kropką).");
      return;
    }
    setBusySync(true);
    try {
      const rec = await scan2planApi.catalogFetchUldk(payload);
      onStatus(`Pobrano działkę ULDK '${rec.parcel_teryt_id ?? rec.context_id}' (status: niezweryfikowane).`);
      onContextsChanged();
      await loadContexts();
    } catch (err) {
      onError(
        err instanceof ApiError
          ? `${err.message} [${err.code}]`
          : "Nie udało się pobrać działki z GUGiK ULDK. Użyj importu offline.",
      );
    } finally {
      setAllowNetwork(false);
      setBusySync(false);
    }
  };

  const handleFetchOrtho = async () => {
    if (busy || localBusyRef.current) return;
    if (!allowNetwork) {
      onError("Najpierw jawnie zaznacz zgodę na połączenie HTTPS z GUGiK / Geoportal.");
      return;
    }
    if (!ownerId) {
      onError("Wybierz budynek lub lokal przed pobraniem ortofotomapy.");
      return;
    }
    const minX = parseDecimalInput(orthoMinX);
    const minY = parseDecimalInput(orthoMinY);
    const maxX = parseDecimalInput(orthoMaxX);
    const maxY = parseDecimalInput(orthoMaxY);
    const pxRaw = orthoSizePx.trim();
    if (!/^\d+$/.test(pxRaw)) {
      onError("Rozmiar ortofotomapy musi być liczbą całkowitą z zakresu 64–2048 px.");
      return;
    }
    const px = Number.parseInt(pxRaw, 10);
    if (minX === null || minY === null || maxX === null || maxY === null) {
      onError("Podaj cztery skończone współrzędne bbox EPSG:2180 (min X, min Y, max X, max Y).");
      return;
    }
    if (minX >= maxX || minY >= maxY) {
      onError("Wymagane jest min X < max X oraz min Y < max Y.");
      return;
    }
    if (!Number.isFinite(px) || px < 64 || px > 2048) {
      onError("Rozmiar ortofotomapy musi mieścić się w zakresie 64–2048 px.");
      return;
    }
    setBusySync(true);
    try {
      const rec = await scan2planApi.catalogFetchOrthophoto({
        owner_kind: ownerKind,
        owner_id: ownerId,
        bbox_epsg2180: [minX, minY, maxX, maxY],
        width_px: px,
        height_px: px,
        parcel_teryt_id: orthoTeryt.trim() || null,
        allow_network: true,
      });
      onStatus(`Pobrano ortofotomapę '${rec.context_id}' (status: niezweryfikowane).`);
      onContextsChanged();
      await loadContexts();
    } catch (err) {
      onError(
        err instanceof ApiError
          ? `${err.message} [${err.code}]`
          : "Nie udało się pobrać ortofotomapy. Użyj importu offline.",
      );
    } finally {
      setAllowNetwork(false);
      setBusySync(false);
    }
  };

  const handleSaveNorthAngle = async (contextId: string) => {
    if (busy || localBusyRef.current) return;
    const raw = (northDrafts[contextId] ?? "").trim();
    let angle: number | null = null;
    if (raw !== "") {
      const parsed = parseDecimalInput(raw);
      if (parsed === null || parsed < 0 || parsed >= 360) {
        onError("Kąt północy musi być liczbą z zakresu [0, 360) lub pusty (brak danych).");
        return;
      }
      angle = parsed;
    }
    setBusySync(true);
    try {
      await scan2planApi.catalogUpdateContextNorthAngle(contextId, angle);
      onStatus(
        angle === null
          ? "Wyczyszczono kąt północy (brak danych)."
          : `Zaktualizowano kąt północy na ${formatPlNumber(angle, 2)}°.`,
      );
      await loadContexts();
    } catch (err) {
      onError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd zapisu kąta północy.");
    } finally {
      setBusySync(false);
    }
  };

  const handleDeleteContext = async (contextId: string) => {
    if (busy || localBusyRef.current) return;
    setBusySync(true);
    try {
      const res = await scan2planApi.catalogDeleteContext(contextId);
      onStatus(`Usunięto kontekst działki '${contextId}'.`, res.cleanup_warnings);
      onContextsChanged();
      await loadContexts();
    } catch (err) {
      onError(err instanceof ApiError ? `${err.message} [${err.code}]` : "Błąd usuwania kontekstu działki.");
    } finally {
      setBusySync(false);
    }
  };

  const handleFillOrthoFromBbox = (bbox: [number, number, number, number]) => {
    setOrthoMinX(toInputValue(bbox[0], 2));
    setOrthoMinY(toInputValue(bbox[1], 2));
    setOrthoMaxX(toInputValue(bbox[2], 2));
    setOrthoMaxY(toInputValue(bbox[3], 2));
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 text-xs">
      {/* Permanent disclaimer banner */}
      <div
        role="note"
        className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-950"
      >
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
        <div>
          <span className="font-semibold">{GEOPORTAL_DISCLAIMER_PL}</span>{" "}
          Wszystkie obiekty z GUGiK / importu lokalnego otrzymują status{" "}
          <span className="font-semibold">niezweryfikowane</span> i nie modyfikują geometrii rzutów.
        </div>
      </div>

      {/* Owner selector */}
      <div className="flex flex-wrap items-end gap-2 rounded border border-slate-200 bg-slate-50 p-2.5 text-[11px]">
        <div className="w-36 space-y-0.5">
          <label htmlFor="ctx-owner-kind" className="font-medium text-slate-700">
            Typ właściciela
          </label>
          <Select
            id="ctx-owner-kind"
            value={ownerKind}
            disabled={busy}
            onChange={(e) => {
              const nextKind = e.target.value as OwnerKind;
              const nextFirst = nextKind === "building" ? buildings[0]?.building_id ?? "" : units[0]?.unit_id ?? "";
              onOwnerChange(nextKind, nextFirst);
            }}
          >
            <option value="building">{OWNER_KIND_LABELS.building}</option>
            <option value="unit">{OWNER_KIND_LABELS.unit}</option>
          </Select>
        </div>
        <div className="min-w-[220px] flex-1 space-y-0.5">
          <label htmlFor="ctx-owner-id" className="font-medium text-slate-700">
            Wybrany obiekt (filtr i cel importu)
          </label>
          <Select
            id="ctx-owner-id"
            value={ownerId}
            disabled={busy}
            onChange={(e) => onOwnerChange(ownerKind, e.target.value)}
          >
            <option value="">
              {ownerKind === "building" ? "— wszystkie budynki —" : "— wszystkie lokale —"}
            </option>
            {ownerOptions.map((item) => {
              const id = "building_id" in item && ownerKind === "building" ? (item as BuildingRecord).building_id : (item as UnitRecord).unit_id;
              const label = "name" in item ? (item as BuildingRecord).name : `${(item as UnitRecord).label} (${(item as UnitRecord).building_name ?? (item as UnitRecord).building_id})`;
              return (
                <option key={id} value={id}>
                  {label} [{id}]
                </option>
              );
            })}
          </Select>
        </div>
      </div>

      {/* Offline import & Opt-in GUGiK panels */}
      <div className="grid gap-3 lg:grid-cols-2">
        {/* Offline Import */}
        <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
              <Upload className="h-3.5 w-3.5 text-blue-600" />
              Import lokalny (offline)
            </h3>
            <Badge variant="success">Offline</Badge>
          </div>
          <div className="grid grid-cols-2 gap-2 text-[11px]">
            <div className="space-y-0.5">
              <label htmlFor="ctx-offline-kind" className="text-slate-600">
                Źródło pliku
              </label>
              <Select
                id="ctx-offline-kind"
                value={offlineSourceKind}
                disabled={busy}
                onChange={(e) => setOfflineSourceKind(e.target.value as OfflineContextSourceKind)}
              >
                {OFFLINE_SOURCE_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {OFFLINE_CONTEXT_SOURCE_LABELS[k]}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-0.5">
              <label htmlFor="ctx-offline-crs" className="text-slate-600">
                Układ CRS (opcjonalnie)
              </label>
              <Input
                id="ctx-offline-crs"
                placeholder="np. EPSG:2180"
                value={offlineCrs}
                disabled={busy}
                onChange={(e) => setOfflineCrs(e.target.value)}
              />
            </div>
            <div className="space-y-0.5">
              <label htmlFor="ctx-offline-teryt" className="text-slate-600">
                ID działki TERYT
              </label>
              <Input
                id="ctx-offline-teryt"
                placeholder="np. 146501_1.0001.1/2"
                value={offlineTeryt}
                disabled={busy}
                onChange={(e) => setOfflineTeryt(e.target.value)}
              />
            </div>
            <div className="space-y-0.5">
              <label htmlFor="ctx-offline-attr" className="text-slate-600">
                Atrybucja
              </label>
              <Input
                id="ctx-offline-attr"
                value={offlineAttribution}
                disabled={busy}
                onChange={(e) => setOfflineAttribution(e.target.value)}
              />
            </div>
          </div>
          <div className="space-y-0.5 text-[11px]">
            <label htmlFor="ctx-offline-notes" className="text-slate-600">
              Notatki
            </label>
            <Input
              id="ctx-offline-notes"
              placeholder="Opcjonalny opis pochodzenia pliku"
              value={offlineNotes}
              disabled={busy}
              onChange={(e) => setOfflineNotes(e.target.value)}
            />
          </div>
          <div className="flex items-center justify-between gap-2 pt-1">
            <span className="text-[10px] text-slate-500">
              GeoJSON / JSON / GML / XML / WKT / PNG / JPG / PDF (maks. 10 MB)
            </span>
            <input
              ref={fileInputRef}
              type="file"
              accept=".geojson,.json,.gml,.xml,.wkt,.png,.jpg,.jpeg,.pdf"
              className="hidden"
              data-testid="ctx-offline-file-input"
              onChange={(e) => void handleOfflineFile(e)}
            />
            <Button
              size="sm"
              disabled={busy || !ownerId}
              onClick={() => fileInputRef.current?.click()}
            >
              <Upload className="h-3.5 w-3.5" />
              Wybierz plik
            </Button>
          </div>
        </section>

        {/* Opt-in GUGiK / Geoportal HTTPS */}
        <section className="space-y-2 rounded border border-slate-200 bg-white p-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
              <Globe className="h-3.5 w-3.5 text-slate-600" />
              GUGiK / Geoportal (opcjonalnie HTTPS)
            </h3>
            <Badge variant={allowNetwork ? "warning" : "neutral"}>
              {allowNetwork ? "Sieć włączona" : "Sieć wyłączona"}
            </Badge>
          </div>

          <label className="flex cursor-pointer items-start gap-2 rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-800">
            <input
              type="checkbox"
              data-testid="ctx-allow-network-checkbox"
              checked={allowNetwork}
              disabled={busy}
              onChange={(e) => setAllowNetwork(e.target.checked)}
              className="mt-0.5"
            />
            <span>
              Zezwól na jednorazowe połączenie HTTPS z publicznymi usługami{" "}
              <code className="text-[10px]">uldk.gugik.gov.pl</code> /{" "}
              <code className="text-[10px]">mapy.geoportal.gov.pl</code> (bez klucza API).
            </span>
          </label>

          {/* ULDK fetch */}
          <div className="space-y-1.5 border-t border-slate-100 pt-2 text-[11px]">
            <div className="flex items-center gap-2">
              <span className="font-semibold text-slate-700">ULDK (granice działki)</span>
              <Select
                className="w-36"
                aria-label="Tryb zapytania ULDK"
                value={uldkMode}
                disabled={busy}
                onChange={(e) => setUldkMode(e.target.value as "by_id" | "by_xy")}
              >
                <option value="by_id">Po ID TERYT</option>
                <option value="by_xy">Po współrzędnych XY</option>
              </Select>
            </div>
            {uldkMode === "by_id" ? (
              <div className="flex gap-2">
                <Input
                  placeholder="ID działki TERYT, np. 141201_1.0001.6509"
                  aria-label="Identyfikator działki TERYT"
                  value={uldkTeryt}
                  disabled={busy}
                  onChange={(e) => setUldkTeryt(e.target.value)}
                />
                <Button
                  size="sm"
                  variant="secondary"
                  data-testid="ctx-fetch-uldk-btn"
                  disabled={busy || !allowNetwork || !ownerId}
                  onClick={() => void handleFetchUldk()}
                >
                  Pobierz ULDK
                </Button>
              </div>
            ) : (
              <div className="grid grid-cols-4 gap-1.5">
                <Input
                  placeholder="X"
                  aria-label="Współrzędna X"
                  value={uldkX}
                  disabled={busy}
                  onChange={(e) => setUldkX(e.target.value)}
                />
                <Input
                  placeholder="Y"
                  aria-label="Współrzędna Y"
                  value={uldkY}
                  disabled={busy}
                  onChange={(e) => setUldkY(e.target.value)}
                />
                <Select
                  aria-label="SRID współrzędnych"
                  value={String(uldkSrid)}
                  disabled={busy}
                  onChange={(e) => setUldkSrid(Number(e.target.value) as 2180 | 4326)}
                >
                  <option value="2180">EPSG:2180</option>
                  <option value="4326">EPSG:4326</option>
                </Select>
                <Button
                  size="sm"
                  variant="secondary"
                  data-testid="ctx-fetch-uldk-btn"
                  disabled={busy || !allowNetwork || !ownerId}
                  onClick={() => void handleFetchUldk()}
                >
                  Pobierz
                </Button>
              </div>
            )}
          </div>

          {/* ORTO WMS 1.1.1 */}
          <div className="space-y-1.5 border-t border-slate-100 pt-2 text-[11px]">
            <span className="font-semibold text-slate-700">Ortofotomapa (ORTO WMS 1.1.1, EPSG:2180)</span>
            <div className="grid grid-cols-4 gap-1.5">
              <Input
                placeholder="min X"
                aria-label="Bbox min X"
                value={orthoMinX}
                disabled={busy}
                onChange={(e) => setOrthoMinX(e.target.value)}
              />
              <Input
                placeholder="min Y"
                aria-label="Bbox min Y"
                value={orthoMinY}
                disabled={busy}
                onChange={(e) => setOrthoMinY(e.target.value)}
              />
              <Input
                placeholder="max X"
                aria-label="Bbox max X"
                value={orthoMaxX}
                disabled={busy}
                onChange={(e) => setOrthoMaxX(e.target.value)}
              />
              <Input
                placeholder="max Y"
                aria-label="Bbox max Y"
                value={orthoMaxY}
                disabled={busy}
                onChange={(e) => setOrthoMaxY(e.target.value)}
              />
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Input
                className="w-24"
                placeholder="px"
                aria-label="Rozmiar obrazu w pikselach"
                value={orthoSizePx}
                disabled={busy}
                onChange={(e) => setOrthoSizePx(e.target.value)}
              />
              <Input
                className="min-w-[140px] flex-1"
                placeholder="ID działki (opcjonalnie)"
                aria-label="TERYT dla ortofotomapy"
                value={orthoTeryt}
                disabled={busy}
                onChange={(e) => setOrthoTeryt(e.target.value)}
              />
              <Button
                size="sm"
                variant="secondary"
                data-testid="ctx-fetch-ortho-btn"
                disabled={busy || !allowNetwork || !ownerId}
                onClick={() => void handleFetchOrtho()}
              >
                Pobierz ortofoto
              </Button>
            </div>
          </div>
        </section>
      </div>

      {/* Saved context records */}
      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <h3 className="flex items-center gap-1.5 text-xs font-semibold text-slate-900">
            <MapPin className="h-3.5 w-3.5 text-slate-600" />
            Zapisany kontekst działki ({contexts.length})
          </h3>
          {loading && <span className="text-[11px] text-slate-500">Ładowanie…</span>}
        </div>
        {contexts.length === 0 && !loading ? (
          <div className="rounded border border-dashed border-slate-300 bg-slate-50 p-4 text-center text-[11px] text-slate-500">
            Brak zapisanych wpisów kontekstu działki. Zaimportuj plik offline (GeoJSON/GML/WKT/PNG/JPG/PDF)
            lub użyj opcjonalnego pobierania GUGiK.
          </div>
        ) : (
          <div className="grid gap-2.5 lg:grid-cols-2">
            {contexts.map((ctx) => {
              const isRaster = Boolean(ctx.local_asset_path && RASTER_EXT_RE.test(ctx.local_asset_path));
              const assetUrl = scan2planApi.catalogContextAssetUrl(ctx.context_id);
              return (
                <article
                  key={ctx.context_id}
                  data-testid={`site-context-card-${ctx.context_id}`}
                  className="flex flex-col gap-2 rounded border border-slate-200 bg-white p-3"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="warning">Niezweryfikowane</Badge>
                        <Badge variant="info">{SITE_CONTEXT_SOURCE_LABELS[ctx.source_kind]}</Badge>
                        <span className="font-mono text-[10px] text-slate-500">
                          {OWNER_KIND_LABELS[ctx.owner_kind]}: {ctx.owner_id}
                        </span>
                      </div>
                      <div className="truncate font-semibold text-slate-900">
                        {ctx.parcel_teryt_id ?? ctx.context_id}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        CRS: <span className="font-mono text-slate-700">{ctx.crs ?? "brak danych"}</span>
                        {" · "}
                        Pobrano: {ctx.fetched_at_utc.slice(0, 19).replace("T", " ")} UTC
                      </div>
                    </div>
                    <NorthCompassRose northAngleDeg={ctx.north_angle_deg} size={68} />
                  </div>

                  <dl className="grid grid-cols-2 gap-x-3 gap-y-1 border-t border-slate-100 pt-2 text-[10px]">
                    <div>
                      <dt className="text-slate-500">Centroid WGS84</dt>
                      <dd className="font-mono text-slate-800 tabular-nums">
                        {ctx.centroid_lat !== null && ctx.centroid_lon !== null
                          ? `${formatPlNumber(ctx.centroid_lat, 5)}, ${formatPlNumber(ctx.centroid_lon, 5)}`
                          : "brak danych"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">Bbox EPSG:2180</dt>
                      <dd className="font-mono text-slate-800 tabular-nums">
                        {ctx.bbox_epsg2180
                          ? ctx.bbox_epsg2180.map((v) => formatPlNumber(v, 1)).join("; ")
                          : "brak danych"}
                      </dd>
                    </div>
                    <div className="col-span-2">
                      <dt className="text-slate-500">Atrybucja</dt>
                      <dd className="text-slate-700">{ctx.attribution_pl}</dd>
                    </div>
                    {ctx.notes && (
                      <div className="col-span-2">
                        <dt className="text-slate-500">Notatki</dt>
                        <dd className="text-slate-700 whitespace-pre-wrap">{ctx.notes}</dd>
                      </div>
                    )}
                  </dl>

                  {isRaster && !failedAssets[ctx.context_id] && (
                    <div className="overflow-hidden rounded border border-slate-200 bg-slate-100">
                      <img
                        src={assetUrl}
                        alt={`Podgląd kontekstu działki ${ctx.parcel_teryt_id ?? ctx.context_id}`}
                        className="max-h-44 w-full object-contain"
                        onError={() =>
                          setFailedAssets((prev) => ({ ...prev, [ctx.context_id]: true }))
                        }
                      />
                    </div>
                  )}
                  {isRaster && failedAssets[ctx.context_id] && (
                    <div className="rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[10px] text-slate-500">
                      Nie udało się wyświetlić podglądu obrazu (plik może być uszkodzony lub usunięty z dysku).
                    </div>
                  )}

                  {/* North angle edit */}
                  <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2 text-[11px]">
                    <Compass className="h-3.5 w-3.5 text-slate-500" />
                    <label htmlFor={`north-${ctx.context_id}`} className="text-slate-600">
                      Kąt N [°]:
                    </label>
                    <Input
                      id={`north-${ctx.context_id}`}
                      className="w-24"
                      placeholder="brak"
                      value={northDrafts[ctx.context_id] ?? ""}
                      disabled={busy}
                      onChange={(e) =>
                        setNorthDrafts((prev) => ({ ...prev, [ctx.context_id]: e.target.value }))
                      }
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => void handleSaveNorthAngle(ctx.context_id)}
                    >
                      Zapisz kąt
                    </Button>
                    {ctx.bbox_epsg2180 && (
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => handleFillOrthoFromBbox(ctx.bbox_epsg2180!)}
                      >
                        Użyj bbox do ortofoto
                      </Button>
                    )}
                    <div className="ml-auto flex items-center gap-1">
                      {ctx.local_asset_path && (
                        <a
                          href={assetUrl}
                          download
                          className="inline-flex h-7 items-center gap-1 rounded border border-slate-300 bg-white px-2 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                        >
                          <Download className="h-3 w-3" />
                          Plik
                        </a>
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label={`Usuń kontekst ${ctx.context_id}`}
                        disabled={busy}
                        onClick={() => void handleDeleteContext(ctx.context_id)}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-red-600" />
                      </Button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
