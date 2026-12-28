import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BottomDock } from "@/components/BottomDock";
import { CloneStateDialog } from "@/components/CloneStateDialog";
import { DiffPanel } from "@/components/DiffPanel";
import { DiffViewportSvg } from "@/components/DiffViewportSvg";
import { Dialog } from "@/components/ui/dialog";
import { makeSampleSession } from "@/test/fixtures";
import type {
  ApartmentDiff,
  DiffCompareResponse,
  DiffSceneDTO,
  ProjectChangeLog,
  ProjectSummary,
} from "@/types/api";

function makeSampleDiffResponse(viewMode: DiffSceneDTO["view_mode"] = "combined"): DiffCompareResponse {
  const zeroMetrics = {
    project_id: "DIFF-1",
    schema_version: "1.1",
    room_count: 1,
    wall_count: 1,
    opening_count: 1,
    total_geometric_floor_area_m2: 20,
    total_volume_m3: null,
    total_gross_wall_surface_m2: null,
    total_openings_area_m2: null,
    total_net_wall_surface_m2: null,
    rooms: [],
    walls: [],
  };
  const diff: ApartmentDiff = {
    schema_version: "1.0",
    baseline_project_id: "DIFF-1",
    target_project_id: "DIFF-1",
    baseline_name: "Mieszkanie bazowe",
    target_name: "Mieszkanie projektowane",
    baseline_state: "observed",
    target_state: "proposed",
    baseline_label: "baseline.json",
    target_label: "target.json",
    baseline_path: "baseline.json",
    target_path: "target.json",
    options: { mode: "id_and_geometry", tolerance_m: 0.01 },
    draft_notice: "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI",
    coordinate_frame_warning: "Wykryto przesunięcie układu współrzędnych o 3,20 m.",
    same_project_id: true,
    summary: {
      rooms_unchanged: 0,
      rooms_modified: 1,
      rooms_added: 0,
      rooms_removed: 0,
      walls_unchanged: 0,
      walls_modified: 0,
      walls_added: 1,
      walls_removed: 1,
      openings_unchanged: 0,
      openings_modified: 0,
      openings_added: 0,
      openings_removed: 0,
      openings_bricked_up: 1,
      openings_pierced: 0,
      geometry_matched_count: 1,
      total_floor_area_m2: { baseline: 20, target: 22.5, delta: 2.5, delta_pct: 12.5 },
      total_volume_m3: { baseline: null, target: 60, delta: null, delta_pct: null },
      total_gross_wall_surface_m2: { baseline: null, target: null, delta: null, delta_pct: null },
      total_openings_area_m2: { baseline: null, target: null, delta: null, delta_pct: null },
      total_net_wall_surface_m2: { baseline: null, target: null, delta: null, delta_pct: null },
      total_demolished_wall_area_m2: 0.45,
      total_added_wall_area_m2: 0.3,
      total_demolished_wall_length_m: 3.0,
      total_added_wall_length_m: 2.0,
      structural_warning_count: 1,
      critical_warning_count: 1,
    },
    rooms: [
      {
        diff_id: "room:r1:r1",
        change_kind: "modified",
        matched_by: "geometry",
        baseline_id: "r1_old",
        target_id: "r1_new",
        baseline_name: "Salon",
        target_name: "Salon powiększony",
        iou: 0.88,
        baseline_polygon_m: null,
        target_polygon_m: null,
        label_point_m: null,
        baseline_label_point_m: null,
        target_label_point_m: null,
        area_m2: { baseline: 20, target: 22.5, delta: 2.5, delta_pct: 12.5 },
        perimeter_m: { baseline: 18, target: 19, delta: 1, delta_pct: 5.56 },
        height_m: { baseline: null, target: 2.7, delta: null, delta_pct: null },
        volume_m3: { baseline: null, target: 60, delta: null, delta_pct: null },
        gross_wall_surface_m2: { baseline: null, target: null, delta: null, delta_pct: null },
        openings_area_m2: { baseline: null, target: null, delta: null, delta_pct: null },
        net_wall_surface_m2: { baseline: null, target: null, delta: null, delta_pct: null },
        baseline_height_source: null,
        target_height_source: null,
        baseline_height_status: null,
        target_height_status: null,
        changed_fields: ["name", "area_m2"],
      },
    ],
    walls: [
      {
        diff_id: "wall:w_load:",
        change_kind: "removed",
        matched_by: "none",
        baseline_id: "w_load",
        target_id: null,
        baseline_structural_type: "load_bearing",
        target_structural_type: null,
        baseline_status: "approved",
        target_status: null,
        baseline_source: "manual_measurement",
        target_source: null,
        baseline_axis_start_m: null,
        baseline_axis_end_m: null,
        target_axis_start_m: null,
        target_axis_end_m: null,
        length_m: { baseline: 3, target: null, delta: null, delta_pct: null },
        thickness_m: { baseline: 0.24, target: null, delta: null, delta_pct: null },
        measured_gap_m: { baseline: null, target: null, delta: null, delta_pct: null },
        footprint_area_m2: { baseline: 0.72, target: null, delta: null, delta_pct: null },
        geometry_diff: {
          retained_polygons_m: [],
          demolished_polygons_m: [],
          added_polygons_m: [],
          retained_area_m2: 0,
          demolished_area_m2: 0.45,
          added_area_m2: 0,
          demolished_length_m: 3,
          added_length_m: 0,
        },
        changed_fields: ["removed"],
        structural_warning_codes: ["LOAD_BEARING_REMOVED"],
      },
    ],
    openings: [
      {
        diff_id: "opening:d1:",
        change_kind: "bricked_up",
        matched_by: "none",
        baseline_id: "d1",
        target_id: null,
        baseline_opening_type: "door",
        target_opening_type: null,
        baseline_wall_id: "w_keep",
        target_wall_id: null,
        baseline_segment_id: "s1",
        target_segment_id: null,
        baseline_start_m: null,
        baseline_end_m: null,
        target_start_m: null,
        target_end_m: null,
        baseline_swing_direction: null,
        target_swing_direction: null,
        baseline_status: "measured",
        target_status: null,
        baseline_source: "manual_measurement",
        target_source: null,
        width_m: { baseline: 0.9, target: null, delta: null, delta_pct: null },
        height_m: { baseline: 2.0, target: null, delta: null, delta_pct: null },
        sill_height_m: { baseline: null, target: null, delta: null, delta_pct: null },
        area_m2: { baseline: 1.8, target: null, delta: null, delta_pct: null },
        changed_fields: ["bricked_up"],
        structural_warning_codes: [],
      },
    ],
    structural_warnings: [
      {
        code: "LOAD_BEARING_REMOVED",
        severity: "CRITICAL",
        element_kind: "wall",
        element_id: "w_load",
        structural_type: "load_bearing",
        message_pl: "Usunięto ścianę nośną w_load — wymagana ekspertyza konstruktora.",
      },
    ],
    baseline_metrics: zeroMetrics,
    target_metrics: zeroMetrics,
  };

  const scene: DiffSceneDTO = {
    baseline_project_id: "DIFF-1",
    target_project_id: "DIFF-1",
    baseline_state: "observed",
    target_state: "proposed",
    view_mode: viewMode,
    coordinate_system: "svg_y_down",
    units_model: "m",
    scale_px_per_meter: 100,
    bounds_m: { min_x: 0, min_y: 0, max_x: 5, max_y: 4 },
    viewbox: { x: 0, y: 0, width: 700, height: 600 },
    transform: {
      min_x_m: 0,
      max_y_m: 4,
      margin_x_px: 100,
      margin_y_px: 100,
      scale_px_per_meter: 100,
    },
    draft_notice: "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI",
    coordinate_frame_warning: "Wykryto przesunięcie układu współrzędnych o 3,20 m.",
    rooms: [
      {
        diff_id: "room:r1:r1",
        element_id: "r1_new",
        name: "Salon powiększony",
        change_kind: "modified",
        matched_by: "geometry",
        polygon_svg: {
          exterior: [
            { x: 100, y: 100 },
            { x: 600, y: 100 },
            { x: 600, y: 500 },
            { x: 100, y: 500 },
          ],
          holes: [
            [
              { x: 200, y: 200 },
              { x: 240, y: 200 },
              { x: 240, y: 240 },
              { x: 200, y: 240 },
            ],
          ],
        },
        label_point_svg: { x: 350, y: 300 },
        label_pl: "Salon powiększony",
      },
    ],
    walls: [
      {
        diff_id: "wall:w_load:",
        element_id: "w_load",
        change_kind: "removed",
        layer_kind: "demolished",
        matched_by: "none",
        structural_type: "load_bearing",
        polygon_svg: {
          exterior: [
            { x: 100, y: 100 },
            { x: 300, y: 100 },
            { x: 300, y: 120 },
            { x: 100, y: 120 },
          ],
          holes: [],
        },
        axis_start_svg: null,
        axis_end_svg: null,
        hatch_pattern: "diagonal_demo",
        has_warning: true,
      },
    ],
    openings: [
      {
        diff_id: "opening:d1:",
        element_id: "d1",
        change_kind: "bricked_up",
        matched_by: "none",
        opening_type: "door",
        start_svg: { x: 180, y: 100 },
        end_svg: { x: 260, y: 100 },
        label_svg: { x: 220, y: 90 },
        label_pl: "d1 (zamurowane)",
        has_warning: false,
      },
    ],
    legend_items: [
      {
        kind_key: "demolished",
        label_pl: "Wyburzenia",
        stroke_hex: "#b91c1c",
        fill_hex: "#fee2e2",
        stroke_dasharray: "8 4",
        hatch_pattern: "diagonal_demo",
      },
    ],
    structural_warnings: diff.structural_warnings,
  };

  return { diff, scene };
}

