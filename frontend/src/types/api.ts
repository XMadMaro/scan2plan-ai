/**
 * TypeScript DTO contracts matching Scan2Plan AI FastAPI backend 1:1
 * (`src/scan2plan/models.py`, `scene.py`, `edit_operations.py`, `edit_history.py`, `workspace.py`, `api.py`).
 *
 * Coordinate contract:
 * - Model space (`*_m`): right-handed local Cartesian meters (X right, Y up).
 * - Scene SVG space (`*_svg`): SVG viewport coords (X right, Y down). Y inversion occurs ONCE on backend.
 */

export type MeasurementSource =
  | "manual_measurement"
  | "laser_measurement"
  | "roomplan"
  | "arkit"
  | "arcore"
  | "imported_pdf"
  | "imported_dxf"
  | "archived_document"
  | "user_statement"
  | "video_estimation"
  | "ai_estimation"
  | "calculated";

export type VerificationStatus =
  | "unknown"
  | "estimated"
  | "unverified"
  | "measured"
  | "cross_checked"
  | "approved"
  | "rejected";

export type StructuralType = "unknown" | "partition" | "load_bearing" | "other";

export type ApartmentState = "archival" | "observed" | "proposed" | "as_built";

export type OpeningType = "door" | "window" | "passage";

export type SwingDirection =
  | "unknown"
  | "inward_left"
  | "inward_right"
  | "outward_left"
  | "outward_right"
  | "sliding"
  | "none";

export type UnderlayFormat = "pdf" | "png" | "jpg" | "dxf";

export type UnderlayCoordinateSpace = "image_px" | "pdf_pt" | "dxf_units";

export type ValidationSeverity = "ERROR" | "WARNING" | "INFO";

export type ValidationStatus = "VALID" | "VALID_WITH_WARNINGS" | "INVALID";

export interface ValidationIssue {
  code: string;
  severity: ValidationSeverity;
  message: string;
  affected_element_id: string | null;
}

export interface ValidationReport {
  project_id: string | null;
  schema_version: string;
  is_valid: boolean;
  status: ValidationStatus;
  error_count: number;
  warning_count: number;
  info_count: number;
  issues: ValidationIssue[];
}

export interface ScenePoint {
  x: number;
  y: number;
}

export interface SceneBounds {
  min_x: number;
  min_y: number;
  max_x: number;
  max_y: number;
}

export interface SceneViewBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface SceneTransformParams {
  min_x_m: number;
  max_y_m: number;
  margin_x_px: number;
  margin_y_px: number;
  scale_px_per_meter: number;
}

export interface SceneRoom {
  id: string;
  data_room_id: string;
  name: string;
  vertex_ids: string[];
  polygon_m: ScenePoint[];
  polygon_svg: ScenePoint[];
  label_point_m: ScenePoint | null;
  label_point_svg: ScenePoint | null;
  area_m2: number | null;
  area_label_pl: string | null;
  perimeter_m: number | null;
  height_m: number | null;
  height_source: MeasurementSource | null;
  height_status: VerificationStatus;
  volume_m3: number | null;
  gross_wall_surface_m2: number | null;
  net_wall_surface_m2: number | null;
  warning_codes: string[];
}

export interface SceneWall {
  id: string;
  data_wall_id: string;
  face_segment_ids: string[];
  structural_type: StructuralType;
  thickness_m: number | null;
  measured_gap_m: number | null;
  source: MeasurementSource;
  status: VerificationStatus;
  is_shared_wall: boolean;
  polygon_m: ScenePoint[] | null;
  polygon_svg: ScenePoint[] | null;
  axis_start_m: ScenePoint | null;
  axis_end_m: ScenePoint | null;
  axis_start_svg: ScenePoint | null;
  axis_end_svg: ScenePoint | null;
  warning_codes: string[];
}

export interface SceneSegment {
  id: string;
  data_segment_id: string;
  start_vertex_id: string;
  end_vertex_id: string;
  start_m: ScenePoint;
  end_m: ScenePoint;
  start_svg: ScenePoint;
  end_svg: ScenePoint;
  length_m: number;
  length_label_pl: string;
  angle_deg: number;
  structural_type: StructuralType;
  thickness_m: number | null;
  source: MeasurementSource | null;
  status: VerificationStatus;
  room_ids: string[];
  wall_id: string | null;
  warning_codes: string[];
}

export interface SceneOpening {
  id: string;
  opening_type: OpeningType;
  data_opening_id: string;
  data_door_id: string | null;
  data_window_id: string | null;
  segment_id: string;
  wall_id: string | null;
  reference_vertex_id: string;
  distance_from_ref_m: number;
  width_m: number;
  height_m: number | null;
  sill_height_m: number | null;
  swing_direction: SwingDirection;
  source: MeasurementSource;
  status: VerificationStatus;
  start_m: ScenePoint | null;
  end_m: ScenePoint | null;
  start_svg: ScenePoint | null;
  end_svg: ScenePoint | null;
  opposite_start_svg: ScenePoint | null;
  opposite_end_svg: ScenePoint | null;
  cutout_polygon_svg: ScenePoint[] | null;
  door_hinge_svg: ScenePoint | null;
  door_latch_svg: ScenePoint | null;
  door_leaf_tip_svg: ScenePoint | null;
  door_arc_path_svg: string | null;
  warning_codes: string[];
}

export interface SceneVertex {
  id: string;
  data_vertex_id: string;
  x_m: number;
  y_m: number;
  x_svg: number;
  y_svg: number;
  source: MeasurementSource;
  status: VerificationStatus;
  uncertainty_m: number | null;
  connected_segment_ids: string[];
  warning_codes: string[];
}

export interface SceneDimension {
  segment_id: string;
  start_svg: ScenePoint;
  end_svg: ScenePoint;
  ext_start_a_svg: ScenePoint | null;
  ext_start_b_svg: ScenePoint | null;
  ext_end_a_svg: ScenePoint | null;
  ext_end_b_svg: ScenePoint | null;
  draw_extension_lines: boolean;
  label_x_svg: number;
  label_y_svg: number;
  label_angle_deg: number;
  length_m: number;
  label_text_pl: string;
}

export interface SceneControlCheck {
  measurement_id: string;
  start_svg: ScenePoint;
  end_svg: ScenePoint;
  discrepancy_m: number;
  within_tolerance: boolean;
  label_text_pl: string;
}

export interface SceneDxfSegment {
  layer: string;
  start_svg: ScenePoint;
  end_svg: ScenePoint;
}

export interface SceneUnderlay {
  id: string;
  source_format: UnderlayFormat;
  source_path: string;
  render_image_path: string | null;
  coordinate_space: UnderlayCoordinateSpace;
  width_units: number;
  height_units: number;
  calibrated: boolean;
  calibration_status: VerificationStatus | null;
  anisotropy_suspected: boolean;
  svg_matrix: [number, number, number, number, number, number] | null;
  dxf_segments_svg: SceneDxfSegment[];
  calibration_ref_a_svg: ScenePoint | null;
  calibration_ref_b_svg: ScenePoint | null;
  control_checks: SceneControlCheck[];
  archival_notice: string;
}

export interface RoomMetrics {
  room_id: string;
  room_name: string;
  area_m2: number;
  perimeter_m: number;
  height_m: number | null;
  volume_m3: number | null;
  gross_wall_surface_m2: number | null;
  openings_area_m2: number | null;
  net_wall_surface_m2: number | null;
  opening_count: number;
  segment_lengths_m: Record<string, number>;
  vertex_count: number;
}

export interface WallMetrics {
  wall_id: string;
  face_segment_ids: string[];
  structural_type: StructuralType;
  declared_thickness_m: number | null;
  measured_gap_m: number | null;
  min_gap_m: number | null;
  max_gap_m: number | null;
  axis_length_m: number | null;
  footprint_area_m2: number | null;
  is_shared_wall: boolean;
}

export interface ApartmentMetrics {
  project_id: string;
  schema_version: string;
  room_count: number;
  wall_count: number;
  opening_count: number;
  total_geometric_floor_area_m2: number;
  total_volume_m3: number | null;
  total_gross_wall_surface_m2: number | null;
  total_openings_area_m2: number | null;
  total_net_wall_surface_m2: number | null;
  rooms: RoomMetrics[];
  walls: WallMetrics[];
}

