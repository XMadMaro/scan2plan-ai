# TASK 005 – Audio and AI (v0.5)

**Status:** **005A `REVIEW`** (implementacja gotowa, niezależny audyt read-only **jeszcze niewykonany**); 005B–005D `NIEROZPOCZĘTE` – wymagają osobnej zgody użytkownika.

## 1. Cel etapu v0.5
Notatka głosowa lub tekstowa z inwentaryzacji → lokalna transkrypcja → propozycje typowanych operacji edycji → podgląd → decyzja człowieka. Aplikacja działa w pełni bez modelu AI. Jedynym źródłem prawdy pozostaje `Apartment`; AI niczego nie zapisuje, nie zatwierdza i nie liczy.

## 2. Podział sekwencyjny (005A → 005D)

| Podetap | Zakres | Nowe zależności | Status |
|---|---|---|---|
| **005A** | Kontrakty propozycji AI, walidator semantyczny, deklaracje historyczne, protokół `ProposalExtractor`, adapter Ollama tylko przez loopback | brak | `REVIEW` |
| **005B** | `audio.py`: walidacja pliku, ekstrakcja przez systemowy `ffmpeg` (`shell=False`), transkrypcja `faster-whisper`, limity czasu i pamięci, zapis tylko w `--workspace` | grupa `[audio]` | `NIEROZPOCZĘTE` |
| **005C** | Endpointy FastAPI: import audio, transkrypcja, generowanie propozycji, powiązanie z `EditSession.preview`; izolacja `--workspace` i nagłówków jak w 004B | brak | `NIEROZPOCZĘTE` |
| **005D** | Panel „Notatki głosowe / Asystent” w `BottomDock`: import, transkrypcja, pytania, `Podgląd na rzucie` → `Zatwierdź` / `Odrzuć`, bez automatycznego `apply` | do sprawdzenia | `NIEROZPOCZĘTE` |

## 3. TASK 005A – co powstało
- `src/scan2plan/ai_proposals.py` – kontrakty i walidator (`evaluate_proposal`, `evaluate_proposal_batch`, `preview_ai_proposal`).
- `src/scan2plan/llm_adapter.py` – `ProposalExtractor`, `ContextSummary`, `OllamaProposalExtractor` (wyłącznie biblioteka standardowa).
- Testy: `tests/test_ai_proposals.py`, `tests/test_llm_adapter.py`, `tests/test_ai_proposals_properties.py`, `tests/test_audit_005a_fixes.py`.

Przepływ: `FieldNoteTranscript` → `ProposalExtractor.extract()` → `AiProposalBatch` (dane niezaufane) → `evaluate_proposal_batch()` → `AiProposal` + `EditImpactPreview` → człowiek używa istniejącego `EditSession`.

### 3.1. Kolejność oceny i statusy
1. **Polityka** → `blocked_policy`: status `approved` / `measured` / `cross_checked`, źródło inne niż `user_statement` / `ai_estimation`, zmiana `structural_type`, odblokowanie elementu `APPROVED`, cytat nieobecny w transkrypcji.
2. **Kontrakt** → `rejected`: nieznana operacja lub pole, `NaN` / `Infinity` / `bool`, wymiar ujemny lub zerowy, wymiar powyżej 1000 m, inna rewizja, niedozwolony identyfikator.
3. **Braki i niejednoznaczność** → `requires_clarification` z pytaniem po polsku.
4. **Podgląd 004A** → `ready_for_preview`, `blocked_policy` (naruszenie `APPROVED`) albo `rejected` (błąd geometrii).

Zapisany status propozycji nie jest zaufany: `preview_ai_proposal` ocenia ją od nowa. Po zmianie rewizji zgłasza `StaleRevisionError`.

### 3.2. Decyzje wykraczające poza treść zlecenia
Punkty 1 i 4 zaakceptował użytkownik (sekcja 4); pozostałe podlegają audytowi.

