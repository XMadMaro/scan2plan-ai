import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import { AssistantPanel, MAX_RECORDING_UPLOAD_BYTES } from "@/components/AssistantPanel";
import { makeSamplePreview, makeSampleSession } from "@/test/fixtures";
import type { EvaluatedProposalBatch, FieldNoteTranscript } from "@/types/api";

function makeSampleBatch(baseRevision = 0): EvaluatedProposalBatch {
  const preview = makeSamplePreview(true);
  const boundPreview = { ...preview, preview_id: "prev_ai_bound_1", base_revision: baseRevision };
  return {
    source_transcript_id: "note_typed_123",
    base_revision: baseRevision,
    extractor_name: "gemini",
    extractor_model: "gemini-3.5-flash-lite",
    assessments: [
      {
        proposal: {
          proposal_id: "prop_1",
          source_transcript_id: "note_typed_123",
          expected_revision: baseRevision,
          status: "ready_for_preview",
          value_origin: "user_statement",
          raw_source_excerpt: "Wysokość salonu wynosi 2,75 m.",
          referenced_element_id: "room_salon",
          proposed_operation: {
            operation: "update_room",
            room_id: "room_salon",
            height_m: 2.75,
            expected_revision: baseRevision,
          },
          clarification_questions: [],
          issues: [],
          warnings: ["Propozycja zastąpi istniejącą wartość."],
        },
        preview: boundPreview,
        can_apply: true,
      },
    ],
    historical_declarations: [
      {
        declaration_id: "hist_1",
        source_transcript_id: "note_typed_123",
        raw_source_excerpt: "W kuchni była kiedyś ścianka.",
        subject: "wall",
        referenced_element_id: null,
        source: "user_statement",
        status: "unverified",
        warnings: [],
      },
    ],
    clarification_questions: [
      {
        question_id: "q_1",
        text_pl: "Podaj szerokość drzwi w kuchni.",
        element_id: "room_kuchnia",
        missing_field: "width_m",
      },
    ],
    issues: [],
  };
}

