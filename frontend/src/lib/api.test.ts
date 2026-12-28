import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, SCAN2PLAN_CLIENT_HEADER, scan2planApi } from "@/lib/api";

describe("scan2planApi client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sends X-Scan2Plan-Client and Content-Type: application/json on mutating requests", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ projects: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await scan2planApi.previewEdit("sess_1", {
      operation: "resize_segment",
      segment_id: "seg_1",
      anchor_vertex_id: "v1",
      new_length_m: 4.5,
      expected_revision: 0,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/sessions/sess_1/preview");
    const headers = init?.headers as Record<string, string>;
    expect(headers["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);
    expect(headers["Content-Type"]).toBe("application/json");
  });

  it("maps structured backend error envelopes to ApiError with code and Polish message", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            code: "APPROVED_ELEMENT_PROTECTED",
            message: "Element jest zatwierdzony i chroniony przed zmianą.",
          },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      ),
    );

    await expect(
      scan2planApi.applyEdit("sess_1", { preview_id: "prev_1" }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      code: "APPROVED_ELEMENT_PROTECTED",
      message: "Element jest zatwierdzony i chroniony przed zmianą.",
    });
  });

  it("throws descriptive offline NETWORK_ERROR when fetch rejects", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(scan2planApi.getHealth()).rejects.toBeInstanceOf(ApiError);
    await expect(
      scan2planApi.exportArtifact("sess_1", {
        format: "pdf",
        scale: 50,
        paper: "A4",
        include_underlay: false,
      }),
    ).rejects.toMatchObject({ name: "ApiError", code: "NETWORK_ERROR" });
  });

  it("builds stable underlay image URL keyed by asset identity rather than revision", () => {
    const url = scan2planApi.underlayImageUrl("sess_1", "u1:plan.png");
    expect(url).toContain("/api/sessions/sess_1/underlay/image?k=");
    expect(url).toContain("u1%3Aplan.png");
  });

  it("sends PUT with CSRF headers for transcript edits and encodes AI session routes", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    await scan2planApi.updateTranscript("note_abc 1", "Poprawiony tekst");
    await scan2planApi.aiPropose("sess/1", { provider: "gemini", text: "Test 2,75 m" });
    await scan2planApi.transcribeRecording({ relative_path: "recordings/a.wav", provider: "gemini" });

    expect(fetchMock).toHaveBeenCalledTimes(3);
    const [putUrl, putInit] = fetchMock.mock.calls[0]!;
    expect(putUrl).toBe("/api/transcripts/note_abc%201");
    expect(putInit?.method).toBe("PUT");
    const putHeaders = putInit?.headers as Record<string, string>;
    expect(putHeaders["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);
    expect(putHeaders["Content-Type"]).toBe("application/json");
    expect(JSON.parse(String(putInit?.body))).toEqual({ text: "Poprawiony tekst" });

    const [aiUrl, aiInit] = fetchMock.mock.calls[1]!;
    expect(aiUrl).toBe("/api/sessions/sess%2F1/ai/propose");
    expect(aiInit?.method).toBe("POST");

    const [trUrl, trInit] = fetchMock.mock.calls[2]!;
    expect(trUrl).toBe("/api/transcripts/transcribe");
    expect(trInit?.method).toBe("POST");
  });

  it("calls recording/transcript listing, import, fetch, and aiPreviewProposal routes cleanly", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({}), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    await scan2planApi.listRecordings();
    await scan2planApi.importRecording({ filename: "a.wav", data_base64: "AAAA" });
    await scan2planApi.listTranscripts();
    await scan2planApi.getTranscript("note_abc 1");
    await scan2planApi.aiPreviewProposal("sess/1", {
      proposal: {
        proposal_id: "p1",
        source_transcript_id: "note_typed_1",
        expected_revision: 0,
        status: "rejected",
        value_origin: "user_statement",
        raw_source_excerpt: "test",
        referenced_element_id: null,
        proposed_operation: null,
        clarification_questions: [],
        issues: [{ code: "X", message_pl: "Powód", affected_element_id: null }],
        warnings: [],
      },
      text: "test",
    });

    expect(fetchMock.mock.calls.map(([u, i]) => `${i?.method ?? "GET"} ${String(u)}`)).toEqual([
      "GET /api/recordings",
      "POST /api/recordings/import",
      "GET /api/transcripts",
      "GET /api/transcripts/note_abc%201",
      "POST /api/sessions/sess%2F1/ai/preview",
    ]);
  });

  it("calls v0.6 dossier, photo, and export-docs routes with encoded IDs and CSRF headers", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).endsWith("/export-docs")) {
        return new Response(new Blob(["PK"], { type: "application/zip" }), {
          status: 200,
          headers: {
            "Content-Type": "application/zip",
            "Content-Disposition": 'attachment; filename="demo_dokumentacja.zip"',
          },
        });
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    await scan2planApi.getDossier("sess/1");
    await scan2planApi.updateDossier("sess/1", { city: "Gdańsk" });
    await scan2planApi.listPhotos("sess/1");
    await scan2planApi.uploadPhoto("sess/1", {
      filename: "salon.jpg",
      data_base64: "AAAA",
      linked_element_kind: "general",
      linked_element_id: null,
    });
    await scan2planApi.updatePhoto("sess/1", "ph 1", {
      caption: "Opis",
      linked_element_kind: "room",
      linked_element_id: "room_salon",
    });
    await scan2planApi.deletePhoto("sess/1", "ph 1");
    const exported = await scan2planApi.exportDocsArtifact("sess/1", {
      format: "zip",
      scale: 50,
      paper: "A4",
    });

    expect(exported.filename).toBe("demo_dokumentacja.zip");
    expect(scan2planApi.photoImageUrl("sess/1", "ph 1", "abc")).toBe(
      "/api/sessions/sess%2F1/photos/ph%201/image?k=abc",
    );
    expect(fetchMock.mock.calls.map(([u, i]) => `${i?.method ?? "GET"} ${String(u)}`)).toEqual([
      "GET /api/sessions/sess%2F1/dossier",
      "PUT /api/sessions/sess%2F1/dossier",
      "GET /api/sessions/sess%2F1/photos",
      "POST /api/sessions/sess%2F1/photos",
      "PUT /api/sessions/sess%2F1/photos/ph%201",
      "DELETE /api/sessions/sess%2F1/photos/ph%201",
      "POST /api/sessions/sess%2F1/export-docs",
    ]);
    const putHeaders = fetchMock.mock.calls[1]![1]?.headers as Record<string, string>;
    expect(putHeaders["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);
    expect(putHeaders["Content-Type"]).toBe("application/json");
    expect(JSON.parse(String(fetchMock.mock.calls[1]![1]?.body))).toEqual({
      metadata: { city: "Gdańsk" },
    });

    const uploadHeaders = fetchMock.mock.calls[3]![1]?.headers as Record<string, string>;
    expect(uploadHeaders["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);
    expect(uploadHeaders["Content-Type"]).toBe("application/json");

    const updatePhotoHeaders = fetchMock.mock.calls[4]![1]?.headers as Record<string, string>;
    expect(updatePhotoHeaders["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);
    expect(updatePhotoHeaders["Content-Type"]).toBe("application/json");

    const delHeaders = fetchMock.mock.calls[5]![1]?.headers as Record<string, string>;
    expect(delHeaders["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);

    const exportHeaders = fetchMock.mock.calls[6]![1]?.headers as Record<string, string>;
    expect(exportHeaders["X-Scan2Plan-Client"]).toBe(SCAN2PLAN_CLIENT_HEADER);
    expect(exportHeaders["Content-Type"]).toBe("application/json");
    expect(JSON.parse(String(fetchMock.mock.calls[6]![1]?.body))).toEqual({
      format: "zip",
      scale: 50,
      paper: "A4",
    });
  });

  it("handles export-docs filename edge cases (missing header, traversal, dot-dot) and 501 errors", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(new Blob(["%PDF-"]), { status: 200, headers: { "Content-Type": "application/pdf" } }),
      )
      .mockResolvedValueOnce(
        new Response(new Blob(["PK"]), {
          status: 200,
          headers: { "Content-Disposition": 'attachment; filename="../../safe.xlsx"' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(new Blob(["PK"]), {
          status: 200,
          headers: { "Content-Disposition": 'attachment; filename=".."' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "DOCS_DEPENDENCY_MISSING",
              message: "Zainstaluj grupę .[docs].",
            },
          }),
          { status: 501, headers: { "Content-Type": "application/json" } },
        ),
      );

    const r1 = await scan2planApi.exportDocsArtifact("s1", { format: "photos_pdf" });
    expect(r1.filename).toBe("scan2plan_export_dokumentacja_foto.pdf");

    const r2 = await scan2planApi.exportDocsArtifact("s1", { format: "xlsx" });
    expect(r2.filename).toBe("safe.xlsx");

    const r3 = await scan2planApi.exportDocsArtifact("s1", { format: "docx" });
    expect(r3.filename).toBe("scan2plan_export.docx");

    await expect(
      scan2planApi.exportDocsArtifact("s1", { format: "docx" }),
    ).rejects.toMatchObject({
      status: 501,
      code: "DOCS_DEPENDENCY_MISSING",
    });
  });

  it("supports PATCH and RFC 5987 UTF-8 filename decoding for catalog endpoints", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ building_id: "b1", name: "Test" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response("{}", {
          status: 200,
          headers: {
            "Content-Type": "application/json",
            "Content-Disposition":
              "attachment; filename=\"kopia.json\"; filename*=UTF-8''kopia_%C5%82%C3%B3d%C5%BA%0D%0A.json",
          },
        }),
      );

    await scan2planApi.catalogUpdateBuilding("b1", { name: "Test" });
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("PATCH");

    const backup = await scan2planApi.catalogExportBackup();
    expect(backup.filename).toBe("kopia_łódź.json");
  });
});
