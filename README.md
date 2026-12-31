# Scan2Plan AI – v1.0 Business Pilot / v1.2 Android (w REVIEW)

Lokalny (local-first), deterministyczny silnik geometryczny, silnik edycji, inwentaryzacja różnicowa (`archival`/`observed`/`proposed`/`as_built`), generator dokumentacji roboczej (`DOCX`, `XLSX`, foto `PDF`, `ZIP`), kartoteka SQLite z kontekstem `GUGiK/Geoportal` (`v0.8`), przedmiar ilościowy (`v0.9`), moduł pilotażu (`v1.0`), pomiary mobilne Android bez LiDAR (`v1.2`: `012A–012C ZATWIERDZONY`, `012D REVIEW`), lokalny serwer FastAPI oraz interaktywny edytor SVG (React + TypeScript) platformy inwentaryzacji mieszkań **Scan2Plan AI**.

Przepływ (v0.1–v1.2: **004A–010D** + **012A–012D**):

```text
archiwalny rzut (PDF / JPG / PNG / DXF) -> import-underlay -> calibrate (2 pkt + cross-check) -> vectorize
        ↓
apartment.json (schema 1.0, 1.1 lub 1.2) <-> WorkspaceStore (--workspace) <-> FastAPI (127.0.0.1) <-> React/SVG Editor (Preview -> Apply / Undo / Redo)
        ↓
deterministyczna geometria (room_boundary, wall_face, wall_axis, wall_geometry) + walidacja
        ↓
inventory.dxf + inventory.pdf (poglądowy lub 1:20 / 1:50 / 1:100) + inventory.svg + validation.json
        ↓ (+ osobne dossier: karta lokalu i zdjęcia bez EXIF/GPS/XMP/IPTC/ICC)
karta_lokalu.docx + zestawienie.xlsx (6 arkuszy) + dokumentacja_foto.pdf + paczka.zip (manifest SHA-256)
```

## Wymagania
- Python **3.12+**
- Brak wymaganych zewnętrznych API (po instalacji zależności działa w pełni offline).
- Opcjonalnie, tylko do notatek głosowych: systemowy `ffmpeg` i własny klucz Google Gemini.

## Instalacja i uruchomienie – Linux / macOS

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[web,docs,dev]"
```

*(Grupa `[docs]` — `python-docx`, `openpyxl` — jest opcjonalna; rdzeń, edytor SVG, foto PDF i testy spoza `[docs]` działają bez niej.)*

Uruchomienie pełnego zestawu testów backendu (**964 testy**: regresja v0.1–v1.0 + pomiary mobilne v1.2 `012A–012C` + przypadki brzegowe + `Hypothesis`; testy nagrań wymagają `ffmpeg`):

```bash
pytest -v
```

Zbudowanie i uruchomienie interaktywnego edytora SVG (wymaga Node.js 22+ tylko przy budowaniu; po `build` aplikacja działa w 100% offline):

```bash
npm install --prefix frontend
npm --prefix frontend run typecheck && npm --prefix frontend test && npm --prefix frontend run build
python -m scan2plan serve --workspace examples --port 8000 --frontend-dist frontend/dist
# Otwórz w przeglądarce: http://127.0.0.1:8000
# Dokumentacja OpenAPI:  http://127.0.0.1:8000/api/docs
# Nowy projekt bez ręcznego JSON: przycisk „Nowy projekt” (Prostokąt / Nieregularny / Dalmierz / Podkład archiwalny).
# Podkłady (PDF/PNG/JPG/DXF) możesz wskazać z katalogu --workspace albo wczytać z komputera (kopiowane do workspace/underlays/).
```

Polecenia CLI:

```bash
# Pojedyncze pomieszczenie (schema 1.0)
python -m scan2plan validate examples/apartment_rectangle.json
python -m scan2plan inspect examples/apartment_rectangle.json
python -m scan2plan export examples/apartment_rectangle.json --output output

# Wielopomieszczeniowe mieszkanie z fizycznymi ścianami, drzwiami i oknami (schema 1.1) – PDF w skali 1:50
python -m scan2plan validate examples/apartment_multi_room.json
python -m scan2plan inspect examples/apartment_multi_room.json
python -m scan2plan export examples/apartment_multi_room.json --output output --scale 1:50 --paper A4

