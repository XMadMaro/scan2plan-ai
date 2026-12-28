import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TakeoffDialog } from "@/components/TakeoffDialog";
import { ApiError, scan2planApi } from "@/lib/api";
import {
  DEFAULT_WASTE_RATES,
  DRAFT_TAKEOFF_NOTICE_PL,
  FLAT_CEILING_NOTE_PL,
  HEIGHT_NORM_NOTE_PL,
  STRUCTURAL_TAKEOFF_DISCLAIMER_PL,
  TYPICAL_WASTE_PRESET,
} from "@/lib/labels";
import type {
  ProjectSummary,
  SceneDTO,
  TakeoffProfile,
  TakeoffReport,
} from "@/types/api";

const SAMPLE_SCENE = {
  project_id: "TO-09D",
  project_name: "Mieszkanie Testowe",
  state: "proposed",
  rooms: [
    { id: "r1", name: "Salon" },
    { id: "r2", name: "Łazienka" },
  ],
} as unknown as SceneDTO;

const SAMPLE_PROJECTS: ProjectSummary[] = [
  {
    relative_path: "base.json",
    filename: "base.json",
    project_id: "TO-09D",
    name: "Mieszkanie Bazowe",
    schema_version: "1.1",
    state: "observed",
    room_count: 2,
    has_underlay: false,
    is_valid_apartment: true,
    size_bytes: 1024,
    modified_at_utc: "2026-12-28T04:00:00+00:00",
    sha256: "a".repeat(64),
  },
];

const DEFAULT_PROFILE: TakeoffProfile = {
  schema_version: "1.0",
  profile_name: "Domyślny (geometria netto, zapas 0%)",
  waste_rates: DEFAULT_WASTE_RATES,
  opening_deduction_mode: "exact_net",
  deduction_threshold_m2: 1.0,
  paint_above_tiles: true,
  include_ceiling_paint: true,
  include_default_plaster: true,
  include_default_baseboard: true,
  room_finishes: [],
  notes: null,
};

