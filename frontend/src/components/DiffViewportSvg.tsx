import { AlertTriangle, Maximize2, ZoomIn, ZoomOut } from "lucide-react";
import * as React from "react";
import { Button } from "@/components/ui/button";
import { DIFF_VIEW_LABELS } from "@/lib/labels";
import type {
  DiffSceneDTO,
  DiffSceneWall,
  OpeningChangeKind,
  ScenePolygonShape,
} from "@/types/api";

interface DiffViewportSvgProps {
  scene: DiffSceneDTO;
  selectedDiffId?: string | null;
  onSelectDiffId?: (diffId: string | null) => void;
}

const WALL_STYLE_MAP: Record<
  DiffSceneWall["layer_kind"],
  { stroke: string; fill: string; dash?: string }
> = {
  existing: { stroke: "#475569", fill: "#cbd5e1" },
  demolished: { stroke: "#b91c1c", fill: "url(#diff-hatch-diagonal-demo)", dash: "8 4" },
  added: { stroke: "#15803d", fill: "url(#diff-hatch-cross-new)" },
};

const HATCH_FILL_MAP: Record<string, string> = {
  none: "#cbd5e1",
  diagonal_demo: "url(#diff-hatch-diagonal-demo)",
  cross_new: "url(#diff-hatch-cross-new)",
  dashed_mod: "url(#diff-hatch-dashed-mod)",
};

const OPENING_STYLE_MAP: Record<OpeningChangeKind, { stroke: string; dash?: string }> = {
  unchanged: { stroke: "#475569" },
  modified: { stroke: "#b45309", dash: "4 3" },
  removed: { stroke: "#b91c1c", dash: "6 3" },
  bricked_up: { stroke: "#991b1b", dash: "3 2" },
  added: { stroke: "#15803d" },
  pierced: { stroke: "#166534", dash: "10 2" },
};

function shapeToPath(shape: ScenePolygonShape): string {
  const rings = [shape.exterior, ...shape.holes];
  const segments: string[] = [];
  for (const ring of rings) {
    const first = ring[0];
    if (!first || ring.length < 3) continue;
    const cmds = [`M ${first.x.toFixed(2)} ${first.y.toFixed(2)}`];
    for (let i = 1; i < ring.length; i += 1) {
      const pt = ring[i];
      if (!pt) continue;
      cmds.push(`L ${pt.x.toFixed(2)} ${pt.y.toFixed(2)}`);
    }
    cmds.push("Z");
    segments.push(cmds.join(" "));
  }
  return segments.join(" ");
}

