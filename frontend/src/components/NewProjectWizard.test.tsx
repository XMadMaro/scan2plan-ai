import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { NewProjectWizard } from "@/components/NewProjectWizard";
import { scan2planApi } from "@/lib/api";
import type { DraftApartmentPreviewResponse, ImportUnderlayResponse, UnderlayReference } from "@/types/api";

describe("NewProjectWizard", () => {
  it("supports Polish comma decimals in rectangle mode and leaves missing height null", async () => {
    const previewSpy = vi.spyOn(scan2planApi, "previewRectangleDraft").mockResolvedValue({
      apartment: {
        schema_version: "1.0",
        project_id: "PRJ-001",
        name: "Nowa inwentaryzacja",
        units: "m",
        state: "observed",
        vertices: [
          { id: "v1", x: 0, y: 0, source: "manual_measurement", status: "unverified" },
          { id: "v2", x: 4.25, y: 0, source: "manual_measurement", status: "unverified" },
          { id: "v3", x: 4.25, y: 3.1, source: "manual_measurement", status: "unverified" },
          { id: "v4", x: 0, y: 3.1, source: "manual_measurement", status: "unverified" },
        ],
        boundary_segments: [],
        rooms: [{ id: "room_001", name: "Salon", vertex_ids: ["v1", "v2", "v3", "v4"], height_m: null }],
      },
      metrics: {
        project_id: "PRJ-001",
        schema_version: "1.0",
        room_count: 1,
        wall_count: 0,
        opening_count: 0,
        total_geometric_floor_area_m2: 13.175,
        total_volume_m3: null,
        total_gross_wall_surface_m2: null,
        total_openings_area_m2: null,
        total_net_wall_surface_m2: null,
        rooms: [],
        walls: [],
      },
      validation: {
        project_id: "PRJ-001",
        schema_version: "1.0",
        is_valid: true,
        status: "VALID_WITH_WARNINGS",
        error_count: 0,
        warning_count: 1,
        info_count: 0,
        issues: [
          {
            code: "MISSING_HEIGHT",
            severity: "WARNING",
            message: "Brak wysokości pomieszczenia.",
            affected_element_id: "room_001",
          },
        ],
      },
      triangulation: null,
    } satisfies DraftApartmentPreviewResponse);
    vi.spyOn(scan2planApi, "listUnderlays").mockResolvedValue({ underlays: [] });

    render(
      <NewProjectWizard
        open={true}
        onOpenChange={vi.fn()}
        hasUnsavedSession={false}
        onProjectCreated={vi.fn()}
      />,
    );

    fireEvent.change(screen.getByLabelText("Szerokość prostokąta [m]"), { target: { value: "4,25" } });
    fireEvent.change(screen.getByLabelText("Długość prostokąta [m]"), { target: { value: "3,10" } });
    fireEvent.click(screen.getByRole("button", { name: "Przelicz podgląd" }));

    await waitFor(() => expect(previewSpy).toHaveBeenCalledTimes(1));
    expect(previewSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        width_m: 4.25,
        length_m: 3.1,
        height_m: null,
        status: "unverified",
        state: "observed",
      }),
    );

    await waitFor(() => expect(screen.getByTestId("wizard-draft-preview-svg")).toBeInTheDocument());
    expect(screen.getByText("13,18 m²")).toBeInTheDocument();
    expect(screen.getAllByText("brak danych").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).not.toBeDisabled();

    // Ensure "approved" is NOT offered as initial creation status
    expect(screen.queryByRole("option", { name: "Zatwierdzony (w aplikacji)" })).not.toBeInTheDocument();

    previewSpy.mockRestore();
  });

  it("runs rangefinder triangulation preview with 83° interior angle diagnostics", async () => {
    const triSpy = vi.spyOn(scan2planApi, "previewTriangulateDraft").mockResolvedValue({
      apartment: {
        schema_version: "1.0",
        project_id: "DEMO-TRI-006",
        name: "Kamienica 83°",
        units: "m",
        state: "observed",
        vertices: [
          { id: "v1", x: 0, y: 0 },
          { id: "v2", x: 4.5, y: 0 },
          { id: "v3", x: 4.87, y: 3.05 },
          { id: "v4", x: 0.39, y: 3.18 },
        ],
        boundary_segments: [],
        rooms: [{ id: "room_001", name: "Pokój", vertex_ids: ["v1", "v2", "v3", "v4"] }],
      },
      metrics: {
        project_id: "DEMO-TRI-006",
        schema_version: "1.0",
        room_count: 1,
        wall_count: 0,
        opening_count: 0,
        total_geometric_floor_area_m2: 14.0,
        total_volume_m3: 43.4,
        total_gross_wall_surface_m2: 47.2,
        total_openings_area_m2: null,
        total_net_wall_surface_m2: null,
        rooms: [],
        walls: [],
      },
      validation: {
        project_id: "DEMO-TRI-006",
        schema_version: "1.0",
        is_valid: true,
        status: "VALID",
        error_count: 0,
        warning_count: 0,
        info_count: 0,
        issues: [],
      },
      triangulation: {
        coordinates: [
          { x: 0, y: 0 },
          { x: 4.5, y: 0 },
          { x: 4.87, y: 3.05 },
          { x: 0.39, y: 3.18 },
        ],
        check_discrepancies_m: { "1-3": 0.001 },
        max_discrepancy_m: 0.001,
        within_tolerance: true,
        interior_angles_deg: [83.0, 97.0, 83.0, 97.0],
        triangle_orientations: [1, 1],
        alternative_valid_solutions: 1,
        convexity_unverified: false,
      },
    });
    vi.spyOn(scan2planApi, "listUnderlays").mockResolvedValue({ underlays: [] });

    render(
      <NewProjectWizard
        open={true}
        onOpenChange={vi.fn()}
        hasUnsavedSession={false}
        onProjectCreated={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Dalmierz (triangulacja)" }));
    fireEvent.click(screen.getByRole("button", { name: "Wczytaj przykład (kąt 83°)" }));
    fireEvent.click(screen.getByRole("button", { name: "Oblicz triangulację i podgląd" }));

    await waitFor(() => expect(triSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText(/83,0°/)).toBeInTheDocument());
    expect(screen.getByText(/Diagnostyka triangulacji/)).toBeInTheDocument();

    triSpy.mockRestore();
  });

  it("keeps snap strictly OFF by default and displays honest archival provenance notice on underlay mode", async () => {
    const sampleUnderlay: UnderlayReference = {
      id: "u1",
      source_path: "plan.png",
      source_format: "png",
      source_sha256: "abc123456789",
      coordinate_space: "image_px",
      width_units: 1000,
      height_units: 800,
      render_image_path: null,
      pdf_page: null,
      pdf_page_count: null,
      pdf_page_width_pt: null,
      pdf_page_height_pt: null,
      pdf_dpi: null,
      dxf_units_code: null,
      dxf_declared_units: null,
      dxf_layer_filter: null,
      dxf_layers: [],
      dxf_unsupported_entity_counts: {},
      calibration: null,
      notes: [],
    };
    vi.spyOn(scan2planApi, "listUnderlays").mockResolvedValue({
      underlays: [
        {
          relative_path: "plan.png",
          filename: "plan.png",
          extension: "png",
          size_bytes: 1234,
          modified_at_utc: "2026-12-20T00:00:00Z",
        },
      ],
    });
    const impSpy = vi.spyOn(scan2planApi, "importUnderlay").mockResolvedValue({
      underlay: sampleUnderlay,
      preview_image_path: "plan.png",
      dxf_segments: [],
      dxf_segment_count: 0,
      dxf_segments_truncated: false,
    } satisfies ImportUnderlayResponse);

    render(
      <NewProjectWizard
        open={true}
        onOpenChange={vi.fn()}
        hasUnsavedSession={false}
        onProjectCreated={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Podkład archiwalny" }));
    expect(screen.getByText(/Wiarygodność danych:/)).toBeInTheDocument();
    expect(screen.getByText(/Niezweryfikowany/)).toBeInTheDocument();
    expect(screen.getByText(/Archiwalny/)).toBeInTheDocument();

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Załaduj podkład" })).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Załaduj podkład" }));

    await waitFor(() => expect(impSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByTestId("underlay-trace-canvas")).toBeInTheDocument());

    const snapCorner = screen.getByLabelText("Do istniejących narożników") as HTMLInputElement;
    const snapGrid = screen.getByLabelText(/Do siatki/) as HTMLInputElement;
    expect(snapCorner.checked).toBe(false);
    expect(snapGrid.checked).toBe(false);

    impSpy.mockRestore();
  });
});
