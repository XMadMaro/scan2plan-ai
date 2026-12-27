# PROGRESS.md – Scan2Plan AI

- **Aktualna wersja**: v0.4 – Interactive Editor (`ZATWIERDZONY`, `__version__="0.4.0"` — podetapy **004A–004D** ukończone i odebrane przez użytkownika)
- **Aktualne zadanie**: `tasks/005-audio-and-ai.md` (v0.5 – Audio and AI) — **005A i 005B `ZATWIERDZONY`**, **005C `W TOKU`**, 005D nierozpoczęte
- **Status 005A i 005B**: `ZATWIERDZONY` (decyzja użytkownika 2026-12-27 po live testach: `gemini-3.5-flash-lite` `19/20 PASS`, `0 FAIL`, `0` wycieków wymyślonych wymiarów + `gemini-transcribe-1` na prawdziwym nagraniu `113,4 s` / `2,12 s` / `6/6` liczb zgodnych z dalmierzem; niezależny audyt/re-audyt `f19360f`: 9/9 uwag do kodu zamknięte; `742+ pytest` + `271` testów AI po `e557482`; lokalny Ollama i nagranie 8–10 min pozostają opcjonalne)
- **Status v0.4**: ZATWIERDZONY (v0.4.0 — **`157 pytest` + `24 Vitest` + `tsc -b` + `vite build`** zielone; niezależne audyty/re-audyty read-only **004A `12/12`, 004B `17/17 + 2/2`, 004C `12/12 + #N1/#N2`, 004D `11/11 + 9/9` CLOSED**; przeglądarka live `0 błędów`)

## Wykonane funkcje
- **v0.1 – Geometry Core** (`schema_version="1.0"`, w pełni zachowana kompatybilność wsteczna i wszystkie 43 testy regresji).
- **Wiele pomieszczeń i fizyczne ściany** (`src/scan2plan/models.py`, `geometry.py`, `validation.py`):
  - Nowe modele `Wall`, `WallMetrics`, `ApartmentMetrics` w `schema_version="1.1"`.
  - Jawne rozróżnienie `room_boundary`, `wall_face`, `wall_axis`, `wall_geometry`.
  - Obsługa wspólnych ścian 2-licowych (w tym nierównoległych/zwężających się i o różnych długościach w strefie pokrycia, z odrzuceniem rozłącznych lic `DISJOINT_WALL_FACES`) i 1-licowych ścian zewnętrznych (z zakazem wymyślania grubości przy `thickness_m=None`).
  - Kontrole topologiczne `ERROR`: `ROOM_OVERLAP`, `SHARED_INNER_BOUNDARY_COLLISION`, `ZERO_GAP_FOR_THICK_WALL`, `WALL_THICKNESS_MISMATCH`, `WALL_OVERLAPS_ROOM`, `SAME_ROOM_SHARED_WALL`, `DISJOINT_WALL_FACES`, `WALL_ON_UNUSED_SEGMENT`, `INCOMPLETE_WALL_AXIS`, `UNSUPPORTED_SCHEMA_FEATURE`.
- **Otwory i powierzchnia ścian brutto/netto**:
  - Modele `Opening`, `OpeningType` (`door`, `window`, `passage`), `SwingDirection` (geometrycznie niezmiennicza konwencja `inward_left`/`inward_right`/`outward_left`/`outward_right` niezależna od `reference_vertex_id`).
  - Jedno fizyczne `Opening` na wspólnej ścianie 2-licowej odejmuje się automatycznie od obu pomieszczeń bez podwójnego liczenia otworu w metrykach lokalu, z przecięciem na wylot obu lic w DXF/SVG/PDF i walidacją rzutowania na przeciwległe lico (`OPENING_OUT_OF_BOUNDS_OPPOSITE_FACE`).
  - Wyznaczanie współrzędnych 2D otworów, normalnej do wnętrza pokoju, powierzchni otworów i powierzchni ścian netto (przy braku `height_m` otworu `net_wall_surface_m2=None` + `WARNING: MISSING_OPENING_HEIGHT`).
  - Walidacje `ERROR`: `OPENING_OUT_OF_BOUNDS`, `OPENING_OUT_OF_BOUNDS_OPPOSITE_FACE`, `OVERLAPPING_OPENINGS` (pełny sweep-line), `OPENING_EXCEEDS_ROOM_HEIGHT`, `INVALID_OPENING_REFERENCE`, `INVALID_OPENING_DIMENSION`, `OPENING_WALL_MISMATCH`, `OPENING_ON_UNUSED_SEGMENT`.
- **Moduł triangulacji z dalmierza** (`src/scan2plan/triangulation.py` + CLI `triangulate`):
  - Deterministyczna rekonstrukcja współrzędnych `(x, y)` z długości boków i przekątnych (w tym pokoje wklęsłe jak L/dart dzięki jawnym `triangle_orientations` lub automatycznej dezambiguacji przekątnymi kontrolnymi `check_diagonals`), bez założeń o kątach 90°.
  - Kontrola nierówności trójkąta, walidacja `height_m` i pełna kontrola `validate_apartment()` przed zapisem; przy przekroczeniu tolerancji cross-check lub niezweryfikowanej wypukłości status `UNVERIFIED` zamiast `MEASURED`.
- **Eksport wektorowy SVG** (`src/scan2plan/svg_export.py`):
  - Odwrócenie osi Y, warstwy `rooms`/`walls`/`segments`/`openings`/`dimensions`/`labels`/`vertices`, stabilne atrybuty `data-room-id`, `data-wall-id`, `data-segment-id`, `data-vertex-id`, `data-door-id`, `data-window-id`, `data-opening-id` (w tym `passage`), uwzględnienie skrzydeł otwieranych na zewnątrz w `viewBox`, weryfikacja `verify_svg()`.
