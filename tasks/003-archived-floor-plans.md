# TASK 003 – Archived Floor Plans (v0.3)

**Status:** `REVIEW` (implementacja v0.3 ukończona zgodnie z decyzjami `A / A / A` + zamknięto 9 ustaleń audytu QA oraz 3 uwagi brzegowe re-audytu `NEW-1..3`; 109 testów zielonych – gotowe do odbioru).

## 1. Cel etapu
Rozszerzenie **Scan2Plan AI** (`v0.2` → `v0.3`) o import archiwalnych rzutów mieszkań (`PDF`, `JPG`, `PNG`, `DXF`) jako niemodyfikowanego podkładu referencyjnego, deterministyczną kalibrację skali z pomiarami kontrolnymi (cross-check) oraz ręczną wektoryzację do wersjonowanego modelu `Apartment` JSON (`schema_version: "1.2"`, domyślnie `state: "archival"`).

Zachowana pełna kompatybilność wsteczna dla `schema_version: "1.0"` i `"1.1"` oraz wszystkich **82 istniejących testów regresji**.

```mermaid
flowchart LR
    RAW["Archiwalny rzut\n(PDF / JPG / PNG / DXF)"] --> IMP["underlay_import.py\n(SHA-256, metadane, rasteryzacja PDF,\nekstrakcja warstw DXF)"]
    IMP --> UND["underlay.json\n(FloorPlanUnderlay)"]
    UND --> CAL["calibration.py\n(2 punkty -> skala, obrót,\nkontrola krzyżowa & anizotropia)"]
    CAL --> CUND["calibrated_underlay.json\n(scale_m_per_unit, status,\nmax_discrepancy_m)"]
    CUND --> VEC["vectorization.py\n(punkty na podkładzie ->\nmetry X prawo, Y góra)"]
    VEC --> APT["apartment.json (v1.2)\n(state=archival, source=imported_*,\nstatus=unverified)"]
    APT --> VAL["validation.py + export\n(DXF / PDF / SVG / JSON\n+ opcjonalny overlay.svg)"]
```

## 2. Architektura i zasady wiarygodności danych

### 2.1. Bezpieczny import podkładów (`src/scan2plan/underlay_import.py`, `src/scan2plan/dxf_import.py`)
- **Plik źródłowy tylko do odczytu**: zakaz modyfikowania oryginału; obliczanie `sha256` z dokładnych bajtów pliku wejściowego.
- **Obsługiwane formaty**:
  - `PNG`, `JPG`/`JPEG` (z użyciem `pillow`, już zainstalowanego w `.venv` — do jawnego wpisania w `pyproject.toml`): korekcja orientacji EXIF (`ImageOps.exif_transpose`), blokada bomb dekompresyjnych (`MAX_IMAGE_PIXELS` + limit rozdzielczości), odczyt `(width_px, height_px)`.
  - `PDF`: odczyt metadanych (`pypdf`: liczba stron, `mediabox`/`cropbox` w pt i mm, wykrycie szyfrowania, walidacja `1 <= page <= page_count`). Rasteryzacja strony do PNG przy jawnym `dpi` (domyślnie `150`, zakres `72..600`, limit pikseli) przez systemowy `pdftoppm` (`poppler-utils`), z fallbackiem ekstrakcji osadzonego obrazu i czytelnym błędem na Windows przy braku `pdftoppm`. Opcjonalna obsługa deklarowanej skali z tabelki (`--declared-scale 50` → `meters_per_pt = (50 / 1000) * (25.4 / 72)`), **zawsze ze statusem `UNVERIFIED`** do czasu potwierdzenia pomiarem kontrolnym.
  - `DXF` (`ezdxf`): odczyt `$INSUNITS`, warstw, zakresu współrzędnych (`bounds`), zliczanie obsługiwanych (`LINE`, `LWPOLYLINE`, `POLYLINE`) i nieobsługiwanych encji (`ARC`, `CIRCLE`, `SPLINE`, `INSERT`, raportowane jawnie jako `WARNING`/`INFO`). **Zakaz zgadywania jednostek**, gdy `$INSUNITS == 0` (unitless) — wymagane jawne `--units` albo późniejsza kalibracja 2-punktowa.
- **Zakaz deklarowania obsługi DWG** (brak zweryfikowanego lokalnego konwertera open-source).

