import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PilotDialog } from "@/components/PilotDialog";
import { ApiError, scan2planApi } from "@/lib/api";
import { PILOT_DISCLAIMER_PL, PILOT_DRAFT_NOTICE_PL } from "@/lib/labels";
import type { PilotCase, PilotCaseEvaluation, PilotCohortSummary, ProjectSummary } from "@/types/api";

const PROJECTS: ProjectSummary[] = [
  {
    relative_path: "apt.json",
    filename: "apt.json",
    project_id: "P1",
    name: "Lokal 1",
    schema_version: "1.1",
    state: "observed",
    room_count: 1,
    has_underlay: false,
    is_valid_apartment: true,
    size_bytes: 512,
    modified_at_utc: "2026-12-28T10:00:00+00:00",
    sha256: "a".repeat(64),
  },
];

function makeCase(overrides?: Partial<PilotCase>): PilotCase {
  return {
    schema_version: "1.0",
    case_id: "lokal_a",
    title: "Kamienica A",
    project_relative_path: "apt.json",
    reference_relative_path: null,
    object_profile: null,
    status: "in_progress",
    equipment: ["laser_rangefinder", "android_camera"],
    capture_method: "triangulation",
    participants: ["operator"],
    tolerances: { length_tolerance_mm: 20, area_tolerance_pct: 1, informational_only: true },
    checklist: [
      {
        item_id: "field_perimeter",
        category: "Pomiar",
        label_pl: "Zmierzono ściany",
        status: "pending",
        note: null,
        updated_at_utc: null,
      },
    ],
    control_samples: [],
    time_entries: [],
    feedback: [],
    notes: null,
    created_at_utc: "2026-12-28T10:00:00+00:00",
    updated_at_utc: "2026-12-28T10:00:00+00:00",
    ...overrides,
  };
}

function makeEval(c: PilotCase): PilotCaseEvaluation {
  return {
    schema_version: "1.0",
    case: c,
    draft_notice: PILOT_DRAFT_NOTICE_PL,
    disclaimer_pl: PILOT_DISCLAIMER_PL,
    checklist_summary: {
      total_count: c.checklist.length,
      passed_count: c.checklist.filter((i) => i.status === "passed").length,
      failed_count: 0,
      pending_count: c.checklist.filter((i) => i.status === "pending").length,
      not_applicable_count: 0,
      completion_pct: 0,
      pass_rate_pct: null,
    },
    control_accuracy: {
      tolerance_mm: 20,
      sample_count: c.control_samples.length,
      passed_count: c.control_samples.length,
      failed_count: 0,
      mae_mm: c.control_samples.length > 0 ? 15 : null,
      rmse_mm: c.control_samples.length > 0 ? 15 : null,
      max_abs_error_mm: c.control_samples.length > 0 ? 15 : null,
      within_tolerance: c.control_samples.length > 0 ? true : null,
      samples: c.control_samples.map((s) => ({
        sample_id: s.sample_id,
        label: s.label,
        element_id: s.element_id,
        reference_m: s.reference_m,
        measured_m: s.measured_m,
        error_mm: 15,
        abs_error_mm: 15,
        within_tolerance: true,
        source: s.source,
      })),
    },
    model_accuracy: null,
    time_summary: {
      total_entry_count: c.time_entries.length,
      baseline_coverage_count: c.time_entries.filter((e) => e.baseline_minutes !== null).length,
      total_actual_minutes: c.time_entries.reduce((acc, e) => acc + e.actual_minutes, 0),
      actual_minutes_with_baseline: null,
      total_baseline_minutes: null,
      total_saved_minutes: null,
      total_saved_pct: null,
      phases: [],
      note_pl: "Oszczędności liczone tylko dla wpisów z baseline_minutes.",
    },
    feedback_summary: {
      total_count: c.feedback.length,
      blocker_count: c.feedback.filter((f) => f.severity === "BLOCKER").length,
      high_count: 0,
      medium_count: 0,
      low_count: 0,
      praise_count: 0,
    },
    ready_for_rollout_review: false,
    readiness_blockers_pl: [],
    warnings_pl: [],
  };
}