- **Rozszerzony DXF** (`src/scan2plan/dxf_export.py`):
  - Wiele pomieszczeń, niepokrywające się krawędzie fizycznych ścian, symbole drzwi/okien/przejść (`PASSAGE` na `A-DOOR`), ościeża przeciwległe na ścianach 2-licowych i wymiarowanie na `A-DIMENSIONS`, pełna weryfikacja `verify_dxf()` + `doc.audit()`.
- **Skalowany PDF (1:20 / 1:50 / 1:100)** (`src/scan2plan/pdf_export.py`):
  - Tryb poglądowy (`preview`) i tryb rzeczywistej skali (`A4`/`A3`, auto-orientacja portrait/landscape, graficzna podziałka liniowa bez kolizji z tabelą, paginacja tabeli zestawienia na str. 2+ dla dużej liczby pomieszczeń, jawny błąd `PdfScaleOverflowError` przy przepełnieniu arkusza).
  - Matematyczna weryfikacja długości wektorów w strumieniu PDF (`4.0 m -> 80.00 mm` przy 1:50), kontrola marginesów tekstu (`cm × tm`) oraz weryfikacja wizualna `pdftoppm`.
- **Transakcyjny CLI `export` i prezentacja liczb** (`src/scan2plan/cli.py`, `geometry.py`):
  - Atomowy staging katalogu tymczasowego w `output_dir` chroniący istniejące pliki przy błędach eksportu (np. `PdfScaleOverflowError`).
  - Spójne polskie zaokrąglanie prezentacyjne `Decimal` `ROUND_HALF_UP` z normalizacją szumu IEEE-754 (`35,82 + 32,44 = 68,26 m²`) oraz niemutowalne mapy metryk (`MappingProxyType`).

- **Import archiwalnych podkładów i wektoryzacja (v0.3, `schema_version="1.2"`)**:
  - `src/scan2plan/underlay_import.py`: import tylko do odczytu (`PDF`, `JPG`, `PNG`, `DXF`) z SHA-256 oryginału, korekcją EXIF, limitem pikseli przeciw bombom dekompresyjnym, rasteryzacją stron PDF przez `pdftoppm` (z fallbackiem ekstrakcji osadzonego obrazu i jawnym błędem na Windows przy braku `pdftoppm`) oraz blokadą DWG.
  - `src/scan2plan/dxf_import.py`: odczyt `$INSUNITS`, warstw, ekstrakcja odcinków `LINE`/`LWPOLYLINE`/`POLYLINE`, raportowanie nieobsługiwanych encji (`CIRCLE`/`ARC`/`INSERT` itp.) i zakaz zgadywania jednostek przy `$INSUNITS=0`.
  - `src/scan2plan/calibration.py`: deterministyczne izotropowe podobieństwo 2D (`underlay_to_model` / `model_to_underlay`) z inwersją osi Y dla obrazów/PDF, kalibracją 2-punktową, opcjonalnym obrotem, pomiarami kontrolnymi (`CROSS_CHECKED` tylko przy pomiarach w tolerancji bez anizotropii) oraz detekcją skurczu osi X/Y (`CALIBRATION_ANISOTROPY_SUSPECTED`, bez fałszywego alarmu dla błędu skali bazowej).
  - `src/scan2plan/vectorization.py`: przekształcenie deklaratywnej specyfikacji JSON do `Apartment` (`schema_version="1.2"`, domyślnie `state="archival"`), źródło wyliczane z formatu podkładu, wszystkie zwektoryzowane elementy jawnie oznaczone jako `UNVERIFIED`.
  - `src/scan2plan/svg_export.py`: `export_underlay_overlay_svg()` oraz `export --with-underlay` z dokładną transformacją `matrix(...)` dla podkładu rastrowego (osadzanego offline jako `data:image/png;base64,`), wektorami DXF, linią kalibracji `A–B`, pomiarami kontrolnymi (zielony/czerwony) i twardym błędem `FileNotFoundError` przy braku pliku podkładu.
  - `src/scan2plan/validation.py`: kompatybilność wsteczna (`UNSUPPORTED_SCHEMA_FEATURE` dla `underlay` w `1.0`/`1.1`) i walidacja spójności `UnderlayReference` (`INVALID_UNDERLAY_HASH`, `INVALID_CALIBRATION`, `INVALID_CALIBRATION_STATUS`, `CALIBRATION_DISCREPANCY`, `CALIBRATION_ANISOTROPY_SUSPECTED`).
  - `src/scan2plan/cli.py`: nowe polecenia `import-underlay`, `calibrate`, `vectorize` oraz flaga `--with-underlay` w `export`.