### 2.2. Deterministyczna kalibracja skali i pomiary kontrolne (`src/scan2plan/calibration.py`)
- **Model transformacji**: czyste funkcje matematyczne (pełna precyzja `float`, brak zależności od NumPy/OpenCV/Shapely w publicznym API):
  - `image_px` / `pdf_pt`: oś Y skierowana w dół → jawna inwersja `y_flipped = height - y` przed obrotem i skalowaniem.
  - `pdf_raster_png`: spójne powiązanie `pt <-> px` przez dokładny współczynnik `dpi / 72.0`.
  - `dxf`: oś Y już skierowana w górę (brak inwersji).
- **Kalibracja 2-punktowa**: dwa punkty referencyjne `(p1, p2)` w przestrzeni podkładu + rzeczywista zmierzona odległość `known_distance_m` (+ źródło i status weryfikacji) → izotropowa skala `meters_per_unit = known_distance_m / dist(p1, p2)`.
  - Opcjonalne wyrównanie obrotu (`align_horizontal: bool` lub jawne `rotation_deg`) oraz przesunięcie początku układu (`origin_model_m`).
  - Kontrola poprawności: `p1 != p2` (odległość > `1e-9`), skończone współrzędne, `known_distance_m > 0`, `dpi > 0`.
- **Pomiary kontrolne (cross-check)**: lista `ControlMeasurement` (np. drugi prostopadły bok lub przekątna na rzucie):
  - Raport odchyłki bezwzględnej w `mm` i względnej w `%` dla każdego odcinka kontrolnego.
  - Domyślna tolerancja `tolerance_m = 0.02` (20 mm, konfigurowalna — dla skanów archiwalnych i kserokopii).
  - Status kalibracji:
    - brak pomiarów kontrolnych → `UNVERIFIED` + `WARNING: CALIBRATION_NOT_CROSS_CHECKED`,
    - dowolny pomiar przekracza tolerancję → `UNVERIFIED` + `WARNING: CALIBRATION_DISCREPANCY`,
    - ≥ 1 pomiar kontrolny w tolerancji → `CROSS_CHECKED`.
  - **Detekcja anizotropii (skurcz skanu X vs Y)**: porównanie błędu skalowania dla par odcinków o różnych kierunkach; jeśli rozbieżność sugeruje różną skalę w osi X i Y, emisja `WARNING: CALIBRATION_ANISOTROPY_SUSPECTED` (bez cichego rozciągania geometrii i bez zniekształcania kątów kamienicy!). Korekcja anizotropowa (`s_x != s_y`) jest **wyłączona z zakresu v0.3** (decyzja 2A).

### 2.3. Ręczna wektoryzacja na podkładzie (`src/scan2plan/vectorization.py`)
- **Deklaratywna specyfikacja wektoryzacji (`VectorizationInput` JSON)**:
  - Referencja do skalibrowanego `FloorPlanUnderlay`.
  - Lista narożników odczytanych w przestrzeni podkładu (`id`, `u`, `v`), odcinków obrysu (`BoundarySegment`), pomieszczeń (`Room`, opcjonalne `height_m` — domyślnie `null`, zakaz wymyślania!), opcjonalnych ścian fizycznych (`Wall`, domyślnie `thickness_m=null`, `structural_type="unknown"`) oraz otworów (`Opening`).
  - Ekstrakcja odcinków DXF według nazwy warstwy realizowana jest w `dxf_import.py` i wyświetlana w warstwie podkładu `overlay.svg` (automatyczne mapowanie odcinków DXF bezpośrednio na zamknięte `Room` pozostaje poza zakresem v0.3).
- **Wynik**: zwalidowany model `Apartment` (`schema_version="1.2"`, domyślnie `state="archival"`):
  - `source` ustawiane automatycznie na podstawie formatu podkładu (`imported_pdf` / `imported_dxf` / `archived_document`).
  - **`status` zwektoryzowanych narożników pozostaje `UNVERIFIED`** (nawet gdy kalibracja ma status `CROSS_CHECKED`, bo odczyt/obrys na skanie nie jest pomiarem laserowym z natury!).
  - Pełna walidacja `validate_apartment()` przed zapisem; przy `ERROR` — niezerowy kod wyjścia CLI i brak pliku wynikowego (atomowy zapis).
- **Podgląd weryfikacyjny `overlay.svg`** (generowany opcjonalnie przez `--overlay-svg`):
  - Podkład (osadzony lokalnie jako base64 data-URI PNG lub ścieżka względna / wektory DXF) z obniżoną przezroczystością pod warstwą zwektoryzowanych pokoi, ścian, linii kalibracji (`A–B`), odcinków kontrolnych (zielony = w tolerancji, czerwony = przekroczenie) i etykiet narożników.
  - Jawne oznaczenie `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI` oraz `PODKŁAD ARCHIWALNY – DO WERYFIKACJI TERENOWEJ`. Plik `picker.html` jest **poza zakresem v0.3** (decyzja 3A — pełny interaktywny edytor w v0.4).

