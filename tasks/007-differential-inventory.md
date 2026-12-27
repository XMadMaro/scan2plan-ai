# TASK 007 – Differential Inventory (v0.7)

**Status:** **`ZATWIERDZONY`** — **007A `ZATWIERDZONY`**, **007B `ZATWIERDZONY`**, **007C `ZATWIERDZONY`**, **007D `ZATWIERDZONY`** (cały etap `v0.7` zatwierdzony przez użytkownika 2026-12-28).

## 1. Cel etapu v0.7
Deterministyczna inwentaryzacja różnicowa lokalu w 100% lokalnie i offline: porównywanie stanów cyklu życia (`archival`, `observed`, `proposed`, `as_built`), trwała historia zmian i snapshoty poza schematem `Apartment` (`1.0–1.2`), rzuty wyburzeń, rzuty nowych elementów i rzut łączny (`SVG`, `DXF` R2010 mm, skalowany/poglądowy `PDF`), raporty różnic (`JSON`, `PDF`, opcjonalne `[docs]` `XLSX`/`DOCX`, transakcyjny `ZIP` z manifestem SHA-256) oraz obsługa w `WorkspaceStore`, wydzielonym `diff_api.py`, CLI i `frontend/`.

## 2. Podjęte decyzje architektoniczne
1. **Brak zmian schematu `Apartment` `1.0–1.2`** — trwała historia zmian, rodowód (`lineage`) i snapshoty żyją w plikach sidecar w `--workspace` (`history/<safe_stem>_<hash8>.json`, `snapshots/<safe_stem>_<hash8>/<snapshot_id>.json`), kluczowanych analogicznie do `dossiers/` z `v0.6`.
2. **Dwustopniowe dopasowanie deterministyczne** — najpierw dokładne dopasowanie po `id`, następnie deterministyczne parowanie geometryczne (Shapely wyłącznie wewnętrznie, sortowanie po `(-score, baseline_id, target_id)`, jawna flaga `matched_by="geometry"`, domyślna tolerancja `0.01 m`) z opcją trybu `id_only`.
3. **Pełny zestaw eksportów** — rdzeniowe formaty zawsze dostępne bez `[docs]` (`JSON`, `SVG`, `DXF`, `PDF`) + opcjonalne `[docs]` (`XLSX`, `DOCX`, HTTP `501` / CLI exit `1` przy braku `[docs]`) + transakcyjny `ZIP`.
4. **Brak nowych zależności zewnętrznych** — korzystamy wyłącznie z istniejących pakietów (`pydantic`, `shapely`, `ezdxf`, `reportlab`, `pypdf`, `pillow`, oraz opcjonalnych `[docs]` `openpyxl`/`python-docx`).

## 3. Podział sekwencyjny (007A → 007D)

| Podetap | Zakres | Status |
|---|---|---|
| **007A** | `diff_engine.py` (kontrakty, bramka walidacji, 2-stopniowe parowanie pokoi/ścian/otworów, geometria `demolished`/`added`/`retained`, ostrzeżenia konstrukcyjne, wykrywanie rozjazdu układów współrzędnych, `DiffSceneDTO`), `change_history.py` (sidecar `ProjectChangeLog`, `ProjectLineage`, `SnapshotRecord`, `clone_apartment_to_state`), przenośne fixtures JSON w `tests/fixtures/diff/`, testy `pytest` + `Hypothesis`, audyt read-only | `ZATWIERDZONY` |
| **007B** | `diff_svg_export.py`, `diff_dxf_export.py`, `diff_pdf_export.py`, `diff_docs_export.py` (opcjonalne `[docs]`), rozszerzenie `package_export.py` o `export_diff_package()`, testy + audyt read-only | `ZATWIERDZONY` |
| **007C** | Rozszerzenie `workspace.py` (`history/`, `snapshots/`, `clone_project_state()`), wydzielony `diff_api.py` (`APIRouter`), CLI (`diff`, `clone-state`), testy + audyt read-only | `ZATWIERDZONY` |
| **007D** | UI w `frontend/` (`DiffViewportSvg.tsx`, `DiffPanel.tsx`, dialogi klonowania i porównania, trwała historia w `BottomDock`), `Vitest`/`tsc`/`vite build`, live w przeglądarce, audyt read-only | `ZATWIERDZONY` |