- **Deterministyczny silnik edycji i zarządzanie rewizjami (v0.4 – TASK 004A)**:
  - `src/scan2plan/edit_operations.py`: 11 typowanych kontraktów operacji Pydantic v2 (discriminated union po `operation`) z twardą blokadą `NaN`/`Infinity`/`bool` oraz DTO `EditImpactPreview` i `EditApplyResult`: `move_vertex`, `resize_segment`, `move_coupled_wall_end`, `translate_wall_rigid`, `update_room`, `update_segment`, `update_wall`, `add_opening`, `update_opening`, `delete_opening`, `set_verification_status`.
  - `src/scan2plan/editor.py`: czyste `preview_operation` / `apply_operation` bez mutacji wejścia; bezpośrednia i pośrednia ochrona `APPROVED` (w tym przeciwległych lic ścian 2-licowych z otworami przelotowymi); odblokowanie wyłącznie przez `set_verification_status`; odmowa dla niejednoznacznych ścian klinowych/overhanging i zniekształceń węzła T (`COUPLED_OTHER_WALL_DISTORTION`); degradacja przeliczonych odcinków/ścian z `MEASURED`/`CROSS_CHECKED` do `UNVERIFIED` bez nadpisywania `source`; blokada oznaczania `height_m=None` jako `MEASURED`/`CROSS_CHECKED`/`APPROVED`; ostrzeżenia konstrukcyjne dla `LOAD_BEARING`/`UNKNOWN`.
  - `src/scan2plan/edit_history.py`: `EditSession` w pamięci z niemutowalnymi snapshotami `Apartment` (bez duplikowania bajtów obrazów podkładu), monotonicznym `current_revision` rosnącym również przy `Undo`/`Redo`, unieważnianiem starych `preview_id`, śledzeniem `is_dirty` i `mark_saved()`, ograniczonym `max_history` oraz propagacją `underlay_base_dir`/`allowed_root`.
  - `src/scan2plan/scene.py`: typowany `SceneDTO` (`svg_y_down`, pojedyncza inwersja osi Y udokumentowana w `SceneTransformParams`), bezpieczny fallback dla `allow_invalid=True` bez liczenia metryk dla nieprawidłowych wielokątów; współdzielone funkcje renderowania wyodrębnione z `svg_export.py` (zero duplikacji, zero wycieków Shapely).
- **Lokalny backend FastAPI i izolacja `--workspace` (v0.4 – TASK 004B)**:
  - `src/scan2plan/workspace.py`: `WorkspaceStore` i `ProjectSummary` z pełnym zamknięciem operacji plikowych i podkładów w `--workspace`, blokadą `..`, URL zewnętrznych, napędów Windows, znaków sterujących, pętli i ucieczek symlinków (w tym `RuntimeError` w Python 3.12), limitu 20 MB, zapisem atomowym (`tmp -> fsync -> os.replace`), ochroną przed nadpisaniem (`FILE_ALREADY_EXISTS`) i wykrywaniem zmian zewnętrznych (`EXTERNAL_FILE_CONFLICT`).
  - `src/scan2plan/api.py`: `create_app()` z 16 endpointami `/api/*` (`health`, lista/tworzenie projektów, otwieranie/odczyt/zamykanie sesji, `scene`, `metrics`, `validation`, `preview`, `apply` z wymaganym `preview_id` lub `expected_revision`, `undo`, `redo`, `save`, `save-as`, `export` DXF/PDF/SVG/JSON, `underlay/image` z bezpieczną konwersją CMYK/EXIF i ochroną `MAX_UNDERLAY_PIXELS`) oraz opcjonalnym bezpiecznym serwowaniem zbudowanego SPA (`--frontend-dist`, z blokadą symlinków).
  - Twarde zabezpieczenia lokalne w `_LocalSecurityMiddleware` + `CORSMiddleware`: ścisła walidacja loopback `Host` (ochrona przed DNS rebinding), zakaz wildcard CORS i `userinfo`, ścisła kontrola `Origin` (`allow_path=False`), `Referer` (`allow_path=True`) i `Sec-Fetch-Site` na całym `/api/*`, nagłówek `Cross-Origin-Resource-Policy: same-site`, wymóg ścisłego `Content-Type: application/json` lub `X-Scan2Plan-Client` na metodach zapisujących, sanitacja błędów walidacji bez HTTP 500 i bez wycieków ścieżek systemu plików, walidacja `NaN`/`Infinity`/`bool` także po koercji stringów w `CreateProjectRequest`.
  - `src/scan2plan/cli.py`: polecenie `python -m scan2plan serve --workspace <dir> --port 8000` (domyślny bind `127.0.0.1`, dopuszczalne wyłącznie `127.0.0.1`/`localhost`/`::1`, leniwy import `[web]` bez obciążania rdzenia).
  - `src/scan2plan/svg_export.py`: obsługa `resolved_underlay_path` dla podkładów w podkatalogach, blokada bomb pikseli `MAX_UNDERLAY_PIXELS` oraz konwersja CMYK/niestandardowych trybów obrazu do `RGB` przy osadzaniu PNG.
