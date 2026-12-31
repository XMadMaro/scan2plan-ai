# ROADMAP.md – Scan2Plan AI

Aktualny etap: **v1.2 – Android and non-LiDAR devices** (`012A–012C ZATWIERDZONY`, `012D REVIEW` — APK zbudowany, test na fizycznym Redmi Note 15 po stronie użytkownika; bazowe `v1.0` `1.0.0`, `v0.9` `0.9.0`, `v0.8` `0.8.0`, `v0.7.1`, `v0.7`, `v0.6`, `v0.5`, `v0.4` `0.4.0` `ZATWIERDZONY`).

## v0.1 – Geometry Core `[UKOŃCZONY – REVIEW]`
- Python 3.12, Pydantic v2, JSON, Shapely.
- Walidacja geometrii pojedynczego pomieszczenia i spójności danych.
- Deterministyczne obliczenia (długości, powierzchnia, obwód, kubatura, powierzchnia ścian brutto, punkty wzdłuż odcinków).
- Podstawowy eksport DXF (`ezdxf`, R2010, mm) z weryfikacją i audytem.
- Poglądowy wektorowy PDF z polskimi znakami i weryfikacją (`pypdf`).
- CLI (`validate`, `inspect`, `export`) oraz testy `pytest` + `Hypothesis`.

## v0.2 – Architectural Geometry `[UKOŃCZONY – REVIEW]`
- Wiele pomieszczeń z kontrolą braku nakładania.
- Fizyczne ściany o niezerowej grubości (`room_boundary`, `wall_face`, `wall_axis`, `wall_geometry`).
- Drzwi, okna, otwory oraz powierzchnia ścian brutto i netto.
- Wymiarowanie i symbole CAD (warstwy `A-DOOR`, `A-WINDOW`, `A-DIMENSIONS`).
- Eksport wektorowy SVG ze stabilnymi atrybutami `data-*-id`.
- Eksport PDF w rzeczywistej skali (1:20, 1:50, 1:100) z podziałką liniową i ochroną przed przepełnieniem arkusza.
- Moduł triangulacji pomiarów z dalmierza (długości boków + przekątne -> współrzędne `(x, y)`).

## v0.3 – Archived Floor Plans `[ZATWIERDZONY]`
- Import PDF, JPG, PNG, DXF.
- Kalibracja skali i pomiary kontrolne.
- Ręczna wektoryzacja z archiwalnym rzutem jako podkład.

## v0.4 – Interactive Editor `[ZATWIERDZONY – 0.4.0]`
- **004A `[ZATWIERDZONY]`**: Deterministyczny silnik edycji (`edit_operations.py`, `editor.py`, `edit_history.py`, `scene.py`), 11 typowanych operacji, podgląd konsekwencji, ochrona `APPROVED`, rewizje monotoniczne, `Undo/Redo`, `SceneDTO`.
- **004B `[ZATWIERDZONY]`**: Lokalny backend FastAPI (`workspace.py`, `api.py`, CLI `serve` wyłącznie na loopback `127.0.0.1`/`localhost`/`::1`, `--workspace`), 16 endpointów `/api/*`, ochrona Host/Origin/Referer/CORP/CSRF, kontrola ścieżek i pętli symlinków, wykrywanie zewnętrznych zmian pliku, zapis atomowy, eksport DXF/PDF/SVG/JSON.
- **004C `[ZATWIERDZONY]`**: Frontend `frontend/` (React 19 + TypeScript `strict` + Vite 6 + Tailwind CSS v4 + lokalne prymitywy w konwencji shadcn/ui + Lucide + natywny `<svg>` z `data-*-id`), działanie 100% offline po buildzie, układ 4-panelowy, formularze 11 operacji z obsługą `,`/`.`, wyrównana nakładka `proposed_scene`, `Undo/Redo`, skróty klawiaturowe, ochrona niezapisanych zmian i `EXTERNAL_FILE_CONFLICT`.
- **004D `[ZATWIERDZONY]`**: Kreator nowego projektu (`draft.py`, oddzielony `Draft` od `Apartment`): Prostokąt / Nieregularny / Dalmierz (triangulacja) / Podkład archiwalny (import PDF·PNG·JPG·DXF → kalibracja 2-punktowa + pomiary kontrolne → obrys wielu pokoi, przyciąganie opcjonalne i domyślnie wyłączone), upload JSON base64 bez `python-multipart`, obrys z podkładu zawsze `archival` + `UNVERIFIED`.

