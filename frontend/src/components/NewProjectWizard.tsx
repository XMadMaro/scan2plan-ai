import {
  AlertTriangle,
  CheckCircle2,
  Crosshair,
  FilePlus2,
  FileUp,
  Hand,
  Hexagon,
  Layers,
  Maximize2,
  Minus,
  PenTool,
  Plus,
  RefreshCw,
  Ruler,
  Smartphone,
  Square,
  Trash2,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { ApiError, scan2planApi } from "@/lib/api";
import {
  EDIT_SOURCE_OPTIONS,
  EDIT_STATUS_OPTIONS,
  SEVERITY_LABELS,
  SOURCE_LABELS,
  STATE_LABELS,
  STATUS_LABELS,
  severityBadgeVariant,
} from "@/lib/labels";
import { formatArea, formatMeters, formatPlNumber, formatVolume, parseDecimalInput } from "@/lib/numbers";
import type {
  ApartmentState,
  ControlMeasurement,
  DraftApartmentPreviewResponse,
  DxfSegmentPreviewDTO,
  MeasurementSource,
  PointUV,
  SessionResponse,
  UnderlayFileSummary,
  UnderlayReference,
  VerificationStatus,
} from "@/types/api";

type WizardMode = "rectangle" | "irregular" | "triangulate" | "underlay";
type CanvasTool = "calibrate_ab" | "control_measure" | "trace_room" | "pan";

interface TracedPoint {
  key: string;
  vertexId: string;
  u: number;
  v: number;
}

interface TracedRoomDraft {
  id: string;
  name: string;
  points: TracedPoint[];
  closed: boolean;
  heightRaw: string;
  heightSource: MeasurementSource;
}

interface NewProjectWizardProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  hasUnsavedSession: boolean;
  onProjectCreated: (session: SessionResponse | null, relativePath: string) => void;
  onOpenCaptureImport?: () => void;
}

const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;
const STATE_OPTIONS: ApartmentState[] = ["observed", "archival", "proposed", "as_built"];

