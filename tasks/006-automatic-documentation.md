# TASK 006 – Automatic Documentation (v0.6)

**Status:** **`ZATWIERDZONY`** — **006A `ZATWIERDZONY`** (`8e6112d`), **006B `ZATWIERDZONY`** (`b9bc526`; `7 passed`, re-audyt read-only `ZATWIERDZALNE`), **006C `ZATWIERDZONY`** (`4ef2e23`; `11` testów `006C` / `803 passed`, re-audyt read-only `ZATWIERDZALNE`), **006D `ZATWIERDZONY`** (`38 Vitest`, `tsc`, `vite build`, re-audyt read-only `ZATWIERDZALNE`, przeglądarka live `9/9 PASS`).

## 1. Cel etapu v0.6
Deterministyczny generator roboczej dokumentacji technicznej (karta lokalu i opis techniczny `DOCX`, zestawienia `XLSX` z formułami, dokumentacja fotograficzna `PDF`, protokół pomiarowy i transakcyjna paczka `ZIP` z manifestem SHA-256) zasilany wyłącznie z pojedynczego źródła prawdy `Apartment`, w 100% offline i z ponowną weryfikacją każdego wygenerowanego pliku.

## 2. Podział sekwencyjny (006A → 006D)

| Podetap | Zakres | Nowe zależności | Status |
|---|---|---|---|
| **006A** | Kontrakty `DocumentationDossier` (osobny plik poza `Apartment` `1.0–1.2`, kluczowany po nazwie/hashu pliku projektu), sanitizator tekstu XML/Excel, eksport `XLSX` (6 arkuszy: `Podsumowanie`, `Pomieszczenia`, `Ściany`, `Otwory`, `Walidacja i braki`, `Zdjęcia`, formuły `IF(COUNT(...)<COUNTA(...),"brak danych",SUM(...))`, ochrona przed formula injection, `verify_xlsx()`) | opcjonalna grupa `[docs]`: `openpyxl` (+ `python-docx` przygotowane pod `006B`) | `ZATWIERDZONY` |
| **006B** | Eksport `DOCX` (karta lokalu, opis techniczny, tabele, ostrzeżenia konstrukcyjne, protokół z pustą linią na podpis, opcjonalny rzut 2D, `verify_docx()`) oraz foto `PDF` (EXIF transpose, pełny strip EXIF/XMP/IPTC, `_PILLOW_LIMIT_LOCK`, limit `50` zdjęć / `15 MB`, whitelista `.jpg/.jpeg/.png/.webp`, `verify_photo_pdf()`) | opcjonalna grupa `[docs]`: `python-docx` (+ istniejące `reportlab`/`pypdf`/`pillow`) | `ZATWIERDZONY` |
| **006C** | Transakcyjny `ZIP` (`package_export.py`, jeden snapshot i jedna rewizja `Apartment`, stałe płaskie ścieżki, oczyszczone obrazy bez EXIF/GPS, `manifest.json` SHA-256 bez ścieżek hosta, `testzip()`, obrona przed Zip Slip / symlinkami POSIX / zip bomb), `workspace.py` (`dossiers/`, `photos/`), CLI (`export-docs` / `export-package`), wydzielony `docs_api.py` (`APIRouter`) | brak | `ZATWIERDZONY` |
| **006D** | Frontend: kontrakty/metody API, rozszerzenie `ExportDialog` o `DOCX` / `XLSX` / `Foto PDF` / `ZIP`, osobny dialog „Dokumentacja i zdjęcia” (metadane karty, upload/opis/przypinanie zdjęć, `Vitest` + `tsc` + `vite build` + weryfikacja live) | brak | `ZATWIERDZONY` |

## 3. Stałe zasady bezpieczeństwa i wiarygodności danych
1. **`Apartment` `1.0–1.2` pozostaje bez zmian** — metadane karty lokalu i lista zdjęć żyją w osobnym pliku `DocumentationDossier` kluczowanym po bezpiecznym slugu i hashu ścieżki projektu (`dossiers/<safe_stem>_<hash8>.json`), z polami `project_id` i `linked_relative_path` (zero kolizji przy `Save As` ani stanach `v0.7`).
2. **Opcjonalna grupa `[docs]` (`python-docx`, `openpyxl`)** — wzorzec identyczny jak `[web]`: rdzeń, edytor, API i testy niezwiązane z `[docs]` działają bez tych paczek; brak paczki daje czytelny błąd (`DocsDependencyError` / HTTP `501` lub kod wyjścia CLI `1`) z instrukcją `pip install -e '.[docs]'`.
3. **Twarda bramka `ERROR`** — błędy walidacji blokują każdy eksport bez tworzenia pozornych plików i bez nadpisywania poprawnych artefaktów; ostrzeżenia (`WARNING`, np. brak `height_m` / `thickness_m`) przepuszczają eksport i wpisują `"brak danych"` (lub pustą komórkę w `XLSX`).
4. **Klauzula `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`** — obecna na **każdym arkuszu `XLSX`** (wiersz 1), w nagłówku/stopce `DOCX`, w foto `PDF` oraz w `manifest.json` / `README_PACZKI.txt` w `ZIP`.
5. **Brak zmyślonych zer (`null` → `"brak danych"`)** — w formułach sumujących `XLSX` stosować warunek kompletności `=IF(COUNT(...)<COUNTA(...),"brak danych",SUM(...))`, aby Excel nigdy nie zwracał `0` ani zaniżonej sumy częściowej udającej całość.
6. **Jawna powierzchnia geometryczna** — etykieta `Powierzchnia geometryczna podłogi [m²]` z przypisem, że nie uwzględnia norm redukcji wysokości / skosów (`PN-ISO 9836`, `PN-70/B-02365`).
7. **Sanitizacja XML i obrona przed formula injection** — usuwanie niedozwolonych znaków sterujących XML (`\x00–\x08`, `\x0b`, `\x0c`, `\x0e–\x1f`) przed zapisem do `DOCX`/`XLSX`; w `XLSX` neutralizacja wiodących `=`, `+`, `-`, `@`, `\t`, `\r` na wszystkich polach tekstowych i wymuszenie typu tekstowego (`data_type = "s"`).
8. **Bezpieczeństwo zdjęć** — `.jpg`, `.jpeg`, `.png`, `.webp` (bez `.heic` w `v0.6`), max `15 MB`/plik i max `50` zdjęć na dossier, `ImageOps.exif_transpose()`, pełne czyszczenie EXIF/XMP/IPTC (nie tylko GPS), `_PILLOW_LIMIT_LOCK` + limit pikseli, obrona przed symlinkami. Osierocone przypięcie `linked_element_id` po edycji nie powoduje wyjątku, tylko ostrzeżenie `"element nie występuje w bieżącej rewizji"`.
9. **Zakaz fałszywych podpisów/pieczątek** — w protokole `DOCX` wyłącznie pusta linia do odręcznego podpisu, zero grafik podpisów i zero wygenerowanych numerów uprawnień.
10. **Transakcyjny `ZIP`** — jeden snapshot i jedna rewizja `Apartment`, wyłącznie stałe płaskie ścieżki w archiwum, brak ścieżek hosta w `manifest.json`, zapis przez plik tymczasowy + `testzip()` + ponowna weryfikacja SHA-256 + `os.replace()`.