1. **Liczby muszą pochodzić z cytatu.** Wartości zmieniające geometrię (długość, współrzędne, przesunięcie) muszą wystąpić cyframi w cytowanym fragmencie, inaczej powstaje pytanie – także przy `ai_estimation`. Wymiary opisowe (wysokość, szerokość, grubość, odległość otworu) wolno oszacować, z ostrzeżeniem i statusem `estimated`.
2. **Jednostki nie są zgadywane.** „275” bez jednostki → pytanie; „2,75” bez jednostki → metry z ostrzeżeniem.
3. **Zmiana względna to nie wartość docelowa.** „Skróć o 1,20 m” → pytanie o długość docelową, ponieważ AI nie może jej wyliczyć.
4. **`structural_type` jest całkowicie zablokowany dla AI**, również w stronę `unknown` (zdjęcie oznaczenia `load_bearing`).
5. **AI nie odblokowuje `APPROVED`**, choć silnik 004A dopuszcza to operacją `set_verification_status`.
6. **Pochodzenie jest nadpisywane.** Domyślne `manual_measurement` z `add_opening` nigdy nie trafia do propozycji, a niepewność zastępowanego pomiaru jest czyszczona, o ile operacja na to pozwala.
7. **Blokada modeli chmurowych Ollama.** Ollama potrafi przekazać model `*-cloud` na zewnętrzny serwer mimo adresu `127.0.0.1`. Adapter odrzuca go po nazwie oraz po polach `remote_host` / `remote_model` z `/api/show`, zanim wyśle notatkę.
8. **`schema_version` pozostaje bez zmian.** Transkrypty i propozycje są osobnymi obiektami JSON poza `Apartment`. Format i miejsce pliku w `--workspace` do ustalenia w 005B/005C.

### 3.3. Dowody testowe
Python 3.12.8, z `pdftoppm`:
- Stan wyjściowy: **`156 passed, 1 skipped`** oraz **`24 passed`** (Vitest). Pominięty `tests/test_scene.py:70` wymaga niewersjonowanego pliku z `output/`.
- `RED`: `3 errors` (brak modułów) → `GREEN`: `157 passed` (nowe testy).
- Hypothesis wykryło awarię formatowania dla wymiaru `1e300` → dodano limit 1000 m.
- Własny przegląd adwersaryjny: `15 failed, 2 passed` → wszystkie zielone (ucięte liczby i kontekst cytatu, znaki sterujące, wolno wysyłane nagłówki HTTP).
- Test mutacyjny: po wyłączeniu pojedynczo 19 reguł bezpieczeństwa testy wykryły 18; dla brakującej (liczba spoza cytatu) dodano test, po którym wykrywane jest 19/19.
- Pełna regresja: **`332 passed, 1 skipped`**; `tsc -b` bez błędów, `24 passed`, `vite build` OK.

**Uzupełnienie testów całego backendu (2026-12-23, po commicie `4ed47b0`)**
- 7 nowych plików (6 × `tests/test_*_edge_cases.py` i `tests/test_ai_pipeline_integration.py`): pełny łańcuch notatka → adapter → ocena → podgląd → zapis → cofnięcie, ochrona `APPROVED`, uszkodzone modele, importy, kalibracja, CLI, API i `--workspace`.
- Pokrycie (linie + gałęzie, z podprocesami CLI): **87% → 94%**.
- Testy wykryły dwa błędy sprzed 005A, naprawione `RED → GREEN`:
  1. `geometry.py`: walidacja kończyła się `KeyError` (CLI: traceback, API: 500), gdy ściana wspólna z otworem wskazywała nieistniejący odcinek lub narożnik. Teraz zwraca raport z błędem.
  2. `underlay_import.py`: bez `pdftoppm` zbyt duży skan w PDF był po cichu pomijany; użytkownik dostawał mylący komunikat albo import mniejszego obrazu ze strony (np. logo). Teraz zgłaszany jest limit pikseli.
- Test mutacyjny 15 zabezpieczeń: 13 wykrywanych pojedynczo. Dwie pozostałe kontrole ścieżek w `workspace.py` dublują inną ochronę: po wyłączeniu każdej z nich osobno wyjście poza katalog nadal jest blokowane.

