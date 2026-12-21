"""SVG export, multi-room DXF, and true-scale PDF verification tests (v0.2)."""

from __future__ import annotations

import math
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import ezdxf
import pytest
from pypdf import PdfReader
from reportlab.lib.units import mm

from scan2plan.dxf_export import ExportBlockedError, export_dxf
from scan2plan.models import Apartment, SwingDirection
from scan2plan.pdf_export import (
    DRAFT_DOCUMENT_NOTICE,
    PREVIEW_SCALE_NOTICE,
    PdfScaleOverflowError,
    export_pdf,
)
from scan2plan.svg_export import export_svg, verify_svg

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(filename: str) -> Apartment:
    return Apartment.model_validate_json((EXAMPLES_DIR / filename).read_text(encoding="utf-8"))


def test_svg_export_data_ids_y_inversion_and_unknown_door_swing(tmp_path: Path) -> None:
    """SVG zawiera stabilne data-*-id, odwraca oś Y i nie wymyśla kierunku drzwi UNKNOWN."""
    apt = _load_multi_room = _load_example("apartment_multi_room.json")
    svg_path = tmp_path / "inventory.svg"

    res = export_svg(apt, svg_path)
    assert svg_path.is_file()
    assert res.is_valid is True
    assert res.xml_valid is True
    assert res.y_axis_inverted_ok is True
    assert res.has_draft_notice is True
    assert set(res.room_ids_found) == {"room_salon", "room_kuchnia"}
    assert "wall_shared_001" in res.wall_ids_found
    assert set(res.door_ids_found) == {"door_entry", "door_salon_kuchnia"}
    assert set(res.window_ids_found) == {"window_salon", "window_kuchnia"}
    assert len(res.vertex_ids_found) == 8

    # Verify unknown swing direction emits NO invented swing arc <path>
    door_unknown = apt.openings[0].model_copy(update={"swing_direction": SwingDirection.UNKNOWN})
    apt_unk = apt.model_copy(update={"openings": (door_unknown,)})
    svg_unk = tmp_path / "unknown_swing.svg"
    assert export_svg(apt_unk, svg_unk).is_valid is True

    root = ET.fromstring(svg_unk.read_text(encoding="utf-8"))
    door_groups = [e for e in root.iter() if e.attrib.get("data-door-id") == door_unknown.id]
    assert len(door_groups) == 1
    assert not any(child.tag.endswith("path") for child in door_groups[0].iter())

    # Invalid apartment blocks SVG export without overwriting existing valid SVG
    invalid_apt = _load_example("apartment_invalid.json")
    valid_bytes = svg_path.read_bytes()
    with pytest.raises(ExportBlockedError):
        export_svg(invalid_apt, svg_path)
    assert svg_path.read_bytes() == valid_bytes
    assert verify_svg(svg_path, apt).is_valid is True


def test_multi_room_dxf_layers_openings_dimensions_and_clean_audit(tmp_path: Path) -> None:
    """Wielopomieszczeniowy DXF posiada warstwy A-DOOR, A-WINDOW, A-DIMENSIONS i 0 błędów audytu."""
    apt = _load_example("apartment_multi_room.json")
    dxf_path = tmp_path / "multi_room.dxf"

    res = export_dxf(apt, dxf_path)
    assert res.is_valid is True
    assert res.units_code == 4
    assert res.required_layers_present is True
    assert res.door_entity_count > 0
    assert res.window_entity_count > 0
    assert res.dimension_entity_count > 0
    assert res.audit_error_count == 0
    assert res.audit_fix_count == 0

    doc = ezdxf.readfile(str(dxf_path))
    room_labels = [e for e in doc.modelspace().query("MTEXT") if e.dxf.layer == "A-ROOM"]
    assert len(room_labels) == 2