- **Interaktywny edytor SVG / UI (v0.4 – TASK 004C)**:
  - `frontend/`: React 19, TypeScript (`strict`), Vite 6, Tailwind CSS v4 (`@tailwindcss/vite`), `lucide-react`, lokalne prymitywy w konwencji shadcn/ui (`button`, `input`, `select`, `badge`, `switch`, `slider`, `tabs`, `dialog`), `frontend/package-lock.json`; zero zasobów CDN / fontów sieciowych w runtime (100% offline po `vite build`).
  - `frontend/src/types/api.ts`, `lib/api.ts`, `lib/numbers.ts`, `lib/labels.ts`: kontrakty 1:1 z `SceneDTO` i 11 operacjami `EditOperation`, klient HTTP z `X-Scan2Plan-Client: local-editor`, obsługą błędów sieci również w `exportArtifact`, kompletem 12 wartości `MeasurementSource`, precyzyjnym parserem `,`/`.` (bez mieszanych separatorów, tabów, `NaN`/`Infinity`) oraz zaokrąglaniem `formatPlNumber` (`-0,005 → -0,01`).
  - `frontend/src/components/ViewportSvg.tsx`: natywny `<svg>` ze stabilnymi `data-room-id`, `data-wall-id`, `data-segment-id`, `data-vertex-id`, `data-opening-id`, `data-door-id`, `data-window-id`, pojedynczą inwersją osi Y (`svg_y_down`), zoomem względem kursora, przesuwaniem (pan), `F` (fit-to-view), siatką metryczną z `scene.transform`, podkładem archiwalnym (`?k=...`, wykluczenie PDF bez PNG, reset błędu przy przełączeniu warstwy), trybem wskazywania narożnika-kotwicy oraz wyrównaną afinicznie (`previewAlignment`) nakładką `proposed_scene` (0,00 px rozjazdu).
  - `TopBar.tsx`, `LeftSidebar.tsx`, `PropertiesPanel.tsx`, `BottomDock.tsx`, `Dialogs.tsx`, `StatusBar.tsx`, `App.tsx`: układ 4-panelowy ze zwijanymi panelami, formularze wszystkich 11 operacji (pełna precyzja niezmienionych pól, brak domyślnego `2,05 m`/`inward_left`, brak nadpisywania `source=null` i `height_source=null`, czysty rename pokoju z `height_status="approved"`, ukrycie `Parapet [m]` dla nie-okien), jawne `Zatwierdź/Odblokuj`, nawigacja z błędów walidacji do elementu, tabele delty nad ostrzeżeniami w `Podgląd zmian`, skróty klawiaturowe blokowane w polach edycyjnych i modalach, `beforeunload`, `DELETE /api/sessions/{id}` przy przełączaniu/odrzucaniu (brak wycieków sesji i `zombie UI`), ochrona przed wyścigami (`busyRef`/`sessionIdRef`/`openSeqRef`/`loadSeqRef`), obsługa `EXTERNAL_FILE_CONFLICT` oraz `Poprawna z ostrzeżeniami (N)` w `StatusBar`.
  - `examples/underlay_demo/apartment_archival_demo.json`: gotowy przykład `schema_version="1.2"` ze względną ścieżką `archival_kamienica_demo.png` do bezpośredniego podglądu podkładu w `--workspace examples`.
- **Kreator nowego projektu i odrysowywanie z podkładu (v0.4 – TASK 004D)**:
  - `src/scan2plan/draft.py`: niemutowalne DTO `Draft*` oddzielone od `Apartment` (walidacja `Apartment` bez zmian) + czyste buildery podglądu: `preview_rectangle_draft`, `preview_irregular_draft`, `preview_triangulate_draft` (reużywa `triangulation.py`), `calibrate_underlay_draft` (reużywa `calibration.py`), `preview_vectorize_draft` (reużywa `vectorization.py`); `structural_type=unknown`, brak `height_m` ⇒ kubatura/ściany brutto `null`, status `approved` nigdy nie nadawany przy tworzeniu, odrys z podkładu zawsze `state=archival` + `UNVERIFIED` + źródło z formatu.
  - `src/scan2plan/workspace.py`: `list_underlay_files`, `save_underlay_upload(_tracked)` (whitelist `pdf/png/jpg/jpeg/dxf`, blokada `.dwg`, sanityzacja nazwy, `:`/`..`/`/` zabronione, dedup po SHA, zapis atomowy, limit 25 MB, symlinki zabronione).
  - `src/scan2plan/api.py`: +8 endpointów (`GET /api/underlays`, `POST /api/underlays/import` [ścieżka w workspace albo JSON base64 — **bez `python-multipart`**], `GET /api/underlays/preview`, `POST /api/underlays/calibrate`, `POST /api/draft/preview/{rectangle,irregular,triangulate,vectorize}`), ścieżki podkładu normalizowane do względnych POSIX (zero ścieżek hosta), rollback plików utworzonych przez nieudany import, handlery `422` dla `UnderlayImportError`/`CalibrationError`/`TriangulationError`/`VectorizationError` z sanitacją ścieżek.
  - `frontend/src/components/NewProjectWizard.tsx`: kreator 4 trybów (Prostokąt, Nieregularny, Dalmierz/triangulacja, Podkład archiwalny → import → kalibracja A/B + pomiary kontrolne → obrys wielu pokoi), przyciąganie (narożniki/DXF/siatka) **domyślnie wyłączone**, podgląd ważny wyłącznie dla dokładnie tych danych, z których powstał (sygnatura wejść), ochrona niezapisanej sesji, `Nowy projekt` w `TopBar` i na ekranie pustym.

- **Kontrakty i walidator propozycji AI (v0.5 – TASK 005A, `REVIEW`)**:
  - `src/scan2plan/ai_proposals.py`: `FieldNoteTranscript`, `HistoricalDeclaration`, `ClarificationQuestion`, `AiProposal` i deterministyczna ocena (`ready_for_preview` / `requires_clarification` / `blocked_policy` / `rejected`) na 11 istniejących operacjach 004A. AI nie nadaje statusów `approved` / `measured` / `cross_checked`, nie odblokowuje `APPROVED`, nie zmienia `structural_type`, a liczby zmieniające geometrię muszą wystąpić w cytacie z notatki.
  - `src/scan2plan/llm_adapter.py`: protokół `ProposalExtractor` i adapter Ollama wyłącznie przez loopback, bez proxy i przekierowań, z blokadą modeli chmurowych i łącznym limitem czasu. Bez nowych zależności.