export interface SceneDTO {
  project_id: string;
  project_name: string;
  schema_version: string;
  state: ApartmentState;
  revision: number;
  coordinate_system: "svg_y_down";
  units_model: "m";
  scale_px_per_meter: number;
  bounds_m: SceneBounds;
  viewbox: SceneViewBox;
  transform: SceneTransformParams;
  draft_notice: string;
  rooms: SceneRoom[];
  walls: SceneWall[];
  segments: SceneSegment[];
  openings: SceneOpening[];
  vertices: SceneVertex[];
  dimensions: SceneDimension[];
  underlay: SceneUnderlay | null;
  metrics: ApartmentMetrics | null;
  validation: ValidationReport;
  warnings_by_element: Record<string, ValidationIssue[]>;
}

export interface ProjectSummary {
  relative_path: string;
  filename: string;
  project_id: string;
  name: string;
  schema_version: string;
  state: string;
  room_count: number;
  has_underlay: boolean;
  is_valid_apartment: boolean;
  size_bytes: number;
  modified_at_utc: string;
  sha256: string;
}

export interface HistoryEntry {
  entry_id: string;
  revision: number;
  operation_type: string;
  summary_pl: string;
  timestamp_utc: string;
  affected_element_ids: string[];
}

export interface SessionStateSummary {
  current_revision: number;
  can_undo: boolean;
  can_redo: boolean;
  undo_count: number;
  redo_count: number;
  is_dirty: boolean;
  max_history: number;
}

export interface HealthResponse {
  status: "ok";
  mode: "local_offline";
  workspace_name: string;
  version: string;
  session_count: number;
}

export interface ProjectListResponse {
  projects: ProjectSummary[];
}

export interface SessionResponse {
  session_id: string;
  relative_path: string;
  disk_sha256: string;
  external_change_detected: boolean;
  apartment: Record<string, unknown>;
  scene: SceneDTO;
  metrics: ApartmentMetrics | null;
  validation: ValidationReport;
  summary: SessionStateSummary;
  history: HistoryEntry[];
  redo_history: HistoryEntry[];
}

// ---------------------------------------------------------------------------
// 11 Typed Edit Operations (discriminated union on `operation`)
// ---------------------------------------------------------------------------

export interface MoveVertexOperation {
  operation: "move_vertex";
  vertex_id: string;
  new_x: number;
  new_y: number;
  expected_revision?: number;
  source?: MeasurementSource;
  status?: VerificationStatus;
  uncertainty_m?: number;
  clear_uncertainty?: boolean;
}

export interface ResizeSegmentOperation {
  operation: "resize_segment";
  segment_id: string;
  anchor_vertex_id: string;
  new_length_m: number;
  expected_revision?: number;
  source?: MeasurementSource;
  status?: VerificationStatus;
  uncertainty_m?: number;
}

export interface MoveCoupledWallEndOperation {
  operation: "move_coupled_wall_end";
  wall_id: string;
  primary_segment_id: string;
  anchor_vertex_id: string;
  new_length_m: number;
  expected_revision?: number;
  source?: MeasurementSource;
  status?: VerificationStatus;
}

export interface TranslateWallRigidOperation {
  operation: "translate_wall_rigid";
  wall_id: string;
  dx_m?: number;
  dy_m?: number;
  normal_offset_m?: number;
  expected_revision?: number;
  source?: MeasurementSource;
  status?: VerificationStatus;
}

export interface UpdateRoomOperation {
  operation: "update_room";
  room_id: string;
  name?: string;
  height_m?: number;
  clear_height?: boolean;
  height_source?: MeasurementSource;
  height_status?: VerificationStatus;
  height_uncertainty_m?: number;
  clear_height_uncertainty?: boolean;
  expected_revision?: number;
}

export interface UpdateSegmentOperation {
  operation: "update_segment";
  segment_id: string;
  structural_type?: StructuralType;
  thickness_m?: number;
  clear_thickness?: boolean;
  source?: MeasurementSource;
  status?: VerificationStatus;
  uncertainty_m?: number;
  clear_uncertainty?: boolean;
  expected_revision?: number;
}

export interface UpdateWallOperation {
  operation: "update_wall";
  wall_id: string;
  structural_type?: StructuralType;
  thickness_m?: number;
  clear_thickness?: boolean;
  source?: MeasurementSource;
  status?: VerificationStatus;
  uncertainty_m?: number;
  clear_uncertainty?: boolean;
  expected_revision?: number;
}

export interface AddOpeningOperation {
  operation: "add_opening";
  opening_id: string;
  opening_type: OpeningType;
  segment_id: string;
  reference_vertex_id: string;
  distance_from_ref_m: number;
  width_m: number;
  height_m?: number;
  sill_height_m?: number;
  swing_direction?: SwingDirection;
  wall_id?: string;
  connects_room_ids?: string[];
  source?: MeasurementSource;
  status?: VerificationStatus;
  uncertainty_m?: number;
  expected_revision?: number;
}

export interface UpdateOpeningOperation {
  operation: "update_opening";
  opening_id: string;
  opening_type?: OpeningType;
  segment_id?: string;
  reference_vertex_id?: string;
  distance_from_ref_m?: number;
  width_m?: number;
  height_m?: number;
  clear_height?: boolean;
  sill_height_m?: number;
  clear_sill_height?: boolean;
  swing_direction?: SwingDirection;
  wall_id?: string;
  clear_wall_id?: boolean;
  connects_room_ids?: string[];
  source?: MeasurementSource;
  status?: VerificationStatus;
  uncertainty_m?: number;
  clear_uncertainty?: boolean;
  expected_revision?: number;
}

export interface DeleteOpeningOperation {
  operation: "delete_opening";
  opening_id: string;
  expected_revision?: number;
}

export interface SetVerificationStatusOperation {
  operation: "set_verification_status";
  target_kind: "vertex" | "segment" | "wall" | "opening" | "room_height";
  target_id: string;
  new_status: VerificationStatus;
  reason?: string;
  expected_revision?: number;
}

export type EditOperation =
  | MoveVertexOperation
  | ResizeSegmentOperation
  | MoveCoupledWallEndOperation
  | TranslateWallRigidOperation
  | UpdateRoomOperation
  | UpdateSegmentOperation
  | UpdateWallOperation
  | AddOpeningOperation
  | UpdateOpeningOperation
  | DeleteOpeningOperation
  | SetVerificationStatusOperation;

export interface VertexDelta {
  vertex_id: string;
  old_x: number;
  old_y: number;
  new_x: number;
  new_y: number;
  dx_m: number;
  dy_m: number;
  displacement_m: number;
  coordinate_origin: "user_input" | "calculated";
}

export interface SegmentDelta {
  segment_id: string;
  old_length_m: number;
  new_length_m: number;
  delta_length_m: number;
  old_angle_deg: number;
  new_angle_deg: number;
  delta_angle_deg: number;
}

export interface RoomMetricsDelta {
  room_id: string;
  room_name: string;
  old_area_m2: number | null;
  new_area_m2: number | null;
  delta_area_m2: number | null;
  old_perimeter_m: number | null;
  new_perimeter_m: number | null;
  delta_perimeter_m: number | null;
  old_volume_m3: number | null;
  new_volume_m3: number | null;
  delta_volume_m3: number | null;
  old_gross_wall_surface_m2: number | null;
  new_gross_wall_surface_m2: number | null;
  delta_gross_wall_surface_m2: number | null;
  old_net_wall_surface_m2: number | null;
  new_net_wall_surface_m2: number | null;
  delta_net_wall_surface_m2: number | null;
}

export interface OpeningImpact {
  opening_id: string;
  segment_id: string;
  change_kind: "added" | "updated" | "deleted" | "shifted" | "invalidated";
  valid_after: boolean;
  message_pl: string;
}

export interface ApprovedViolation {
  element_kind: "vertex" | "segment" | "wall" | "opening" | "room_height";
  element_id: string;
  indirect: boolean;
  message_pl: string;
}

export interface EditConflict {
  code: string;
  affected_element_id: string | null;
  message_pl: string;
}

export interface EditImpactPreview {
  preview_id: string;
  base_revision: number;
  operation_type: string;
  operation_summary_pl: string;
  stale_revision: boolean;
  changed_element_ids: string[];
  moved_vertices: VertexDelta[];
  segment_deltas: SegmentDelta[];
  room_deltas: RoomMetricsDelta[];
  opening_impacts: OpeningImpact[];
  conflicts: EditConflict[];
  approved_violations: ApprovedViolation[];
  safety_warnings: string[];
  validation: ValidationReport;
  can_apply: boolean;
  blocking_reasons_pl: string[];
  proposed_scene: SceneDTO | null;
}

export interface EditApplyResult {
  apartment: Record<string, unknown>;
  previous_revision: number;
  new_revision: number;
  preview: EditImpactPreview;
  scene: SceneDTO;
}