# Triangulacja pomiarów z dalmierza laserowego (długości boków + przekątne -> apartment.json)
python -m scan2plan triangulate examples/measurements_kamienica.json --output output/from_laser.json

# Import, kalibracja 2-punktowa i wektoryzacja na archiwalnym rzucie (schema 1.2)
python -m scan2plan import-underlay examples/underlay_demo/archival_kamienica_demo.png --output output/underlay_demo/underlay_demo.json
python -m scan2plan calibrate output/underlay_demo/underlay_demo.json examples/underlay_demo/calibration_demo.json --output output/underlay_demo/underlay_demo_calibrated.json
python -m scan2plan vectorize examples/underlay_demo/vectorization_demo.json --output output/underlay_demo/apartment_archival_demo.json --overlay-svg output/underlay_demo/overlay_demo.svg
python -m scan2plan export output/underlay_demo/apartment_archival_demo.json --output output/underlay_demo/export --scale 1:50 --paper A4 --with-underlay

# Walidacja danych błędnych (samoprzecięcie – blokuje eksport)
python -m scan2plan validate examples/apartment_invalid.json --report output/validation_invalid.json
```

## Notatki głosowe i asystent AI (opcjonalne, etap v0.5 `ZATWIERDZONY`)

Domyślnie wyłączone. Polecenia CLI i zakładka **„Notatki / Asystent”** w dolnym panelu edytora (`http://127.0.0.1:8000`) wysyłają dane do Google Gemini wyłącznie na wyraźne polecenie użytkownika (`store: false`, płatne według cennika Google) albo łączą się z lokalnym serwerem Ollama przez loopback (`127.0.0.1:11434`). `transcribe` wysyła dźwięk nagrania, a `propose` treść notatki i listę elementów mieszkania z wymiarami. Reszta programu działa w pełni offline bez nich.

```bash
sudo apt install ffmpeg
read -rs GEMINI_API_KEY && export GEMINI_API_KEY   # wklej klucz i naciśnij Enter; nie trafi do historii poleceń

# Ścieżki są względne wobec katalogu roboczego (tu: ~/mieszkanie)
python -m scan2plan transcribe nagranie.m4a --workspace ~/mieszkanie
# Sprawdź tekst i popraw go w zapisanym pliku, a potem użyj jego nazwy:
python -m scan2plan propose apartment.json transcripts/note_0123456789ab.json --workspace ~/mieszkanie
# Notatka wpisana ręcznie, bez nagrania:
python -m scan2plan propose apartment.json --text "Salon ma wysokość 2,75 m." --workspace ~/mieszkanie
```

`propose` i panel „Notatki / Asystent” nigdy nie zapisują ani nie zatwierdzają zmian automatycznie (wymagany świadomy **Podgląd na rzucie** → **Zatwierdź zmianę** / **Odrzuć**).

