# AGENTS.md – Scan2Plan AI

Zwięzłe, stałe reguły pracy nad projektem **Scan2Plan AI**.

## 1. Kontekst produktu
Scan2Plan AI to lokalny (local-first) system inwentaryzacji mieszkań, cyfryzacji archiwalnych rzutów i generowania roboczej dokumentacji technicznej (DXF, PDF, SVG, JSON) na bazie pojedynczego, wersjonowanego modelu danych JSON (`Apartment`).

- Komunikacja z użytkownikiem, UI, komunikaty walidacji i dokumentacja użytkownika: **język polski**.
- Kod, nazwy modułów, klas, funkcji, pól JSON i identyfikatorów: **język angielski**.
- Produkt musi działać w pełni lokalnie i offline bez płatnych zewnętrznych API i bez zasobów CDN w czasie działania. Jedyne wyjątki: opcjonalne, domyślnie wyłączone funkcje Gemini z sekcji 2 oraz opcjonalne, uruchamiane wyłącznie na wyraźne polecenie pobieranie otwartych danych `GUGiK / Geoportal` z sekcji 2, bez których wszystko pozostałe działa.

## 2. Aktualny stack (etap v0.4–v0.8)
- **Rdzeń geometryczny i edycja (Python 3.12, lokalne `.venv`, `pyproject.toml`, `pathlib`, UTF-8, pełne typowanie)**:
  - Pydantic v2 – wersjonowany model danych (`schema_version`: `"1.0"`, `"1.1"`, `"1.2"`), kontrakty operacji edycji i `SceneDTO`.
  - Shapely – wewnętrzne operacje geometryczne (zakaz eksponowania typów Shapely w publicznym API).
  - `ezdxf` – eksport/import DXF (R2010, mm) z ponowną weryfikacją i audytem.
  - `reportlab`, `pypdf`, `pillow` (+ systemowy `pdftoppm`) – skalowany/poglądowy PDF, rasteryzacja podkładów archiwalnych i weryfikacja.
  - `pytest` + `Hypothesis` – testy jednostkowe, akceptacyjne, regresyjne i property-based.
- **Lokalny backend i UI (dodawane etapami w 004B / 004C)**:
  - FastAPI + Uvicorn (grupa `[web]`, bind wyłącznie lokalny `127.0.0.1`, dostęp plikowy ograniczony do `--workspace`).
  - `frontend/`: React + TypeScript (`strict`) + Vite + Tailwind CSS + lokalne komponenty w konwencji shadcn/ui + Lucide Icons + natywny `<svg>` + Vitest.
- **Opcjonalne AI i audio (etap v0.5, dodawane podetapami 005A–005D)**:
  - Lokalny LLM wyłącznie przez loopback (Ollama) i wyłącznie na zasadach z sekcji 5; adapter Ollama odrzuca modele chmurowe.
  - Google Gemini (transkrypcja i propozycje) za zgodą użytkownika z 2026-12-23: osobny adapter, domyślnie wyłączony, własny klucz użytkownika tylko w zmiennej `GEMINI_API_KEY` (nigdy w repozytorium, plikach projektu ani logach), wysyłka tylko na wyraźne polecenie, zawsze z `store: false`. Te same zasady z sekcji 5 i ten sam walidator. Inne chmurowe API wymagają osobnej zgody.
  - Nagrania dekoduje lokalnie systemowy `ffmpeg`; oryginał nie jest zmieniany. Lokalna transkrypcja (`faster-whisper`, grupa `[audio]`) nie jest jeszcze wdrożona.
  - Rdzeń, testy i edytor muszą działać bez zainstalowanych zależności AI/audio i bez uruchomionego modelu.

- **Opcjonalne dokumenty (etap v0.6, dodawane podetapami 006A–006D)**:
  - `python-docx` i `openpyxl` (opcjonalna grupa `[docs]`) – deterministyczny eksport `DOCX`/`XLSX` z ponowną weryfikacją; PDF foto i `ZIP` korzystają z istniejących `reportlab`/`pypdf`/`pillow` i biblioteki standardowej.
  - Rdzeń, edytor i testy spoza `[docs]` muszą działać bez zainstalowanej grupy `[docs]`.

- **Lokalny katalog nieruchomości i kontekst działki (etap v0.8, podetapy 008A–008D)**:
  - Biblioteka standardowa Pythona `sqlite3` (`WAL`, `foreign_keys=ON`, `FTS5` z fallbackiem `LIKE`) w pliku `--workspace/catalog/scan2plan.sqlite3` jako hybrydowy katalog budynków/lokali/dokumentów/kontekstu oraz odbudowywalny indeks wyszukiwania (`Apartment` JSON `1.0–1.2`, `dossiers/`, `history/` i `snapshots/` pozostają źródłem prawdy).
  - Otwarte dane `GUGiK / Geoportal` (`ULDK`, `BDOT10k`, ortofotomapa): 100% opcjonalne, domyślnie wyłączone (`allow_network=False`), bez płatnych kluczy API, ścisła allow-lista hostów HTTPS z walidacją redirectów, lokalny zapis w `--workspace/context/`, zawsze status `unverified` (nie zastępują pomiaru geodezyjnego ani nie modyfikują geometrii w `Apartment`).

Nie dodawaj technologii spoza bieżącego etapu (brak Nx, PostgreSQL, Docker, AI/LLM i audio poza zakresem v0.5 opisanym wyżej, Rust/Wasm, Tauri, BIM/IFC).

