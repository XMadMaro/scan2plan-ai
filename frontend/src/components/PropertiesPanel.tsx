import {
  AlertTriangle,
  Crosshair,
  Eye,
  Lock,
  Plus,
  Trash2,
  Unlock,
} from "lucide-react";
import * as React from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import {
  ALL_STATUS_OPTIONS,
  EDIT_SOURCE_OPTIONS,
  EDIT_STATUS_OPTIONS,
  OPENING_OPTIONS,
  OPENING_TYPE_LABELS,
  SOURCE_LABELS,
  STATUS_LABELS,
  STRUCTURAL_OPTIONS,
  STRUCTURAL_TYPE_LABELS,
  SWING_LABELS,
  SWING_OPTIONS,
  statusBadgeVariant,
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
  EditOperation,
  MeasurementSource,
  OpeningType,
  SceneDTO,
  SceneOpening,
  SceneRoom,
  SceneSegment,
  SceneVertex,
  SceneWall,
  SelectedEntity,
  StructuralType,
  SwingDirection,
  VerificationStatus,
} from "@/types/api";

interface PropertiesPanelProps {
  scene: SceneDTO;
  selected: SelectedEntity | null;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
  onSelectEntity: (entity: SelectedEntity) => void;
  onStartAnchorPick: (segment: SceneSegment) => void;
  pickedAnchorVertexId: { segmentId: string; vertexId: string; seq: number } | null;
}

function FieldRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-0.5">
      <label className="block text-[10px] font-medium text-slate-600 uppercase tracking-wide">
        {label}
      </label>
      {children}
    </div>
  );
}

function MetricRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between py-0.5 text-[11px] border-b border-slate-100 last:border-b-0">
      <span className="text-slate-600">{label}</span>
      <span className="font-medium text-slate-900 tabular-nums">{value}</span>
    </div>
  );
}

function VerificationBlock({
  targetKind,
  targetId,
  currentStatus,
  currentRevision,
  busy,
  onPreview,
}: {
  targetKind: "vertex" | "segment" | "wall" | "opening" | "room_height";
  targetId: string;
  currentStatus: VerificationStatus;
  currentRevision: number;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
}) {
  const [targetStatus, setTargetStatus] = React.useState<VerificationStatus>(
    currentStatus === "approved" ? "measured" : "approved",
  );
  const [reason, setReason] = React.useState("");

  React.useEffect(() => {
    setTargetStatus(currentStatus === "approved" ? "measured" : "approved");
    setReason("");
  }, [targetId, currentStatus]);

  const isApproved = currentStatus === "approved";

  return (
    <div className="rounded border border-slate-200 bg-slate-50 p-2 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-1 text-[10px] font-semibold uppercase text-slate-700">
          {isApproved ? <Lock className="h-3 w-3 text-emerald-700" /> : <Unlock className="h-3 w-3 text-slate-500" />}
          Status weryfikacji
        </span>
        <Badge variant={statusBadgeVariant(currentStatus)}>
          {STATUS_LABELS[currentStatus]}
        </Badge>
      </div>
      <div className="grid grid-cols-1 gap-1.5">
        <Select
          aria-label="Nowy status weryfikacji"
          value={targetStatus}
          onChange={(e) => setTargetStatus(e.target.value as VerificationStatus)}
        >
          {ALL_STATUS_OPTIONS.map((st) => (
            <option key={st} value={st}>
              {STATUS_LABELS[st]}
            </option>
          ))}
        </Select>
        <Input
          placeholder={isApproved ? "Powód odblokowania (opcjonalnie)" : "Notatka (opcjonalnie)"}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <Button
          variant="secondary"
          size="sm"
          disabled={busy || targetStatus === currentStatus}
          onClick={() =>
            onPreview({
              operation: "set_verification_status",
              target_kind: targetKind,
              target_id: targetId,
              new_status: targetStatus,
              reason: reason.trim() ? reason.trim() : undefined,
              expected_revision: currentRevision,
            })
          }
        >
          {isApproved ? "Odblokuj / zmień status" : targetStatus === "approved" ? "Zatwierdź w aplikacji" : "Zmień status"}
        </Button>
      </div>
      <p className="text-[10px] leading-tight text-slate-500">
        Status „Zatwierdzony” chroni element przed przypadkową zmianą w aplikacji. Nie jest formalnym zatwierdzeniem projektu budowlanego.
      </p>
    </div>
  );
}