### 2.4. Rozszerzenie schematu danych (`schema_version: "1.2"`)
- Nowe modele w `src/scan2plan/models.py`:
  - `UnderlayFormat` (`pdf`, `png`, `jpg`, `dxf`),
  - `UnderlayCoordinateSpace` (`image_px`, `pdf_pt`, `dxf_units`),
  - `PointUV` (immutable 2D w przestrzeni podkładu),
  - `ControlMeasurement` + `ControlCheckResult`,
  - `UnderlayCalibration`,
  - `UnderlayReference` (metadane źródła, SHA-256, wymiary, numer strony/DPI, opcjonalna kalibracja i status).
- `Apartment.underlay: UnderlayReference | None = None`.
- Reguły kompatybilności w `src/scan2plan/validation.py`:
  - `schema_version="1.0"` odrzuca `walls`, `openings`, `underlay` (`UNSUPPORTED_SCHEMA_FEATURE`).
  - `schema_version="1.1"` odrzuca `underlay` (`UNSUPPORTED_SCHEMA_FEATURE`).
  - `schema_version="1.2"` odblokowuje `underlay` + pełną walidację spójności kalibracji (np. brak możliwości oznaczenia `CROSS_CHECKED` bez udanych pomiarów kontrolnych).

### 2.5. Nowe polecenia CLI (`src/scan2plan/cli.py`)
```bash
python -m scan2plan import-underlay <plik> --output <underlay.json> \
  [--page 1] [--dpi 150] [--render-png <podklad.png>] \
  [--units mm|cm|m|in|ft] [--declared-scale 50] [--layer <warstwa>]

python -m scan2plan calibrate <underlay.json> <calibration.json> \
  --output <calibrated_underlay.json>

python -m scan2plan vectorize <vectorization_spec.json> \
  --output <apartment.json> [--overlay-svg <overlay.svg>]
```
- Dotychczasowe `validate`, `inspect`, `export`, `triangulate` pozostają bez zmian wstecznie kompatybilne; `export` zyskuje opcjonalną flagę `--with-underlay` do rysowania podkładu w SVG dla modeli v1.2.

## 3. Zakres plików
- **Nowe moduły**:
  - `src/scan2plan/underlay_import.py`
  - `src/scan2plan/dxf_import.py`
  - `src/scan2plan/calibration.py`
  - `src/scan2plan/vectorization.py`
- **Modyfikowane pliki**:
  - `pyproject.toml` (bump `0.3.0`, jawne `pillow>=10.0,<14.0`, czysta reinstalacja editable `.venv` usuwająca zdublowany wpis `scan2plan==0.1.0`)
  - `src/scan2plan/models.py`
  - `src/scan2plan/validation.py`
  - `src/scan2plan/svg_export.py` (wsparcie warstwy podkładu w `overlay.svg` / `--with-underlay`)
  - `src/scan2plan/cli.py`
  - `src/scan2plan/__init__.py`
  - `ROADMAP.md`, `PROGRESS.md`, `README.md`
- **Nowe syntetyczne dane demo (bez danych osobowych)**:
  - `examples/underlay_demo/` (syntetyczne: PNG, PDF 1:50, DXF w mm z kątem 83°, `calibration_demo.json`, `vectorization_demo.json`).
- **Nowe testy + przenośne fixtures**:
  - `tests/fixtures/portable_calibration_cases.json` (gotowe pod przyszły port Rust/Wasm)
  - `tests/test_underlay_import.py`
  - `tests/test_calibration.py`
  - `tests/test_vectorization.py`
  - `tests/test_cli_underlay.py`
- **Poza zakresem v0.3**:
  - FastAPI / React / TypeScript (v0.4), AI/OCR/OpenCV/Whisper (v0.5 / v2.0), raport różnic `archival` vs `observed` (v0.7), SQLite (v0.8), DOCX/XLSX (v0.6), Rust/Wasm/IFC (v3.0).

## 4. Zatwierdzone decyzje architektoniczne (`A / A / A`)
1. **Rasteryzacja wektorowych PDF — Opcja A**: `pypdf` + systemowy `pdftoppm` (`poppler-utils`), zero nowych paczek z PyPI, czytelny błąd na Windows przy braku `pdftoppm` + fallback ekstrakcji osadzonego obrazu.
2. **Model transformacji kalibracji — Opcja A**: wyłącznie izotropowe podobieństwo 2D (skala `s`, translacja, obrót) + ostrzeżenie `CALIBRATION_ANISOTROPY_SUSPECTED` przy rozbieżnościach X/Y (zachowuje rzeczywiste kąty kamienicy jak 83°).
3. **Ręczny odczyt punktów (przed v0.4) — Opcja A**: deklaratywny JSON + statyczny podgląd weryfikacyjny `overlay.svg` (bez JS; interaktywny edytor SVG w v0.4).