def test_scaled_pdf_1_to_50_exact_vector_dimensions_and_overflow_protection(
    tmp_path: Path,
) -> None:
    """PDF w skali 1:50 rysuje ścianę 4,0 m jako dokładnie 80,0 mm i odrzuca przepełnienie arkusza."""
    rect_apt = _load_example("apartment_rectangle.json")  # 4.0 x 3.0 m
    scaled_pdf_path = tmp_path / "rect_1_50.pdf"

    res = export_pdf(rect_apt, scaled_pdf_path, scale=50, paper_size="A4")
    assert res.is_valid is True
    assert res.has_draft_notice is True
    assert res.has_true_scale_notice is True
    assert res.has_preview_scale_notice is False
    assert "SKALA 1:50" in res.extracted_text
    assert PREVIEW_SCALE_NOTICE not in res.extracted_text
    assert DRAFT_DOCUMENT_NOTICE in res.extracted_text

    # Mathematically inspect raw PDF vector drawing operators (`x1 y1 m x2 y2 l`)
    reader = PdfReader(str(scaled_pdf_path))
    stream = reader.pages[0].get_contents().get_data().decode("latin-1")
    line_pattern = re.compile(
        r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+m\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+l"
    )
    drawn_lengths_mm = [
        math.hypot(float(x2) - float(x1), float(y2) - float(y1)) / mm
        for x1, y1, x2, y2 in line_pattern.findall(stream)
    ]

    # At 1:50 scale: 4.0 m -> 80.00 mm, 3.0 m -> 60.00 mm (verify exact vector lengths!)
    assert any(abs(length - 80.0) < 0.05 for length in drawn_lengths_mm), drawn_lengths_mm
    assert any(abs(length - 60.0) < 0.05 for length in drawn_lengths_mm), drawn_lengths_mm

    # Multi-room apartment fits 1:50 on A4 (landscape) and 1:100 on A4
    multi_apt = _load_example("apartment_multi_room.json")
    multi_pdf_50 = tmp_path / "multi_1_50.pdf"
    res_m50 = export_pdf(multi_apt, multi_pdf_50, scale=50, paper_size="A4")
    assert res_m50.is_valid is True
    assert "Salon" in res_m50.extracted_text
    assert "Kuchnia" in res_m50.extracted_text

    multi_pdf_100 = tmp_path / "multi_1_100.pdf"
    res_m100 = export_pdf(multi_apt, multi_pdf_100, scale=100, paper_size="A4")
    assert res_m100.is_valid is True
    assert "SKALA 1:100" in res_m100.extracted_text

    # 7.91 m apartment at 1:20 = 395.5 mm > A4 297 mm -> MUST raise controlled PdfScaleOverflowError
    with pytest.raises(PdfScaleOverflowError, match="nie mieści się"):
        export_pdf(multi_apt, tmp_path / "overflow_1_20.pdf", scale=20, paper_size="A4")
    assert not (tmp_path / "overflow_1_20.pdf").exists()


def test_cli_multi_room_inspect_and_scaled_export(tmp_path: Path) -> None:
    """CLI obsługuje inspect i export (DXF+PDF+SVG+JSON) w skali 1:50 dla wielu pomieszczeń."""
    inspect_res = subprocess.run(
        [sys.executable, "-m", "scan2plan", "inspect", str(EXAMPLES_DIR / "apartment_multi_room.json")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert inspect_res.returncode == 0
    assert "Salon" in inspect_res.stdout
    assert "Kuchnia" in inspect_res.stdout
    assert "Łączna powierzchnia geometryczna: 22,40 m²" in inspect_res.stdout
    assert "Łączna powierzchnia ścian brutto: 77,72 m²" in inspect_res.stdout

    out_dir = tmp_path / "multi_out"
    export_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "scan2plan",
            "export",
            str(EXAMPLES_DIR / "apartment_multi_room.json"),
            "--output",
            str(out_dir),
            "--scale",
            "1:50",
            "--paper",
            "A4",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert export_res.returncode == 0, export_res.stderr
    assert (out_dir / "inventory.dxf").is_file()
    assert (out_dir / "inventory.pdf").is_file()
    assert (out_dir / "inventory.svg").is_file()
    assert (out_dir / "validation.json").is_file()
