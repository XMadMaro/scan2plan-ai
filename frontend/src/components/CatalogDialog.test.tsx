import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CatalogDialog } from "@/components/CatalogDialog";
import { NorthCompassRose, formatAngleInput } from "@/components/SiteContextTab";
import { GEOPORTAL_DISCLAIMER_PL } from "@/lib/labels";
import type {
  BuildingRecord,
  CatalogStats,
  InventoryFileIndex,
  SiteContextRecord,
  UnitRecord,
} from "@/types/api";

const SAMPLE_STATS: CatalogStats = {
  schema_version: "1.0",
  db_relative_path: "catalog/scan2plan.sqlite3",
  search_engine: "fts5",
  building_count: 1,
  unit_count: 1,
  inventory_file_count: 1,
  linked_inventory_file_count: 1,
  document_count: 0,
  photo_count: 0,
  site_context_count: 1,
  change_event_count: 0,
  last_reindexed_at_utc: "2026-12-28T01:00:00+00:00",
};

const SAMPLE_BUILDING: BuildingRecord = {
  building_id: "b1",
  name: "Kamienica Łódź",
  address: "ul. Piotrkowska 10",
  city: "Łódź",
  postal_code: null,
  year_built: null,
  floors_count: null,
  parcel_teryt_id: "141201_1.0001.6509",
  north_angle_deg: 357.954,
  notes: null,
  unit_count: 1,
  document_count: 0,
  context_count: 1,
  created_at_utc: "2026-12-28T01:00:00+00:00",
  updated_at_utc: "2026-12-28T01:00:00+00:00",
};

const SAMPLE_UNIT: UnitRecord = {
  unit_id: "u1",
  building_id: "b1",
  building_name: "Kamienica Łódź",
  label: "Lokal 4",
  unit_number: "4",
  floor_label: "1. piętro",
  project_id: "PRJ-1",
  tags: ["kamienica"],
  notes: null,
  inventory_file_count: 1,
  document_count: 0,
  photo_count: 0,
  context_count: 0,
  created_at_utc: "2026-12-28T01:00:00+00:00",
  updated_at_utc: "2026-12-28T01:00:00+00:00",
};

const SAMPLE_FILE: InventoryFileIndex = {
  relative_path: "salon.json",
  unit_id: "u1",
  project_id: "PRJ-1",
  name: "Salon",
  state: "observed",
  schema_version: "1.2",
  room_count: 2,
  geometric_floor_area_m2: 42.5,
  has_underlay: false,
  is_valid: true,
  sha256: "a".repeat(64),
  modified_at_utc: "2026-12-28T01:00:00+00:00",
  snapshot_count: 1,
  change_log_entry_count: 1,
  lineage_parent_path: null,
  latest_event_summary_pl: "Zapis",
  photo_count: 0,
  room_names: ["Salon", "Kuchnia"],
};

const SAMPLE_CONTEXT: SiteContextRecord = {
  context_id: "ctx_1",
  owner_kind: "building",
  owner_id: "b1",
  source_kind: "uldk",
  verification_status: "unverified",
  parcel_teryt_id: "141201_1.0001.6509",
  crs: "EPSG:2180",
  north_angle_deg: 357.954,
  bbox_epsg2180: [677009.5, 481558.9, 677082.7, 481627.2],
  bbox_wgs84: null,
  centroid_lat: 52.1,
  centroid_lon: 21.6,
  geometry_geojson_json: null,
  local_asset_path: null,
  sha256: null,
  attribution_pl: "GUGiK ULDK (publiczne dane)",
  disclaimer_pl: GEOPORTAL_DISCLAIMER_PL,
  fetched_at_utc: "2026-12-28T02:00:00+00:00",
  notes: null,
};

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("NorthCompassRose", () => {
  it("renders brak danych when north angle is null and rotates clockwise when defined", () => {
    const { rerender } = render(<NorthCompassRose northAngleDeg={null} />);
    expect(screen.getByText("brak danych")).toBeInTheDocument();

    rerender(<NorthCompassRose northAngleDeg={357.954} />);
    expect(screen.getByText("N: 357,95°")).toBeInTheDocument();
    const g = screen.getByTestId("north-compass-rose").querySelector("g[transform]");
    expect(g?.getAttribute("transform")).toBe("rotate(357.954 40 40)");
    expect(formatAngleInput(1e-7)).toBe("0,0000001");
    expect(formatAngleInput(359.9999)).toBe("359,9999");
  });
});

