import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CaptureImportDialog } from "@/components/CaptureImportDialog";
import { scan2planApi } from "@/lib/api";
import type { CaptureImportResponse, CapturePreviewResponse, SessionResponse } from "@/types/api";

function makePreview(overrides?: Partial<CapturePreviewResponse>): CapturePreviewResponse {
  return {
    scene: {
      project_id: "MOB-001",
      project_name: "Lokal Redmi",
      schema_version: "1.1",
      state: "observed",
      revision: 0,
      coordinate_system: "svg_y_down",
      units_model: "m",
      scale_px_per_meter: 100,
      bounds_m: { min_x: 0, min_y: 0, max_x: 7, max_y: 3 },
      viewbox: { x: -20, y: -20, width: 740, height: 340 },
      transform: { min_x_m: 0, max_y_m: 3, margin_x_px: 20, margin_y_px: 20, scale_px_per_meter: 100 },
      draft_notice: "DOKUMENTACJA ROBOCZA – DO WERYFIKACJI",
      rooms: [
        {
          id: "salon",
          data_room_id: "salon",
          name: "Salon",
          vertex_ids: ["v1", "v2", "v3", "v4"],
          polygon_m: [],
          polygon_svg: [
            { x: 0, y: 300 },
            { x: 400, y: 300 },
            { x: 400, y: 0 },
            { x: 0, y: 0 },
          ],
          label_point_m: null,
          label_point_svg: { x: 200, y: 150 },
          area_m2: 12,
          area_label_pl: "12,00 m²",
          perimeter_m: 14,
          height_m: null,
          height_source: null,
          height_status: "unknown",
          volume_m3: null,
          gross_wall_surface_m2: null,
          net_wall_surface_m2: null,
          warning_codes: [],
        },
      ],
      walls: [],
      segments: [
        {
          id: "salon_s1",
          data_segment_id: "salon_s1",
          start_vertex_id: "v1",
          end_vertex_id: "v2",
          start_m: { x: 0, y: 0 },
          end_m: { x: 4, y: 0 },
          start_svg: { x: 0, y: 300 },
          end_svg: { x: 400, y: 300 },
          length_m: 4,
          length_label_pl: "4,00 m",
          angle_deg: 0,
          structural_type: "unknown",
          thickness_m: null,
          source: "laser_measurement",
          status: "measured",
          room_ids: ["salon"],
          wall_id: null,
          warning_codes: [],
        },
      ],
      openings: [],
      vertices: [],
      dimensions: [],
      underlay: null,
      metrics: null,
      validation: {
        project_id: "MOB-001",
        schema_version: "1.1",
        is_valid: true,
        status: "VALID",
        error_count: 0,
        warning_count: 0,
        info_count: 0,
        issues: [],
      },
      warnings_by_element: {},
    },
    diagnostics: {
      rooms: [
        {
          room_id: "salon",
          room_name: "Salon",
          mode: "rectangle",
          source: "laser_measurement",
          status: "measured",
          vertex_count: 4,
          translation_m: { x: 0, y: 0 },
          rotation_deg: 0,
          disconnected: false,
          convexity_unverified: false,
          max_diagonal_discrepancy_m: null,
        },
      ],
      loop_closures: [],
      disconnected_room_ids: [],
      control_measurement_count: 0,
      warnings_pl: [
        "MISSING_WALL_THICKNESS_GAP_ZERO: połączenie 'l1' nie ma grubości ściany — pokoje złożone na styk (0,0 m), bez zgadywania grubości.",
      ],
    },
    validation: {
      project_id: "MOB-001",
      schema_version: "1.1",
      is_valid: true,
      status: "VALID",
      error_count: 0,
      warning_count: 0,
      info_count: 0,
      issues: [],
    },
    photo_count: 1,
    recording_count: 0,
    exif_stripped_count: 1,
    ...overrides,
  };
}

