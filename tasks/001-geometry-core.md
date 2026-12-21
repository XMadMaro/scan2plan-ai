# TASK 001 – Deterministic Geometry Core (v0.1)

## Cel zadania
Zbudowanie pierwszego działającego, deterministycznego modułu rdzenia geometrycznego działającego lokalnie z poziomu terminala:

`apartment.json` -> walidacja Pydantic -> geometria Shapely -> obliczenia deterministyczne -> `inventory.dxf`, `inventory.pdf`, `validation.json`.

## Zakres (IN SCOPE)
1. **Model danych (`models.py`)**:
   - `Vertex`, `BoundarySegment`, `Room`, `Apartment`, `MeasurementSource`, `VerificationStatus`, `StructuralType`, `ValidationSeverity`, `ValidationIssue`, `ValidationReport`, `RoomMetrics`, `ApartmentState`.
   - Zakres v0.1: dokładnie jedno pomieszczenie; więcej pomieszczeń -> czytelny błąd `ERROR` o nieobsługiwanym zakresie.
   - Każda krawędź obrysu pomieszczenia musi odpowiadać istniejącemu odcinkowi `BoundarySegment` (dopuszczalny odwrotny kierunek).
   - Brak duplikacji współrzędnych narożnika w dwóch miejscach.
2. **Silnik geometryczny (`geometry.py`)**:
   - Czyste, niemutujące funkcje: `calculate_distance()`, `calculate_segment_length()`, `build_room_polygon()`, `calculate_room_area()`, `calculate_room_perimeter()`, `calculate_room_volume()`, `calculate_gross_wall_surface()`, `calculate_point_along_segment()`, `calculate_room_metrics()`, `validate_room_polygon()`.
   - Brak eksponowania typów Shapely poza modułem geometrycznym (publiczny kontrakt oparty na modelach/typowanych strukturach Pythona; ewentualny helper zwracający dane wielokąta lub kontrolowaną reprezentację).
   - Brak wymyślonej wysokości (gdy `height_m` jest `None`, kubatura i powierzchnia ścian brutto = `None`).
   - Zachowanie kątów nieregularnych (np. 83°).
3. **Walidacja (`validation.py`)**:
   - Funkcja `validate_apartment()` rozróżniająca `ERROR`, `WARNING`, `INFO`.
   - Błędy blokujące: duplikaty ID, brakujące referencje, brakujące odcinki obrysu, powielone odcinki, zerowa długość odcinka, < 3 różne narożniki, samoprzecięcie, zerowa powierzchnia, nieprawidłowy wielokąt, NaN/Infinity, błędne jednostki, ujemna/zerowa wysokość, ujemna/zerowa grubość ściany, nieobsługiwany zakres (> 1 lub 0 pomieszczeń).
   - Ostrzeżenia/informacje: nieznana grubość ściany, nieznana funkcja konstrukcyjna, brak wysokości, dane niezweryfikowane, pomiary szacunkowe.
   - Komunikaty po polsku; każdy problem zawiera `code`, `severity`, `message`, `affected_element_id`.
4. **Eksport DXF (`dxf_export.py`)**:
   - `ezdxf.new("R2010", setup=True)`, jednostki ustawione na milimetry (`INSUNITS = 4`), współrzędne przeliczone m -> mm.
   - Warstwy: `A-WALL-EXISTING`, `A-ROOM`, `A-TEXT`, `A-WARNINGS`.
   - Każdy odcinek narysowany raz, bez fikcyjnej grubości.
   - Tekst (nazwa pomieszczenia, powierzchnia, ID projektu, oznaczenie robocze) umieszczony w gwarantowanym punkcie wewnętrznym wielokąta (również dla kształtów wklęsłych, np. L).
   - Automatyczna weryfikacja po zapisie: ponowne otwarcie, kontrola jednostek, warstw, liczby i długości odcinków, zakresu współrzędnych i audytu `doc.audit()`.
5. **Eksport PDF (`pdf_export.py`)**:
   - Wektorowy poglądowy PDF: białe tło, czarne linie, zachowane proporcje, margines, brak osi wykresu, polskie znaki.
   - Zawiera nazwę pomieszczenia, powierzchnię, identyfikator projektu oraz etykiety:
     - `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`
     - `RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU`
   - Weryfikacja biblioteką `pypdf` (czytelność, niepusta strona, obecność wymaganych tekstów).
6. **CLI (`cli.py`, `__main__.py`)**:
   - `python -m scan2plan validate <path> [--report <path>]`
   - `python -m scan2plan inspect <path>`
   - `python -m scan2plan export <path> --output <dir>`
   - Dla błędnych danych: niezerowy kod wyjścia, brak tworzenia/nadpisywania poprawnych plików DXF/PDF, możliwość zapisu raportu `validation.json`.
7. **Przykłady i testy**:
   - Przykłady w `examples/`: `apartment_rectangle.json`, `apartment_l_shape.json`, `apartment_irregular.json`, `apartment_invalid.json`.
   - Przenośne fixtures w `tests/fixtures/`.
   - Wszystkie testy odbiorowe TEST 01–17 w `pytest` + `Hypothesis`.

## Poza zakresem (OUT OF SCOPE)
FastAPI, React, baza danych, AI/LLM, audio, skanowanie, mobile, Rust, Tauri, BIM, IFC, DOCX, XLSX, wiele pomieszczeń, drzwi/okna.

## Kryteria odbioru (Definition of Done)
- Wszystkie testy TEST 01–17 zaimplementowane, uruchomione i przechodzące.
- Rzeczywiste pliki `output/inventory.dxf`, `output/inventory.pdf`, `output/validation.json` wygenerowane i zweryfikowane.
- `README.md` i `PROGRESS.md` odzwierciedlają faktyczny stan i sprawdzone polecenia.