export interface ApplyResponse {
  result: EditApplyResult;
  summary: SessionStateSummary;
  history: HistoryEntry[];
  redo_history: HistoryEntry[];
  external_change_detected: boolean;
}

export interface HistoryTransitionResult {
  apartment: Record<string, unknown>;
  previous_revision: number;
  new_revision: number;
  action: "undo" | "redo";
  entry: HistoryEntry;
  is_dirty: boolean;
  scene: SceneDTO;
}

export interface HistoryTransitionResponse {
  transition: HistoryTransitionResult;
  summary: SessionStateSummary;
  history: HistoryEntry[];
  redo_history: HistoryEntry[];
  external_change_detected: boolean;
}

export interface SaveResponse {
  session_id: string;
  relative_path: string;
  sha256: string;
  revision: number;
  is_dirty: boolean;
  external_change_detected: boolean;
}

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: unknown;
  };
}

export type SelectedEntity =
  | { kind: "room"; id: string }
  | { kind: "wall"; id: string }
  | { kind: "segment"; id: string }
  | { kind: "vertex"; id: string }
  | { kind: "opening"; id: string };

export interface LayerVisibility {
  rooms: boolean;
  walls: boolean;
  wallAxes: boolean;
  segments: boolean;
  openings: boolean;
  dimensions: boolean;
  labels: boolean;
  vertices: boolean;
  grid: boolean;
  underlay: boolean;
  calibration: boolean;
  underlayOpacity: number;
}

// ---------------------------------------------------------------------------
// TASK 004D – Draft Creation, Underlay Import, Calibration & Tracing DTOs
// ---------------------------------------------------------------------------

export interface PointUV {
  u: number;
  v: number;
}

export interface Point2D {
  x: number;
  y: number;
}

export interface ControlMeasurement {
  id: string;
  label?: string | null;
  point_a: PointUV;
  point_b: PointUV;
  expected_distance_m: number;
  source?: MeasurementSource;
  status?: VerificationStatus;
}

export interface ControlCheckResult {
  measurement_id: string;
  label: string | null;
  point_a: PointUV;
  point_b: PointUV;
  expected_distance_m: number;
  calibrated_distance_m: number;
  discrepancy_m: number;
  signed_discrepancy_m: number;
  discrepancy_pct: number;
  within_tolerance: boolean;
  direction_angle_deg: number;
}

export interface UnderlayCalibration {
  coordinate_space: UnderlayCoordinateSpace;
  reference_point_a: PointUV;
  reference_point_b: PointUV;
  known_distance_m: number;
  known_distance_source: MeasurementSource;
  known_distance_status: VerificationStatus;
  meters_per_unit: number;
  rotation_deg: number;
  origin_underlay: PointUV;
  origin_model_m: Point2D;
  y_axis_inverted: boolean;
  tolerance_m: number;
  declared_scale_denom: number | null;
  anisotropy_suspected: boolean;
  anisotropy_ratio: number | null;
  max_discrepancy_m: number | null;
  control_checks: ControlCheckResult[];
  status: VerificationStatus;
}

export interface UnderlayReference {
  id: string;
  source_path: string;
  source_format: UnderlayFormat;
  source_sha256: string;
  coordinate_space: UnderlayCoordinateSpace;
  width_units: number;
  height_units: number;
  render_image_path: string | null;
  pdf_page: number | null;
  pdf_page_count: number | null;
  pdf_page_width_pt: number | null;
  pdf_page_height_pt: number | null;
  pdf_dpi: number | null;
  dxf_units_code: number | null;
  dxf_declared_units: string | null;
  dxf_layer_filter: string | null;
  dxf_layers: string[];
  dxf_unsupported_entity_counts: Record<string, number>;
  calibration: UnderlayCalibration | null;
  notes: string[];
}

export interface UnderlayFileSummary {
  relative_path: string;
  filename: string;
  extension: string;
  size_bytes: number;
  modified_at_utc: string;
}

export interface UnderlayListResponse {
  underlays: UnderlayFileSummary[];
}

export interface DxfSegmentPreviewDTO {
  layer: string;
  start: PointUV;
  end: PointUV;
  entity_type: string;
}

export interface ImportUnderlayRequest {
  relative_path?: string;
  filename?: string;
  data_base64?: string;
  underlay_id?: string;
  pdf_page?: number;
  pdf_dpi?: number;
  declared_scale?: number | null;
  dxf_units?: string | null;
  dxf_layer?: string | null;
}

export interface ImportUnderlayResponse {
  underlay: UnderlayReference;
  preview_image_path: string | null;
  dxf_segments: DxfSegmentPreviewDTO[];
  dxf_segment_count: number;
  dxf_segments_truncated: boolean;
}

export interface CalibrateUnderlayRequest {
  underlay: UnderlayReference;
  point_a: PointUV;
  point_b: PointUV;
  known_distance_m: number;
  known_distance_source?: MeasurementSource;
  known_distance_status?: VerificationStatus;
  align_horizontal?: boolean;
  rotation_deg?: number;
  tolerance_m?: number;
  control_measurements?: ControlMeasurement[];
}

export interface CalibrateUnderlayResponse {
  underlay: UnderlayReference;
}

export interface DiagonalMeasurement {
  from_vertex_index: number;
  to_vertex_index: number;
  length_m: number;
}

export interface RoomMeasurementInput {
  project_id: string;
  apartment_name: string;
  room_id: string;
  room_name: string;
  side_lengths_m: number[];
  diagonals: DiagonalMeasurement[];
  triangle_orientations?: number[] | null;
  height_m: number | null;
  source: MeasurementSource;
  check_tolerance_m: number;
}

export interface TriangulationResult {
  coordinates: Point2D[];
  check_discrepancies_m: Record<string, number>;
  max_discrepancy_m: number;
  within_tolerance: boolean;
  interior_angles_deg: number[];
  triangle_orientations: number[];
  alternative_valid_solutions: number;
  convexity_unverified: boolean;
}

export interface DraftRectRoomRequest {
  project_id: string;
  apartment_name: string;
  room_id: string;
  room_name: string;
  width_m: number;
  length_m: number;
  height_m: number | null;
  source: MeasurementSource;
  status: VerificationStatus;
  state: ApartmentState;
}

export interface DraftIrregularRoomRequest {
  project_id: string;
  apartment_name: string;
  room_id: string;
  room_name: string;
  vertices: Point2D[];
  height_m: number | null;
  source: MeasurementSource;
  status: VerificationStatus;
  state: ApartmentState;
}

export interface VectorizationInput {
  project_id: string;
  name: string;
  state: ApartmentState;
  underlay: UnderlayReference;
  vertices: Array<{ id: string; u: number; v: number }>;
  boundary_segments: Array<{
    id: string;
    start_vertex_id: string;
    end_vertex_id: string;
    structural_type?: StructuralType;
    thickness_m?: number | null;
  }>;
  rooms: Array<{
    id: string;
    name: string;
    vertex_ids: string[];
    height_m?: number | null;
    height_source?: MeasurementSource | null;
    height_status?: VerificationStatus;
  }>;
}

export interface DraftApartmentPreviewResponse {
  apartment: Record<string, unknown>;
  metrics: ApartmentMetrics | null;
  validation: ValidationReport;
  triangulation: TriangulationResult | null;
}

export interface CreateProjectResponse {
  project: ProjectSummary;
  session: SessionResponse | null;
}

// ---------------------------------------------------------------------------
// v0.5 – Recordings, Transcripts & AI Proposals (TASK 005C / 005D)
// ---------------------------------------------------------------------------

export type TranscriptOrigin = "audio" | "video" | "typed_text";
export type AiProvider = "gemini" | "ollama";
export type ValueOrigin = "user_statement" | "ai_estimation";
export type ProposalStatus =
  | "ready_for_preview"
  | "requires_clarification"
  | "blocked_policy"
  | "rejected";
export type HistoricalSubject = "wall" | "opening" | "room" | "other";

export interface RecordingSummary {
  relative_path: string;
  filename: string;
  extension: string;
  size_bytes: number;
  modified_at_utc: string;
}

export interface RecordingListResponse {
  recordings: RecordingSummary[];
}

export interface ImportRecordingRequest {
  relative_path?: string;
  filename?: string;
  data_base64?: string;
}

export interface ImportRecordingResponse {
  relative_path: string;
  transcript_id: string;
  duration_s: number;
  origin: "audio" | "video";
  warnings: string[];
  has_existing_transcript: boolean;
}

export interface TranscriptSegment {
  start_s: number;
  end_s: number;
  text: string;
}