## 4. Stałe zasady bezpieczeństwa i wiarygodności danych
1. **Twarda bramka `ERROR`** — błędy walidacji w stanie bazowym lub docelowym blokują diff i eksport (`DiffBlockedError`); zakaz automatycznej naprawy geometrii.
2. **Brak wymyślonych zer (`null` → `None` / `"brak danych"`)** — gdy metryka (`height_m`, `thickness_m`, `volume_m3`, `gross_wall_surface_m2`, `openings_area_m2`, `net_wall_surface_m2`) jest `None` w którymkolwiek z porównywanych stanów, `delta` wynosi `None`.
3. **Ochrona `APPROVED` i niezmienność źródeł** — `clone_apartment_to_state()` zachowuje `project_id` oraz wszystkie pola `VerificationStatus` i `MeasurementSource` (w tym ochronę `APPROVED`); nie zamienia niejawnie `unknown` na `partition`.
4. **Ostrzeżenia konstrukcyjne** — każda rozbiórka, skrócenie, przesunięcie, zmiana grubości/typu lub przebicie otworem w ścianie `load_bearing` lub `unknown` generuje jawny wpis `StructuralWarning`.
5. **Klauzula robocza i zakaz fałszywych podpisów** — każdy rzut i raport zawiera `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI` (+ `RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU` dla PDF bez skali) i zero grafik podpisów / numerów uprawnień.
6. **Czyste funkcje i zero Shapely w publicznym API** — porównywanie nie mutuje modeli wejściowych; wszystkie wielokąty różnicowe eksponowane są jako niemutowalne krotki `Point2D` / `ScenePoint`.
7. **Jednokrotna inwersja osi Y (`svg_y_down`)** — `build_diff_scene()` wyznacza wspólny `bounds_m` / `viewbox` dla obu stanów i wykonuje odwrócenie osi Y dokładnie raz w `SceneTransformParams`.

## 5. Kontrakty podetapu 007A

### `src/scan2plan/diff_engine.py`
- Enumy / typy: `DiffMode` (`id_and_geometry`, `id_only`), `DiffViewMode` (`demolition`, `new_elements`, `combined`), `MatchMethod` (`id`, `geometry`, `none`), `ChangeKind` (`unchanged`, `modified`, `added`, `removed`), `OpeningChangeKind` (`unchanged`, `modified`, `added`, `removed`, `bricked_up`, `pierced`), `StructuralWarningSeverity` (`WARNING`, `CRITICAL`).
- `DiffOptions`: `mode` (domyślnie `id_and_geometry`), `tolerance_m` (`0.01`, `> 0`), `room_iou_threshold` (`0.5`), `wall_angle_tolerance_deg` (`5.0`), `wall_angle_change_tol_deg` (`0.5`), `wall_axis_distance_tol_m` (`0.25`), `wall_min_overlap_ratio` (`0.3`), `opening_overlap_ratio` (`0.5`), `opening_distance_tol_m` (`0.15`, automatycznie rozszerzane do grubości sparowanej ściany 2-licowej), `coordinate_frame_shift_warn_m` (`2.0`).
- `MetricDelta`: `baseline`, `target`, `delta`, `delta_pct` (`None` gdy brak wartości w którymkolwiek stanie lub dzielenie przez 0; odrzuca `bool`).
- `WallGeometryDiff`: `retained_polygons_m`, `demolished_polygons_m`, `added_polygons_m`, `demolished_area_m2`, `added_area_m2`, `retained_area_m2`, `demolished_length_m`, `added_length_m` (artefakty cieńsze niż `tolerance_m` lub mniejsze niż `max(tolerance_m², 1e-6)` odfiltrowywane morfologicznie).
- `RoomDiff` (z `baseline_label_point_m` i `target_label_point_m`), `WallDiff` (osobne `thickness_m` deklarowane vs `measured_gap_m` geometryczne), `OpeningDiff`, `StructuralWarning` (w tym `LOAD_BEARING_RECLASSIFIED` i ostrzeżenia `bricked_up`), `DiffSummary`, `ApartmentDiff`.
- `DiffSceneDTO`: wspólny `viewbox`, `transform`, `coordinate_system="svg_y_down"`, listy `rooms`, `walls`, `openings`, `draft_notice`, `legend_items`, `structural_warnings`.
- Funkcje publiczne:
  - `compare_apartments(baseline, target, *, options=None, baseline_label=None, target_label=None, baseline_path=None, target_path=None) -> ApartmentDiff`
  - `build_diff_scene(diff, baseline, target, *, view_mode="combined") -> DiffSceneDTO`

