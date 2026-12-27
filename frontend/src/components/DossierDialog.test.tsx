import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { ExportDialog } from "@/components/Dialogs";
import { DossierDialog, MAX_DOSSIER_PHOTOS, MAX_PHOTO_UPLOAD_BYTES } from "@/components/DossierDialog";
import { makeSampleSession } from "@/test/fixtures";
import type { DossierResponse, PhotoAttachment } from "@/types/api";

function makeDossierResponse(overrides: Partial<DossierResponse> = {}): DossierResponse {
  return {
    dossier: {
      schema_version: "1.0",
      project_id: "DEMO-1",
      linked_relative_path: "apartment_multi_room.json",
      metadata: {
        address: "ul. Testowa 1",
        city: "Poznań",
        postal_code: null,
        building_year: null,
        floor_label: null,
        apartment_number: null,
        client_name: null,
        prepared_by: "Jan Kowalski",
        inspection_date: null,
        building_notes: null,
        general_notes: null,
      },
      photos: [],
      updated_at_utc: "2026-12-27T12:00:00+00:00",
    },
    persisted: true,
    missing_items: [
      {
        category: "Pomieszczenie",
        element_id: "room_salon",
        field: "height_m",
        message_pl: "Brak wysokości pomieszczenia „Salon”.",
      },
    ],
    orphaned_photos: [],
    ...overrides,
  };
}