export function DiffViewportSvg({
  scene,
  selectedDiffId = null,
  onSelectDiffId,
}: DiffViewportSvgProps) {
  const [zoom, setZoom] = React.useState(1);
  const [pan, setPan] = React.useState({ x: 0, y: 0 });
  const svgRef = React.useRef<SVGSVGElement | null>(null);
  const dragRef = React.useRef<{
    x: number;
    y: number;
    px: number;
    py: number;
    moved: boolean;
  } | null>(null);
  const suppressClickRef = React.useRef(false);

  // Reset view when switching between projects or viewbox changes.
  React.useEffect(() => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  }, [scene.baseline_project_id, scene.target_project_id, scene.viewbox.width, scene.viewbox.height]);

  // Native non-passive wheel listener so preventDefault() stops page scrolling cleanly (no console warning).
  React.useEffect(() => {
    const el = svgRef.current;
    if (!el) return;
    const onNativeWheel = (e: WheelEvent) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
      setZoom((prev) => Math.max(0.25, Math.min(12, prev * factor)));
    };
    el.addEventListener("wheel", onNativeWheel, { passive: false });
    return () => el.removeEventListener("wheel", onNativeWheel);
  }, []);

  const vb = scene.viewbox;
  const effW = vb.width / zoom;
  const effH = vb.height / zoom;
  const effX = vb.x + (vb.width - effW) / 2 + pan.x;
  const effY = vb.y + (vb.height - effH) / 2 + pan.y;

  const handleMouseDown = (e: React.MouseEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    suppressClickRef.current = false;
    dragRef.current = { x: e.clientX, y: e.clientY, px: pan.x, py: pan.y, moved: false };
  };

  const handleMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
    const start = dragRef.current;
    if (!start) return;
    if (Math.hypot(e.clientX - start.x, e.clientY - start.y) > 3) {
      start.moved = true;
    }
    const svg = e.currentTarget;
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const scaleX = effW / rect.width;
    const scaleY = effH / rect.height;
    setPan({
      x: start.px - (e.clientX - start.x) * scaleX,
      y: start.py - (e.clientY - start.y) * scaleY,
    });
  };

  const handleMouseUp = () => {
    if (dragRef.current?.moved) {
      suppressClickRef.current = true;
    }
    dragRef.current = null;
  };

  const selectIfNotDragged = (diffId: string | null) => {
    if (suppressClickRef.current) {
      suppressClickRef.current = false;
      return;
    }
    onSelectDiffId?.(diffId);
  };

  const orderedWalls = [...scene.walls].sort((a, b) => {
    const rank = { existing: 0, demolished: 1, added: 2 };
    return rank[a.layer_kind] - rank[b.layer_kind];
  });

  return (
    <div className="relative flex h-full min-h-[260px] flex-1 flex-col bg-slate-50 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-3 py-1.5 text-[11px]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-slate-900">{DIFF_VIEW_LABELS[scene.view_mode]}</span>
          <span className="rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
            {scene.draft_notice}
          </span>
        </div>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            title="Powiększ"
            aria-label="Powiększ rzut różnicowy"
            onClick={() => setZoom((z) => Math.min(12, z * 1.25))}
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="Pomniejsz"
            aria-label="Pomniejsz rzut różnicowy"
            onClick={() => setZoom((z) => Math.max(0.25, z / 1.25))}
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="Dopasuj widok"
            aria-label="Dopasuj rzut różnicowy"
            onClick={() => {
              setZoom(1);
              setPan({ x: 0, y: 0 });
            }}
          >
            <Maximize2 className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      {scene.coordinate_frame_warning && (
        <div
          role="alert"
          className="flex items-start gap-2 border-b border-amber-300 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-950"
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" />
          <span>{scene.coordinate_frame_warning}</span>
        </div>
      )}

      <div className="relative flex-1 min-h-0">
        <svg
          ref={svgRef}
          data-testid="diff-viewport-svg"
          data-view-mode={scene.view_mode}
          data-coordinate-system={scene.coordinate_system}
          viewBox={`${effX.toFixed(2)} ${effY.toFixed(2)} ${effW.toFixed(2)} ${effH.toFixed(2)}`}
          className="h-full w-full cursor-grab active:cursor-grabbing select-none"
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          onMouseLeave={handleMouseUp}
          onClick={(e) => {
            if (e.target === e.currentTarget) selectIfNotDragged(null);
          }}
        >
          <defs>
            <pattern
              id="diff-hatch-diagonal-demo"
              width="10"
              height="10"
              patternUnits="userSpaceOnUse"
              patternTransform="rotate(45)"
            >
              <rect x="0" y="0" width="10" height="10" fill="#fee2e2" />
              <line x1="0" y1="0" x2="0" y2="10" stroke="#b91c1c" strokeWidth="2" />
            </pattern>
            <pattern
              id="diff-hatch-cross-new"
              width="10"
              height="10"
              patternUnits="userSpaceOnUse"
            >
              <rect x="0" y="0" width="10" height="10" fill="#dcfce7" />
              <line x1="0" y1="0" x2="10" y2="10" stroke="#15803d" strokeWidth="1.2" />
              <line x1="10" y1="0" x2="0" y2="10" stroke="#15803d" strokeWidth="1.2" />
            </pattern>
            <pattern
              id="diff-hatch-dashed-mod"
              width="8"
              height="8"
              patternUnits="userSpaceOnUse"
            >
              <rect x="0" y="0" width="8" height="8" fill="#fef3c7" />
              <line x1="0" y1="4" x2="8" y2="4" stroke="#b45309" strokeWidth="1.5" strokeDasharray="3 2" />
            </pattern>
          </defs>

          <g data-layer="diff-rooms">
            {scene.rooms.map((room) => {
              const isSelected = selectedDiffId === room.diff_id;
              const fill =
                room.change_kind === "added"
                  ? "rgba(220,252,231,0.65)"
                  : room.change_kind === "removed"
                    ? "rgba(254,226,226,0.65)"
                    : room.change_kind === "modified"
                      ? "rgba(254,243,199,0.55)"
                      : "rgba(241,245,249,0.75)";
              const stroke =
                room.change_kind === "added"
                  ? "#15803d"
                  : room.change_kind === "removed"
                    ? "#b91c1c"
                    : room.change_kind === "modified"
                      ? "#b45309"
                      : "#94a3b8";
              const dash =
                room.change_kind === "removed"
                  ? "6 4"
                  : room.change_kind === "modified"
                    ? "4 3"
                    : undefined;
              return (
                <g
                  key={room.diff_id}
                  data-diff-id={room.diff_id}
                  data-change-kind={room.change_kind}
                  data-matched-by={room.matched_by}
                  className="cursor-pointer"
                  onClick={(e) => {
                    e.stopPropagation();
                    selectIfNotDragged(room.diff_id);
                  }}
                >
                  <path
                    d={shapeToPath(room.polygon_svg)}
                    fill={fill}
                    fillRule="evenodd"
                    stroke={isSelected ? "#2563eb" : stroke}
                    strokeWidth={isSelected ? 2.5 : 1.1}
                    strokeDasharray={dash}
                  />
                  {room.label_point_svg && (
                    <text
                      x={room.label_point_svg.x}
                      y={room.label_point_svg.y}
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fontSize="11"
                      fontWeight={isSelected ? 700 : 600}
                      fill="#1e293b"
                      paintOrder="stroke"
                      stroke="#ffffff"
                      strokeWidth="3.5"
                      strokeLinejoin="round"
                    >
                      {room.label_pl}
                    </text>
                  )}
                </g>
              );
            })}
          </g>

          <g data-layer="diff-walls">
            {orderedWalls.map((wall, idx) => {
              const style = WALL_STYLE_MAP[wall.layer_kind];
              const isSelected = selectedDiffId === wall.diff_id;
              const strokeColor = isSelected ? "#2563eb" : style.stroke;
              const key = `${wall.diff_id}-${wall.layer_kind}-${idx}`;
              if (wall.polygon_svg) {
                const hatchFill =
                  wall.hatch_pattern && wall.hatch_pattern !== "none"
                    ? HATCH_FILL_MAP[wall.hatch_pattern] ?? style.fill
                    : style.fill;
                return (
                  <path
                    key={key}
                    data-diff-id={wall.diff_id}
                    data-layer-kind={wall.layer_kind}
                    data-matched-by={wall.matched_by}
                    d={shapeToPath(wall.polygon_svg)}
                    fill={hatchFill}
                    fillRule="evenodd"
                    stroke={strokeColor}
                    strokeWidth={isSelected ? 2.8 : wall.has_warning ? 2.2 : 1.2}
                    strokeDasharray={style.dash}
                    className="cursor-pointer"
                    onClick={(e) => {
                      e.stopPropagation();
                      selectIfNotDragged(wall.diff_id);
                    }}
                  />
                );
              }
              if (wall.axis_start_svg && wall.axis_end_svg) {
                return (
                  <line
                    key={key}
                    data-diff-id={wall.diff_id}
                    data-layer-kind={wall.layer_kind}
                    data-matched-by={wall.matched_by}
                    x1={wall.axis_start_svg.x}
                    y1={wall.axis_start_svg.y}
                    x2={wall.axis_end_svg.x}
                    y2={wall.axis_end_svg.y}
                    stroke={strokeColor}
                    strokeWidth={isSelected ? 4.5 : wall.has_warning ? 4 : 3}
                    strokeDasharray={style.dash ?? "2 2"}
                    strokeLinecap="round"
                    className="cursor-pointer"
                    onClick={(e) => {
                      e.stopPropagation();
                      selectIfNotDragged(wall.diff_id);
                    }}
                  />
                );
              }
              return null;
            })}
          </g>

          <g data-layer="diff-openings">
            {scene.openings.map((op) => {
              const style = OPENING_STYLE_MAP[op.change_kind];
              const isSelected = selectedDiffId === op.diff_id;
              return (
                <g
                  key={op.diff_id}
                  data-diff-id={op.diff_id}
                  data-change-kind={op.change_kind}
                  data-matched-by={op.matched_by}
                  className="cursor-pointer"
                  onClick={(e) => {
                    e.stopPropagation();
                    selectIfNotDragged(op.diff_id);
                  }}
                >
                  <line
                    x1={op.start_svg.x}
                    y1={op.start_svg.y}
                    x2={op.end_svg.x}
                    y2={op.end_svg.y}
                    stroke={isSelected ? "#2563eb" : style.stroke}
                    strokeWidth={isSelected ? 6 : op.has_warning ? 5 : 4}
                    strokeDasharray={style.dash}
                    strokeLinecap="butt"
                  />
                  <text
                    x={op.label_svg.x}
                    y={op.label_svg.y}
                    textAnchor="middle"
                    dominantBaseline="central"
                    fontSize="9.5"
                    fontWeight={600}
                    fill={isSelected ? "#1d4ed8" : style.stroke}
                    paintOrder="stroke"
                    stroke="#ffffff"
                    strokeWidth="4"
                    strokeLinejoin="round"
                  >
                    {op.label_pl}
                  </text>
                </g>
              );
            })}
          </g>
        </svg>

        {scene.legend_items.length > 0 && (
          <div className="pointer-events-none absolute bottom-2 left-2 flex flex-wrap gap-2 rounded border border-slate-300 bg-white/95 px-2.5 py-1.5 text-[10px] text-slate-700 shadow-sm">
            {scene.legend_items.map((item) => (
              <span key={item.kind_key} className="flex items-center gap-1.5">
                <svg width="16" height="12" aria-hidden="true" className="shrink-0">
                  <rect
                    x="1"
                    y="1"
                    width="14"
                    height="10"
                    fill={
                      item.hatch_pattern !== "none"
                        ? HATCH_FILL_MAP[item.hatch_pattern] ?? item.fill_hex
                        : item.fill_hex
                    }
                    stroke={item.stroke_hex}
                    strokeWidth="1.2"
                    strokeDasharray={item.stroke_dasharray ?? undefined}
                  />
                </svg>
                <span>{item.label_pl}</span>
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