## v0.5 – Audio and AI `[ZATWIERDZONY]`
- **005A `[ZATWIERDZONY]`**: kontrakty i walidator propozycji AI, adapter Ollama tylko przez loopback (`tasks/005-audio-and-ai.md`).
- **005B `[ZATWIERDZONY]`**: odczyt nagrań (`ffmpeg`), opcjonalne Gemini z własnym kluczem (domyślnie wyłączone), polecenia `transcribe` i `propose`; zweryfikowane na żywo (`gemini-3.5-flash-lite` `19/19` odpowiedzianych, `gemini-transcribe-1` `113,4 s` / `2,12 s` / `6/6` liczb).
- **005C `[ZATWIERDZONY]`**: 8 endpointów FastAPI (import/lista nagrań, transkrypcja/edycja, propozycje AI i `register_preview` na bieżącej rewizji; re-audyt `ZATWIERDZALNE`, `771 passed`).
- **005D `[ZATWIERDZONY]`**: panel „Notatki / Asystent” w `BottomDock` (`31 Vitest`, `tsc`/`vite build`, `771 pytest`, re-audyt `ZATWIERDZALNE`, przeglądarka live `10/10 PASS` bez klucza API).
- Nagrania głosowe i audio z filmów.
- Lokalny LLM (Ollama); lokalna transkrypcja (`faster-whisper`) do decyzji.
- Structured JSON, powiązanie wypowiedzi z elementami, propozycje operacji i zatwierdzanie przez użytkownika.

## v0.6 – Automatic Documentation `[ZATWIERDZONY]`
- **006A `[ZATWIERDZONY]`**: kontrakty `DocumentationDossier` (osobny plik poza `Apartment` `1.0–1.2`, kluczowany po ścieżce/hashu pliku), sanitizator XML/Excel, eksport i weryfikacja `XLSX` (6 arkuszy, re-audyt `ZATWIERDZALNE`, `14 passed` / `782` regresja; `tasks/006-automatic-documentation.md`).
- **006B `[ZATWIERDZONY]`**: eksport `DOCX` (karta lokalu, opis techniczny, protokół, rzut 2D Pillow) i foto `PDF` (EXIF transpose + pełny strip EXIF/GPS/XMP/IPTC/ICC/COM; re-audyt `ZATWIERDZALNE`, `7 passed`).
- **006C `[ZATWIERDZONY]`**: transakcyjny `ZIP` (`manifest.json` SHA-256, `testzip()`), wydzielony `docs_api.py` (`APIRouter`), wspólny helper w `workspace.py` (`dossiers/`, `photos/`), CLI `export-docs` / `export-package`; re-audyt `ZATWIERDZALNE`, `803 passed`.
- **006D `[ZATWIERDZONY]`**: UI w `frontend/` (`ExportDialog` rozszerzony o `DOCX`/`XLSX`/`Foto PDF`/`ZIP` + `DossierDialog` „Dokumentacja i zdjęcia lokalu”); `38 Vitest`, `tsc`, `vite build`, re-audyt `ZATWIERDZALNE`, przeglądarka live `9/9 PASS`.

## v0.7 – Differential Inventory `[ZATWIERDZONY]`
- **007A `[ZATWIERDZONY]`**: `diff_engine.py` (2-stopniowe deterministyczne parowanie, geometria `demolished`/`added`/`retained`, ostrzeżenia konstrukcyjne, `DiffSceneDTO`), `change_history.py`, fixtures JSON, `Hypothesis`, re-audyt `ZATWIERDZALNE`.
- **007B `[ZATWIERDZONY]`**: `diff_svg_export.py`, `diff_dxf_export.py`, `diff_pdf_export.py`, `diff_docs_export.py` (opcjonalne `[docs]`), rozszerzenie `package_export.py` o `export_diff_package()`, re-audyt `ZATWIERDZALNE`.
- **007C `[ZATWIERDZONY]`**: `workspace.py` (`history/`, `snapshots/`, `clone_project_state()`), wydzielony `diff_api.py` (`APIRouter`), CLI (`clone-state`, `diff`), testy regresyjne + re-audyt `ZATWIERDZALNE`.
- **007D `[ZATWIERDZONY]`**: frontend (`DiffViewportSvg.tsx`, `DiffPanel.tsx`, `CloneStateDialog.tsx`, trwała historia i snapshoty w `BottomDock`, responsywny `TopBar`); `43 Vitest`, `tsc`, `vite build`, `864 pytest`, przeglądarka live `1106×800`/`1440×900`, re-audyt `ZATWIERDZALNE`.
- Porównanie stanów (`archival`, `observed`, `proposed`, `as_built`).
- Rzut wyburzeń, rzut nowych elementów, raport różnic i historia zmian.

