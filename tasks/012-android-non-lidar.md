# TASK 012 – Android and non-LiDAR devices (v1.2)

**Status:** **`012A–012C ZATWIERDZONY`**, **`012D REVIEW`** — aplikacja Android (`android/`) po pakiecie **v3.6** (stabilność `floorY` `±0,08 m` i strażnik orientacji we wnękach, ostrzeżenie `szybki AR`, szybka korekta długości pojedynczej ściany AR + `Cofnij`, konwersja `Przepisz na dalmierz Parkside` ze ściśle pustymi polami + placeholderowym `arHeightHint`/`arSideHints`/`arDiagHints`, atomowa zmiana `roomId`, `writeExportCacheFile`/`copyTo` na `Dispatchers.IO`, pełne domknięcie 3 `MEDIUM` z v3.5, czyste marginesy `FloorplanSketchCanvas` `padTop=44`/`padBottom=36`; `31/31` testów JVM, `V36_FINAL_OK`, re-audyt v3.6 runda 2 `8d300a33`: **`ZATWIERDZALNE`**, live test korekty/Cofnij/konwersji na emulatorze `Medium_Phone_API_37.0`, pełna bramka repo: `964 pytest`, `65 Vitest`, `tsc` `0`, `vite build` `449.75 kB`, `ruff` na nowych plikach `v1.2`: `All checks passed!`). Zaktualizowano `Scan2Plan/app-debug.apk` na Dysku Google (`1gFkVUNh-xPraqEbgrfWWVaBtH9BP8gH-`) do testu na **Samsung Galaxy A51 5G**.

## 1. Sprzęt docelowy użytkownika (potwierdzony 2026-12-29)
- **Dalmierz laserowy:** **Parkside** (bez Bluetooth — tryb ręcznego wpisywania wymiarów jako ścieżka pierwszoplanowa; dekodery BLE pozostają gotowym modułem rozszerzeń pod inne modele typu Leica/Bosch/generic ASCII bez zgadywania protokołu Parkside).
- **Telefon:** **Redmi Note 15** (wg publicznych zgłoszeń w `google-ar/arcore-android-sdk` kompatybilność Google Play Services for AR pod HyperOS bywa niestabilna mimo certyfikacji niektórych wariantów → tryb **Non-AR / Dalmierz** jest trybem głównym, a **ARCore** jest ściśle opcjonalny).
- **Transfer Android → PC:** lokalny plik **`.s2p-capture.zip`** (lub `.json`), przenoszony ręcznie przez USB / **Dysk Google** (bez OAuth i chmurowego API wewnątrz Scan2Plan AI — pełna zgodność z `local-first`).
- **Stan narzędzi Android na Linuxie (2026-12-29):** wtyczka `android-cli-plugin` jest dodana w Antigravity, lecz w `$PATH` brak binarek `android`, `java`, `gradle`, `adb`, `sdkmanager` i `~/Android/Sdk` — dlatego **`012D`** (projekt Kotlin/Gradle/APK) jest przygotowane jako kolejny krok po instalacji SDK na hoście.

## 2. Podział sekwencyjny (`012A → 012D`)

| Podetap | Zakres | Status |
|---|---|---|
| **012A** | `mobile_capture_models.py` (ścisłe `StrictPoint2D`/`StrictPointUV`/`StrictDiagonalMeasurement`/`StrictControlMeasurement`/`StrictOrientation`, `check_tolerance_m <= 0.1`, zakaz `:`), `room_stitching.py` (symetryczne sztywne `SE(2)` z obsługą CW↔CCW, reużycie `triangulation.py`, ostrzeżenia `MISSING_WALL_THICKNESS_GAP_ZERO`/`DISCONNECTED_ROOM`/przekątna), `ble_rangefinder.py` (zakotwiczony regex `\A...\Z`, `float32 LE`), testy `test_room_stitching.py` (`7`), `test_room_stitching_properties.py` (`Hypothesis`), `test_ble_rangefinder.py` (`3`) | `ZATWIERDZONY` |
| **012B** | `capture_io.py` (`.s2p-capture.zip`, strumieniowa weryfikacja CRC-32 bez `zf.testzip()`, Zip Slip/symlink/Zip Bomb/szyfrowany ZIP, limity `5 MB`/`1 MB`, `SHA-256`, `sanitize_photo_bytes()` EXIF/GPS strip, pre-walidacja rozszerzeń/backup+rollback z `post_commit_hook`), `capture_api.py` (`APIRouter /api/captures`), integracja `api.py`/`cli.py` (`scan2plan capture`), testy `test_capture_api.py` (`4`), `test_cli_capture.py` (`1`) | `ZATWIERDZONY` |
| **012C** | Lazy-loaded `CaptureImportDialog.tsx` (`React.lazy` + `LazyErrorBoundary`, `27.37 kB`, główny chunk `449.75 kB < 500 kB`) uruchamiany z `NewProjectWizard` (bez zmian w `TopBar`), zakładki `.zip/.json` i ręczne łączenie pokoi Parkside + opcjonalny dekoder BLE, `CaptureImportDialog.test.tsx` (`4`), `tsc`/`Vitest` (`65 passed`)/`vite build`, live UI `6/6 PASS`, re-audyt `ZATWIERDZALNE` | `ZATWIERDZONY` |
| **012D** | Natywna aplikacja Android (`android/`, AGP `9.1.0` + Gradle `9.3.1` + OpenJDK `25.0.4.1` + `compileSdk 37` + `build-tools 36.0.0`, Kotlin + Compose BOM `2026.11.01` + CameraX `1.5.1` + opcjonalny ARCore `1.48.0`, `0` uprawnień `INTERNET`, `RECORD_AUDIO` opcjonalne offline `.m4a`): v2 interaktywny szkic 2D (`FloorplanPreviewEngine`/`FloorplanSketchCanvas`), szybkie `+ Drzwi`/`+ Okno`, 2-tapowe łączenie ścian, miniatury zdjęć, `VoiceNoteRecorder` (`ON_PAUSE`/`ON_STOP`, `20 MB`), eksport `.s2p-capture.zip` (`50 MB`), ochrona `.corrupt` `draft_v1.json`; v3 `ArProjectionMath.kt` + przebudowany `ArCornerPickerScreen.kt` (wireframe 3D na żywo z `Anchor`, przycinanie near-plane, „gumka” + `snapToClose` z synchroniczną kontrolą `hasSelfIntersection2D`, opcjonalny pomiar wysokości sufitu `Zmierz sufit ↑`, mini-rzut 2D, `DisplayManager` cache) oraz `FingerSketchMath.kt` + `FingerSketchScreen.kt` (obrys palcem punkt-po-punkcie bez 90°, prowadzone pola Parkside + ostrzeżenie o pokojach wklęsłych + opcjonalna przekątna kontrolna, stały pasek `+ Pokój` / `+ Rysuj palcem` / `+ ARCore`). `app-debug.apk` `16M`, `27/27` testów JVM + `FULL_PARITY_OK`, re-audyt v3 runda 2 `ZATWIERDZALNE`, APK zaktualizowany na Dysku Google | `REVIEW` |

