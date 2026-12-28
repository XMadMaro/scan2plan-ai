# TASK 009 – Quantity Takeoff (v0.9)

**Status:** **`ZATWIERDZONY`** (`0.9.0`) — **009A `ZATWIERDZONY`**, **009B `ZATWIERDZONY`**, **009C `ZATWIERDZONY`**, **009D `ZATWIERDZONY`** (re-audyty `79e3bed9` + `af5d9a42`: `ZATWIERDZALNE`, `929 pytest`, `59 Vitest`, live UI PASS).

## 1. Cel etapu v0.9
Deterministyczny przedmiar ilościowy (`Quantity Takeoff`) oparty na istniejącym rdzeniu geometrycznym (`calculate_apartment_metrics()`), silniku różnicowym (`compare_apartments()`) i wzorcu eksportu `XLSX` z `v0.6`:
- powierzchnie podłóg, sufitów płaskich (model 2.5D bez skosów), ścian brutto/otwory/netto,
- zestawienia robót i materiałów (tynki, malowanie, płytki podłogowe i ścienne z dokładnym przecięciem otworu przy `tile_height_m`, okładziny podłogowe, listwy przypodłogowe),
- rozbiórki, zamurowania i wykucia przenoszące `structural_type` i ostrzeżenia `CRITICAL`/`WARNING` z `v0.7`,
- eksport `JSON`/`CSV` (bez dodatkowych zależności) oraz `XLSX` (opcjonalna grupa `[docs]`, 5 arkuszy, formuły z gardem kompletności, pusta kolumna na ręczne ceny jednostkowe).

## 2. Podjęte decyzje architektoniczne (zatwierdzone `AAA`, 2026-12-28)
1. **Domyślny zapas materiałowy (`waste_pct`)**: **`0%`** (czysta geometria) + gotowy preset 1-kliknięciem (`płytki +10%`, `okładzina podłogowa +7%`, `listwy +10%`, `farby/tynki +5%`).
2. **Odliczanie otworów i redukcja wysokości**: domyślnie czysta geometria netto + opcjonalny próg KNR (`deduction_threshold_m2`, np. `1,0 m²` dla tynków/malowania — nie odejmuj otworów `≤ próg`) oraz informacyjny wskaźnik redukcji wysokości dla niskich płaskich pomieszczeń (`PN-70/B-02365` / `PN-ISO 9836` z jawną uwagą o braku skosów w modelu 2.5D).
3. **Ceny jednostkowe**: czysty przedmiar ilościowy — brak cen w modelu danych; w eksporcie `XLSX` pusta kolumna do ręcznego wpisania przez użytkownika.
4. **Brak mutacji `Apartment` `1.0–1.2`**: profil wykończeń (`TakeoffProfile`) przechowywany w osobnym pliku sidecar `workspace/takeoffs/<slug>_<hash>.json` (jak `dossiers/` z `v0.6`).

## 3. Podział sekwencyjny (`009A → 009D`)

| Podetap | Zakres | Status |
|---|---|---|
| **009A** | `takeoff_models.py`, `takeoff_engine.py`, `tests/test_takeoff_engine.py`, `tests/test_takeoff_properties.py` (`Hypothesis`), `ruff`, re-audyt read-only `ZATWIERDZALNE` | `ZATWIERDZONY` |
| **009B** | `takeoff_xlsx_export.py` (5 arkuszy + `verify_takeoff_xlsx()`) + eksport `JSON`/`CSV` (UTF-8 BOM), testy (bez `[docs]`, formula injection, `None`, `REJECTED`), audyt read-only | `ZATWIERDZONY` |
| **009C** | `workspace.py` (`takeoffs/` + wykluczenie w `property_db.py`), `takeoff_api.py` (`APIRouter`), integracja `api.py` i CLI `takeoff`, testy, audyt read-only | `ZATWIERDZONY` |
| **009D** | Lazy-loaded `TakeoffDialog.tsx` (`React.lazy` + `LazyErrorBoundary`, główny chunk `< 500 kB`), `TopBar.tsx`, `App.tsx`, `types/api.ts`, `lib/api.ts`, `lib/labels.ts`, `59 Vitest`/`929 pytest`/`tsc`/`vite build`, live w przeglądarce, re-audyty read-only `ZATWIERDZALNE` | `ZATWIERDZONY` |

## 4. Stałe zasady wiarygodności danych i bezpieczeństwa
- Brak `room.height_m` lub `opening.height_m` → zależne pozycje zostają `None` (`brak danych`); sumy końcowe używają gardu kompletności (nigdy `0` zamiast `None`).
- Listwy przypodłogowe = `perimeter_m - sum(width_m dla DOOR/PASSAGE oraz WINDOW z sill_height_m == 0)`; okno bez `sill_height_m` nie jest odejmowane i zgłasza ostrzeżenie `WINDOW_SILL_HEIGHT_UNKNOWN`.
- Przy `tile_height_m` na ścianach otwór odejmuje się wyłącznie na wysokości jego realnego przecięcia `[opening_bottom, opening_top] ∩ [0, tile_height_m]` (dla `WINDOW` wymagany `sill_height_m` — gdy brak, ostrzeżenie i `None`).
- Rozbiórki i zamurowania przenoszą `structural_type` (`unknown` / `load_bearing` / `partition`) oraz ostrzeżenia `CRITICAL`/`WARNING` z `ApartmentDiff`; objętość rozbiórki (`m³`) liczona wyłącznie przy znanej grubości i wysokości.
- Błędy walidacji `ERROR` oraz elementy `REJECTED` twardo blokują eksport przedmiaru (`report_with_rejected_errors()`).
