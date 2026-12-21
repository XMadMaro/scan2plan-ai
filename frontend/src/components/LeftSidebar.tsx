import {
  ChevronDown,
  ChevronRight,
  CircleDot,
  DoorOpen,
  FileJson2,
  FolderOpen,
  Image as ImageIcon,
  Layers,
  RefreshCw,
  Square,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { OPENING_TYPE_LABELS } from "@/lib/labels";
import { formatPlNumber } from "@/lib/numbers";
import { cn } from "@/lib/utils";
import type {
  LayerVisibility,
  ProjectSummary,
  SceneDTO,
  SelectedEntity,
} from "@/types/api";

interface LeftSidebarProps {
  projects: ProjectSummary[];
  activeProjectPath: string | null;
  loadingProjects: boolean;
  busy: boolean;
  onRefreshProjects: () => void;
  onSelectProject: (relativePath: string) => void;
  scene: SceneDTO | null;
  selected: SelectedEntity | null;
  onSelectEntity: (entity: SelectedEntity) => void;
  layers: LayerVisibility;
  onUpdateLayers: (patch: Partial<LayerVisibility>) => void;
}

function SectionHeader({
  title,
  count,
  open,
  onToggle,
}: {
  title: string;
  count?: number;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className="flex w-full items-center justify-between bg-slate-100 px-2.5 py-1.5 text-[11px] font-semibold tracking-wide text-slate-700 uppercase hover:bg-slate-200/70 border-b border-slate-200 cursor-pointer"
    >
      <span className="flex items-center gap-1">
        {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
        {title}
      </span>
      {count !== undefined && (
        <span className="rounded bg-slate-200 px-1 text-[10px] font-medium text-slate-600 tabular-nums">
          {count}
        </span>
      )}
    </button>
  );
}

export function LeftSidebar({
  projects,
  activeProjectPath,
  loadingProjects,
  busy,
  onRefreshProjects,
  onSelectProject,
  scene,
  selected,
  onSelectEntity,
  layers,
  onUpdateLayers,
}: LeftSidebarProps) {
  const [openProjects, setOpenProjects] = React.useState(true);
  const [openRooms, setOpenRooms] = React.useState(true);
  const [openWalls, setOpenWalls] = React.useState(false);
  const [openSegments, setOpenSegments] = React.useState(false);
  const [openOpenings, setOpenOpenings] = React.useState(true);
  const [openVertices, setOpenVertices] = React.useState(false);
  const [openLayers, setOpenLayers] = React.useState(true);

  const isSelected = (kind: SelectedEntity["kind"], id: string) =>
    selected?.kind === kind && selected.id === id;

  return (
    <aside className="flex h-full w-60 shrink-0 flex-col border-r border-slate-300 bg-white overflow-y-auto">
      {/* Projects list */}
      <div className="border-b border-slate-200">
        <div className="flex items-center justify-between bg-slate-100 pr-1.5 border-b border-slate-200">
          <button
            type="button"
            onClick={() => setOpenProjects((v) => !v)}
            className="flex flex-1 items-center gap-1 px-2.5 py-1.5 text-[11px] font-semibold tracking-wide text-slate-700 uppercase cursor-pointer"
          >
            {openProjects ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
            <FolderOpen className="h-3 w-3 mr-0.5 text-slate-500" />
            Projekty ({projects.length})
          </button>
          <button
            type="button"
            onClick={onRefreshProjects}
            title="Odśwież listę projektów"
            aria-label="Odśwież listę projektów"
            className="rounded p-1 text-slate-500 hover:bg-slate-200 hover:text-slate-900 cursor-pointer"
          >
            <RefreshCw className={cn("h-3 w-3", loadingProjects && "animate-spin")} />
          </button>
        </div>
        {openProjects && (
          <div className="max-h-48 overflow-y-auto divide-y divide-slate-100">
            {projects.length === 0 ? (
              <p className="px-3 py-2 text-[11px] text-slate-500">
                Brak plików modeli Apartment w katalogu roboczym.
              </p>
            ) : (
              projects.map((p) => {
                const active = p.relative_path === activeProjectPath;
                return (
                  <button
                    key={p.relative_path}
                    type="button"
                    disabled={busy}
                    onClick={() => onSelectProject(p.relative_path)}
                    className={cn(
                      "flex w-full flex-col gap-0.5 px-2.5 py-1.5 text-left text-xs transition-colors cursor-pointer disabled:opacity-55 disabled:cursor-not-allowed",
                      active ? "bg-blue-50 text-blue-950" : "hover:bg-slate-50 text-slate-800",
                    )}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="flex min-w-0 items-center gap-1 font-medium truncate">
                        <FileJson2
                          className={cn("h-3 w-3 shrink-0", active ? "text-blue-600" : "text-slate-400")}
                        />
                        <span className="truncate">{p.relative_path}</span>
                      </span>
                      {!p.is_valid_apartment && <Badge variant="danger">Błąd</Badge>}
                    </div>
                    <div className="flex items-center justify-between text-[10px] text-slate-500 pl-4">
                      <span>
                        {p.room_count} pom. · v{p.schema_version}
                      </span>
                      {p.has_underlay && (
                        <span className="inline-flex items-center gap-0.5 text-blue-700">
                          <ImageIcon className="h-2.5 w-2.5" />
                          podkład
                        </span>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        )}
      </div>

      {/* Model tree */}
      {scene && (
        <>
          <SectionHeader
            title="Pomieszczenia"
            count={scene.rooms.length}
            open={openRooms}
            onToggle={() => setOpenRooms((v) => !v)}
          />
          {openRooms && (
            <div className="py-0.5 divide-y divide-slate-100 border-b border-slate-200">
              {scene.rooms.map((r) => (
                <button
                  key={r.id}
                  type="button"
                  onClick={() => onSelectEntity({ kind: "room", id: r.id })}
                  className={cn(
                    "flex w-full items-center justify-between px-3 py-1 text-xs cursor-pointer",
                    isSelected("room", r.id)
                      ? "bg-blue-50 font-semibold text-blue-800"
                      : "text-slate-800 hover:bg-slate-50",
                  )}
                >
                  <span className="flex items-center gap-1.5 truncate">
                    <Square className="h-3 w-3 shrink-0 text-slate-500" />
                    <span className="truncate">{r.name}</span>
                  </span>
                  <span className="text-[10px] text-slate-500 tabular-nums shrink-0 ml-1">
                    {r.area_label_pl ?? "—"}
                  </span>
                </button>
              ))}
            </div>
          )}

          {scene.walls.length > 0 && (
            <>
              <SectionHeader
                title="Ściany fizyczne"
                count={scene.walls.length}
                open={openWalls}
                onToggle={() => setOpenWalls((v) => !v)}
              />
              {openWalls && (
                <div className="max-h-40 overflow-y-auto py-0.5 divide-y divide-slate-100 border-b border-slate-200">
                  {scene.walls.map((w) => (
                    <button
                      key={w.id}
                      type="button"
                      onClick={() => onSelectEntity({ kind: "wall", id: w.id })}
                      className={cn(
                        "flex w-full items-center justify-between px-3 py-1 text-[11px] cursor-pointer",
                        isSelected("wall", w.id)
                          ? "bg-blue-50 font-semibold text-blue-800"
                          : "text-slate-700 hover:bg-slate-50",
                      )}
                    >
                      <span className="truncate font-mono">{w.id}</span>
                      <span className="text-[10px] text-slate-500 tabular-nums shrink-0">
                        {w.thickness_m !== null ? `${formatPlNumber(w.thickness_m * 100, 0)} cm` : "brak"}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </>
          )}

          <SectionHeader
            title="Odcinki obrysu"
            count={scene.segments.length}
            open={openSegments}
            onToggle={() => setOpenSegments((v) => !v)}
          />
          {openSegments && (
            <div className="max-h-40 overflow-y-auto py-0.5 divide-y divide-slate-100 border-b border-slate-200">
              {scene.segments.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => onSelectEntity({ kind: "segment", id: s.id })}
                  className={cn(
                    "flex w-full items-center justify-between px-3 py-1 text-[11px] cursor-pointer",
                    isSelected("segment", s.id)
                      ? "bg-blue-50 font-semibold text-blue-800"
                      : "text-slate-700 hover:bg-slate-50",
                  )}
                >
                  <span className="truncate font-mono">{s.id}</span>
                  <span className="text-[10px] text-slate-500 tabular-nums shrink-0">
                    {s.length_label_pl}
                  </span>
                </button>
              ))}
            </div>
          )}

          <SectionHeader
            title="Otwory"
            count={scene.openings.length}
            open={openOpenings}
            onToggle={() => setOpenOpenings((v) => !v)}
          />
          {openOpenings && (
            <div className="max-h-36 overflow-y-auto py-0.5 divide-y divide-slate-100 border-b border-slate-200">
              {scene.openings.length === 0 ? (
                <p className="px-3 py-1.5 text-[11px] text-slate-500">
                  Brak otworów. Wybierz odcinek, aby dodać drzwi lub okno.
                </p>
              ) : (
                scene.openings.map((op) => (
                  <button
                    key={op.id}
                    type="button"
                    onClick={() => onSelectEntity({ kind: "opening", id: op.id })}
                    className={cn(
                      "flex w-full items-center justify-between px-3 py-1 text-[11px] cursor-pointer",
                      isSelected("opening", op.id)
                        ? "bg-blue-50 font-semibold text-blue-800"
                        : "text-slate-700 hover:bg-slate-50",
                    )}
                  >
                    <span className="flex items-center gap-1 truncate">
                      <DoorOpen className="h-3 w-3 shrink-0 text-slate-500" />
                      <span className="truncate font-mono">{op.id}</span>
                    </span>
                    <span className="text-[10px] text-slate-500 shrink-0">
                      {OPENING_TYPE_LABELS[op.opening_type]}
                    </span>
                  </button>
                ))
              )}
            </div>
          )}

          <SectionHeader
            title="Narożniki"
            count={scene.vertices.length}
            open={openVertices}
            onToggle={() => setOpenVertices((v) => !v)}
          />
          {openVertices && (
            <div className="max-h-36 overflow-y-auto py-0.5 divide-y divide-slate-100 border-b border-slate-200">
              {scene.vertices.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  onClick={() => onSelectEntity({ kind: "vertex", id: v.id })}
                  className={cn(
                    "flex w-full items-center justify-between px-3 py-1 text-[11px] cursor-pointer",
                    isSelected("vertex", v.id)
                      ? "bg-blue-50 font-semibold text-blue-800"
                      : "text-slate-700 hover:bg-slate-50",
                  )}
                >
                  <span className="flex items-center gap-1 font-mono">
                    <CircleDot className="h-3 w-3 text-slate-400" />
                    {v.id}
                  </span>
                  <span className="text-[10px] text-slate-500 tabular-nums">
                    ({formatPlNumber(v.x_m, 2)}; {formatPlNumber(v.y_m, 2)})
                  </span>
                </button>
              ))}
            </div>
          )}
        </>
      )}

      {/* Layer controls */}
      <div className="border-t border-slate-200 mt-auto">
        <button
          type="button"
          onClick={() => setOpenLayers((v) => !v)}
          className="flex w-full items-center gap-1 bg-slate-100 px-2.5 py-1.5 text-[11px] font-semibold tracking-wide text-slate-700 uppercase border-b border-slate-200 cursor-pointer"
        >
          {openLayers ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          <Layers className="h-3 w-3 mr-0.5 text-slate-500" />
          Warstwy
        </button>
        {openLayers && (
          <div className="space-y-1.5 px-3 py-2 text-xs text-slate-700">
            {(
              [
                ["rooms", "Obrysy pomieszczeń"],
                ["walls", "Ściany fizyczne"],
                ["wallAxes", "Osie ścian"],
                ["segments", "Odcinki obrysu"],
                ["openings", "Drzwi, okna, przejścia"],
                ["dimensions", "Wymiary"],
                ["labels", "Nazwy i powierzchnie"],
                ["vertices", "Narożniki"],
                ["grid", "Siatka metryczna"],
              ] as const
            ).map(([key, label]) => (
              <label key={key} className="flex items-center justify-between gap-2 cursor-pointer">
                <span className="text-[11px]">{label}</span>
                <Switch
                  checked={layers[key]}
                  aria-label={label}
                  onCheckedChange={(checked) => onUpdateLayers({ [key]: checked })}
                />
              </label>
            ))}

            {scene?.underlay && (
              <div className="mt-2 space-y-1.5 border-t border-slate-200 pt-2">
                <label className="flex items-center justify-between gap-2 cursor-pointer">
                  <span className="text-[11px] font-medium text-blue-800">Podkład archiwalny</span>
                  <Switch
                    checked={layers.underlay}
                    aria-label="Podkład archiwalny"
                    onCheckedChange={(checked) => onUpdateLayers({ underlay: checked })}
                  />
                </label>
                <label className="flex items-center justify-between gap-2 cursor-pointer">
                  <span className="text-[11px]">Linie kalibracji A–B</span>
                  <Switch
                    checked={layers.calibration}
                    aria-label="Linie kalibracji A–B"
                    onCheckedChange={(checked) => onUpdateLayers({ calibration: checked })}
                  />
                </label>
                <div className="space-y-0.5 pt-0.5">
                  <div className="flex justify-between text-[10px] text-slate-500">
                    <span>Przezroczystość podkładu</span>
                    <span className="tabular-nums">
                      {Math.round(layers.underlayOpacity * 100)}%
                    </span>
                  </div>
                  <Slider
                    min={0}
                    max={100}
                    step={5}
                    aria-label="Przezroczystość podkładu"
                    value={Math.round(layers.underlayOpacity * 100)}
                    onValueChange={(val) => onUpdateLayers({ underlayOpacity: val / 100 })}
                  />
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
