# TASK 002 – Architectural Geometry (v0.2)

**Status:** `REVIEW` (implementacja v0.2 ukończona + zamknięto wszystkie 19 uwag audytu QA oraz 3 uwagi brzegowe re-audytu; 82 testy zielone – gotowe do odbioru).

## 1. Cel etapu
Rozszerzenie deterministycznego rdzenia **Scan2Plan AI** z pojedynczego pomieszczenia (`v0.1`) do wielopomieszczeniowego modelu architektonicznego (`v0.2`) z pełną kompatybilnością wsteczną dla plików JSON `schema_version: "1.0"` i wszystkich 43 istniejących testów regresji.

```mermaid
flowchart LR
    JSON["apartment.json (v1.0 / v1.1)"] --> VAL["Pydantic + Validation\n(overlaps, walls, openings)"]
    TRI["Pomiary dalmierzem\n(opcjonalnie: boki + przekątne)"] -.-> JSON
    VAL --> GEOM["Deterministic Geometry\n(room_boundary, wall_face,\nwall_axis, wall_geometry)"]
    GEOM --> DXF["inventory.dxf\n(A-WALL, A-DOOR, A-WINDOW,\nA-DIMENSIONS, R2010 mm)"]
    GEOM --> SVG["inventory.svg\n(data-room-id, data-wall-id,\ndata-door-id, data-window-id)"]
    GEOM --> PDF["inventory.pdf\n(poglądowy lub skala\n1:20 / 1:50 / 1:100 + podziałka)"]
    VAL --> REP["validation.json"]
```

## 2. Architektura i założenia

### 2.1. Wiele pomieszczeń i fizyczne ściany o niezerowej grubości
- Akceptowane `schema_version`: `"1.0"` (pojedyncze pomieszczenie v0.1) oraz `"1.1"` (wiele pomieszczeń, `walls`, `openings`).
- Jawne rozróżnienie czterech pojęć:
  1. **`room_boundary`** (`Room.vertex_ids` + `BoundarySegment`): niezależny wewnętrzny obrys każdego pomieszczenia (np. Salon `x=0..4.0` i Kuchnia `x=4.15..7.15` rozdzielone ścianą `0.15 m`).
  2. **`wall_face`**: odcinek `BoundarySegment` będący licem ściany od strony konkretnego pomieszczenia.
  3. **`wall_geometry`**: fizyczny wielokąt ściany 2D (dla ściany między 2 pokojami rozpięty między parą lic `face_segment_ids` – obsługuje też krzywe/nierównoległe ściany starych kamienic; dla ściany zewnętrznej z podaną `thickness_m` odsunięty na zewnątrz pokoju; gdy `thickness_m is None` -> `None`, brak wymyślania grubości).
  4. **`wall_axis`**: linia środkowa między dwoma licami lub przesunięta o `thickness_m / 2` od lica zewnętrznego.
- Walidacje blokujące (`ERROR`):
  - `ROOM_OVERLAP`: nakładanie się powierzchni dwóch pomieszczeń (`intersection.area > AREA_EPSILON`).
  - `WALL_OVERLAPS_ROOM`: fizyczna ściana wchodzi w powierzchnię pomieszczenia.
  - `ZERO_GAP_FOR_THICK_WALL`: pokoje stykają się krawędzią bez przerwy przy zadeklarowanej `thickness_m > 0`.
  - `WALL_THICKNESS_MISMATCH`: niezgodność `wall.thickness_m` z rzeczywistą odległością między parą lic powyżej dopuszczalnej tolerancji.
  - `SHARED_INNER_BOUNDARY_COLLISION`: dwa pomieszczenia współdzielą tę samą krawędź wewnętrznego obrysu bez jawnego przejścia otwartego.

### 2.2. Otwory (drzwi, okna, przejścia) oraz powierzchnia ścian BRUTTO vs NETTO
- Model `Opening`: `id`, `opening_type` (`door`, `window`, `passage`), `segment_id`, `reference_vertex_id`, `distance_from_ref_m`, `width_m`, `height_m: float | None`, `sill_height_m: float | None`, `swing_direction` (domyślnie `unknown`), `connects_room_ids`, `source`, `status`, `uncertainty_m`.
- Walidacje blokujące (`ERROR`): `OPENING_OUT_OF_BOUNDS`, `OVERLAPPING_OPENINGS`, `OPENING_EXCEEDS_ROOM_HEIGHT`, `INVALID_OPENING_DIMENSION`.
- Brak `opening.height_m` -> `WARNING: MISSING_OPENING_HEIGHT`; zakaz podstawiania domyślnych wymiarów -> `openings_area_m2 = None` oraz `net_wall_surface_m2 = None`.
- Rozszerzenie `RoomMetrics` o `openings_area_m2` i `net_wall_surface_m2` oraz nowy model `ApartmentMetrics` (suma powierzchni geometrycznej nienakładających się pokoi, kubatura całkowita lub `None`, sumy ścian brutto i netto).

### 2.3. Eksport SVG, rozszerzony DXF oraz PDF w rzeczywistej skali
- **SVG (`src/scan2plan/svg_export.py`)**:
  - Prawidłowe odwrócenie osi Y (`svg_y = max_y - y`), zachowane proporcje, UTF-8.
  - Stabilne identyfikatory pod edytor v0.4: `data-room-id`, `data-wall-id`, `data-segment-id`, `data-vertex-id`, `data-door-id`, `data-window-id`.
  - Symbole drzwi/okien, wymiarowanie, etykiety w `label_point`, oznaczenie `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`, automatyczna weryfikacja `verify_svg()`.
