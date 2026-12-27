# TASK 005 – Audio and AI (v0.5)

**Status:** **`ZATWIERDZONY`** — **005A, 005B, 005C i 005D** odebrane przez użytkownika (2026-12-27; `771 pytest`, `31 Vitest`, `tsc`/`vite build`, re-audyty read-only `ZATWIERDZALNE`, przeglądarka live `10/10 PASS`).

## 1. Cel etapu v0.5
Notatka głosowa lub tekstowa z inwentaryzacji → transkrypcja → propozycje typowanych operacji edycji → podgląd → decyzja człowieka. Aplikacja działa w pełni bez modelu AI. Jedynym źródłem prawdy pozostaje `Apartment`; AI niczego nie zapisuje, nie zatwierdza i nie liczy.

## 2. Podział sekwencyjny (005A → 005D)

| Podetap | Zakres | Nowe zależności | Status |
|---|---|---|---|
| **005A** | Kontrakty propozycji AI, walidator semantyczny, deklaracje historyczne, protokół `ProposalExtractor`, adapter Ollama tylko przez loopback | brak | `ZATWIERDZONY` |
| **005B** | `audio.py`: walidacja pliku, dekodowanie przez systemowy `ffmpeg` (`shell=False`), limity czasu i pamięci, zapis tylko w `--workspace`; opcjonalne Gemini (transkrypcja i propozycje); polecenia `transcribe` i `propose` | brak | `ZATWIERDZONY` |
| **005C** | Endpointy FastAPI: import audio, transkrypcja, generowanie propozycji, powiązanie z `EditSession.preview`; izolacja `--workspace` i nagłówków jak w 004B | brak | `ZATWIERDZONY` |
| **005D** | Panel „Notatki głosowe / Asystent” w `BottomDock`: import, transkrypcja, pytania, `Podgląd na rzucie` → `Zatwierdź` / `Odrzuć`, bez automatycznego `apply` | brak | `ZATWIERDZONY` |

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

1. **Liczby muszą pochodzić z cytatu.** Każdy wymiar musi wystąpić cyframi w cytowanym fragmencie, inaczej powstaje pytanie – także przy `ai_estimation` (decyzja 7 w sekcji 4). Wyjątek: zgadnięta wysokość lub wysokość parapetu nowego otworu jest pomijana i pozostaje `null`, z ostrzeżeniem.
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
5. **Bez Antigravity.** Pierwotnie także bez chmurowego API; zmienione tego samego dnia: użytkownik zgodził się na opcjonalne Gemini (domyślnie wyłączone, własny klucz) oraz na start 005B. `AGENTS.md` zaktualizowany.
6. **Niezależny audyt read-only** – wykonany przez drugiego agenta (sekcja 5.5). 005A i 005B pozostają w `REVIEW` do próby z prawdziwym Gemini i decyzji użytkownika.
7. **AI nie wymyśla żadnych wymiarów** (zalecenie z re-audytu, Opcja A). `ai_estimation` oznacza odtąd niepewną interpretację liczby z notatki i zawsze daje status `estimated`.

Nadal otwarte: zgoda na start 005C, lokalna transkrypcja `faster-whisper` (sekcja 5.4) oraz próba modelu decyzyjnego (4.1).

### 4.1. Czym zastąpić Ollama – propozycja, niewdrożona
Basal i Gemini Decision 2 to modele decyzyjne: wybierają spośród podanych odpowiedzi i zwracają prawdopodobieństwo. Nie generują tekstu, więc nie zastąpią obecnego adaptera bez zmiany podejścia.

| | Ollama (obecnie) | Basal | Gemini Decision 2 |
|---|---|---|---|
| Działa lokalnie | tak | tak | nie, tylko chmura |
| Sam zapisuje propozycję w JSON | tak | nie | nie |
| Może wymyślić identyfikator | tak, walidator odrzuca | nie, wybiera z listy | nie, wybiera z listy |
| Zgodność z decyzją 5 | tak | tak | tak, od zgody na Gemini |

Możliwy podział z Basal: Python przygotowuje listę operacji i elementów, model wybiera, a długość odczytuje z cytatu istniejący parser. Niska pewność daje `requires_clarification`. Byłby to osobny adapter `ProposalExtractor`; walidator pozostaje bez zmian. Nierozwiązane: podział notatki z kilkoma zmianami. Przed decyzją potrzebna jest próba na prawdziwych polskich notatkach.