## Instalacja i uruchomienie – Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[web,dev]"
pytest -v
python -m scan2plan serve --workspace examples --port 8000
python -m scan2plan inspect examples\apartment_multi_room.json
python -m scan2plan export examples\apartment_multi_room.json --output output --scale 1:50 --paper A4
python -m scan2plan triangulate examples\measurements_kamienica.json --output output\from_laser.json
```

*(Jeśli na systemie brak domyślnej czcionki TTF z polskimi znakami, wskaż plik czcionki zmienną środowiskową `SCAN2PLAN_PDF_FONT`.)*

## Pliki przykładowe
- `examples/apartment_rectangle.json` – prostokąt 4 × 3 m (schema 1.0, 12,00 m²).
- `examples/apartment_l_shape.json` – pomieszczenie wklęsłe w kształcie L (16,00 m²).
- `examples/apartment_irregular.json` – nieregularny pokój ze starej kamienicy z kątem 83°.
- `examples/apartment_invalid.json` – obrys samoprzecinający się (test blokady eksportu).
- `examples/apartment_multi_room.json` – mieszkanie 2-pokojowe (Salon + Kuchnia, wspólna ściana 15 cm, ściany zewnętrzne 38 cm, drzwi, okna, powierzchnie brutto i netto, schema 1.1).
- `examples/measurements_kamienica.json` – pomiary z dalmierza laserowego (4 boki + przekątna główna + przekątna kontrolna dla pokoju z kątem 83°).
- `examples/underlay_demo/` – syntetyczne podkłady archiwalne (`archival_kamienica_demo.png`, `.pdf` 1:50, `.dxf` mm z kątem 83°) oraz `calibration_demo.json` i `vectorization_demo.json`.

## Pliki wynikowe eksportu
- `output/inventory.dxf` – rysunek R2010 w milimetrach (`$INSUNITS=4`) z warstwami `A-WALL-EXISTING`, `A-ROOM`, `A-TEXT`, `A-WARNINGS`, `A-DOOR`, `A-WINDOW`, `A-DIMENSIONS`, automatycznie ponownie otwierany i audytowany (`ezdxf`).
- `output/inventory.pdf` – wektorowy rzut poglądowy lub rysunek w rzeczywistej skali (`1:20` / `1:50` / `1:100`, `A4` / `A3`) z podziałką liniową, polskimi znakami i kontrolą przepełnienia arkusza, weryfikowany przez `pypdf`.
- `output/inventory.svg` – natywny wektorowy SVG z odwróconą osią Y i stabilnymi atrybutami `data-room-id`, `data-wall-id`, `data-segment-id`, `data-vertex-id`, `data-door-id`, `data-window-id`, `data-opening-id`, weryfikowany programowo.
- `output/validation.json` – ustrukturyzowany raport walidacji (błędy, ostrzeżenia, informacje).

*(Eksport CLI jest transakcyjny – zapis odbywa się przez katalog roboczy, więc błąd generacji nie nadpisuje wcześniej poprawnych plików w `output/`.)*

## Dokumentacja automatyczna, zdjęcia i paczka ZIP (etap v0.6 `ZATWIERDZONY`)

Metadane karty lokalu oraz załączniki fotograficzne zapisywane są w osobnym pliku `dossiers/<slug>_<hash8>.json` poza modelem geometrycznym `Apartment` (`1.0–1.2`), co eliminuje kolizje między kopiami `Save As`. Przycisk **„Dokumentacja”** w górnym pasku edytora pozwala edytować kartę lokalu, zarządzać zdjęciami (JPG/PNG/WEBP, maks. `15 MB` i `50` zdjęć; automatyczny `exif_transpose` i pełny strip `EXIF/GPS/XMP/IPTC/ICC/COM`) i przeglądać braki/osierocone powiązania. Okno **„Eksportuj”** generuje `PDF`, `DXF`, `SVG`, `JSON`, `DOCX`, `XLSX`, `Foto PDF` i transakcyjną paczkę `ZIP` z `manifest.json` (SHA-256) oraz weryfikacją integralności (`testzip()`, Zip Slip, symlinki, zip bomb, wycieki ścieżek hosta).

```bash
# Karta lokalu DOCX, zestawienie XLSX (6 arkuszy z formułami kompletności) i dokumentacja foto PDF
python -m scan2plan export-docs examples/apartment_multi_room.json --output output/docs

# Kompletna transakcyjna paczka ZIP z manifestem SHA-256
python -m scan2plan export-package examples/apartment_multi_room.json --output output/paczka.zip --scale 1:50 --paper A4
```

Wszystkie dokumenty noszą klauzulę `DOKUMENTACJA ROBOCZA – DO WERYFIKACJI`, brakujące wymiary oznaczają jako `brak danych` (nigdy `0`), opisują powierzchnię podłogi jako geometryczną (bez norm `PN-ISO 9836` / `PN-70/B-02365`) i nie generują fałszywych podpisów, pieczątek ani numerów uprawnień.

## Inwentaryzacja różnicowa i historia zmian (etap v0.7 `ZATWIERDZONY`)

Model `Apartment` (`1.0–1.2`) pozostaje niezmieniony — rodowód (`lineage`), trwały dziennik zmian i niemutowalne snapshoty zapisywane są w katalogu roboczym `--workspace` w sidecarach `history/<slug>_<hash8>.json` oraz `snapshots/<slug>_<hash8>/<snapshot_id>.json` (z ochroną przed symlinkami i weryfikacją SHA-256). W edytorze przyciski **„Nowy stan”** i **„Porównaj”** oraz zakładka **„Historia”** w dolnym panelu pozwalają tworzyć warianty (`archival`/`observed`/`proposed`/`as_built` z zachowaniem `project_id` i blokad `APPROVED`), zapisywać snapshoty i porównywać stany (widoki: wyburzenia, nowe elementy, łączny; eksport `JSON`/`SVG`/`DXF`/`PDF`/`raport PDF`/opcjonalne `[docs]` `XLSX`/`DOCX`/transakcyjny `ZIP`).

```bash
# Sklonowanie modelu do nowego stanu (opcjonalnie z --workspace dla zapisu lineage w history/)
python -m scan2plan clone-state obs.json --state proposed --output prop.json --workspace ~/mieszkanie --note "Wariant A"