function sanitizeProjectFilename(raw: string): string {
  const cleaned = raw
    .trim()
    .replace(/[^A-Za-z0-9._-]+/g, "_")
    .replace(/^[._]+|[._]+$/g, "");
  if (!cleaned) return "nowy_projekt.json";
  return cleaned.toLowerCase().endsWith(".json") ? cleaned : `${cleaned}.json`;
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

interface RawAptVertex {
  id: string;
  x: number;
  y: number;
}

interface RawAptRoom {
  id: string;
  name: string;
  vertex_ids: string[];
}

function DraftPolygonPreview({ apartment }: { apartment: Record<string, unknown> }) {
  const vertices = (Array.isArray(apartment.vertices) ? apartment.vertices : []) as RawAptVertex[];
  const rooms = (Array.isArray(apartment.rooms) ? apartment.rooms : []) as RawAptRoom[];
  if (vertices.length === 0) {
    return (
      <div className="flex h-48 items-center justify-center rounded border border-dashed border-slate-300 bg-slate-50 text-xs text-slate-500">
        Brak geometrii do wyświetlenia
      </div>
    );
  }

  const vMap = new Map<string, RawAptVertex>();
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const v of vertices) {
    if (typeof v.x !== "number" || typeof v.y !== "number" || !Number.isFinite(v.x) || !Number.isFinite(v.y)) {
      continue;
    }
    vMap.set(v.id, v);
    minX = Math.min(minX, v.x);
    maxX = Math.max(maxX, v.x);
    minY = Math.min(minY, v.y);
    maxY = Math.max(maxY, v.y);
  }
  if (!Number.isFinite(minX)) {
    return (
      <div className="flex h-48 items-center justify-center rounded border border-dashed border-slate-300 bg-slate-50 text-xs text-slate-500">
        Nieprawidłowe współrzędne podglądu
      </div>
    );
  }

  const spanX = Math.max(maxX - minX, 0.5);
  const spanY = Math.max(maxY - minY, 0.5);
  const pad = Math.max(spanX, spanY) * 0.16;
  const vbW = spanX + pad * 2;
  const vbH = spanY + pad * 2;

  // Single Y inversion for SVG presentation (model Y-up -> SVG Y-down)
  const toSvg = (x: number, y: number) => ({
    sx: x - minX + pad,
    sy: maxY - y + pad,
  });

  const strokeW = Math.max(spanX, spanY) * 0.008;
  const dotR = Math.max(spanX, spanY) * 0.016;
  const fontSize = Math.max(spanX, spanY) * 0.042;

  return (
    <svg
      viewBox={`0 0 ${vbW} ${vbH}`}
      className="h-48 w-full rounded border border-slate-300 bg-white"
      role="img"
      aria-label="Podgląd geometrii szkicu"
      data-testid="wizard-draft-preview-svg"
    >
      {rooms.map((room) => {
        const pts = room.vertex_ids
          .map((id) => vMap.get(id))
          .filter((v): v is RawAptVertex => Boolean(v))
          .map((v) => toSvg(v.x, v.y));
        if (pts.length < 3) return null;
        const pointsStr = pts.map((p) => `${p.sx},${p.sy}`).join(" ");
        const cx = pts.reduce((sum, p) => sum + p.sx, 0) / pts.length;
        const cy = pts.reduce((sum, p) => sum + p.sy, 0) / pts.length;
        return (
          <g key={room.id}>
            <polygon
              points={pointsStr}
              fill="#dbeafe"
              fillOpacity={0.55}
              stroke="#0f172a"
              strokeWidth={strokeW}
              strokeLinejoin="round"
            />
            <text
              x={cx}
              y={cy}
              textAnchor="middle"
              dominantBaseline="middle"
              fontSize={fontSize}
              fill="#0f172a"
              fontWeight={600}
            >
              {room.name}
            </text>
          </g>
        );
      })}
      {vertices.map((v) => {
        const pt = vMap.get(v.id);
        if (!pt) return null;
        const { sx, sy } = toSvg(pt.x, pt.y);
        return (
          <g key={v.id}>
            <circle cx={sx} cy={sy} r={dotR} fill="#2563eb" stroke="#ffffff" strokeWidth={strokeW * 0.6} />
            <text
              x={sx + dotR * 1.4}
              y={sy - dotR * 1.1}
              fontSize={fontSize * 0.8}
              fill="#334155"
            >
              {v.id}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

interface UnderlayCanvasProps {
  underlay: UnderlayReference;
  previewImagePath: string | null;
  dxfSegments: DxfSegmentPreviewDTO[];
  tool: CanvasTool;
  opacity: number;
  pointA: PointUV | null;
  pointB: PointUV | null;
  pendingControlA: PointUV | null;
  controls: ControlMeasurement[];
  rooms: TracedRoomDraft[];
  activeRoomId: string;
  snapVertices: boolean;
  snapDxfEndpoints: boolean;
  snapGrid: boolean;
  onCanvasClickUV: (pt: PointUV, snappedExistingVertexId: string | null) => void;
}

function UnderlayTraceCanvas({
  underlay,
  previewImagePath,
  dxfSegments,
  tool,
  opacity,
  pointA,
  pointB,
  pendingControlA,
  controls,
  rooms,
  activeRoomId,
  snapVertices,
  snapDxfEndpoints,
  snapGrid,
  onCanvasClickUV,
}: UnderlayCanvasProps) {
  const svgRef = React.useRef<SVGSVGElement | null>(null);
  const isDxf = underlay.source_format === "dxf";

  // Compute native base bounds in underlay SVG space (DXF flips V once on display and back on click)
  const bounds = React.useMemo(() => {
    if (isDxf && dxfSegments.length > 0) {
      let minU = Infinity;
      let maxU = -Infinity;
      let minV = Infinity;
      let maxV = -Infinity;
      for (const s of dxfSegments) {
        minU = Math.min(minU, s.start.u, s.end.u);
        maxU = Math.max(maxU, s.start.u, s.end.u);
        minV = Math.min(minV, s.start.v, s.end.v);
        maxV = Math.max(maxV, s.start.v, s.end.v);
      }
      const w = Math.max(maxU - minU, 1);
      const h = Math.max(maxV - minV, 1);
      const pad = Math.max(w, h) * 0.08;
      return { minU: minU - pad, maxV: maxV + pad, width: w + pad * 2, height: h + pad * 2 };
    }
    return {
      minU: 0,
      maxV: Math.max(underlay.height_units, 1),
      width: Math.max(underlay.width_units, 1),
      height: Math.max(underlay.height_units, 1),
    };
  }, [isDxf, dxfSegments, underlay.width_units, underlay.height_units]);

  const [view, setView] = React.useState({ x: 0, y: 0, w: bounds.width, h: bounds.height });
  const dragRef = React.useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  const [cursorUV, setCursorUV] = React.useState<PointUV | null>(null);

  React.useEffect(() => {
    setView({ x: 0, y: 0, w: bounds.width, h: bounds.height });
  }, [underlay.id, underlay.source_sha256, bounds.width, bounds.height]);

  const uvToSvg = React.useCallback(
    (pt: PointUV) => ({
      sx: isDxf ? pt.u - bounds.minU : pt.u,
      sy: isDxf ? bounds.maxV - pt.v : pt.v,
    }),
    [isDxf, bounds.minU, bounds.maxV],
  );

  const svgToUv = React.useCallback(
    (sx: number, sy: number): PointUV => ({
      u: isDxf ? sx + bounds.minU : sx,
      v: isDxf ? bounds.maxV - sy : sy,
    }),
    [isDxf, bounds.minU, bounds.maxV],
  );

  const clientToSvg = (clientX: number, clientY: number): { sx: number; sy: number } | null => {
    const svg = svgRef.current;
    if (!svg) return null;
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    // Preserve aspect ratio mapping matching default viewBox xMidYMid meet
    const scaleX = view.w / rect.width;
    const scaleY = view.h / rect.height;
    const scale = Math.max(scaleX, scaleY);
    const renderedW = rect.width * scale;
    const renderedH = rect.height * scale;
    const offsetX = (renderedW - view.w) / 2;
    const offsetY = (renderedH - view.h) / 2;
    return {
      sx: view.x - offsetX + (clientX - rect.left) * scale,
      sy: view.y - offsetY + (clientY - rect.top) * scale,
    };
  };

  const applyOptionalSnap = (raw: PointUV): { pt: PointUV; vertexId: string | null } => {
    // Explicit presentation-space snap ONLY when user toggled checkboxes ON (default OFF).
    const threshold = Math.max(view.w, view.h) * 0.02;
    if (snapVertices) {
      let bestDist = threshold;
      let best: { pt: PointUV; vertexId: string } | null = null;
      for (const room of rooms) {
        for (const p of room.points) {
          const d = Math.hypot(p.u - raw.u, p.v - raw.v);
          if (d <= bestDist) {
            bestDist = d;
            best = { pt: { u: p.u, v: p.v }, vertexId: p.vertexId };
          }
        }
      }
      if (best) return best;
    }
    if (snapDxfEndpoints && isDxf && dxfSegments.length > 0) {
      let bestDist = threshold;
      let bestPt: PointUV | null = null;
      for (const seg of dxfSegments) {
        for (const cand of [seg.start, seg.end]) {
          const d = Math.hypot(cand.u - raw.u, cand.v - raw.v);
          if (d <= bestDist) {
            bestDist = d;
            bestPt = cand;
          }
        }
      }
      if (bestPt) return { pt: bestPt, vertexId: null };
    }
    if (snapGrid) {
      const step = isDxf ? 50 : 10;
      return {
        pt: { u: Math.round(raw.u / step) * step, v: Math.round(raw.v / step) * step },
        vertexId: null,
      };
    }
    return { pt: raw, vertexId: null };
  };

  const zoomAt = (factor: number) => {
    setView((prev) => {
      const nextW = Math.min(Math.max(prev.w * factor, bounds.width * 0.05), bounds.width * 4);
      const nextH = Math.min(Math.max(prev.h * factor, bounds.height * 0.05), bounds.height * 4);
      return {
        x: prev.x + (prev.w - nextW) / 2,
        y: prev.y + (prev.h - nextH) / 2,
        w: nextW,
        h: nextH,
      };
    });
  };

  const handleWheel = (e: React.WheelEvent<SVGSVGElement>) => {
    e.preventDefault();
    const factor = e.deltaY > 0 ? 1.18 : 0.85;
    const svgPt = clientToSvg(e.clientX, e.clientY);
    if (!svgPt) {
      zoomAt(factor);
      return;
    }
    setView((prev) => {
      const nextW = Math.min(Math.max(prev.w * factor, bounds.width * 0.05), bounds.width * 4);
      const nextH = Math.min(Math.max(prev.h * factor, bounds.height * 0.05), bounds.height * 4);
      const ratioX = (svgPt.sx - prev.x) / prev.w;
      const ratioY = (svgPt.sy - prev.y) / prev.h;
      return {
        x: svgPt.sx - ratioX * nextW,
        y: svgPt.sy - ratioY * nextH,
        w: nextW,
        h: nextH,
      };
    });
  };

  const handlePointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    if (tool === "pan" || e.button === 1 || e.button === 2) {
      dragRef.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
      if (typeof e.currentTarget.setPointerCapture === "function") {
        e.currentTarget.setPointerCapture(e.pointerId);
      }
    }
  };

  const handlePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    if (drag && svgRef.current) {
      const rect = svgRef.current.getBoundingClientRect();
      const rectW = Math.max(rect.width, 1);
      const rectH = Math.max(rect.height, 1);
      const cx = e.clientX;
      const cy = e.clientY;
      setView((prev) => {
        const scale = Math.max(prev.w / rectW, prev.h / rectH);
        return {
          ...prev,
          x: drag.vx - (cx - drag.x) * scale,
          y: drag.vy - (cy - drag.y) * scale,
        };
      });
      return;
    }
    const spt = clientToSvg(e.clientX, e.clientY);
    if (spt) setCursorUV(svgToUv(spt.sx, spt.sy));
  };

  const handlePointerUp = () => {
    dragRef.current = null;
  };

  const handleClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if (tool === "pan" || dragRef.current) return;
    const spt = clientToSvg(e.clientX, e.clientY);
    if (!spt) return;
    const rawUv = svgToUv(spt.sx, spt.sy);
    const snapped = applyOptionalSnap(rawUv);
    onCanvasClickUV(snapped.pt, snapped.vertexId);
  };

  const unitScale = Math.max(view.w, view.h);
  const strokeThin = unitScale * 0.0022;
  const markerR = unitScale * 0.009;
  const labelFs = unitScale * 0.022;

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px]">
        <span className="font-mono text-slate-600 tabular-nums">
          {cursorUV
            ? `u=${formatPlNumber(cursorUV.u, isDxf ? 1 : 0)}, v=${formatPlNumber(cursorUV.v, isDxf ? 1 : 0)}`
            : isDxf
              ? "Jednostki DXF"
              : `${Math.round(underlay.width_units)}×${Math.round(underlay.height_units)} px`}
        </span>
        <div className="flex items-center gap-1">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => zoomAt(0.8)}
            title="Powiększ"
            aria-label="Powiększ podkład"
          >
            <ZoomIn className="h-3 w-3" />
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => zoomAt(1.25)}
            title="Pomniejsz"
            aria-label="Pomniejsz podkład"
          >
            <ZoomOut className="h-3 w-3" />
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setView({ x: 0, y: 0, w: bounds.width, h: bounds.height })}
            title="Dopasuj podkład"
            aria-label="Dopasuj podkład"
          >
            <Maximize2 className="h-3 w-3" />
          </Button>
        </div>
      </div>

      <svg
        ref={svgRef}
        viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
        className={`h-[340px] w-full select-none rounded border border-slate-300 bg-slate-100 ${
          tool === "pan" ? "cursor-grab active:cursor-grabbing" : "cursor-crosshair"
        }`}
        onWheel={handleWheel}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onPointerLeave={handlePointerUp}
        onClick={handleClick}
        onContextMenu={(e) => e.preventDefault()}
        data-testid="underlay-trace-canvas"
      >
        <rect x={0} y={0} width={bounds.width} height={bounds.height} fill="#ffffff" />

        {!isDxf && previewImagePath && (
          <image
            href={scan2planApi.underlayPreviewUrl(previewImagePath, underlay.source_sha256.slice(0, 8))}
            x={0}
            y={0}
            width={underlay.width_units}
            height={underlay.height_units}
            opacity={opacity}
            preserveAspectRatio="none"
          />
        )}

        {isDxf && (
          <g opacity={opacity} stroke="#475569" strokeWidth={strokeThin * 0.9}>
            {dxfSegments.map((seg, idx) => {
              const a = uvToSvg(seg.start);
              const b = uvToSvg(seg.end);
              return <line key={idx} x1={a.sx} y1={a.sy} x2={b.sx} y2={b.sy} />;
            })}
          </g>
        )}

        {/* Control measurement segments */}
        {controls.map((cm) => {
          const a = uvToSvg(cm.point_a);
          const b = uvToSvg(cm.point_b);
          return (
            <g key={cm.id}>
              <line
                x1={a.sx}
                y1={a.sy}
                x2={b.sx}
                y2={b.sy}
                stroke="#0891b2"
                strokeWidth={strokeThin * 1.4}
                strokeDasharray={`${unitScale * 0.01} ${unitScale * 0.006}`}
              />
              <circle cx={a.sx} cy={a.sy} r={markerR * 0.7} fill="#0891b2" />
              <circle cx={b.sx} cy={b.sy} r={markerR * 0.7} fill="#0891b2" />
            </g>
          );
        })}

        {pendingControlA && (() => {
          const a = uvToSvg(pendingControlA);
          return <circle cx={a.sx} cy={a.sy} r={markerR} fill="#06b6d4" stroke="#ffffff" strokeWidth={strokeThin} />;
        })()}

        {/* Calibration line A -> B */}
        {pointA && pointB && (() => {
          const a = uvToSvg(pointA);
          const b = uvToSvg(pointB);
          return (
            <line
              x1={a.sx}
              y1={a.sy}
              x2={b.sx}
              y2={b.sy}
              stroke="#d97706"
              strokeWidth={strokeThin * 1.8}
            />
          );
        })()}
        {pointA && (() => {
          const a = uvToSvg(pointA);
          return (
            <g>
              <circle cx={a.sx} cy={a.sy} r={markerR} fill="#d97706" stroke="#ffffff" strokeWidth={strokeThin} />
              <text x={a.sx + markerR * 1.3} y={a.sy - markerR * 0.8} fontSize={labelFs} fill="#92400e" fontWeight={700}>
                A
              </text>
            </g>
          );
        })()}
        {pointB && (() => {
          const b = uvToSvg(pointB);
          return (
            <g>
              <circle cx={b.sx} cy={b.sy} r={markerR} fill="#d97706" stroke="#ffffff" strokeWidth={strokeThin} />
              <text x={b.sx + markerR * 1.3} y={b.sy - markerR * 0.8} fontSize={labelFs} fill="#92400e" fontWeight={700}>
                B
              </text>
            </g>
          );
        })()}

        {/* Traced room polygons */}
        {rooms.map((room) => {
          const active = room.id === activeRoomId;
          const pts = room.points.map((p) => uvToSvg(p));
          if (pts.length === 0) return null;
          const ptsAttr = pts.map((p) => `${p.sx},${p.sy}`).join(" ");
          return (
            <g key={room.id}>
              {room.closed && pts.length >= 3 ? (
                <polygon
                  points={ptsAttr}
                  fill={active ? "#3b82f6" : "#64748b"}
                  fillOpacity={active ? 0.22 : 0.14}
                  stroke={active ? "#1d4ed8" : "#334155"}
                  strokeWidth={strokeThin * 1.6}
                />
              ) : (
                <polyline
                  points={ptsAttr}
                  fill="none"
                  stroke={active ? "#1d4ed8" : "#334155"}
                  strokeWidth={strokeThin * 1.6}
                />
              )}
              {room.points.map((p, idx) => {
                const sp = pts[idx];
                if (!sp) return null;
                return (
                  <g key={p.key}>
                    <circle
                      cx={sp.sx}
                      cy={sp.sy}
                      r={markerR * 0.85}
                      fill={active ? "#1d4ed8" : "#475569"}
                      stroke="#ffffff"
                      strokeWidth={strokeThin * 0.7}
                    />
                    <text
                      x={sp.sx + markerR * 1.1}
                      y={sp.sy - markerR * 0.8}
                      fontSize={labelFs * 0.75}
                      fill="#1e293b"
                      fontWeight={600}
                    >
                      {p.vertexId}
                    </text>
                  </g>
                );
              })}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export function NewProjectWizard({
  open,
  onOpenChange,
  hasUnsavedSession,
  onProjectCreated,
  onOpenCaptureImport,
}: NewProjectWizardProps) {
  const [mode, setMode] = React.useState<WizardMode>("rectangle");
  const [projectId, setProjectId] = React.useState("PRJ-001");
  const [apartmentName, setApartmentName] = React.useState("Nowa inwentaryzacja");
  const [filename, setFilename] = React.useState("nowy_projekt.json");
  const [overwrite, setOverwrite] = React.useState(false);
  const [confirmDiscardDirty, setConfirmDiscardDirty] = React.useState(false);

  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [rawPreview, setPreview] = React.useState<DraftApartmentPreviewResponse | null>(null);
  const [previewSig, setPreviewSig] = React.useState<string | null>(null);
  const busyRef = React.useRef(false);

  // Mode 1: Rectangle
  const [rectRoomName, setRectRoomName] = React.useState("Salon");
  const [rectWidth, setRectWidth] = React.useState("4,00");
  const [rectLength, setRectLength] = React.useState("3,00");
  const [rectHeight, setRectHeight] = React.useState("");
  const [rectSource, setRectSource] = React.useState<MeasurementSource>("manual_measurement");
  const [rectStatus, setRectStatus] = React.useState<VerificationStatus>("unverified");
  const [rectState, setRectState] = React.useState<ApartmentState>("observed");

  // Mode 2: Irregular polygon
  const [irrRoomName, setIrrRoomName] = React.useState("Pokój");
  const [irrHeight, setIrrHeight] = React.useState("");
  const [irrSource, setIrrSource] = React.useState<MeasurementSource>("manual_measurement");
  const [irrStatus, setIrrStatus] = React.useState<VerificationStatus>("unverified");
  const [irrState, setIrrState] = React.useState<ApartmentState>("observed");
  const [irrVertices, setIrrVertices] = React.useState<Array<{ x: string; y: string }>>([
    { x: "0", y: "0" },
    { x: "4,5", y: "0" },
    { x: "4,5", y: "3,2" },
    { x: "0", y: "3,2" },
  ]);

  // Mode 3: Rangefinder triangulation
  const [triRoomName, setTriRoomName] = React.useState("Pokój z dalmierza");
  const [triHeight, setTriHeight] = React.useState("");
  const [triTolerance, setTriTolerance] = React.useState("0,01");
  const [triSource, setTriSource] = React.useState<MeasurementSource>("laser_measurement");
  const [triSides, setTriSides] = React.useState<string[]>(["4,5", "3,2", "4,5", "3,2"]);
  const [triDiagonals, setTriDiagonals] = React.useState<Array<{ from: string; to: string; len: string }>>([
    { from: "0", to: "2", len: "5,52" },
  ]);
  const [triOrientations, setTriOrientations] = React.useState("");

  // Mode 4: Archival underlay import, calibration & tracing
  const [wsUnderlays, setWsUnderlays] = React.useState<UnderlayFileSummary[]>([]);
  const [selectedWsUnderlay, setSelectedWsUnderlay] = React.useState("");
  const [pdfPage, setPdfPage] = React.useState("1");
  const [pdfDpi, setPdfDpi] = React.useState("150");
  const [dxfUnits, setDxfUnits] = React.useState("");
  const [dxfLayer, setDxfLayer] = React.useState("");
  const [underlay, setUnderlay] = React.useState<UnderlayReference | null>(null);
  const [previewImagePath, setPreviewImagePath] = React.useState<string | null>(null);
  const [dxfSegments, setDxfSegments] = React.useState<DxfSegmentPreviewDTO[]>([]);
  const [dxfTruncated, setDxfTruncated] = React.useState(false);

  const [canvasTool, setCanvasTool] = React.useState<CanvasTool>("calibrate_ab");
  const [opacity, setOpacity] = React.useState(0.75);
  const [snapVertices, setSnapVertices] = React.useState(false); // strictly default OFF
  const [snapDxfEndpoints, setSnapDxfEndpoints] = React.useState(false); // strictly default OFF
  const [snapGrid, setSnapGrid] = React.useState(false); // strictly default OFF

  const [calPointA, setCalPointA] = React.useState<PointUV | null>(null);
  const [calPointB, setCalPointB] = React.useState<PointUV | null>(null);
  const [calNextPoint, setCalNextPoint] = React.useState<"A" | "B">("A");
  const [calDistance, setCalDistance] = React.useState("");
  const [calSource, setCalSource] = React.useState<MeasurementSource>("manual_measurement");
  const [calStatus, setCalStatus] = React.useState<VerificationStatus>("unverified");
  const [calAlignHoriz, setCalAlignHoriz] = React.useState(false);
  const [calRotation, setCalRotation] = React.useState("0");
  const [calTolerance, setCalTolerance] = React.useState("0,02");

  const [pendingControlA, setPendingControlA] = React.useState<PointUV | null>(null);
  const [controlDraftLen, setControlDraftLen] = React.useState("");
  const [controlDraftLabel, setControlDraftLabel] = React.useState("Pomiar kontrolny");
  const [controls, setControls] = React.useState<ControlMeasurement[]>([]);

  const [tracedRooms, setTracedRooms] = React.useState<TracedRoomDraft[]>([
    {
      id: "room_001",
      name: "Pokój 1",
      points: [],
      closed: false,
      heightRaw: "",
      heightSource: "manual_measurement",
    },
  ]);
  const [activeRoomId, setActiveRoomId] = React.useState("room_001");
  const vertexSeqRef = React.useRef(1);
  const roomSeqRef = React.useRef(2);
  const controlSeqRef = React.useRef(1);

  // Input signature: a preview is valid ONLY for the exact inputs it was computed from.
  // Any later edit (or mode switch, or late async response from another mode) invalidates it.
  const currentSig = JSON.stringify({
    mode,
    projectId,
    apartmentName,
    rect: [rectRoomName, rectWidth, rectLength, rectHeight, rectSource, rectStatus, rectState],
    irr: [irrRoomName, irrHeight, irrSource, irrStatus, irrState, irrVertices],
    tri: [triRoomName, triHeight, triTolerance, triSource, triSides, triDiagonals, triOrientations],
    ul: underlay
      ? { id: underlay.id, sha: underlay.source_sha256, cal: underlay.calibration }
      : null,
    rooms: tracedRooms.map((r) => ({
      id: r.id,
      name: r.name,
      points: r.points.map((p) => [p.vertexId, p.u, p.v]),
      closed: r.closed,
      h: r.heightRaw,
      hs: r.heightSource,
    })),
  });
  const sigRef = React.useRef(currentSig);
  sigRef.current = currentSig;
  const reqSigRef = React.useRef(currentSig);
  const preview = rawPreview && previewSig === currentSig ? rawPreview : null;

  const setBusySync = (val: boolean) => {
    if (val) reqSigRef.current = sigRef.current;
    busyRef.current = val;
    setBusy(val);
  };

  const commitPreview = (res: DraftApartmentPreviewResponse) => {
    setPreview(res);
    setPreviewSig(reqSigRef.current);
  };

  const refreshUnderlays = React.useCallback(async () => {
    try {
      const res = await scan2planApi.listUnderlays();
      setWsUnderlays(res.underlays);
      setSelectedWsUnderlay((prev) => prev || res.underlays[0]?.relative_path || "");
    } catch {
      // Non-fatal; user can still upload local file or retry
    }
  }, []);

  React.useEffect(() => {
    if (!open) return;
    setError(null);
    setConfirmDiscardDirty(false);
    setPreview(null);
    setPreviewSig(null);
    setOverwrite(false);
    void refreshUnderlays();
  }, [open, refreshUnderlays]);

  React.useEffect(() => {
    if (!open || busy) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onOpenChange(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, busy, onOpenChange]);

  const showApiError = (err: unknown) => {
    if (err instanceof ApiError) {
      setError(`${err.message} [${err.code}]`);
    } else if (err instanceof Error) {
      setError(err.message);
    } else {
      setError("Wystąpił nieoczekiwany błąd.");
    }
  };

  const switchMode = (next: WizardMode) => {
    if (busyRef.current) return;
    setMode(next);
    setPreview(null);
    setError(null);
  };

  const parseOptionalPositive = (raw: string, label: string): number | null | "error" => {
    if (!raw.trim()) return null;
    const val = parseDecimalInput(raw);
    if (val === null || val <= 0) {
      setError(`Pole „${label}” musi być dodatnią liczbą (użyj przecinka lub kropki) lub pozostać puste.`);
      return "error";
    }
    return val;
  };

  const handlePreviewRectangle = async () => {
    if (busyRef.current) return;
    setError(null);
    const w = parseDecimalInput(rectWidth);
    const l = parseDecimalInput(rectLength);
    if (w === null || w <= 0 || l === null || l <= 0) {
      setError("Szerokość i długość muszą być dodatnimi liczbami.");
      return;
    }
    const h = parseOptionalPositive(rectHeight, "Wysokość");
    if (h === "error") return;
    if (!projectId.trim() || !apartmentName.trim() || !rectRoomName.trim()) {
      setError("Uzupełnij identyfikator projektu, nazwę projektu i nazwę pomieszczenia.");
      return;
    }
    setBusySync(true);
    try {
      const res = await scan2planApi.previewRectangleDraft({
        project_id: projectId.trim(),
        apartment_name: apartmentName.trim(),
        room_id: "room_001",
        room_name: rectRoomName.trim(),
        width_m: w,
        length_m: l,
        height_m: h,
        source: rectSource,
        status: rectStatus,
        state: rectState,
      });
      commitPreview(res);
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const handlePreviewIrregular = async () => {
    if (busyRef.current) return;
    setError(null);
    const pts: Array<{ x: number; y: number }> = [];
    for (let i = 0; i < irrVertices.length; i++) {
      const row = irrVertices[i];
      if (!row) continue;
      const px = parseDecimalInput(row.x);
      const py = parseDecimalInput(row.y);
      if (px === null || py === null) {
        setError(`Narożnik v${i + 1}: podaj poprawne współrzędne liczbowe X i Y.`);
        return;
      }
      pts.push({ x: px, y: py });
    }
    if (pts.length < 3) {
      setError("Pomieszczenie nieregularne wymaga co najmniej 3 narożników.");
      return;
    }
    const h = parseOptionalPositive(irrHeight, "Wysokość");
    if (h === "error") return;
    if (!projectId.trim() || !apartmentName.trim() || !irrRoomName.trim()) {
      setError("Uzupełnij identyfikator projektu, nazwę projektu i nazwę pomieszczenia.");
      return;
    }
    setBusySync(true);
    try {
      const res = await scan2planApi.previewIrregularDraft({
        project_id: projectId.trim(),
        apartment_name: apartmentName.trim(),
        room_id: "room_001",
        room_name: irrRoomName.trim(),
        vertices: pts,
        height_m: h,
        source: irrSource,
        status: irrStatus,
        state: irrState,
      });
      commitPreview(res);
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const loadTriExample83 = () => {
    setProjectId("DEMO-TRI-006");
    setApartmentName("Pomiar dalmierzem – pokój w kamienicy (kąt 83°)");
    setTriRoomName("Pokój z dalmierza (83°)");
    setFilename("kamienica_83.json");
    setTriHeight("3,10");
    setTriTolerance("0,01");
    setTriSource("laser_measurement");
    setTriSides(["4,5", "3,070016", "4,461802", "3,2"]);
    setTriDiagonals([
      { from: "0", to: "2", len: "5,729311" },
      { from: "1", to: "3", len: "5,194243" },
    ]);
    setTriOrientations("");
    setPreview(null);
    setError(null);
  };

  const handlePreviewTriangulate = async () => {
    if (busyRef.current) return;
    setError(null);
    const sides: number[] = [];
    for (let i = 0; i < triSides.length; i++) {
      const rawSide = triSides[i];
      if (rawSide === undefined) continue;
      const val = parseDecimalInput(rawSide);
      if (val === null || val <= 0) {
        setError(`Bok ${i + 1}: podaj dodatnią długość w metrach.`);
        return;
      }
      sides.push(val);
    }
    if (sides.length < 3) {
      setError("Triangulacja wymaga co najmniej 3 boków.");
      return;
    }
    const diagonals: Array<{ from_vertex_index: number; to_vertex_index: number; length_m: number }> = [];
    for (let i = 0; i < triDiagonals.length; i++) {
      const d = triDiagonals[i];
      if (!d || !d.len.trim()) continue;
      const fromIdx = Number.parseInt(d.from, 10);
      const toIdx = Number.parseInt(d.to, 10);
      const lenVal = parseDecimalInput(d.len);
      if (!Number.isInteger(fromIdx) || !Number.isInteger(toIdx) || fromIdx < 0 || toIdx < 0 || lenVal === null || lenVal <= 0) {
        setError(`Przekątna ${i + 1}: podaj poprawne indeksy narożników (od 0) i dodatnią długość.`);
        return;
      }
      diagonals.push({ from_vertex_index: fromIdx, to_vertex_index: toIdx, length_m: lenVal });
    }
    const tol = parseDecimalInput(triTolerance);
    if (tol === null || tol <= 0) {
      setError("Tolerancja kontrolna musi być dodatnią liczbą (np. 0,01).");
      return;
    }
    const h = parseOptionalPositive(triHeight, "Wysokość");
    if (h === "error") return;
    let orientations: number[] | null = null;
    if (triOrientations.trim()) {
      const parts = triOrientations.split(/[,;\s]+/).filter(Boolean);
      const parsed: number[] = [];
      for (const p of parts) {
        if (p !== "1" && p !== "+1" && p !== "-1") {
          setError("Orientacje trójkątów mogą zawierać wyłącznie wartości 1 lub -1.");
          return;
        }
        parsed.push(p === "-1" ? -1 : 1);
      }
      orientations = parsed;
    }

    setBusySync(true);
    try {
      const res = await scan2planApi.previewTriangulateDraft({
        project_id: projectId.trim() || "TRI-001",
        apartment_name: apartmentName.trim() || "Pomiar z dalmierza",
        room_id: "room_001",
        room_name: triRoomName.trim() || "Pomieszczenie",
        side_lengths_m: sides,
        diagonals,
        triangle_orientations: orientations,
        height_m: h,
        source: triSource,
        check_tolerance_m: tol,
      });
      commitPreview(res);
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const resetTracingAfterImport = (imp: {
    underlay: UnderlayReference;
    preview_image_path: string | null;
    dxf_segments: DxfSegmentPreviewDTO[];
    dxf_segments_truncated: boolean;
  }) => {
    setUnderlay(imp.underlay);
    setPreviewImagePath(imp.preview_image_path);
    setDxfSegments(imp.dxf_segments);
    setDxfTruncated(imp.dxf_segments_truncated);
    setCalPointA(imp.underlay.calibration?.reference_point_a ?? null);
    setCalPointB(imp.underlay.calibration?.reference_point_b ?? null);
    setCalNextPoint("A");
    setPendingControlA(null);
    setControls([]);
    setTracedRooms([
      {
        id: "room_001",
        name: "Pokój 1",
        points: [],
        closed: false,
        heightRaw: "",
        heightSource: "manual_measurement",
      },
    ]);
    setActiveRoomId("room_001");
    vertexSeqRef.current = 1;
    roomSeqRef.current = 2;
    controlSeqRef.current = 1;
    setCalStatus("unverified");
    setPreview(null);
    setCanvasTool(imp.underlay.calibration ? "trace_room" : "calibrate_ab");
  };

  const handleImportFromWorkspace = async () => {
    if (busyRef.current || !selectedWsUnderlay) return;
    setError(null);
    const pageNum = Number.parseInt(pdfPage, 10);
    const dpiVal = parseDecimalInput(pdfDpi);
    if (!Number.isInteger(pageNum) || pageNum < 1) {
      setError("Numer strony PDF musi być liczbą całkowitą >= 1.");
      return;
    }
    if (dpiVal === null || dpiVal < 72 || dpiVal > 600) {
      setError("DPI PDF musi mieścić się w zakresie 72–600.");
      return;
    }
    setBusySync(true);
    try {
      const imp = await scan2planApi.importUnderlay({
        relative_path: selectedWsUnderlay,
        pdf_page: pageNum,
        pdf_dpi: dpiVal,
        dxf_units: dxfUnits.trim() || null,
        dxf_layer: dxfLayer.trim() || null,
      });
      resetTracingAfterImport(imp);
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const handleUploadLocalFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || busyRef.current) return;
    setError(null);
    if (file.name.toLowerCase().endsWith(".dwg")) {
      setError("Format DWG nie jest obsługiwany. Wyeksportuj rysunek do formatu DXF (R2010+) lub PDF.");
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      setError("Plik przekracza maksymalny limit rozmiaru 25 MB.");
      return;
    }
    const pageNum = Number.parseInt(pdfPage, 10);
    const dpiVal = parseDecimalInput(pdfDpi);
    if (!Number.isInteger(pageNum) || pageNum < 1 || dpiVal === null || dpiVal < 72 || dpiVal > 600) {
      setError("Sprawdź numer strony PDF (>= 1) i DPI (72–600).");
      return;
    }
    setBusySync(true);
    try {
      const b64 = await readFileAsRawBase64(file);
      const imp = await scan2planApi.importUnderlay({
        filename: file.name,
        data_base64: b64,
        pdf_page: pageNum,
        pdf_dpi: dpiVal,
        dxf_units: dxfUnits.trim() || null,
        dxf_layer: dxfLayer.trim() || null,
      });
      resetTracingAfterImport(imp);
      void refreshUnderlays();
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const handleCanvasClickUV = (pt: PointUV, snappedVertexId: string | null) => {
    setError(null);
    if (canvasTool === "calibrate_ab") {
      if (calNextPoint === "A") {
        setCalPointA(pt);
        setCalNextPoint("B");
      } else {
        setCalPointB(pt);
        setCalNextPoint("A");
      }
      return;
    }
    if (canvasTool === "control_measure") {
      if (!pendingControlA) {
        setPendingControlA(pt);
      } else {
        const expected = parseDecimalInput(controlDraftLen);
        if (expected === null || expected <= 0) {
          setError("Wpisz najpierw rzeczywistą długość pomiaru kontrolnego [m] przed kliknięciem drugiego punktu.");
          return;
        }
        const nextId = `ctrl_${controlSeqRef.current++}`;
        setControls((prev) => [
          ...prev,
          {
            id: nextId,
            label: controlDraftLabel.trim() || `Pomiar ${nextId.slice(5)}`,
            point_a: pendingControlA,
            point_b: pt,
            expected_distance_m: expected,
            source: "manual_measurement",
            status: "unverified",
          },
        ]);
        setPendingControlA(null);
      }
      return;
    }
    if (canvasTool === "trace_room") {
      let dupError: string | null = null;
      setTracedRooms((prev) =>
        prev.map((r) => {
          if (r.id !== activeRoomId || r.closed) return r;
          if (snappedVertexId !== null) {
            const first = r.points[0];
            if (first && r.points.length >= 3 && snappedVertexId === first.vertexId) {
              // Clicking the first corner closes the outline (natural CAD gesture).
              return { ...r, closed: true };
            }
            if (r.points.some((p) => p.vertexId === snappedVertexId)) {
              dupError = `Narożnik ${snappedVertexId} jest już częścią tego obrysu. Wskaż inny punkt lub kliknij pierwszy narożnik, aby zamknąć pokój.`;
              return r;
            }
          }
          const vId = snappedVertexId ?? `v${vertexSeqRef.current++}`;
          const key = `${r.id}_${r.points.length}_${vId}`;
          return { ...r, points: [...r.points, { key, vertexId: vId, u: pt.u, v: pt.v }] };
        }),
      );
      if (dupError !== null) setError(dupError);
    }
  };

  const handleCalibrateUnderlay = async () => {
    if (busyRef.current || !underlay) return;
    setError(null);
    if (!calPointA || !calPointB) {
      setError("Wskaż na podkładzie punkty A i B przed kalibracją.");
      return;
    }
    const dist = parseDecimalInput(calDistance);
    const tol = parseDecimalInput(calTolerance);
    const rot = parseDecimalInput(calRotation);
    if (dist === null || dist <= 0) {
      setError("Podaj dodatnią rzeczywistą długość odcinka referencyjnego A–B [m].");
      return;
    }
    if (tol === null || tol <= 0) {
      setError("Tolerancja kalibracji musi być dodatnią liczbą [m].");
      return;
    }
    if (rot === null) {
      setError("Kąt obrotu musi być poprawną liczbą stopni.");
      return;
    }
    setBusySync(true);
    try {
      const res = await scan2planApi.calibrateUnderlay({
        underlay,
        point_a: calPointA,
        point_b: calPointB,
        known_distance_m: dist,
        known_distance_source: calSource,
        known_distance_status: calStatus,
        align_horizontal: calAlignHoriz,
        rotation_deg: rot,
        tolerance_m: tol,
        control_measurements: controls,
      });
      setUnderlay(res.underlay);
      setPreview(null);
      setCanvasTool("trace_room");
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const handlePreviewVectorize = async () => {
    if (busyRef.current || !underlay) return;
    setError(null);
    if (!underlay.calibration) {
      setError("Skalibruj najpierw podkład (2 punkty A/B + rzeczywista długość).");
      return;
    }
    const closedRooms = tracedRooms.filter((r) => r.closed && r.points.length >= 3);
    if (closedRooms.length === 0) {
      setError("Obrysuj co najmniej jedno pomieszczenie (min. 3 narożniki) i kliknij „Zamknij pokój”.");
      return;
    }

    // Deduplicate shared vertex IDs when user snapped to an existing corner
    const vertexMap = new Map<string, { id: string; u: number; v: number }>();
    const segments: Array<{ id: string; start_vertex_id: string; end_vertex_id: string }> = [];
    const segKeys = new Set<string>();
    const roomsPayload: Array<{
      id: string;
      name: string;
      vertex_ids: string[];
      height_m: number | null;
      height_source: MeasurementSource | null;
    }> = [];

    for (const room of closedRooms) {
      const hVal = parseOptionalPositive(room.heightRaw, `Wysokość (${room.name})`);
      if (hVal === "error") return;
      const vIds = room.points.map((p) => {
        if (!vertexMap.has(p.vertexId)) {
          vertexMap.set(p.vertexId, { id: p.vertexId, u: p.u, v: p.v });
        }
        return p.vertexId;
      });
      for (let i = 0; i < vIds.length; i++) {
        const a = vIds[i];
        const b = vIds[(i + 1) % vIds.length];
        if (!a || !b || a === b) continue;
        const undirectedKey = a < b ? `${a}|${b}` : `${b}|${a}`;
        if (!segKeys.has(undirectedKey)) {
          segKeys.add(undirectedKey);
          segments.push({
            id: `segment_${segments.length + 1}`,
            start_vertex_id: a,
            end_vertex_id: b,
          });
        }
      }
      roomsPayload.push({
        id: room.id,
        name: room.name.trim() || room.id,
        vertex_ids: vIds,
        height_m: hVal,
        height_source: hVal !== null ? room.heightSource : null,
      });
    }

    setBusySync(true);
    try {
      const res = await scan2planApi.previewVectorizeDraft({
        project_id: projectId.trim() || "ARCH-001",
        name: apartmentName.trim() || "Z podkładu archiwalnego",
        state: "archival", // Honest default for underlay tracing
        underlay,
        vertices: Array.from(vertexMap.values()),
        boundary_segments: segments,
        rooms: roomsPayload,
      });
      commitPreview(res);
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const handleCreateAndOpen = async () => {
    if (busyRef.current || !preview || !preview.validation.is_valid) return;
    if (hasUnsavedSession && !confirmDiscardDirty) {
      setError("Potwierdź odrzucenie niezapisanych zmian bieżącej sesji lub zamknij kreator i zapisz projekt.");
      return;
    }
    setError(null);
    const relPath = sanitizeProjectFilename(filename);
    // When an existing (dirty) session must be discarded, save WITHOUT opening a session here;
    // App closes the previous session first and then opens the saved file (no false 409 on session cap).
    const openHere = !hasUnsavedSession;
    setBusySync(true);
    try {
      const res = await scan2planApi.createProject(relPath, preview.apartment, overwrite, openHere);
      onProjectCreated(res.session, res.project.relative_path);
      onOpenChange(false);
    } catch (err) {
      showApiError(err);
    } finally {
      setBusySync(false);
    }
  };

  const activeRoom = tracedRooms.find((r) => r.id === activeRoomId) ?? tracedRooms[0];

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-3"
      onMouseDown={(e) => {
        if (!busy && e.target === e.currentTarget) onOpenChange(false);
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Kreator nowego projektu"
        className="flex h-[92vh] w-full max-w-6xl flex-col overflow-hidden rounded border border-slate-300 bg-white shadow-xl"
      >
        {/* Header */}
        <div className="flex shrink-0 items-center justify-between border-b border-slate-700 bg-slate-900 px-4 py-2.5 text-white">
          <div className="flex items-center gap-2">
            <FilePlus2 className="h-4 w-4 text-blue-400" />
            <div>
              <h2 className="text-sm font-semibold">Nowy projekt / Kreator inwentaryzacji</h2>
              <p className="text-[11px] text-slate-300">
                Utwórz zwalidowany model Apartment bez ręcznej edycji pliku JSON.
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label="Zamknij kreator"
            disabled={busy}
            onClick={() => onOpenChange(false)}
            className="rounded p-1 text-slate-300 hover:bg-slate-800 hover:text-white disabled:opacity-40 cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Mode Tabs + Common Metadata */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-4 py-2">
          <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Tryb tworzenia projektu">
            {(
              [
                { id: "rectangle", label: "Prostokąt", Icon: Square },
                { id: "irregular", label: "Nieregularny", Icon: Hexagon },
                { id: "triangulate", label: "Dalmierz (triangulacja)", Icon: Ruler },
                { id: "underlay", label: "Podkład archiwalny", Icon: Layers },
              ] as const
            ).map(({ id, label, Icon }) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={mode === id}
                onClick={() => switchMode(id)}
                disabled={busy}
                className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-xs font-medium cursor-pointer ${
                  mode === id
                    ? "border-blue-600 bg-blue-600 text-white"
                    : "border-slate-300 bg-white text-slate-700 hover:bg-slate-100"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                {label}
              </button>
            ))}
            {onOpenCaptureImport && (
              <button
                type="button"
                disabled={busy}
                onClick={() => onOpenCaptureImport()}
                className="inline-flex items-center gap-1.5 rounded border border-emerald-300 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-900 hover:bg-emerald-100 cursor-pointer"
              >
                <Smartphone className="h-3.5 w-3.5" />
                Import z Androida / łączenie pokoi
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <label className="flex items-center gap-1 text-slate-700">
              <span>ID:</span>
              <Input
                aria-label="Identyfikator projektu"
                value={projectId}
                onChange={(e) => {
                  setProjectId(e.target.value);
                  setPreview(null);
                }}
                className="h-6 w-28 font-mono text-[11px]"
              />
            </label>
            <label className="flex items-center gap-1 text-slate-700">
              <span>Nazwa:</span>
              <Input
                aria-label="Nazwa projektu"
                value={apartmentName}
                onChange={(e) => {
                  setApartmentName(e.target.value);
                  setPreview(null);
                }}
                className="h-6 w-40 text-[11px]"
              />
            </label>
            <label className="flex items-center gap-1 text-slate-700">
              <span>Plik:</span>
              <Input
                aria-label="Nazwa pliku JSON"
                value={filename}
                onChange={(e) => setFilename(e.target.value)}
                className="h-6 w-40 font-mono text-[11px]"
              />
            </label>
          </div>
        </div>

        {/* Main Content Grid */}
        <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[1fr_340px]">
          {/* Left Form / Canvas Pane */}
          <div className="min-h-0 overflow-y-auto p-4 space-y-3 border-r border-slate-200">
            {error && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-900"
              >
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            {/* MODE 1: RECTANGLE */}
            {mode === "rectangle" && (
              <div className="space-y-3 max-w-xl">
                <p className="text-xs text-slate-600">
                  Tworzy pojedyncze pomieszczenie prostokątne. Brak podanej wysokości pozostawia kubaturę oraz powierzchnię ścian jako „brak danych”. Typ konstrukcyjny ścian pozostaje domyślnie „Nieznany”.
                </p>
                <div className="grid grid-cols-2 gap-3 text-xs">
                  <label className="col-span-2 space-y-1">
                    <span className="font-medium text-slate-700">Nazwa pomieszczenia</span>
                    <Input
                      value={rectRoomName}
                      onChange={(e) => {
                        setRectRoomName(e.target.value);
                        setPreview(null);
                      }}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Szerokość [m]</span>
                    <Input
                      aria-label="Szerokość prostokąta [m]"
                      value={rectWidth}
                      onChange={(e) => {
                        setRectWidth(e.target.value);
                        setPreview(null);
                      }}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Długość [m]</span>
                    <Input
                      aria-label="Długość prostokąta [m]"
                      value={rectLength}
                      onChange={(e) => {
                        setRectLength(e.target.value);
                        setPreview(null);
                      }}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Wysokość [m] (opcjonalna)</span>
                    <Input
                      aria-label="Wysokość prostokąta [m]"
                      placeholder="np. 2,80 lub puste"
                      value={rectHeight}
                      onChange={(e) => {
                        setRectHeight(e.target.value);
                        setPreview(null);
                      }}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Stan lokalu</span>
                    <Select
                      value={rectState}
                      onChange={(e) => {
                        setRectState(e.target.value as ApartmentState);
                        setPreview(null);
                      }}
                    >
                      {STATE_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {STATE_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Źródło pomiaru</span>
                    <Select
                      value={rectSource}
                      onChange={(e) => {
                        setRectSource(e.target.value as MeasurementSource);
                        setPreview(null);
                      }}
                    >
                      {EDIT_SOURCE_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {SOURCE_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Status weryfikacji</span>
                    <Select
                      value={rectStatus}
                      onChange={(e) => {
                        setRectStatus(e.target.value as VerificationStatus);
                        setPreview(null);
                      }}
                    >
                      {EDIT_STATUS_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {STATUS_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                </div>
                <Button variant="default" disabled={busy} onClick={() => void handlePreviewRectangle()}>
                  Przelicz podgląd
                </Button>
              </div>
            )}

            {/* MODE 2: IRREGULAR */}
            {mode === "irregular" && (
              <div className="space-y-3 max-w-2xl">
                <p className="text-xs text-slate-600">
                  Podaj rzeczywiste współrzędne narożników w metrach (układ kartezjański: X w prawo, Y w górę). Program nie wymusza kątów prostych ani nie naprawia automatycznie samoprzecięć.
                </p>
                <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-3">
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Nazwa pomieszczenia</span>
                    <Input value={irrRoomName} onChange={(e) => setIrrRoomName(e.target.value)} />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Wysokość [m] (opcjonalna)</span>
                    <Input
                      placeholder="puste = brak danych"
                      value={irrHeight}
                      onChange={(e) => setIrrHeight(e.target.value)}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Stan lokalu</span>
                    <Select value={irrState} onChange={(e) => setIrrState(e.target.value as ApartmentState)}>
                      {STATE_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {STATE_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Źródło</span>
                    <Select
                      value={irrSource}
                      onChange={(e) => setIrrSource(e.target.value as MeasurementSource)}
                    >
                      {EDIT_SOURCE_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {SOURCE_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Status</span>
                    <Select
                      value={irrStatus}
                      onChange={(e) => setIrrStatus(e.target.value as VerificationStatus)}
                    >
                      {EDIT_STATUS_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {STATUS_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                </div>

                <div className="rounded border border-slate-200 bg-slate-50 p-2.5 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-slate-800">Narożniki ({irrVertices.length})</span>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setIrrVertices((prev) => [...prev, { x: "0", y: "0" }])}
                    >
                      <Plus className="h-3 w-3" />
                      Dodaj narożnik
                    </Button>
                  </div>
                  <div className="space-y-1.5">
                    {irrVertices.map((v, idx) => (
                      <div key={idx} className="grid grid-cols-[44px_1fr_1fr_32px] items-center gap-2 text-xs">
                        <span className="font-mono text-slate-600">v{idx + 1}</span>
                        <Input
                          aria-label={`v${idx + 1} X`}
                          value={v.x}
                          onChange={(e) => {
                            setIrrVertices((prev) =>
                              prev.map((row, r) => (r === idx ? { ...row, x: e.target.value } : row)),
                            );
                            setPreview(null);
                          }}
                        />
                        <Input
                          aria-label={`v${idx + 1} Y`}
                          value={v.y}
                          onChange={(e) => {
                            setIrrVertices((prev) =>
                              prev.map((row, r) => (r === idx ? { ...row, y: e.target.value } : row)),
                            );
                            setPreview(null);
                          }}
                        />
                        <Button
                          variant="ghost"
                          size="icon"
                          disabled={irrVertices.length <= 3}
                          aria-label={`Usuń v${idx + 1}`}
                          onClick={() => setIrrVertices((prev) => prev.filter((_, r) => r !== idx))}
                        >
                          <Trash2 className="h-3.5 w-3.5 text-slate-500" />
                        </Button>
                      </div>
                    ))}
                  </div>
                </div>
                <Button variant="default" disabled={busy} onClick={() => void handlePreviewIrregular()}>
                  Przelicz podgląd
                </Button>
              </div>
            )}

            {/* MODE 3: TRIANGULATE */}
            {mode === "triangulate" && (
              <div className="space-y-3 max-w-2xl">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-xs text-slate-600">
                    Odtwarzanie rzeczywistej geometrii pomieszczenia z długości boków i przekątnych zmierzonych dalmierzem laserowym.
                  </p>
                  <Button variant="secondary" size="sm" disabled={busy} onClick={loadTriExample83}>
                    Wczytaj przykład (kąt 83°)
                  </Button>
                </div>

                <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
                  <label className="col-span-2 space-y-1">
                    <span className="font-medium text-slate-700">Nazwa pomieszczenia</span>
                    <Input value={triRoomName} onChange={(e) => setTriRoomName(e.target.value)} />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Wysokość [m]</span>
                    <Input
                      placeholder="opcjonalna"
                      value={triHeight}
                      onChange={(e) => setTriHeight(e.target.value)}
                    />
                  </label>
                  <label className="space-y-1">
                    <span className="font-medium text-slate-700">Tolerancja [m]</span>
                    <Input value={triTolerance} onChange={(e) => setTriTolerance(e.target.value)} />
                  </label>
                  <label className="col-span-2 space-y-1">
                    <span className="font-medium text-slate-700">Źródło pomiaru</span>
                    <Select
                      value={triSource}
                      onChange={(e) => setTriSource(e.target.value as MeasurementSource)}
                    >
                      {EDIT_SOURCE_OPTIONS.map((s) => (
                        <option key={s} value={s}>
                          {SOURCE_LABELS[s]}
                        </option>
                      ))}
                    </Select>
                  </label>
                  <label className="col-span-2 space-y-1">
                    <span className="font-medium text-slate-700">Orientacje trójkątów (+1 / -1, opcj.)</span>
                    <Input
                      placeholder="np. 1, -1 dla kształtu L"
                      value={triOrientations}
                      onChange={(e) => setTriOrientations(e.target.value)}
                    />
                  </label>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="rounded border border-slate-200 bg-slate-50 p-2.5 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold text-slate-800">Długości boków [m]</span>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setTriSides((prev) => [...prev, "3,0"])}
                      >
                        <Plus className="h-3 w-3" />
                        Bok
                      </Button>
                    </div>
                    {triSides.map((val, idx) => (
                      <div key={idx} className="grid grid-cols-[68px_1fr_28px] items-center gap-1.5 text-xs">
                        <span className="font-mono text-slate-600">
                          v{idx}–v{(idx + 1) % triSides.length}
                        </span>
                        <Input
                          aria-label={`Bok ${idx + 1}`}
                          value={val}
                          onChange={(e) => {
                            setTriSides((prev) => prev.map((s, r) => (r === idx ? e.target.value : s)));
                            setPreview(null);
                          }}
                        />
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Usuń bok ${idx + 1}`}
                          disabled={triSides.length <= 3}
                          onClick={() => setTriSides((prev) => prev.filter((_, r) => r !== idx))}
                        >
                          <Trash2 className="h-3 w-3 text-slate-500" />
                        </Button>
                      </div>
                    ))}
                  </div>

                  <div className="rounded border border-slate-200 bg-slate-50 p-2.5 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold text-slate-800">Przekątne [m] (indeksy od 0)</span>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setTriDiagonals((prev) => [...prev, { from: "0", to: "2", len: "" }])}
                      >
                        <Plus className="h-3 w-3" />
                        Przekątna
                      </Button>
                    </div>
                    {triDiagonals.map((diag, idx) => (
                      <div key={idx} className="grid grid-cols-[44px_44px_1fr_28px] items-center gap-1.5 text-xs">
                        <Input
                          aria-label={`Przekątna ${idx + 1} od`}
                          title="Indeks początkowy (0..n-1)"
                          value={diag.from}
                          onChange={(e) =>
                            setTriDiagonals((prev) =>
                              prev.map((d, r) => (r === idx ? { ...d, from: e.target.value } : d)),
                            )
                          }
                        />
                        <Input
                          aria-label={`Przekątna ${idx + 1} do`}
                          title="Indeks końcowy (0..n-1)"
                          value={diag.to}
                          onChange={(e) =>
                            setTriDiagonals((prev) =>
                              prev.map((d, r) => (r === idx ? { ...d, to: e.target.value } : d)),
                            )
                          }
                        />
                        <Input
                          aria-label={`Przekątna ${idx + 1} długość`}
                          placeholder="długość [m]"
                          value={diag.len}
                          onChange={(e) => {
                            setTriDiagonals((prev) =>
                              prev.map((d, r) => (r === idx ? { ...d, len: e.target.value } : d)),
                            );
                            setPreview(null);
                          }}
                        />
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Usuń przekątną ${idx + 1}`}
                          onClick={() => setTriDiagonals((prev) => prev.filter((_, r) => r !== idx))}
                        >
                          <Trash2 className="h-3 w-3 text-slate-500" />
                        </Button>
                      </div>
                    ))}
                  </div>
                </div>

                <Button variant="default" disabled={busy} onClick={() => void handlePreviewTriangulate()}>
                  Oblicz triangulację i podgląd
                </Button>
              </div>
            )}

            {/* MODE 4: ARCHIVAL UNDERLAY */}
            {mode === "underlay" && (
              <div className="space-y-3">
                {/* Honest Provenance Notice (Permanent) */}
                <div className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-950">
                  <strong>Wiarygodność danych:</strong> Elementy obrysowane z podkładu otrzymają źródło archiwalne (dokument archiwalny / PDF / DXF), status <strong>Niezweryfikowany</strong> oraz stan <strong>Archiwalny</strong>. Brak wysokości pozostaje pusty.
                </div>

                {/* Step 4.1: Import */}
                <div className="rounded border border-slate-200 bg-slate-50 p-2.5 space-y-2 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-slate-800">1. Import podkładu (PDF / PNG / JPG / DXF)</span>
                    <div className="flex items-center gap-2">
                      <label
                        className={`inline-flex cursor-pointer items-center gap-1.5 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-800 hover:bg-slate-100${busy ? " pointer-events-none opacity-50" : ""}`}
                      >
                        <FileUp className="h-3.5 w-3.5" />
                        Wczytaj z komputera
                        <input
                          type="file"
                          accept=".pdf,.png,.jpg,.jpeg,.dxf"
                          disabled={busy}
                          className="sr-only"
                          onChange={(e) => void handleUploadLocalFile(e)}
                        />
                      </label>
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busy}
                        aria-label="Odśwież listę podkładów"
                        onClick={() => void refreshUnderlays()}
                      >
                        <RefreshCw className="h-3 w-3" />
                      </Button>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_70px_70px_80px_auto]">
                    <Select
                      aria-label="Podkład z katalogu roboczego"
                      value={selectedWsUnderlay}
                      onChange={(e) => setSelectedWsUnderlay(e.target.value)}
                    >
                      {wsUnderlays.length === 0 ? (
                        <option value="">Brak plików PDF/PNG/JPG/DXF w workspace</option>
                      ) : (
                        wsUnderlays.map((u) => (
                          <option key={u.relative_path} value={u.relative_path}>
                            {u.relative_path} ({formatBytes(u.size_bytes)})
                          </option>
                        ))
                      )}
                    </Select>
                    <Input
                      aria-label="Strona PDF"
                      title="Strona PDF"
                      placeholder="str."
                      value={pdfPage}
                      onChange={(e) => setPdfPage(e.target.value)}
                    />
                    <Input
                      aria-label="DPI PDF"
                      title="DPI PDF (72–600)"
                      placeholder="DPI"
                      value={pdfDpi}
                      onChange={(e) => setPdfDpi(e.target.value)}
                    />
                    <Select
                      aria-label="Jednostki DXF"
                      value={dxfUnits}
                      onChange={(e) => setDxfUnits(e.target.value)}
                    >
                      <option value="">DXF: auto</option>
                      <option value="mm">DXF: mm</option>
                      <option value="cm">DXF: cm</option>
                      <option value="m">DXF: m</option>
                    </Select>
                    <Button
                      variant="secondary"
                      disabled={busy || !selectedWsUnderlay}
                      onClick={() => void handleImportFromWorkspace()}
                    >
                      Załaduj podkład
                    </Button>
                  </div>
                  <div className="flex items-center gap-2 text-[11px] text-slate-600">
                    <span>Filtr warstwy DXF (opcj.):</span>
                    <Input
                      value={dxfLayer}
                      onChange={(e) => setDxfLayer(e.target.value)}
                      placeholder="wszystkie warstwy"
                      className="h-6 w-44 text-[11px]"
                    />
                  </div>
                </div>

                {/* Step 4.2 & 4.3: Interactive Canvas + Calibration + Tracing */}
                {underlay && (
                  <div className="space-y-2.5">
                    {/* Tool & Snap bar */}
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-white px-2.5 py-1.5 text-xs">
                      <div className="flex flex-wrap items-center gap-1">
                        {(
                          [
                            { id: "calibrate_ab", label: "Kalibracja A/B", Icon: Crosshair },
                            { id: "control_measure", label: "Pomiar kontrolny", Icon: Ruler },
                            { id: "trace_room", label: "Obrys pokoju", Icon: PenTool },
                            { id: "pan", label: "Przesuń", Icon: Hand },
                          ] as const
                        ).map(({ id, label, Icon }) => (
                          <button
                            key={id}
                            type="button"
                            onClick={() => setCanvasTool(id)}
                            className={`inline-flex items-center gap-1 rounded border px-2 py-1 text-[11px] font-medium cursor-pointer ${
                              canvasTool === id
                                ? "border-blue-600 bg-blue-600 text-white"
                                : "border-slate-300 bg-white text-slate-700 hover:bg-slate-100"
                            }`}
                          >
                            <Icon className="h-3 w-3" />
                            {label}
                          </button>
                        ))}
                      </div>

                      <div className="flex items-center gap-2 text-[11px] text-slate-600">
                        <span>Przezroczystość:</span>
                        <Slider
                          min={0.1}
                          max={1}
                          step={0.05}
                          value={opacity}
                          onValueChange={setOpacity}
                          className="w-24"
                        />
                        <span className="w-8 font-mono tabular-nums">{Math.round(opacity * 100)}%</span>
                      </div>
                    </div>

                    {/* Explicit optional snap checkboxes (strictly default OFF) */}
                    <div className="flex flex-wrap items-center gap-4 rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-700">
                      <span className="font-semibold">Przyciąganie (opcjonalne, domyślnie wyłączone):</span>
                      <label className="inline-flex items-center gap-1 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={snapVertices}
                          onChange={(e) => setSnapVertices(e.target.checked)}
                        />
                        Do istniejących narożników
                      </label>
                      {underlay.source_format === "dxf" && (
                        <label className="inline-flex items-center gap-1 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={snapDxfEndpoints}
                            onChange={(e) => setSnapDxfEndpoints(e.target.checked)}
                          />
                          Do końców odcinków DXF
                        </label>
                      )}
                      <label className="inline-flex items-center gap-1 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={snapGrid}
                          onChange={(e) => setSnapGrid(e.target.checked)}
                        />
                        Do siatki ({underlay.source_format === "dxf" ? "50 jedn." : "10 px"})
                      </label>
                    </div>

                    {dxfTruncated && (
                      <div className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1 text-[11px] text-amber-900">
                        Podgląd DXF został ograniczony do 20 000 odcinków dla płynności widoku. Użyj filtra warstwy DXF.
                      </div>
                    )}

                    <UnderlayTraceCanvas
                      underlay={underlay}
                      previewImagePath={previewImagePath}
                      dxfSegments={dxfSegments}
                      tool={canvasTool}
                      opacity={opacity}
                      pointA={calPointA}
                      pointB={calPointB}
                      pendingControlA={pendingControlA}
                      controls={controls}
                      rooms={tracedRooms}
                      activeRoomId={activeRoomId}
                      snapVertices={snapVertices}
                      snapDxfEndpoints={snapDxfEndpoints}
                      snapGrid={snapGrid}
                      onCanvasClickUV={handleCanvasClickUV}
                    />

                    {/* Calibration Controls */}
                    <div className="rounded border border-slate-200 bg-slate-50 p-2.5 space-y-2 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-slate-800">2. Kalibracja 2-punktowa</span>
                        {underlay.calibration ? (
                          <Badge variant={underlay.calibration.anisotropy_suspected ? "warning" : "info"}>
                            {STATUS_LABELS[underlay.calibration.status]} ·{" "}
                            {formatPlNumber(underlay.calibration.meters_per_unit, 6)} m/jedn.
                          </Badge>
                        ) : (
                          <Badge variant="warning">Nieskalibrowany</Badge>
                        )}
                      </div>

                      {underlay.calibration?.anisotropy_suspected && (
                        <div className="flex items-start gap-1.5 rounded border border-amber-400 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-950">
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          <span>
                            Wykryto podejrzenie anizotropii (nierównomiernego rozciągnięcia osi X/Y na skanie, współczynnik{" "}
                            {formatPlNumber(underlay.calibration.anisotropy_ratio, 3)}). Zweryfikuj skan dodatkowymi pomiarami!
                          </span>
                        </div>
                      )}

                      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 text-[11px]">
                        <div className="rounded border border-slate-200 bg-white px-2 py-1 font-mono">
                          A:{" "}
                          {calPointA
                            ? `${formatPlNumber(calPointA.u, 1)}, ${formatPlNumber(calPointA.v, 1)}`
                            : "kliknij podkład"}
                        </div>
                        <div className="rounded border border-slate-200 bg-white px-2 py-1 font-mono">
                          B:{" "}
                          {calPointB
                            ? `${formatPlNumber(calPointB.u, 1)}, ${formatPlNumber(calPointB.v, 1)}`
                            : "kliknij podkład"}
                        </div>
                        <Input
                          aria-label="Rzeczywista długość A-B [m]"
                          placeholder="Długość A–B [m]"
                          value={calDistance}
                          onChange={(e) => setCalDistance(e.target.value)}
                          className="h-7 text-[11px]"
                        />
                        <Select
                          aria-label="Źródło długości referencyjnej"
                          value={calSource}
                          onChange={(e) => setCalSource(e.target.value as MeasurementSource)}
                          className="h-7 text-[11px]"
                        >
                          {EDIT_SOURCE_OPTIONS.map((s) => (
                            <option key={s} value={s}>
                              {SOURCE_LABELS[s]}
                            </option>
                          ))}
                        </Select>
                      </div>

                      <div className="flex flex-wrap items-center gap-3 text-[11px]">
                        <label className="inline-flex items-center gap-1">
                          Status długości A–B:
                          <Select
                            aria-label="Status długości referencyjnej"
                            value={calStatus}
                            onChange={(e) => setCalStatus(e.target.value as VerificationStatus)}
                            className="h-6 text-[11px]"
                          >
                            {EDIT_STATUS_OPTIONS.map((s) => (
                              <option key={s} value={s}>
                                {STATUS_LABELS[s]}
                              </option>
                            ))}
                          </Select>
                        </label>
                        <label className="inline-flex items-center gap-1 cursor-pointer">
                          <input
                            type="checkbox"
                            checked={calAlignHoriz}
                            onChange={(e) => setCalAlignHoriz(e.target.checked)}
                          />
                          Wyrównaj odcinek A–B poziomo
                        </label>
                        <label className="inline-flex items-center gap-1">
                          Obrót [°]:
                          <Input
                            value={calRotation}
                            onChange={(e) => setCalRotation(e.target.value)}
                            className="h-6 w-16 text-[11px]"
                          />
                        </label>
                        <label className="inline-flex items-center gap-1">
                          Tolerancja [m]:
                          <Input
                            value={calTolerance}
                            onChange={(e) => setCalTolerance(e.target.value)}
                            className="h-6 w-16 text-[11px]"
                          />
                        </label>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={busy || !calPointA || !calPointB}
                          onClick={() => void handleCalibrateUnderlay()}
                        >
                          Kalibruj podkład
                        </Button>
                      </div>

                      {/* Control measurements sub-bar */}
                      <div className="border-t border-slate-200 pt-2 space-y-1.5 text-[11px]">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium text-slate-700">Pomiar kontrolny (narzędzie „Pomiar kontrolny”):</span>
                          <Input
                            placeholder="Etykieta"
                            value={controlDraftLabel}
                            onChange={(e) => setControlDraftLabel(e.target.value)}
                            className="h-6 w-32 text-[11px]"
                          />
                          <Input
                            placeholder="Długość [m]"
                            value={controlDraftLen}
                            onChange={(e) => setControlDraftLen(e.target.value)}
                            className="h-6 w-24 text-[11px]"
                          />
                          {pendingControlA && (
                            <span className="text-cyan-700 font-medium">Kliknij 2. punkt odcinka kontrolnego</span>
                          )}
                        </div>
                        {controls.length > 0 && (
                          <div className="space-y-1">
                            {controls.map((cm) => {
                              const chk = underlay.calibration?.control_checks.find(
                                (c) => c.measurement_id === cm.id,
                              );
                              return (
                                <div
                                  key={cm.id}
                                  className="flex items-center justify-between rounded border border-slate-200 bg-white px-2 py-1"
                                >
                                  <span>
                                    {cm.label}: oczekiwano {formatMeters(cm.expected_distance_m)}
                                    {chk && (
                                      <>
                                        {" "}
                                        · Δ {formatPlNumber(chk.discrepancy_m * 1000, 1)} mm (
                                        {chk.within_tolerance ? "OK" : "PRZEKROCZONO"})
                                      </>
                                    )}
                                  </span>
                                  <button
                                    type="button"
                                    aria-label={`Usuń pomiar kontrolny ${cm.label ?? cm.id}`}
                                    title="Usuń pomiar kontrolny"
                                    className="text-slate-500 hover:text-red-600 cursor-pointer"
                                    onClick={() => setControls((prev) => prev.filter((x) => x.id !== cm.id))}
                                  >
                                    <Minus className="h-3 w-3" />
                                  </button>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Multi-room tracing panel */}
                    <div className="rounded border border-slate-200 bg-slate-50 p-2.5 space-y-2 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-slate-800">3. Obrys pomieszczeń</span>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={busy}
                          onClick={() => {
                            const nextNum = roomSeqRef.current++;
                            const nextId = `room_${String(nextNum).padStart(3, "0")}`;
                            setTracedRooms((prev) => [
                              ...prev,
                              {
                                id: nextId,
                                name: `Pokój ${nextNum}`,
                                points: [],
                                closed: false,
                                heightRaw: "",
                                heightSource: "manual_measurement",
                              },
                            ]);
                            setActiveRoomId(nextId);
                            setCanvasTool("trace_room");
                          }}
                        >
                          <Plus className="h-3 w-3" />
                          Dodaj pokój
                        </Button>
                      </div>

                      <div className="flex flex-wrap gap-1.5">
                        {tracedRooms.map((r) => (
                          <button
                            key={r.id}
                            type="button"
                            onClick={() => {
                              setActiveRoomId(r.id);
                              setCanvasTool("trace_room");
                            }}
                            className={`rounded border px-2 py-1 text-[11px] cursor-pointer ${
                              r.id === activeRoomId
                                ? "border-blue-600 bg-blue-50 font-semibold text-blue-900"
                                : "border-slate-300 bg-white text-slate-700"
                            }`}
                          >
                            {r.name} ({r.points.length} pkt){r.closed ? " ✓" : ""}
                          </button>
                        ))}
                      </div>

                      {activeRoom && (
                        <div className="flex flex-wrap items-center gap-2 text-[11px]">
                          <Input
                            aria-label="Nazwa obrysowanego pokoju"
                            value={activeRoom.name}
                            onChange={(e) => {
                              setTracedRooms((prev) =>
                                prev.map((r) => (r.id === activeRoom.id ? { ...r, name: e.target.value } : r)),
                              );
                              setPreview(null);
                            }}
                            className="h-7 w-32 text-[11px]"
                          />
                          <Input
                            aria-label="Wysokość pokoju z podkładu [m]"
                            placeholder="Wysokość [m] (opcj.)"
                            value={activeRoom.heightRaw}
                            onChange={(e) => {
                              setTracedRooms((prev) =>
                                prev.map((r) => (r.id === activeRoom.id ? { ...r, heightRaw: e.target.value } : r)),
                              );
                              setPreview(null);
                            }}
                            className="h-7 w-36 text-[11px]"
                          />
                          <Button
                            variant="secondary"
                            size="sm"
                            disabled={activeRoom.points.length === 0 || activeRoom.closed}
                            onClick={() =>
                              setTracedRooms((prev) =>
                                prev.map((r) =>
                                  r.id === activeRoom.id ? { ...r, points: r.points.slice(0, -1) } : r,
                                ),
                              )
                            }
                          >
                            <Undo2 className="h-3 w-3" />
                            Cofnij punkt
                          </Button>
                          <Button
                            variant="secondary"
                            size="sm"
                            disabled={activeRoom.points.length < 3 || activeRoom.closed}
                            onClick={() =>
                              setTracedRooms((prev) =>
                                prev.map((r) => (r.id === activeRoom.id ? { ...r, closed: true } : r)),
                              )
                            }
                          >
                            Zamknij pokój
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={activeRoom.points.length === 0}
                            onClick={() =>
                              setTracedRooms((prev) =>
                                prev.map((r) =>
                                  r.id === activeRoom.id ? { ...r, points: [], closed: false } : r,
                                ),
                              )
                            }
                          >
                            Wyczyść
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={busy || tracedRooms.length <= 1}
                            aria-label={`Usuń pokój ${activeRoom.name}`}
                            onClick={() => {
                              const remaining = tracedRooms.filter((r) => r.id !== activeRoom.id);
                              if (remaining.length === 0) return;
                              setTracedRooms(remaining);
                              setActiveRoomId(remaining[0]?.id ?? "");
                            }}
                          >
                            <Trash2 className="h-3 w-3" />
                            Usuń pokój
                          </Button>
                        </div>
                      )}

                      <Button
                        variant="default"
                        disabled={busy || !underlay.calibration}
                        onClick={() => void handlePreviewVectorize()}
                      >
                        Waliduj i przelicz podgląd
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Right Live Preview & Validation Pane */}
          <aside className="flex min-h-0 flex-col justify-between overflow-y-auto bg-slate-50 p-3.5 text-xs">
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                  Podgląd i walidacja
                </h3>
                {preview && (
                  <Badge variant={preview.validation.is_valid ? "success" : "danger"}>
                    {preview.validation.is_valid ? "Poprawny" : "Błędy blokujące"}
                  </Badge>
                )}
              </div>

              {!preview ? (
                <div className="rounded border border-dashed border-slate-300 bg-white p-4 text-center text-slate-500">
                  Wypełnij parametry po lewej stronie i kliknij „Przelicz podgląd”, aby zweryfikować geometrię w silniku Python.
                </div>
              ) : (
                <>
                  <DraftPolygonPreview apartment={preview.apartment} />

                  <div className="rounded border border-slate-200 bg-white p-2.5 space-y-1.5">
                    <div className="flex justify-between">
                      <span className="text-slate-600">Pomieszczenia:</span>
                      <span className="font-mono font-medium">
                        {preview.metrics?.room_count ??
                          (Array.isArray(preview.apartment.rooms) ? preview.apartment.rooms.length : 0)}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-600">Powierzchnia geom.:</span>
                      <span className="font-mono font-semibold">
                        {formatArea(preview.metrics?.total_geometric_floor_area_m2 ?? null)}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-600">Kubatura:</span>
                      <span className="font-mono">{formatVolume(preview.metrics?.total_volume_m3 ?? null)}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-600">Ściany brutto:</span>
                      <span className="font-mono">
                        {formatArea(preview.metrics?.total_gross_wall_surface_m2 ?? null)}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-600">Stan modelu:</span>
                      <span>{STATE_LABELS[String(preview.apartment.state ?? "")] ?? String(preview.apartment.state ?? "")}</span>
                    </div>
                  </div>

                  {preview.triangulation && (
                    <div className="rounded border border-slate-200 bg-white p-2.5 space-y-1.5 text-[11px]">
                      <div className="font-semibold text-slate-800">Diagnostyka triangulacji</div>
                      <div>
                        Kąty wewnętrzne:{" "}
                        <span className="font-mono">
                          {preview.triangulation.interior_angles_deg
                            .map((a) => `${formatPlNumber(a, 1)}°`)
                            .join(", ")}
                        </span>
                      </div>
                      <div>
                        Maks. odchyłka kontrolna:{" "}
                        <span className="font-mono">
                          {formatPlNumber(preview.triangulation.max_discrepancy_m * 1000, 2)} mm (
                          {preview.triangulation.within_tolerance ? "OK" : "przekroczono"})
                        </span>
                      </div>
                      {!preview.triangulation.within_tolerance && (
                        <div
                          role="alert"
                          className="rounded border border-red-300 bg-red-50 px-2 py-1 text-red-900"
                        >
                          Uwaga: odchyłka przekątnej kontrolnej przekracza tolerancję. Pomiary dalmierzem są niespójne – sprawdź długości boków i przekątnych przed zapisem projektu.
                        </div>
                      )}
                      {preview.triangulation.convexity_unverified && (
                        <div className="rounded border border-amber-300 bg-amber-50 px-2 py-1 text-amber-900">
                          Uwaga: niejednoznaczna wypukłość ({preview.triangulation.alternative_valid_solutions} poprawne rozwiązania). Dodaj przekątną kontrolną lub orientacje trójkątów.
                        </div>
                      )}
                    </div>
                  )}

                  <div className="space-y-1">
                    <div className="flex items-center justify-between text-[11px] font-semibold text-slate-700">
                      <span>Walidacja ({preview.validation.issues.length})</span>
                      {preview.validation.error_count === 0 &&
                        (preview.triangulation && !preview.triangulation.within_tolerance ? (
                          <span className="inline-flex items-center gap-1 text-amber-700">
                            <AlertTriangle className="h-3 w-3" />
                            Wymaga weryfikacji
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-emerald-700">
                            <CheckCircle2 className="h-3 w-3" />
                            Gotowe do zapisu
                          </span>
                        ))}
                    </div>
                    {preview.validation.issues.length === 0 ? (
                      <div className="rounded border border-emerald-200 bg-emerald-50 px-2 py-1.5 text-[11px] text-emerald-800">
                        Brak uwag walidacyjnych.
                      </div>
                    ) : (
                      <div className="max-h-40 space-y-1 overflow-y-auto pr-0.5">
                        {preview.validation.issues.map((issue, idx) => (
                          <div
                            key={`${issue.code}_${idx}`}
                            className="rounded border border-slate-200 bg-white px-2 py-1 text-[11px]"
                          >
                            <div className="flex items-center gap-1.5">
                              <Badge variant={severityBadgeVariant(issue.severity)}>
                                {SEVERITY_LABELS[issue.severity]}
                              </Badge>
                              <span className="font-mono text-[10px] text-slate-500">{issue.code}</span>
                            </div>
                            <p className="mt-0.5 text-slate-700">{issue.message}</p>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>

            {/* Save Footer */}
            <div className="mt-3 space-y-2 border-t border-slate-200 pt-3">
              <label className="flex items-center gap-1.5 text-[11px] text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={overwrite}
                  onChange={(e) => setOverwrite(e.target.checked)}
                />
                Nadpisz istniejący plik „{sanitizeProjectFilename(filename)}”
              </label>

              {hasUnsavedSession && (
                <label className="flex items-start gap-1.5 rounded border border-amber-300 bg-amber-50 p-2 text-[11px] text-amber-950 cursor-pointer">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={confirmDiscardDirty}
                    onChange={(e) => setConfirmDiscardDirty(e.target.checked)}
                  />
                  <span>
                    Bieżący projekt ma niezapisane zmiany. Odrzuć je i otwórz nowo utworzony projekt.
                  </span>
                </label>
              )}

              <div className="flex justify-end gap-2">
                <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
                  Anuluj
                </Button>
                <Button
                  variant="default"
                  disabled={
                    busy ||
                    !preview ||
                    !preview.validation.is_valid ||
                    (hasUnsavedSession && !confirmDiscardDirty)
                  }
                  onClick={() => void handleCreateAndOpen()}
                >
                  {busy ? "Przetwarzanie..." : "Utwórz projekt i otwórz"}
                </Button>
              </div>
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
}
