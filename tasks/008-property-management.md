# TASK 008 – Property Management (v0.8)

**Status:** **`ZATWIERDZONY`** — **008A `ZATWIERDZONY`**, **008B `ZATWIERDZONY`**, **008C `ZATWIERDZONY`** (audyt `f26b5046` `ZATWIERDZALNE`, test live GUGiK PASS), **008D `ZATWIERDZONY`** (re-audyt `c69a35b5` `ZATWIERDZALNE`, live w przeglądarce PASS).

## 1. Cel etapu v0.8
Lokalna kartoteka nieruchomości (local-first, offline-first): baza `SQLite` (biblioteka standardowa `sqlite3`) dla budynków, lokali, powiązanych plików inwentaryzacji, dokumentów i kontekstu działki/budynku, błyskawiczne wyszukiwanie `FTS5` (z fallbackiem `LIKE` i składaniem polskich znaków w tym `ł/Ł`) oraz lokalny kontekst `GUGiK / Geoportal` (`ULDK` / `BDOT10k` / ortofotomapa — import offline + opcjonalny fetch HTTPS bez kluczy API, zawsze `unverified`).

## 2. Podjęte decyzje architektoniczne (zatwierdzone 2026-12-28)
1. **Hybrydowy SQLite**: `workspace/catalog/scan2plan.sqlite3` (`WAL`, `foreign_keys=ON`, migracje `schema_migrations`) przechowuje relacje `buildings`, `units`, `unit_documents`, `site_contexts` oraz odbudowywalny indeks `inventory_files`, `dossier_photos_index`, `change_events_index` i `search_index` (`FTS5`). Modele `Apartment` (`1.0–1.2`), `dossiers/`, `history/` i `snapshots/` pozostają kanonicznym źródłem prawdy (+ eksport/import kopii JSON katalogu).
2. **Dwa tryby `GUGiK / Geoportal` (`008B`)**: import offline (`GeoJSON`/`JSON`/`PNG`/`JPG`/`PDF`) + opcjonalny, wyzwalany wyłącznie jawnie fetch online (`allow_network=False` domyślnie, ścisła allow-lista hostów HTTPS, weryfikacja redirectów, limity bajtów/timeout, brak płatnych kluczy API, zawsze `status="unverified"` i `north_angle_deg`).
3. **UI „Kartoteka” (`008D`)**: szeroki modal (wzorzec `DiffPanel.tsx`) uruchamiany z `TopBar` bez utraty bieżącej sesji edytora, z zakładką kontekstu działki i różą wiatrów N–S.

## 3. Podział sekwencyjny (008A → 008D)

| Podetap | Zakres | Status |
|---|---|---|
| **008A** | Aktualizacja `AGENTS.md`, `property_models.py`, `property_db.py` (`sqlite3`, `WAL`, migracje, CRUD, `reindex_workspace()`, `FTS5` + `LIKE`, backup JSON), `tests/test_property_db.py`, audyt read-only | `ZATWIERDZONY` |
| **008B** | `geoportal.py` (offline import + opt-in HTTPS `ULDK`/`ORTO WMS 1.1.1`, ochrona SSRF), rozszerzenie `workspace.py` (`catalog/`, `documents/`, `context/`), `tests/test_geoportal.py`, audyt read-only `ZATWIERDZALNE` | `ZATWIERDZONY` |
| **008C** | `property_api.py` (`APIRouter`), integracja w `api.py` i `cli.py` (`catalog`, `building`, `unit`, `context`), testy `test_property_api.py` + `test_cli_property.py`, audyt read-only `ZATWIERDZALNE`, live GUGiK PASS | `ZATWIERDZONY` |
| **008D** | UI w `frontend/` (`CatalogDialog.tsx`, `SiteContextTab.tsx`, `TopBar.tsx`, `App.tsx`, `types/api.ts`, `lib/api.ts`, `lib/labels.ts`), `Vitest`/`tsc`/`vite build`, live w przeglądarce, re-audyt read-only `ZATWIERDZALNE` | `ZATWIERDZONY` |

## 4. Stałe zasady bezpieczeństwa i wiarygodności danych
- Brak nowych zależności obowiązkowych (stdlib `sqlite3`, zero CDN, zero płatnych API).
- Katalogi `catalog/`, `documents/`, `context/` wykluczone z `list_projects()` i chronione przed dowolnymi symlinkami (także wewnątrz workspace).
- Dane `GUGiK/Geoportal` zawsze oznaczone `unverified`, z CRS, datą pobrania, atrybucją i zastrzeżeniem: *„Dane poglądowe GUGiK/Geoportal – nie zastępują pomiaru geodezyjnego ani dokumentacji projektowej.”*
- Brakujące wartości (`year_built`, `floors_count`, `north_angle_deg`, `geometric_floor_area_m2`) pozostają `None` / `NULL` / `brak danych`.
