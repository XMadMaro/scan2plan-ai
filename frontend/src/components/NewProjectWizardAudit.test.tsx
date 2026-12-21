import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NewProjectWizard } from "@/components/NewProjectWizard";
import { scan2planApi } from "@/lib/api";
import type { DraftApartmentPreviewResponse } from "@/types/api";

function validPreview(
  overrides: Partial<DraftApartmentPreviewResponse> = {},
): DraftApartmentPreviewResponse {
  return {
    apartment: {
      schema_version: "1.0",
      project_id: "AUD-1",
      name: "Audit",
      units: "m",
      state: "observed",
      vertices: [
        { id: "v1", x: 0, y: 0 },
        { id: "v2", x: 4, y: 0 },
        { id: "v3", x: 4, y: 3 },
      ],
      boundary_segments: [],
      rooms: [{ id: "room_001", name: "Pokój", vertex_ids: ["v1", "v2", "v3"] }],
    },
    metrics: null,
    validation: {
      project_id: "AUD-1",
      schema_version: "1.0",
      is_valid: true,
      status: "VALID",
      error_count: 0,
      warning_count: 0,
      info_count: 0,
      issues: [],
    },
    triangulation: null,
    ...overrides,
  };
}

function renderWizard(hasUnsavedSession = false, onProjectCreated = vi.fn()) {
  vi.spyOn(scan2planApi, "listUnderlays").mockResolvedValue({ underlays: [] });
  render(
    <NewProjectWizard
      open={true}
      onOpenChange={vi.fn()}
      hasUnsavedSession={hasUnsavedSession}
      onProjectCreated={onProjectCreated}
    />,
  );
  return onProjectCreated;
}

