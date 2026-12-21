# TASK 004 – Interactive Architectural Inventory Editor (v0.4)

**Status:** `ZATWIERDZONY` (v0.4.0) — wszystkie podetapy **TASK 004A–004D** ukończone, zweryfikowane i zatwierdzone przez użytkownika (`157 pytest + 24 Vitest + tsc -b + vite build`, przeglądarka live `0 błędów`, audyty read-only: 004A `12/12`, 004B `17/17 + 2/2`, 004C `12/12 + #N1/#N2`, 004D `11/11 + 9/9` `CLOSED`).

## 1. Cel etapu v0.4
Dostarczenie pierwszej lokalnej aplikacji graficznej **Scan2Plan AI**: parametrycznego edytora inwentaryzacji opartego o deterministyczny silnik edycji w Pythonie, lokalny backend **FastAPI** oraz interaktywny interfejs **React + TypeScript + Vite + Tailwind CSS + komponenty shadcn/ui + Lucide + natywny SVG**.

Zasada nadrzędna: jedynym źródłem prawdy pozostaje zwalidowany model `Apartment` JSON (`schema_version`: `"1.0"`, `"1.1"`, `"1.2"`). Cała matematyka geometryczna, walidacja i ochrona danych działają w Pythonie; frontend odpowiada wyłącznie za prezentację, zoom/pan, zaznaczanie i wizualizację podglądu.

## 2. Podział sekwencyjny na podetapy (004A → 004D)

| Podetap | Zakres | Zależności | Status |
|---|---|---|---|
| **TASK 004A** | Silnik edycji, typowane kontrakty operacji (discriminated union), podgląd konsekwencji (`EditImpactPreview`), ochrona `APPROVED`, rewizje monotoniczne, `Undo/Redo`, `SceneDTO` | v0.1–v0.3 (bez nowych paczek) | `ZATWIERDZONY` |
| **TASK 004B** | Lokalny backend FastAPI (`python -m scan2plan serve`, bind `127.0.0.1`), sesje projektów w `--workspace`, atomowy zapis, eksport DXF/PDF/SVG/JSON, zasoby podkładów | Po odbiorze **004A** + `[web]` (`fastapi`, `uvicorn`, `httpx`) | `ZATWIERDZONY` |
| **TASK 004C** | Frontend `frontend/` (React, TS strict, Vite, Tailwind, shadcn/ui, Lucide, natywny SVG z `data-*-id`), układ 4-panelowy, formularze korekty i podgląd zmian | Po odbiorze **004B** + lokalne `frontend/node_modules` | `ZATWIERDZONY` |
| **TASK 004D** | Kreator nowego projektu (oddzielony `Draft` od `Apartment`), pokoje prostokątne/nieregularne, triangulacja z dalmierza w UI, interaktywna kalibracja i wektoryzacja na podkładzie | Po odbiorze **004C** | `ZATWIERDZONY` |

## 3. Zatwierdzone decyzje architektoniczne
1. **Rozszerzony model operacji geometrycznych (1A z korektą matematyczną)**:
   - Osobne operacje: `move_vertex`, `resize_segment`, `move_coupled_wall_end` (wyłącznie dla jednoznacznie równoległych i wyrównanych końców lic bez zmiany grubości) oraz `translate_wall_rigid` (sztywne przesunięcie całej ściany bez zmiany jej długości i grubości).
   - Operacje właściwości: `update_room`, `update_segment`, `update_wall`, `add_opening`, `update_opening`, `delete_opening`, `set_verification_status`.
   - Wspólny kontrakt JSON (`operation` discriminated union + `expected_revision`) reużywalny w FastAPI, UI i przez przyszłego asystenta AI (v0.5).
2. **Historia i rewizje (2A)**:
   - Niemutowalne snapshoty `Apartment` w pamięci sesji (ograniczony rozmiar historii, bez kopiowania nieskompresowanych obrazów podkładu).
   - Monotoniczny `current_revision` (rośnie także przy `Undo`/`Redo` — stare podglądy stają się nieaktualne).
   - Śledzenie `is_dirty` względem zapisanego stanu bazowego + ochrona przed zatwierdzeniem nieaktualnego `preview_id` / `expected_revision`.
3. **Ochrona zatwierdzonych danych (`APPROVED`)**:
   - Blokada bezpośrednich i pośrednich modyfikacji zatwierdzonych narożników, odcinków, ścian, otworów i wysokości pomieszczeń.
   - Odblokowanie elementu `APPROVED` wyłącznie osobną, świadomą operacją `set_verification_status`.
4. **Spójność `SceneDTO`**:
   - Pojedyncza inwersja osi Y (model: metry X prawo / Y góra → scena SVG: `svg_y_down`, `100 px/m`), współdzielona z `svg_export.py` bez duplikacji obliczeń i bez typów Shapely.
