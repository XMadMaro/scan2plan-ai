"""Pure deterministic BLE rangefinder frame decoders (v1.2 – TASK 012A).

Design guarantees:
- Zero Bluetooth daemon or OS dependency; operates strictly on raw byte frames or ASCII strings.
- Supports standard generic ASCII text readouts (e.g. ``3.452``, ``3,452 m``, ``D=3452mm``),
  IEEE-754 little-endian float32 profiles (common in Leica/Bosch-style smart meters).
- Does NOT fabricate or guess any undocumented proprietary Parkside BLE protocol (standard
  Parkside PLEM/PLEMM/PLEMP laser meters have no Bluetooth — use manual input).
- Preserves ``raw_hex`` for auditability and rejects ``NaN``, ``Inf``, non-positive, and >500 m values.
"""

from __future__ import annotations

import math
import re
import struct

from scan2plan.mobile_capture_models import (
    BleProfileName,
    BleRangefinderReading,
    MobileCaptureError,
)

MAX_RANGEFINDER_DISTANCE_M: float = 500.0
_ASCII_DISTANCE_RE = re.compile(
    r"\A(?:[DdLl]\s*[:=]\s*)?(?P<val>\d+(?:[.,]\d+)?)\s*(?P<unit>mm|cm|m)?\Z"
)


class BleDecodeError(MobileCaptureError):
    """Raised when a BLE byte frame or text readout cannot be decoded safely."""


def list_ble_profiles() -> tuple[dict[str, str], ...]:
    """Return metadata for supported BLE decoder profiles (Parkside noted as non-BLE)."""
    return (
        {
            "id": "generic_ascii",
            "label_pl": "Ogólny tekst ASCII (m / cm / mm)",
            "notes_pl": "Obsługuje np. '3.452', '3,452 m', 'D=3452mm'. Nie dotyczy dalmierzy bez BT (np. Parkside).",
        },
        {
            "id": "leica_disto_float32_le",
            "label_pl": "Float32 LE (format Leica DISTO, metry)",
            "notes_pl": "4-bajtowa liczba zmiennoprzecinkowa IEEE-754 little-endian w metrach.",
        },
        {
            "id": "bosch_mt_float32_le",
            "label_pl": "Float32 LE (format Bosch MT, metry)",
            "notes_pl": "Odczytuje float32 LE z bajtów 0..3 (lub offsetu payloadu 2..5 dla ramek 6+ bajtowych).",
        },
    )


def _validate_distance_m(distance_m: float, raw_hex: str) -> float:
    if not math.isfinite(distance_m) or distance_m <= 0.0:
        raise BleDecodeError(
            f"Zdekodowana odległość ({distance_m!r} m) jest nieprawidłowa (ramka: {raw_hex})."
        )
    if distance_m > MAX_RANGEFINDER_DISTANCE_M:
        raise BleDecodeError(
            f"Zdekodowana odległość ({distance_m:.4f} m) przekracza limit {MAX_RANGEFINDER_DISTANCE_M:.0f} m "
            f"(ramka: {raw_hex})."
        )
    return float(distance_m)


def decode_ble_frame(frame: bytes, profile: BleProfileName = "generic_ascii") -> BleRangefinderReading:
    """Decode one raw BLE GATT frame into a verified ``BleRangefinderReading``."""
    if not isinstance(frame, (bytes, bytearray)) or len(frame) == 0:
        raise BleDecodeError("Pusta ramka BLE (0 bajtów).")
    raw_bytes = bytes(frame)
    raw_hex = raw_bytes.hex()

    if profile == "leica_disto_float32_le":
        if len(raw_bytes) < 4:
            raise BleDecodeError(
                f"Ramka Leica float32 LE jest za krótka ({len(raw_bytes)} B < 4 B, hex: {raw_hex})."
            )
        (val,) = struct.unpack("<f", raw_bytes[:4])
        dist = _validate_distance_m(val, raw_hex)
        warnings: tuple[str, ...] = (
            ("Ramka dłuższa niż 4 B — zdekodowano pierwsze 4 bajty.",) if len(raw_bytes) > 4 else ()
        )
        return BleRangefinderReading(
            profile=profile,
            distance_m=dist,
            unit_detected="m",
            raw_hex=raw_hex,
            warnings_pl=warnings,
        )

    if profile == "bosch_mt_float32_le":
        if len(raw_bytes) < 4:
            raise BleDecodeError(
                f"Ramka Bosch float32 LE jest za krótka ({len(raw_bytes)} B < 4 B, hex: {raw_hex})."
            )
        if len(raw_bytes) >= 6:
            (val,) = struct.unpack("<f", raw_bytes[2:6])
            warnings = ("Zdekodowano bajty 2..5 (payload pomiarowy Bosch MT).",)
        else:
            (val,) = struct.unpack("<f", raw_bytes[:4])
            warnings = ()
        dist = _validate_distance_m(val, raw_hex)
        return BleRangefinderReading(
            profile=profile,
            distance_m=dist,
            unit_detected="m",
            raw_hex=raw_hex,
            warnings_pl=warnings,
        )

    if profile == "generic_ascii":
        try:
            text = raw_bytes.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise BleDecodeError(
                f"Ramka nie jest poprawnym tekstem ASCII (hex: {raw_hex})."
            ) from exc
        if not text:
            raise BleDecodeError(f"Pusty tekst ASCII po usunięciu białych znaków (hex: {raw_hex}).")
        if "-" in text:
            raise BleDecodeError(f"Wartość ujemna w ramce ASCII '{text}' (hex: {raw_hex}).")
        match = _ASCII_DISTANCE_RE.fullmatch(text)
        if not match:
            raise BleDecodeError(f"Nie rozpoznano liczby pomiarowej w ramce '{text}' (hex: {raw_hex}).")
        num_str = match.group("val").replace(",", ".")
        unit = (match.group("unit") or "m").lower()
        val = float(num_str)
        if unit == "mm":
            dist_m = val / 1000.0
            unit_lit = "mm"
        elif unit == "cm":
            dist_m = val / 100.0
            unit_lit = "cm"
        else:
            dist_m = val
            unit_lit = "m"
        dist_m = _validate_distance_m(dist_m, raw_hex)
        warnings = () if match.group("unit") else ("Brak jednostki w ramce ASCII — przyjęto metry [m].",)
        return BleRangefinderReading(
            profile=profile,
            distance_m=dist_m,
            unit_detected=unit_lit,  # type: ignore[arg-type]
            raw_hex=raw_hex,
            warnings_pl=warnings,
        )

    raise BleDecodeError(f"Nieznany profil dekodera BLE: '{profile}'.")