## 5. TASK 005B – co powstało
- `src/scan2plan/audio.py` – `prepare_recording()`: sprawdza plik i dekoduje go do WAV mono 16 kHz.
- `src/scan2plan/gemini_adapter.py` – `GeminiTranscriber` i `GeminiProposalExtractor` (tylko biblioteka standardowa). Adapter Ollama nadal łączy się wyłącznie z tym komputerem.
- `workspace.py` – zapis `transcripts/<id>.json` i odczyt transkrypcji; `cli.py` – polecenia `transcribe` i `propose`.
- Testy: `tests/test_audio.py`, `tests/test_gemini_adapter.py`, `tests/test_cli_ai.py`.

Przepływ: nagranie → `transcribe` → plik tekstowy do sprawdzenia i poprawienia → `propose` → lista propozycji i pytań. `propose` nie zmienia projektu; zatwierdzanie w edytorze to 005C/005D.

### 5.1. Zasady
1. **Domyślnie wyłączone.** Bez `GEMINI_API_KEY` polecenia kończą się błędem, zanim nagranie zostanie otwarte. Klucz nie jest nigdzie zapisywany ani wyświetlany.
2. **Co trafia do Google:** dźwięk nagrania (bez obrazu i metadanych, np. miejsca nagrania), a przy propozycjach treść notatki oraz lista elementów mieszkania z nazwami i wymiarami. Każde zapytanie ma `store: false`, bo domyślnie Google przechowuje treść (55 dni na płatnym planie). Według warunków Google płatne treści mogą być mimo to przez ograniczony czas zapisywane w logach.
3. **Bez ponawiania.** Każda próba kosztuje, więc decyzję podejmuje użytkownik. Istniejąca transkrypcja tego samego nagrania zatrzymuje polecenie przed wysłaniem.
4. **Tryb `verbatim`.** Tryb `smart` wygładza wypowiedź i wykonuje polecenia edycyjne wypowiedziane w nagraniu.
5. **Limity:** nagranie do 10 min i 500 MB, `ffmpeg` do 120 s i 2 GB pamięci (limit pamięci tylko w systemie Linux), odpowiedź modelu do 8192 tokenów. Za długie nagranie jest odrzucane, a nie ucinane.
6. **Format z sygnatury pliku, nie z rozszerzenia.** Listy odtwarzania są odrzucane, bo mogłyby otwierać inne pliki lub adresy.
7. **Grupa `[audio]` nie powstała**, ponieważ nie doszła żadna zależność Pythona.

### 5.2. Dowody testowe
Python 3.12.8, prawdziwy `ffmpeg` 9.0.2; `tests/test_audio.py` także z `ffmpeg` 4.2.2:
- `RED`: `3 errors` (brak modułów) → `GREEN`.
- Pełna regresja: **`682 passed, 1 skipped`** (przedtem `558 passed, 1 skipped`), bez zmiany wcześniejszych oczekiwań.
- Test mutacyjny 22 zabezpieczeń: 20 wykrywanych. Dwa pozostałe mają drugą ochronę: `-protocol_whitelist` (listy odtwarzania odrzuca już kontrola sygnatury) i odrzucanie przekierowań (wymagany jest też status `completed`).
- Jednorazowa próba z lokalnym serwerem TLS: wysyłka 10 min dźwięku, zadziałanie limitu czasu i odrzucenie niezaufanego certyfikatu.

### 5.3. Ograniczenia
- **Nie sprawdzono z prawdziwym Gemini** – w środowisku nie było klucza. Zapytania zbudowano według dokumentacji Google i typów z `google-genai` 3.12.0, a testy używają serwera atrapowego. Jakość transkrypcji polskich wymiarów i propozycji jest nieznana.
- Nie wiadomo, czy Gemini zapisze wymiary cyframi. Liczby słowne nadal kończą się pytaniem.
- Transkrypcję poprawia się na razie w pliku JSON; okno edycji to 005D.
- Dane z pliku transkrypcji są tak samo niezaufane jak odpowiedź modelu.

### 5.4. Do decyzji
- Czy dodać lokalną transkrypcję `faster-whisper` (grupa `[audio]`) w osobnym kroku. Protokół `Transcriber` jest na to gotowy.
- Oryginalne nagranie pozostaje w katalogu roboczym po transkrypcji – do potwierdzenia.


