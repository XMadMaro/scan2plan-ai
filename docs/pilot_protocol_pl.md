# Protokół terenowy pilotażu Scan2Plan AI (`v1.0 – Business Pilot`)

> **DOKUMENTACJA ROBOCZA – DO WERYFIKACJI.**
> Ten protokół służy do wykonania powtarzalnego testu na prawdziwym mieszkaniu przy użyciu **dalmierza laserowego i telefonu z Androidem** (bez wymogu iPhone'a z LiDAR) oraz do zebrania uwag architekta i inspektora.

## 1. Przygotowanie (5 min)
- Naładuj telefon z Androidem i dalmierz laserowy; weź taśmę stalową do pomiaru grubości ścian/ościeży.
- Włącz stoper (notuj **osobno** czas każdej fazy — nie zgaduj sumy po fakcie).
- Jeśli dysponujesz czasem porównawczym (np. pomiar ręczny + rysowanie w AutoCAD), zapisz **źródło** w polu `baseline_source`. Jeśli go nie masz, zostaw `baseline_minutes` puste (`brak danych`).

## 2. Pomiar w mieszkaniu (`field_measurement`)
1. Naszkicuj topologię pokoi i nadaj proste ID (`salon`, `kuchnia`, `lazienka`).
2. Zmierz **wszystkie ściany i przekątne** każdego pokoju (nie zakładaj kątów 90°).
3. Zmierz wysokości pomieszczeń `height_m` (brak dostępu → zostaw `null`, nie wpisuj `2,70 m`).
4. Zmierz grubości ścian wyłącznie tam, gdzie widać przekrój/ościeże; typ konstrukcyjny zostaw jako `unknown`, jeśli brak pewności.
5. Dla każdego okna i drzwi zmierz: szerokość, wysokość i parapet (`sill_height_m`).
6. **Próbki kontrolne:** wybierz minimum 1 niezależny odcinek na pomieszczenie (np. przekątna lub odległość ściana–ościeżnica) do tabeli `control_samples` (`reference_m` vs `measured_m`).

## 3. Zdjęcia na Androidzie (`documentation_photos`)
- Po 2–4 zdjęcia ogólne każdego pokoju (przekątne), zbliżenia pęknięć/skrzywień, tabliczek/szafek i trudnych węzłów.
- Opcjonalnie krótka notatka głosowa z wymiarami lub deklaracjami właściciela (nigdy jako źródło prawdy bez weryfikacji).

## 4. Model i weryfikacja (`vectorization_editing` → `takeoff_export`)
1. Otwórz edytor lokalny Scan2Plan AI i utwórz projekt (`Nowy projekt` → `Dalmierz (triangulacja)` lub `Podkład archiwalny`).
2. Uzupełnij otwory, wysokości i dołącz zdjęcia w `Dokumentacja i zdjęcia lokalu`.
3. Upewnij się, że walidacja nie ma błędów `ERROR`.
4. Wygeneruj i otwórz: `DXF` (AutoCAD/LibreCAD), `PDF` (skalowany/poglądowy), `SVG`, `Przedmiar` (`0%` lub preset) oraz opcjonalnie `DOCX`/`XLSX`/`ZIP`.

## 5. Przegląd z architektem / inspektorem (`review_qa`)
- Zapisz każdą uwagę w `PilotDialog` → `Uwagi i raport` z rolą (`architect`/`inspector`) i ważnością (`BLOCKER`, `HIGH`, `MEDIUM`, `LOW`, `PRAISE`).
- Domyślne progi pilotażowe (`±20 mm`, `±1,0%` powierzchni) mają charakter **wyłącznie informacyjny** — nie zastępują odbioru budowlanego ani normy prawnej.
- Wyeksportuj raport `PDF` (oraz `CSV`/`JSON` lub opcjonalny `XLSX`):

```bash
python -m scan2plan pilot report --workspace <katalog> --format pdf -o output/raport_pilotazowy.pdf
```