function VertexForm({
  vertex,
  scene,
  busy,
  onPreview,
}: {
  vertex: SceneVertex;
  scene: SceneDTO;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
}) {
  const initXStr = toInputValue(vertex.x_m, 4);
  const initYStr = toInputValue(vertex.y_m, 4);
  const initUncStr = toInputValue(vertex.uncertainty_m, 4);
  const [xStr, setXStr] = React.useState(initXStr);
  const [yStr, setYStr] = React.useState(initYStr);
  const [source, setSource] = React.useState<MeasurementSource>(vertex.source);
  const [status, setStatus] = React.useState<VerificationStatus>(
    vertex.status === "approved" ? "measured" : vertex.status,
  );
  const [uncStr, setUncStr] = React.useState(initUncStr);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    setXStr(toInputValue(vertex.x_m, 4));
    setYStr(toInputValue(vertex.y_m, 4));
    setSource(vertex.source);
    setStatus(vertex.status === "approved" ? "measured" : vertex.status);
    setUncStr(toInputValue(vertex.uncertainty_m, 4));
    setError(null);
  }, [vertex]);

  const handlePreview = (e: React.FormEvent) => {
    e.preventDefault();
    const xChanged = xStr !== initXStr;
    const yChanged = yStr !== initYStr;
    const nx = xChanged ? parseDecimalInput(xStr) : vertex.x_m;
    const ny = yChanged ? parseDecimalInput(yStr) : vertex.y_m;
    if (nx === null || ny === null) {
      setError("Podaj poprawne współrzędne liczbowe (przecinek lub kropka).");
      return;
    }
    const uncChanged = uncStr !== initUncStr;
    const uncVal = uncChanged && uncStr.trim() ? parseDecimalInput(uncStr) : undefined;
    if (uncChanged && uncStr.trim() && (uncVal === null || uncVal === undefined || uncVal < 0)) {
      setError("Niepewność pomiarowa musi być liczbą nieujemną.");
      return;
    }
    setError(null);
    const op: EditOperation = {
      operation: "move_vertex",
      vertex_id: vertex.id,
      new_x: nx,
      new_y: ny,
      source: source !== vertex.source ? source : undefined,
      status: vertex.status !== "approved" && status !== vertex.status ? status : undefined,
      uncertainty_m: uncChanged && uncVal !== undefined && uncVal !== null ? uncVal : undefined,
      clear_uncertainty: uncChanged && !uncStr.trim() && vertex.uncertainty_m !== null,
      expected_revision: scene.revision,
    };
    onPreview(op);
  };

  return (
    <div className="space-y-3">
      <form onSubmit={handlePreview} className="space-y-2">
        <div className="grid grid-cols-2 gap-2">
          <FieldRow label="X [m]">
            <Input className="tabular-nums" value={xStr} onChange={(e) => setXStr(e.target.value)} />
          </FieldRow>
          <FieldRow label="Y [m]">
            <Input className="tabular-nums" value={yStr} onChange={(e) => setYStr(e.target.value)} />
          </FieldRow>
        </div>
        <FieldRow label="Źródło pomiaru">
          <Select value={source} onChange={(e) => setSource(e.target.value as MeasurementSource)}>
            {EDIT_SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {SOURCE_LABELS[src]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {vertex.status !== "approved" && (
          <FieldRow label="Status">
            <Select value={status} onChange={(e) => setStatus(e.target.value as VerificationStatus)}>
              {EDIT_STATUS_OPTIONS.map((st) => (
                <option key={st} value={st}>
                  {STATUS_LABELS[st]}
                </option>
              ))}
            </Select>
          </FieldRow>
        )}
        <FieldRow label="Niepewność ± [m]">
          <Input
            className="tabular-nums"
            placeholder="brak"
            value={uncStr}
            onChange={(e) => setUncStr(e.target.value)}
          />
        </FieldRow>
        {error && <p className="text-[11px] text-red-700">{error}</p>}
        <Button variant="default" className="w-full" type="submit" disabled={busy}>
          <Eye className="h-3.5 w-3.5" />
          Podgląd przesunięcia
        </Button>
      </form>

      <VerificationBlock
        targetKind="vertex"
        targetId={vertex.id}
        currentStatus={vertex.status}
        currentRevision={scene.revision}
        busy={busy}
        onPreview={onPreview}
      />
    </div>
  );
}

function SegmentForm({
  segment,
  scene,
  busy,
  onPreview,
  onStartAnchorPick,
  pickedAnchorVertexId,
}: {
  segment: SceneSegment;
  scene: SceneDTO;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
  onStartAnchorPick: (segment: SceneSegment) => void;
  pickedAnchorVertexId: { segmentId: string; vertexId: string; seq: number } | null;
}) {
  const initLenStr = toInputValue(segment.length_m, 3);
  const initThickStr = toInputValue(segment.thickness_m, 3);
  const [lengthStr, setLengthStr] = React.useState(initLenStr);
  const [anchorId, setAnchorId] = React.useState(segment.start_vertex_id);
  const [resizeSource, setResizeSource] = React.useState<MeasurementSource | "">(segment.source ?? "");
  const [metaSource, setMetaSource] = React.useState<MeasurementSource | "">(segment.source ?? "");
  const [structType, setStructType] = React.useState<StructuralType>(segment.structural_type);
  const [thicknessStr, setThicknessStr] = React.useState(initThickStr);
  const [showAddOpening, setShowAddOpening] = React.useState(false);
  const [newOpId, setNewOpId] = React.useState(`opening_${scene.openings.length + 1}`);
  const [newOpType, setNewOpType] = React.useState<OpeningType>("door");
  const [newOpRefVertex, setNewOpRefVertex] = React.useState(segment.start_vertex_id);
  const [newOpDist, setNewOpDist] = React.useState("0,5");
  const [newOpWidth, setNewOpWidth] = React.useState("0,9");
  const [newOpHeight, setNewOpHeight] = React.useState("");
  const [newOpSill, setNewOpSill] = React.useState("");
  const [newOpSwing, setNewOpSwing] = React.useState<SwingDirection>("unknown");
  const [newOpSource, setNewOpSource] = React.useState<MeasurementSource>("manual_measurement");
  const [resizeError, setResizeError] = React.useState<string | null>(null);
  const [metaError, setMetaError] = React.useState<string | null>(null);
  const [openingError, setOpeningError] = React.useState<string | null>(null);

  React.useEffect(() => {
    setLengthStr(toInputValue(segment.length_m, 3));
    setAnchorId(segment.start_vertex_id);
    setNewOpRefVertex(segment.start_vertex_id);
    setResizeSource(segment.source ?? "");
    setMetaSource(segment.source ?? "");
    setStructType(segment.structural_type);
    setThicknessStr(toInputValue(segment.thickness_m, 3));
    setNewOpId(`opening_${scene.openings.length + 1}`);
    setResizeError(null);
    setMetaError(null);
    setOpeningError(null);
  }, [segment.id, segment.length_m, segment.start_vertex_id, segment.source, segment.structural_type, segment.thickness_m, scene.openings.length]);

  React.useEffect(() => {
    if (pickedAnchorVertexId && pickedAnchorVertexId.segmentId === segment.id) {
      setAnchorId(pickedAnchorVertexId.vertexId);
    }
  }, [pickedAnchorVertexId, segment.id]);

  const handleResize = (e: React.FormEvent) => {
    e.preventDefault();
    const len = lengthStr !== initLenStr ? parseDecimalInput(lengthStr) : segment.length_m;
    if (len === null || len <= 0) {
      setResizeError("Nowa długość odcinka musi być dodatnią liczbą (przecinek lub kropka).");
      return;
    }
    setResizeError(null);
    onPreview({
      operation: "resize_segment",
      segment_id: segment.id,
      anchor_vertex_id: anchorId,
      new_length_m: len,
      source: resizeSource !== "" && resizeSource !== segment.source ? resizeSource : undefined,
      expected_revision: scene.revision,
    });
  };

  const handleUpdateMeta = () => {
    const tChanged = thicknessStr !== initThickStr;
    const tVal = tChanged && thicknessStr.trim() ? parseDecimalInput(thicknessStr) : undefined;
    if (tChanged && thicknessStr.trim() && (tVal === null || tVal === undefined || tVal <= 0)) {
      setMetaError("Grubość musi być liczbą dodatnią.");
      return;
    }
    setMetaError(null);
    onPreview({
      operation: "update_segment",
      segment_id: segment.id,
      structural_type: structType !== segment.structural_type ? structType : undefined,
      thickness_m: tChanged && tVal !== undefined && tVal !== null ? tVal : undefined,
      clear_thickness: tChanged && !thicknessStr.trim() && segment.thickness_m !== null,
      source: metaSource !== "" && metaSource !== segment.source ? metaSource : undefined,
      expected_revision: scene.revision,
    });
  };

  const handleAddOpening = (e: React.FormEvent) => {
    e.preventDefault();
    const dist = parseDecimalInput(newOpDist);
    const width = parseDecimalInput(newOpWidth);
    const height = newOpHeight.trim() ? parseDecimalInput(newOpHeight) : undefined;
    const sill =
      newOpType === "window" && newOpSill.trim() ? parseDecimalInput(newOpSill) : undefined;
    if (!newOpId.trim() || dist === null || dist < 0 || width === null || width <= 0) {
      setOpeningError("Podaj ID otworu, odległość ≥ 0 i szerokość > 0.");
      return;
    }
    if (newOpHeight.trim() && (height === null || (height !== undefined && height <= 0))) {
      setOpeningError("Wysokość otworu musi być dodatnią liczbą.");
      return;
    }
    if (
      newOpType === "window" &&
      newOpSill.trim() &&
      (sill === null || (sill !== undefined && sill < 0))
    ) {
      setOpeningError("Wysokość parapetu nie może być ujemna.");
      return;
    }
    setOpeningError(null);
    onPreview({
      operation: "add_opening",
      opening_id: newOpId.trim(),
      opening_type: newOpType,
      segment_id: segment.id,
      reference_vertex_id: newOpRefVertex,
      distance_from_ref_m: dist,
      width_m: width,
      height_m: height !== undefined && height !== null ? height : undefined,
      sill_height_m:
        newOpType === "window" && sill !== undefined && sill !== null ? sill : undefined,
      swing_direction: newOpType === "door" ? newOpSwing : "none",
      wall_id: segment.wall_id ?? undefined,
      source: newOpSource,
      expected_revision: scene.revision,
    });
  };

  return (
    <div className="space-y-3">
      <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
        <MetricRow label="Długość bieżąca" value={formatMeters(segment.length_m, 3)} />
        <MetricRow label="Kąt w układzie" value={`${formatPlNumber(segment.angle_deg, 1)}°`} />
        <MetricRow label="Narożniki" value={`${segment.start_vertex_id} → ${segment.end_vertex_id}`} />
      </div>

      <form onSubmit={handleResize} className="space-y-2 border-b border-slate-200 pb-3">
        <div className="text-[10px] font-semibold uppercase text-slate-700">Zmiana długości</div>
        <FieldRow label="Nowa długość [m]">
          <Input
            data-testid="segment-length-input"
            className="tabular-nums"
            value={lengthStr}
            onChange={(e) => setLengthStr(e.target.value)}
          />
        </FieldRow>
        <FieldRow label="Nieruchomy narożnik (kotwica)">
          <div className="flex gap-1">
            <Select
              aria-label="Nieruchomy narożnik"
              value={anchorId}
              onChange={(e) => setAnchorId(e.target.value)}
            >
              <option value={segment.start_vertex_id}>{segment.start_vertex_id} (początek)</option>
              <option value={segment.end_vertex_id}>{segment.end_vertex_id} (koniec)</option>
            </Select>
            <Button
              variant="secondary"
              size="icon"
              title="Wskaż kotwicę na rzucie SVG"
              aria-label="Wskaż kotwicę na rzucie"
              onClick={() => onStartAnchorPick(segment)}
            >
              <Crosshair className="h-3.5 w-3.5" />
            </Button>
          </div>
        </FieldRow>
        <FieldRow label="Źródło pomiaru">
          <Select
            value={resizeSource}
            onChange={(e) => setResizeSource(e.target.value as MeasurementSource | "")}
          >
            <option value="">Nieokreślone (bez zmiany)</option>
            {EDIT_SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {SOURCE_LABELS[src]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {resizeError && <p className="text-[11px] text-red-700">{resizeError}</p>}
        <Button
          variant="default"
          className="w-full"
          type="submit"
          data-testid="preview-resize-btn"
          disabled={busy}
        >
          <Eye className="h-3.5 w-3.5" />
          Podgląd zmiany
        </Button>
      </form>

      <div className="space-y-2 border-b border-slate-200 pb-3">
        <div className="text-[10px] font-semibold uppercase text-slate-700">Właściwości odcinka</div>
        <FieldRow label="Typ konstrukcyjny">
          <Select value={structType} onChange={(e) => setStructType(e.target.value as StructuralType)}>
            {STRUCTURAL_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {STRUCTURAL_TYPE_LABELS[st]}
              </option>
            ))}
          </Select>
        </FieldRow>
        <FieldRow label="Deklarowana grubość [m]">
          <Input
            className="tabular-nums"
            placeholder="nieznana"
            value={thicknessStr}
            onChange={(e) => setThicknessStr(e.target.value)}
          />
        </FieldRow>
        <FieldRow label="Źródło pomiaru">
          <Select
            aria-label="Źródło pomiaru odcinka"
            value={metaSource}
            onChange={(e) => setMetaSource(e.target.value as MeasurementSource | "")}
          >
            <option value="">Nieokreślone</option>
            {EDIT_SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {SOURCE_LABELS[src]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {metaError && <p className="text-[11px] text-red-700">{metaError}</p>}
        <Button variant="secondary" className="w-full" size="sm" disabled={busy} onClick={handleUpdateMeta}>
          Podgląd aktualizacji metadanych
        </Button>
      </div>

      {/* Add opening inline panel */}
      <div className="space-y-2">
        <Button
          variant="secondary"
          className="w-full"
          size="sm"
          onClick={() => setShowAddOpening((v) => !v)}
        >
          <Plus className="h-3.5 w-3.5" />
          {showAddOpening ? "Ukryj formularz otworu" : "Dodaj drzwi / okno / przejście"}
        </Button>
        {showAddOpening && (
          <form onSubmit={handleAddOpening} className="space-y-1.5 rounded border border-slate-200 bg-slate-50 p-2">
            <FieldRow label="ID otworu">
              <Input value={newOpId} onChange={(e) => setNewOpId(e.target.value)} />
            </FieldRow>
            <FieldRow label="Typ">
              <Select
                value={newOpType}
                onChange={(e) => {
                  const next = e.target.value as OpeningType;
                  setNewOpType(next);
                  if (next !== "window") setNewOpSill("");
                  if (next !== "door") setNewOpSwing("none");
                }}
              >
                {OPENING_OPTIONS.map((ot) => (
                  <option key={ot} value={ot}>
                    {OPENING_TYPE_LABELS[ot]}
                  </option>
                ))}
              </Select>
            </FieldRow>
            <FieldRow label="Narożnik odniesienia otworu">
              <Select
                aria-label="Narożnik odniesienia otworu"
                value={newOpRefVertex}
                onChange={(e) => setNewOpRefVertex(e.target.value)}
              >
                <option value={segment.start_vertex_id}>{segment.start_vertex_id}</option>
                <option value={segment.end_vertex_id}>{segment.end_vertex_id}</option>
              </Select>
            </FieldRow>
            <div className="grid grid-cols-2 gap-1.5">
              <FieldRow label="Odległość [m]">
                <Input className="tabular-nums" value={newOpDist} onChange={(e) => setNewOpDist(e.target.value)} />
              </FieldRow>
              <FieldRow label="Szerokość [m]">
                <Input className="tabular-nums" value={newOpWidth} onChange={(e) => setNewOpWidth(e.target.value)} />
              </FieldRow>
            </div>
            <div className="grid grid-cols-2 gap-1.5">
              <FieldRow label="Wysokość [m]">
                <Input
                  className="tabular-nums"
                  placeholder="nieznana"
                  value={newOpHeight}
                  onChange={(e) => setNewOpHeight(e.target.value)}
                />
              </FieldRow>
              {newOpType === "window" && (
                <FieldRow label="Parapet [m]">
                  <Input
                    className="tabular-nums"
                    placeholder="nieznany"
                    value={newOpSill}
                    onChange={(e) => setNewOpSill(e.target.value)}
                  />
                </FieldRow>
              )}
            </div>
            {newOpType === "door" && (
              <FieldRow label="Kierunek otwierania">
                <Select value={newOpSwing} onChange={(e) => setNewOpSwing(e.target.value as SwingDirection)}>
                  {SWING_OPTIONS.map((sw) => (
                    <option key={sw} value={sw}>
                      {SWING_LABELS[sw]}
                    </option>
                  ))}
                </Select>
              </FieldRow>
            )}
            <FieldRow label="Źródło pomiaru otworu">
              <Select
                aria-label="Źródło pomiaru otworu"
                value={newOpSource}
                onChange={(e) => setNewOpSource(e.target.value as MeasurementSource)}
              >
                {EDIT_SOURCE_OPTIONS.map((src) => (
                  <option key={src} value={src}>
                    {SOURCE_LABELS[src]}
                  </option>
                ))}
              </Select>
            </FieldRow>
            {openingError && <p className="text-[11px] text-red-700">{openingError}</p>}
            <Button variant="default" className="w-full" size="sm" type="submit" disabled={busy}>
              Podgląd dodania otworu
            </Button>
          </form>
        )}
      </div>

      <VerificationBlock
        targetKind="segment"
        targetId={segment.id}
        currentStatus={segment.status}
        currentRevision={scene.revision}
        busy={busy}
        onPreview={onPreview}
      />
    </div>
  );
}

function WallForm({
  wall,
  scene,
  busy,
  onPreview,
}: {
  wall: SceneWall;
  scene: SceneDTO;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
}) {
  const [translateMode, setTranslateMode] = React.useState<"normal" | "vector">("normal");
  const [normalStr, setNormalStr] = React.useState("0,15");
  const [dxStr, setDxStr] = React.useState("0,10");
  const [dyStr, setDyStr] = React.useState("0");

  const primarySeg = scene.segments.find((s) => s.id === wall.face_segment_ids[0]) ?? null;
  const [coupledLenStr, setCoupledLenStr] = React.useState(
    primarySeg ? toInputValue(primarySeg.length_m, 3) : "",
  );
  const [coupledAnchor, setCoupledAnchor] = React.useState(primarySeg?.start_vertex_id ?? "");

  const initWallThickStr = toInputValue(wall.thickness_m, 3);
  const initPrimaryLenStr = primarySeg ? toInputValue(primarySeg.length_m, 3) : "";
  const [structType, setStructType] = React.useState<StructuralType>(wall.structural_type);
  const [thicknessStr, setThicknessStr] = React.useState(initWallThickStr);
  const [source, setSource] = React.useState<MeasurementSource>(wall.source);
  const [translateError, setTranslateError] = React.useState<string | null>(null);
  const [coupledError, setCoupledError] = React.useState<string | null>(null);
  const [metaError, setMetaError] = React.useState<string | null>(null);

  React.useEffect(() => {
    setStructType(wall.structural_type);
    setThicknessStr(toInputValue(wall.thickness_m, 3));
    setSource(wall.source);
    const seg = scene.segments.find((s) => s.id === wall.face_segment_ids[0]) ?? null;
    setCoupledLenStr(seg ? toInputValue(seg.length_m, 3) : "");
    setCoupledAnchor(seg?.start_vertex_id ?? "");
    setTranslateError(null);
    setCoupledError(null);
    setMetaError(null);
  }, [wall, scene.segments]);

  const handleTranslate = (e: React.FormEvent) => {
    e.preventDefault();
    if (translateMode === "normal") {
      const val = parseDecimalInput(normalStr);
      if (val === null) {
        setTranslateError("Podaj poprawne przesunięcie normalne [m].");
        return;
      }
      setTranslateError(null);
      onPreview({
        operation: "translate_wall_rigid",
        wall_id: wall.id,
        normal_offset_m: val,
        source: source !== wall.source ? source : undefined,
        expected_revision: scene.revision,
      });
    } else {
      const dx = parseDecimalInput(dxStr);
      const dy = parseDecimalInput(dyStr);
      if (dx === null || dy === null) {
        setTranslateError("Podaj poprawne składowe wektora dx i dy [m].");
        return;
      }
      setTranslateError(null);
      onPreview({
        operation: "translate_wall_rigid",
        wall_id: wall.id,
        dx_m: dx,
        dy_m: dy,
        source: source !== wall.source ? source : undefined,
        expected_revision: scene.revision,
      });
    }
  };

  const handleCoupledEnd = () => {
    if (!primarySeg) return;
    const len =
      coupledLenStr !== initPrimaryLenStr
        ? parseDecimalInput(coupledLenStr)
        : primarySeg.length_m;
    if (len === null || len <= 0) {
      setCoupledError("Nowa długość musi być liczbą dodatnią.");
      return;
    }
    setCoupledError(null);
    onPreview({
      operation: "move_coupled_wall_end",
      wall_id: wall.id,
      primary_segment_id: primarySeg.id,
      anchor_vertex_id: coupledAnchor,
      new_length_m: len,
      source: source !== wall.source ? source : undefined,
      expected_revision: scene.revision,
    });
  };

  const handleUpdateWall = () => {
    const tChanged = thicknessStr !== initWallThickStr;
    const tVal = tChanged && thicknessStr.trim() ? parseDecimalInput(thicknessStr) : undefined;
    if (tChanged && thicknessStr.trim() && (tVal === null || tVal === undefined || tVal <= 0)) {
      setMetaError("Grubość musi być liczbą dodatnią.");
      return;
    }
    setMetaError(null);
    onPreview({
      operation: "update_wall",
      wall_id: wall.id,
      structural_type: structType !== wall.structural_type ? structType : undefined,
      thickness_m: tChanged && tVal !== undefined && tVal !== null ? tVal : undefined,
      clear_thickness: tChanged && !thicknessStr.trim() && wall.thickness_m !== null,
      source: source !== wall.source ? source : undefined,
      expected_revision: scene.revision,
    });
  };

  return (
    <div className="space-y-3">
      {(wall.structural_type === "unknown" || wall.structural_type === "load_bearing") && (
        <div className="flex items-start gap-1.5 rounded border border-amber-300 bg-amber-50 p-2 text-[10px] text-amber-900">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
          <span>
            {wall.structural_type === "load_bearing"
              ? "Ściana oznaczona jako NOŚNA – wszelkie ingerencje wymagają oceny konstruktora."
              : "Funkcja konstrukcyjna nieznana – nie zakładaj, że jest to ściana działowa."}
          </span>
        </div>
      )}

      <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
        <MetricRow label="Rodzaj" value={wall.is_shared_wall ? "Ściana wspólna (2 lica)" : "Ściana 1-licowa"} />
        <MetricRow label="Grubość zadeklar." value={formatMeters(wall.thickness_m, 3)} />
        <MetricRow label="Zmierzona szczelina" value={formatMeters(wall.measured_gap_m, 3)} />
      </div>

      <form onSubmit={handleTranslate} className="space-y-2 border-b border-slate-200 pb-3">
        <div className="text-[10px] font-semibold uppercase text-slate-700">
          Sztywne przesunięcie ściany
        </div>
        <Select
          aria-label="Tryb przesunięcia"
          value={translateMode}
          onChange={(e) => setTranslateMode(e.target.value as "normal" | "vector")}
        >
          <option value="normal">Względem normalnej (prostopadle)</option>
          <option value="vector">Wektor (dx, dy)</option>
        </Select>
        {translateMode === "normal" ? (
          <FieldRow label="Przesunięcie [m]">
            <Input className="tabular-nums" value={normalStr} onChange={(e) => setNormalStr(e.target.value)} />
          </FieldRow>
        ) : (
          <div className="grid grid-cols-2 gap-1.5">
            <FieldRow label="dx [m]">
              <Input className="tabular-nums" value={dxStr} onChange={(e) => setDxStr(e.target.value)} />
            </FieldRow>
            <FieldRow label="dy [m]">
              <Input className="tabular-nums" value={dyStr} onChange={(e) => setDyStr(e.target.value)} />
            </FieldRow>
          </div>
        )}
        {translateError && <p className="text-[11px] text-red-700">{translateError}</p>}
        <Button variant="default" className="w-full" type="submit" disabled={busy}>
          <Eye className="h-3.5 w-3.5" />
          Podgląd przesunięcia
        </Button>
      </form>

      {wall.is_shared_wall && primarySeg && (
        <div className="space-y-2 border-b border-slate-200 pb-3">
          <div className="text-[10px] font-semibold uppercase text-slate-700">
            Korekta końca wspólnej ściany
          </div>
          <FieldRow label={`Długość wg lica (${primarySeg.id}) [m]`}>
            <Input
              className="tabular-nums"
              value={coupledLenStr}
              onChange={(e) => setCoupledLenStr(e.target.value)}
            />
          </FieldRow>
          <FieldRow label="Nieruchomy narożnik">
            <Select value={coupledAnchor} onChange={(e) => setCoupledAnchor(e.target.value)}>
              <option value={primarySeg.start_vertex_id}>{primarySeg.start_vertex_id}</option>
              <option value={primarySeg.end_vertex_id}>{primarySeg.end_vertex_id}</option>
            </Select>
          </FieldRow>
          {coupledError && <p className="text-[11px] text-red-700">{coupledError}</p>}
          <Button variant="secondary" className="w-full" size="sm" disabled={busy} onClick={handleCoupledEnd}>
            Podgląd korekty końca
          </Button>
        </div>
      )}

      <div className="space-y-2 border-b border-slate-200 pb-3">
        <div className="text-[10px] font-semibold uppercase text-slate-700">Właściwości ściany</div>
        <FieldRow label="Typ konstrukcyjny">
          <Select value={structType} onChange={(e) => setStructType(e.target.value as StructuralType)}>
            {STRUCTURAL_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {STRUCTURAL_TYPE_LABELS[st]}
              </option>
            ))}
          </Select>
        </FieldRow>
        <FieldRow label="Grubość [m]">
          <Input
            className="tabular-nums"
            placeholder="nieznana"
            value={thicknessStr}
            onChange={(e) => setThicknessStr(e.target.value)}
          />
        </FieldRow>
        <FieldRow label="Źródło pomiaru">
          <Select value={source} onChange={(e) => setSource(e.target.value as MeasurementSource)}>
            {EDIT_SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {SOURCE_LABELS[src]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {metaError && <p className="text-[11px] text-red-700">{metaError}</p>}
        <Button variant="secondary" className="w-full" size="sm" disabled={busy} onClick={handleUpdateWall}>
          Podgląd właściwości
        </Button>
      </div>

      <VerificationBlock
        targetKind="wall"
        targetId={wall.id}
        currentStatus={wall.status}
        currentRevision={scene.revision}
        busy={busy}
        onPreview={onPreview}
      />
    </div>
  );
}

function RoomForm({
  room,
  scene,
  busy,
  onPreview,
}: {
  room: SceneRoom;
  scene: SceneDTO;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
}) {
  const initHeightStr = toInputValue(room.height_m, 3);
  const initHeightSource: MeasurementSource | "" = room.height_source ?? "";
  const [name, setName] = React.useState(room.name);
  const [heightStr, setHeightStr] = React.useState(initHeightStr);
  const [heightSource, setHeightSource] = React.useState<MeasurementSource | "">(initHeightSource);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    setName(room.name);
    setHeightStr(toInputValue(room.height_m, 3));
    setHeightSource(room.height_source ?? "");
    setError(null);
  }, [room]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setError("Nazwa pomieszczenia nie może być pusta.");
      return;
    }
    const heightChanged = heightStr !== initHeightStr;
    const heightSourceChanged = heightSource !== initHeightSource;
    const hVal = heightChanged && heightStr.trim() ? parseDecimalInput(heightStr) : undefined;
    if (heightChanged && heightStr.trim() && (hVal === null || hVal === undefined || hVal <= 0)) {
      setError("Wysokość musi być liczbą dodatnią.");
      return;
    }
    setError(null);
    onPreview({
      operation: "update_room",
      room_id: room.id,
      name: name.trim() !== room.name ? name.trim() : undefined,
      height_m: heightChanged && hVal !== undefined && hVal !== null ? hVal : undefined,
      clear_height: heightChanged && !heightStr.trim() && room.height_m !== null,
      height_source:
        heightSourceChanged && heightSource !== "" ? heightSource : undefined,
      expected_revision: scene.revision,
    });
  };

  return (
    <div className="space-y-3">
      <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
        <MetricRow label="Powierzchnia geom." value={formatArea(room.area_m2)} />
        <MetricRow label="Obwód" value={formatMeters(room.perimeter_m, 2)} />
        <MetricRow label="Wysokość" value={formatMeters(room.height_m, 2)} />
        <MetricRow label="Kubatura" value={formatVolume(room.volume_m3)} />
        <MetricRow label="Ściany brutto" value={formatArea(room.gross_wall_surface_m2)} />
        <MetricRow label="Ściany netto" value={formatArea(room.net_wall_surface_m2)} />
      </div>

      <form onSubmit={handleSubmit} className="space-y-2">
        <FieldRow label="Nazwa pomieszczenia">
          <Input
            aria-label="Nazwa pomieszczenia"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </FieldRow>
        <FieldRow label="Wysokość [m] (puste = nieznana)">
          <Input
            className="tabular-nums"
            placeholder="brak danych"
            value={heightStr}
            onChange={(e) => setHeightStr(e.target.value)}
          />
        </FieldRow>
        <FieldRow label="Źródło pomiaru wysokości">
          <Select
            aria-label="Źródło pomiaru wysokości"
            value={heightSource}
            onChange={(e) => setHeightSource(e.target.value as MeasurementSource | "")}
          >
            <option value="">Nieokreślone</option>
            {EDIT_SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {SOURCE_LABELS[src]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {error && <p className="text-[11px] text-red-700">{error}</p>}
        <Button variant="default" className="w-full" type="submit" disabled={busy}>
          <Eye className="h-3.5 w-3.5" />
          Podgląd zmiany
        </Button>
      </form>

      <VerificationBlock
        targetKind="room_height"
        targetId={room.id}
        currentStatus={room.height_status}
        currentRevision={scene.revision}
        busy={busy}
        onPreview={onPreview}
      />
    </div>
  );
}

function OpeningForm({
  opening,
  scene,
  busy,
  onPreview,
}: {
  opening: SceneOpening;
  scene: SceneDTO;
  busy: boolean;
  onPreview: (op: EditOperation) => void;
}) {
  const seg = scene.segments.find((s) => s.id === opening.segment_id);
  const initDistStr = toInputValue(opening.distance_from_ref_m, 3);
  const initWidthStr = toInputValue(opening.width_m, 3);
  const initHeightStr = toInputValue(opening.height_m, 3);
  const initSillStr = toInputValue(opening.sill_height_m, 3);
  const [openingType, setOpeningType] = React.useState<OpeningType>(opening.opening_type);
  const [refVertexId, setRefVertexId] = React.useState(opening.reference_vertex_id);
  const [distStr, setDistStr] = React.useState(initDistStr);
  const [widthStr, setWidthStr] = React.useState(initWidthStr);
  const [heightStr, setHeightStr] = React.useState(initHeightStr);
  const [sillStr, setSillStr] = React.useState(initSillStr);
  const [swing, setSwing] = React.useState<SwingDirection>(opening.swing_direction);
  const [source, setSource] = React.useState<MeasurementSource>(opening.source);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    setOpeningType(opening.opening_type);
    setRefVertexId(opening.reference_vertex_id);
    setDistStr(toInputValue(opening.distance_from_ref_m, 3));
    setWidthStr(toInputValue(opening.width_m, 3));
    setHeightStr(toInputValue(opening.height_m, 3));
    setSillStr(toInputValue(opening.sill_height_m, 3));
    setSwing(opening.swing_direction);
    setSource(opening.source);
    setError(null);
  }, [opening]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const distChanged = distStr !== initDistStr;
    const widthChanged = widthStr !== initWidthStr;
    const heightChanged = heightStr !== initHeightStr;
    const sillChanged = sillStr !== initSillStr;

    const dist = distChanged ? parseDecimalInput(distStr) : opening.distance_from_ref_m;
    const width = widthChanged ? parseDecimalInput(widthStr) : opening.width_m;
    const height = heightChanged && heightStr.trim() ? parseDecimalInput(heightStr) : undefined;
    const sill =
      openingType === "window" && sillChanged && sillStr.trim()
        ? parseDecimalInput(sillStr)
        : undefined;
    if (dist === null || dist < 0 || width === null || width <= 0) {
      setError("Podaj odległość ≥ 0 i szerokość > 0.");
      return;
    }
    if (heightChanged && heightStr.trim() && (height === null || (height !== undefined && height <= 0))) {
      setError("Wysokość musi być liczbą dodatnią.");
      return;
    }
    if (
      openingType === "window" &&
      sillChanged &&
      sillStr.trim() &&
      (sill === null || (sill !== undefined && sill < 0))
    ) {
      setError("Wysokość parapetu nie może być ujemna.");
      return;
    }
    setError(null);
    const shouldClearSill =
      (openingType !== "window" && opening.sill_height_m !== null) ||
      (openingType === "window" && sillChanged && !sillStr.trim() && opening.sill_height_m !== null);
    const nextSwing: SwingDirection | undefined =
      openingType === "door"
        ? swing !== opening.swing_direction
          ? swing
          : undefined
        : opening.swing_direction !== "none"
          ? "none"
          : undefined;
    onPreview({
      operation: "update_opening",
      opening_id: opening.id,
      opening_type: openingType !== opening.opening_type ? openingType : undefined,
      reference_vertex_id: refVertexId !== opening.reference_vertex_id ? refVertexId : undefined,
      distance_from_ref_m: distChanged ? dist : undefined,
      width_m: widthChanged ? width : undefined,
      height_m: heightChanged && height !== undefined && height !== null ? height : undefined,
      clear_height: heightChanged && !heightStr.trim() && opening.height_m !== null,
      sill_height_m:
        openingType === "window" && sillChanged && sill !== undefined && sill !== null
          ? sill
          : undefined,
      clear_sill_height: shouldClearSill,
      swing_direction: nextSwing,
      source: source !== opening.source ? source : undefined,
      expected_revision: scene.revision,
    });
  };

  return (
    <div className="space-y-3">
      <form onSubmit={handleSubmit} className="space-y-2">
        <FieldRow label="Typ otworu">
          <Select
            value={openingType}
            onChange={(e) => {
              const next = e.target.value as OpeningType;
              setOpeningType(next);
              if (next !== "window") setSillStr("");
              if (next !== "door") setSwing("none");
            }}
          >
            {OPENING_OPTIONS.map((ot) => (
              <option key={ot} value={ot}>
                {OPENING_TYPE_LABELS[ot]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {seg && (
          <FieldRow label="Narożnik odniesienia">
            <Select value={refVertexId} onChange={(e) => setRefVertexId(e.target.value)}>
              <option value={seg.start_vertex_id}>{seg.start_vertex_id}</option>
              <option value={seg.end_vertex_id}>{seg.end_vertex_id}</option>
            </Select>
          </FieldRow>
        )}
        <div className="grid grid-cols-2 gap-1.5">
          <FieldRow label="Odległość [m]">
            <Input className="tabular-nums" value={distStr} onChange={(e) => setDistStr(e.target.value)} />
          </FieldRow>
          <FieldRow label="Szerokość [m]">
            <Input className="tabular-nums" value={widthStr} onChange={(e) => setWidthStr(e.target.value)} />
          </FieldRow>
        </div>
        <div className="grid grid-cols-2 gap-1.5">
          <FieldRow label="Wysokość [m]">
            <Input
              className="tabular-nums"
              placeholder="brak"
              value={heightStr}
              onChange={(e) => setHeightStr(e.target.value)}
            />
          </FieldRow>
          {openingType === "window" && (
            <FieldRow label="Parapet [m]">
              <Input
                className="tabular-nums"
                placeholder="brak"
                value={sillStr}
                onChange={(e) => setSillStr(e.target.value)}
              />
            </FieldRow>
          )}
        </div>
        {openingType === "door" && (
          <FieldRow label="Kierunek otwierania">
            <Select value={swing} onChange={(e) => setSwing(e.target.value as SwingDirection)}>
              {SWING_OPTIONS.map((sw) => (
                <option key={sw} value={sw}>
                  {SWING_LABELS[sw]}
                </option>
              ))}
            </Select>
          </FieldRow>
        )}
        <FieldRow label="Źródło pomiaru">
          <Select value={source} onChange={(e) => setSource(e.target.value as MeasurementSource)}>
            {EDIT_SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {SOURCE_LABELS[src]}
              </option>
            ))}
          </Select>
        </FieldRow>
        {error && <p className="text-[11px] text-red-700">{error}</p>}
        <Button variant="default" className="w-full" type="submit" disabled={busy}>
          <Eye className="h-3.5 w-3.5" />
          Podgląd zmiany
        </Button>
      </form>

      <Button
        variant="outlineDanger"
        className="w-full"
        size="sm"
        disabled={busy}
        onClick={() =>
          onPreview({
            operation: "delete_opening",
            opening_id: opening.id,
            expected_revision: scene.revision,
          })
        }
      >
        <Trash2 className="h-3.5 w-3.5" />
        Podgląd usunięcia otworu
      </Button>

      <VerificationBlock
        targetKind="opening"
        targetId={opening.id}
        currentStatus={opening.status}
        currentRevision={scene.revision}
        busy={busy}
        onPreview={onPreview}
      />
    </div>
  );
}

export function PropertiesPanel({
  scene,
  selected,
  busy,
  onPreview,
  onSelectEntity,
  onStartAnchorPick,
  pickedAnchorVertexId,
}: PropertiesPanelProps) {
  let content: React.ReactNode = null;
  let title = "Właściwości";
  let subtitle = "Podsumowanie modelu";

  if (!selected) {
    content = (
      <div className="space-y-3">
        <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-2">
          <MetricRow label="Pomieszczenia" value={String(scene.rooms.length)} />
          <MetricRow label="Ściany fizyczne" value={String(scene.walls.length)} />
          <MetricRow label="Otwory" value={String(scene.openings.length)} />
          <MetricRow
            label="Pow. geometryczna"
            value={formatArea(scene.metrics?.total_geometric_floor_area_m2 ?? null)}
          />
          <MetricRow label="Kubatura" value={formatVolume(scene.metrics?.total_volume_m3 ?? null)} />
          <MetricRow
            label="Ściany netto"
            value={formatArea(scene.metrics?.total_net_wall_surface_m2 ?? null)}
          />
        </div>
        <p className="text-[11px] leading-relaxed text-slate-600">
          Kliknij pomieszczenie, ścianę, odcinek, drzwi, okno lub narożnik na rzucie SVG albo na liście po lewej, aby sprawdzić wymiary i przygotować podgląd edycji.
        </p>
        <div className="space-y-1">
          <div className="text-[10px] font-semibold uppercase text-slate-500">Pomieszczenia</div>
          {scene.rooms.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => onSelectEntity({ kind: "room", id: r.id })}
              className="flex w-full items-center justify-between rounded border border-slate-200 px-2 py-1 text-[11px] hover:bg-blue-50 cursor-pointer"
            >
              <span className="font-medium text-slate-800">{r.name}</span>
              <span className="text-slate-600 tabular-nums">{r.area_label_pl ?? "—"}</span>
            </button>
          ))}
        </div>
      </div>
    );
  } else if (selected.kind === "vertex") {
    const v = scene.vertices.find((item) => item.id === selected.id);
    title = `Narożnik ${selected.id}`;
    subtitle = v ? SOURCE_LABELS[v.source] : "";
    content = v ? <VertexForm vertex={v} scene={scene} busy={busy} onPreview={onPreview} /> : null;
  } else if (selected.kind === "segment") {
    const seg = scene.segments.find((item) => item.id === selected.id);
    title = `Odcinek ${selected.id}`;
    subtitle = seg?.source ? SOURCE_LABELS[seg.source] : "Źródło nieokreślone";
    content = seg ? (
      <SegmentForm
        segment={seg}
        scene={scene}
        busy={busy}
        onPreview={onPreview}
        onStartAnchorPick={onStartAnchorPick}
        pickedAnchorVertexId={pickedAnchorVertexId}
      />
    ) : null;
  } else if (selected.kind === "wall") {
    const wall = scene.walls.find((item) => item.id === selected.id);
    title = `Ściana ${selected.id}`;
    subtitle = wall ? STRUCTURAL_TYPE_LABELS[wall.structural_type] : "";
    content = wall ? <WallForm wall={wall} scene={scene} busy={busy} onPreview={onPreview} /> : null;
  } else if (selected.kind === "room") {
    const room = scene.rooms.find((item) => item.id === selected.id);
    title = room ? room.name : `Pomieszczenie ${selected.id}`;
    subtitle = selected.id;
    content = room ? <RoomForm room={room} scene={scene} busy={busy} onPreview={onPreview} /> : null;
  } else if (selected.kind === "opening") {
    const op = scene.openings.find((item) => item.id === selected.id);
    title = op ? `${OPENING_TYPE_LABELS[op.opening_type]} ${op.id}` : selected.id;
    subtitle = op ? `Odcinek: ${op.segment_id}` : "";
    content = op ? <OpeningForm opening={op} scene={scene} busy={busy} onPreview={onPreview} /> : null;
  }

  return (
    <aside className="flex h-full w-76 shrink-0 flex-col border-l border-slate-300 bg-white">
      <div className="border-b border-slate-200 bg-slate-100 px-3 py-2">
        <div className="text-xs font-semibold text-slate-900 truncate">{title}</div>
        {subtitle && <div className="text-[10px] text-slate-500 truncate">{subtitle}</div>}
      </div>
      <div className="flex-1 overflow-y-auto p-3">{content}</div>
    </aside>
  );
}