5. **Instalacja i reguły**:
   - Instalacja zależności etapami (004A bez nowych paczek; FastAPI dopiero w 004B; Node/React lokalnie w `frontend/` dopiero w 004C).
   - Zaktualizowany `AGENTS.md` dla etapu v0.4.

## 4. Kryteria odbioru podetapów

### TASK 004A – Editing Engine and Revision Management
- Moduły: `src/scan2plan/edit_operations.py`, `src/scan2plan/edit_history.py`, `src/scan2plan/scene.py`, `src/scan2plan/editor.py`.
- 11 typowanych operacji bez `NaN`/`Infinity`, kompatybilnych z `schema_version` `"1.0"`, `"1.1"`, `"1.2"` (bez wymuszonego podnoszenia wersji schematu).
- `preview_operation` nie mutuje modelu, historii ani rewizji; bezpiecznie obsługuje niepoprawną geometrię bez wyjątku crashującego.
- `apply_operation` / `apply_preview` weryfikuje rewizję, zgodność z podglądem, ochronę `APPROVED` i pełną walidację (`ERROR` zawsze blokuje).
- Niezależny, pełny zestaw testów `pytest` + `Hypothesis` (wszystkie 35 punktów odbiorowych + 109 testów regresji v0.1–v0.3) oraz niezależny audyt QA (read-only).

### TASK 004B – Local FastAPI Backend
- `python -m scan2plan serve --workspace <dir> --port 8000` (domyślnie `127.0.0.1`).
- Kontrola ścieżek i symlinków w `--workspace` (również dla podkładów), brak wildcard CORS, ochrona zapisu przed obcym originem, wykrywanie zewnętrznej zmiany pliku na dysku, atomowy zapis, eksport DXF/PDF/SVG/JSON.
- Testy `TestClient` + regresja.

### TASK 004C – Interactive SVG Editor and User Interface
- `frontend/` (React, TS strict, Vite, Tailwind, lokalne prymitywy shadcn/ui, Lucide, natywny `<svg>`), zero CDN w runtime, działanie offline po buildzie.
- Układ 4-panelowy ze zwijanymi panelami, zoom względem kursora, pan, fit-to-view, stabilne `data-*-id`, przecinek i kropka w liczbach, skróty klawiaturowe, ostrzeżenie o niezapisanych zmianach, przepływ `preview → apply → undo → redo`.
- Weryfikacja: `tsc --noEmit`, `Vitest`, `npm run build` oraz rzeczywista weryfikacja w przeglądarce + zrzuty ekranu.

### TASK 004D – New Project Wizard and Interactive Tracing
- Oddzielny roboczy `Draft` bez osłabiania walidacji `Apartment`.
- Kreator: pusty projekt, pokój prostokątny, pokój nieregularny, triangulacja z dalmierza (istniejący `triangulation.py`), import podkładu PDF/JPG/PNG/DXF, interaktywna kalibracja 2-punktowa + pomiary kontrolne, obrys narożników na podkładzie z opcjonalnym wyłączalnym przyciąganiem.
- Zachowanie uczciwych źródeł i statusów (obrys z podkładu != dalmierz; `archival` != `observed`).
- Implementacja: `src/scan2plan/draft.py`, `workspace.py` (upload/lista podkładów), `api.py` (+8 endpointów `/api/underlays/*` i `/api/draft/preview/*`, upload JSON base64 bez `python-multipart`), `frontend/src/components/NewProjectWizard.tsx`.
- Zasady egzekwowane w kodzie: `vectorize` wymusza `state=archival`, odrzuca każdy status `approved`; podgląd ważny tylko dla danych, z których powstał; przyciąganie domyślnie wyłączone; brak fabrykowania `height_m`; ścieżki podkładu względne (zero ścieżek hosta); rollback plików po nieudanym imporcie.
- Weryfikacja: `157 pytest`, `24 Vitest` (0 ostrzeżeń `act(...)`), `tsc -b`, `vite build`, przeglądarka na żywo `PASS` (`0 błędów konsoli`, `0 HTTP >= 400`), niezależny re-audyt read-only **`11/11 + 9/9 CLOSED`** (`0 CRITICAL / 0 HIGH / 0 MEDIUM`; 3 drobne uwagi `LOW` w backlogu).

## 5. Poza zakresem v0.4
- Nx, Rust, WebAssembly, Tauri, Docker, PostgreSQL, SQLite (v0.8).
- AI, LLM, Whisper, transkrypcja głosowa, zdjęcia (v0.5).
- Eksport DOCX/XLSX (v0.6), inwentaryzacja różnicowa przed/po (v0.7), BIM/IFC (v3.0), klon AutoCAD-a.