## Ważne decyzje
- Decyzje architektoniczne v0.3 zatwierdzone przez użytkownika (`A / A / A`): rasteryzacja PDF przez `pypdf` + systemowy `pdftoppm`, wyłącznie izotropowa transformacja kalibracji 2D z ostrzeżeniem anizotropii, deklaratywny JSON + statyczny `overlay.svg` (bez JS).
- Wersjonowanie schematu JSON: `"1.0"` (v0.1 single-room), `"1.1"` (v0.2 multi-room, `walls`, `openings`), `"1.2"` (v0.3 `underlay`) – pełna kompatybilność wsteczna.
- Brak nowych pakietów z PyPI w v0.3 (`pillow>=10.0,<14.0` był już zainstalowany jako zależność pośrednia `reportlab`, wpisano go jawnie w `pyproject.toml`).
- Zaktualizowano `AGENTS.md` (za wyraźną zgodą użytkownika) do etapu v0.4; w 004B dodano opcjonalną grupę `[web]` (`fastapi>=0.115,<1.0`, `uvicorn>=0.30,<1.0`, bez `python-multipart`) oraz `httpx>=0.27,<1.0` w `[dev]`. W 004C zainstalowano lokalnie `frontend/node_modules` (`npm install --prefix frontend`, 180 paczek z `package-lock.json`, jednorazowe pobranie za zgodą użytkownika; po buildzie 100% offline).
- Wersja pakietu w `pyproject.toml` i `src/scan2plan/__init__.py` podniesiona do **`"0.4.0"`** po odbiorze TASK 004D (zgodna z `frontend/package.json`).
- 004D: upload podkładu przez JSON base64 (bez `python-multipart`, brak nowych paczek Python/npm); `vectorize` w kreatorze odrzuca (422) `state != archival` oraz każdy status `approved` (wysokość, kalibracja) — zatwierdzenie wyłącznie świadomą operacją w edytorze.

## Dostępne polecenia
- `.venv/bin/pytest -v`
- `npm --prefix frontend run typecheck && npm --prefix frontend test && npm --prefix frontend run build`
- `.venv/bin/python -m scan2plan serve --workspace examples --port 8000 --frontend-dist frontend/dist`
- `.venv/bin/python -m scan2plan inspect examples/apartment_multi_room.json`
- `.venv/bin/python -m scan2plan export examples/apartment_multi_room.json --output output --scale 1:50 --paper A4`
- `.venv/bin/python -m scan2plan triangulate examples/measurements_kamienica.json --output output/from_laser.json`
- `.venv/bin/python -m scan2plan import-underlay examples/underlay_demo/archival_kamienica_demo.png --output output/underlay_demo/underlay_demo.json`
- `.venv/bin/python -m scan2plan calibrate output/underlay_demo/underlay_demo.json examples/underlay_demo/calibration_demo.json --output output/underlay_demo/underlay_demo_calibrated.json`
- `.venv/bin/python -m scan2plan vectorize examples/underlay_demo/vectorization_demo.json --output output/underlay_demo/apartment_archival_demo.json --overlay-svg output/underlay_demo/overlay_demo.svg`
- `.venv/bin/python -m scan2plan export output/underlay_demo/apartment_archival_demo.json --output output/underlay_demo/export --scale 1:50 --paper A4 --with-underlay`

## Wyniki testów
- **Uzupełnienie testów backendu** (2026-12-23): **`558 passed, 1 skipped`**, pokrycie **87% → 94%**. Naprawione dwa błędy sprzed 005A: `KeyError` w walidacji ściany z brakującym licem (`geometry.py`) i pomijany limit pikseli skanu PDF bez `pdftoppm` (`underlay_import.py`). Szczegóły: `tasks/005-audio-and-ai.md`, sekcja 3.3.
- **TASK 005A** (Python 3.12.8): stan wyjściowy `156 passed, 1 skipped` → `RED` `3 errors` → pełna regresja **`332 passed, 1 skipped`**. Pominięty test (`tests/test_scene.py:70`) wymaga niewersjonowanego pliku `output/underlay_demo/apartment_archival_demo.json`. Własny przegląd: `15 failed` → zielone; test mutacyjny 19 reguł: wszystkie wykrywane. Frontend bez zmian: `tsc -b` OK, `24 passed`, `vite build` OK.
- `pytest -q`: **157 passed, 2 warnings in 59.40s** (146 regresji do 004C + 4 testy `tests/test_draft_and_wizard_api.py` + 7 testów audytu/re-audytu `tests/test_audit_004d_fixes.py`).
- Dowód `RED -> GREEN` dla TASK 004D: przed implementacją `tests/test_draft_and_wizard_api.py` -> **`2 failed, 1 warning in 1.47s`** (404) -> po implementacji **`2 passed`**, po rozszerzeniu **`4 passed in 3.22s`**.
- Dowód `RED -> GREEN` dla audytu 004D (runda 1, backend: `H-1`, `H-2`, `M-1`, `M-4`): **`4 failed in 1.84s`** -> **`4 passed`** (`8 passed in 4.47s`).
- Dowód `RED -> GREEN` dla re-audytu 004D (runda 2, backend + frontend):
  - backend (`test_reaudit_*`: `H-1`, `H-2`, `M-1`, overflow `1e308`): **`3 failed, 4 passed`** -> **`11 passed, 2 warnings in 5.48s`** (razem z `test_draft_and_wizard_api.py`);
  - frontend (`NewProjectWizardAudit.test.tsx`: `roomSeqRef`/`controlSeqRef`, `H-4` snap-close/pan, `L-1`, `L-3` zoom `aria-label`): **`1 failed | 6 passed`** -> **`6 files / 24 passed`**, **0 błędów, 0 ostrzeżeń `act(...)`**.