export interface FieldNoteTranscript {
  transcript_id: string;
  text: string;
  origin: TranscriptOrigin;
  language: string;
  segments: TranscriptSegment[];
  source_file_sha256: string | null;
  transcription_model: string | null;
  transcription_model_version: string | null;
}

export interface TranscriptSummary {
  transcript_id: string;
  relative_path: string;
  origin: string;
  language: string;
  preview_text: string;
  size_bytes: number;
  modified_at_utc: string;
}

export interface TranscriptListResponse {
  transcripts: TranscriptSummary[];
}

export interface TranscribeRequest {
  relative_path: string;
  provider?: "gemini";
  model?: string | null;
}

export interface TranscribeResponse {
  transcript: FieldNoteTranscript;
  relative_path: string;
  cached: boolean;
  duration_s: number;
  warnings: string[];
}

export interface UpdateTranscriptRequest {
  text: string;
}

export interface ClarificationQuestion {
  question_id: string;
  text_pl: string;
  element_id: string | null;
  missing_field: string | null;
}

export interface ProposalIssue {
  code: string;
  message_pl: string;
  affected_element_id: string | null;
}

export interface HistoricalDeclaration {
  declaration_id: string;
  source_transcript_id: string;
  raw_source_excerpt: string;
  subject: HistoricalSubject;
  referenced_element_id: string | null;
  source: "user_statement";
  status: "unverified";
  warnings: string[];
}

export interface AiProposal {
  proposal_id: string;
  source_transcript_id: string;
  expected_revision: number;
  status: ProposalStatus;
  value_origin: ValueOrigin;
  raw_source_excerpt: string;
  referenced_element_id: string | null;
  proposed_operation: EditOperation | null;
  clarification_questions: ClarificationQuestion[];
  issues: ProposalIssue[];
  warnings: string[];
}

export interface ProposalAssessment {
  proposal: AiProposal;
  preview: EditImpactPreview | null;
  can_apply: boolean;
}

export interface EvaluatedProposalBatch {
  source_transcript_id: string;
  base_revision: number;
  extractor_name: string;
  extractor_model: string | null;
  assessments: ProposalAssessment[];
  historical_declarations: HistoricalDeclaration[];
  clarification_questions: ClarificationQuestion[];
  issues: ProposalIssue[];
}

export interface AiProposeRequest {
  provider: AiProvider;
  model?: string | null;
  ollama_url?: string;
  transcript_id?: string;
  text?: string;
  selected_element_id?: string | null;
  include_proposed_scene?: boolean;
}

export interface AiProposeResponse {
  session_id: string;
  base_revision: number;
  batch: EvaluatedProposalBatch;
  session_summary: SessionStateSummary;
}

export interface AiPreviewProposalRequest {
  proposal: AiProposal;
  transcript_id?: string;
  text?: string;
  include_proposed_scene?: boolean;
}

// ---------------------------------------------------------------------------
// v0.6 – Automatic Documentation Dossier, Photos & Docs Export (TASK 006D)
// ---------------------------------------------------------------------------

export type PhotoElementKind = "room" | "wall" | "opening" | "segment" | "general";

export type DocsExportFormat = "docx" | "xlsx" | "photos_pdf" | "zip";

export interface DossierMetadata {
  address?: string | null;
  city?: string | null;
  postal_code?: string | null;
  building_year?: string | null;
  floor_label?: string | null;
  apartment_number?: string | null;
  client_name?: string | null;
  prepared_by?: string | null;
  inspection_date?: string | null;
  building_notes?: string | null;
  general_notes?: string | null;
}

export interface PhotoAttachment {
  photo_id: string;
  relative_path: string;
  filename: string;
  sha256: string;
  caption: string | null;
  taken_at: string | null;
  linked_element_kind: PhotoElementKind;
  linked_element_id: string | null;
  width_px: number | null;
  height_px: number | null;
  content_type: "image/jpeg" | "image/png" | "image/webp";
}

export interface DocumentationDossier {
  schema_version: "1.0";
  project_id: string;
  linked_relative_path: string;
  metadata: DossierMetadata;
  photos: PhotoAttachment[];
  updated_at_utc: string | null;
}

export interface MissingDataItem {
  category: string;
  element_id: string;
  field: string;
  message_pl: string;
}

export interface OrphanedPhotoLink {
  photo_id: string;
  linked_element_kind: PhotoElementKind;
  linked_element_id: string;
  message_pl: string;
}

export interface DossierResponse {
  dossier: DocumentationDossier;
  persisted: boolean;
  missing_items: MissingDataItem[];
  orphaned_photos: OrphanedPhotoLink[];
}

export interface UpdateDossierRequest {
  metadata: DossierMetadata;
}

export interface PhotoListResponse {
  photos: PhotoAttachment[];
  orphaned_photos: OrphanedPhotoLink[];
}

export interface UploadPhotoRequest {
  filename: string;
  data_base64: string;
  caption?: string | null;
  taken_at?: string | null;
  linked_element_kind?: PhotoElementKind;
  linked_element_id?: string | null;
}

export interface UploadPhotoResponse {
  photo: PhotoAttachment;
  had_exif_stripped: boolean;
  orphaned_photos: OrphanedPhotoLink[];
}

export interface UpdatePhotoRequest {
  caption?: string | null;
  taken_at?: string | null;
  linked_element_kind: PhotoElementKind;
  linked_element_id: string | null;
}

export interface ExportDocsRequest {
  format: DocsExportFormat;
  scale?: 20 | 50 | 100 | null;
  paper?: "A4" | "A3";
  include_floor_plan?: boolean;
  include_docx?: boolean;
  include_xlsx?: boolean;
  include_photo_pdf?: boolean;
  include_underlay_in_svg?: boolean;
}

// ---------------------------------------------------------------------------
// v0.7 – Differential Inventory, Persistent History & Snapshots (TASK 007D)
// ---------------------------------------------------------------------------

export type DiffMode = "id_and_geometry" | "id_only";
export type DiffViewMode = "demolition" | "new_elements" | "combined";
export type MatchMethod = "id" | "geometry" | "none";
export type ChangeKind = "unchanged" | "modified" | "added" | "removed";
export type OpeningChangeKind =
  | "unchanged"
  | "modified"
  | "added"
  | "removed"
  | "bricked_up"
  | "pierced";
export type StructuralWarningSeverity = "WARNING" | "CRITICAL";
export type DiffHatchPattern = "none" | "diagonal_demo" | "cross_new" | "dashed_mod";
export type DiffExportFormat =
  | "json"
  | "svg"
  | "dxf"
  | "pdf"
  | "report_pdf"
  | "xlsx"
  | "docx"
  | "zip";
export type ChangeEventKind =
  | "saved"
  | "saved_as"
  | "cloned_from"
  | "snapshot_created"
  | "restored_notice";

export interface DiffOptions {
  mode?: DiffMode;
  tolerance_m?: number;
  room_iou_threshold?: number;
  wall_angle_tolerance_deg?: number;
  wall_angle_change_tol_deg?: number;
  wall_axis_distance_tol_m?: number;
  wall_min_overlap_ratio?: number;
  opening_overlap_ratio?: number;
  opening_distance_tol_m?: number;
  coordinate_frame_shift_warn_m?: number;
}

export interface PolygonShape2D {
  exterior: Point2D[];
  holes: Point2D[][];
}

export interface ScenePolygonShape {
  exterior: ScenePoint[];
  holes: ScenePoint[][];
}

export interface MetricDelta {
  baseline: number | null;
  target: number | null;
  delta: number | null;
  delta_pct: number | null;
}

export interface WallGeometryDiff {
  retained_polygons_m: PolygonShape2D[];
  demolished_polygons_m: PolygonShape2D[];
  added_polygons_m: PolygonShape2D[];
  retained_area_m2: number | null;
  demolished_area_m2: number | null;
  added_area_m2: number | null;
  demolished_length_m: number;
  added_length_m: number;
}

export interface RoomDiff {
  diff_id: string;
  change_kind: ChangeKind;
  matched_by: MatchMethod;
  baseline_id: string | null;
  target_id: string | null;
  baseline_name: string | null;
  target_name: string | null;
  iou: number | null;
  baseline_polygon_m: PolygonShape2D | null;
  target_polygon_m: PolygonShape2D | null;
  label_point_m: Point2D | null;
  baseline_label_point_m: Point2D | null;
  target_label_point_m: Point2D | null;
  area_m2: MetricDelta;
  perimeter_m: MetricDelta;
  height_m: MetricDelta;
  volume_m3: MetricDelta;
  gross_wall_surface_m2: MetricDelta;
  openings_area_m2: MetricDelta;
  net_wall_surface_m2: MetricDelta;
  baseline_height_source: MeasurementSource | null;
  target_height_source: MeasurementSource | null;
  baseline_height_status: VerificationStatus | null;
  target_height_status: VerificationStatus | null;
  changed_fields: string[];
}

