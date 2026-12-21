import {
  Grid3X3,
  Hand,
  Maximize2,
  MousePointer2,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import * as React from "react";
import { scan2planApi } from "@/lib/api";
import { formatPlNumber } from "@/lib/numbers";
import { cn } from "@/lib/utils";
import type {
  EditImpactPreview,
  LayerVisibility,
  SceneDTO,
  ScenePoint,
  SceneSegment,
  SelectedEntity,
  VerificationStatus,
} from "@/types/api";

interface ViewportSvgProps {
  sessionId: string | null;
  scene: SceneDTO;
  preview: EditImpactPreview | null;
  selected: SelectedEntity | null;
  onSelect: (entity: SelectedEntity | null) => void;
  layers: LayerVisibility;
  onToggleGrid: () => void;
  fitSignal: number;
  pickingAnchorSegment: SceneSegment | null;
  onPickAnchorVertex: (vertexId: string) => void;
  onCancelAnchorPick: () => void;
}

type ToolMode = "select" | "pan";

interface ViewBoxState {
  x: number;
  y: number;
  width: number;
  height: number;
}

function pointsAttr(pts: ScenePoint[]): string {
  return pts.map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(" ");
}

function statusStrokeColor(status: VerificationStatus): string {
  switch (status) {
    case "approved":
      return "#15803D";
    case "cross_checked":
      return "#0284C7";
    case "measured":
      return "#0F172A";
    case "rejected":
      return "#B91C1C";
    default:
      return "#B45309";
  }
}

function vertexFillColor(status: VerificationStatus): string {
  switch (status) {
    case "approved":
      return "#16A34A";
    case "cross_checked":
      return "#0284C7";
    case "measured":
      return "#2563EB";
    case "rejected":
      return "#DC2626";
    default:
      return "#D97706";
  }
}

export function ViewportSvg({
  sessionId,
  scene,
  preview,
  selected,
  onSelect,
  layers,
  onToggleGrid,
  fitSignal,
  pickingAnchorSegment,
  onPickAnchorVertex,
  onCancelAnchorPick,
}: ViewportSvgProps) {
  const containerRef = React.useRef<HTMLDivElement | null>(null);
  const svgRef = React.useRef<SVGSVGElement | null>(null);

  const [tool, setTool] = React.useState<ToolMode>("select");
  const [hovered, setHovered] = React.useState<SelectedEntity | null>(null);
  const [cursorModelPt, setCursorModelPt] = React.useState<ScenePoint | null>(null);
  const [underlayImgFailed, setUnderlayImgFailed] = React.useState(false);

  const baseVb = scene.viewbox;
  const [viewBox, setViewBox] = React.useState<ViewBoxState>({
    x: baseVb.x,
    y: baseVb.y,
    width: Math.max(baseVb.width, 100),
    height: Math.max(baseVb.height, 100),
  });

  const panStateRef = React.useRef<{
    active: boolean;
    moved: boolean;
    isBlankLeftClick: boolean;
    startClientX: number;
    startClientY: number;
    startVb: ViewBoxState;
  } | null>(null);

  const underlayCacheKey = scene.underlay
    ? `${scene.underlay.id}:${scene.underlay.render_image_path ?? scene.underlay.source_path}`
    : "";

  const resetFit = React.useCallback(() => {
    const padX = Math.max(scene.viewbox.width * 0.06, 28);
    const padY = Math.max(scene.viewbox.height * 0.06, 28);
    setViewBox({
      x: scene.viewbox.x - padX,
      y: scene.viewbox.y - padY,
      width: Math.max(scene.viewbox.width + padX * 2, 120),
      height: Math.max(scene.viewbox.height + padY * 2, 120),
    });
  }, [scene.viewbox.height, scene.viewbox.width, scene.viewbox.x, scene.viewbox.y]);

  // Refit only when switching session or explicit fitSignal trigger
  const lastSessionRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (lastSessionRef.current !== sessionId) {
      lastSessionRef.current = sessionId;
      resetFit();
    }
  }, [sessionId, resetFit]);

  // Reset underlay error flag whenever underlay identity changes or layer is re-enabled
  React.useEffect(() => {
    if (layers.underlay) {
      setUnderlayImgFailed(false);
    }
  }, [sessionId, underlayCacheKey, layers.underlay]);

  React.useEffect(() => {
    if (fitSignal > 0) {
      resetFit();
    }
  }, [fitSignal, resetFit]);

  const zoomPercent = Math.round((Math.max(baseVb.width, 1) / Math.max(viewBox.width, 1)) * 100);

  const zoomBy = React.useCallback(
    (factor: number, clientX?: number, clientY?: number) => {
      const svgEl = svgRef.current;
      const safeBaseW = Math.max(baseVb.width, 100);
      setViewBox((prev) => {
        const minW = safeBaseW * 0.08;
        const maxW = safeBaseW * 8.0;
        const nextW = Math.min(Math.max(prev.width * factor, minW), maxW);
        const appliedFactor = nextW / prev.width;
        const nextH = prev.height * appliedFactor;

        if (!svgEl || clientX === undefined || clientY === undefined) {
          const cx = prev.x + prev.width / 2;
          const cy = prev.y + prev.height / 2;
          return { x: cx - nextW / 2, y: cy - nextH / 2, width: nextW, height: nextH };
        }

        const rect = svgEl.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return prev;
        // Account for preserveAspectRatio="xMidYMid meet"
        const scale = Math.min(rect.width / prev.width, rect.height / prev.height);
        const renderedW = prev.width * scale;
        const renderedH = prev.height * scale;
        const offsetX = rect.left + (rect.width - renderedW) / 2;
        const offsetY = rect.top + (rect.height - renderedH) / 2;
        const fracX = (clientX - offsetX) / renderedW;
        const fracY = (clientY - offsetY) / renderedH;
        const anchorX = prev.x + fracX * prev.width;
        const anchorY = prev.y + fracY * prev.height;

        return {
          x: anchorX - fracX * nextW,
          y: anchorY - fracY * nextH,
          width: nextW,
          height: nextH,
        };
      });
    },
    [baseVb.width],
  );

  // Use native non-passive wheel listener so preventDefault reliably stops browser scrolling/zoom
  React.useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const handleWheel = (e: WheelEvent) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 0.87 : 1.15;
      zoomBy(factor, e.clientX, e.clientY);
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, [zoomBy]);

  const clientToSvgPoint = React.useCallback(
    (clientX: number, clientY: number): ScenePoint | null => {
      const svgEl = svgRef.current;
      if (!svgEl) return null;
      const rect = svgEl.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return null;
      const scale = Math.min(rect.width / viewBox.width, rect.height / viewBox.height);
      const renderedW = viewBox.width * scale;
      const renderedH = viewBox.height * scale;
      const offsetX = rect.left + (rect.width - renderedW) / 2;
      const offsetY = rect.top + (rect.height - renderedH) / 2;
      return {
        x: viewBox.x + (clientX - offsetX) / scale,
        y: viewBox.y + (clientY - offsetY) / scale,
      };
    },
    [viewBox],
  );

  const handlePointerDown = (e: React.PointerEvent<SVGSVGElement>) => {
    const isBlankTarget =
      e.target === svgRef.current ||
      (e.target instanceof Element && e.target.getAttribute("data-canvas-bg") === "true");
    if (e.button === 1 || tool === "pan" || (e.button === 0 && isBlankTarget && !pickingAnchorSegment)) {
      panStateRef.current = {
        active: true,
        moved: false,
        isBlankLeftClick: e.button === 0 && isBlankTarget && !pickingAnchorSegment,
        startClientX: e.clientX,
        startClientY: e.clientY,
        startVb: viewBox,
      };
      e.currentTarget.setPointerCapture(e.pointerId);
    }
  };

  const handlePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const svgPt = clientToSvgPoint(e.clientX, e.clientY);
    if (svgPt) {
      // Exact inverse of backend SceneTransformParams (single Y inversion)
      const t = scene.transform;
      const xm = t.min_x_m + (svgPt.x - t.margin_x_px) / t.scale_px_per_meter;
      const ym = t.max_y_m - (svgPt.y - t.margin_y_px) / t.scale_px_per_meter;
      setCursorModelPt({ x: xm, y: ym });
    }

    const pan = panStateRef.current;
    if (!pan || !pan.active || !svgRef.current) return;
    if (Math.hypot(e.clientX - pan.startClientX, e.clientY - pan.startClientY) > 4) {
      pan.moved = true;
    }
    const rect = svgRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const scale = Math.min(rect.width / pan.startVb.width, rect.height / pan.startVb.height);
    if (scale <= 0) return;
    const dx = (e.clientX - pan.startClientX) / scale;
    const dy = (e.clientY - pan.startClientY) / scale;
    setViewBox({
      ...pan.startVb,
      x: pan.startVb.x - dx,
      y: pan.startVb.y - dy,
    });
  };

  const handlePointerUp = (e: React.PointerEvent<SVGSVGElement>) => {
    const pan = panStateRef.current;
    if (pan?.active) {
      if (pan.isBlankLeftClick && !pan.moved) {
        onSelect(null);
      }
      panStateRef.current = null;
      if (e.currentTarget.hasPointerCapture(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId);
      }
    }
  };

  const isSelected = (kind: SelectedEntity["kind"], id: string) =>
    selected?.kind === kind && selected.id === id;
  const isHovered = (kind: SelectedEntity["kind"], id: string) =>
    hovered?.kind === kind && hovered.id === id;

  // Compute metric drafting grid lines strictly from scene.transform
  const gridLines = React.useMemo(() => {
    if (!layers.grid) return { minor: [] as { x1: number; y1: number; x2: number; y2: number }[], major: [] as { x1: number; y1: number; x2: number; y2: number }[] };
    const t = scene.transform;
    const scale = t.scale_px_per_meter;
    const minXm = Math.floor(t.min_x_m + (viewBox.x - t.margin_x_px) / scale) - 1;
    const maxXm = Math.ceil(t.min_x_m + (viewBox.x + viewBox.width - t.margin_x_px) / scale) + 1;
    const minYm = Math.floor(t.max_y_m - (viewBox.y + viewBox.height - t.margin_y_px) / scale) - 1;
    const maxYm = Math.ceil(t.max_y_m - (viewBox.y - t.margin_y_px) / scale) + 1;

    const spanX = maxXm - minXm;
    const spanY = maxYm - minYm;
    if (spanX > 80 || spanY > 80) {
      return { minor: [], major: [] };
    }
    const minor: { x1: number; y1: number; x2: number; y2: number }[] = [];
    const major: { x1: number; y1: number; x2: number; y2: number }[] = [];

    const toSvgX = (xm: number) => t.margin_x_px + (xm - t.min_x_m) * scale;
    const toSvgY = (ym: number) => t.margin_y_px + (t.max_y_m - ym) * scale;

    for (let x = minXm * 2; x <= maxXm * 2; x += 1) {
      const xm = x * 0.5;
      const sx = toSvgX(xm);
      const item = { x1: sx, y1: viewBox.y - 50, x2: sx, y2: viewBox.y + viewBox.height + 50 };
      if (x % 2 === 0) major.push(item);
      else minor.push(item);
    }
    for (let y = minYm * 2; y <= maxYm * 2; y += 1) {
      const ym = y * 0.5;
      const sy = toSvgY(ym);
      const item = { x1: viewBox.x - 50, y1: sy, x2: viewBox.x + viewBox.width + 50, y2: sy };
      if (y % 2 === 0) major.push(item);
      else minor.push(item);
    }
    return { minor, major };
  }, [layers.grid, scene.transform, viewBox]);

  const violationIds = React.useMemo(() => {
    const ids = new Set<string>();
    if (!preview) return ids;
    for (const v of preview.approved_violations) ids.add(v.element_id);
    for (const c of preview.conflicts) {
      if (c.affected_element_id) ids.add(c.affected_element_id);
    }
    return ids;
  }, [preview]);

  const proposedScene = preview?.proposed_scene ?? null;
  // Exact affine alignment mapping proposedScene SVG coords onto the active base scene frame
  const previewAlignment = React.useMemo(() => {
    if (!proposedScene) return null;
    const bt = scene.transform;
    const pt = proposedScene.transform;
    if (bt.scale_px_per_meter <= 0 || pt.scale_px_per_meter <= 0) return null;
    const r = bt.scale_px_per_meter / pt.scale_px_per_meter;
    const tx =
      bt.margin_x_px -
      bt.min_x_m * bt.scale_px_per_meter -
      r * (pt.margin_x_px - pt.min_x_m * pt.scale_px_per_meter);
    const ty =
      bt.margin_y_px +
      bt.max_y_m * bt.scale_px_per_meter -
      r * (pt.margin_y_px + pt.max_y_m * pt.scale_px_per_meter);
    return { r, tx, ty };
  }, [proposedScene, scene.transform]);

  const hasUnderlayRaster =
    scene.underlay !== null &&
    scene.underlay.calibrated &&
    scene.underlay.source_format !== "dxf" &&
    !(scene.underlay.source_format === "pdf" && scene.underlay.render_image_path === null) &&
    scene.underlay.svg_matrix !== null &&
    sessionId !== null &&
    !underlayImgFailed;

  const pickVertexIds = pickingAnchorSegment
    ? new Set([pickingAnchorSegment.start_vertex_id, pickingAnchorSegment.end_vertex_id])
    : null;

  return (
    <div
      ref={containerRef}
      className="relative flex h-full w-full flex-1 overflow-hidden bg-slate-50 select-none"
    >
      {/* Floating compact CAD toolbar */}
      <div className="absolute top-2.5 left-2.5 z-20 flex items-center gap-0.5 rounded border border-slate-300 bg-white/95 p-0.5 shadow-sm">
        <button
          type="button"
          title="Wybierz obiekt (Esc)"
          aria-label="Narzędzie wyboru"
          onClick={() => setTool("select")}
          className={cn(
            "flex h-6 w-6 items-center justify-center rounded cursor-pointer",
            tool === "select" ? "bg-blue-600 text-white" : "text-slate-700 hover:bg-slate-100",
          )}
        >
          <MousePointer2 className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          title="Przesuwanie rzutu"
          aria-label="Narzędzie przesuwania"
          onClick={() => setTool("pan")}
          className={cn(
            "flex h-6 w-6 items-center justify-center rounded cursor-pointer",
            tool === "pan" ? "bg-blue-600 text-white" : "text-slate-700 hover:bg-slate-100",
          )}
        >
          <Hand className="h-3.5 w-3.5" />
        </button>
        <div className="mx-0.5 h-4 w-px bg-slate-200" />
        <button
          type="button"
          title="Oddal"
          aria-label="Oddal"
          onClick={() => zoomBy(1.2)}
          className="flex h-6 w-6 items-center justify-center rounded text-slate-700 hover:bg-slate-100 cursor-pointer"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>
        <span className="min-w-[42px] text-center text-[11px] font-medium text-slate-700 tabular-nums">
          {zoomPercent}%
        </span>
        <button
          type="button"
          title="Przybliż"
          aria-label="Przybliż"
          onClick={() => zoomBy(0.83)}
          className="flex h-6 w-6 items-center justify-center rounded text-slate-700 hover:bg-slate-100 cursor-pointer"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          title="Dopasuj do widoku (F)"
          aria-label="Dopasuj do widoku"
          onClick={resetFit}
          className="flex h-6 w-6 items-center justify-center rounded text-slate-700 hover:bg-slate-100 cursor-pointer"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
        <div className="mx-0.5 h-4 w-px bg-slate-200" />
        <button
          type="button"
          title="Siatka metryczna (0,5 m / 1,0 m)"
          aria-label="Przełącz siatkę"
          onClick={onToggleGrid}
          className={cn(
            "flex h-6 w-6 items-center justify-center rounded cursor-pointer",
            layers.grid ? "bg-slate-200 text-slate-900" : "text-slate-500 hover:bg-slate-100",
          )}
        >
          <Grid3X3 className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Anchor pick mode banner */}
      {pickingAnchorSegment && (
        <div className="absolute top-2.5 left-1/2 z-20 flex -translate-x-1/2 items-center gap-2 rounded border border-blue-400 bg-blue-50 px-3 py-1.5 text-xs font-medium text-blue-900 shadow-sm">
          <span>
            Wskaż nieruchomy narożnik dla odcinka <strong>{pickingAnchorSegment.id}</strong> (
            {pickingAnchorSegment.start_vertex_id} lub {pickingAnchorSegment.end_vertex_id})
          </span>
          <button
            type="button"
            onClick={onCancelAnchorPick}
            className="rounded border border-blue-300 bg-white px-2 py-0.5 text-[11px] hover:bg-blue-100 cursor-pointer"
          >
            Anuluj
          </button>
        </div>
      )}

      {/* Preview badge */}
      {preview && (
        <div
          className={cn(
            "absolute top-2.5 right-2.5 z-20 rounded border px-2.5 py-1 text-[11px] font-semibold shadow-sm",
            preview.can_apply
              ? "border-blue-400 bg-blue-50 text-blue-900"
              : "border-red-400 bg-red-50 text-red-900",
          )}
        >
          {preview.can_apply
            ? "PODGLĄD ZMIANY (niebieska linia przerywana)"
            : "PODGLĄD ZABLOKOWANY – sprawdź konflikty"}
        </div>
      )}

      {/* Native interactive SVG */}
      <svg
        ref={svgRef}
        id="scan2plan-svg-viewport"
        role="img"
        aria-label={`Rzut techniczny projektu ${scene.project_id}`}
        data-project-id={scene.project_id}
        data-schema-version={scene.schema_version}
        data-coordinate-system={scene.coordinate_system}
        data-revision={String(scene.revision)}
        viewBox={`${viewBox.x} ${viewBox.y} ${viewBox.width} ${viewBox.height}`}
        preserveAspectRatio="xMidYMid meet"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onPointerLeave={() => {
          setHovered(null);
          setCursorModelPt(null);
        }}
        className={cn(
          "h-full w-full touch-none bg-white",
          tool === "pan" ? "cursor-grab active:cursor-grabbing" : "cursor-default",
        )}
      >
        <defs>
          <marker
            id="preview-arrow"
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="5"
            markerHeight="5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#2563EB" />
          </marker>
        </defs>

        {/* Background hit target */}
        <rect
          data-canvas-bg="true"
          x={viewBox.x - 500}
          y={viewBox.y - 500}
          width={viewBox.width + 1000}
          height={viewBox.height + 1000}
          fill="#FFFFFF"
        />

        {/* Drafting grid */}
        {layers.grid && (
          <g id="layer-grid" pointerEvents="none">
            {gridLines.minor.map((ln, idx) => (
              <line
                key={`gm-${idx}`}
                x1={ln.x1}
                y1={ln.y1}
                x2={ln.x2}
                y2={ln.y2}
                stroke="#F1F5F9"
                strokeWidth="0.7"
              />
            ))}
            {gridLines.major.map((ln, idx) => (
              <line
                key={`gM-${idx}`}
                x1={ln.x1}
                y1={ln.y1}
                x2={ln.x2}
                y2={ln.y2}
                stroke="#E2E8F0"
                strokeWidth="1.0"
              />
            ))}
          </g>
        )}

        {/* Archival underlay layer */}
        {layers.underlay && scene.underlay && scene.underlay.calibrated && (
          <g
            id="layer-underlay"
            data-underlay-id={scene.underlay.id}
            opacity={layers.underlayOpacity}
            pointerEvents="none"
          >
            {hasUnderlayRaster && scene.underlay.svg_matrix && (
              <image
                x="0"
                y="0"
                width={scene.underlay.width_units}
                height={scene.underlay.height_units}
                preserveAspectRatio="none"
                transform={`matrix(${scene.underlay.svg_matrix.join(" ")})`}
                href={scan2planApi.underlayImageUrl(sessionId, underlayCacheKey)}
                onError={() => setUnderlayImgFailed(true)}
              />
            )}
            {scene.underlay.dxf_segments_svg.map((dseg, idx) => (
              <line
                key={`dxf-${idx}`}
                x1={dseg.start_svg.x}
                y1={dseg.start_svg.y}
                x2={dseg.end_svg.x}
                y2={dseg.end_svg.y}
                stroke="#64748B"
                strokeWidth="1.1"
                data-dxf-layer={dseg.layer}
              />
            ))}
          </g>
        )}

        {/* Calibration overlay */}
        {layers.calibration &&
          scene.underlay &&
          scene.underlay.calibration_ref_a_svg &&
          scene.underlay.calibration_ref_b_svg && (
            <g id="layer-calibration" pointerEvents="none">
              <line
                x1={scene.underlay.calibration_ref_a_svg.x}
                y1={scene.underlay.calibration_ref_a_svg.y}
                x2={scene.underlay.calibration_ref_b_svg.x}
                y2={scene.underlay.calibration_ref_b_svg.y}
                stroke="#2563EB"
                strokeWidth="1.6"
                strokeDasharray="6 4"
                data-calibration-ref="A-B"
              />
              {(
                [
                  ["A", scene.underlay.calibration_ref_a_svg],
                  ["B", scene.underlay.calibration_ref_b_svg],
                ] as const
              ).map(([label, pt]) => (
                <g key={`cal-${label}`}>
                  <circle cx={pt.x} cy={pt.y} r="4.0" fill="#2563EB" />
                  <text
                    x={pt.x + 6}
                    y={pt.y - 6}
                    fontSize="10"
                    fontWeight="bold"
                    fill="#1D4ED8"
                  >
                    {label}
                  </text>
                </g>
              ))}
              {scene.underlay.control_checks.map((chk) => (
                <g key={chk.measurement_id}>
                  <line
                    x1={chk.start_svg.x}
                    y1={chk.start_svg.y}
                    x2={chk.end_svg.x}
                    y2={chk.end_svg.y}
                    stroke={chk.within_tolerance ? "#16A34A" : "#DC2626"}
                    strokeWidth="1.5"
                    strokeDasharray="4 3"
                    data-control-check-id={chk.measurement_id}
                  />
                  <text
                    x={(chk.start_svg.x + chk.end_svg.x) * 0.5 + 4}
                    y={(chk.start_svg.y + chk.end_svg.y) * 0.5 - 4}
                    fontSize="9"
                    fill={chk.within_tolerance ? "#15803D" : "#B91C1C"}
                  >
                    {chk.label_text_pl}
                  </text>
                </g>
              ))}
            </g>
          )}

        {/* Rooms layer */}
        {layers.rooms && (
          <g id="layer-rooms">
            {scene.rooms.map((room) => {
              if (room.polygon_svg.length < 3) return null;
              const sel = isSelected("room", room.id);
              const hov = isHovered("room", room.id);
              const violated = violationIds.has(room.id);
              const hasUnderlay = layers.underlay && scene.underlay?.calibrated;
              return (
                <polygon
                  key={room.id}
                  data-room-id={room.data_room_id}
                  data-room-name={room.name}
                  points={pointsAttr(room.polygon_svg)}
                  fill={
                    violated
                      ? "#FEE2E2"
                      : sel
                        ? "#DBEAFE"
                        : hov
                          ? "#EFF6FF"
                          : hasUnderlay
                            ? "#DBEAFE"
                            : "#F8FAFC"
                  }
                  fillOpacity={hasUnderlay && !sel && !hov ? 0.25 : 0.92}
                  stroke={violated ? "#DC2626" : sel ? "#2563EB" : "none"}
                  strokeWidth={sel || violated ? 1.8 : 0}
                  className="cursor-pointer transition-colors"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (pickingAnchorSegment) return;
                    onSelect({ kind: "room", id: room.id });
                  }}
                  onPointerEnter={() => setHovered({ kind: "room", id: room.id })}
                  onPointerLeave={() => setHovered(null)}
                />
              );
            })}
          </g>
        )}

        {/* Physical walls layer */}
        {layers.walls && (
          <g id="layer-walls">
            {scene.walls.map((wall) => {
              const sel = isSelected("wall", wall.id);
              const hov = isHovered("wall", wall.id);
              const violated = violationIds.has(wall.id);
              return (
                <g key={wall.id}>
                  {wall.polygon_svg && wall.polygon_svg.length >= 3 && (
                    <polygon
                      data-wall-id={wall.data_wall_id}
                      data-structural-type={wall.structural_type}
                      points={pointsAttr(wall.polygon_svg)}
                      fill={
                        violated
                          ? "#FCA5A5"
                          : sel
                            ? "#93C5FD"
                            : hov
                              ? "#BFDBFE"
                              : wall.status === "approved"
                                ? "#BBF7D0"
                                : "#CBD5E1"
                      }
                      stroke={
                        violated
                          ? "#B91C1C"
                          : sel
                            ? "#1D4ED8"
                            : wall.status === "approved"
                              ? "#15803D"
                              : "#1E293B"
                      }
                      strokeWidth={sel || violated ? 2.1 : 1.3}
                      className="cursor-pointer transition-colors"
                      onClick={(e) => {
                        e.stopPropagation();
                        if (pickingAnchorSegment) return;
                        onSelect({ kind: "wall", id: wall.id });
                      }}
                      onPointerEnter={() => setHovered({ kind: "wall", id: wall.id })}
                      onPointerLeave={() => setHovered(null)}
                    />
                  )}
                  {layers.wallAxes && wall.axis_start_svg && wall.axis_end_svg && (
                    <line
                      x1={wall.axis_start_svg.x}
                      y1={wall.axis_start_svg.y}
                      x2={wall.axis_end_svg.x}
                      y2={wall.axis_end_svg.y}
                      stroke="#475569"
                      strokeWidth="0.9"
                      strokeDasharray="6 3 1.5 3"
                      pointerEvents="none"
                    />
                  )}
                </g>
              );
            })}
          </g>
        )}

        {/* Boundary segments (internal room walls/faces) */}
        {layers.segments && (
          <g id="layer-segments">
            {scene.segments.map((seg) => {
              const sel = isSelected("segment", seg.id);
              const hov = isHovered("segment", seg.id);
              const violated = violationIds.has(seg.id);
              const baseColor = violated
                ? "#DC2626"
                : sel
                  ? "#2563EB"
                  : hov
                    ? "#3B82F6"
                    : statusStrokeColor(seg.status);
              return (
                <g key={seg.id}>
                  <line
                    data-segment-id={seg.data_segment_id}
                    x1={seg.start_svg.x}
                    y1={seg.start_svg.y}
                    x2={seg.end_svg.x}
                    y2={seg.end_svg.y}
                    stroke={baseColor}
                    strokeWidth={sel || violated ? 4.2 : hov ? 3.4 : 2.3}
                    strokeLinecap="round"
                    pointerEvents="none"
                  />
                  {/* Generous invisible hit target for easy CAD selection */}
                  <line
                    x1={seg.start_svg.x}
                    y1={seg.start_svg.y}
                    x2={seg.end_svg.x}
                    y2={seg.end_svg.y}
                    stroke="transparent"
                    strokeWidth="12"
                    strokeLinecap="round"
                    className="cursor-pointer"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (pickingAnchorSegment) return;
                      onSelect({ kind: "segment", id: seg.id });
                    }}
                    onPointerEnter={() => setHovered({ kind: "segment", id: seg.id })}
                    onPointerLeave={() => setHovered(null)}
                  />
                </g>
              );
            })}
          </g>
        )}

        {/* Openings layer (doors, windows, passages) */}
        {layers.openings && (
          <g id="layer-openings">
            {scene.openings.map((op) => {
              if (!op.start_svg || !op.end_svg) return null;
              const sel = isSelected("opening", op.id);
              const hov = isHovered("opening", op.id);
              const violated = violationIds.has(op.id);
              const accent = violated
                ? "#DC2626"
                : sel
                  ? "#2563EB"
                  : hov
                    ? "#3B82F6"
                    : op.opening_type === "door"
                      ? "#92400E"
                      : op.opening_type === "window"
                        ? "#0369A1"
                        : "#475569";

              const groupProps: Record<string, string> = {
                "data-opening-id": op.data_opening_id,
                "data-segment-id": op.segment_id,
              };
              if (op.data_door_id) groupProps["data-door-id"] = op.data_door_id;
              if (op.data_window_id) groupProps["data-window-id"] = op.data_window_id;

              return (
                <g
                  key={op.id}
                  {...groupProps}
                  className="cursor-pointer"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (pickingAnchorSegment) return;
                    onSelect({ kind: "opening", id: op.id });
                  }}
                  onPointerEnter={() => setHovered({ kind: "opening", id: op.id })}
                  onPointerLeave={() => setHovered(null)}
                >
                  {op.cutout_polygon_svg && op.cutout_polygon_svg.length >= 3 && (
                    <polygon
                      points={pointsAttr(op.cutout_polygon_svg)}
                      fill="#FFFFFF"
                      stroke="none"
                    />
                  )}
                  {/* Clear opening break on face */}
                  <line
                    x1={op.start_svg.x}
                    y1={op.start_svg.y}
                    x2={op.end_svg.x}
                    y2={op.end_svg.y}
                    stroke="#FFFFFF"
                    strokeWidth="5.0"
                  />
                  {op.opposite_start_svg && op.opposite_end_svg && (
                    <>
                      <line
                        x1={op.opposite_start_svg.x}
                        y1={op.opposite_start_svg.y}
                        x2={op.opposite_end_svg.x}
                        y2={op.opposite_end_svg.y}
                        stroke="#FFFFFF"
                        strokeWidth="5.0"
                      />
                      <line
                        x1={op.start_svg.x}
                        y1={op.start_svg.y}
                        x2={op.opposite_start_svg.x}
                        y2={op.opposite_start_svg.y}
                        stroke={accent}
                        strokeWidth={sel ? 2.2 : 1.5}
                      />
                      <line
                        x1={op.end_svg.x}
                        y1={op.end_svg.y}
                        x2={op.opposite_end_svg.x}
                        y2={op.opposite_end_svg.y}
                        stroke={accent}
                        strokeWidth={sel ? 2.2 : 1.5}
                      />
                    </>
                  )}
                  {op.opening_type === "window" && (
                    <line
                      x1={op.start_svg.x}
                      y1={op.start_svg.y}
                      x2={op.end_svg.x}
                      y2={op.end_svg.y}
                      stroke={accent}
                      strokeWidth={sel ? 3.2 : 2.2}
                    />
                  )}
                  {op.opening_type === "passage" && (
                    <line
                      x1={op.start_svg.x}
                      y1={op.start_svg.y}
                      x2={op.end_svg.x}
                      y2={op.end_svg.y}
                      stroke={accent}
                      strokeWidth={sel ? 2.4 : 1.6}
                      strokeDasharray="4 3"
                    />
                  )}
                  {op.opening_type === "door" &&
                    op.door_hinge_svg &&
                    op.door_leaf_tip_svg && (
                      <>
                        <line
                          x1={op.door_hinge_svg.x}
                          y1={op.door_hinge_svg.y}
                          x2={op.door_leaf_tip_svg.x}
                          y2={op.door_leaf_tip_svg.y}
                          stroke={accent}
                          strokeWidth={sel ? 2.6 : 1.9}
                        />
                        {op.door_arc_path_svg && (
                          <path
                            d={op.door_arc_path_svg}
                            fill="none"
                            stroke={accent}
                            strokeWidth="1.1"
                            strokeDasharray="3 2"
                          />
                        )}
                      </>
                    )}
                  {/* Wide hit target */}
                  <line
                    x1={op.start_svg.x}
                    y1={op.start_svg.y}
                    x2={op.end_svg.x}
                    y2={op.end_svg.y}
                    stroke="transparent"
                    strokeWidth="14"
                  />
                </g>
              );
            })}
          </g>
        )}

        {/* Dimensions layer */}
        {layers.dimensions && (
          <g id="layer-dimensions" pointerEvents="none">
            {scene.dimensions.map((dim) => (
              <g key={`dim-${dim.segment_id}`}>
                {dim.draw_extension_lines && dim.ext_start_a_svg && dim.ext_start_b_svg && (
                  <line
                    x1={dim.ext_start_a_svg.x}
                    y1={dim.ext_start_a_svg.y}
                    x2={dim.ext_start_b_svg.x}
                    y2={dim.ext_start_b_svg.y}
                    stroke="#94A3B8"
                    strokeWidth="0.8"
                  />
                )}
                {dim.draw_extension_lines && dim.ext_end_a_svg && dim.ext_end_b_svg && (
                  <line
                    x1={dim.ext_end_a_svg.x}
                    y1={dim.ext_end_a_svg.y}
                    x2={dim.ext_end_b_svg.x}
                    y2={dim.ext_end_b_svg.y}
                    stroke="#94A3B8"
                    strokeWidth="0.8"
                  />
                )}
                <line
                  x1={dim.start_svg.x}
                  y1={dim.start_svg.y}
                  x2={dim.end_svg.x}
                  y2={dim.end_svg.y}
                  stroke="#64748B"
                  strokeWidth="0.9"
                />
                <circle cx={dim.start_svg.x} cy={dim.start_svg.y} r="1.8" fill="#64748B" />
                <circle cx={dim.end_svg.x} cy={dim.end_svg.y} r="1.8" fill="#64748B" />
                <text
                  x={dim.label_x_svg}
                  y={dim.label_y_svg}
                  textAnchor="middle"
                  fontSize="10"
                  fill="#334155"
                  transform={`rotate(${dim.label_angle_deg.toFixed(2)} ${dim.label_x_svg.toFixed(2)} ${dim.label_y_svg.toFixed(2)})`}
                >
                  {dim.label_text_pl}
                </text>
              </g>
            ))}
          </g>
        )}

        {/* Room labels */}
        {layers.labels && (
          <g id="layer-labels" pointerEvents="none">
            {scene.rooms.map((room) => {
              if (!room.label_point_svg) return null;
              return (
                <g key={`lbl-${room.id}`}>
                  <text
                    x={room.label_point_svg.x}
                    y={room.label_point_svg.y - 4}
                    textAnchor="middle"
                    fontSize="13"
                    fontWeight="bold"
                    fill="#0F172A"
                  >
                    {room.name}
                  </text>
                  {room.area_label_pl && (
                    <text
                      x={room.label_point_svg.x}
                      y={room.label_point_svg.y + 13}
                      textAnchor="middle"
                      fontSize="11"
                      fill="#334155"
                    >
                      {room.area_label_pl}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        )}

        {/* Proposed edit preview ghost overlay (aligned to base scene transform) */}
        {preview && (
          <g id="layer-preview" pointerEvents="none">
            {proposedScene && previewAlignment && (
              <g
                id="layer-preview-geometry"
                transform={`translate(${previewAlignment.tx.toFixed(4)} ${previewAlignment.ty.toFixed(4)}) scale(${previewAlignment.r.toFixed(6)})`}
              >
                {proposedScene.rooms.map((room) =>
                  room.polygon_svg.length >= 3 ? (
                    <polygon
                      key={`prev-r-${room.id}`}
                      points={pointsAttr(room.polygon_svg)}
                      fill={preview.can_apply ? "#3B82F6" : "#EF4444"}
                      fillOpacity="0.12"
                      stroke={preview.can_apply ? "#2563EB" : "#DC2626"}
                      strokeWidth="2.0"
                      strokeDasharray="6 4"
                    />
                  ) : null,
                )}
                {proposedScene.walls.map((wall) =>
                  wall.polygon_svg && wall.polygon_svg.length >= 3 ? (
                    <polygon
                      key={`prev-w-${wall.id}`}
                      points={pointsAttr(wall.polygon_svg)}
                      fill="none"
                      stroke={preview.can_apply ? "#1D4ED8" : "#B91C1C"}
                      strokeWidth="1.4"
                      strokeDasharray="4 3"
                    />
                  ) : null,
                )}
                {proposedScene.segments.map((seg) => (
                  <line
                    key={`prev-s-${seg.id}`}
                    x1={seg.start_svg.x}
                    y1={seg.start_svg.y}
                    x2={seg.end_svg.x}
                    y2={seg.end_svg.y}
                    stroke={preview.can_apply ? "#2563EB" : "#DC2626"}
                    strokeWidth="2.2"
                    strokeDasharray="7 4"
                  />
                ))}
              </g>
            )}
            {previewAlignment &&
              preview.moved_vertices.map((mv) => {
                const oldV = scene.vertices.find((v) => v.id === mv.vertex_id);
                const newV = proposedScene?.vertices.find((v) => v.id === mv.vertex_id);
                if (!oldV || !newV) return null;
                const alignedNewX = newV.x_svg * previewAlignment.r + previewAlignment.tx;
                const alignedNewY = newV.y_svg * previewAlignment.r + previewAlignment.ty;
                return (
                  <g key={`prev-mv-${mv.vertex_id}`}>
                    <line
                      x1={oldV.x_svg}
                      y1={oldV.y_svg}
                      x2={alignedNewX}
                      y2={alignedNewY}
                      stroke="#2563EB"
                      strokeWidth="2.0"
                      markerEnd="url(#preview-arrow)"
                    />
                    <circle
                      cx={alignedNewX}
                      cy={alignedNewY}
                      r="5.0"
                      fill="#FFFFFF"
                      stroke="#2563EB"
                      strokeWidth="2.2"
                    />
                  </g>
                );
              })}
          </g>
        )}

        {/* Vertices layer */}
        {(layers.vertices || pickingAnchorSegment !== null) && (
          <g id="layer-vertices">
            {scene.vertices.map((v) => {
              const isPickCandidate = pickVertexIds?.has(v.id) ?? false;
              const sel = isSelected("vertex", v.id);
              const hov = isHovered("vertex", v.id);
              const violated = violationIds.has(v.id);
              if (!layers.vertices && !isPickCandidate) return null;
              return (
                <g key={v.id}>
                  {(sel || isPickCandidate || violated) && (
                    <circle
                      cx={v.x_svg}
                      cy={v.y_svg}
                      r={isPickCandidate ? 11 : 8}
                      fill={violated ? "#FEE2E2" : "#DBEAFE"}
                      fillOpacity="0.6"
                      stroke={violated ? "#DC2626" : "#2563EB"}
                      strokeWidth="1.5"
                      strokeDasharray={isPickCandidate ? "3 2" : undefined}
                      pointerEvents="none"
                    />
                  )}
                  <circle
                    data-vertex-id={v.data_vertex_id}
                    cx={v.x_svg}
                    cy={v.y_svg}
                    r={sel || hov || isPickCandidate ? 5.6 : 4.0}
                    fill={violated ? "#DC2626" : vertexFillColor(v.status)}
                    stroke="#FFFFFF"
                    strokeWidth="1.4"
                    className="cursor-pointer"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (pickingAnchorSegment) {
                        if (isPickCandidate) onPickAnchorVertex(v.id);
                        return;
                      }
                      onSelect({ kind: "vertex", id: v.id });
                    }}
                    onPointerEnter={() => setHovered({ kind: "vertex", id: v.id })}
                    onPointerLeave={() => setHovered(null)}
                  />
                  {(sel || hov || isPickCandidate) && (
                    <text
                      x={v.x_svg + 8}
                      y={v.y_svg - 8}
                      fontSize="10"
                      fontWeight="bold"
                      fill="#0F172A"
                      pointerEvents="none"
                    >
                      {v.id}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        )}
      </svg>

      {/* Live cursor readout (meters, Y up) */}
      <div className="pointer-events-none absolute bottom-2 left-2.5 z-10 flex items-center gap-3 rounded border border-slate-300 bg-white/95 px-2 py-0.5 text-[10px] font-medium text-slate-700 tabular-nums shadow-xs">
        {cursorModelPt ? (
          <span>
            X: {formatPlNumber(cursorModelPt.x, 2)} m &nbsp; Y: {formatPlNumber(cursorModelPt.y, 2)} m
          </span>
        ) : (
          <span>Układ: X w prawo, Y w górę [m]</span>
        )}
        <span className="text-slate-400">|</span>
        <span className="text-slate-500">Kółko: zoom · Przeciągnij tło: pan</span>
      </div>

      {/* Draft underlay warning if raster failed to load */}
      {underlayImgFailed && (
        <div className="absolute bottom-2 right-2.5 z-10 rounded border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[10px] font-medium text-amber-900">
          Nie udało się wczytać obrazu podkładu archiwalnego.
        </div>
      )}
    </div>
  );
}