## 5. Atomowe kroki realizacji (TDD `RED -> GREEN`)
1. [x] Zatwierdzenie 3 decyzji architektonicznych (`A / A / A`).
2. [x] Aktualizacja `pyproject.toml` (+ jawne `pillow>=10.0,<14.0`, bump `0.3.0`; odświeżenie editable metadata w `.venv` w zależności od cache `setuptools` offline).
3. [x] Rozszerzenie `models.py` o modele `Underlay*` i `schema_version="1.2"` + testy schematu/kompatybilności wstecznej `1.0`/`1.1`.
4. [x] Implementacja `underlay_import.py` (PNG/JPG + EXIF + bomb guard, PDF metadane/rasteryzacja `pdftoppm` + fallback osadzonego obrazu) i `dxf_import.py` (jednostki, warstwy, blokada unitless bez jawnych jednostek) + `test_underlay_import.py`.
5. [x] Implementacja `calibration.py` (2-punktowa kalibracja, inwersja Y, obrót, pomiary kontrolne, detekcja anizotropii bez fałszywego alarmu dla błędu skali bazowej, przenośne fixtures JSON) + `test_calibration.py` (w tym `Hypothesis`).
6. [x] Implementacja `vectorization.py` (transformacja do `Apartment` `v1.2`, `state="archival"`, `status="unverified"`, opcjonalne `allowed_root` przeciw path traversal) + `test_vectorization.py`.
7. [x] Walidacja `underlay` w `validation.py` (`UNSUPPORTED_SCHEMA_FEATURE` dla v1.0/v1.1, spójność `CROSS_CHECKED`, odchyłki kalibracji, integralność SHA-256).
8. [x] Warstwa podkładu i `overlay.svg` w `svg_export.py` (affine matrix `<image>`, linie kalibracji, pomiary kontrolne zielony/czerwony, twardy błąd przy braku pliku podkładu, weryfikacja `verify_svg()`).
9. [x] Polecenia CLI `import-underlay`, `calibrate`, `vectorize` oraz `--with-underlay` w `export` (atomowe zapisy, kody wyjścia != 0 przy błędach) + `test_cli_underlay.py`.
10. [x] Wygenerowanie syntetycznych przykładów `examples/underlay_demo/`, pełny przebieg end-to-end (`import -> calibrate -> vectorize -> validate -> inspect -> export`), wizualna weryfikacja `inventory.pdf` (`pdftoppm`) oraz weryfikacja osadzenia PNG w `overlay_demo.svg`, aktualizacja `ROADMAP.md`, `PROGRESS.md`, `README.md`.
11. [x] Zamknąć wszystkie 9 ustaleń niezależnego audytu QA v0.3 (`2 CRITICAL`, `3 HIGH`, `3 MEDIUM`, `1 LOW`) w reżimie TDD `RED -> GREEN` (`tests/test_audit_v03_fixes.py`).
12. [x] Niezależny re-audyt QA etapu v0.3 + domknięcie 3 uwag brzegowych (`NEW-1..3`) w reżimie TDD `RED -> GREEN`.

## 6. Kryteria odbioru (Definition of Done)
- Wszystkie 82 dotychczasowe testy (v0.1 + v0.2 + audyt QA) oraz nowe testy v0.3 (`pytest` + `Hypothesis`) przechodzą.
- Brak cichego zgadywania skali, jednostek DXF (`$INSUNITS=0`) lub wysokości pomieszczeń; brak modyfikacji pliku źródłowego (potwierdzone SHA-256).
- Działający pełny łańcuch offline dla syntetycznych plików `PNG`, `JPG`, `PDF` i `DXF` (w tym pokój kamienicy 83° i przypadek rozbieżności przekątnej kontrolnej).
- Wygenerowany i zweryfikowany programowo podgląd `overlay.svg` (XML, macierz afiniczna, base64 PNG, `verify_svg()`; brak rasteryzatora SVG w kontenerze) oraz paczka `output/` dla zwektoryzowanego mieszkania `state="archival"` (`inventory.pdf` zweryfikowany wizualnie przez `pdftoppm`).
- Zaktualizowane `ROADMAP.md`, `PROGRESS.md` i `README.md`.