# Porównanie dwóch stanów i eksport wszystkich formatów (dodaj --no-docs bez grupy .[docs])
python -m scan2plan diff baseline.json target.json --output output/diff --format all --scale 1:50 --paper A4
```

## Przedmiar ilościowy – Quantity Takeoff (etap v0.9 `ZATWIERDZONY`)

Czysty przedmiar ilościowy bez cen jednostkowych (w `XLSX`/`CSV` puste kolumny do ręcznego wpisania cen `PLN`). Profil wykończeń, zapasów materiałowych (domyślnie `0%` + preset `+10%/+7%/+5%`) i trybu odliczeń (`exact_net` / próg KNR) zapisywany jest w osobnym pliku sidecar `takeoffs/<slug>_<hash8>.json` poza modelem `Apartment` (`1.0–1.2`). Przycisk **„Przedmiar”** w górnym pasku edytora (lazy-loaded) otwiera 3-zakładkowy dialog (`Wykończenia i reguły`, `Powierzchnie i materiały`, `Rozbiórki i nowe`) z eksportem `XLSX` (opcjonalne `[docs]`, 5 arkuszy), `CSV` (UTF-8 BOM, `;`) i `JSON`.

```bash
# Przedmiar z typowym zapasem, progiem KNR i rozbiórkami (JSON / CSV / XLSX)
python -m scan2plan takeoff target.json --baseline baseline.json --preset-waste --deduction-mode knr_threshold --format xlsx -o output/przedmiar.xlsx
python -m scan2plan takeoff target.json --format csv -o output/przedmiar.csv
```

## Pilotaż mieszkań – Business Pilot (etap v1.0 `ZATWIERDZONY`)

Lokalny moduł do przeprowadzenia i raportowania pilotażu na rzeczywistych mieszkaniach (dalmierz laserowy + Android, bez wymogu LiDAR): sidecar `pilots/<case_id>.json` poza modelem `Apartment` (`1.0–1.2`), checklista terenowa, próbki kontrolne (`±20 mm` informacyjnie), porównanie z modelem referencyjnym (`±1,0%` pow. informacyjnie), rejestr czasu pracy (oszczędności liczone wyłącznie dla wpisów z jawnie podanym `baseline_minutes` + `baseline_source`, bez stawek PLN) oraz uwagi architekta/inspektora. Przycisk **„Pilot”** w górnym pasku edytora (lazy-loaded) otwiera 4-zakładkowy dialog z eksportem `PDF`, `CSV` (UTF-8 BOM), `JSON` i opcjonalnego `XLSX` (`[docs]`). Protokół terenowy: [docs/pilot_protocol_pl.md](docs/pilot_protocol_pl.md).

```bash
python -m scan2plan pilot init --workspace examples --case-id lokal_1 --title "Mieszkanie próbne" --project apartment_multi_room.json
python -m scan2plan pilot report --workspace examples --format pdf -o output/raport_pilotazowy.pdf
```

## Pomiary mobilne Android i dalmierz ręczny (etap v1.2: `012A–012C ZATWIERDZONY`, `012D REVIEW`)

Moduł offline przeznaczony pod telefony bez LiDAR (**Samsung Galaxy A51 5G** z opcjonalnym ARCore oraz **Redmi Note 15**) i dalmierze laserowe bez Bluetooth (np. **Parkside**): sztywne składanie `SE(2)` wielu pomieszczeń (z obsługą triangulacji kątów nie-90°, orientacji CW↔CCW oraz materializacją otworów drzwi/okien z telefonu, bez zgadywania grubości ściany, wysokości ani parapetu), aplikacja Android (`v3.6`) z interaktywnym szkicem 2D, **ARCore `1.54.0` 3D wireframe punkt-po-punkcie + opcjonalnym pomiarem sufitu `↑`**, blokadą płaszczyzny podłogi (`±8 cm`) i strażnikiem orientacji we wnękach, **szybką korektą długości ściany AR + `Cofnij` + `Przepisz na dalmierz Parkside` (z pustymi polami)**, **szkicem 2D palcem punkt-po-punkcie (`3–40` rogów)** pod Parkside, szybkimi otworami (`+ Drzwi`/`+ Okno`), miniaturami zdjęć i lokalnymi notatkami głosowymi `.m4a` (zero uprawnień `INTERNET`), weryfikacja paczek `.s2p-capture.zip` przenoszonych ręcznie przez USB lub Dysk Google (strumieniowe CRC-32, Zip Slip/Bomb, SHA-256, automatyczny strip EXIF/GPS ze zdjęć), opcjonalne dekodery ramek BLE (`generic_ascii`, `leica_disto_float32_le`, `bosch_mt_float32_le` — bez wymyślonego protokołu Parkside) oraz lazy-loaded okno **„Import z Androida / łączenie pokoi”** w kreatorze **„Nowy projekt”**. Punkty z ARCore są zawsze oznaczane jako `ARCORE` + `unverified`.

```bash
python -m scan2plan capture stitch bundle.json --output stitched.json
python -m scan2plan capture validate-bundle paczka.s2p-capture.zip
python -m scan2plan capture import paczka.s2p-capture.zip --workspace examples --target lokal_android.json
python -m scan2plan capture parse-ble --profile generic_ascii --text "2850 mm"

