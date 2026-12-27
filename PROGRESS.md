# PROGRESS.md – Scan2Plan AI

- **Aktualna wersja**: **v0.6 – Automatic Documentation** (`ZATWIERDZONY` — `006A–006D` ukończone, wypchnięte na `origin/main` w `d7403cb`; `v0.5` `ZATWIERDZONY` w `4f1addc`, `v0.4.0` w release `0.4.0`).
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

## Następny krok (nowa sesja)
- Rozpocząć w nowej sesji **`/plan v0.7 – Differential Inventory`**:
  - porównanie stanów `archival` / `observed` / `proposed` / `as_built`,
  - rzut wyburzeń, rzut nowych elementów, raport różnic i historia zmian,
  - zachowanie ochrony `APPROVED`, `Apartment` `1.0–1.2` (lub jawne `1.3`, jeśli potrzebne), pełnych testów `pytest` + `Hypothesis` + `Vitest` + niezależnego audytu read-only.