## v0.8 – Property Management `[ZATWIERDZONY]`
- **v0.7.1 `[ZATWIERDZONY]`**: Hardening pass (`Batch 1` + `Batch 2`: `REJECTED_ELEMENT` split, źródła kalibracji/triangulacji, pośrednia ochrona `APPROVED`, `RESERVED_DIRECTORY`, limity uploadu/DXF/PDF/ZIP, `890 passed`, re-audyt `ZATWIERDZALNE`).
- **008A `[ZATWIERDZONY]`**: `property_models.py`, `property_db.py` (stdlib `sqlite3`, `WAL`, `foreign_keys=ON`, `FTS5` + fallback `LIKE`, backup JSON), `tests/test_property_db.py`, re-audyt `ZATWIERDZALNE`.
- **008B `[ZATWIERDZONY]`**: `geoportal.py` (GRS80 ↔ `EPSG:2180`, import offline, opt-in HTTPS `ULDK` + `ORTO WMS 1.1.1`, ochrona SSRF, `unverified`), storage `catalog/`/`documents/`/`context/` w `workspace.py`, `tests/test_geoportal.py`, re-audyt `ZATWIERDZALNE`.
- **008C `[ZATWIERDZONY]`**: `property_api.py` (`/api/catalog`), integracja `api.py`/`cli.py`, testy `test_property_api.py` + `test_cli_property.py`, re-audyt `ZATWIERDZALNE`, test live `GUGiK/Geoportal` (`ULDK by_id`/`by_xy` + `ORTO WMS 1.1.1` PASS; naprawione `NETWORK_TIMEOUT`/`TLS_ERROR`/`NETWORK_ERROR` i `safe=","`).
- **008D `[ZATWIERDZONY]`**: UI „Kartoteka” (`CatalogDialog.tsx`, `SiteContextTab.tsx`, `TopBar.tsx`, `App.tsx`, `types/api.ts`, `lib/api.ts`, `lib/labels.ts`), `50 Vitest`, `tsc`, `vite build`, weryfikacja live w przeglądarce (`1440×900`, `1106×800`), re-audyt `ZATWIERDZALNE`.
- SQLite, budynki, lokale, kartoteki, zdjęcia, dokumenty, historia inwentaryzacji i wyszukiwanie.
- Kontekst działki i budynku z otwartych, lokalnie zapisywanych danych GUGiK / Geoportal (`ULDK` / `BDOT10k` / ortofotomapa, orientacja północ–południe, status `unverified` – bez kluczy płatnych API).

## v0.9 – Quantity Takeoff `[ZATWIERDZONY]`
- **009A `[ZATWIERDZONY]`**: `takeoff_models.py`, `takeoff_engine.py`, `tests/test_takeoff_engine.py`, `tests/test_takeoff_properties.py` (`Hypothesis`), domyślny zapas `0%` + preset `+10/+7/+10/+5/+5/+5%`, `exact_net` + próg KNR, wskaźniki informacyjne `PN-70/B-02365` / `PN-ISO 9836` (2.5D), czysty przedmiar bez cen, re-audyt `ZATWIERDZALNE`.
- **009B `[ZATWIERDZONY]`**: `takeoff_xlsx_export.py` (5 arkuszy `XLSX` z gardem kompletności + atomowe `CSV` UTF-8 BOM i `JSON`, puste kolumny ręcznych cen `PLN`), `tests/test_takeoff_exports.py`, re-audyt `ZATWIERDZALNE`.
- **009C `[ZATWIERDZONY]`**: sidecar `takeoffs/` w `workspace.py` + wykluczenie w `property_db.py`, `takeoff_api.py` (`APIRouter`), integracja `api.py` i CLI `takeoff`, testy `test_takeoff_api.py` + `test_cli_takeoff.py`, re-audyt `ZATWIERDZALNE`.
- **009D `[ZATWIERDZONY]`**: lazy-loaded `TakeoffDialog.tsx` (`React.lazy` + `LazyErrorBoundary`, główny chunk Vite `444.55 kB < 500 kB`), `TopBar.tsx` (`Przedmiar`), `App.tsx`, `types/api.ts`, `lib/api.ts`, `lib/labels.ts`, `TakeoffDialog.test.tsx` (`8` testów) + `LazyErrorBoundary.test.tsx` (`1` test), `ruff` (`All checks passed!` na `v0.9`), `929 pytest`, `tsc`/`59 Vitest`/`vite build`, live UI `12/12 PASS`, re-audyty `ZATWIERDZALNE`.
- Powierzchnie podłóg, sufitów i ścian netto (po odjęciu otworów).
- Zestawienia materiałów (tynki, malowanie, płytki, listwy, rozbiórki) i przedmiary XLSX.

