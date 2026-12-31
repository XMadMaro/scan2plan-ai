"""Unit tests for BLE rangefinder frame decoders (v1.2 – TASK 012A)."""

from __future__ import annotations

import struct

import pytest

from scan2plan.ble_rangefinder import BleDecodeError, decode_ble_frame, list_ble_profiles


def test_decode_generic_ascii_units_and_commas() -> None:
    r1 = decode_ble_frame(b"3.452 m", "generic_ascii")
    assert r1.distance_m == pytest.approx(3.452, abs=1e-9)
    assert r1.unit_detected == "m"

    r2 = decode_ble_frame(b"D=3452mm", "generic_ascii")
    assert r2.distance_m == pytest.approx(3.452, abs=1e-9)
    assert r2.unit_detected == "mm"

    r3 = decode_ble_frame(b"245,5 cm", "generic_ascii")
    assert r3.distance_m == pytest.approx(2.455, abs=1e-9)
    assert r3.unit_detected == "cm"

    r4 = decode_ble_frame(b"4,12", "generic_ascii")
    assert r4.distance_m == pytest.approx(4.12, abs=1e-9)
    assert len(r4.warnings_pl) == 1


def test_decode_float32_le_profiles() -> None:
    leica = struct.pack("<f", 5.25)
    rl = decode_ble_frame(leica, "leica_disto_float32_le")
    assert rl.distance_m == pytest.approx(5.25, abs=1e-6)
    assert rl.raw_hex == leica.hex()

    bosch6 = b"\x01\x02" + struct.pack("<f", 2.75)
    rb = decode_ble_frame(bosch6, "bosch_mt_float32_le")
    assert rb.distance_m == pytest.approx(2.75, abs=1e-6)
    assert len(rb.warnings_pl) == 1

    assert any(p["id"] == "generic_ascii" for p in list_ble_profiles())


def test_decode_rejects_invalid_frames() -> None:
    for bad, prof in (
        (b"", "generic_ascii"),
        (b"-3.2 m", "generic_ascii"),
        (b"0.0 m", "generic_ascii"),
        (b"600 m", "generic_ascii"),
        (b"3.45 km", "generic_ascii"),
        (b"3.45 ft", "generic_ascii"),
        (b"1.2.3 m", "generic_ascii"),
        (b"foo 3.45 bar", "generic_ascii"),
        (b"3.45m extra 99m", "generic_ascii"),
        (b"\x01\x02", "leica_disto_float32_le"),
        (struct.pack("<f", float("nan")), "leica_disto_float32_le"),
        (struct.pack("<f", float("inf")), "bosch_mt_float32_le"),
    ):
        with pytest.raises(BleDecodeError):
            decode_ble_frame(bad, prof)  # type: ignore[arg-type]
