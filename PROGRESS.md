# PROGRESS.md – Scan2Plan AI

- **Aktualna wersja**: **v0.7 – Differential Inventory** (`ZATWIERDZONY` — `007A–007D` ukończone i zacommitowane lokalnie w `d183494`; `v0.6` `ZATWIERDZONY` na `origin/main` w `d7403cb`; `v0.5` w `4f1addc`; `v0.4.0` w release `0.4.0`).
- **Pełna historia sesji v0.1–v0.6**: [docs/archive/PROGRESS_v01_v06.md](docs/archive/PROGRESS_v01_v06.md) (zachowana bezstratnie).
- **Wersja pakietu**: `0.4.0` w `pyproject.toml` / `src/scan2plan/__init__.py` / `frontend/package.json` (do ewentualnego podbicia w osobnym zadaniu).

## Ukończone etapy
- **v0.1 – Geometry Core** (`schema_version="1.0"`, `UKOŃCZONY – REVIEW`): model pojedynczego pokoju, walidacja, DXF R2010, poglądowy PDF, CLI, `Hypothesis`.
- **v0.2 – Architectural Geometry** (`schema_version="1.1"`, `UKOŃCZONY – REVIEW`): wiele pokoi, fizyczne ściany 1- i 2-licowe, otwory (`door`/`window`/`passage`), SVG z `data-*-id`, skalowany PDF (`1:20`/`1:50`/`1:100`), triangulacja z dalmierza.
- **v0.3 – Archived Floor Plans** (`schema_version="1.2"`, `ZATWIERDZONY`): import PDF/JPG/PNG/DXF, izotropowa kalibracja 2-punktowa + ostrzeżenie anizotropii, wektoryzacja (`state="archival"`, `unverified`), `overlay.svg`.
- **v0.4 – Interactive Editor** (`ZATWIERDZONY`, `0.4.0`): `004A` silnik edycji (11 operacji, ochrona `APPROVED`, `Undo/Redo`, `SceneDTO`), `004B` FastAPI + `--workspace` (loopback, zabezpieczenia Host/Origin/Referer/CSRF/symlinki), `004C` edytor React/TypeScript/SVG offline, `004D` kreator 4 trybów.
- **v0.5 – Audio and AI** (`ZATWIERDZONY`, `4f1addc`): `005A` kontrakty/walidator AI + Ollama loopback, `005B` `ffmpeg` + opcjonalne Gemini (`store: false`, zweryfikowane live: `gemini-3.5-flash-lite` `19/19`, `gemini-transcribe-1` `6/6` liczb), `005C` 8 endpointów API, `005D` panel „Notatki / Asystent” w `BottomDock` (`31 Vitest`, live `10/10 PASS`).
- **v0.6 – Automatic Documentation** (`ZATWIERDZONY`, `8e6112d`–`d7403cb`):
  - `006A` (`8e6112d`): `DocumentationDossier` poza `Apartment` `1.0–1.2` + `XLSX` (6 arkuszy, formuły kompletności, ochrona przed formula injection).
  - `006B` (`b9bc526`): `DOCX` (karta lokalu, protokół bez fałszywych podpisów, opcjonalny rzut 2D Pillow) + foto `PDF` (EXIF transpose, pełny strip EXIF/GPS/XMP/IPTC/ICC/COM).
  - `006C` (`4ef2e23`): transakcyjny `ZIP` z `manifest.json` SHA-256 i pre-flight limitami, wydzielony `docs_api.py` (`APIRouter`), wspólny helper uploadu w `workspace.py`, CLI `export-docs` / `export-package`.
  - `006D` (`d7403cb`): `ExportDialog` (`DOCX`/`XLSX`/`Foto PDF`/`ZIP`, inline alert `501 .[docs]`) + `DossierDialog` („Dokumentacja i zdjęcia lokalu”, `38 Vitest`, re-audyt `ZATWIERDZALNE`, live `9/9 PASS`).

## Baseline jakości (porządki 2026-12-27)
- **Backend `pytest -q --cov=scan2plan`**: **`803 passed, 5 warnings in 202.77s`**, pokrycie całkowite **`93%`** (`11 267` linii, `755` niepokrytych). Najniższe moduły: `cli.py` (`81%`), `workspace.py` (`83%`), `package_export.py` (`88%`), `photo_pdf_export.py` (`89%`); `__main__.py` `0%` (`4` linie).
- **Frontend**: `tsc -b --noEmit` (`0` błędów), `vitest run` (`8/8` plików, **`38 passed`**), `vite build` (`3.37s`, `0` zewnętrznych CDN).
- **Lint (`ruff 0.17.8` w `[dev]`)**: usunięto `10` nieużywanych importów (`F401`) w `src/` (`draft.py`, `editor.py`, `package_export.py`, `svg_export.py`, `validation.py`, `xlsx_export.py`); pozostałe uwagi (`139` w `src`/`tests`/`scripts`, głównie `B023` w natychmiast wywoływanych helperach, `I001`, `SIM102`, `UP017`, `F401` w testach) zapisane jako opcjonalny backlog — brak błędów `F821`/`F841`/`F601`.

