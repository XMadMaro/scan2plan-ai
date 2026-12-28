# TASK 010 – Business Pilot (v1.0)

**Status:** **`ZATWIERDZONY`** (`1.0.0`) — **`010A–010D` zatwierdzone przez użytkownika** (`ruff`: `All checks passed!`, `947 pytest`, `61 Vitest`, `tsc` `0`, `vite build`: `447.67 kB < 500 kB`, live UI `10/10 PASS`, re-audyt read-only runda 2 `0272b2dc`: **`ZATWIERDZALNE`**).

## 1. Cel etapu v1.0
Deterministyczny, w 100% lokalny (offline) moduł pilotażowy do przeprowadzenia, zmierzenia i zaraportowania rzeczywistego pilotażu **Scan2Plan AI** na prawdziwych mieszkaniach (**dalmierz laserowy + Android**, bez wymogu LiDAR), a następnie z udziałem architekta i inspektora.

Realizuje oba punkty z `ROADMAP.md`:
1. Testy na rzeczywistych mieszkaniach z udziałem architekta i inspektora (checklista terenowa, sprzęt, metoda pozyskania, dziennik uwag).
2. Pomiar dokładności, czasu pracy, oszczędności i raport pilotażowy (wyłącznie na realnych danych — zero wymyślonych oszczędności czy norm).

## 2. Zatwierdzone decyzje architektoniczne (2026-12-28)
1. **Zakres:** pełny pakiet **`010A–010D`** + 1-stronicowy protokół terenowy `docs/pilot_protocol_pl.md`.
2. **Brak mutacji `Apartment` (`1.0–1.2`):** przypadki pilotażowe przechowywane w osobnym katalogu sidecar `workspace/pilots/<case_id>.json` (`schema_version = "1.0"`, wykluczonym z `/api/projects` i indeksu `property_db`).
3. **Domyślne progi informacyjne:** `length_tolerance_mm = 20.0` (`±20 mm`) i `area_tolerance_pct = 1.0` (`±1,0%`), `informational_only = True` (wyraźnie nie są normą prawną).
4. **Czyste metryki czasu (bez stawek PLN):** oszczędności (`min`, `%`) liczone wyłącznie nad wpisami z jawnie podanym `baseline_minutes` + `baseline_source`; brak bazy → `None` (`brak danych`).
5. **Reużycie rdzenia:** `compare_apartments()` (`diff_engine.py`), `calculate_apartment_metrics()` (`geometry.py`), `_ensure_unicode_fonts()` (`pdf_export.py`), `sanitize_excel_text()` (`documentation.py`), `_content_disposition()` (`property_api.py`), `<LazyErrorBoundary>` (`App.tsx`).
6. **UI (`010D`):** przycisk `Pilot` w `TopBar.tsx` (ikona + etykieta `hidden 2xl:inline`), lazy-loaded `PilotDialog.tsx` (`React.lazy` + `LazyErrorBoundary`, główny chunk `< 500 kB`).

## 3. Podział sekwencyjny (`010A → 010D`)

| Podetap | Zakres | Status |
|---|---|---|
| **010A** | `pilot_models.py`, `pilot_engine.py`, `tests/test_pilot_engine.py`, `tests/test_pilot_properties.py` (`Hypothesis`), `ruff` | `ZATWIERDZONY` |
| **010B** | `pilot_export.py` (`JSON`/`CSV`/`PDF` + opcjonalny `XLSX` `[docs]`), `docs/pilot_protocol_pl.md`, `tests/test_pilot_exports.py` | `ZATWIERDZONY` |
| **010C** | `workspace.py` (`pilots/`), `pilot_api.py` (`APIRouter /api/pilots`), integracja `api.py`/`cli.py`, `tests/test_pilot_api.py`, `tests/test_cli_pilot.py` | `ZATWIERDZONY` |
| **010D** | Lazy-loaded `PilotDialog.tsx`, `TopBar.tsx`, `App.tsx`, `types/api.ts`, `lib/api.ts`, `lib/labels.ts`, `PilotDialog.test.tsx`, `tsc`/`Vitest`/`vite build`, live UI `10/10 PASS`, re-audyt read-only `ZATWIERDZALNE` | `ZATWIERDZONY` |

## 4. Stałe zasady wiarygodności i bezpieczeństwa
- Brak wartości wejściowej → `None` (`brak danych`), nigdy `0.0`.
- Oszczędności czasu liczone **wyłącznie na parowanym podzbiorze** wpisów z `baseline_minutes` (nigdy przez odejmowanie pełnego czasu rzeczywistego od niepełnej bazy).
- Raporty oznaczone jako `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI` oraz `RAPORT PILOTAŻOWY – NIE ZASTĘPUJE FORMALNEGO ODBIORU BUDOWLANEGO`.
- Zero fałszywych podpisów, pieczątek i numerów uprawnień; flaga `ready_for_rollout_review` ma charakter wyłącznie informacyjny.