## v1.0 – Business Pilot `[ZATWIERDZONY]`
- **010A `[ZATWIERDZONY]`**: `pilot_models.py`, `pilot_engine.py` (reużycie `compare_apartments()`, progi informacyjne `±20 mm` / `±1,0%`, oszczędności wyłącznie dla parowanego podzbioru z `baseline_minutes` + `baseline_source`, brak stawek PLN), `test_pilot_engine.py`, `test_pilot_properties.py` (`Hypothesis`).
- **010B `[ZATWIERDZONY]`**: `pilot_export.py` (`JSON`/`CSV` UTF-8 BOM/`PDF` ReportLab+`pypdf`/opcjonalny `XLSX` `[docs]`, polskie etykiety, formula-injection guard, `DRAFT`/`RAPORT PILOTAŻOWY`), `docs/pilot_protocol_pl.md` (pod Android + dalmierz laserowy), `test_pilot_exports.py`.
- **010C `[ZATWIERDZONY]`**: `workspace.py` (`pilots/` z `_file_lock`, wykluczenie z `/api/projects` i `property_db`, guard symlinków/nazw Windows/`.json`), `pilot_api.py` (`APIRouter /api/pilots`), integracja `api.py`/`cli.py` (`scan2plan pilot`), `test_pilot_api.py`, `test_cli_pilot.py`.
- **010D `[ZATWIERDZONY]`**: lazy-loaded `PilotDialog.tsx` (`React.lazy` + `LazyErrorBoundary`, `isDirty` guard, 2-etapowe usuwanie, usuwanie pojedynczych wierszy, główny chunk Vite `447.67 kB < 500 kB`), `TopBar.tsx` (`Pilot`/`Porównaj` `hidden 2xl:inline`), `App.tsx`, `PilotDialog.test.tsx`, `ruff`/`947 pytest`/`tsc`/`61 Vitest`/`vite build`, live UI `10/10 PASS` (`1440×900`, `1280×800`, `1106×800`), re-audyt `ZATWIERDZALNE`.
- Testy na rzeczywistych mieszkaniach z udziałem architekta i inspektora.
- Pomiar dokładności, czasu pracy, oszczędności i raport pilotażowy.

## v1.1 – Apple RoomPlan
- SwiftUI, LiDAR, RoomPlan, ARKit, import skanu z pomiarami kontrolnymi.