## Dostępne polecenia
- `.venv/bin/pytest -q` (lub z `--cov=scan2plan --cov-report=term-missing:skip-covered`)
- `.venv/bin/ruff check src tests scripts`
- `npm --prefix frontend run typecheck && npm --prefix frontend test && npm --prefix frontend run build`
- `.venv/bin/python -m scan2plan serve --workspace examples --port 8000 --frontend-dist frontend/dist`
- `.venv/bin/python -m scan2plan export-docs examples/apartment_multi_room.json --output output/docs`
- `.venv/bin/python -m scan2plan export-package examples/apartment_multi_room.json --output output/paczka.zip --scale 1:50 --paper A4`

## Znane ograniczenia / backlog techniczny
- Serwer wyłącznie lokalny (`127.0.0.1`/`localhost`/`::1`); brak autoryzacji i SQLite (planowane w `v0.8`).
- Brak obsługi `DWG` i `HEIC`/`HEIF`; rasteryzacja wektorowego PDF wymaga systemowego `pdftoppm`.
- Powierzchnia podłogi ma charakter geometryczny (bez profili norm `PN-ISO 9836` / `PN-70/B-02365` — planowane w `v0.9`).
- Drobne zaległe punkty `LOW` (szczegóły w `tasks/004–006` i archiwum): `Dialog.tsx` bez pełnego focus-trapu `Tab`, brak `fcntl.flock` w `workspace.py`, `/opt`/`/srv` w `_sanitize_error_message`, wiersz przycisków w `Karta lokalu` przy krawędzi scrolla na `1440×900`, długość największych modułów (`api.py`, `editor.py`, `validation.py`, `NewProjectWizard.tsx` — do podziału przy okazji prac w `v0.7+`).

## Ukończony etap: v0.7 – Differential Inventory (`ZATWIERDZONY`, `tasks/007-differential-inventory.md`)
- **`007A` (`ZATWIERDZONY`)**: `diff_engine.py`, `change_history.py`, fixtures JSON (`tests/fixtures/diff/`), `pytest` `32 passed`, `ruff` `All checks passed!`, re-audyt `ZATWIERDZALNE`.
- **`007B` (`ZATWIERDZONY` — re-audyt read-only `ZATWIERDZALNE`)**:
  - `src/scan2plan/diff_svg_export.py`: 3 tryby (`demolition`, `new_elements`, `combined`), `<pattern>` szrafury czytelne w B&W, otwory wewnętrzne `fill-rule="evenodd"`, `sanitize_xml_text()`, szerokość min. `860 px`, `verify_diff_svg()` z kanonicznym `DRAFT_NOTICE`.
  - `src/scan2plan/diff_dxf_export.py`: R2010 (`AC1024`), `$INSUNITS=4` (mm), 10 warstw (`A-EXIST-*`, `A-DEMO-*` `DASHED`/`ANSI31`, `A-NEW-*` `ANSI37`, `A-DIFF-TEXT`, `A-DIFF-LEGEND`), `coordinate_frame_warning`, `verify_diff_dxf()` z audytem `ezdxf`.
  - `src/scan2plan/diff_pdf_export.py`: rzuty poglądowe (z obiema klauzulami) i skalowane (`1:20`/`1:50`/`1:100`, `PdfScaleOverflowError`, podziałka poza obszarem rysunku), wielostronicowy raport różnic z zawijaniem ostrzeżeń i `verify_diff_pdf()` (`pypdf`, klauzula na każdej stronie).
  - `src/scan2plan/diff_docs_export.py` (opcjonalne `[docs]`): `XLSX` (5 arkuszy, `print_title_rows="1:3"`, formuły `IF(COUNT...)` / per-state `COUNTIFS`, jawny `is_formula`, allow-lista formuł w `verify_diff_xlsx()`) i `DOCX` (tabele z `structural_type` i kodami ostrzeżeń, 2 podglądy 2D PNG ze szrafurą i otworami, puste linie podpisów, `verify_diff_docx()`).
  - `src/scan2plan/package_export.py`: `DiffPackageManifest`, `export_diff_package()` (`include_docs=True/False`), `verify_diff_zip_package()` (redakcja i skan ścieżek hosta w `.json`/`.txt`/`.svg`/`.dxf`, `S_IFMT`, Zip Slip, CRC, SHA-256).
  - Weryfikacja: `pytest` **`22 passed`** (`test_diff_exports.py`, `test_diff_docs_export.py`, `test_package_export.py`), `ruff` `0` błędów w nowych modułach/testach (3 pre-existing v0.6 w `package_export.py`).
  - Drobne uwagi `LOW` (nieblokujące): domyślny font Pillow w banerze PNG w `DOCX` nie renderuje polskich znaków (nagłówek/stopka/opis DOCX są poprawne — do podmienienia na TTF w polish pass); opcjonalne rozszerzenie testów o wielostronicową paginację PDF i wektorową kontrolę skali w `verify_diff_pdf()`.