describe("CaptureImportDialog", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("supports manual Parkside multi-room stitching with Polish commas and imports session", async () => {
    const previewSpy = vi
      .spyOn(scan2planApi, "previewCapture")
      .mockResolvedValue(makePreview({ photo_count: 0, exif_stripped_count: 0 }));
    const fakeSession = { session_id: "s-cap-1", relative_path: "mob.json" } as unknown as SessionResponse;
    const importSpy = vi.spyOn(scan2planApi, "importCapture").mockResolvedValue({
      relative_path: "mob.json",
      session: fakeSession,
      diagnostics: makePreview().diagnostics,
      validation: makePreview().validation,
      imported_photos: 0,
      imported_recordings: 0,
      exif_stripped_count: 0,
    } satisfies CaptureImportResponse);
    const onImported = vi.fn();
    const onOpenChange = vi.fn();

    render(
      <CaptureImportDialog
        open
        onOpenChange={onOpenChange}
        hasUnsavedSession={false}
        onImported={onImported}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: /Ręczne łączenie pokoi/i }));
    expect(screen.getByText(/Parkside.*nie posiadają Bluetooth/i)).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Szerokość pokoju 1"), { target: { value: "4,55" } });
    fireEvent.click(screen.getByRole("button", { name: /Przelicz podgląd łączenia/i }));

    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("capture-preview-svg")).toBeTruthy();
    });
    const sentReq = previewSpy.mock.calls[0]?.[0];
    expect(sentReq?.format).toBe("json");
    expect(sentReq?.bundle?.rooms[0]?.width_m).toBeCloseTo(4.55, 6);
    expect(sentReq?.bundle?.device?.rangefinder_has_bluetooth).toBe(false);
    expect(screen.getByText(/MISSING_WALL_THICKNESS_GAP_ZERO/)).toBeTruthy();
    expect(screen.getByText(/Dalmierz laserowy/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Importuj i otwórz/i }));
    await waitFor(() => {
      expect(importSpy).toHaveBeenCalledTimes(1);
      expect(onImported).toHaveBeenCalledWith(fakeSession, "mob.json");
      expect(onOpenChange).toHaveBeenCalledWith(false);
    });
  });

  it("blocks import when validation fails and displays ARCore UNVERIFIED warning", async () => {
    vi.spyOn(scan2planApi, "previewCapture").mockResolvedValue(
      makePreview({
        diagnostics: {
          rooms: [
            {
              room_id: "ar1",
              room_name: "Pokój AR",
              mode: "arcore_corners",
              source: "arcore",
              status: "unverified",
              vertex_count: 4,
              translation_m: { x: 0, y: 0 },
              rotation_deg: 0,
              disconnected: false,
              convexity_unverified: false,
              max_diagonal_discrepancy_m: null,
            },
          ],
          loop_closures: [
            {
              link_id: "l_loop",
              from_room_id: "a",
              to_room_id: "b",
              position_error_mm: 50,
              angle_error_deg: 0.2,
            },
          ],
          disconnected_room_ids: [],
          control_measurement_count: 0,
          warnings_pl: ["Pokój 'ar1' pochodzi z ARCore — oznaczony jako UNVERIFIED."],
        },
        validation: {
          project_id: "AR-TEST",
          schema_version: "1.1",
          is_valid: false,
          status: "INVALID",
          error_count: 1,
          warning_count: 0,
          info_count: 0,
          issues: [
            {
              severity: "ERROR",
              code: "SELF_INTERSECTING_POLYGON",
              message: "Wielokąt pokoju przecina się.",
              affected_element_id: "ar1",
            },
          ],
        },
      }),
    );

    render(
      <CaptureImportDialog
        open
        onOpenChange={() => {}}
        hasUnsavedSession={false}
        onImported={() => {}}
      />,
    );

    const fileInput = screen.getByLabelText("Wybierz paczkę capture ZIP lub JSON");
    const jsonFile = new File(
      [
        JSON.stringify({
          project_id: "AR-TEST",
          rooms: [{ room_id: "ar1", room_name: "AR", mode: "rectangle", width_m: 3, length_m: 3 }],
        }),
      ],
      "ar.json",
      { type: "application/json" },
    );
    fireEvent.change(fileInput, { target: { files: [jsonFile] } });

    await waitFor(() => {
      expect(screen.getByText(/UNVERIFIED/)).toBeTruthy();
      expect(screen.getByText(/50,0 mm/)).toBeTruthy();
      expect(screen.getByText(/Wielokąt pokoju przecina się/)).toBeTruthy();
    });
    const importBtn = screen.getByRole("button", { name: /Importuj i otwórz/i }) as HTMLButtonElement;
    expect(importBtn.disabled).toBe(true);
  });

  it("ignores stale preview responses when user edits inputs during request", async () => {
    let resolveFirst!: (val: CapturePreviewResponse) => void;
    const firstPromise = new Promise<CapturePreviewResponse>((res) => {
      resolveFirst = res;
    });
    vi.spyOn(scan2planApi, "previewCapture").mockReturnValueOnce(firstPromise);

    render(
      <CaptureImportDialog
        open
        onOpenChange={() => {}}
        hasUnsavedSession={false}
        onImported={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("tab", { name: /Ręczne łączenie pokoi/i }));
    fireEvent.click(screen.getByRole("button", { name: /Przelicz podgląd łączenia/i }));

    // Edit width while request is in flight -> activePreview signature no longer matches!
    fireEvent.change(screen.getByLabelText("Szerokość pokoju 1"), { target: { value: "5,00" } });
    resolveFirst(makePreview());

    await waitFor(() => {
      expect(screen.queryByTestId("capture-preview-svg")).toBeNull();
    });
  });

  it("requires dirty confirmation when hasUnsavedSession is true and decodes BLE ASCII helper", async () => {
    vi.spyOn(scan2planApi, "previewCapture").mockResolvedValue(makePreview());
    const bleSpy = vi.spyOn(scan2planApi, "parseBleFrame").mockResolvedValue({
      profile: "generic_ascii",
      distance_m: 3.45,
      unit_detected: "m",
      raw_hex: "332c3435206d",
      warnings_pl: [],
    });

    render(
      <CaptureImportDialog
        open
        onOpenChange={() => {}}
        hasUnsavedSession
        onImported={() => {}}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: /Ręczne łączenie pokoi/i }));
    fireEvent.click(screen.getByRole("button", { name: /Przelicz podgląd łączenia/i }));
    await waitFor(() => expect(screen.getByTestId("capture-preview-svg")).toBeTruthy());

    expect(screen.getByText(/Usunięto EXIF\/GPS: 1/)).toBeTruthy();
    const importBtn = screen.getByRole("button", { name: /Importuj i otwórz/i }) as HTMLButtonElement;
    expect(importBtn.disabled).toBe(true);

    const discardChk = screen.getByRole("checkbox", { name: /Odrzuć je i otwórz zaimportowany projekt/i });
    fireEvent.click(discardChk);
    expect(importBtn.disabled).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: /Opcjonalny dekoder ramek BLE/i }));
    fireEvent.change(screen.getByLabelText("Tekst ASCII z dalmierza BLE"), { target: { value: "3,45 m" } });
    fireEvent.click(screen.getByRole("button", { name: "Zdekoduj ramkę" }));
    await waitFor(() => {
      expect(bleSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByText(/3,450 m/)).toBeTruthy();
    });
  });
});