## v1.2 – Android and non-LiDAR devices `[012A–012C ZATWIERDZONY, 012D REVIEW]`
- **012A `[ZATWIERDZONY]`**: `mobile_capture_models.py` (ścisłe modele zagnieżdżone bez `NaN`/`Inf`/`bool`, `check_tolerance_m <= 0.1`), `room_stitching.py` (sztywne `SE(2)` z obsługą CW↔CCW i niejednakowych krawędzi, bez zgadywania `wall_thickness_m` i bez auto-naprawy pętli, `arcore_corners` → `ARCORE`/`UNVERIFIED`), `ble_rangefinder.py` (zakotwiczony `generic_ascii`, `float32 LE`, bez zgadywania protokołu Parkside), testy + `Hypothesis`.
- **012B `[ZATWIERDZONY]`**: `capture_io.py` (`.s2p-capture.zip`, strumieniowy CRC-32 bez `testzip()`, Zip Slip/symlink/Zip Bomb/szyfrowany ZIP, SHA-256, `sanitize_photo_bytes()` strip EXIF/GPS, backup + rollback z `post_commit_hook`), `capture_api.py` (`/api/captures`), integracja `api.py`/`cli.py` (`scan2plan capture`), testy API/bezpieczeństwa/CLI.
- **012C `[ZATWIERDZONY]`**: lazy-loaded `CaptureImportDialog.tsx` (`27.37 kB`, główny chunk `449.75 kB < 500 kB`) z `NewProjectWizard` (bez zmian w `TopBar`), tryb `.s2p-capture.zip`/`.json` (USB/ręczny Dysk Google, offline) oraz ręczne łączenie pokoi Parkside (bez BT), live UI `6/6 PASS`, re-audyt runda 2 `ZATWIERDZALNE`.
- **012D `[REVIEW]`**: natywna aplikacja Android (`android/`, **v3.6**: Kotlin + Jetpack Compose + CameraX + opcjonalny ARCore `1.54.0` 3D wireframe z blokadą płaszczyzny podłogi `±8 cm`, strażnikiem orientacji we wnękach, pomiarem sufitu `↑` pod **Samsung Galaxy A51 5G** + szybka korekta ściany AR / `Cofnij` / `Przepisz na dalmierz Parkside` z pustymi polami i `arHeightHint` + szkic 2D palcem `3–40` pkt pod **Redmi Note 15** / **Parkside**, zero `INTERNET`, `RECORD_AUDIO` offline `.m4a`, trwały zapis `draft_v1.json` przez overlay `Box`, `app-debug.apk` `21M`, `31/31` testów JVM, parzystość `Kotlin → Python`, re-audyt v3.6 runda 2 `ZATWIERDZALNE`, APK zaktualizowany na Dysku Google).

## v2.0 – Experimental Video Reconstruction
- OpenCV, Open3D, COLMAP (SfM / Visual SLAM / estymacja głębi z MP4) – moduł badawczo-rozwojowy.

## v2.1 – Desktop and Enterprise
- Ocena Tauri 2, tryb offline, PostgreSQL, wielostanowiskowość, uprawnienia, audyt, wdrożenia on-premise.

## v3.0 – Shared Geometry and BIM
- Ocena Rust + WebAssembly + PyO3 (współdzielony silnik geometryczny).
- IFC (`IfcOpenShell`), BIM, Three.js, cyfrowy model budynków.
- Bryła 3D budynku (zewnętrzna): lokalny import otwartych danych `CityGML LoD1/LoD2` oraz weryfikacja chmurą punktów `ALS LiDAR` (`.laz`) z Geoportalu/GUGiK (zgodne z `local-first`, legalny eksport lokalny, status `unverified` – nie zastępuje pomiaru geodezyjnego).
- Opcjonalne tło poglądowe online: Google Maps Photorealistic 3D Tiles (wyłącznie jako niecache'owany podgląd wizualny z osobnym kluczem API; zakaz trwałego zapisu/ekstrakcji siatki 3D i użycia jako źródła prawdy geometrycznej).

## Backlog inspiracji UX / rozszerzeń (po v1.0, `local-first`)
- Pływający podgląd 2.5D (PiP) obok rzutu 2D oparty wyłącznie na rzeczywistych `height_m` (brak wysokości = płaski obrys, bez zgadywania `2,7 m`).
- Szybkie przełączniki przy krawędzi płótna: jednostki prezentacji (`m` / `cm` / `mm`, model zawsze w `m`), siatka, przyciąganie (domyślnie wyłączone na podkładzie), wymiary.
- Warstwy robocze i branżowe: osobne eksporty warstw (`ściany`/`otwory`/`wymiary`/`etykiety`), przełącznik „Pomiń tekst/adnotacje” przy imporcie DXF/podkładu oraz przyszły sidecar punktów instalacji (elektryka, wod-kan, oświetlenie) z `MeasurementSource` i `VerificationStatus`.
- Rozszerzenie ekranu startowego `Nowy projekt`: opcjonalne puste szablony typowych układów (np. kawalerka / 2–3 pokoje) wyłącznie jako szkic startowy (`unverified`) oraz 1-klikowe przejścia między modułami bez ręcznego pobierania i ponownego wgrywania pliku.
- Poza zakresem (świadomie odrzucone względem `floor-plan.ai`): `Text-to-Plan` / generowanie geometrii z obrazu AI jako źródło prawdy, chmura, logowanie, kredyty/paywall na DXF, `Virtual Staging` i domyślne dopisywanie brakujących wymiarów.