# Aplikacja Android (offline, bez uprawnień INTERNET; APK debug: android/app/build/outputs/apk/debug/app-debug.apk)
JAVA_HOME=/opt/android-studio/jbr ANDROID_HOME="$HOME/Android/Sdk" ./android/gradlew -p android testDebugUnitTest assembleDebug --no-daemon
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
```

## Ograniczenia (stan po v1.0 `1.0.0` `ZATWIERDZONY`, v1.2 `012A–012C ZATWIERDZONY`, `012D REVIEW`)
- Etapy **v0.4 (`0.4.0`, `004A–004D`)**, **v0.5 (`005A–005D`)**, **v0.6 (`006A–006D`)**, **v0.7 (`007A–007D`)**, **v0.8 (`0.8.0`, `008A–008D`)** i **v0.9 (`0.9.0`, `009A–009D`)** są ukończone i zatwierdzone. Kreator nie dodaje ścian fizycznych ani otworów (robi się to w edytorze po utworzeniu projektu). Format `HEIC`/`HEIF` nie jest obsługiwany (konwertuj do JPG/PNG/WEBP).
- Elementy odrysowane z podkładu mają zawsze stan `archival` i status `unverified`; kreator nie nadaje statusu `approved`.
- Serwer jest przeznaczony wyłącznie do pracy lokalnej (`127.0.0.1` / `localhost` / `::1`) — bez warstwy autoryzacji nie należy wystawiać go bezpośrednio na publiczny internet.
- Rasteryzacja wektorowych plików PDF wymaga narzędzia systemowego `pdftoppm` (`poppler-utils`); na Windows bez `pdftoppm` obsługiwany jest fallback dla PDF z osadzonym rastrem lub import PNG/JPG.
- Brak obsługi binarnego formatu `DWG` oraz automatycznego rozciągania osi (wykrywanie skurczu/anizotropii raportuje ostrzeżenie bez zniekształcania kątów).
- Powierzchnia podłogi ma charakter **geometryczny** (w kolejnych etapach dodane zostaną profile norm PN-70/B-02365 oraz PN-ISO 9836 dla powierzchni użytkowej).
- Triangulacja obsługuje pojedyncze pomieszczenie z triangulacją wachlarzową z wybranego narożnika bazowego (w tym kształty wklęsłe z jawnymi orientacjami lub dezambiguacją przekątnymi kontrolnymi).