export interface WallDiff {
  diff_id: string;
  change_kind: ChangeKind;
  matched_by: MatchMethod;
  baseline_id: string | null;
  target_id: string | null;
  baseline_structural_type: StructuralType | null;
  target_structural_type: StructuralType | null;
  baseline_status: VerificationStatus | null;
  target_status: VerificationStatus | null;
  baseline_source: MeasurementSource | null;
  target_source: MeasurementSource | null;
  baseline_axis_start_m: Point2D | null;
  baseline_axis_end_m: Point2D | null;
  target_axis_start_m: Point2D | null;
  target_axis_end_m: Point2D | null;
  length_m: MetricDelta;
  thickness_m: MetricDelta;
  measured_gap_m: MetricDelta;
  footprint_area_m2: MetricDelta;
  geometry_diff: WallGeometryDiff;
  changed_fields: string[];
  structural_warning_codes: string[];
}

export interface OpeningDiff {
  diff_id: string;
  change_kind: OpeningChangeKind;
  matched_by: MatchMethod;
  baseline_id: string | null;
  target_id: string | null;
  baseline_opening_type: OpeningType | null;
  target_opening_type: OpeningType | null;
  baseline_wall_id: string | null;
  target_wall_id: string | null;
  baseline_segment_id: string | null;
  target_segment_id: string | null;
  baseline_start_m: Point2D | null;
  baseline_end_m: Point2D | null;
  target_start_m: Point2D | null;
  target_end_m: Point2D | null;
  baseline_swing_direction: SwingDirection | null;
  target_swing_direction: SwingDirection | null;
  baseline_status: VerificationStatus | null;
  target_status: VerificationStatus | null;
  baseline_source: MeasurementSource | null;
  target_source: MeasurementSource | null;
  width_m: MetricDelta;
  height_m: MetricDelta;
  sill_height_m: MetricDelta;
  area_m2: MetricDelta;
  changed_fields: string[];
  structural_warning_codes: string[];
}

export interface StructuralWarning {
  code: string;
  severity: StructuralWarningSeverity;
  element_kind: "wall" | "opening";
  element_id: string;
  structural_type: StructuralType;
  message_pl: string;
}

export interface DiffSummary {
  rooms_unchanged: number;
  rooms_modified: number;
  rooms_added: number;
  rooms_removed: number;
  walls_unchanged: number;
  walls_modified: number;
  walls_added: number;
  walls_removed: number;
  openings_unchanged: number;
  openings_modified: number;
  openings_added: number;
  openings_removed: number;
  openings_bricked_up: number;
  openings_pierced: number;
  geometry_matched_count: number;
  total_floor_area_m2: MetricDelta;
  total_volume_m3: MetricDelta;
  total_gross_wall_surface_m2: MetricDelta;
  total_openings_area_m2: MetricDelta;
  total_net_wall_surface_m2: MetricDelta;
  total_demolished_wall_area_m2: number | null;
  total_added_wall_area_m2: number | null;
  total_demolished_wall_length_m: number;
  total_added_wall_length_m: number;
  structural_warning_count: number;
  critical_warning_count: number;
}

export interface ApartmentDiff {
  schema_version: "1.0";
  baseline_project_id: string;
  target_project_id: string;
  baseline_name: string;
  target_name: string;
  baseline_state: ApartmentState;
  target_state: ApartmentState;
  baseline_label: string | null;
  target_label: string | null;
  baseline_path: string | null;
  target_path: string | null;
  options: DiffOptions;
  draft_notice: string;
  coordinate_frame_warning: string | null;
  same_project_id: boolean;
  summary: DiffSummary;
  rooms: RoomDiff[];
  walls: WallDiff[];
  openings: OpeningDiff[];
  structural_warnings: StructuralWarning[];
  baseline_metrics: ApartmentMetrics;
  target_metrics: ApartmentMetrics;
}

export interface DiffLegendItem {
  kind_key: string;
  label_pl: string;
  stroke_hex: string;
  fill_hex: string;
  stroke_dasharray: string | null;
  hatch_pattern: DiffHatchPattern;
}

export interface DiffSceneRoom {
  diff_id: string;
  element_id: string;
  name: string;
  change_kind: ChangeKind;
  matched_by: MatchMethod;
  polygon_svg: ScenePolygonShape;
  label_point_svg: ScenePoint | null;
  label_pl: string;
}

export interface DiffSceneWall {
  diff_id: string;
  element_id: string;
  change_kind: ChangeKind;
  layer_kind: "existing" | "demolished" | "added";
  matched_by: MatchMethod;
  structural_type: StructuralType;
  polygon_svg: ScenePolygonShape | null;
  axis_start_svg: ScenePoint | null;
  axis_end_svg: ScenePoint | null;
  hatch_pattern: DiffHatchPattern;
  has_warning: boolean;
}

export interface DiffSceneOpening {
  diff_id: string;
  element_id: string;
  change_kind: OpeningChangeKind;
  matched_by: MatchMethod;
  opening_type: OpeningType;
  start_svg: ScenePoint;
  end_svg: ScenePoint;
  label_svg: ScenePoint;
  label_pl: string;
  has_warning: boolean;
}

export interface DiffSceneDTO {
  baseline_project_id: string;
  target_project_id: string;
  baseline_state: ApartmentState;
  target_state: ApartmentState;
  view_mode: DiffViewMode;
  coordinate_system: "svg_y_down";
  units_model: "m";
  scale_px_per_meter: number;
  bounds_m: SceneBounds;
  viewbox: SceneViewBox;
  transform: SceneTransformParams;
  draft_notice: string;
  coordinate_frame_warning: string | null;
  rooms: DiffSceneRoom[];
  walls: DiffSceneWall[];
  openings: DiffSceneOpening[];
  legend_items: DiffLegendItem[];
  structural_warnings: StructuralWarning[];
}

export interface ProjectLineage {
  parent_relative_path: string;
  parent_state: ApartmentState;
  parent_sha256: string;
  parent_revision: number;
  cloned_at_utc: string;
  note: string | null;
}

export interface PersistentChangeEntry {
  entry_id: string;
  timestamp_utc: string;
  event_kind: ChangeEventKind;
  revision: number;
  sha256: string;
  summary_pl: string;
  operation_types: string[];
  affected_element_ids: string[];
  author_label: string | null;
}

export interface SnapshotRecord {
  snapshot_id: string;
  label: string;
  note: string | null;
  state: ApartmentState;
  revision: number;
  sha256: string;
  relative_path: string;
  created_at_utc: string;
  size_bytes: number;
}

export interface ProjectChangeLog {
  schema_version: "1.0";
  project_id: string;
  linked_relative_path: string;
  state: ApartmentState;
  lineage: ProjectLineage | null;
  entries: PersistentChangeEntry[];
  snapshots: SnapshotRecord[];
  updated_at_utc: string | null;
}

export interface DiffSourceRef {
  kind: "file" | "session" | "snapshot";
  relative_path?: string | null;
  session_id?: string | null;
  snapshot_id?: string | null;
}

export interface CloneStateRequest {
  target_relative_path: string;
  target_state: ApartmentState;
  new_name?: string | null;
  note?: string | null;
  overwrite?: boolean;
  open_session?: boolean;
}

export interface CloneStateResponse {
  source_relative_path: string;
  project: ProjectSummary;
  change_log: ProjectChangeLog;
  session: SessionResponse | null;
}

export interface ChangeLogResponse {
  change_log: ProjectChangeLog;
  persisted: boolean;
}

export interface CreateSnapshotRequest {
  label: string;
  note?: string | null;
  snapshot_id?: string | null;
}

export interface CreateSnapshotResponse {
  snapshot: SnapshotRecord;
  change_log: ProjectChangeLog;
}

export interface DiffCompareRequest {
  baseline: DiffSourceRef;
  target: DiffSourceRef;
  options?: DiffOptions | null;
  include_scene?: boolean;
  view_mode?: DiffViewMode;
}

export interface DiffCompareResponse {
  diff: ApartmentDiff;
  scene: DiffSceneDTO | null;
}