### `src/scan2plan/change_history.py`
- `ProjectLineage`: `parent_relative_path`, `parent_state`, `parent_sha256`, `parent_revision`, `cloned_at_utc`, `note`.
- `PersistentChangeEntry`: `entry_id`, `timestamp_utc`, `event_kind` (`saved`, `saved_as`, `cloned_from`, `snapshot_created`, `restored_notice`), `revision`, `sha256`, `summary_pl`, `operation_types`, `affected_element_ids`, `author_label`.
- `SnapshotRecord`: `snapshot_id`, `label`, `note`, `state`, `revision`, `sha256`, `relative_path`, `created_at_utc`, `size_bytes`.
- `ProjectChangeLog`: `schema_version="1.0"`, `project_id`, `linked_relative_path`, `state`, `lineage`, `entries` (limit `500`), `snapshots` (limit `100`), `updated_at_utc`.
- Funkcje publiczne:
  - `sidecar_filename_for_path(linked_relative_path) -> str`
  - `clone_apartment_to_state(apartment, target_state, *, new_name=None) -> Apartment`
  - `append_change_entry(log, entry, *, max_entries=MAX_CHANGE_LOG_ENTRIES) -> ProjectChangeLog`
  - `append_snapshot_record(log, record, *, max_snapshots=MAX_PROJECT_SNAPSHOTS) -> ProjectChangeLog`
  - `create_empty_change_log(apartment, linked_relative_path, *, lineage=None) -> ProjectChangeLog`

## 6. Kryteria akceptacji 007A
1. `compare_apartments(A, A)` raportuje wyłącznie `unchanged`, zerowe delty numeryczne i puste `demolished`/`added`.
2. Antysymetria `compare_apartments(A, B)` vs `compare_apartments(B, A)`: `added ↔ removed`, `bricked_up ↔ pierced`, `demolished_polygons ↔ added_polygons`, zanegowane delty metryk.
3. Niezmienniczość geometryczna dla translacji i obrotu oraz skalowanie `k` / `k²` dla długości i powierzchni (w testach `Hypothesis`).
4. Poprawna propagacja `None` (brak wysokości / grubości → `delta=None`).
5. Tryb `id_only` nie paruje po geometrii; tryb `id_and_geometry` paruje deterministycznie i oznacza `matched_by="geometry"`.
6. Ostrzeżenia konstrukcyjne dla zmian na ścianach `load_bearing` / `unknown` (w tym `CRITICAL` dla usunięcia lub skrócenia `load_bearing`).
7. `DiffBlockedError` przy `ERROR` walidacji w `baseline` lub `target`.
8. `clone_apartment_to_state()` zachowuje `project_id`, `MeasurementSource` i `VerificationStatus` (w tym `APPROVED`).
9. Przenośne fixtures JSON w `tests/fixtures/diff/` (zero odniesień do Pythona/Shapely).
10. Pełne testy `pytest` + `Hypothesis`, czyste `ruff` na nowych modułach i audyt read-only.