### 5.5. Niezależny audyt i poprawki (2026-12-23)
Audyt read-only commitu `2062e60`: 0 CRITICAL, 0 HIGH, 4 MEDIUM, 6 LOW. Uwagi 1–9 odtworzono testami w `tests/test_audit_005b_fixes.py` (`30 failed`), a potem poprawiono.

| # | Uwaga | Poprawka |
|---|---|---|
| 1 | Szacunek AI z wymyśloną niepewnością i statusem `unverified` | Szacunek ma zawsze status `estimated`; niepewność musi paść w cytacie, inaczej powstaje pytanie |
| 2 | `store: false` można było nadpisać | Model i `store` są ustawiane jako ostatnie |
| 3 | Pominięte opisy przeszłości („była tu”, „zlikwidowano”, „wcześniej”) | Rozszerzona lista, także „już nie ma” i notatki bez polskich znaków |
| 4 | Komunikaty `ffmpeg` bez limitu w pamięci | Zachowywane jest pierwsze 64 KB |
| 5 | Obniżenie statusu pomiaru bez ostrzeżenia | Ostrzeżenie z dotychczasowym i nowym statusem |
| 6 | Pomijany minus w przesunięciu | Wartość dodatnia przy wypowiedzianym minusie → pytanie |
| 7 | Tagi `llama3-cloud:latest`, `llama3:cloud-preview` | Odrzucane po nazwie |
| 8 | Dwa równoczesne zapisy transkrypcji | Nazwa jest rezerwowana przez wyłączne utworzenie pliku |
| 9 | Cyfry spoza ASCII | Nie są dowodem → pytanie |
| 10 | Brak próby z prawdziwym modelem | Zamknięte dla Gemini (2026-12-27): `gemini-3.5-flash-lite` `19/19` odpowiedzianych (`0` wycieków) + `gemini-transcribe-1` `113,4 s` / `2,12 s` / `6/6` liczb z dalmierza; nagranie 8–10 min i lokalny Ollama opcjonalnie później |