- **`007C` (`ZATWIERDZONY` — re-audyt read-only `ZATWIERDZALNE`, `0 CRITICAL / 0 HIGH / 0 MEDIUM`)**:
  - `src/scan2plan/workspace.py`: `history/`, `snapshots/`, `_check_unresolved_sidecar_chain()` (blokada dowolnego symlinka także w obrębie workspace i plików zamiast katalogów), `prepare_change_event()` / `record_change_event()` (kontrola `PROJECT_ID_MISMATCH`, limit `MAX_CHANGE_LOG_JSON_BYTES`), `create_snapshot()` (pre-walidacja przed zapisem, `if snapshot_id is None:`), `read_snapshot()` (`expected_project_id`, `apt.project_id == log.project_id`, `O_RDONLY | O_NOFOLLOW`, SHA-256), `clone_project_state()` (blokada `_PROJECT_LIST_EXCLUDED_DIRS`, `validate_apartment()`, pre-walidacja + backup-rollback przy `overwrite=True`).
  - `src/scan2plan/diff_api.py` (`APIRouter`): `POST /api/sessions/{id}/clone-state` (`ensure_session_capacity` przed zapisem), `GET /api/sessions/{id}/change-log`, `POST /api/sessions/{id}/snapshots`, `POST /api/diff/compare`, `POST /api/diff/export` (`scale` z `BeforeValidator(_reject_bool)` -> HTTP `422`, HTTP `501 DOCS_DEPENDENCY_MISSING` dla `xlsx`/`docx`/`zip(include_docs=True)`).
  - `src/scan2plan/api.py`: usunięto 3 osierocone linie importów przy `XlsxVerificationError`, limit `[:80].rstrip("._")` w `_sanitize_download_stem()`, `prepare_change_event()` przed `write_apartment_atomic()` z backup-rollbackiem w `save_session()`/`save_session_as()`, aktualizacja `saved_revision`/`saved_history_entry_ids` dopiero po obu udanych zapisach, notatka po undo/redo, zwiniecie `SIM102` w `save_session_as()`, `_sanitize_error_message()` w handlerach `_handle_ws_*`.
  - `src/scan2plan/cli.py`: komendy `clone-state` i `diff` (`flush()+fsync()`, `apartment is None or not report.is_valid` z `file=sys.stderr`, blokada pliku zamiast katalogu i backup-rollback w `diff --format all`).
  - `src/scan2plan/change_history.py` (`MAX_AUTHOR_LENGTH` na element w `_validate_token_tuple`) i `src/scan2plan/diff_engine.py` (`StrictFloat` na 9 polach float w `DiffOptions`).
  - Weryfikacja: `pytest` **`101 passed, 1 warning in 28.24s`** (`test_diff_engine`, `test_diff_properties`, `test_change_history`, `test_diff_exports`, `test_diff_docs_export`, `test_diff_api`, `test_cli_diff`, `test_api`, `test_api_edge_cases`, `test_docs_api`); `ruff` `All checks passed!` na `diff_api.py`, `change_history.py`, `diff_engine.py`, `test_diff_api.py`, `test_cli_diff.py` (na `api.py`, `cli.py`, `workspace.py` tylko 12 wcześniejszych uwag sprzed `007C`).
  - Drobne uwagi `LOW` (nieblokujące, do zaadresowania przy okazji `007D`/polish pass): martwe `except OSError:` wokół `_write_atomic()` (rzuca `WorkspaceError`) w `api.py:1605`, `api.py:1680`, `workspace.py:1756`; brak `try/except` wokół rollbacku `NamedTemporaryFile`/`os.replace` w `cli.py:1118-1124`; opcjonalna blokada katalogów pomocniczych w `save_session_as`/`create_project`.