describe("ExportDialog v0.6 documentation formats (TASK 006D)", () => {
  it("dispatches export-docs payload for ZIP and blocks submission when model is invalid", () => {
    const onExport = vi.fn();
    const onExportDocs = vi.fn();

    const { rerender } = render(
      <ExportDialog
        open={true}
        onOpenChange={vi.fn()}
        canExport={true}
        hasUnderlay={true}
        busy={false}
        onExport={onExport}
        onExportDocs={onExportDocs}
      />,
    );

    fireEvent.change(screen.getByTestId("export-format-select"), { target: { value: "zip" } });
    fireEvent.click(screen.getByTestId("export-submit-btn"));

    expect(onExport).not.toHaveBeenCalled();
    expect(onExportDocs).toHaveBeenCalledWith({
      format: "zip",
      scale: 50,
      paper: "A4",
      include_floor_plan: true,
      include_docx: true,
      include_xlsx: true,
      include_photo_pdf: true,
      include_underlay_in_svg: false,
    });

    fireEvent.change(screen.getByTestId("export-format-select"), { target: { value: "xlsx" } });
    expect(screen.getByText(/brak danych/i)).toBeInTheDocument();
    expect(screen.getByText(/\.\[docs\]/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("export-submit-btn"));
    expect(onExportDocs).toHaveBeenLastCalledWith(
      expect.objectContaining({ format: "xlsx", scale: null }),
    );

    rerender(
      <ExportDialog
        open={true}
        onOpenChange={vi.fn()}
        canExport={false}
        hasUnderlay={false}
        busy={false}
        onExport={onExport}
        onExportDocs={onExportDocs}
      />,
    );
    expect(screen.getByTestId("export-submit-btn")).toBeDisabled();
  });
});

describe("DossierDialog metadata, photos, and missing items (TASK 006D)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("guards dirty metadata on close, saves normalized null fields, and jumps to missing items", async () => {
    const session = makeSampleSession();
    const putBodies: Array<Record<string, unknown>> = [];
    const onOpenChange = vi.fn();
    const onJump = vi.fn();

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/dossier") && method === "GET") {
        return new Response(JSON.stringify(makeDossierResponse()), { status: 200 });
      }
      if (url.endsWith("/dossier") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        putBodies.push(body);
        return new Response(
          JSON.stringify(
            makeDossierResponse({
              dossier: {
                ...makeDossierResponse().dossier,
                metadata: body.metadata as DossierResponse["dossier"]["metadata"],
              },
            }),
          ),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(
      <DossierDialog
        open={true}
        onOpenChange={onOpenChange}
        sessionId={session.session_id}
        scene={session.scene}
        appBusy={false}
        onBusyChange={vi.fn()}
        onJumpToElementId={onJump}
        onNotice={vi.fn()}
      />,
    );

    const cityInput = await screen.findByLabelText("Miasto");
    expect(cityInput).toHaveValue("Poznań");

    // Edit city and clear prepared_by -> dirty guard blocks immediate close
    fireEvent.change(cityInput, { target: { value: "Kraków" } });
    fireEvent.change(screen.getByLabelText("Sporządził(a)"), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Zamknij" }));
    expect(await screen.findByText(/Masz niezapisane zmiany w karcie lokalu/i)).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Zostań" }));
    fireEvent.click(screen.getByTestId("save-dossier-btn"));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect((putBodies[0]?.metadata as Record<string, unknown>)?.city).toBe("Kraków");
    expect((putBodies[0]?.metadata as Record<string, unknown>)?.prepared_by).toBeNull();

    // Missing items tab -> Pokaż element closes dialog and jumps to element ID
    fireEvent.click(screen.getByRole("tab", { name: /Braki i powiązania/i }));
    fireEvent.click(screen.getByRole("button", { name: "Pokaż element" }));
    expect(onJump).toHaveBeenCalledWith("room_salon");
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("enforces photo guards (.heic, 0 B, >15 MB), uploads clean base64, edits orphan link, and deletes via 2-step confirm", async () => {
    const session = makeSampleSession();
    const orphanPhoto: PhotoAttachment = {
      photo_id: "ph_orphan1",
      relative_path: "photos/old.jpg",
      filename: "old.jpg",
      sha256: "a".repeat(64),
      caption: "Stare okno",
      taken_at: "2026-12-01",
      linked_element_kind: "opening",
      linked_element_id: "opening_gone_9",
      width_px: 800,
      height_px: 600,
      content_type: "image/jpeg",
    };
    const uploadedPhoto: PhotoAttachment = {
      photo_id: "ph_new2",
      relative_path: "photos/salon.jpg",
      filename: "salon.jpg",
      sha256: "b".repeat(64),
      caption: "Narożnik",
      taken_at: null,
      linked_element_kind: "general",
      linked_element_id: null,
      width_px: 1200,
      height_px: 900,
      content_type: "image/jpeg",
    };

    const uploadBodies: Array<Record<string, unknown>> = [];
    const putPhotoBodies: Array<Record<string, unknown>> = [];
    const deletedUrls: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/dossier") && method === "GET") {
        return new Response(
          JSON.stringify(
            makeDossierResponse({
              dossier: { ...makeDossierResponse().dossier, photos: [orphanPhoto] },
              orphaned_photos: [
                {
                  photo_id: "ph_orphan1",
                  linked_element_kind: "opening",
                  linked_element_id: "opening_gone_9",
                  message_pl: "Element opening_gone_9 nie występuje w bieżącej rewizji.",
                },
              ],
            }),
          ),
          { status: 200 },
        );
      }
      if (url.endsWith("/photos") && method === "POST") {
        uploadBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
        return new Response(
          JSON.stringify({
            photo: uploadedPhoto,
            had_exif_stripped: true,
            orphaned_photos: [
              {
                photo_id: "ph_orphan1",
                linked_element_kind: "opening",
                linked_element_id: "opening_gone_9",
                message_pl: "Element opening_gone_9 nie występuje w bieżącej rewizji.",
              },
            ],
          }),
          { status: 201 },
        );
      }
      if (url.endsWith("/photos/ph_orphan1") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        putPhotoBodies.push(body);
        return new Response(
          JSON.stringify({
            photos: [
              { ...orphanPhoto, caption: String(body.caption ?? "") },
              uploadedPhoto,
            ],
            orphaned_photos: [],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/photos/ph_new2") && method === "DELETE") {
        deletedUrls.push(url);
        return new Response(
          JSON.stringify({
            photos: [{ ...orphanPhoto, caption: "Nowy podpis" }],
            orphaned_photos: [],
          }),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    const onNotice = vi.fn();
    render(
      <DossierDialog
        open={true}
        onOpenChange={vi.fn()}
        sessionId={session.session_id}
        scene={session.scene}
        appBusy={false}
        onBusyChange={vi.fn()}
        onJumpToElementId={vi.fn()}
        onNotice={onNotice}
      />,
    );

    await screen.findByLabelText("Miasto");
    fireEvent.click(screen.getByRole("tab", { name: /Zdjęcia \(1\/50\)/i }));

    // Orphan badge & warning visible
    expect(screen.getByText("Osierocone powiązanie")).toBeInTheDocument();

    const fileInput = screen.getByTestId("photo-file-input");

    // 1. Reject HEIC explicitly
    fireEvent.change(fileInput, {
      target: { files: [new File(["x"], "iphone.heic", { type: "image/heic" })] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/HEIC/i);

    // Also verify .heif and .gif rejected cleanly
    fireEvent.change(fileInput, {
      target: { files: [new File(["x"], "phone.heif", { type: "image/heif" })] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/HEIC\/HEIF/i);
    fireEvent.change(fileInput, {
      target: { files: [new File(["x"], "anim.gif", { type: "image/gif" })] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/Nieobsługiwany format zdjęcia/i);

    // 2. Reject 0 B
    fireEvent.change(fileInput, {
      target: { files: [new File([], "empty.jpg", { type: "image/jpeg" })] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/0 B/i);

    // 3. Reject >15 MB
    const huge = new File(["x"], "huge.jpg", { type: "image/jpeg" });
    Object.defineProperty(huge, "size", { value: MAX_PHOTO_UPLOAD_BYTES + 1 });
    fireEvent.change(fileInput, { target: { files: [huge] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/15 MB/i);
    expect(uploadBodies).toHaveLength(0);

    // 4. Valid JPG upload strips data: prefix and shows EXIF stripped notice
    fireEvent.change(fileInput, {
      target: { files: [new File(["jpegdata"], "salon.jpg", { type: "image/jpeg" })] },
    });
    await waitFor(() => expect(uploadBodies).toHaveLength(1));
    expect(String(uploadBodies[0]?.data_base64)).not.toContain("data:");
    expect(await screen.findByRole("status")).toHaveTextContent(/usunięto metadane EXIF/i);

    // 5. Edit orphan photo preserves orphaned linked_element_id in select
    fireEvent.click(screen.getByTestId("edit-photo-ph_orphan1"));
    expect(screen.getByText(/opening_gone_9 \(nie istnieje w bieżącej rewizji\)/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Edycja opisu zdjęcia"), {
      target: { value: "Nowy podpis" },
    });
    fireEvent.click(screen.getByTestId("save-photo-ph_orphan1"));
    await waitFor(() => expect(putPhotoBodies).toHaveLength(1));
    expect(putPhotoBodies[0]?.linked_element_id).toBe("opening_gone_9");

    // 6. 2-step inline delete confirmation
    fireEvent.click(screen.getByTestId("delete-photo-ph_new2"));
    expect(deletedUrls).toHaveLength(0);
    fireEvent.click(screen.getByTestId("confirm-delete-photo-ph_new2"));
    await waitFor(() => expect(deletedUrls).toHaveLength(1));
    expect(screen.queryByTestId("photo-card-ph_new2")).not.toBeInTheDocument();
  });

  it("handles audit 006D regressions: Escape/Pokaż element dirty guard, empty editOptions, .heif/.gif, max 50 photos, thumb fallback", async () => {
    const baseSession = makeSampleSession();
    const emptyWallsScene = { ...baseSession.scene, walls: [] };
    const fiftyPhotos: PhotoAttachment[] = Array.from({ length: MAX_DOSSIER_PHOTOS }, (_, idx) => ({
      photo_id: `ph_${idx}`,
      relative_path: `photos/p_${idx}.jpg`,
      filename: `p_${idx}.jpg`,
      sha256: String(idx).padStart(64, "0"),
      caption: null,
      taken_at: null,
      linked_element_kind: "general",
      linked_element_id: null,
      width_px: 100,
      height_px: 100,
      content_type: "image/jpeg",
    }));

    const onOpenChange = vi.fn();
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify(
          makeDossierResponse({
            dossier: { ...makeDossierResponse().dossier, photos: fiftyPhotos },
          }),
        ),
        { status: 200 },
      ),
    );

    render(
      <DossierDialog
        open={true}
        onOpenChange={onOpenChange}
        sessionId={baseSession.session_id}
        scene={emptyWallsScene}
        appBusy={false}
        onBusyChange={vi.fn()}
        onJumpToElementId={vi.fn()}
        onNotice={vi.fn()}
      />,
    );

    const cityInput = await screen.findByLabelText("Miasto");
    fireEvent.change(cityInput, { target: { value: "Gdynia" } });

    // Escape triggers dirty guard instead of closing
    fireEvent.keyDown(window, { key: "Escape" });
    expect(await screen.findByText(/Masz niezapisane zmiany w karcie lokalu/i)).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();

    // Switch to Zdjęcia -> file input disabled at 50/50, edit wall with empty walls disables select
    fireEvent.click(screen.getByRole("button", { name: "Zostań" }));
    fireEvent.click(screen.getByRole("tab", { name: /Zdjęcia \(50\/50\)/i }));
    expect(screen.getByTestId("photo-file-input")).toBeDisabled();
    expect(screen.getByText(/Osiągnięto limit 50 zdjęć/i)).toBeInTheDocument();

    // Thumbnail onError falls back to Brak podglądu
    const firstImg = screen.getAllByRole("img")[0]!;
    fireEvent.error(firstImg);
    expect(await screen.findByText("Brak podglądu")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("edit-photo-ph_0"));
    fireEvent.change(screen.getByLabelText("Typ powiązania zdjęcia"), { target: { value: "wall" } });
    const elSelect = screen.getByLabelText("Element powiązany ze zdjęciem");
    expect(elSelect).toBeDisabled();
    expect(screen.getByRole("option", { name: "Brak elementów tego typu" })).toBeInTheDocument();

    // Pokaż element while dirty triggers dirty confirm
    fireEvent.click(screen.getByRole("tab", { name: /Braki i powiązania/i }));
    fireEvent.click(screen.getByRole("button", { name: "Pokaż element" }));
    expect(await screen.findByText(/Masz niezapisane zmiany w karcie lokalu/i)).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("keeps dossierBusy active during slow save and shows inline 501 error inside open ExportDialog in App", async () => {
    const baseSession = makeSampleSession();
    let resolveSave!: (res: Response) => void;
    let putCalls = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/health") {
        return new Response(
          JSON.stringify({
            status: "ok",
            mode: "local_offline",
            workspace_name: "demo",
            version: "0.4.0",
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
                modified_at_utc: "2026-12-27T12:00:00Z",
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
      if (url.endsWith("/dossier") && method === "GET") {
        return new Response(JSON.stringify(makeDossierResponse()), { status: 200 });
      }
      if (url.endsWith("/dossier") && method === "PUT") {
        putCalls += 1;
        return new Promise<Response>((resolve) => {
          resolveSave = resolve;
        });
      }
      if (url.endsWith("/export-docs") && method === "POST") {
        return new Response(
          JSON.stringify({
            error: {
              code: "DOCS_DEPENDENCY_MISSING",
              message: "Brak pakietu openpyxl. Zainstaluj grupę .[docs].",
            },
          }),
          { status: 501, headers: { "Content-Type": "application/json" } },
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(<App />);
    await waitFor(() => expect(screen.getByRole("button", { name: /Dokumentacja/i })).not.toBeDisabled());

    // Open DossierDialog -> edit -> slow save -> tabs & TopBar buttons stay disabled (HIGH #1 + #2 + MEDIUM #4)
    fireEvent.click(screen.getByRole("button", { name: /Dokumentacja/i }));
    const city = await screen.findByLabelText("Miasto");
    fireEvent.change(city, { target: { value: "Łódź" } });
    fireEvent.click(screen.getByTestId("save-dossier-btn"));
    fireEvent.click(screen.getByTestId("save-dossier-btn")); // double-click guard

    await waitFor(() => expect(screen.getByTestId("save-dossier-btn")).toBeDisabled());
    expect(putCalls).toBe(1);
    expect(screen.getByRole("button", { name: /Eksportuj/i })).toBeDisabled();
    expect(screen.getByRole("tab", { name: /Zdjęcia/i })).toBeDisabled();

    resolveSave(
      new Response(
        JSON.stringify(
          makeDossierResponse({
            dossier: {
              ...makeDossierResponse().dossier,
              metadata: { ...makeDossierResponse().dossier.metadata, city: "Łódź" },
            },
          }),
        ),
        { status: 200 },
      ),
    );
    const dossierDlg = screen.getByRole("dialog", { name: /Dokumentacja i zdjęcia lokalu/i });
    await waitFor(() =>
      expect(within(dossierDlg).getByRole("status")).toHaveTextContent(/Zapisano kartę lokalu/i),
    );
    fireEvent.click(within(dossierDlg).getByRole("button", { name: "Zamknij" }));

    // Open ExportDialog -> XLSX -> 501 error renders inline inside open dialog (MEDIUM #3)
    fireEvent.click(screen.getByRole("button", { name: /Eksportuj/i }));
    fireEvent.change(screen.getByTestId("export-format-select"), { target: { value: "xlsx" } });
    fireEvent.click(screen.getByTestId("export-submit-btn"));
    const exportDlg = screen.getByRole("dialog", { name: /Eksport dokumentacji roboczej/i });
    await waitFor(() =>
      expect(within(exportDlg).getByRole("alert")).toHaveTextContent(/DOCS_DEPENDENCY_MISSING/),
    );
    expect(exportDlg).toBeInTheDocument();
  });
});