describe("AssistantPanel & App human-in-the-loop AI workflow (TASK 005D)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("lazy-loads lists on tab open, never auto-applies, and applies bound AI preview only after confirmation", async () => {
    const baseSession = makeSampleSession();
    const batch = makeSampleBatch(0);
    const applyCalls: Array<Record<string, unknown>> = [];
    const fetchCalls: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      fetchCalls.push(`${method} ${url}`);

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
      if (url === "/api/recordings") {
        return new Response(JSON.stringify({ recordings: [] }), { status: 200 });
      }
      if (url === "/api/transcripts") {
        return new Response(JSON.stringify({ transcripts: [] }), { status: 200 });
      }
      if (url.endsWith("/ai/propose") && method === "POST") {
        return new Response(
          JSON.stringify({
            session_id: baseSession.session_id,
            base_revision: 0,
            batch,
            session_summary: baseSession.summary,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/apply") && method === "POST") {
        applyCalls.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
        return new Response(
          JSON.stringify({
            result: {
              apartment: baseSession.apartment,
              previous_revision: 0,
              new_revision: 1,
              preview: batch.assessments[0]!.preview,
              scene: { ...baseSession.scene, revision: 1 },
            },
            summary: { ...baseSession.summary, current_revision: 1, can_undo: true, is_dirty: true },
            history: [],
            redo_history: [],
            external_change_detected: false,
          }),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(<App />);
    await waitFor(() => expect(screen.getByRole("tab", { name: /Notatki \/ Asystent/i })).toBeInTheDocument());

    // Zero background AI/audio requests during initial boot
    expect(fetchCalls.some((c) => c.includes("/recordings") || c.includes("/transcripts"))).toBe(false);

    fireEvent.click(screen.getByRole("tab", { name: /Notatki \/ Asystent/i }));
    await waitFor(() => expect(fetchCalls).toContain("GET /api/recordings"));

    // Type note and explicitly click Generuj propozycje
    fireEvent.change(screen.getByTestId("assistant-note-input"), {
      target: { value: "Wysokość salonu wynosi 2,75 m. W kuchni była kiedyś ścianka." },
    });
    fireEvent.click(screen.getByTestId("ai-propose-btn"));

    await waitFor(() => expect(screen.getByTestId("proposal-card-prop_1")).toBeInTheDocument());
    expect(screen.getByText(/Podaj szerokość drzwi w kuchni/i)).toBeInTheDocument();
    expect(screen.getByText(/Stan historyczny/i)).toBeInTheDocument();
    expect(screen.getByText(/Nie zmienia bieżącej geometrii modelu/i)).toBeInTheDocument();
    expect(applyCalls).toHaveLength(0);

    // Click Podgląd na rzucie -> switches to preview tab, STILL no /apply
    fireEvent.click(screen.getByTestId("preview-proposal-prop_1"));
    await waitFor(() => expect(screen.getByTestId("apply-preview-btn")).toBeInTheDocument());
    expect(applyCalls).toHaveLength(0);

    // Explicit human approval calls /apply with the EXACT bound preview_id from AI batch
    fireEvent.click(screen.getByTestId("apply-preview-btn"));
    await waitFor(() => expect(applyCalls).toHaveLength(1));
    expect(applyCalls[0]?.preview_id).toBe("prev_ai_bound_1");
  });

  it("handles recording upload limit, cached transcribe, manual PUT edit guard, and Ollama model requirement", async () => {
    const sampleTranscript: FieldNoteTranscript = {
      transcript_id: "note_abcdef123456",
      text: "Otwór na pucek 13 cm.",
      origin: "audio",
      language: "pl",
      segments: [],
      source_file_sha256: "b".repeat(64),
      transcription_model: "gemini-transcribe-1",
      transcription_model_version: null,
    };
    let savedText = sampleTranscript.text;
    const putBodies: Array<{ text: string }> = [];
    const importBodies: Array<Record<string, unknown>> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();

      if (url === "/api/recordings") {
        return new Response(
          JSON.stringify({
            recordings: [
              {
                relative_path: "recordings/note.wav",
                filename: "note.wav",
                extension: ".wav",
                size_bytes: 2048,
                modified_at_utc: "2026-12-27T12:00:00Z",
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/transcripts") {
        return new Response(JSON.stringify({ transcripts: [] }), { status: 200 });
      }
      if (url === "/api/recordings/import" && method === "POST") {
        importBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
        return new Response(
          JSON.stringify({
            relative_path: "recordings/note.wav",
            transcript_id: sampleTranscript.transcript_id,
            duration_s: 12.4,
            origin: "audio",
            warnings: [],
            has_existing_transcript: true,
          }),
          { status: 200 },
        );
      }
      if (url === "/api/transcripts/transcribe" && method === "POST") {
        return new Response(
          JSON.stringify({
            transcript: sampleTranscript,
            relative_path: "transcripts/note_abcdef123456.json",
            cached: true,
            duration_s: 12.4,
            warnings: [],
          }),
          { status: 200 },
        );
      }
      if (url === `/api/transcripts/${sampleTranscript.transcript_id}` && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { text: string };
        putBodies.push(body);
        savedText = body.text;
        return new Response(JSON.stringify({ ...sampleTranscript, text: savedText }), {
          status: 200,
        });
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    const onNotice = vi.fn();
    render(
      <AssistantPanel
        visible={true}
        sessionId="sess_1"
        currentRevision={0}
        modelIsValid={true}
        selectedElementId={null}
        appBusy={false}
        batch={null}
        dismissedProposalIds={[]}
        onBatchChange={vi.fn()}
        onDismissProposal={vi.fn()}
        onRestoreProposal={vi.fn()}
        onPreviewProposal={vi.fn()}
        onJumpToElementId={vi.fn()}
        onNotice={onNotice}
      />,
    );

    // Switch to recording mode and test >50 MB client-side guard
    fireEvent.click(screen.getByRole("button", { name: /^Nagranie$/i }));
    await waitFor(() => expect(screen.getByTestId("transcribe-btn")).not.toBeDisabled());

    const bigFile = new File(["x"], "huge.mp4", { type: "video/mp4" });
    Object.defineProperty(bigFile, "size", { value: MAX_RECORDING_UPLOAD_BYTES + 1 });
    fireEvent.change(screen.getByTestId("recording-file-input"), { target: { files: [bigFile] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/przekracza limit 50 MB/i);
    expect(importBodies).toHaveLength(0);

    // Valid small file upload strips data: prefix
    const smallFile = new File(["abc"], "small.wav", { type: "audio/wav" });
    fireEvent.change(screen.getByTestId("recording-file-input"), { target: { files: [smallFile] } });
    await waitFor(() => expect(importBodies).toHaveLength(1));
    expect(String(importBodies[0]?.data_base64)).not.toContain("data:");

    // Cached transcribe loads editable transcript
    fireEvent.click(screen.getByTestId("transcribe-btn"));
    await waitFor(() => expect(screen.getByTestId("transcript-edit-input")).toBeInTheDocument());
    expect(onNotice).toHaveBeenCalledWith("success", expect.stringMatching(/cache/i));

    // Manual edit disables Generuj propozycje until saved via PUT
    fireEvent.change(screen.getByTestId("transcript-edit-input"), {
      target: { value: "Otwór na półcegły 13 cm." },
    });
    expect(screen.getByTestId("ai-propose-btn")).toBeDisabled();
    fireEvent.click(screen.getByTestId("save-transcript-btn"));
    await waitFor(() => expect(putBodies).toEqual([{ text: "Otwór na półcegły 13 cm." }]));
    expect(screen.getByTestId("ai-propose-btn")).not.toBeDisabled();

    // Switching to Ollama requires model name
    fireEvent.change(screen.getByTestId("assistant-provider-select"), {
      target: { value: "ollama" },
    });
    expect(screen.getByTestId("ai-propose-btn")).toBeDisabled();
    fireEvent.change(screen.getByTestId("assistant-model-input"), {
      target: { value: "qwen2.5:7b" },
    });
    expect(screen.getByTestId("ai-propose-btn")).not.toBeDisabled();
  });

  it("blocks stale batch preview, supports dismiss/restore, and blocks invalid models", () => {
    const batch = makeSampleBatch(0);
    const onDismiss = vi.fn();
    const onRestore = vi.fn();

    const { rerender } = render(
      <AssistantPanel
        visible={true}
        sessionId="sess_1"
        currentRevision={2}
        modelIsValid={true}
        selectedElementId={null}
        appBusy={false}
        batch={batch}
        dismissedProposalIds={[]}
        onBatchChange={vi.fn()}
        onDismissProposal={onDismiss}
        onRestoreProposal={onRestore}
        onPreviewProposal={vi.fn()}
        onJumpToElementId={vi.fn()}
        onNotice={vi.fn()}
      />,
    );

    expect(screen.getByText(/Nieaktualna rewizja \(bieżąca r2\)/i)).toBeInTheDocument();
    expect(screen.getByTestId("preview-proposal-prop_1")).toBeDisabled();
    fireEvent.click(screen.getByTestId("dismiss-proposal-prop_1"));
    expect(onDismiss).toHaveBeenCalledWith("prop_1");

    rerender(
      <AssistantPanel
        visible={true}
        sessionId="sess_1"
        currentRevision={2}
        modelIsValid={false}
        selectedElementId={null}
        appBusy={false}
        batch={batch}
        dismissedProposalIds={["prop_1"]}
        onBatchChange={vi.fn()}
        onDismissProposal={onDismiss}
        onRestoreProposal={onRestore}
        onPreviewProposal={vi.fn()}
        onJumpToElementId={vi.fn()}
        onNotice={vi.fn()}
      />,
    );

    expect(screen.getByText(/Model ma błędy walidacji/i)).toBeInTheDocument();
    expect(screen.getByTestId("ai-propose-btn")).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /Przywróć/i }));
    expect(onRestore).toHaveBeenCalledWith("prop_1");
  });

  it("isolates Ollama model from Gemini transcribe, rejects 0 B files, protects dirty transcripts, and surfaces 401 errors", async () => {
    const sampleTranscript: FieldNoteTranscript = {
      transcript_id: "note_abcdef123456",
      text: "Otwór 90 cm.",
      origin: "audio",
      language: "pl",
      segments: [],
      source_file_sha256: "c".repeat(64),
      transcription_model: "gemini-transcribe-1",
      transcription_model_version: null,
    };
    const transcribeBodies: Array<Record<string, unknown>> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/recordings") {
        return new Response(
          JSON.stringify({
            recordings: [
              {
                relative_path: "recordings/note.wav",
                filename: "note.wav",
                extension: ".wav",
                size_bytes: 1024,
                modified_at_utc: "2026-12-27T12:00:00Z",
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/transcripts") {
        return new Response(
          JSON.stringify({
            transcripts: [
              {
                transcript_id: sampleTranscript.transcript_id,
                relative_path: "transcripts/note_abcdef123456.json",
                origin: "audio",
                language: "pl",
                preview_text: sampleTranscript.text,
                size_bytes: 200,
                modified_at_utc: "2026-12-27T12:00:00Z",
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url === `/api/transcripts/${sampleTranscript.transcript_id}` && method === "GET") {
        return new Response(JSON.stringify(sampleTranscript), { status: 200 });
      }
      if (url === "/api/transcripts/transcribe" && method === "POST") {
        transcribeBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
        return new Response(
          JSON.stringify({
            error: {
              code: "GEMINI_KEY_ERROR",
              message: "Brak poprawnego klucza GEMINI_API_KEY.",
            },
          }),
          { status: 401 },
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(
      <AssistantPanel
        visible={true}
        sessionId="sess_1"
        currentRevision={0}
        modelIsValid={true}
        selectedElementId={null}
        appBusy={false}
        batch={null}
        dismissedProposalIds={[]}
        onBatchChange={vi.fn()}
        onDismissProposal={vi.fn()}
        onRestoreProposal={vi.fn()}
        onPreviewProposal={vi.fn()}
        onJumpToElementId={vi.fn()}
        onNotice={vi.fn()}
      />,
    );

    // Choose Ollama and type local model name -> must NOT leak into Gemini transcribe!
    fireEvent.change(screen.getByTestId("assistant-provider-select"), {
      target: { value: "ollama" },
    });
    fireEvent.change(screen.getByTestId("assistant-model-input"), {
      target: { value: "qwen2.5:7b" },
    });

    fireEvent.click(screen.getByRole("button", { name: /^Nagranie$/i }));
    await waitFor(() => expect(screen.getByTestId("transcribe-btn")).not.toBeDisabled());

    // 0 B upload rejected client-side
    const emptyFile = new File([], "empty.wav", { type: "audio/wav" });
    fireEvent.change(screen.getByTestId("recording-file-input"), { target: { files: [emptyFile] } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/pusty \(0 B\)/i);

    // Transcribe calls Gemini with model: null (NOT qwen2.5:7b) and displays 401 error
    fireEvent.click(screen.getByTestId("transcribe-btn"));
    await waitFor(() => expect(transcribeBodies).toHaveLength(1));
    expect(transcribeBodies[0]?.model).toBeNull();
    expect(await screen.findByRole("alert")).toHaveTextContent(/GEMINI_KEY_ERROR/);

    // Load transcript, edit it -> load button must be disabled until reverted or saved
    fireEvent.click(screen.getByRole("button", { name: /^Transkrypcje$/i }));
    await waitFor(() => expect(screen.getByTestId("load-transcript-btn")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("load-transcript-btn"));
    await waitFor(() => expect(screen.getByTestId("transcript-edit-input")).toBeInTheDocument());

    fireEvent.change(screen.getByTestId("transcript-edit-input"), {
      target: { value: "Nie zapisany tekst" },
    });
    expect(screen.getByTestId("load-transcript-btn")).toBeDisabled();
    fireEvent.click(screen.getByTestId("revert-transcript-btn"));
    expect(screen.getByTestId("load-transcript-btn")).not.toBeDisabled();
    expect(screen.getByTestId("transcript-edit-input")).toHaveValue("Otwór 90 cm.");
  });

  it("clears active AI preview on dismiss and preserves note draft when bottom dock toggles", async () => {
    const baseSession = makeSampleSession();
    const batch = makeSampleBatch(0);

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
      if (url === "/api/recordings") {
        return new Response(JSON.stringify({ recordings: [] }), { status: 200 });
      }
      if (url === "/api/transcripts") {
        return new Response(JSON.stringify({ transcripts: [] }), { status: 200 });
      }
      if (url.endsWith("/ai/propose") && method === "POST") {
        return new Response(
          JSON.stringify({
            session_id: baseSession.session_id,
            base_revision: 0,
            batch,
            session_summary: baseSession.summary,
          }),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    render(<App />);
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: /Notatki \/ Asystent/i })).toBeInTheDocument(),
    );

    fireEvent.click(screen.getByRole("tab", { name: /Notatki \/ Asystent/i }));
    const noteInput = screen.getByTestId("assistant-note-input");
    fireEvent.change(noteInput, { target: { value: "Wysokość salonu wynosi 2,75 m." } });

    // Collapsing and reopening bottom dock must preserve typed note draft
    const toggleBottom = screen.getByRole("button", { name: "Przełącz panel dolny" });
    fireEvent.click(toggleBottom);
    fireEvent.click(toggleBottom);
    expect(screen.getByTestId("assistant-note-input")).toHaveValue("Wysokość salonu wynosi 2,75 m.");

    fireEvent.click(screen.getByTestId("ai-propose-btn"));
    await waitFor(() => expect(screen.getByTestId("preview-proposal-prop_1")).toBeInTheDocument());

    // Open preview -> switch back to assistant -> dismiss proposal -> preview MUST be cleared
    fireEvent.click(screen.getByTestId("preview-proposal-prop_1"));
    await waitFor(() => expect(screen.getByTestId("apply-preview-btn")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("tab", { name: /Notatki \/ Asystent/i }));
    fireEvent.click(screen.getByTestId("dismiss-proposal-prop_1"));

    fireEvent.click(screen.getByRole("tab", { name: /Podgląd zmian/i }));
    expect(screen.queryByTestId("apply-preview-btn")).not.toBeInTheDocument();
  });
});