describe("NewProjectWizard – TASK 004D audit regressions", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("H-3: invalidates a computed preview as soon as ANY input of the active mode changes", async () => {
    const spy = vi.spyOn(scan2planApi, "previewIrregularDraft").mockResolvedValue(validPreview());
    renderWizard();

    fireEvent.click(screen.getByRole("tab", { name: "Nieregularny" }));
    fireEvent.click(screen.getByRole("button", { name: "Przelicz podgląd" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).not.toBeDisabled(),
    );

    // Editing a corner coordinate must immediately disable creation (stale preview).
    fireEvent.change(screen.getByLabelText("v1 X"), { target: { value: "0,5" } });
    expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).toBeDisabled();

    // Adding a corner also invalidates, and recomputing re-enables.
    fireEvent.click(screen.getByRole("button", { name: "Przelicz podgląd" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: /Dodaj narożnik/ }));
    expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).toBeDisabled();
  });

  it("H-3: a late response from another mode never appears in the newly selected tab", async () => {
    let resolveRect: (v: DraftApartmentPreviewResponse) => void = () => {};
    vi.spyOn(scan2planApi, "previewRectangleDraft").mockImplementation(
      () =>
        new Promise<DraftApartmentPreviewResponse>((resolve) => {
          resolveRect = resolve;
        }),
    );
    renderWizard();

    fireEvent.click(screen.getByRole("button", { name: "Przelicz podgląd" }));
    // Tabs are disabled while a request is in flight.
    expect(screen.getByRole("tab", { name: "Nieregularny" })).toBeDisabled();
    resolveRect(validPreview());
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByRole("tab", { name: "Nieregularny" }));
    expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).toBeDisabled();
  });

  it("M-2: discarding a dirty session saves WITHOUT opening a session (App opens it after closing the old one)", async () => {
    vi.spyOn(scan2planApi, "previewRectangleDraft").mockResolvedValue(validPreview());
    const createSpy = vi.spyOn(scan2planApi, "createProject").mockResolvedValue({
      project: { relative_path: "nowy_projekt.json" } as never,
      session: null,
    });
    const onCreated = renderWizard(true);

    fireEvent.click(screen.getByRole("button", { name: "Przelicz podgląd" }));
    await waitFor(() =>
      expect(screen.getByRole("checkbox", { name: /Odrzuć je i otwórz/ })).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByRole("checkbox", { name: /Odrzuć je i otwórz/ }));
    fireEvent.click(screen.getByRole("button", { name: "Utwórz projekt i otwórz" }));

    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
    expect(createSpy.mock.calls[0]?.[3]).toBe(false);
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(null, "nowy_projekt.json"));
  });

  it("L-2: shows a prominent alert when the triangulation check diagonal exceeds tolerance", async () => {
    vi.spyOn(scan2planApi, "previewTriangulateDraft").mockResolvedValue(
      validPreview({
        triangulation: {
          coordinates: [],
          check_discrepancies_m: { "1-3": 0.25 },
          max_discrepancy_m: 0.25,
          within_tolerance: false,
          interior_angles_deg: [90, 90, 90, 90],
          triangle_orientations: [1, 1],
          alternative_valid_solutions: 1,
          convexity_unverified: false,
        },
      }),
    );
    renderWizard();
    fireEvent.click(screen.getByRole("tab", { name: "Dalmierz (triangulacja)" }));
    fireEvent.click(screen.getByRole("button", { name: "Oblicz triangulację i podgląd" }));
    await waitFor(() =>
      expect(screen.getByRole("alert", { name: "" })).toBeTruthy(),
    );
    expect(screen.getByText(/przekracza tolerancję/)).toBeInTheDocument();
  });

  it("L-3: icon-only delete buttons expose accessible names", async () => {
    renderWizard();
    fireEvent.click(screen.getByRole("tab", { name: "Dalmierz (triangulacja)" }));
    await waitFor(() => expect(scan2planApi.listUnderlays).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: "Usuń bok 1" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Usuń przekątną 1" })).toBeInTheDocument();
  });

  it("reaudit: deleting a middle room or first control measurement never duplicates IDs, and zoom buttons have aria-labels", async () => {
    const sampleUnderlay = {
      id: "u1",
      source_path: "plan.png",
      source_format: "png" as const,
      source_sha256: "abc123456789",
      coordinate_space: "image_px" as const,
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
    const calUnderlay = {
      ...sampleUnderlay,
      calibration: {
        coordinate_space: "image_px" as const,
        reference_point_a: { u: 100, v: 100 },
        reference_point_b: { u: 500, v: 100 },
        known_distance_m: 4,
        known_distance_source: "manual_measurement" as const,
        known_distance_status: "unverified" as const,
        meters_per_unit: 0.01,
        rotation_deg: 0,
        origin_underlay: { u: 100, v: 100 },
        origin_model_m: { x: 0, y: 0 },
        y_axis_inverted: true,
        tolerance_m: 0.02,
        declared_scale_denom: null,
        anisotropy_suspected: false,
        anisotropy_ratio: null,
        max_discrepancy_m: null,
        control_checks: [],
        status: "unverified" as const,
      },
    };
    vi.spyOn(scan2planApi, "listUnderlays").mockResolvedValue({
      underlays: [
        {
          relative_path: "plan.png",
          filename: "plan.png",
          extension: "png",
          size_bytes: 100,
          modified_at_utc: "2026-12-20T00:00:00Z",
        },
      ],
    });
    vi.spyOn(scan2planApi, "importUnderlay").mockResolvedValue({
      underlay: sampleUnderlay,
      preview_image_path: "plan.png",
      dxf_segments: [],
      dxf_segment_count: 0,
      dxf_segments_truncated: false,
    });
    const calSpy = vi.spyOn(scan2planApi, "calibrateUnderlay").mockResolvedValue({
      underlay: calUnderlay,
    });
    const vecSpy = vi.spyOn(scan2planApi, "previewVectorizeDraft").mockResolvedValue(validPreview());
    // Also exercise handlePointerMove drag & pointerCancel path cleanly (H-4)

    render(
      <NewProjectWizard
        open={true}
        onOpenChange={vi.fn()}
        hasUnsavedSession={false}
        onProjectCreated={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Podkład archiwalny" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Załaduj podkład" })).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Załaduj podkład" }));
    const canvas = await screen.findByTestId("underlay-trace-canvas");
    Object.defineProperty(canvas, "getBoundingClientRect", {
      value: () => ({ left: 0, top: 0, width: 1000, height: 800, right: 1000, bottom: 800 }),
    });

    // Zoom buttons expose aria-labels (L-3)
    expect(screen.getByRole("button", { name: "Powiększ podkład" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pomniejsz podkład" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Dopasuj podkład" })).toBeInTheDocument();

    // Pick calibration A/B and default honest status must be unverified (not hardcoded measured)
    fireEvent.click(canvas, { clientX: 100, clientY: 100 });
    fireEvent.click(canvas, { clientX: 500, clientY: 100 });
    fireEvent.change(screen.getByLabelText("Rzeczywista długość A-B [m]"), {
      target: { value: "4,0" },
    });

    // Add ctrl_1, ctrl_2, delete ctrl_1, add third -> must be ctrl_3 (not duplicate ctrl_2)
    fireEvent.click(screen.getByRole("button", { name: "Pomiar kontrolny" }));
    fireEvent.change(screen.getByPlaceholderText("Długość [m]"), { target: { value: "2,0" } });
    fireEvent.change(screen.getByPlaceholderText("Etykieta"), { target: { value: "C1" } });
    fireEvent.click(canvas, { clientX: 100, clientY: 200 });
    fireEvent.click(canvas, { clientX: 300, clientY: 200 });
    fireEvent.change(screen.getByPlaceholderText("Etykieta"), { target: { value: "C2" } });
    fireEvent.click(canvas, { clientX: 100, clientY: 300 });
    fireEvent.click(canvas, { clientX: 300, clientY: 300 });
    fireEvent.click(screen.getByRole("button", { name: "Usuń pomiar kontrolny C1" }));
    fireEvent.change(screen.getByPlaceholderText("Etykieta"), { target: { value: "C3" } });
    fireEvent.click(canvas, { clientX: 100, clientY: 400 });
    fireEvent.click(canvas, { clientX: 300, clientY: 400 });

    fireEvent.click(screen.getByRole("button", { name: "Kalibruj podkład" }));
    await waitFor(() => expect(calSpy).toHaveBeenCalledTimes(1));
    const calPayload = calSpy.mock.calls[0]?.[0];
    expect(calPayload?.known_distance_status).toBe("unverified");
    expect(calPayload?.control_measurements?.map((c) => c.id)).toEqual(["ctrl_2", "ctrl_3"]);

    // Rooms: add room_002, add room_003, delete room_002, add next -> must be room_004 (not room_003)
    fireEvent.click(screen.getByRole("button", { name: /Dodaj pokój/ }));
    fireEvent.click(screen.getByRole("button", { name: /Dodaj pokój/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Pokój 2 \(/ }));
    fireEvent.click(screen.getByRole("button", { name: "Usuń pokój Pokój 2" }));
    fireEvent.click(screen.getByRole("button", { name: /Dodaj pokój/ }));

    // Trace a closed triangle on Pokój 1 and Pokój 4 (with snapVertices ON) + test closing by snapping to v1
    fireEvent.click(screen.getByRole("button", { name: /^Pokój 1 \(/ }));
    fireEvent.click(screen.getByLabelText("Do istniejących narożników"));
    fireEvent.click(canvas, { clientX: 100, clientY: 100 }); // v1
    fireEvent.click(canvas, { clientX: 400, clientY: 100 }); // v2
    // Clicking v1 with only 2 points must NOT close or duplicate
    fireEvent.click(canvas, { clientX: 100, clientY: 100 });
    expect(screen.getByRole("button", { name: /^Pokój 1 \(/ }).textContent).toContain("2 pkt");
    fireEvent.click(canvas, { clientX: 400, clientY: 400 }); // v3
    // Clicking v1 with 3 points closes Pokój 1 cleanly
    fireEvent.click(canvas, { clientX: 100, clientY: 100 });
    expect(screen.getByRole("button", { name: /^Pokój 1 \(/ }).textContent).toContain("3 pkt");
    expect(screen.getByRole("button", { name: /^Pokój 1 \(/ }).textContent).toContain("✓");

    // Trace Pokój 4 (the newly added room) sharing v1 with Pokój 1
    fireEvent.click(screen.getByRole("button", { name: /^Pokój 4 \(/ }));
    fireEvent.click(canvas, { clientX: 100, clientY: 100 }); // shared v1
    fireEvent.click(canvas, { clientX: 100, clientY: 500 });
    fireEvent.click(canvas, { clientX: 400, clientY: 500 });
    fireEvent.click(screen.getByRole("button", { name: "Zamknij pokój" }));

    fireEvent.click(screen.getByRole("button", { name: "Waliduj i przelicz podgląd" }));
    await waitFor(() => expect(vecSpy).toHaveBeenCalledTimes(1));
    const roomIds = vecSpy.mock.calls[0]?.[0].rooms.map((r) => r.id);
    expect(roomIds).toEqual(["room_001", "room_004"]);

    // Verify pan drag + pointerCancel never crashes with null dragRef (H-4)
    fireEvent.click(screen.getByRole("button", { name: "Przesuń" }));
    fireEvent.pointerDown(canvas, { clientX: 200, clientY: 200, button: 0, pointerId: 1 });
    fireEvent.pointerMove(canvas, { clientX: 260, clientY: 240, pointerId: 1 });
    fireEvent.pointerCancel(canvas, { pointerId: 1 });
    fireEvent.pointerMove(canvas, { clientX: 300, clientY: 260, pointerId: 1 });
  });

  it("reaudit: L-1 disables file input and refresh button while busy", async () => {
    let resolvePreview: (v: DraftApartmentPreviewResponse) => void = () => {};
    vi.spyOn(scan2planApi, "listUnderlays").mockResolvedValue({
      underlays: [
        {
          relative_path: "plan.png",
          filename: "plan.png",
          extension: "png",
          size_bytes: 100,
          modified_at_utc: "2026-12-20T00:00:00Z",
        },
      ],
    });
    vi.spyOn(scan2planApi, "previewRectangleDraft").mockImplementation(
      () =>
        new Promise<DraftApartmentPreviewResponse>((resolve) => {
          resolvePreview = resolve;
        }),
    );

    render(
      <NewProjectWizard
        open={true}
        onOpenChange={vi.fn()}
        hasUnsavedSession={false}
        onProjectCreated={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Przelicz podgląd" }));
    // Switch isn't possible while busy; trigger import pending directly on underlay tab instead
    resolvePreview(validPreview());
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Utwórz projekt i otwórz" })).not.toBeDisabled(),
    );

    let resolveImp: () => void = () => {};
    vi.spyOn(scan2planApi, "importUnderlay").mockImplementation(
      () => new Promise(() => { resolveImp = () => {}; }),
    );
    fireEvent.click(screen.getByRole("tab", { name: "Podkład archiwalny" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Załaduj podkład" })).not.toBeDisabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Załaduj podkład" }));
    expect(screen.getByRole("button", { name: "Odśwież listę podkładów" })).toBeDisabled();
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput.disabled).toBe(true);
    resolveImp();
  });
});
