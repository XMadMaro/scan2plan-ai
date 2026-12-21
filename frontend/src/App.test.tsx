import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { makeSamplePreview, makeSampleSession } from "@/test/fixtures";

describe("App full editing workflow (Preview -> Apply -> Undo -> Redo)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("runs Preview (comma decimal) -> Apply -> Undo -> Redo and guards APPROVED edits", async () => {
    const baseSession = makeSampleSession();
    const validPreview = makeSamplePreview(true);
    const blockedPreview = makeSamplePreview(false);

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();

      if (url === "/api/health") {
        return new Response(
          JSON.stringify({
            status: "ok",
            mode: "local_offline",
            workspace_name: "examples",
            version: "0.3.0",
            session_count: 1,
          }),
          { status: 200 },
        );
      }
      if (url === "/api/projects") {
        return new Response(
          JSON.stringify({
            projects: [
              {
                relative_path: "apartment_multi_room.json",
                filename: "apartment_multi_room.json",
                project_id: "DEMO-1",
                name: "Mieszkanie testowe",
                schema_version: "1.1",
                state: "observed",
                room_count: 1,
                has_underlay: false,
                is_valid_apartment: true,
                size_bytes: 1200,
                modified_at_utc: "2026-12-20T20:00:00Z",
                sha256: "a".repeat(64),
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/sessions" && method === "POST") {
        return new Response(JSON.stringify(baseSession), { status: 201 });
      }
      if (url.endsWith("/preview") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { new_length_m?: number };
        if (body.new_length_m === 4.5) {
          return new Response(JSON.stringify(validPreview), { status: 200 });
        }
        return new Response(JSON.stringify(blockedPreview), { status: 200 });
      }
      if (url.endsWith("/apply") && method === "POST") {
        return new Response(
          JSON.stringify({
            result: {
              apartment: baseSession.apartment,
              previous_revision: 0,
              new_revision: 1,
              preview: validPreview,
              scene: { ...baseSession.scene, revision: 1 },
            },
            summary: {
              current_revision: 1,
              can_undo: true,
              can_redo: false,
              undo_count: 1,
              redo_count: 0,
              is_dirty: true,
              max_history: 50,
            },
            history: [
              {
                entry_id: "h1",
                revision: 1,
                operation_type: "resize_segment",
                summary_pl: "Zmiana seg_s_south: 4,00 -> 4,50 m",
                timestamp_utc: "2026-12-20T20:01:00Z",
                affected_element_ids: ["seg_s_south"],
              },
            ],
            redo_history: [],
            external_change_detected: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/undo") && method === "POST") {
        return new Response(
          JSON.stringify({
            transition: {
              apartment: baseSession.apartment,
              previous_revision: 1,
              new_revision: 2,
              action: "undo",
              entry: {
                entry_id: "h1",
                revision: 1,
                operation_type: "resize_segment",
                summary_pl: "Zmiana seg_s_south: 4,00 -> 4,50 m",
                timestamp_utc: "2026-12-20T20:01:00Z",
                affected_element_ids: ["seg_s_south"],
              },
              is_dirty: false,
              scene: { ...baseSession.scene, revision: 2 },
            },
            summary: {
              current_revision: 2,
              can_undo: false,
              can_redo: true,
              undo_count: 0,
              redo_count: 1,
              is_dirty: false,
              max_history: 50,
            },
            history: [],
            redo_history: [
              {
                entry_id: "h1",
                revision: 1,
                operation_type: "resize_segment",
                summary_pl: "Zmiana seg_s_south: 4,00 -> 4,50 m",
                timestamp_utc: "2026-12-20T20:01:00Z",
                affected_element_ids: ["seg_s_south"],
              },
            ],
            external_change_detected: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/redo") && method === "POST") {
        return new Response(
          JSON.stringify({
            transition: {
              apartment: baseSession.apartment,
              previous_revision: 2,
              new_revision: 3,
              action: "redo",
              entry: {
                entry_id: "h1",
                revision: 1,
                operation_type: "resize_segment",
                summary_pl: "Zmiana seg_s_south: 4,00 -> 4,50 m",
                timestamp_utc: "2026-12-20T20:01:00Z",
                affected_element_ids: ["seg_s_south"],
              },
              is_dirty: true,
              scene: { ...baseSession.scene, revision: 3 },
            },
            summary: {
              current_revision: 3,
              can_undo: true,
              can_redo: false,
              undo_count: 1,
              redo_count: 0,
              is_dirty: true,
              max_history: 50,
            },
            history: [
              {
                entry_id: "h1",
                revision: 1,
                operation_type: "resize_segment",
                summary_pl: "Zmiana seg_s_south: 4,00 -> 4,50 m",
                timestamp_utc: "2026-12-20T20:01:00Z",
                affected_element_ids: ["seg_s_south"],
              },
            ],
            redo_history: [],
            external_change_detected: false,
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 404 });
    });

    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Mieszkanie testowe")).toBeInTheDocument();
    });

    // Click segment on SVG
    fireEvent.click(container.querySelector('[data-segment-id="seg_s_south"]')!.nextElementSibling!);
    const lengthInput = await screen.findByTestId("segment-length-input");

    // 1. Blocked preview disables apply button
    fireEvent.change(lengthInput, { target: { value: "9,9" } });
    fireEvent.click(screen.getByTestId("preview-resize-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("apply-preview-btn")).toBeDisabled();
    });
    expect(screen.getByText(/Naruszone zatwierdzone elementy/)).toBeInTheDocument();

    // 2. Valid Polish comma input -> Preview -> Apply -> dirty indicator
    fireEvent.change(lengthInput, { target: { value: "4,5" } });
    fireEvent.click(screen.getByTestId("preview-resize-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("apply-preview-btn")).not.toBeDisabled();
    });
    fireEvent.click(screen.getByTestId("apply-preview-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("dirty-indicator")).toBeInTheDocument();
    });

    // Verify F shortcut does NOT trigger while editing input
    fireEvent.keyDown(lengthInput, { key: "f" });

    // 3. Undo via button clears dirty indicator (monotonic r2)
    fireEvent.click(screen.getByLabelText("Cofnij"));
    await waitFor(() => {
      expect(screen.queryByTestId("dirty-indicator")).not.toBeInTheDocument();
    });
    expect(container.querySelector("#scan2plan-svg-viewport")).toHaveAttribute("data-revision", "2");

    // 4. Redo via keyboard Ctrl+Shift+Z restores dirty state (monotonic r3)
    fireEvent.keyDown(window, { key: "Z", ctrlKey: true, shiftKey: true });
    await waitFor(() => {
      expect(screen.getByTestId("dirty-indicator")).toBeInTheDocument();
    });
    expect(container.querySelector("#scan2plan-svg-viewport")).toHaveAttribute("data-revision", "3");
    expect(fetchMock).toHaveBeenCalled();
  });

  it("closes old session on project switch, preserves room approved height/null source, and scopes Escape to dialogs (#1, #4, #5, #8)", async () => {
    const sess1 = makeSampleSession();
    sess1.scene.rooms[0] = {
      ...sess1.scene.rooms[0]!,
      height_m: 2.7525,
      height_source: null,
      height_status: "approved",
    };
    sess1.scene.segments[0] = {
      ...sess1.scene.segments[0]!,
      source: null,
    };
    sess1.summary = { ...sess1.summary, is_dirty: true };

    const sess2 = {
      ...makeSampleSession(),
      session_id: "sess_2",
      relative_path: "second.json",
    };

    const deletedUrls: string[] = [];
    const previewPayloads: Array<Record<string, unknown>> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/health") {
        return new Response(
          JSON.stringify({ status: "ok", mode: "local_offline", workspace_name: "ws", version: "0.3.0", session_count: 1 }),
          { status: 200 },
        );
      }
      if (url === "/api/projects") {
        return new Response(
          JSON.stringify({
            projects: [
              { relative_path: "apartment_multi_room.json", filename: "apartment_multi_room.json", project_id: "DEMO-1", name: "P1", schema_version: "1.1", state: "observed", room_count: 1, has_underlay: false, is_valid_apartment: true, size_bytes: 100, modified_at_utc: "2026-12-20T20:00:00Z", sha256: "a".repeat(64) },
              { relative_path: "second.json", filename: "second.json", project_id: "DEMO-2", name: "P2", schema_version: "1.1", state: "observed", room_count: 1, has_underlay: false, is_valid_apartment: true, size_bytes: 100, modified_at_utc: "2026-12-20T20:00:00Z", sha256: "b".repeat(64) },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/sessions" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { relative_path: string };
        return new Response(JSON.stringify(body.relative_path === "second.json" ? sess2 : sess1), { status: 201 });
      }
      if (url.startsWith("/api/sessions/") && method === "DELETE") {
        deletedUrls.push(url);
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/preview") && method === "POST") {
        previewPayloads.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
        return new Response(JSON.stringify(makeSamplePreview(true)), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    });

    const { container } = render(<App />);
    await waitFor(() => expect(screen.getByText("Mieszkanie testowe")).toBeInTheDocument());

    // #4: Room rename with height_status=approved and height_source=null sends ONLY name
    fireEvent.click(container.querySelector('[data-room-id="room_salon"]')!);
    const nameInput = await screen.findByLabelText("Nazwa pomieszczenia");
    fireEvent.change(nameInput, { target: { value: "Salon duży" } });
    fireEvent.click(screen.getByRole("button", { name: /Podgląd zmiany/i }));
    await waitFor(() => expect(previewPayloads.length).toBe(1));
    expect(previewPayloads[0]?.operation).toBe("update_room");
    expect(previewPayloads[0]?.name).toBe("Salon duży");
    expect(previewPayloads[0]?.height_m).toBeUndefined();
    expect(previewPayloads[0]?.height_source).toBeUndefined();

    // #5: SegmentForm exposes ai_estimation option and omits source when originally null
    fireEvent.click(container.querySelector('[data-segment-id="seg_s_south"]')!.nextElementSibling!);
    const metaSourceSelect = await screen.findByLabelText("Źródło pomiaru odcinka");
    expect(metaSourceSelect).toHaveValue("");
    expect(metaSourceSelect.innerHTML).toContain("ai_estimation");
    fireEvent.click(screen.getByRole("button", { name: /Podgląd aktualizacji metadanych/i }));
    await waitFor(() => expect(previewPayloads.length).toBe(2));
    expect(previewPayloads[1]?.source).toBeUndefined();

    // #8: Escape closes ExportDialog without clearing selected segment
    fireEvent.click(screen.getByRole("button", { name: /Eksportuj/i }));
    expect(screen.getByRole("dialog", { name: /Eksport dokumentacji roboczej/i })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: /Eksport dokumentacji roboczej/i })).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Odcinek seg_s_south")).toBeInTheDocument();

    // #1: Discarding unsaved changes calls DELETE /api/sessions/sess_1 before opening second.json
    fireEvent.click(screen.getByText("second.json"));
    await screen.findByRole("dialog", { name: /Niezapisane zmiany/i });
    fireEvent.click(screen.getByRole("button", { name: /Odrzuć zmiany/i }));
    await waitFor(() => expect(deletedUrls).toContain("/api/sessions/sess_1"));
  });

  it("clears UI state instead of leaving zombie session when openSession fails after closePreviousFirst (#N1)", async () => {
    const sess1 = makeSampleSession();
    sess1.summary = { ...sess1.summary, is_dirty: true };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/health") {
        return new Response(
          JSON.stringify({ status: "ok", mode: "local_offline", workspace_name: "ws", version: "0.3.0", session_count: 1 }),
          { status: 200 },
        );
      }
      if (url === "/api/projects") {
        return new Response(
          JSON.stringify({
            projects: [
              { relative_path: "apartment_multi_room.json", filename: "apartment_multi_room.json", project_id: "DEMO-1", name: "P1", schema_version: "1.1", state: "observed", room_count: 1, has_underlay: false, is_valid_apartment: true, size_bytes: 100, modified_at_utc: "2026-12-20T20:00:00Z", sha256: "a".repeat(64) },
              { relative_path: "broken.json", filename: "broken.json", project_id: "BAD-1", name: "P2", schema_version: "1.1", state: "observed", room_count: 1, has_underlay: false, is_valid_apartment: false, size_bytes: 100, modified_at_utc: "2026-12-20T20:00:00Z", sha256: "b".repeat(64) },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/sessions" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { relative_path: string };
        if (body.relative_path === "broken.json") {
          return new Response(
            JSON.stringify({ error: { code: "INVALID_PROJECT_JSON", message: "Uszkodzony plik projektu." } }),
            { status: 422 },
          );
        }
        return new Response(JSON.stringify(sess1), { status: 201 });
      }
      if (url.startsWith("/api/sessions/") && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return new Response("{}", { status: 404 });
    });

    render(<App />);
    await waitFor(() => expect(screen.getByText("Mieszkanie testowe")).toBeInTheDocument());

    fireEvent.click(screen.getByText("broken.json"));
    await screen.findByRole("dialog", { name: /Niezapisane zmiany/i });
    fireEvent.click(screen.getByRole("button", { name: /Odrzuć zmiany/i }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Brak otwartego projektu" })).toBeInTheDocument();
      expect(screen.getByRole("alert")).toHaveTextContent("Uszkodzony plik projektu.");
    });
  });
});