- **DXF (`src/scan2plan/dxf_export.py`)**:
  - Obsługa wielu pomieszczeń, fizycznych ścian (gdy znana grubość, bez duplikacji pokrywających się krawędzi), warstw `A-DOOR`, `A-WINDOW`, `A-DIMENSIONS`, pełna weryfikacja `verify_dxf()` + `doc.audit()` (0 błędów).
- **PDF (`src/scan2plan/pdf_export.py`)**:
  - Tryb poglądowy (`scale=None`): etykieta `RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU`.
  - Tryb skalowany (`scale in {20, 50, 100}`, `paper in {"A4", "A3"}`): dokładne `1 m = (1000 / scale) mm` na stronie, podziałka liniowa (scale bar) do fizycznej weryfikacji wydruku, jawny błąd `PdfScaleOverflowError`, gdy rysunek nie mieści się na arkuszu (nigdy ciche przeskalowanie!).

### 2.4. Opcjonalny moduł triangulacji z dalmierza (`src/scan2plan/triangulation.py`)
- Czysta funkcja `reconstruct_polygon_from_measurements(side_lengths_m, diagonals)` przeliczająca pomiary z dalmierza (długości boków + `n - 3` przekątne) na współrzędne `(x, y)` bez założeń o kątach 90°.
- Kontrola nierówności trójkąta, obsługa nadmiarowej przekątnej kontrolnej (raport odchyłki domknięcia w mm) i polecenie CLI `triangulate`.

## 3. Zakres plików
- **Nowe**: `src/scan2plan/svg_export.py`, *(opcjonalnie)* `src/scan2plan/triangulation.py`, `examples/apartment_multi_room.json`, `tests/test_multi_room.py`, `tests/test_openings.py`, `tests/test_svg_and_scaled_pdf.py`, *(opcjonalnie)* `tests/test_triangulation.py`.
- **Modyfikowane**: `src/scan2plan/models.py`, `src/scan2plan/geometry.py`, `src/scan2plan/validation.py`, `src/scan2plan/dxf_export.py`, `src/scan2plan/pdf_export.py`, `src/scan2plan/cli.py`, `src/scan2plan/__init__.py`, `tests/fixtures/portable_geometry_cases.json`, `README.md`, `PROGRESS.md`, `ROADMAP.md`.
- **Poza zakresem**: import podkładów PDF/JPG/DXF (v0.3), FastAPI/React/edytor (v0.4), lokalne AI/audio (v0.5), DOCX/XLSX (v0.6), SQLite (v0.8), Rust/Wasm/IFC (v3.0).

## 4. Atomowe kroki realizacji (TDD `RED -> GREEN`)
1. [x] Zaktualizować `ROADMAP.md` (etap v0.2) i potwierdzić pełną regresję 43 testów v0.1.
2. [x] Rozszerzyć `models.py` o `Wall`, `Opening`, `OpeningType`, `SwingDirection`, `WallMetrics`, `ApartmentMetrics` oraz pola netto w `RoomMetrics`.
3. [x] Zaimplementować w `geometry.py` geometrię wielu pomieszczeń (`build_wall_geometry`, `calculate_wall_axis`, `calculate_room_openings_area`, `calculate_net_wall_surface`, `calculate_apartment_metrics`) + testy (`test_multi_room.py`, `test_openings.py`).
4. [x] Rozszerzyć `validation.py` o kontrole wielopomieszczeniowe, spójność grubości ścian i reguły otworów.
5. [x] *(Jeśli zatwierdzone)* Zaimplementować `triangulation.py` + `test_triangulation.py` + CLI `triangulate`.
6. [x] Zaimplementować `svg_export.py` (odwrócone Y, `data-*-id`, wymiary, symbole, `verify_svg()`).
7. [x] Rozszerzyć `dxf_export.py` (wiele pokoi, ściany fizyczne, `A-DOOR`, `A-WINDOW`, `A-DIMENSIONS`, `verify_dxf()`).
8. [x] Rozszerzyć `pdf_export.py` o skalę rzeczywistą (`1:20`/`1:50`/`1:100`, `A4`/`A3`, podziałka liniowa, `PdfScaleOverflowError`) i zweryfikować skalę matematycznie na operatorach wektorowych PDF.
9. [x] Rozszerzyć `cli.py` (`inspect` wielopomieszczeniowy, `export` z SVG + `--scale` / `--paper`).
10. [x] Utworzyć `examples/apartment_multi_room.json`, dodać testy `Hypothesis` dla v0.2, uruchomić pełny zestaw testów, wygenerować i zweryfikować pliki wynikowe (programowo + wizualnie `pdftoppm`), zaktualizować `README.md` i `PROGRESS.md`.
11. [x] Zamknąć wszystkie 19 uwag niezależnego audytu QA (`4 CRITICAL`, `6 HIGH`, `5 MEDIUM`, `4 LOW`) oraz 3 uwagi brzegowe re-audytu (`NEW-1..3`) w reżimie TDD `RED -> GREEN` (`tests/test_audit_fixes.py`).

## 5. Kryteria odbioru (Definition of Done)
- Wszystkie 43 testy regresji v0.1 oraz nowe testy v0.2 (`pytest` + `Hypothesis`) przechodzą.
- Brak nowych zewnętrznych zależności spoza obecnego stacku MVP (z zachowaniem pełnego trybu offline).
- Wygenerowane i zweryfikowane pliki dla mieszkania wielopomieszczeniowego (`inventory.dxf`, `inventory.svg`, `inventory.pdf` w skali 1:50, `validation.json`) wraz z kontrolą wizualną.
- `README.md` i `PROGRESS.md` zaktualizowane zgodnie ze stanem faktycznym.