function makeCohort(cases: PilotCaseEvaluation[]): PilotCohortSummary {
  return {
    schema_version: "1.0",
    draft_notice: PILOT_DRAFT_NOTICE_PL,
    disclaimer_pl: PILOT_DISCLAIMER_PL,
    case_count: cases.length,
    completed_case_count: 0,
    ready_for_rollout_review_count: 0,
    total_control_samples: 0,
    control_mae_mm: null,
    control_max_abs_mm: null,
    model_compared_case_count: 0,
    mean_area_mae_m2: null,
    max_area_abs_m2: null,
    max_area_abs_pct: null,
    total_actual_minutes: 0,
    total_baseline_coverage_count: 0,
    total_time_entries: 0,
    paired_actual_minutes: null,
    paired_baseline_minutes: null,
    paired_saved_minutes: null,
    paired_saved_pct: null,
    total_blocker_count: 0,
    total_high_count: 0,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("PilotDialog", () => {
  it("blocks actions on list load failure, recovers on retry, parses Polish commas, and shows 501 .[docs] hint", async () => {
    const baseCase = makeCase();
    const listSpy = vi
      .spyOn(scan2planApi, "listPilots")
      .mockRejectedValueOnce(new ApiError(500, "IO_ERROR", "Błąd odczytu pilots/."))
      .mockResolvedValue({ cases: [makeEval(baseCase)], cohort: makeCohort([makeEval(baseCase)]) });
    const updateSpy = vi
      .spyOn(scan2planApi, "updatePilot")
      .mockImplementation(async (_id, c) => makeEval(c));
    const exportSpy = vi
      .spyOn(scan2planApi, "exportPilotCohort")
      .mockRejectedValueOnce(new ApiError(501, "DOCS_DEPENDENCY_MISSING", "Brak openpyxl."))
      .mockResolvedValueOnce({
        blob: new Blob(["%PDF"], { type: "application/pdf" }),
        filename: "raport.pdf",
        contentType: "application/pdf",
      });

    const createUrlMock = vi.fn(() => "blob:pilot");
    const revokeUrlMock = vi.fn();
    const prevCreate = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
    const prevRevoke = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createUrlMock });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeUrlMock });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    try {
      render(
        <PilotDialog
          open
          onOpenChange={() => {}}
          activeProjectPath="apt.json"
          projects={PROJECTS}
        />,
      );

      expect(await screen.findByRole("alert")).toHaveTextContent("IO_ERROR");
      expect(screen.getByTestId("pilot-export-pdf-btn")).toBeDisabled();

      fireEvent.click(screen.getByTestId("pilot-retry-load-btn"));
      await waitFor(() => expect(screen.getByTestId("pilot-export-pdf-btn")).not.toBeDisabled());
      expect(listSpy).toHaveBeenCalledTimes(2);
      expect(screen.getAllByText(PILOT_DRAFT_NOTICE_PL).length).toBeGreaterThanOrEqual(1);

      // Add control sample with Polish comma decimals.
      fireEvent.click(screen.getByRole("tab", { name: /Dokładność pomiaru/i }));
      fireEvent.change(screen.getByLabelText("Opis próbki"), { target: { value: "Przekątna" } });
      fireEvent.change(screen.getByTestId("pilot-sample-ref-input"), { target: { value: "4,00" } });
      fireEvent.change(screen.getByTestId("pilot-sample-meas-input"), { target: { value: "4,015" } });
      fireEvent.click(screen.getByTestId("pilot-add-sample-btn"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0]?.[1].control_samples[0]?.measured_m).toBe(4.015);

      // Missing baseline time keeps savings as "brak danych".
      fireEvent.click(screen.getByRole("tab", { name: /Czas i oszczędności/i }));
      expect(screen.getAllByText("brak danych").length).toBeGreaterThan(0);

      // 501 XLSX shows .[docs] hint; PDF clears it and downloads cleanly.
      fireEvent.click(screen.getByTestId("pilot-export-xlsx-btn"));
      expect(await screen.findByText(/pip install -e "\.\[docs\]"/)).toBeInTheDocument();

      fireEvent.click(screen.getByTestId("pilot-export-pdf-btn"));
      await waitFor(() => expect(exportSpy).toHaveBeenCalledTimes(2));
      expect(screen.queryByText(/pip install -e "\.\[docs\]"/)).not.toBeInTheDocument();
      await waitFor(() => expect(revokeUrlMock).toHaveBeenCalledWith("blob:pilot"), {
        timeout: 2000,
      });
    } finally {
      if (prevCreate) Object.defineProperty(URL, "createObjectURL", prevCreate);
      else delete (URL as Partial<typeof URL>).createObjectURL;
      if (prevRevoke) Object.defineProperty(URL, "revokeObjectURL", prevRevoke);
      else delete (URL as Partial<typeof URL>).revokeObjectURL;
    }
  });

  it("preserves form inputs on API error, requires baseline_source, guards dirty close, and confirms case delete", async () => {
    const baseCase = makeCase();
    vi.spyOn(scan2planApi, "listPilots").mockResolvedValue({
      cases: [makeEval(baseCase)],
      cohort: makeCohort([makeEval(baseCase)]),
    });
    vi.spyOn(scan2planApi, "updatePilot").mockRejectedValueOnce(
      new ApiError(500, "SAVE_FAILED", "Nie zapisano."),
    );
    const deleteSpy = vi.spyOn(scan2planApi, "deletePilot").mockResolvedValue(undefined);
    const onOpenChange = vi.fn();

    render(
      <PilotDialog
        open
        onOpenChange={onOpenChange}
        activeProjectPath="apt.json"
        projects={PROJECTS}
      />,
    );

    await waitFor(() => expect(screen.getByTestId("pilot-delete-btn")).toBeInTheDocument());

    // Delete requires two-step confirmation.
    fireEvent.click(screen.getByTestId("pilot-delete-btn"));
    expect(deleteSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("pilot-delete-confirm-btn"));
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith("lokal_a"));

    // Preserve inputs when API save fails.
    fireEvent.click(screen.getByRole("tab", { name: /Dokładność pomiaru/i }));
    fireEvent.change(screen.getByLabelText("Opis próbki"), { target: { value: "Zachowaj mnie" } });
    fireEvent.change(screen.getByTestId("pilot-sample-ref-input"), { target: { value: "3,0" } });
    fireEvent.change(screen.getByTestId("pilot-sample-meas-input"), { target: { value: "3,01" } });
    fireEvent.click(screen.getByTestId("pilot-add-sample-btn"));
    expect(await screen.findByRole("alert")).toHaveTextContent("SAVE_FAILED");
    expect(screen.getByLabelText("Opis próbki")).toHaveValue("Zachowaj mnie");

    // baseline_minutes requires baseline_source.
    fireEvent.click(screen.getByRole("tab", { name: /Czas i oszczędności/i }));
    fireEvent.change(screen.getByTestId("pilot-time-actual-input"), { target: { value: "20" } });
    fireEvent.change(screen.getByTestId("pilot-time-base-input"), { target: { value: "40" } });
    fireEvent.click(screen.getByTestId("pilot-add-time-btn"));
    expect(await screen.findByRole("alert")).toHaveTextContent("jego źródła");

    // Dirty edit triggers discard guard on Escape.
    fireEvent.click(screen.getByRole("tab", { name: /Przypadki i checklista/i }));
    fireEvent.change(screen.getByLabelText("Status dla field_perimeter"), {
      target: { value: "passed" },
    });
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByTestId("pilot-discard-confirm-btn")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("pilot-discard-confirm-btn"));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});