- **Bez zmian:** limit pamięci `ffmpeg` nadal jest nakładany tuż po starcie procesu (część uwagi 4). `preexec_fn` nie jest bezpieczne w programie z wątkami, a `ffmpeg` nie zajmuje wcześniej dużej pamięci.
- **Do 005C:** `propose` używa `base_revision=0`, bo CLI nie ma sesji; API musi przekazywać bieżącą rewizję z `EditSession`. Podczas zapisu transkrypcji przez chwilę istnieje pusty plik, więc równoległy odczyt w API nie może uznać go za uszkodzoną transkrypcję (`LOW` z re-audytu).
- Test mutacyjny poprawek: 12/12 wykrywanych. Pełna regresja: **`721 passed, 1 skipped`**, bez zmiany wcześniejszych oczekiwań.
- **Re-audyt commitu `f19360f`:** uwagi 1–9 zamknięte, 0 CRITICAL / 0 HIGH / 0 MEDIUM; uwaga 10 otwarta.
- **Po re-audycie wdrożono decyzję 7** (`tests/test_ai_no_guessed_dimensions.py`, `RED`: 8 failed → `GREEN`). Ta zmiana nie była jeszcze audytowana. Notatka w starszym teście `test_ai_estimation_is_labelled_and_warned` zawiera teraz liczbę, bo test zakładał dozwolone zgadywanie; jego sprawdzenia są bez zmian. Pełna regresja: **`732 passed, 1 skipped`**.
- **Próba na żywym `gemini-3.5-flash-lite` (2026-12-23, `rostka_sala_glowna.json`):** `v1beta/interactions` i `store: false` działają, ale schemat z `additionalProperties: true` obcinał pola operacji (`{"operation": {"operation": "update_room"}}`). Poprawka z płaskim schematem (`f5b62a0`) okazała się niewystarczająca na benchmarku etapu 1.
- **Live benchmark etapu 1 na `gemini-3.5-flash-lite` (2026-12-27):**
  - Wykryto 2 błędy w obsłudze błędów: `v1beta/interactions` zwraca błędy jako listę `[{"error": ...}]` oraz `HTTP 400` z `details[].reason = "API_KEY_INVALID"`. Naprawiono w `gemini_adapter.py` (`_error_object`, `_error_reason`, `_KEY_ERROR_REASONS` → `GeminiKeyError`) i dodano przerwanie po pierwszym błędzie klucza/limitu w `scripts/benchmark_stage1.py` (`RED`: `5 failed` → `GREEN`).
  - Eksperyment A/B na `c01_room_height_meters` wykazał, że płaski schemat mieszał pola między operacjami (`vertex_id`/`width_m`/`uncertainty_m` w `update_room`), a czysty 11-gałęziowy `anyOf` (6,5 KB, `additionalProperties: false`, tylko `required: ["operation"]`) + `temperature: 0` zwrócił poprawne `{"operation": "update_room", "room_id": "room_salon", "height_m": 2.75}` (`RED`: `2 failed` → `GREEN`).
  - Wynik 20 przypadków (`text_gemini_gemini-3.5-flash-lite_20261227_061446.json` + uzupełnienie `061647.json`): **`18/20 PASS` (`90%`)**, **`0` wycieków wymyślonych wymiarów do `ready_for_preview`** (6 prób zatrzymanych przez walidator), `c01`–`c06`/`c08`–`c12`/`c14`–`c20` PASS. Dwa FAIL: `c07` (`update_segment` zamiast `update_wall`) i `c13` (placeholdery `0.0` odrzucone jako `INVALID_OPERATION`).
  - Po baseline dopisano 2 krótkie reguły w `SYSTEM_PROMPT` (`update_wall` przy niepustym `wall_ids`, zakaz placeholderów `0`) oraz opcjonalną flagę `--delay` w `benchmark_stage1.py` (`RED`: `2 failed` → `GREEN`: `271 passed in 37.96s`).
  - **Ponowny przebieg live po `e557482`** (`text_gemini_gemini-3.5-flash-lite_20261227_064205.json`, `--delay 4.5`): **`19/20 PASS` (`19/19` odpowiedzianych, `0 FAIL`, `0 HTTP 429`, `0` wycieków wymyślonych wymiarów)**; 4 próby zatrzymane przez walidator (`c11`, `c12`, `c15`, `c16`), jedyny błąd to chwilowe `HTTP 503` na `c02` (wcześniej `PASS`). `c07` → `update_wall` (`wall_ext_west_salon`, `0.42`), `c13` → `clarification` (`raw_proposals: []`, `0` prób wymyśleń). Nadal otwarty test `transcribe` (`gemini-transcribe-1`) na prawdziwym nagraniu.

## 5.6. TASK 005C – co powstało (`ZATWIERDZONY`)
- `src/scan2plan/workspace.py`: `RecordingSummary`, `TranscriptSummary`, `TranscriptWriteInProgressError` (`409` dla pustego pliku 0 B podczas równoczesnego zapisu), `list_recording_files()`, `save_recording_upload_tracked()` (limit 50 MB base64, whitelist, SHA-256 dedup, zapis atomowy, symlinki zabronione), `list_transcripts()` (pomija 0 B i niezgodny `transcript_id`), `read_transcript()` (`FileNotFoundError` → `404`), `update_transcript_text()` (sprawdza zgodność `transcript_id`, edycja wyłącznie pola `text`).
- `src/scan2plan/edit_history.py`: `EditSession._cache_preview()` + `register_preview()` — rejestracja obliczonego już `EditImpactPreview` z weryfikacją `base_revision`, `stale_revision` i `operation_type` (bez podwójnego przeliczania sceny).
- `src/scan2plan/api.py`: 8 nowych endpointów bez `python-multipart` i bez nowych zależności: `GET /api/recordings`, `POST /api/recordings/import` (`recording_lock`), `GET /api/transcripts`, `GET /api/transcripts/{transcript_id}`, `PUT /api/transcripts/{transcript_id}`, `POST /api/transcripts/transcribe` (`in_flight_transcripts` pod `transcript_flight_lock`, cache per SHA-256, klucz sprawdzany przed dekodowaniem), `POST /api/sessions/{session_id}/ai/propose` (bieżąca rewizja `EditSession`, wywołanie LLM poza `lock`, detekcja wyścigu `409 STALE_REVISION`, świeży `rec.resolved_path.parent`, `register_preview()` bez auto-`apply`), `POST /api/sessions/{session_id}/ai/preview` (`fallback_id` wyłącznie dla `note_typed_*`, ponowna ocena zapisanej propozycji). Dodatkowe wzmocnienia po audycie: handler bazowy `LlmAdapterError` (`502`), `model.strip()`, `tuple` w DTO list, defensywna redakcja `GEMINI_API_KEY` w `_sanitize_error_message`.
- Testy: `tests/test_ai_api.py` (pierwotnie `14 failed in 2.37s` → `14 passed`; po audycie `7 failed, 15 passed in 9.99s` → `22 passed in 9.15s`; pełna regresja: **`771 passed, 5 warnings in 143.25s`**; OpenAPI: `31` tras, `SHAPELY_LEAK: False`). Brak zmian w `frontend/`.
- Audyt i re-audyt read-only (2026-12-27): `0 CRITICAL`, `0 HIGH`; wszystkie **`MEDIUM #1–#5` oraz `LOW #1–#6` `CLOSED`**, werdykt **`ZATWIERDZALNE`**. Nieblokujące uwagi: (1) `register_preview()` sprawdza `base_revision` i `operation_type`, nie parametry operacji (`apply()` i tak przelicza operację od zera); (2) `read_transcript()` / `GET /api/transcripts/{id}` nie sprawdzają `transcript_id == path.stem`; (3) drobne luki pokrycia testów (symlink na `GET /api/transcripts` i `ai/propose` z `transcript_id`, `GET` nieistniejącej transkrypcji `404`).