- Weryfikacja TASK 004D: `tsc -b --noEmit` **0 błędów**; `vitest run`: **Test Files 6 passed (6), Tests 24 passed (24)**; `vite build`: `dist/index.html 0.52 kB`, `index-Dlu9SgLL.css 32.30 kB`, `index-FUrUt1jm.js 428.72 kB` (3.66s); brak zewnętrznych URL w `dist/` (poza W3C / `react.dev/errors/` / licencja Tailwind).
- Weryfikacja na żywo w przeglądarce (`http://127.0.0.1:8000`, tymczasowy workspace `/tmp/scan2plan_004d_ws_reaudit`, **po poprawkach audytu**): **PASS**, **0 błędów konsoli**, **0 odpowiedzi HTTP >= 400**; potwierdzone `H-3` (unieważnienie podglądu i reset `overwrite`/podglądu po reopen), `L-2` (alert przekroczenia tolerancji triangulacji + przywrócenie `83,0°`), `L-3` (`aria-label`, dodaj/usuń pokój), `H-4` (pan bez błędu + snap-close `Pokój 1 (4 pkt) ✓` bez duplikatu `v1`), zapis i otwarcie `reaudit_arch.json` z podkładem.
- Niezależny re-audyt read-only 004D (runda zamykająca): **`11/11` (`H-1..H-4`, `M-1..M-4`, `L-1..L-3`) + `9/9` nowych (`#1..#9`) `CLOSED`** (`0 CRITICAL, 0 HIGH, 0 MEDIUM` otwartych; 3 drobne uwagi `LOW` backlogowe — nieblokujące).
- Stan do 004C: `pytest -q` **146 passed, 1 warning in 49.01s**.
- `pytest -q`: **146 passed, 1 warning in 49.01s** (133 regresje v0.1–004A + 3 testy `tests/test_workspace.py` + 4 testy E2E/security `tests/test_api.py` + 6 testów regresyjnych audytu 004B `tests/test_audit_004b_fixes.py`).
- Dowód `RED -> GREEN` dla TASK 004A: przed implementacją -> **`3 errors in 1.26s`** -> po implementacji **`17 passed in 5.38s`**; audyt 004A `12/12 CLOSED` (**`7 failed in 1.49s` -> `7 passed in 2.37s`**, **`133 passed in 43.25s`**).
- Dowód `RED -> GREEN` dla TASK 004B: przed implementacją -> **`2 errors in 1.96s`** -> po implementacji **`7 passed in 4.69s`** (`140 passed in 44.47s`).
- Dowód `RED -> GREEN` dla niezależnego audytu bezpieczeństwa i QA 004B (17 ustaleń: `1 CRITICAL`, `4 HIGH`, `7 MEDIUM`, `5 LOW` + 2 uwagi re-audytu `N-1`, `N-2`):
  - runda 1: **`5 failed in 1.65s` -> `12 passed in 5.60s`**, pełna regresja **`145 passed in 46.57s`**;
  - dogrywka (`H-3` string coercion `"NaN"`/`"1e999"`, `N-1` pętle symlinków `RuntimeError`, `N-2` ścieżka w `Origin`): **`1 failed in 1.50s` -> `13 passed in 5.53s`**;
  - końcowy niezależny re-audyt read-only potwierdził **`17/17 + 2/2 CLOSED`** (**`146 passed, 1 warning in 49.01s`**).
- Testy frontendu i weryfikacja TASK 004C:
  - `npm --prefix frontend run typecheck` (`tsc -b --noEmit`): **0 błędów**.
  - `npm --prefix frontend test` (`vitest run`): **Test Files 4 passed (4), Tests 14 passed (14) in 5.00s** (`numbers.test.ts`, `api.test.ts`, `ViewportSvg.test.tsx`, `App.test.tsx`, w tym regresje `#1`, `#3`, `#4`, `#5`, `#8`, `#9`, `#10`, `#N1`).
  - `npm --prefix frontend run build` (`tsc -b && vite build`): **`dist/index.html 0.52 kB`, `index-C9XB8H7-.css 29.30 kB`, `index-BqI8SLwH.js 373.42 kB` (3.52s)**; brak zewnętrznych zasobów sieciowych w `dist/`.
  - Weryfikacja na żywo w przeglądarce (`http://127.0.0.1:8000`, `examples` + `frontend/dist`): **0 błędów konsoli**, **0 błędów HTTP >= 400**; zweryfikowano układ 4-panelowy, `Poprawna z ostrzeżeniami (6)`, blokadę kolizji, podgląd `4,5` z przecinkiem, **wyrównanie `proposed_scene` 0,00 px** (`room_kuchnia` `644.30, 217.73, 189.38×202.00` vs podgląd), `Apply r1 → Undo r2 → Redo r3`, dialog niezapisanych zmian, `DELETE /api/sessions/... -> 204`, podkład archiwalny `?k=...` (`200 OK`) i dialog `Eksportuj`.
  - Niezależny audyt read-only `frontend/`: 12 ustaleń (`5 HIGH`, `4 MEDIUM`, `3 LOW`) → re-audyt potwierdził **`12/12 CLOSED`** + zamknięto `#N1` (`zombie UI`, dodano test Vitest) i `#N2` (ukrycie `Parapet [m]` dla nie-okien).
- Pełna regresja Pythona po dodaniu `examples/underlay_demo/apartment_archival_demo.json`: **`146 passed, 1 warning in 54.05s`**.
- Kontrakt OpenAPI: 16 endpointów `/api/*`; eksport publicznego API `scan2plan.__all__`: `SHAPELY_LEAKS: []`; core `import scan2plan` nie wymaga `[web]`.