export interface DiffExportRequest {
  baseline: DiffSourceRef;
  target: DiffSourceRef;
  options?: DiffOptions | null;
  format: DiffExportFormat;
  view_mode?: DiffViewMode;
  scale?: 20 | 50 | 100 | null;
  paper?: "A4" | "A3";
  include_docs?: boolean;
}

// ---------------------------------------------------------------------------
// Local Property Catalog, Documents & Site Context (v0.8 – TASK 008D)
// ---------------------------------------------------------------------------

export type DocumentCategory =
  | "protocol"
  | "permit"
  | "project"
  | "contract"
  | "photo_archive"
  | "note"
  | "other";

export type OwnerKind = "building" | "unit";

export type SiteContextSourceKind = "uldk" | "bdot10k" | "orthophoto" | "local_import";

export type OfflineContextSourceKind = "local_import" | "bdot10k" | "orthophoto";

export type SearchResultKind =
  | "building"
  | "unit"
  | "inventory_file"
  | "photo"
  | "document"
  | "history"
  | "site_context";

export interface BuildingCreate {
  building_id?: string | null;
  name: string;
  address?: string | null;
  city?: string | null;
  postal_code?: string | null;
  year_built?: number | null;
  floors_count?: number | null;
  parcel_teryt_id?: string | null;
  north_angle_deg?: number | null;
  notes?: string | null;
}

export interface BuildingUpdate {
  name?: string | null;
  address?: string | null;
  city?: string | null;
  postal_code?: string | null;
  year_built?: number | null;
  floors_count?: number | null;
  parcel_teryt_id?: string | null;
  north_angle_deg?: number | null;
  notes?: string | null;
}

export interface BuildingRecord {
  building_id: string;
  name: string;
  address: string | null;
  city: string | null;
  postal_code: string | null;
  year_built: number | null;
  floors_count: number | null;
  parcel_teryt_id: string | null;
  north_angle_deg: number | null;
  notes: string | null;
  unit_count: number;
  document_count: number;
  context_count: number;
  created_at_utc: string;
  updated_at_utc: string;
}

export interface UnitCreate {
  unit_id?: string | null;
  building_id: string;
  label: string;
  unit_number?: string | null;
  floor_label?: string | null;
  project_id?: string | null;
  tags?: string[];
  notes?: string | null;
}

export interface UnitUpdate {
  building_id?: string | null;
  label?: string | null;
  unit_number?: string | null;
  floor_label?: string | null;
  project_id?: string | null;
  tags?: string[] | null;
  notes?: string | null;
}

export interface UnitRecord {
  unit_id: string;
  building_id: string;
  building_name: string | null;
  label: string;
  unit_number: string | null;
  floor_label: string | null;
  project_id: string | null;
  tags: string[];
  notes: string | null;
  inventory_file_count: number;
  document_count: number;
  photo_count: number;
  context_count: number;
  created_at_utc: string;
  updated_at_utc: string;
}

export interface InventoryFileIndex {
  relative_path: string;
  unit_id: string | null;
  project_id: string;
  name: string;
  state: ApartmentState;
  schema_version: string;
  room_count: number;
  geometric_floor_area_m2: number | null;
  has_underlay: boolean;
  is_valid: boolean;
  sha256: string;
  modified_at_utc: string;
  snapshot_count: number;
  change_log_entry_count: number;
  lineage_parent_path: string | null;
  latest_event_summary_pl: string | null;
  photo_count: number;
  room_names: string[];
}

export interface PropertyDocumentRecord {
  document_id: string;
  owner_kind: OwnerKind;
  owner_id: string;
  title: string;
  category: DocumentCategory;
  relative_path: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  notes: string | null;
  created_at_utc: string;
}

export interface PhotoIndexRecord {
  photo_id: string;
  linked_relative_path: string;
  unit_id: string | null;
  filename: string;
  caption: string | null;
  linked_element_kind: string;
  linked_element_id: string | null;
  sha256: string;
}

export interface SiteContextRecord {
  context_id: string;
  owner_kind: OwnerKind;
  owner_id: string;
  source_kind: SiteContextSourceKind;
  verification_status: "unverified";
  parcel_teryt_id: string | null;
  crs: string | null;
  north_angle_deg: number | null;
  bbox_epsg2180: [number, number, number, number] | null;
  bbox_wgs84: [number, number, number, number] | null;
  centroid_lat: number | null;
  centroid_lon: number | null;
  geometry_geojson_json: string | null;
  local_asset_path: string | null;
  sha256: string | null;
  attribution_pl: string;
  disclaimer_pl: string;
  fetched_at_utc: string;
  notes: string | null;
}

export interface SearchResultItem {
  kind: SearchResultKind;
  entity_id: string;
  title: string;
  snippet: string;
  owner_label: string | null;
  linked_relative_path: string | null;
  unit_id: string | null;
  building_id: string | null;
  rank: number;
}

export interface SearchResponse {
  query: string;
  engine: "fts5" | "like";
  total: number;
  items: SearchResultItem[];
}

export interface CatalogStats {
  schema_version: string;
  db_relative_path: string;
  search_engine: "fts5" | "like";
  building_count: number;
  unit_count: number;
  inventory_file_count: number;
  linked_inventory_file_count: number;
  document_count: number;
  photo_count: number;
  site_context_count: number;
  change_event_count: number;
  last_reindexed_at_utc: string | null;
}

export interface CatalogInventoryLink {
  relative_path: string;
  unit_id: string;
}

export interface CatalogBackupPayload {
  schema_version: "1.0";
  exported_at_utc: string;
  buildings: BuildingRecord[];
  units: UnitRecord[];
  inventory_links: CatalogInventoryLink[];
  documents: PropertyDocumentRecord[];
  site_contexts: SiteContextRecord[];
}

export interface CatalogDeleteResponse {
  deleted: boolean;
  building_id?: string;
  unit_id?: string;
  document_id?: string;
  context_id?: string;
  cleanup_warnings?: string[];
}

export interface UploadDocumentRequest {
  owner_kind: OwnerKind;
  owner_id: string;
  title: string;
  category?: DocumentCategory;
  filename: string;
  data_base64: string;
  notes?: string | null;
}

export interface ImportContextRequest {
  owner_kind: OwnerKind;
  owner_id: string;
  filename: string;
  data_base64: string;
  source_kind?: OfflineContextSourceKind;
  crs?: string | null;
  parcel_teryt_id?: string | null;
  attribution_pl?: string;
  notes?: string | null;
}

export interface FetchUldkRequest {
  owner_kind: OwnerKind;
  owner_id: string;
  mode: "by_id" | "by_xy";
  teryt_id?: string | null;
  x?: number | null;
  y?: number | null;
  srid?: 2180 | 4326;
  allow_network: boolean;
  timeout_s?: number;
  notes?: string | null;
}

export interface FetchOrthophotoRequest {
  owner_kind: OwnerKind;
  owner_id: string;
  bbox_epsg2180: [number, number, number, number];
  width_px?: number;
  height_px?: number;
  parcel_teryt_id?: string | null;
  allow_network: boolean;
  timeout_s?: number;
  notes?: string | null;
}

// ---------------------------------------------------------------------------
// v0.9 – Quantity Takeoff (TASK 009D)
// ---------------------------------------------------------------------------

export type FloorFinishKind =
  | "none"
  | "panels"
  | "parquet"
  | "tiles"
  | "screed"
  | "carpet"
  | "other";

export type WallFinishKind = "none" | "paint" | "plaster" | "tiles" | "wallpaper" | "other";

export type CeilingFinishKind = "none" | "paint" | "plaster" | "suspended_flat" | "other";

export type OpeningDeductionMode = "exact_net" | "knr_threshold";

export type TakeoffWarningSeverity = "INFO" | "WARNING" | "CRITICAL";

export type MaterialCategory =
  | "flooring"
  | "floor_tiles"
  | "ceiling"
  | "wall_plaster"
  | "wall_paint"
  | "wall_tiles"
  | "baseboard"
  | "demolition_wall"
  | "new_wall"
  | "bricked_up_opening"
  | "pierced_opening";

export type MaterialUnit = "m2" | "m" | "m3" | "pcs";

export type TakeoffExportFormat = "json" | "csv" | "xlsx";

export interface WasteRates {
  tiles_pct: number;
  flooring_pct: number;
  baseboards_pct: number;
  paint_pct: number;
  plaster_pct: number;
  ceiling_pct: number;
}

export interface RoomFinishSpec {
  room_id: string;
  floor_finish: FloorFinishKind;
  wall_finish: WallFinishKind;
  ceiling_finish: CeilingFinishKind;
  include_plaster: boolean;
  include_baseboard: boolean;
  tile_height_m: number | null;
  notes: string | null;
}