describe("CatalogDialog", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads catalog, preserves nulls on building create, searches, and opens linked file", async () => {
    const onOpenProject = vi.fn();
    const onOpenChange = vi.fn();
    const calls: Array<{ url: string; method: string; body?: unknown }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, method, body });

      if (url === "/api/catalog/stats") return jsonResp(SAMPLE_STATS);
      if (url === "/api/catalog/buildings" && method === "GET") return jsonResp([SAMPLE_BUILDING]);
      if (url === "/api/catalog/buildings" && method === "POST") {
        return jsonResp({ ...SAMPLE_BUILDING, building_id: "b2", name: body.name, city: body.city }, 201);
      }
      if (url.startsWith("/api/catalog/units")) return jsonResp([SAMPLE_UNIT]);
      if (url.startsWith("/api/catalog/inventory-files")) return jsonResp([SAMPLE_FILE]);
      if (url.startsWith("/api/catalog/photos")) return jsonResp([]);
      if (url.startsWith("/api/catalog/documents")) return jsonResp([]);
      if (url.startsWith("/api/catalog/search")) {
        return jsonResp({
          query: "lodz",
          engine: "fts5",
          total: 1,
          items: [
            {
              kind: "inventory_file",
              entity_id: "salon.json",
              title: "Salon (observed)",
              snippet: "PRJ-1 · salon.json",
              owner_label: "Lokal 4",
              linked_relative_path: "salon.json",
              unit_id: "u1",
              building_id: "b1",
              rank: -1,
            },
          ],
        });
      }
      return jsonResp({ error: { code: "NOT_FOUND", message: url } }, 404);
    });

    render(
      <CatalogDialog open={true} onOpenChange={onOpenChange} onOpenProject={onOpenProject} />,
    );

    await waitFor(() => expect(screen.getByText("Kamienica Łódź")).toBeInTheDocument());
    expect(screen.getByText("Rok: brak danych")).toBeInTheDocument();
    expect(screen.getByTitle("Silnik wyszukiwania lokalnego")).toHaveTextContent("FTS5");

    // Create building leaving year_built/floors_count blank -> sent as null
    fireEvent.click(screen.getByTestId("catalog-new-building-btn"));
    fireEvent.change(screen.getByTestId("building-name-input"), { target: { value: "Oficyna" } });
    fireEvent.change(screen.getByTestId("building-city-input"), { target: { value: "Kraków" } });
    fireEvent.click(screen.getByTestId("building-save-btn"));

    await waitFor(() => {
      const post = calls.find((c) => c.url === "/api/catalog/buildings" && c.method === "POST");
      expect(post?.body).toMatchObject({
        name: "Oficyna",
        city: "Kraków",
        year_built: null,
        floors_count: null,
        north_angle_deg: null,
      });
    });

    // Search Polish folded query & open linked file
    fireEvent.click(screen.getByRole("tab", { name: /Szukaj/i }));
    fireEvent.change(screen.getByTestId("catalog-search-input"), { target: { value: "lodz" } });
    fireEvent.click(screen.getByTestId("catalog-search-submit-btn"));

    await waitFor(() => expect(screen.getByText("Salon (observed)")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Otwórz plik" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(onOpenProject).toHaveBeenCalledWith("salon.json");
  });

  it("requires explicit force confirmation on 409 delete and displays cleanup_warnings", async () => {
    const deleteUrls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/catalog/stats") return jsonResp(SAMPLE_STATS);
      if (url === "/api/catalog/buildings" && method === "GET") return jsonResp([SAMPLE_BUILDING]);
      if (url.startsWith("/api/catalog/units")) return jsonResp([SAMPLE_UNIT]);
      if (url.startsWith("/api/catalog/inventory-files")) return jsonResp([SAMPLE_FILE]);
      if (url.startsWith("/api/catalog/photos")) return jsonResp([]);
      if (url.startsWith("/api/catalog/documents")) return jsonResp([]);
      if (url.startsWith("/api/catalog/buildings/b1") && method === "DELETE") {
        deleteUrls.push(url);
        if (url.endsWith("force=false")) {
          return jsonResp(
            { error: { code: "BUILDING_HAS_DEPENDENTS", message: "Budynek ma powiązane lokale." } },
            409,
          );
        }
        return jsonResp({
          deleted: true,
          building_id: "b1",
          cleanup_warnings: ["Nie udało się usunąć pliku dokumentu 'd1': Permission denied"],
        });
      }
      return jsonResp({}, 404);
    });

    render(<CatalogDialog open={true} onOpenChange={() => {}} onOpenProject={() => {}} />);
    await waitFor(() => expect(screen.getByText("Kamienica Łódź")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Usuń budynek Kamienica Łódź" }));
    await waitFor(() =>
      expect(screen.getByTestId("catalog-confirm-force-delete-btn")).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByTestId("catalog-confirm-force-delete-btn"));

    await waitFor(() =>
      expect(screen.getByTestId("catalog-cleanup-warnings")).toHaveTextContent("Permission denied"),
    );
    expect(deleteUrls).toEqual([
      "/api/catalog/buildings/b1?force=false",
      "/api/catalog/buildings/b1?force=true",
    ]);
  });

  it("keeps GUGiK network off by default, resets consent after 502, and parses Polish north angle", async () => {
    const patchBodies: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/catalog/stats") return jsonResp(SAMPLE_STATS);
      if (url === "/api/catalog/buildings") return jsonResp([SAMPLE_BUILDING]);
      if (url.startsWith("/api/catalog/units")) return jsonResp([SAMPLE_UNIT]);
      if (url.startsWith("/api/catalog/inventory-files")) return jsonResp([SAMPLE_FILE]);
      if (url.startsWith("/api/catalog/photos")) return jsonResp([]);
      if (url.startsWith("/api/catalog/documents")) return jsonResp([]);
      if (url.startsWith("/api/catalog/contexts") && method === "GET") {
        return jsonResp([SAMPLE_CONTEXT]);
      }
      if (url === "/api/catalog/contexts/fetch-uldk" && method === "POST") {
        return jsonResp(
          {
            error: {
              code: "NETWORK_TIMEOUT",
              message: "Usługa 'uldk.gugik.gov.pl' nie odpowiedziała w limicie 15 s.",
            },
          },
          502,
        );
      }
      if (url === "/api/catalog/contexts/ctx_1/north-angle" && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}"));
        patchBodies.push(body);
        return jsonResp({ ...SAMPLE_CONTEXT, north_angle_deg: body.north_angle_deg });
      }
      return jsonResp({}, 404);
    });

    render(<CatalogDialog open={true} onOpenChange={() => {}} onOpenProject={() => {}} />);
    await waitFor(() => expect(screen.getByText("Kamienica Łódź")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("tab", { name: /Kontekst działki/i }));
    await waitFor(() => expect(screen.getByText(GEOPORTAL_DISCLAIMER_PL)).toBeInTheDocument());
    expect(screen.getAllByText("Niezweryfikowane").length).toBeGreaterThanOrEqual(1);

    const checkbox = screen.getByTestId("ctx-allow-network-checkbox") as HTMLInputElement;
    const uldkBtn = screen.getByTestId("ctx-fetch-uldk-btn") as HTMLButtonElement;
    const orthoBtn = screen.getByTestId("ctx-fetch-ortho-btn") as HTMLButtonElement;
    expect(checkbox.checked).toBe(false);
    expect(uldkBtn.disabled).toBe(true);
    expect(orthoBtn.disabled).toBe(true);

    // Enable consent -> run ULDK -> server returns 502 NETWORK_TIMEOUT -> consent resets to false!
    fireEvent.click(checkbox);
    fireEvent.change(screen.getByLabelText("Identyfikator działki TERYT"), {
      target: { value: "141201_1.0001.6509" },
    });
    expect(uldkBtn.disabled).toBe(false);
    fireEvent.click(uldkBtn);

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("NETWORK_TIMEOUT"));
    expect(checkbox.checked).toBe(false);
    expect(uldkBtn.disabled).toBe(true);

    // Update north angle with Polish decimal comma
    const northInput = screen.getByLabelText("Kąt N [°]:");
    fireEvent.change(northInput, { target: { value: "12,5" } });
    fireEvent.click(screen.getByRole("button", { name: "Zapisz kąt" }));
    await waitFor(() => expect(patchBodies).toEqual([{ north_angle_deg: 12.5 }]));

    // Offline context import rejects disallowed .svg extension client-side
    const fileInput = screen.getByTestId("ctx-offline-file-input") as HTMLInputElement;
    const badFile = new File(["<svg/>"], "evil.svg", { type: "image/svg+xml" });
    fireEvent.change(fileInput, { target: { files: [badFile] } });
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Nieobsługiwany format pliku"),
    );

    // Rejects invalid suffix in orthoSizePx ("512abc")
    fireEvent.click(checkbox);
    fireEvent.change(screen.getByLabelText("Bbox min X"), { target: { value: "677000" } });
    fireEvent.change(screen.getByLabelText("Bbox min Y"), { target: { value: "481540" } });
    fireEvent.change(screen.getByLabelText("Bbox max X"), { target: { value: "677100" } });
    fireEvent.change(screen.getByLabelText("Bbox max Y"), { target: { value: "481640" } });
    fireEvent.change(screen.getByLabelText("Rozmiar obrazu w pikselach"), {
      target: { value: "512abc" },
    });
    fireEvent.click(orthoBtn);
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("liczbą całkowitą z zakresu 64–2048"),
    );
  });

  it("routes search results safely by kind (HIGH #1), keeps 'wszystkie' filter (MEDIUM #3), and formats 359.9999 losslessly", async () => {
    const contextUrls: string[] = [];
    const onOpenProject = vi.fn();

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url === "/api/catalog/stats") return jsonResp(SAMPLE_STATS);
      if (url === "/api/catalog/buildings") return jsonResp([SAMPLE_BUILDING]);
      if (url.startsWith("/api/catalog/units")) return jsonResp([SAMPLE_UNIT]);
      if (url.startsWith("/api/catalog/inventory-files")) return jsonResp([SAMPLE_FILE]);
      if (url.startsWith("/api/catalog/photos")) return jsonResp([]);
      if (url.startsWith("/api/catalog/documents")) return jsonResp([]);
      if (url.startsWith("/api/catalog/contexts")) {
        contextUrls.push(url);
        return jsonResp([{ ...SAMPLE_CONTEXT, north_angle_deg: 359.9999 }]);
      }
      if (url.startsWith("/api/catalog/search")) {
        return jsonResp({
          query: "test",
          engine: "fts5",
          total: 3,
          items: [
            {
              kind: "document",
              entity_id: "doc_1",
              title: "Protokół PDF",
              snippet: "documents/building/b1/abc.pdf",
              owner_label: "Kamienica Łódź",
              linked_relative_path: "documents/building/b1/abc.pdf",
              unit_id: null,
              building_id: "b1",
              rank: -1,
            },
            {
              kind: "site_context",
              entity_id: "ctx_1",
              title: "Działka 1",
              snippet: "context/ctx_1/orto.png",
              owner_label: "Kamienica Łódź",
              linked_relative_path: "context/ctx_1/orto.png",
              unit_id: null,
              building_id: "b1",
              rank: -0.9,
            },
            {
              kind: "inventory_file",
              entity_id: "salon.json",
              title: "Salon",
              snippet: "salon.json",
              owner_label: "Lokal 4",
              linked_relative_path: "salon.json",
              unit_id: "u1",
              building_id: "b1",
              rank: -0.8,
            },
          ],
        });
      }
      return jsonResp({}, 404);
    });

    render(<CatalogDialog open={true} onOpenChange={() => {}} onOpenProject={onOpenProject} />);
    await waitFor(() => expect(screen.getByText("Kamienica Łódź")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("tab", { name: /Szukaj/i }));
    fireEvent.change(screen.getByTestId("catalog-search-input"), { target: { value: "test" } });
    fireEvent.click(screen.getByTestId("catalog-search-submit-btn"));

    await waitFor(() => expect(screen.getByText("Protokół PDF")).toBeInTheDocument());
    // ONLY the inventory_file result gets "Otwórz plik" (never document or site_context!)
    expect(screen.getAllByRole("button", { name: "Otwórz plik" })).toHaveLength(1);
    const dlLink = screen.getByRole("link", { name: "Pobierz" });
    expect(dlLink).toHaveAttribute("href", "/api/catalog/documents/doc_1/file");
    expect(screen.getByRole("button", { name: "Kontekst" })).toBeInTheDocument();

    // Context tab: "wszystkie budynki" sends owner_kind=building without owner_id; 359.9999 never rounds to 360
    fireEvent.click(screen.getByRole("button", { name: "Kontekst" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Kąt N [°]:")).toHaveValue("359,9999"),
    );
    const ownerSelect = screen.getByLabelText("Wybrany obiekt (filtr i cel importu)") as HTMLSelectElement;
    expect(screen.getByRole("option", { name: "— wszystkie budynki —" })).toBeInTheDocument();
    fireEvent.change(ownerSelect, { target: { value: "" } });
    await waitFor(() =>
      expect(contextUrls.some((u) => u === "/api/catalog/contexts?owner_kind=building")).toBe(true),
    );
    expect(ownerSelect.value).toBe("");
    expect(onOpenProject).not.toHaveBeenCalled();
  });
});