const SAMPLE_PROJECTS: ProjectSummary[] = [
  {
    relative_path: "baseline.json",
    filename: "baseline.json",
    project_id: "DIFF-1",
    name: "Mieszkanie bazowe",
    schema_version: "1.1",
    state: "observed",
    room_count: 1,
    has_underlay: false,
    is_valid_apartment: true,
    size_bytes: 1000,
    modified_at_utc: "2026-12-27T10:00:00Z",
    sha256: "a".repeat(64),
  },
  {
    relative_path: "target.json",
    filename: "target.json",
    project_id: "DIFF-1",
    name: "Mieszkanie projektowane",
    schema_version: "1.1",
    state: "proposed",
    room_count: 1,
    has_underlay: false,
    is_valid_apartment: true,
    size_bytes: 1100,
    modified_at_utc: "2026-12-27T11:00:00Z",
    sha256: "b".repeat(64),
  },
];

describe("v0.7 Differential Inventory UI (007D)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders DiffViewportSvg with hatch patterns, evenodd holes, DRAFT_NOTICE, warning and selection", () => {
    const { scene } = makeSampleDiffResponse("combined");
    const onSelect = vi.fn();
    const { container } = render(
      <DiffViewportSvg scene={scene!} selectedDiffId={null} onSelectDiffId={onSelect} />,
    );

    const svg = screen.getByTestId("diff-viewport-svg");
    expect(svg).toHaveAttribute("data-coordinate-system", "svg_y_down");
    expect(svg).toHaveAttribute("data-view-mode", "combined");
    expect(screen.getByText("DOKUMENTACJA ROBOCZA – DO WERYFIKACJI")).toBeInTheDocument();
    expect(screen.getByText(/przesunięcie układu współrzędnych/i)).toBeInTheDocument();
    expect(container.querySelector("#diff-hatch-diagonal-demo")).toBeInTheDocument();
    expect(container.querySelector("#diff-hatch-cross-new")).toBeInTheDocument();
    expect(container.querySelector("#diff-hatch-dashed-mod")).toBeInTheDocument();
    expect(container.querySelector('path[fill-rule="evenodd"]')).toBeInTheDocument();

    const demoWall = container.querySelector('[data-diff-id="wall:w_load:"]');
    expect(demoWall).not.toBeNull();
    fireEvent.click(demoWall!);
    expect(onSelect).toHaveBeenCalledWith("wall:w_load:");
  });

  it("submits CloneStateDialog with suggested path and guards invalid models", () => {
    const onSubmit = vi.fn();
    const { rerender } = render(
      <CloneStateDialog
        open={true}
        onOpenChange={() => {}}
        sourcePath="lokal.json"
        sourceState="observed"
        sourceName="Mieszkanie A"
        modelIsValid={false}
        busy={false}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.getByTestId("clone-submit-btn")).toBeDisabled();

    rerender(
      <CloneStateDialog
        open={true}
        onOpenChange={() => {}}
        sourcePath="lokal.json"
        sourceState="observed"
        sourceName="Mieszkanie A"
        modelIsValid={true}
        busy={false}
        onSubmit={onSubmit}
      />,
    );
    expect(screen.getByTestId("clone-path-input")).toHaveValue("lokal_proposed.json");
    fireEvent.change(screen.getByLabelText(/Notatka do rodowodu/i), {
      target: { value: "Wariant kuchni" },
    });
    fireEvent.click(screen.getByTestId("clone-submit-btn"));
    expect(onSubmit).toHaveBeenCalledWith({
      target_relative_path: "lokal_proposed.json",
      target_state: "proposed",
      new_name: "Mieszkanie A (Projektowany)",
      note: "Wariant kuchni",
      overwrite: false,
      open_session: true,
    });
  });

  it("runs DiffPanel compare, renders null-safe deltas/warnings/geometry badge, and surfaces 501 .[docs]", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/api/diff/compare") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          view_mode?: DiffSceneDTO["view_mode"];
          options?: { tolerance_m?: number; mode?: string };
        };
        expect(body.options?.tolerance_m).toBe(0.02);
        return new Response(JSON.stringify(makeSampleDiffResponse(body.view_mode ?? "combined")), {
          status: 200,
        });
      }
      if (url === "/api/diff/export") {
        return new Response(
          JSON.stringify({
            error: {
              code: "DOCS_DEPENDENCY_MISSING",
              message: "Brak pakietu openpyxl do eksportu XLSX.",
            },
          }),
          { status: 501 },
        );
      }
      return new Response("{}", { status: 404 });
    });

    render(
      <DiffPanel
        open={true}
        onOpenChange={() => {}}
        projects={SAMPLE_PROJECTS}
        session={makeSampleSession()}
        snapshots={[]}
      />,
    );

    fireEvent.change(screen.getByTestId("diff-baseline-select"), {
      target: { value: "file:baseline.json" },
    });
    fireEvent.change(screen.getByTestId("diff-target-select"), {
      target: { value: "file:target.json" },
    });
    fireEvent.change(screen.getByLabelText(/Tolerancja/i), { target: { value: "0,02" } });
    fireEvent.click(screen.getByTestId("diff-compare-btn"));

    await waitFor(() => {
      expect(screen.getByText(/Dopasowane po geometrii: 1/i)).toBeInTheDocument();
    });
    expect(screen.getAllByText("brak danych").length).toBeGreaterThanOrEqual(4);

    // Switch view mode triggers backend re-build
    fireEvent.click(screen.getByTestId("diff-view-demolition"));
    await waitFor(() => {
      expect(screen.getByTestId("diff-viewport-svg")).toHaveAttribute(
        "data-view-mode",
        "demolition",
      );
    });

    // Warnings tab
    fireEvent.click(screen.getByTestId("diff-tab-warnings"));
    expect(screen.getByText("LOAD_BEARING_REMOVED")).toBeInTheDocument();
    expect(screen.getByText("Krytyczne")).toBeInTheDocument();

    // Elements tab shows Geometria badge and bricked_up label
    fireEvent.click(screen.getByTestId("diff-tab-elements"));
    expect(screen.getByText("Geometria")).toBeInTheDocument();
    expect(screen.getByText("Zamurowany")).toBeInTheDocument();

    // Export tab shows inline 501 .[docs] guidance
    fireEvent.click(screen.getByTestId("diff-tab-export"));
    fireEvent.change(screen.getByTestId("diff-export-format"), { target: { value: "xlsx" } });
    fireEvent.click(screen.getByTestId("diff-export-btn"));
    await waitFor(() => {
      const alert = screen.getByTestId("diff-export-error");
      expect(alert).toHaveTextContent("DOCS_DEPENDENCY_MISSING");
      expect(alert).toHaveTextContent(".[docs]");
    });
    expect(fetchMock).toHaveBeenCalled();
  });

  it("renders BottomDock persistent history, lineage, snapshots and 1-click compare", async () => {
    const onCreateSnapshot = vi.fn().mockResolvedValue(true);
    const onCompareSnapshot = vi.fn();
    const onCompareParent = vi.fn();
    const changeLog: ProjectChangeLog = {
      schema_version: "1.0",
      project_id: "DEMO-1",
      linked_relative_path: "proposed.json",
      state: "proposed",
      lineage: {
        parent_relative_path: "observed.json",
        parent_state: "observed",
        parent_sha256: "a".repeat(64),
        parent_revision: 2,
        cloned_at_utc: "2026-12-27T10:00:00Z",
        note: "Kopia bazowa",
      },
      entries: [
        {
          entry_id: "chg_1",
          timestamp_utc: "2026-12-27T10:05:00Z",
          event_kind: "saved",
          revision: 3,
          sha256: "b".repeat(64),
          summary_pl: "Zapisano zmiany (r3, operacji: 1).",
          operation_types: ["update_room"],
          affected_element_ids: ["r1"],
          author_label: null,
        },
      ],
      snapshots: [
        {
          snapshot_id: "snap_1",
          label: "Przed wyburzeniem",
          note: "Bazowy stan",
          state: "proposed",
          revision: 2,
          sha256: "c".repeat(64),
          relative_path: "snapshots/proposed_12345678/snap_1.json",
          created_at_utc: "2026-12-27T10:02:00Z",
          size_bytes: 2048,
        },
      ],
      updated_at_utc: "2026-12-27T10:05:00Z",
    };

    render(
      <BottomDock
        activeTab="history"
        onTabChange={() => {}}
        sessionId="sess_1"
        selectedElementId={null}
        scene={makeSampleSession().scene}
        preview={null}
        history={[]}
        redoHistory={[]}
        changeLog={changeLog}
        changeLogPersisted={true}
        onCreateSnapshot={onCreateSnapshot}
        onCompareSnapshot={onCompareSnapshot}
        onCompareParent={onCompareParent}
        busy={false}
        aiBatch={null}
        dismissedProposalIds={[]}
        onAiBatchChange={() => {}}
        onDismissProposal={() => {}}
        onRestoreProposal={() => {}}
        onPreviewAiProposal={() => {}}
        onNotice={() => {}}
        onSelectEntity={() => {}}
        onJumpToElementId={() => {}}
        onCancelPreview={() => {}}
        onApplyPreview={() => {}}
      />,
    );

    expect(screen.getByText(/observed\.json/)).toBeInTheDocument();
    expect(screen.getByText(/Zapisano zmiany \(r3, operacji: 1\)/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Porównaj ze źródłem/i }));
    expect(onCompareParent).toHaveBeenCalledWith("observed.json");

    fireEvent.click(screen.getByTestId("compare-snapshot-snap_1"));
    expect(onCompareSnapshot).toHaveBeenCalledWith("snap_1");

    fireEvent.change(screen.getByTestId("snapshot-label-input"), {
      target: { value: "Po korekcie" },
    });
    fireEvent.click(screen.getByTestId("create-snapshot-btn"));
    await waitFor(() => {
      expect(onCreateSnapshot).toHaveBeenCalledWith("Po korekcie", null);
    });
  });

  it("audit 007D regressions: dirty CloneStateDialog guard, DiffPanel stale invalidation & seqRef close cancel, axis wall & drag suppression", async () => {
    // F1: hasUnsavedSession defaults openSession=false; enabling it shows warning & requires confirm checkbox.
    const onClone = vi.fn();
    render(
      <CloneStateDialog
        open={true}
        onOpenChange={() => {}}
        sourcePath="dirty.json"
        sourceState="observed"
        sourceName="Dirty"
        modelIsValid={true}
        hasUnsavedSession={true}
        busy={false}
        onSubmit={onClone}
      />,
    );
    fireEvent.click(screen.getByTestId("clone-submit-btn"));
    expect(onClone).toHaveBeenLastCalledWith(
      expect.objectContaining({ open_session: false, target_relative_path: "dirty_proposed.json" }),
    );
    const openSwitch = screen.getByLabelText(/Otwórz nowy stan w edytorze po utworzeniu/i);
    fireEvent.click(openSwitch);
    expect(screen.getByTestId("clone-dirty-warning")).toBeInTheDocument();
    expect(screen.getByTestId("clone-submit-btn")).toBeDisabled();
    fireEvent.click(screen.getByTestId("clone-confirm-discard"));
    expect(screen.getByTestId("clone-submit-btn")).not.toBeDisabled();
    fireEvent.click(screen.getByTestId("clone-submit-btn"));
    expect(onClone).toHaveBeenLastCalledWith(expect.objectContaining({ open_session: true }));

    // F8 + F9: axis fallback wall (polygon_svg: null), drag suppresses click, background click clears selection.
    const { scene } = makeSampleDiffResponse("combined");
    const axisScene: DiffSceneDTO = {
      ...scene!,
      walls: [
        ...scene!.walls,
        {
          diff_id: "wall:w_axis:",
          element_id: "w_axis",
          change_kind: "added",
          layer_kind: "added",
          matched_by: "none",
          structural_type: "unknown",
          polygon_svg: null,
          axis_start_svg: { x: 100, y: 200 },
          axis_end_svg: { x: 300, y: 200 },
          hatch_pattern: "cross_new",
          has_warning: false,
        },
      ],
    };
    const onSelect = vi.fn();
    const { container, unmount } = render(
      <DiffViewportSvg scene={axisScene} selectedDiffId="wall:w_axis:" onSelectDiffId={onSelect} />,
    );
    const svg = screen.getByTestId("diff-viewport-svg");
    const axisLine = container.querySelector('line[data-diff-id="wall:w_axis:"]');
    expect(axisLine).not.toBeNull();
    // Simulate drag > 3px then click -> click suppressed.
    fireEvent.mouseDown(svg, { button: 0, clientX: 10, clientY: 10 });
    fireEvent.mouseMove(svg, { clientX: 30, clientY: 30 });
    fireEvent.mouseUp(svg);
    fireEvent.click(axisLine!);
    expect(onSelect).not.toHaveBeenCalled();
    // Simple background click clears selection.
    fireEvent.mouseDown(svg, { button: 0, clientX: 10, clientY: 10 });
    fireEvent.mouseUp(svg);
    fireEvent.click(svg);
    expect(onSelect).toHaveBeenCalledWith(null);
    unmount();

    // F2 + F3 + F8: closing DiffPanel cancels late response; changing parameter clears result & disables export.
    let resolveLate: ((res: Response) => void) | null = null;
    let callIdx = 0;
    const exportBodies: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === "/api/diff/compare") {
        callIdx += 1;
        if (callIdx === 1) {
          return new Response(JSON.stringify(makeSampleDiffResponse("combined")), { status: 200 });
        }
        return new Promise<Response>((resolve) => {
          resolveLate = resolve;
        });
      }
      if (url === "/api/diff/export") {
        exportBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return new Response(new Blob([new Uint8Array([80, 75])]), {
          status: 200,
          headers: {
            "content-type": "application/zip",
            "content-disposition": 'attachment; filename="diff.zip"',
          },
        });
      }
      return new Response("{}", { status: 404 });
    });
    const prevCreate = URL.createObjectURL;
    const prevRevoke = URL.revokeObjectURL;
    Object.defineProperty(URL, "createObjectURL", {
      value: vi.fn(() => "blob:mock"),
      configurable: true,
      writable: true,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      value: vi.fn(),
      configurable: true,
      writable: true,
    });

    try {
      const { rerender } = render(
        <DiffPanel
          open={true}
          onOpenChange={() => {}}
          projects={SAMPLE_PROJECTS}
          session={makeSampleSession()}
          snapshots={[]}
        />,
      );
      fireEvent.change(screen.getByTestId("diff-baseline-select"), {
        target: { value: "file:baseline.json" },
      });
      fireEvent.change(screen.getByTestId("diff-target-select"), {
        target: { value: "file:target.json" },
      });
      fireEvent.click(screen.getByTestId("diff-compare-btn"));
      await waitFor(() => {
        expect(screen.getByText(/Otwory \(bez zm\. \/ zm\. \/ \+ \/ −\):/)).toBeInTheDocument();
      });

      // Removed wall shows baseline thickness (0,24 m) instead of "brak danych".
      fireEvent.click(screen.getByTestId("diff-tab-elements"));
      expect(screen.getByText(/Grubość dekl\.: 0,24 m/)).toBeInTheDocument();

      // ZIP export sends scale, paper, include_docs=false.
      fireEvent.click(screen.getByTestId("diff-tab-export"));
      fireEvent.change(screen.getByTestId("diff-export-format"), { target: { value: "zip" } });
      fireEvent.click(screen.getByLabelText(/Dołącz raporty DOCX i XLSX/i));
      fireEvent.change(screen.getByLabelText(/Skala wydruku PDF/i), { target: { value: "50" } });
      fireEvent.change(screen.getByLabelText(/Format arkusza/i), { target: { value: "A3" } });
      fireEvent.click(screen.getByTestId("diff-export-btn"));
      await waitFor(() => {
        expect(exportBodies.length).toBe(1);
      });
      expect(exportBodies[0]).toMatchObject({
        format: "zip",
        scale: 50,
        paper: "A3",
        include_docs: false,
      });

      // Changing mode clears stale result and disables export.
      fireEvent.change(screen.getByTestId("diff-mode-select"), { target: { value: "id_only" } });
      expect(screen.getByTestId("diff-export-btn")).toBeDisabled();
      expect(screen.queryByTestId("diff-viewport-svg")).not.toBeInTheDocument();

      // Trigger in-flight compare, then close panel before response arrives -> late response discarded.
      fireEvent.click(screen.getByTestId("diff-compare-btn"));
      rerender(
        <DiffPanel
          open={false}
          onOpenChange={() => {}}
          projects={SAMPLE_PROJECTS}
          session={makeSampleSession()}
          snapshots={[]}
        />,
      );
      expect(resolveLate).not.toBeNull();
      await act(async () => {
        resolveLate!(new Response(JSON.stringify(makeSampleDiffResponse("combined")), { status: 200 }));
        await Promise.resolve();
      });
      rerender(
        <DiffPanel
          open={true}
          onOpenChange={() => {}}
          projects={SAMPLE_PROJECTS}
          session={makeSampleSession()}
          snapshots={[]}
        />,
      );
      expect(screen.queryByTestId("diff-viewport-svg")).not.toBeInTheDocument();
    } finally {
      Object.defineProperty(URL, "createObjectURL", {
        value: prevCreate,
        configurable: true,
        writable: true,
      });
      Object.defineProperty(URL, "revokeObjectURL", {
        value: prevRevoke,
        configurable: true,
        writable: true,
      });
    }
  });

  it("Dialog traps Tab/Shift+Tab focus and restores focus to trigger on close", () => {
    const onOpenChange = vi.fn();
    const { rerender } = render(
      <div>
        <button type="button" data-testid="trigger-btn">
          Otwórz
        </button>
        <Dialog open={false} onOpenChange={onOpenChange} title="Test Focus Trap">
          <button type="button" data-testid="first-action">
            Pierwszy
          </button>
          <button type="button" data-testid="last-action">
            Ostatni
          </button>
        </Dialog>
      </div>,
    );

    const trigger = screen.getByTestId("trigger-btn");
    trigger.focus();
    expect(document.activeElement).toBe(trigger);

    rerender(
      <div>
        <button type="button" data-testid="trigger-btn">
          Otwórz
        </button>
        <Dialog open={true} onOpenChange={onOpenChange} title="Test Focus Trap">
          <button type="button" data-testid="first-action">
            Pierwszy
          </button>
          <button type="button" data-testid="last-action">
            Ostatni
          </button>
        </Dialog>
      </div>,
    );

    const closeBtn = screen.getByRole("button", { name: "Zamknij okno" });
    const lastBtn = screen.getByTestId("last-action");
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.keyDown(window, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(lastBtn);

    fireEvent.keyDown(window, { key: "Tab" });
    expect(document.activeElement).toBe(closeBtn);

    rerender(
      <div>
        <button type="button" data-testid="trigger-btn">
          Otwórz
        </button>
        <Dialog open={false} onOpenChange={onOpenChange} title="Test Focus Trap">
          <button type="button" data-testid="first-action">
            Pierwszy
          </button>
          <button type="button" data-testid="last-action">
            Ostatni
          </button>
        </Dialog>
      </div>,
    );
    expect(document.activeElement).toBe(trigger);
  });
});