export interface TakeoffProfile {
  schema_version: "1.0";
  profile_name: string;
  waste_rates: WasteRates;
  opening_deduction_mode: OpeningDeductionMode;
  deduction_threshold_m2: number;
  paint_above_tiles: boolean;
  include_ceiling_paint: boolean;
  include_default_plaster: boolean;
  include_default_baseboard: boolean;
  room_finishes: RoomFinishSpec[];
  notes: string | null;
}

export interface QuantityValue {
  net: number | null;
  waste_pct: number;
  gross: number | null;
}

export interface TakeoffWarning {
  code: string;
  severity: TakeoffWarningSeverity;
  message_pl: string;
  affected_element_id: string | null;
}

export interface NormAreaIndicators {
  pn_70_b_02365_factor: number | null;
  pn_70_b_02365_area_m2: number | null;
  pn_iso_9836_factor: number | null;
  pn_iso_9836_area_m2: number | null;
  note_pl: string;
}

export interface RoomTakeoff {
  room_id: string;
  room_name: string;
  finish: RoomFinishSpec;
  floor_area_m2: number;
  ceiling_area_flat_m2: number;
  perimeter_m: number;
  height_m: number | null;
  volume_m3: number | null;
  gross_wall_surface_m2: number | null;
  openings_area_m2: number | null;
  net_wall_surface_m2: number | null;
  opening_count: number;
  plaster_deduction_area_m2: number | null;
  plaster_wall_area_m2: number | null;
  paint_wall_area_m2: number | null;
  tile_wall_area_m2: number | null;
  baseboard_length_m: number | null;
  floor_tiles_area_m2: number;
  flooring_area_m2: number;
  ceiling_paint_area_m2: number;
  norm_indicators: NormAreaIndicators;
  warnings: TakeoffWarning[];
}

export interface MaterialSummaryLine {
  line_id: string;
  category: MaterialCategory;
  label_pl: string;
  unit: MaterialUnit;
  quantity: QuantityValue;
  is_complete: boolean;
  missing_room_ids: string[];
  note_pl: string | null;
}

export interface DemolitionTakeoffItem {
  diff_id: string;
  element_kind: "wall" | "opening";
  change_kind: string;
  baseline_id: string | null;
  target_id: string | null;
  structural_type: StructuralType;
  length_m: number | null;
  thickness_m: number | null;
  height_m: number | null;
  area_footprint_m2: number | null;
  area_elevation_m2: number | null;
  volume_m3: number | null;
  warning_codes: string[];
  warning_severity: TakeoffWarningSeverity | null;
}

export interface TakeoffReport {
  schema_version: "1.0";
  project_id: string;
  project_name: string;
  state: ApartmentState;
  profile: TakeoffProfile;
  draft_notice: string;
  flat_ceiling_note_pl: string;
  height_norm_note_pl: string;
  structural_disclaimer_pl: string;
  has_diff: boolean;
  baseline_project_id: string | null;
  room_count: number;
  total_floor_area_m2: number;
  total_ceiling_area_flat_m2: number;
  total_volume_m3: number | null;
  total_gross_wall_surface_m2: number | null;
  total_openings_area_m2: number | null;
  total_net_wall_surface_m2: number | null;
  total_plaster_wall_area_m2: number | null;
  total_paint_wall_area_m2: number | null;
  total_wall_tiles_area_m2: number | null;
  total_floor_tiles_area_m2: number;
  total_flooring_area_m2: number;
  total_ceiling_paint_area_m2: number;
  total_baseboard_length_m: number | null;
  total_pn_70_b_02365_area_m2: number | null;
  total_pn_iso_9836_area_m2: number | null;
  total_demolished_wall_length_m: number | null;
  total_demolished_wall_area_footprint_m2: number | null;
  total_demolished_wall_volume_m3: number | null;
  total_added_wall_length_m: number | null;
  total_added_wall_area_footprint_m2: number | null;
  total_added_wall_volume_m3: number | null;
  rooms: RoomTakeoff[];
  materials: MaterialSummaryLine[];
  demolition_and_new: DemolitionTakeoffItem[];
  warnings: TakeoffWarning[];
  structural_warnings: StructuralWarning[];
}

export interface TakeoffProfileResponse {
  profile: TakeoffProfile;
  persisted: boolean;
  preset_typical_waste: WasteRates;
  updated_at_utc: string | null;
}

export interface UpdateTakeoffProfileRequest {
  profile: TakeoffProfile;
}

export interface TakeoffCalculateRequest {
  profile?: TakeoffProfile | null;
  baseline?: DiffSourceRef | null;
  diff_options?: DiffOptions | null;
}

export interface TakeoffExportRequest {
  format: TakeoffExportFormat;
  profile?: TakeoffProfile | null;
  baseline?: DiffSourceRef | null;
  diff_options?: DiffOptions | null;
}

// ---------------------------------------------------------------------------
// Business Pilot (v1.0 – TASK 010D)
// ---------------------------------------------------------------------------

export type PilotStatus = "draft" | "in_progress" | "completed" | "archived";
export type ParticipantRole = "operator" | "architect" | "inspector" | "owner" | "other";
export type EquipmentKind =
  | "laser_rangefinder"
  | "tape_measure"
  | "android_camera"
  | "ios_lidar"
  | "archival_underlay"
  | "voice_recorder"
  | "other";
export type CaptureMethod =
  | "triangulation"
  | "underlay_vectorization"
  | "editor_manual"
  | "imported_scan"
  | "mixed";
export type TimePhase =
  | "field_measurement"
  | "underlay_calibration"
  | "vectorization_editing"
  | "documentation_photos"
  | "takeoff_export"
  | "review_qa"
  | "other";
export type ChecklistStatus = "pending" | "passed" | "failed" | "not_applicable";
export type FeedbackSeverity = "BLOCKER" | "HIGH" | "MEDIUM" | "LOW" | "PRAISE";
export type PilotExportFormat = "json" | "csv" | "pdf" | "xlsx";

export interface PilotToleranceConfig {
  length_tolerance_mm: number;
  area_tolerance_pct: number;
  informational_only: true;
}

export interface PilotChecklistItem {
  item_id: string;
  category: string;
  label_pl: string;
  status: ChecklistStatus;
  note: string | null;
  updated_at_utc: string | null;
}

export interface ControlCheckSample {
  sample_id: string;
  label: string;
  element_id: string | null;
  reference_m: number;
  measured_m: number;
  source: MeasurementSource;
  note: string | null;
}

export interface TimeEntry {
  entry_id: string;
  phase: TimePhase;
  actor_role: ParticipantRole;
  actual_minutes: number;
  baseline_minutes: number | null;
  baseline_source: string | null;
  note: string | null;
  recorded_at_utc: string;
}

export interface PilotFeedbackItem {
  feedback_id: string;
  actor_role: ParticipantRole;
  severity: FeedbackSeverity;
  area: string;
  message_pl: string;
  element_id: string | null;
  created_at_utc: string;
}

export interface PilotCase {
  schema_version: "1.0";
  case_id: string;
  title: string;
  project_relative_path: string | null;
  reference_relative_path: string | null;
  object_profile: string | null;
  status: PilotStatus;
  equipment: EquipmentKind[];
  capture_method: CaptureMethod;
  participants: ParticipantRole[];
  tolerances: PilotToleranceConfig;
  checklist: PilotChecklistItem[];
  control_samples: ControlCheckSample[];
  time_entries: TimeEntry[];
  feedback: PilotFeedbackItem[];
  notes: string | null;
  created_at_utc: string;
  updated_at_utc: string;
}

export interface ControlSampleError {
  sample_id: string;
  label: string;
  element_id: string | null;
  reference_m: number;
  measured_m: number;
  error_mm: number;
  abs_error_mm: number;
  within_tolerance: boolean;
  source: MeasurementSource;
}

export interface ControlAccuracySummary {
  tolerance_mm: number;
  sample_count: number;
  passed_count: number;
  failed_count: number;
  mae_mm: number | null;
  rmse_mm: number | null;
  max_abs_error_mm: number | null;
  within_tolerance: boolean | null;
  samples: ControlSampleError[];
}

export interface RoomAccuracyDelta {
  diff_id: string;
  matched_by: MatchMethod;
  reference_room_id: string | null;
  pilot_room_id: string | null;
  room_name: string;
  ref_area_m2: number | null;
  pilot_area_m2: number | null;
  delta_area_m2: number | null;
  delta_area_pct: number | null;
  within_area_tolerance: boolean | null;
  ref_perimeter_m: number | null;
  pilot_perimeter_m: number | null;
  delta_perimeter_m: number | null;
  ref_height_m: number | null;
  pilot_height_m: number | null;
  delta_height_mm: number | null;
}