function makeReport(overrides?: Partial<TakeoffReport>): TakeoffReport {
  return {
    schema_version: "1.0",
    project_id: "TO-09D",
    project_name: "Mieszkanie Testowe",
    state: "proposed",
    profile: DEFAULT_PROFILE,
    draft_notice: DRAFT_TAKEOFF_NOTICE_PL,
    flat_ceiling_note_pl: FLAT_CEILING_NOTE_PL,
    height_norm_note_pl: HEIGHT_NORM_NOTE_PL,
    structural_disclaimer_pl: STRUCTURAL_TAKEOFF_DISCLAIMER_PL,
    has_diff: false,
    baseline_project_id: null,
    room_count: 2,
    total_floor_area_m2: 24.0,
    total_ceiling_area_flat_m2: 24.0,
    total_volume_m3: null,
    total_gross_wall_surface_m2: null,
    total_openings_area_m2: null,
    total_net_wall_surface_m2: null,
    total_plaster_wall_area_m2: null,
    total_paint_wall_area_m2: null,
    total_wall_tiles_area_m2: null,
    total_floor_tiles_area_m2: 0.0,
    total_flooring_area_m2: 0.0,
    total_ceiling_paint_area_m2: 24.0,
    total_baseboard_length_m: null,
    total_pn_70_b_02365_area_m2: null,
    total_pn_iso_9836_area_m2: null,
    total_demolished_wall_length_m: null,
    total_demolished_wall_area_footprint_m2: null,
    total_demolished_wall_volume_m3: null,
    total_added_wall_length_m: null,
    total_added_wall_area_footprint_m2: null,
    total_added_wall_volume_m3: null,
    rooms: [
      {
        room_id: "r1",
        room_name: "Salon",
        finish: {
          room_id: "r1",
          floor_finish: "panels",
          wall_finish: "paint",
          ceiling_finish: "paint",
          include_plaster: true,
          include_baseboard: true,
          tile_height_m: null,
          notes: null,
        },
        floor_area_m2: 18.0,
        ceiling_area_flat_m2: 18.0,
        perimeter_m: 18.0,
        height_m: 2.7,
        volume_m3: 48.6,
        gross_wall_surface_m2: 48.6,
        openings_area_m2: 1.8,
        net_wall_surface_m2: 46.8,
        opening_count: 1,
        plaster_deduction_area_m2: 1.8,
        plaster_wall_area_m2: 46.8,
        paint_wall_area_m2: 46.8,
        tile_wall_area_m2: 0.0,
        baseboard_length_m: 17.1,
        floor_tiles_area_m2: 0.0,
        flooring_area_m2: 18.0,
        ceiling_paint_area_m2: 18.0,
        norm_indicators: {
          pn_70_b_02365_factor: 1.0,
          pn_70_b_02365_area_m2: 18.0,
          pn_iso_9836_factor: 1.0,
          pn_iso_9836_area_m2: 18.0,
          note_pl: HEIGHT_NORM_NOTE_PL,
        },
        warnings: [],
      },
      {
        room_id: "r2",
        room_name: "Łazienka",
        finish: {
          room_id: "r2",
          floor_finish: "tiles",
          wall_finish: "tiles",
          ceiling_finish: "paint",
          include_plaster: true,
          include_baseboard: false,
          tile_height_m: 2.0,
          notes: null,
        },
        floor_area_m2: 6.0,
        ceiling_area_flat_m2: 6.0,
        perimeter_m: 10.0,
        height_m: null,
        volume_m3: null,
        gross_wall_surface_m2: null,
        openings_area_m2: null,
        net_wall_surface_m2: null,
        opening_count: 0,
        plaster_deduction_area_m2: null,
        plaster_wall_area_m2: null,
        paint_wall_area_m2: null,
        tile_wall_area_m2: null,
        baseboard_length_m: null,
        floor_tiles_area_m2: 6.0,
        flooring_area_m2: 0.0,
        ceiling_paint_area_m2: 6.0,
        norm_indicators: {
          pn_70_b_02365_factor: null,
          pn_70_b_02365_area_m2: null,
          pn_iso_9836_factor: null,
          pn_iso_9836_area_m2: null,
          note_pl: HEIGHT_NORM_NOTE_PL,
        },
        warnings: [
          {
            code: "MISSING_ROOM_HEIGHT",
            severity: "WARNING",
            message_pl: "Brak wysokości pomieszczenia 'Łazienka'.",
            affected_element_id: "r2",
          },
        ],
      },
    ],
    materials: [
      {
        line_id: "floor_tiles",
        category: "floor_tiles",
        label_pl: "Płytki podłogowe",
        unit: "m2",
        quantity: { net: 6.0, waste_pct: 0.0, gross: 6.0 },
        is_complete: true,
        missing_room_ids: [],
        note_pl: null,
      },
      {
        line_id: "wall_paint",
        category: "wall_paint",
        label_pl: "Malowanie ścian",
        unit: "m2",
        quantity: { net: null, waste_pct: 0.0, gross: null },
        is_complete: false,
        missing_room_ids: ["r2"],
        note_pl: "Niekompletne dane wysokości.",
      },
    ],
    demolition_and_new: [],
    warnings: [
      {
        code: "MISSING_ROOM_HEIGHT",
        severity: "WARNING",
        message_pl: "Brak wysokości pomieszczenia 'Łazienka'.",
        affected_element_id: "r2",
      },
    ],
    structural_warnings: [],
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("TakeoffDialog", () => {
  it("loads default 0% waste, applies typical preset, saves profile, and renders brak danych & disclaimers", async () => {
    vi.spyOn(scan2planApi, "getTakeoffProfile").mockResolvedValue({
      profile: DEFAULT_PROFILE,
      persisted: false,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: null,
    });
    const calcSpy = vi.spyOn(scan2planApi, "calculateTakeoff").mockResolvedValue(makeReport());
    const saveSpy = vi.spyOn(scan2planApi, "updateTakeoffProfile").mockImplementation(async (_sid, req) => ({
      profile: req.profile,
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T05:00:00+00:00",
    }));

    render(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="target.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("waste-input-tiles_pct")).toHaveValue("0");
    });
    expect(screen.getByText(DRAFT_TAKEOFF_NOTICE_PL)).toBeInTheDocument();

    // One-click preset waste fills +10/+7/+10/+5/+5/+5.
    fireEvent.click(screen.getByTestId("takeoff-preset-waste-btn"));
    expect(screen.getByTestId("waste-input-tiles_pct")).toHaveValue("10");
    expect(screen.getByTestId("waste-input-flooring_pct")).toHaveValue("7");
    expect(screen.getByTestId("waste-input-paint_pct")).toHaveValue("5");

    // Reject invalid decimal input locally.
    fireEvent.change(screen.getByTestId("waste-input-tiles_pct"), { target: { value: "150" } });
    fireEvent.click(screen.getByTestId("takeoff-save-profile-btn"));
    expect(await screen.findByRole("alert")).toHaveTextContent("0–100");
    expect(saveSpy).not.toHaveBeenCalled();

    // Restore preset and enable KNR threshold with Polish comma decimal.
    fireEvent.click(screen.getByTestId("takeoff-preset-waste-btn"));
    fireEvent.change(screen.getByTestId("takeoff-deduction-mode-select"), {
      target: { value: "knr_threshold" },
    });
    fireEvent.change(screen.getByTestId("takeoff-deduction-threshold-input"), {
      target: { value: "1,5" },
    });
    fireEvent.click(screen.getByTestId("takeoff-save-profile-btn"));
    await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
    const savedPayload = saveSpy.mock.calls[0]?.[1].profile;
    expect(savedPayload?.waste_rates).toEqual(TYPICAL_WASTE_PRESET);
    expect(savedPayload?.opening_deduction_mode).toBe("knr_threshold");
    expect(savedPayload?.deduction_threshold_m2).toBe(1.5);

    // Calculate switches to results tab showing `brak danych` & flat ceiling/norm notes.
    fireEvent.click(screen.getByTestId("takeoff-calc-btn"));
    await waitFor(() => expect(calcSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(FLAT_CEILING_NOTE_PL)).toBeInTheDocument();
    expect(screen.getByText(HEIGHT_NORM_NOTE_PL)).toBeInTheDocument();
    expect(screen.getAllByText("brak danych").length).toBeGreaterThan(0);
    expect(screen.getByText("Niekompletne")).toBeInTheDocument();
  });

  it("calculates demolition with baseline and handles HTTP 501 DOCS_DEPENDENCY_MISSING gracefully", async () => {
    vi.spyOn(scan2planApi, "getTakeoffProfile").mockResolvedValue({
      profile: DEFAULT_PROFILE,
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T04:00:00+00:00",
    });
    const diffReport = makeReport({
      has_diff: true,
      baseline_project_id: "TO-09D",
      total_demolished_wall_length_m: 3.0,
      total_demolished_wall_area_footprint_m2: 0.75,
      total_demolished_wall_volume_m3: null,
      demolition_and_new: [
        {
          diff_id: "wall:removed:w2",
          element_kind: "wall",
          change_kind: "removed",
          baseline_id: "w2",
          target_id: null,
          structural_type: "load_bearing",
          length_m: 3.0,
          thickness_m: 0.25,
          height_m: null,
          area_footprint_m2: 0.75,
          area_elevation_m2: null,
          volume_m3: null,
          warning_codes: ["WALL_HEIGHT_UNKNOWN_FOR_DIFF"],
          warning_severity: "CRITICAL",
        },
      ],
      structural_warnings: [
        {
          code: "LOAD_BEARING_REMOVED",
          severity: "CRITICAL",
          element_kind: "wall",
          element_id: "w2",
          structural_type: "load_bearing",
          message_pl: "Usunięto ścianę nośną.",
        },
      ],
    });
    const calcSpy = vi
      .spyOn(scan2planApi, "calculateTakeoff")
      .mockResolvedValueOnce(makeReport())
      .mockResolvedValueOnce(diffReport);

    const exportSpy = vi
      .spyOn(scan2planApi, "exportTakeoff")
      .mockRejectedValueOnce(new ApiError(501, "DOCS_DEPENDENCY_MISSING", "Brak openpyxl."))
      .mockResolvedValueOnce({
        blob: new Blob(["ok"], { type: "text/csv" }),
        filename: "przedmiar.csv",
        contentType: "text/csv",
      });
    const createUrlMock = vi.fn(() => "blob:mock");
    const revokeUrlMock = vi.fn();
    const prevCreate = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
    const prevRevoke = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createUrlMock });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeUrlMock });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    try {
      render(
        <TakeoffDialog
          open
          onOpenChange={() => {}}
          sessionId="sess_1"
          sessionRelativePath="target.json"
          scene={SAMPLE_SCENE}
          projects={SAMPLE_PROJECTS}
          snapshots={[]}
        />,
      );

      await waitFor(() => expect(calcSpy).toHaveBeenCalledTimes(1));

      // Select baseline file & recalculate.
      fireEvent.change(screen.getByLabelText("Stan bazowy (rozbiórki):"), {
        target: { value: "file:base.json" },
      });
      fireEvent.click(screen.getByTestId("takeoff-calc-btn"));
      await waitFor(() => expect(calcSpy).toHaveBeenCalledTimes(2));
      expect(calcSpy.mock.calls[1]?.[1].baseline).toEqual({
        kind: "file",
        relative_path: "base.json",
      });

      // Switch to Demolition tab and confirm Polish structural warning text is shown there too.
      fireEvent.click(screen.getByRole("tab", { name: /Rozbiórki i nowe/i }));
      expect(await screen.findByText(STRUCTURAL_TAKEOFF_DISCLAIMER_PL)).toBeInTheDocument();
      expect(screen.getByText("Nośna (wymaga oceny)")).toBeInTheDocument();
      expect(screen.getByText("WALL_HEIGHT_UNKNOWN_FOR_DIFF")).toBeInTheDocument();
      expect(screen.getByText("Usunięto ścianę nośną.")).toBeInTheDocument();

      // XLSX export returning 501 shows inline .[docs] install hint; CSV still works and clears hint.
      fireEvent.click(screen.getByTestId("takeoff-export-xlsx-btn"));
      expect(await screen.findByText(/pip install -e "\.\[docs\]"/)).toBeInTheDocument();
      expect(exportSpy.mock.calls[0]?.[1].format).toBe("xlsx");

      fireEvent.click(screen.getByTestId("takeoff-export-csv-btn"));
      await waitFor(() => expect(exportSpy).toHaveBeenCalledTimes(2));
      expect(exportSpy.mock.calls[1]?.[1].format).toBe("csv");
      expect(screen.queryByText(/pip install -e "\.\[docs\]"/)).not.toBeInTheDocument();
      expect(createUrlMock).toHaveBeenCalled();
      await waitFor(() => expect(revokeUrlMock).toHaveBeenCalledWith("blob:mock"), { timeout: 2000 });
    } finally {
      if (prevCreate) Object.defineProperty(URL, "createObjectURL", prevCreate);
      else delete (URL as Partial<typeof URL>).createObjectURL;
      if (prevRevoke) Object.defineProperty(URL, "revokeObjectURL", prevRevoke);
      else delete (URL as Partial<typeof URL>).revokeObjectURL;
    }
  });

  it("clears/ignores disabled tile_height_m and deductionThreshold, handles EXPORT_BLOCKED details, and isolates session switches", async () => {
    vi.spyOn(scan2planApi, "getTakeoffProfile").mockResolvedValue({
      profile: {
        ...DEFAULT_PROFILE,
        room_finishes: [
          {
            room_id: "r2",
            floor_finish: "tiles",
            wall_finish: "tiles",
            ceiling_finish: "paint",
            include_plaster: true,
            include_baseboard: false,
            tile_height_m: 2.0,
            notes: null,
          },
          {
            room_id: "ghost_room",
            floor_finish: "parquet",
            wall_finish: "paint",
            ceiling_finish: "paint",
            include_plaster: true,
            include_baseboard: true,
            tile_height_m: null,
            notes: null,
          },
        ],
      },
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T05:00:00+00:00",
    });

    const saveSpy = vi.spyOn(scan2planApi, "updateTakeoffProfile").mockImplementation(async (_sid, req) => ({
      profile: req.profile,
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T05:01:00+00:00",
    }));

    const calcSpy = vi
      .spyOn(scan2planApi, "calculateTakeoff")
      .mockResolvedValueOnce(makeReport())
      .mockRejectedValueOnce(
        new ApiError(422, "EXPORT_BLOCKED", "Eksport zablokowany.", {
          issues: [{ severity: "ERROR", message: "Element 'w1' ma status REJECTED." }],
        }),
      );

    const { rerender } = render(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="target.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    await waitFor(() => expect(calcSpy).toHaveBeenCalledTimes(1));

    // Invalid KNR threshold while mode is exact_net must NOT block saving and resets display text.
    fireEvent.change(screen.getByTestId("takeoff-deduction-mode-select"), {
      target: { value: "knr_threshold" },
    });
    fireEvent.change(screen.getByTestId("takeoff-deduction-threshold-input"), {
      target: { value: "abc" },
    });
    fireEvent.change(screen.getByTestId("takeoff-deduction-mode-select"), {
      target: { value: "exact_net" },
    });
    expect(screen.getByTestId("takeoff-deduction-threshold-input")).toHaveValue("1");
    expect(screen.getByLabelText("Podłoga dla Salon")).toBeInTheDocument();
    expect(screen.getByLabelText("Sufit dla Łazienka")).toBeInTheDocument();

    // Invalid tile_height_m cleared when wall_finish leaves "tiles".
    fireEvent.change(screen.getByLabelText("Wysokość płytek dla Łazienka"), {
      target: { value: "99" },
    });
    fireEvent.change(screen.getByLabelText("Ściany dla Łazienka"), {
      target: { value: "paint" },
    });
    expect(screen.getByLabelText("Wysokość płytek dla Łazienka")).toHaveValue("");

    // Save succeeds, forces tile_height_m: null, uses last valid threshold 1.0, and preserves ghost_room.
    fireEvent.click(screen.getByTestId("takeoff-save-profile-btn"));
    await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
    const saved = saveSpy.mock.calls[0]?.[1].profile;
    expect(saved?.deduction_threshold_m2).toBe(1.0);
    expect(saved?.room_finishes.find((r) => r.room_id === "r2")?.tile_height_m).toBeNull();
    expect(saved?.room_finishes.some((r) => r.room_id === "ghost_room")).toBe(true);

    // 422 EXPORT_BLOCKED renders blocking issue details inline.
    fireEvent.click(screen.getByTestId("takeoff-calc-btn"));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("EXPORT_BLOCKED");
    expect(alert).toHaveTextContent("Element 'w1' ma status REJECTED.");

    // Reset waste button clears all rates back to 0.
    fireEvent.click(screen.getByTestId("takeoff-preset-waste-btn"));
    fireEvent.click(screen.getByTestId("takeoff-reset-waste-btn"));
    expect(screen.getByTestId("waste-input-tiles_pct")).toHaveValue("0");

    // Re-rendering with a new scene.rooms array reference MUST NOT reset active tab or notice.
    fireEvent.click(screen.getByRole("tab", { name: /Rozbiórki i nowe/i }));
    rerender(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="target.json"
        scene={{ ...SAMPLE_SCENE, rooms: [...SAMPLE_SCENE.rooms] }}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );
    expect(screen.getByRole("tab", { name: /Rozbiórki i nowe/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(calcSpy).toHaveBeenCalledTimes(2);
  });

  it("blocks save/calc/export on getTakeoffProfile failure to prevent silent sidecar overwrite, and recovers on retry without leaking sess_1 refs", async () => {
    const sess1Profile: TakeoffProfile = {
      ...DEFAULT_PROFILE,
      deduction_threshold_m2: 2.5,
      room_finishes: [
        {
          room_id: "ghost_s1",
          floor_finish: "parquet",
          wall_finish: "paint",
          ceiling_finish: "paint",
          include_plaster: true,
          include_baseboard: true,
          tile_height_m: null,
          notes: null,
        },
      ],
    };

    let rejectSess2!: (err: unknown) => void;
    const sess2FailPromise = new Promise<never>((_resolve, reject) => {
      rejectSess2 = reject;
    });
    let sess2Calls = 0;

    vi.spyOn(scan2planApi, "getTakeoffProfile").mockImplementation((sid) => {
      if (sid === "sess_1") {
        return Promise.resolve({
          profile: sess1Profile,
          persisted: true,
          preset_typical_waste: TYPICAL_WASTE_PRESET,
          updated_at_utc: "2026-12-28T05:00:00+00:00",
        });
      }
      sess2Calls += 1;
      if (sess2Calls === 1) return sess2FailPromise;
      return Promise.resolve({
        profile: DEFAULT_PROFILE,
        persisted: false,
        preset_typical_waste: TYPICAL_WASTE_PRESET,
        updated_at_utc: null,
      });
    });
    vi.spyOn(scan2planApi, "calculateTakeoff").mockResolvedValue(makeReport());
    const saveSpy = vi.spyOn(scan2planApi, "updateTakeoffProfile").mockImplementation(async (_sid, req) => ({
      profile: req.profile,
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T05:05:00+00:00",
    }));

    const { rerender } = render(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="first.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/Zapisany profil sidecar/)).toBeInTheDocument();
    });

    rerender(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_2"
        sessionRelativePath="second.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    rejectSess2(new ApiError(500, "PROFILE_READ_FAILED", "Błąd odczytu profilu sess_2."));

    expect(await screen.findByRole("alert")).toHaveTextContent("PROFILE_READ_FAILED");
    expect(screen.queryByText(/Zapisany profil sidecar/)).not.toBeInTheDocument();
    expect(screen.getByTestId("takeoff-save-profile-btn")).toBeDisabled();
    expect(screen.getByTestId("takeoff-calc-btn")).toBeDisabled();
    expect(screen.getByTestId("takeoff-export-xlsx-btn")).toBeDisabled();
    expect(screen.getByTestId("takeoff-export-csv-btn")).toBeDisabled();
    expect(screen.getByTestId("takeoff-export-json-btn")).toBeDisabled();
    expect(saveSpy).not.toHaveBeenCalled();

    // Retry succeeds cleanly with fresh defaults — zero sess_1 ghost_s1 / 2.5 leak.
    fireEvent.click(screen.getByTestId("takeoff-retry-load-btn"));
    await waitFor(() => expect(screen.getByTestId("takeoff-save-profile-btn")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("takeoff-save-profile-btn"));
    await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
    const saved = saveSpy.mock.calls[0]?.[1].profile;
    expect(saveSpy.mock.calls[0]?.[0]).toBe("sess_2");
    expect(saved?.deduction_threshold_m2).toBe(1.0);
    expect(saved?.room_finishes.some((r) => r.room_id === "ghost_s1")).toBe(false);
  });

  it("keeps save enabled when getTakeoffProfile succeeds but initial calculateTakeoff fails with 422, and ignores stale save response on sessionId switch", async () => {
    let resolveSave1!: (res: {
      profile: TakeoffProfile;
      persisted: boolean;
      preset_typical_waste: typeof TYPICAL_WASTE_PRESET;
      updated_at_utc: string;
    }) => void;
    const save1Promise = new Promise<{
      profile: TakeoffProfile;
      persisted: boolean;
      preset_typical_waste: typeof TYPICAL_WASTE_PRESET;
      updated_at_utc: string;
    }>((resolve) => {
      resolveSave1 = resolve;
    });

    vi.spyOn(scan2planApi, "getTakeoffProfile").mockImplementation((sid) =>
      Promise.resolve({
        profile: { ...DEFAULT_PROFILE, profile_name: sid === "sess_1" ? "Profil 1" : "Profil 2" },
        persisted: false,
        preset_typical_waste: TYPICAL_WASTE_PRESET,
        updated_at_utc: null,
      }),
    );
    vi.spyOn(scan2planApi, "calculateTakeoff").mockRejectedValueOnce(
      new ApiError(422, "EXPORT_BLOCKED", "Model niekompletny."),
    ).mockResolvedValue(makeReport());
    vi.spyOn(scan2planApi, "updateTakeoffProfile").mockReturnValueOnce(save1Promise);

    const { rerender } = render(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="first.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("EXPORT_BLOCKED");
    expect(screen.getByTestId("takeoff-save-profile-btn")).not.toBeDisabled();

    fireEvent.click(screen.getByTestId("takeoff-save-profile-btn"));
    rerender(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_2"
        sessionRelativePath="second.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    await waitFor(() => expect(screen.getByDisplayValue("Profil 2")).toBeInTheDocument());
    resolveSave1({
      profile: { ...DEFAULT_PROFILE, profile_name: "STALE SAVED 1" },
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T09:00:00+00:00",
    });
    await Promise.resolve();
    expect(screen.getByDisplayValue("Profil 2")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("STALE SAVED 1")).not.toBeInTheDocument();
    expect(screen.queryByText(/Zapisany profil sidecar/)).not.toBeInTheDocument();
  });

  it("ignores stale calculateTakeoff response from previous session when sessionId switches mid-request", async () => {
    let resolveCalc1!: (report: TakeoffReport) => void;
    const calc1Promise = new Promise<TakeoffReport>((resolve) => {
      resolveCalc1 = resolve;
    });

    vi.spyOn(scan2planApi, "getTakeoffProfile").mockImplementation((sid) =>
      Promise.resolve({
        profile: { ...DEFAULT_PROFILE, profile_name: sid === "sess_1" ? "Profil 1" : "Profil 2" },
        persisted: false,
        preset_typical_waste: TYPICAL_WASTE_PRESET,
        updated_at_utc: null,
      }),
    );

    let sess1CalcCalls = 0;
    vi.spyOn(scan2planApi, "calculateTakeoff").mockImplementation((sid) => {
      if (sid === "sess_1") {
        sess1CalcCalls += 1;
        // Initial load resolves immediately; manual recalculation stays pending.
        if (sess1CalcCalls === 1) {
          return Promise.resolve(makeReport({ project_name: "Projekt Sess 1 Initial" }));
        }
        return calc1Promise;
      }
      return Promise.resolve(
        makeReport({
          project_name: "Projekt Sess 2",
          room_count: 1,
          materials: [
            {
              line_id: "m_s2",
              category: "floor_tiles",
              label_pl: "Płytki S2",
              unit: "m2",
              quantity: { net: 9.0, waste_pct: 0.0, gross: 9.0 },
              is_complete: true,
              missing_room_ids: [],
              note_pl: null,
            },
          ],
        }),
      );
    });

    const { rerender } = render(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="first.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    await waitFor(() => expect(screen.getByDisplayValue("Profil 1")).toBeInTheDocument());
    await waitFor(() => expect(sess1CalcCalls).toBe(1));

    // Trigger manual recalculation on sess_1 (remains pending).
    fireEvent.click(screen.getByTestId("takeoff-calc-btn"));
    await waitFor(() => expect(sess1CalcCalls).toBe(2));

    rerender(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_2"
        sessionRelativePath="second.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    await waitFor(() => expect(screen.getByDisplayValue("Profil 2")).toBeInTheDocument());

    // Now resolve sess_1 AFTER sess_2 finished.
    resolveCalc1(
      makeReport({
        project_name: "Projekt Sess 1 STALE",
        materials: [
          {
            line_id: "m_s1_stale",
            category: "floor_tiles",
            label_pl: "Płytki STALE S1",
            unit: "m2",
            quantity: { net: 99.0, waste_pct: 0.0, gross: 99.0 },
            is_complete: true,
            missing_room_ids: [],
            note_pl: null,
          },
        ],
      }),
    );

    await Promise.resolve();
    expect(screen.queryByText(/Przeliczono przedmiar/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Powierzchnie i materiały/i }));
    expect(await screen.findByText("Płytki S2")).toBeInTheDocument();
    expect(screen.queryByText("Płytki STALE S1")).not.toBeInTheDocument();
  });

  it("derives preset waste button label dynamically from backend presetWaste", async () => {
    const customPreset = {
      tiles_pct: 12,
      flooring_pct: 8,
      baseboards_pct: 12,
      paint_pct: 6,
      plaster_pct: 6,
      ceiling_pct: 4,
    };
    vi.spyOn(scan2planApi, "getTakeoffProfile").mockResolvedValue({
      profile: DEFAULT_PROFILE,
      persisted: false,
      preset_typical_waste: customPreset,
      updated_at_utc: null,
    });
    vi.spyOn(scan2planApi, "calculateTakeoff").mockResolvedValue(makeReport());

    render(
      <TakeoffDialog
        open
        onOpenChange={() => {}}
        sessionId="sess_1"
        sessionRelativePath="target.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[]}
      />,
    );

    const presetBtn = await screen.findByTestId("takeoff-preset-waste-btn");
    await waitFor(() => {
      expect(presetBtn).toHaveTextContent("Typowe zapasy (+12%/+8%/+6%/+4%)");
    });
    expect(presetBtn.getAttribute("title")).toContain("Płytki +12%");
    expect(presetBtn.getAttribute("title")).toContain("Sufity +4%");
    fireEvent.click(presetBtn);
    expect(screen.getByTestId("waste-input-tiles_pct")).toHaveValue("12");
    expect(screen.getByTestId("waste-input-ceiling_pct")).toHaveValue("4");
  });

  it("guards double-clicks via busyRef, blocks dismiss while busy, and builds snapshot baseline ref", async () => {
    let resolveSave!: (res: {
      profile: TakeoffProfile;
      persisted: boolean;
      preset_typical_waste: typeof TYPICAL_WASTE_PRESET;
      updated_at_utc: string;
    }) => void;
    const savePromise = new Promise<{
      profile: TakeoffProfile;
      persisted: boolean;
      preset_typical_waste: typeof TYPICAL_WASTE_PRESET;
      updated_at_utc: string;
    }>((resolve) => {
      resolveSave = resolve;
    });

    vi.spyOn(scan2planApi, "getTakeoffProfile").mockResolvedValue({
      profile: DEFAULT_PROFILE,
      persisted: false,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: null,
    });
    const calcSpy = vi.spyOn(scan2planApi, "calculateTakeoff").mockResolvedValue(makeReport());
    const saveSpy = vi.spyOn(scan2planApi, "updateTakeoffProfile").mockReturnValue(savePromise);
    const onOpenChange = vi.fn();

    render(
      <TakeoffDialog
        open
        onOpenChange={onOpenChange}
        sessionId="sess_1"
        sessionRelativePath="target.json"
        scene={SAMPLE_SCENE}
        projects={SAMPLE_PROJECTS}
        snapshots={[
          {
            snapshot_id: "snap_1",
            label: "Stan zero",
            note: null,
            state: "observed",
            revision: 3,
            sha256: "b".repeat(64),
            relative_path: "snapshots/snap_1.json",
            created_at_utc: "2026-12-28T03:00:00+00:00",
            size_bytes: 512,
          },
        ]}
      />,
    );

    await waitFor(() => expect(calcSpy).toHaveBeenCalledTimes(1));

    // Select snapshot baseline & verify snapshot: DiffSourceRef payload.
    fireEvent.change(screen.getByLabelText("Stan bazowy (rozbiórki):"), {
      target: { value: "snap:snap_1" },
    });
    fireEvent.click(screen.getByTestId("takeoff-calc-btn"));
    await waitFor(() => expect(calcSpy).toHaveBeenCalledTimes(2));
    expect(calcSpy.mock.calls[1]?.[1].baseline).toEqual({
      kind: "snapshot",
      session_id: "sess_1",
      snapshot_id: "snap_1",
    });

    // Double-click save synchronously: busyRef allows only a single call.
    const saveBtn = screen.getByTestId("takeoff-save-profile-btn");
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(saveSpy).toHaveBeenCalledTimes(1);

    // While busy, Escape and close button must NOT dismiss dialog.
    expect(screen.getByRole("button", { name: "Zamknij okno" })).toBeDisabled();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onOpenChange).not.toHaveBeenCalled();

    // Resolve save -> dismiss works again.
    resolveSave({
      profile: DEFAULT_PROFILE,
      persisted: true,
      preset_typical_waste: TYPICAL_WASTE_PRESET,
      updated_at_utc: "2026-12-28T06:00:00+00:00",
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Zamknij okno" })).not.toBeDisabled());
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});