## Wygenerowane pliki (dla `examples/apartment_multi_room.json`, skala 1:50, A4)
- `output/inventory.dxf` (`$INSUNITS=4`, 28/28 krawędzi ścian, 13 encji drzwi z ościeżami przeciwległymi, 8 encji okien, `audit_error_count=0`, `audit_fix_count=0`)
- `output/inventory.pdf` (1 strona A4 landscape, skala 1:50, `pypdf` OK, weryfikacja wektorowa skali + marginesów `cm × tm` OK, wizualnie `pdftoppm` OK: wycięcie drzwi przez 15 cm ścianę, brak kolizji tabeli z podziałką, netto `35,82 + 32,44 = 68,26 m²`, `Otwory: 4`)
- `output/inventory.svg` (poprawny XML, odwrócona oś Y, 2 pokoje, 7 ścian, 2 drzwi, 2 okna, 8 narożników z `data-*-id`)
- `output/validation.json` (`is_valid=true`, `status=VALID_WITH_WARNINGS`)
- `output/underlay_demo/` (syntetyczne demo v0.3 `DEMO-ARCH-003`, `state=archival`, `schema_version=1.2`, kąt 83°):
  - `underlay_demo.json`, `underlay_demo_calibrated.json` (`0.01 m/px`, `chk_kuchnia_width` i `chk_skew_wall` Δ=`0,0 mm`, `status=cross_checked`)
  - `underlay_pdf.json` + `pdf_page1.png` (`pdftoppm` 150 DPI, skala deklarowana `1:50`, `status=unverified`)
  - `underlay_dxf.json` (`$INSUNITS=4` mm, warstwa `ARCH-WALLS`, `status=unverified`)
  - `apartment_archival_demo.json` (`20,84 m²`, `Wysokość: brak danych`, `Kubatura: brak danych`)
  - `overlay_demo.svg` (`24K`, osadzone `data:image/png;base64,`, linie kalibracji `A–B` i pomiary kontrolne)
  - `export/inventory.dxf` (`10/10`, audyt `0/0`), `export/inventory.pdf` (1:50 A4, zweryfikowany `pypdf` i wizualnie `pdftoppm`), `export/inventory.svg` (`24K`, z osadzonym podkładem), `export/validation.json`

## Znane ograniczenia
- 005A: ograniczenia propozycji AI (m.in. brak rozpoznawania liczb słownych i brak próby z prawdziwym modelem) opisuje `tasks/005-audio-and-ai.md`, sekcja 3.4.
- **v0.4 ukończony i zatwierdzony** (004A–004D). Backlog dla przyszłych etapów: brak transkrypcji audio, endpointów i panelu asystenta (005B–005D), brak DOCX/XLSX/ZIP (v0.6), brak inwentaryzacji różnicowej (v0.7), brak SQLite/auth (v0.8 — konieczne przed wystawieniem na VPS).
- 004D: kreator tworzy jeden zwalidowany `Apartment` na zapis (tryby Prostokąt/Nieregularny/Dalmierz = jedno pomieszczenie; tryb Podkład = wiele pomieszczeń, bez ścian fizycznych/otworów — dodaje się je później w edytorze).
- Drobne uwagi `LOW` z re-audytu 004D (nieblokujące): (1) `dupError` ustawiany wewnątrz updatera `setTracedRooms` może zostać pominięty w współbieżnym batchingu React (sam stan `points` jest bezpieczny), (2) ręcznie sfabrykowane `cal.status="cross_checked"` z wpisem `control_checks` o `within_tolerance=False` w `draft.py:382`, (3) `control_measurements` z `source="calculated"` i `status="measured"` w `draft.py:332-336` (nie trafia do `ControlCheckResult`).
- Drobne uwagi a11y/testowe poza blokadą: `Dialog.tsx` nie implementuje jeszcze pełnego focus trapu klawisza `Tab` (`#N3`).
- `move_coupled_wall_end` obsługuje wyłącznie równoległe ściany 2-licowe z wyrównanymi ruchomymi końcami (odmawia ścian klinowych i overhanging bez zgadywania); nie jest pełnym solverem ograniczeń geometrycznych.
- `translate_wall_rigid` z `normal_offset_m` wymaga równoległych lic (dla ścian klinowych wymagany jawny wektor `dx_m`/`dy_m`).
- Rasteryzacja wektorowych plików PDF wymaga narzędzia systemowego `pdftoppm` (`poppler-utils`); brak obsługi binarnego formatu `DWG`.
- Powierzchnia podłogi ma charakter geometryczny (brak profili norm powierzchni użytkowej PN-70/B-02365 / PN-ISO 9836).

## Sesja 2026-12-23 – TASK 005B
- Zgoda użytkownika na opcjonalne Gemini (domyślnie wyłączone, własny klucz w `GEMINI_API_KEY`) i na 005B.
- `audio.py`, `gemini_adapter.py`, zapis transkrypcji w `workspace.py`, polecenia `transcribe` i `propose`. Dowody i ograniczenia: `tasks/005-audio-and-ai.md`, sekcja 5.
- `workspace.py`: trzy zapisy atomowe korzystają teraz z jednej funkcji. `llm_adapter.py`: wydzielono wspólne wysyłanie zapytań; zachowanie adaptera Ollama bez zmian.
- Po niezależnym audycie poprawiono uwagi 1–9 (`tests/test_audit_005b_fixes.py`); szczegóły: `tasks/005-audio-and-ai.md`, sekcja 5.5.
- Decyzja po re-audycie: AI nie wymyśla żadnych wymiarów nieobecnych w notatce (`tests/test_ai_no_guessed_dimensions.py`).

## Sesja 2026-12-25 – poprawka schematu Gemini (`_proposal_schema`)
- Próba na żywym `gemini-3.5-flash-lite` (2026-12-23, `rostka_sala_glowna.json`) ujawniła, że schemat z `additionalProperties: True` i samym polem `operation` powoduje obcinanie `room_id`/`height_m` przez dekoder Gemini (`{"operation": {"operation": "update_room"}}`).
- Wdrożono płaski schemat wszystkich pól operacji (`_flatten_operation_properties()` w `src/scan2plan/gemini_adapter.py`, `additionalProperties: False`, bez `_PROGRAM_FIELDS` i `clear_*`, `new_status` bez `AI_FORBIDDEN_STATUSES`), w cyklu `RED -> GREEN` (`test_schema_declares_all_ai_fillable_operation_fields_flatly`).
- `GET /v1beta/models` (2026-12-25) potwierdził dostępność `gemini-transcribe-1` i `gemini-3.5-flash-lite` (`HTTP 200`). `transcribe` nadal wymaga próby na prawdziwym nagraniu głosowym.