export interface ModelAccuracySummary {
  area_tolerance_pct: number;
  reference_project_id: string;
  pilot_project_id: string;
  matched_room_count: number;
  unmatched_reference_rooms: number;
  unmatched_pilot_rooms: number;
  wall_count_reference: number;
  wall_count_pilot: number;
  opening_count_reference: number;
  opening_count_pilot: number;
  total_floor_area_ref_m2: number | null;
  total_floor_area_pilot_m2: number | null;
  total_floor_area_delta_m2: number | null;
  total_floor_area_delta_pct: number | null;
  area_mae_m2: number | null;
  area_rmse_m2: number | null;
  area_max_abs_m2: number | null;
  area_max_abs_pct: number | null;
  height_sample_count: number;
  height_mae_mm: number | null;
  height_max_abs_mm: number | null;
  all_rooms_within_tolerance: boolean | null;
  coordinate_frame_warning: string | null;
  rooms: RoomAccuracyDelta[];
}

export interface PhaseTimeSummary {
  phase: TimePhase;
  entry_count: number;
  actual_minutes: number;
  baseline_coverage_count: number;
  actual_minutes_with_baseline: number | null;
  baseline_minutes: number | null;
  saved_minutes: number | null;
  saved_pct: number | null;
}

export interface TimeMetricsSummary {
  total_entry_count: number;
  baseline_coverage_count: number;
  total_actual_minutes: number;
  actual_minutes_with_baseline: number | null;
  total_baseline_minutes: number | null;
  total_saved_minutes: number | null;
  total_saved_pct: number | null;
  phases: PhaseTimeSummary[];
  note_pl: string;
}

export interface ChecklistSummary {
  total_count: number;
  passed_count: number;
  failed_count: number;
  pending_count: number;
  not_applicable_count: number;
  completion_pct: number | null;
  pass_rate_pct: number | null;
}

export interface FeedbackSummary {
  total_count: number;
  blocker_count: number;
  high_count: number;
  medium_count: number;
  low_count: number;
  praise_count: number;
}

export interface PilotCaseEvaluation {
  schema_version: "1.0";
  case: PilotCase;
  draft_notice: string;
  disclaimer_pl: string;
  checklist_summary: ChecklistSummary;
  control_accuracy: ControlAccuracySummary;
  model_accuracy: ModelAccuracySummary | null;
  time_summary: TimeMetricsSummary;
  feedback_summary: FeedbackSummary;
  ready_for_rollout_review: boolean;
  readiness_blockers_pl: string[];
  warnings_pl: string[];
}

export interface PilotCohortSummary {
  schema_version: "1.0";
  draft_notice: string;
  disclaimer_pl: string;
  case_count: number;
  completed_case_count: number;
  ready_for_rollout_review_count: number;
  total_control_samples: number;
  control_mae_mm: number | null;
  control_max_abs_mm: number | null;
  model_compared_case_count: number;
  mean_area_mae_m2: number | null;
  max_area_abs_m2: number | null;
  max_area_abs_pct: number | null;
  total_actual_minutes: number;
  total_baseline_coverage_count: number;
  total_time_entries: number;
  paired_actual_minutes: number | null;
  paired_baseline_minutes: number | null;
  paired_saved_minutes: number | null;
  paired_saved_pct: number | null;
  total_blocker_count: number;
  total_high_count: number;
}

export interface PilotListResponse {
  cases: PilotCaseEvaluation[];
  cohort: PilotCohortSummary;
}

export interface PilotEvaluateRequest {
  project_relative_path?: string | null;
  reference_relative_path?: string | null;
}

export interface PilotExportRequest {
  format: PilotExportFormat;
  case_ids?: string[] | null;
}

// ---------------------------------------------------------------------------
// Android / Non-LiDAR Capture Bundle Import & SE(2) Stitching (v1.2 – TASK 012C)
// ---------------------------------------------------------------------------

export type CapturePlatform = "android" | "desktop_manual" | "other";
export type CaptureRoomMode = "rectangle" | "triangulation" | "arcore_corners";
export type BleProfileName = "generic_ascii" | "leica_disto_float32_le" | "bosch_mt_float32_le";

export interface BleProfileInfo {
  id: BleProfileName;
  label_pl: string;
  notes_pl: string;
}

export interface BleProfilesResponse {
  profiles: BleProfileInfo[];
  parkside_note_pl: string;
}

export interface BleParseRequest {
  profile: BleProfileName;
  frame_hex?: string | null;
  text_ascii?: string | null;
}

export interface BleRangefinderReading {
  profile: BleProfileName;
  distance_m: number;
  unit_detected: "m" | "cm" | "mm";
  raw_hex: string;
  warnings_pl: string[];
}

export interface DeviceMetadata {
  platform: CapturePlatform;
  device_model?: string | null;
  app_version?: string | null;
  arcore_available?: boolean | null;
  has_lidar?: boolean;
  rangefinder_model?: string | null;
  rangefinder_has_bluetooth?: boolean;
}

export interface DiagonalMeasurementInput {
  from_vertex_index: number;
  to_vertex_index: number;
  length_m: number;
}

export interface Point2D {
  x: number;
  y: number;
}

export interface CapturedOpeningInput {
  opening_id: string;
  opening_type?: OpeningType;
  segment_index: number;
  distance_from_start_m: number;
  width_m: number;
  height_m?: number | null;
  sill_height_m?: number | null;
  note?: string | null;
}

export interface CapturedRoomInput {
  room_id: string;
  room_name: string;
  mode: CaptureRoomMode;
  width_m?: number | null;
  length_m?: number | null;
  side_lengths_m?: number[];
  diagonals?: DiagonalMeasurementInput[];
  triangle_orientations?: number[] | null;
  check_tolerance_m?: number;
  corners_m?: Point2D[];
  height_m?: number | null;
  source?: MeasurementSource;
  openings?: CapturedOpeningInput[];
  note?: string | null;
}

export interface RoomStitchLink {
  link_id: string;
  from_room_id: string;
  from_segment_index: number;
  to_room_id: string;
  to_segment_index: number;
  offset_along_m?: number;
  wall_thickness_m?: number | null;
  alignment?: "collinear_opposite";
  note?: string | null;
}

export interface CapturedPhotoRef {
  archive_path: string;
  sha256: string;
  element_kind?: PhotoElementKind;
  element_id?: string | null;
  caption?: string | null;
}

export interface CapturedRecordingRef {
  archive_path: string;
  sha256: string;
  note?: string | null;
}

export interface MobileCaptureBundle {
  schema_version?: "1.0";
  project_id: string;
  apartment_name?: string;
  device?: DeviceMetadata;
  rooms: CapturedRoomInput[];
  stitch_links?: RoomStitchLink[];
  control_measurements?: unknown[];
  photos?: CapturedPhotoRef[];
  recordings?: CapturedRecordingRef[];
  notes?: string | null;
}

export interface LoopClosureDiagnostic {
  link_id: string;
  from_room_id: string;
  to_room_id: string;
  position_error_mm: number;
  angle_error_deg: number;
}

export interface RoomStitchSummary {
  room_id: string;
  room_name: string;
  mode: string;
  source: MeasurementSource;
  status: VerificationStatus;
  vertex_count: number;
  translation_m: Point2D;
  rotation_deg: number;
  disconnected: boolean;
  convexity_unverified: boolean;
  max_diagonal_discrepancy_m: number | null;
}

export interface StitchDiagnostics {
  rooms: RoomStitchSummary[];
  loop_closures: LoopClosureDiagnostic[];
  disconnected_room_ids: string[];
  control_measurement_count: number;
  warnings_pl: string[];
}

export interface CapturePreviewRequest {
  format: "json" | "zip_base64";
  bundle?: MobileCaptureBundle | null;
  content_base64?: string | null;
}

export interface CaptureImportRequest extends CapturePreviewRequest {
  target_relative_path: string;
  allow_overwrite?: boolean;
}

export interface CapturePreviewResponse {
  scene: SceneDTO;
  diagnostics: StitchDiagnostics;
  validation: ValidationReport;
  photo_count: number;
  recording_count: number;
  exif_stripped_count: number;
}

export interface CaptureImportResponse {
  relative_path: string;
  session: SessionResponse;
  diagnostics: StitchDiagnostics;
  validation: ValidationReport;
  imported_photos: number;
  imported_recordings: number;
  exif_stripped_count: number;
}