## 3. Zasady wiarygodności i bezpieczeństwa (`AGENTS.md`)
- Punkty z **ARCore** zawsze zapisywane jako `MeasurementSource.ARCORE` + `VerificationStatus.UNVERIFIED` (nigdy `MEASURED` bez weryfikacji).
- Brak założeń kątów 90°; brakująca wysokość `height_m` i grubość ściany między pokojami pozostają `None` (dla łączenia pokoi z `wall_thickness_m=None` podgląd używa odstępu `0.0 m` z jawnym ostrzeżeniem `MISSING_WALL_THICKNESS_GAP_ZERO`, a walidator blokuje import do czasu podania zmierzonej grubości ściany — bez zgadywania `0,12 m`).
- Nieprawidłowe/nakładające się pokoje i błędy domknięcia pętli są raportowane bez automatycznego rozciągania lub naprawy geometrii.
- Paczki `.s2p-capture.zip` sprawdzają CRC-32 strumieniowo, limity liczby plików/rozmiaru/kompresji, brak szyfrowania/symlinków/Zip Slip, integralność SHA-256 oraz pełne czyszczenie metadanych EXIF/GPS ze zdjęć (`sanitize_photo_bytes()`).

## 4. Pozostały backlog `LOW` (nieblokujący, z re-audytu runda 2 `0ee6b6a4`)
- `tests/test_capture_api.py:293`: poprawić glob `dossiers/existing_*.json` zamiast `existing.dossier.json`.
- `src/scan2plan/capture_api.py:175-177`: sprzątać sesję, jeśli `build_session_response()` rzuci po `register_session()`.
- `src/scan2plan/capture_io.py:390,399`: ograniczyć rozmiar backupu przed `read_bytes()`.
- `frontend/src/components/CaptureImportDialog.tsx:354,372-375`: wyzerować `setFileUploadReq(null)` na starcie `handleFileChange`.
- `tests/test_room_stitching_properties.py` i `geometry.py:672-685`: rozszerzyć `Hypothesis` o CW/CCW i `not check_rooms_overlap`; osobno utwardzić tolerancję `1-ULP` w `geometry.check_rooms_shared_edges()`.

## 5. Pozostały backlog `LOW` dla `012D` (z re-audytów v2–v3.6 `3e6b106d` + `8d300a33`)
- `MainActivity.kt:343-396`: `saveZipToDeviceAsync` / `shareZipFileAsync` zwracają `true` przed ukończeniem `writeExportCacheFile` (w razie błędu IO pojawi się `Toast`; przy równoczesnym szybkim dwukliku oba zadania dzielą `cacheDir/exports/`).
- `MainActivity.kt:114`: w `catch` dla `createZipDocLauncher` `pendingExportPath = path` zostawia plik w `cacheDir/exports/` do następnego eksportu/restartu.
- `CaptureApp.kt:144-156`: obrót EXIF w lokalnych miniaturkach zdjęć (`decodeThumbnail`, kosmetyka — PC `sanitize_photo_bytes()` obraca poprawnie).
- `FingerSketchScreen.kt`: lokalna kontrola samoprzecięcia wynikowego wielokąta w Kroku 2 (obecnie wykrywana na PC przez `reconstruct_polygon_from_measurements`).
- `ArCornerPickerScreen.kt`: wypełnienie ściany `quad` używa `projPt` bez clippingu (krawędzie 3D są poprawnie przycinane).
- `android/app/build.gradle.kts:20`: włączyć/zweryfikować `release` build (`isMinifyEnabled`, scalony manifest `release`).