### 3.4. Ograniczenia
- **Nie sprawdzono z prawdziwym modelem.** Adapter przetestowano tylko z serwerem atrapowym w `tests/`; pola API potwierdzono w kodzie źródłowym Ollama. Jakość propozycji jest nieznana.
- **Brak niezależnego audytu.** Przegląd wykonał autor kodu.
- Liczby słowne („dwa siedemdziesiąt”, „półtora metra”) nie są rozpoznawane – powstaje pytanie.
- Walidator potwierdza, że liczba padła, a nie że dotyczy właściwego elementu lub wymiaru. Rozstrzyga to człowiek w podglądzie.
- Wykrywanie wypowiedzi historycznych opiera się na słowach kluczowych; „drzwi usunięto” zawsze wymaga potwierdzenia, a nietypowe sformułowania mogą zostać pominięte.
- `resize_segment`, `move_coupled_wall_end` i `translate_wall_rigid` nie mają pola czyszczącego niepewność, więc stara wartość `uncertainty_m` pozostaje (istniejące zachowanie 004A).
- Starsze wersje Ollama mogą zignorować `truncate: false` i po cichu uciąć bardzo długą notatkę.

## 4. Decyzje użytkownika po 005A (2026-12-23)
1. **Liczby zmieniające geometrię wyłącznie z cytatu** – zaakceptowane.
2. **Całkowity zakaz zmiany `structural_type` przez AI** – zaakceptowany.
3. **`AGENTS.md`** – dopisano opcjonalny etap v0.5 bez osłabiania pozostałych reguł.
4. **Runtime LLM: Ollama.** Adapter pozostaje przy natywnym `/api/chat`. Według kodu źródłowego Ollama endpoint `/v1/chat/completions` nie przyjmuje `num_ctx` ani `truncate`, więc długa notatka mogłaby zostać po cichu ucięta, a jego odpowiedź nie zawiera `remote_host` / `remote_model`. `llama-server`, LM Studio lub vLLM można w przyszłości obsłużyć osobnym adapterem `ProposalExtractor`.
5. **Bez Antigravity i bez chmurowego API w v0.5.** Ewentualny tryb chmurowy opt-in wymagałby osobnej decyzji i zmiany `AGENTS.md`.
6. **Niezależny audyt read-only** – do wykonania przez drugiego agenta na gałęzi z PR; do tego czasu 005A pozostaje w `REVIEW`.

Nadal otwarte: zgoda na start 005B oraz próba modelu decyzyjnego (4.1).

### 4.1. Czym zastąpić Ollama – propozycja, niewdrożona
Basal i Gemini Decision 2 to modele decyzyjne: wybierają spośród podanych odpowiedzi i zwracają prawdopodobieństwo. Nie generują tekstu, więc nie zastąpią obecnego adaptera bez zmiany podejścia.

| | Ollama (obecnie) | Basal | Gemini Decision 2 |
|---|---|---|---|
| Działa lokalnie | tak | tak | nie, tylko chmura |
| Sam zapisuje propozycję w JSON | tak | nie | nie |
| Może wymyślić identyfikator | tak, walidator odrzuca | nie, wybiera z listy | nie, wybiera z listy |
| Zgodność z decyzją 5 | tak | tak | nie |

Możliwy podział z Basal: Python przygotowuje listę operacji i elementów, model wybiera, a długość odczytuje z cytatu istniejący parser. Niska pewność daje `requires_clarification`. Byłby to osobny adapter `ProposalExtractor`; walidator pozostaje bez zmian. Nierozwiązane: podział notatki z kilkoma zmianami. Przed decyzją potrzebna jest próba na prawdziwych polskich notatkach.

## 5. Poza zakresem v0.5
Chmurowe API AI, autonomiczni agenci z dowolnym tool-calling, usuwanie ścian na podstawie wypowiedzi, DOCX/XLSX/ZIP (v0.6), inwentaryzacja różnicowa (v0.7), SQLite/auth/GUGiK (v0.8).