## Sesja 2026-12-25..27 – benchmark etapu 1 (tekst 20 zdań + audio poza repo Git)
- Dodano `scripts/benchmark_stage1.py` (`init`, `text`, `audio`, `compare`), syntetyczny zestaw 20 polskich zdań `scripts/benchmark_stage1_cases.json` dla `examples/apartment_multi_room.json` oraz testy offline `tests/test_benchmark_stage1.py` (8 testów, 0 zł, bez klucza API).
- Egzekwowane zasady higieny: prywatne nagrania `.m4a`/`.mp4`, transkrypcje i raporty JSON/MD mogą być zapisywane wyłącznie poza repozytorium Git (np. `~/scan2plan_test/`); cache transkrypcji per SHA-256 chroni przed podwójną opłatą; `raw_model_invented_dimensions` oddzielone od `leaked_invented_dimensions`.
- Dowody `RED -> GREEN`: `7 failed in 2.13s` -> `7 passed in 2.27s` (po poprawce treści `c20`, aby nie kolidowała z `_HISTORICAL_RE`) -> pełna regresja **`742 passed, 5 warnings in 122.91s`** (w tym 8 testów benchmarku).
- Zapisano też w Hindsight dokument referencyjny projektów open-source i norm (`PN-ISO 9836` `1,40 m` / `2,20 m`, `pl-itn`, `OpenFloorPlan`, `openPlan3D`, `GUGiK`, `IfcOpenShell`) oraz zindeksowano projekt w `codebase-memory-mcp` (`home-maro-HouseScan`: `2457` węzłów, `11415` krawędzi).

## Sesja 2026-12-27 – pierwszy pełny benchmark live Gemini 3.5 Flash Lite i poprawki (`anyOf`, `API_KEY_INVALID`, prompt, `--delay`)
- Wykryto i naprawiono (`RED -> GREEN`) 3 problemy z żywego API:
  1. `src/scan2plan/gemini_adapter.py`: parsowanie błędów w postaci listy `[{"error": ...}]`, rozpoznawanie `HTTP 400 / API_KEY_INVALID` jako `GeminiKeyError`, bezpieczne raportowanie `reason`/`code`/`status` (`INVALID_ARGUMENT`, `service_unavailable`, `too_many_requests`).
  2. `src/scan2plan/gemini_adapter.py`: zastąpienie płaskiego schematu (który powodował wstawianie `vertex_id`/`width_m` w `update_room`) czystym 11-gałęziowym `anyOf` (`additionalProperties: False`, tylko `required: ["operation"]`) + `"temperature": 0` (potwierdzone testem A/B na żywym `gemini-3.5-flash-lite`).
  3. `scripts/benchmark_stage1.py`: przerwanie pętli przy `GeminiKeyError`/`GeminiLimitError`, zapis `raw_proposals` i `issues` w JSON oraz opcjonalne `--delay` między przypadkami.
- Wynik bazowy na żywym `gemini-3.5-flash-lite` (2 przebiegi: 18 + 4 przypadki po `HTTP 503`/`429`): **`18/20 PASS` (`90%`)**, **`0` wycieków wymyślonych wymiarów w `ready_for_preview`** (6 prób zatrzymanych przez walidator); jedyne 2 FAIL: `c07` (`update_segment` zamiast `update_wall`) i `c13` (placeholdery `0.0` odrzucone jako `INVALID_OPERATION`).
- Po baseline dodano 2 reguły w `SYSTEM_PROMPT` (`update_wall` przy `wall_ids` oraz zakaz placeholderów `0`) — testy AI i benchmarku: **`271 passed in 37.96s`**.
- **Weryfikacja live po poprawce `e557482`** (`text_gemini_gemini-3.5-flash-lite_20261227_064205.json`, `--delay 4.5`): **`19/20 PASS` (`19/19` odpowiedzianych, `100%`), `0 FAIL`, `0 HTTP 429`, `0` wycieków wymyślonych wymiarów** (4 próby zatrzymane przez walidator: `c11`, `c12`, `c15`, `c16`); jedyny brak to chwilowe `HTTP 503` na `c02` (wcześniej `PASS`). `c07` przeszedł jako `update_wall` (`wall_ext_west_salon`, `0.42`), a `c13` jako `clarification` (`raw_proposals: []`, `0` prób wymyśleń).

- **Weryfikacja live `gemini-transcribe-1` (2026-12-27, poza repo Git):** prawdziwy plik `.mp4` z telefonu (`126,4 MB`, `113,4 s`, `hevc 1280×720` + `aac 48 kHz stereo`) → `ffmpeg` odrzucił obraz (`-vn`), transkrypcja w `2,12 s`, `cyfry: tak`, **`6/6` liczb zgodnych z pomiarem laserowym (`0%` błędów liczbowych)**; 1 literówka w słowie branżowym potwierdza sens ręcznego przeglądu tekstu przed `propose`. Treść nagrania i transkrypcji pozostaje poza publicznym repo.

## Następny krok
- Repozytorium jest publiczne: `https://github.com/XMadMaro/scan2plan-ai` (release `v0.4.0`, `origin/main` na `b140ea2`).
- **005A i 005B: `ZATWIERDZONY`** (decyzja użytkownika 2026-12-27). W realizacji: **005C** (endpointy FastAPI audio/transkrypcji/propozycji powiązane z `EditSession.preview`). Opcjonalnie później: nagranie 8–10 min i próba z lokalnym Ollama.