## 5.7. TASK 005D – co powstało (`ZATWIERDZONY`)
- `frontend/src/types/api.ts`, `frontend/src/lib/api.ts`, `frontend/src/lib/labels.ts`: kontrakty DTO v0.5, obsługa `PUT` i 8 metod API nagrań/transkrypcji/propozycji AI, polskie etykiety statusów i deklaracji historycznych (zero nowych zależności NPM i zero CDN).
- `frontend/src/components/AssistantPanel.tsx` (nowy), `frontend/src/components/BottomDock.tsx`, `frontend/src/App.tsx`: zakładka **„Notatki / Asystent”** w `BottomDock` (`hidden={!visible}`, `@container` + `@2xl:`, lazy-load list, osobne stany `geminiModel`/`ollamaModel`, notka `store: false` i `GEMINI_API_KEY` przy `Transkrybuj nagranie (Gemini)`, walidacja `0 B` i `50 MB`, ochrona `transcriptDirty` + `Cofnij zmiany`, `previewSourceProposalId` czyszczące podgląd AI po `Odrzuć`/`Wyczyść wyniki`, blokada `aiBusy`/`aiBusyRef` w `App.tsx`, `refreshSeqRef`, brak auto-`apply`).
- Testy i weryfikacja: `AssistantPanel.test.tsx` (`RED` `2 failed, 3 passed` → `GREEN` `5 passed`), `npm run typecheck` (`0` błędów), `npm run test` (`7` plików, **`31 passed`** w `10.67s`), `npm run build` (`5.47s`, `dist/` bez zewnętrznych CDN), `pytest -q` (**`771 passed, 5 warnings in 142.30s`**).
- Audyt i re-audyt read-only (2026-12-27): `0 CRITICAL`, `0 HIGH`, **`MEDIUM #1–#5` i `LOW #1–#5` `CLOSED`**, werdykt **`ZATWIERDZALNE`**. Nieblokujące obserwacje: przyciski `Anuluj`/`Zatwierdź zmianę` w `BottomDock` dostają `busy` bez `aiBusy` (akcja i tak blokowana przez `aiBusyRef.current` w `App.tsx`); `handleSaveAs`/`handleExport`/`openProjectNow` chronione wizualnie w `TopBar`/`LeftSidebar`.
- Weryfikacja live w przeglądarce (`http://127.0.0.1:8000`, `examples/`, bez `GEMINI_API_KEY`): **10/10 kroków `PASS`** (`0` błędów JS/React, `1` spodziewany `HTTP 401 GEMINI_KEY_ERROR`, `0` żądań zewnętrznych, rewizja pozostała `r0`, układ 1-kolumnowy przy `1050×750` i 2-kolumnowy przy `1440×900`).

## 6. Poza zakresem v0.5
Chmurowe API AI inne niż opcjonalne Gemini, autonomiczni agenci z dowolnym tool-calling, usuwanie ścian na podstawie wypowiedzi, DOCX/XLSX/ZIP (v0.6), inwentaryzacja różnicowa (v0.7), SQLite/auth/GUGiK (v0.8).