- **`007D` (`ZATWIERDZONY` — re-audyt read-only `ZATWIERDZALNE`, live UI zweryfikowane)**:
  - `frontend/src/types/api.ts`, `frontend/src/lib/api.ts`, `frontend/src/lib/labels.ts`: kontrakty TS 1:1 z `diff_engine.py`/`change_history.py`/`diff_api.py`, klient `cloneState`/`getChangeLog`/`createSnapshot`/`compareDiff`/`exportDiffArtifact`, polskie etykiety.
  - `frontend/src/components/DiffViewportSvg.tsx`: natywne SVG `svg_y_down` z backendu (zero logiki geometrycznej na froncie), 3 szrafury B&W (`<pattern>`), otwory `fillRule="evenodd"`, białe halo etykiet `paintOrder="stroke"`, natywny listener `wheel` (`{ passive: false }`), tłumienie kliknięcia po przeciągnięciu (`> 3 px`), `DRAFT_NOTICE`, `coordinate_frame_warning`.
  - `frontend/src/components/CloneStateDialog.tsx`: klonowanie stanu (`archival`/`observed`/`proposed`/`as_built`) z ochroną `is_dirty` (domyślnie `openSession=false`, ostrzeżenie i checkbox potwierdzenia przy otwarciu nowego stanu) oraz blokadą niepoprawnego modelu.
  - `frontend/src/components/DiffPanel.tsx`: porównywanie `file`/`session`/`snapshot`, polski przecinek w tolerancji, natychmiastowe czyszczenie nieaktualnego wyniku i blokada eksportu przy zmianie parametrów, anulowanie wyścigów `seqRef` przy zamknięciu, propagacja `null` -> `brak danych`, `baseline` grubości/rozstawu dla ścian `removed`, liczniki otworów, badge `Geometria`, ostrzeżenia `CRITICAL`/`WARNING`, `role="tablist"`/`aria-pressed`, eksport 8 formatów z obsługą HTTP `501 DOCS_DEPENDENCY_MISSING`.
  - `frontend/src/components/TopBar.tsx`, `frontend/src/components/BottomDock.tsx`, `frontend/src/App.tsx`, `frontend/src/components/ui/dialog.tsx`: przyciski `Nowy stan` i `Porównaj` (zwijanie etykiet `< xl` / `< 2xl`, zero nakładania przy `1106×800` i `1440×900`), zakładka `Historia` z rodowodem (`Porównaj ze źródłem`), snapshotami (`Porównaj z sesją`), dziennikiem zapisów na dysku i Undo/Redo, guardy `sessionIdRef` (`closeSession` stale po klonie), obsługa błędów `403`/`409`/`422` w `loadChangeLog`.
  - Weryfikacja: backend `pytest -q` **`864 passed, 5 warnings in 169.26s`**; frontend `tsc -b --noEmit` (`0` błędów), `vitest run` **`9/9` plików, `43 passed`**, `vite build` (`3.76s`, `dist/assets/index-BN_rMlE8.js` `537.82 kB`, `0` zewnętrznych CDN); live w przeglądarce (`1106×800` i `1440×900`): `0` błędów konsoli, `0` passive-event warnings, `0` nakładania w `TopBar`, halo tekstowe, zoom kółkiem i unieważnianie wyniku OK; re-audyt read-only **`ZATWIERDZALNE`** (`F1–F10` zamknięte).
  - Drobne uwagi `LOW` z `007B–007D` **domknięte** (2026-12-28): unicode TTF w banerze PNG `DOCX` (`diff_docs_export._load_preview_font()`), `except WorkspaceError:` w rollbackach `_write_atomic` (`api.py`, `workspace.py`), `try/except OSError` + `unlink` temp w rollbacku `cli.py`, focus-trap + przywracanie focusu w `Dialog.tsx`, `await act(...)` po `resolveLate` w `DiffPanel.test.tsx`. Weryfikacja: `27 passed` (`test_diff_docs_export`, `test_diff_api`, `test_cli_diff`, `test_api`, `test_workspace`), `ruff` `All checks passed!`, `44 Vitest`, `tsc`, `vite build`.

## Następny krok
- Opcjonalny `git push` commitów lokalnych (`9b21d4e`, `d183494`, poprawki `LOW`) na `origin/main` lub start **`v0.8 – Property Management`** (`SQLite`, budynki, lokale, kartoteki).
