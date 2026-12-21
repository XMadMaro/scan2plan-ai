# PRODUCT.md – Scan2Plan AI

## 1. Wizja produktu
**Scan2Plan AI** to lokalna (local-first) platforma wspomagająca inwentaryzację mieszkań, cyfryzację archiwalnych rzutów, rejestrowanie przebudów i generowanie roboczej dokumentacji technicznej nieruchomości.

Rdzeń przepływu pracy:
`POMIARY + ARCHIWALNY RZUT + ZDJĘCIA + KOMENTARZ GŁOSOWY` -> `CYFROWY MODEL MIESZKANIA (JSON)` -> `WALIDACJA I ZATWIERDZENIE` -> `KOMPLET ROBOCZEJ DOKUMENTACJI TECHNICZNEJ`

## 2. Problem biznesowy i potencjalni odbiorcy
Tradycyjna inwentaryzacja wymaga ręcznego łączenia szkiców, pomiarów, zdjęć, archiwalnych planów, przerysowania w CAD i przygotowania opisów oraz przedmiarów. Scan2Plan AI automatyzuje ten proces bez wymogu znajomości AutoCAD przez pracownika terenowego.

Potencjalni odbiorcy pilotażu (niepotwierdzeni klienci):
- miejskie jednostki zarządzające lokalami (np. ZGM, ZGN, Bytomskie Mieszkania),
- TBS, spółdzielnie i wspólnoty mieszkaniowe,
- architekci, inspektorzy techniczni, rzeczoznawcy, firmy remontowe i właściciele nieruchomości.

## 3. Architektura docelowa
- **Single Source of Truth**: zwalidowany, wersjonowany model danych mieszkania w JSON; DXF, PDF, SVG, PNG, DOCX, XLSX i IFC są wyłącznie reprezentacjami/eksportami.
- **Deterministyczny silnik geometryczny**: Python + Shapely (z możliwością przyszłego wydzielenia rdzenia do Rust + PyO3/WebAssembly), niezależny od AI i frameworków.
- **Modularny monolit**: unikanie przedwczesnych mikroserwisów i rozbudowanej infrastruktury.
- **Local-first i prywatność**: przetwarzanie offline, lokalne modele AI (Whisper, lokalny LLM), brak wymuszonych płatnych API, gotowość pod wdrożenia on-premise.
- **Human-in-the-loop**: rozróżnienie stanów (`archival`, `observed`, `proposed`, `as_built`), źródeł danych i statusów weryfikacji; zatwierdzanie zmian egzekwowane w kodzie.

## 4. Docelowe moduły produktu
1. **Geometry Core (v0.1–v0.2)**: model danych, obliczenia powierzchni/obwodów/kubatur/punktów instalacji, wiele pomieszczeń ze ścianami o niezerowej grubości, otwory, DXF, PDF, SVG.
2. **Archiwalne rzuty (v0.3)**: import PDF/JPG/PNG/DXF, kalibracja skali, ręczna wektoryzacja na podkładzie.
3. **Interaktywny edytor SVG (v0.4)**: FastAPI + React + TypeScript + natywny SVG z podglądem konsekwencji zmian.
4. **Audio i lokalne AI (v0.5)**: lokalna transkrypcja, strukturyzacja wypowiedzi do JSON, pytania o brakujące wymiary.
5. **Dokumentacja i inwentaryzacja różnicowa (v0.6–v0.7)**: pakiet dokumentów (Karta lokalu, Rzuty, Opis techniczny, Zestawienia, Raport różnic między stanem archiwalnym a aktualnym).
6. **Zarządzanie nieruchomościami i przedmiar (v0.8–v0.9)**: SQLite, kartoteki budynków i lokali, przedmiary robót XLSX.
7. **Pilotaż i skanowanie mobilne (v1.0–v2.0+)**: testy terenowe, Apple RoomPlan/ARKit, Android ARCore, eksperymentalna rekonstrukcja z wideo, wdrożenia enterprise i BIM/IFC.

## 5. Kluczowe ograniczenia i bezpieczeństwo
- System generuje **dokumentację roboczą do weryfikacji**, nie zastępuje projektu budowlanego ani oceny uprawnionego konstruktora.
- Domyślna funkcja konstrukcyjna ściany to `unknown`; brak automatycznego orzekania o ścianach nośnych lub samowoli budowlanej.
- Brak zgadywania brakujących wymiarów i brak fałszowania dokładności pomiaru.
- Brak automatycznego wysyłania danych nieruchomości do zewnętrznych chmur AI.