## 3. Zasady geometrii, edycji i przyszłej migracji do Rust
- Układ lokalny kartezjański: X w prawo, Y w górę, Z wysokość; jednostki wewnętrzne: metry, m², m³.
- Obliczenia wykonuje wyłącznie deterministyczny kod w Pythonie na pełnej precyzji zmiennoprzecinkowej; zaokrąglanie tylko przy prezentacji. Frontend nie duplikuje logiki geometrycznej.
- Zachowuj rzeczywistą geometrię (stare kamienice): brak założeń o kątach 90°, równoległości czy prostokątności.
- Jawnie rozróżniaj `room_boundary`, `wall_face`, `wall_axis`, `wall_geometry`.
- Czyste funkcje bez mutacji danych wejściowych; podgląd operacji (`preview`) nie może modyfikować modelu, historii ani rewizji.
- Odwrócenie osi Y dla SVG (`svg_y_down`) wykonywane dokładnie raz i udokumentowane w kontrakcie sceny (`SceneDTO`).
- Przenośne przypadki testowe JSON (gotowe do reużycia w przyszłym silniku Rust/Wasm).

## 4. Wiarygodność danych, ochrona zatwierdzeń i bezpieczeństwo budowlane
- Każdy pomiar przechowuje źródło (`MeasurementSource`) i status weryfikacji (`VerificationStatus`).
- Zakaz wymyślania brakujących wymiarów (wysokość, grubość ściany, skala, jednostki DXF `$INSUNITS=0` pozostają nieokreślone/`null`, gdy nieznane).
- Nie zmieniaj niejawnie źródła pomiaru i nie nadawaj statusu `measured` współrzędnym wyłącznie dlatego, że zostały wyliczone przez program.
- Elementy o statusie `approved` są chronione przed bezpośrednią i pośrednią modyfikacją; ich odblokowanie wymaga osobnej, świadomej operacji użytkownika (`set_verification_status`).
- Domyślny typ konstrukcyjny ściany: `unknown`. Nie wnioskuj funkcji nośnej z grubości ani skanu i nie zamieniaj automatycznie `unknown` na `partition`.
- Brak wysokości -> kubatura i powierzchnia ścian brutto muszą być `null`.
- Dokumentacja robocza musi być jawnie oznaczona jako `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI` (poglądowy PDF dodatkowo `RZUT POGLĄDOWY – BEZ GWARANTOWANEJ SKALI WYDRUKU`).
- Zakaz generowania fałszywych podpisów, pieczątek i numerów uprawnień; status `approved` w aplikacji nie jest formalnym zatwierdzeniem projektu budowlanego.

## 5. Ograniczenia AI (dla przyszłych etapów)
- AI nigdy nie jest źródłem prawdy geometrycznej ani nie wykonuje obliczeń matematycznych.
- AI nie wymyśla współrzędnych, długości ani funkcji konstrukcyjnej i nie zatwierdza zmian; może jedynie proponować typowane operacje edycji przechodzące pełną walidację, podgląd i zatwierdzenie przez człowieka (human-in-the-loop).
- Aplikacja musi działać w pełni bez modelu AI.

## 6. Zasady walidacji, sesji i eksportu
- Rozróżniaj poziomy: `ERROR` (twardo blokuje zatwierdzenie operacji i eksport), `WARNING`, `INFO`.
- Nigdy nie naprawiaj automatycznie nieprawidłowej geometrii.
- Zatwierdzenie operacji (`apply`) wymaga aktualnej rewizji monotonicznej i ponownej walidacji; nieudana operacja nie mutuje modelu, historii ani plików.
- Przy błędach walidacji nie twórz pozornych eksportów ani nie nadpisuj poprawnych plików wynikowych; zapis plików jest atomowy.
- Każdy eksport DXF wymaga ponownego otwarcia, kontroli jednostek, warstw, liczby/długości odcinków, zakresu współrzędnych oraz audytu `ezdxf`.
- Każdy eksport PDF wymaga sprawdzenia `pypdf`, a eksport SVG sprawdzenia `verify_svg()`.

## 7. Zasady testowania i pracy agenta
- Testuj własne funkcje aplikacji (nie wyłącznie biblioteki zewnętrzne) przy użyciu `pytest.approx` i świadomych tolerancji.
- Nie obliczaj wartości oczekiwanych w testach tą samą funkcją, którą testujesz, ani nie zmieniaj oczekiwań testów tylko po to, aby przeszły.
- Obowiązkowe testy property-based (`Hypothesis`): translacja/obrót/orientacja, skalowanie k / k², punkty na odcinku, konwersja jednostek, roundtrip JSON, spójność operacji edycji, `Undo/Redo` i zgodność `Preview` vs `Apply`.
- Pracuj w lokalnym `.venv` (Python) i lokalnym `frontend/` (Node); nie instaluj pakietów globalnie; nie nadpisuj niezwiązanych plików; unikaj destrukcyjnych operacji Git.
- Nie deklaruj testów, eksportów ani inspekcji wizualnej jako wykonanych bez faktycznego uruchomienia i weryfikacji wyników.
- Po każdej sesji aktualizuj `PROGRESS.md`.

## 8. Definition of Done (podetap / etap)
1. Struktura projektu, lokalne `.venv` i zależności w `pyproject.toml` działają odtwarzalnie (bez paczek z przyszłych podetapów).
2. Wszystkie wymagania z aktywnego podetapu w `tasks/*.md` są zaimplementowane bez atrap.
3. Pełny zestaw testów regresyjnych i nowych (`pytest` + `Hypothesis`, a od 004C także `tsc`/`Vitest`/build/przeglądarka) uruchomiony i zielony.
4. Przeprowadzona niezależna kontrola jakości (audyt read-only) dla większych zmian i raport `REVIEW` z dowodami.
5. `README.md`, `ROADMAP.md` i `PROGRESS.md` zaktualizowane zgodnie ze stanem faktycznym.
