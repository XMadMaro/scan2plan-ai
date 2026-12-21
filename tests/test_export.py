"""DXF and PDF export integrity tests covering TEST 08, TEST 11, TEST 12, TEST 13, TEST 16."""

from __future__ import annotations

import copy
import math
from pathlib import Path

import ezdxf
import pytest
from pypdf import PdfReader

from scan2plan.dxf_export import (
    REQUIRED_DXF_LAYERS,
    ExportBlockedError,
    export_dxf,
    verify_dxf,
)
from scan2plan.models import Apartment
from scan2plan.pdf_export import (
    DRAFT_DOCUMENT_NOTICE,
    PREVIEW_SCALE_NOTICE,
    export_pdf,
    verify_pdf,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(filename: str) -> Apartment:
    return Apartment.model_validate_json((EXAMPLES_DIR / filename).read_text(encoding="utf-8"))


def test_11_and_12_dxf_units_layers_segments_and_audit(tmp_path: Path) -> None:
    """TEST 11 & TEST 12 – 4 m -> 4000 jednostek (mm), warstwy, odcinki, brak błędów audytu."""
    apartment = _load_example("apartment_rectangle.json")
    snapshot = copy.deepcopy(apartment.model_dump())
    dxf_path = tmp_path / "inventory.dxf"

    result = export_dxf(apartment, dxf_path)

    assert dxf_path.is_file()
    assert result.is_valid is True
    assert result.units_valid is True
    assert result.units_code == 4  # millimeters
    assert result.required_layers_present is True
    assert result.missing_layers == ()
    assert result.line_count == 4
    assert result.expected_line_count == 4
    assert result.segment_lengths_valid is True
    assert result.max_length_error_mm < 1e-6
    assert result.bounds_valid is True
    assert result.audit_error_count == 0
    assert result.audit_fix_count == 0

    # Independent verification directly via ezdxf
    doc = ezdxf.readfile(str(dxf_path))
    assert doc.header["$INSUNITS"] == 4
    layer_names = {layer.dxf.name for layer in doc.layers}
    for required in REQUIRED_DXF_LAYERS:
        assert required in layer_names

    wall_lines = [e for e in doc.modelspace().query("LINE") if e.dxf.layer == "A-WALL-EXISTING"]
    lengths_mm = sorted(
        math.hypot(e.dxf.end.x - e.dxf.start.x, e.dxf.end.y - e.dxf.start.y) for e in wall_lines
    )
    assert lengths_mm == pytest.approx([3000.0, 3000.0, 4000.0, 4000.0], abs=1e-6)

    # TEST 16 – No mutation
    assert apartment.model_dump() == snapshot


def test_12_dxf_concave_l_shape_places_room_label_inside_polygon(tmp_path: Path) -> None:
    """Dla pomieszczenia wklęsłego L etykieta DXF musi znajdować się wewnątrz wielokąta."""
    apartment = _load_example("apartment_l_shape.json")
    dxf_path = tmp_path / "l_shape.dxf"

    result = export_dxf(apartment, dxf_path)
    assert result.is_valid is True
    assert result.line_count == 6

    doc = ezdxf.readfile(str(dxf_path))
    room_texts = [e for e in doc.modelspace().query("MTEXT") if e.dxf.layer == "A-ROOM"]
    assert len(room_texts) == 1
    ins = room_texts[0].dxf.insert
    # Must be inside [0, 5000] x [0, 4000] and NOT in the cutout x >= 3000 & y >= 2000
    assert 0.0 < ins.x < 5000.0
    assert 0.0 < ins.y < 4000.0
    assert not (ins.x >= 3000.0 and ins.y >= 2000.0)


def test_13_pdf_integrity_and_polish_diacritics(tmp_path: Path) -> None:
    """TEST 13 – PDF otwiera się, ma niepustą stronę, nazwę pokoju z polskimi znakami i statusy."""
    apartment = _load_example("apartment_l_shape.json")
    snapshot = copy.deepcopy(apartment.model_dump())
    pdf_path = tmp_path / "inventory.pdf"

    result = export_pdf(apartment, pdf_path)

    assert pdf_path.is_file()
    assert result.is_valid is True
    assert result.page_count == 1
    assert result.has_non_empty_text is True
    assert result.has_room_name is True
    assert result.has_project_id is True
    assert result.has_draft_notice is True
    assert result.has_preview_scale_notice is True

    # Independent verification directly via pypdf
    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    text = reader.pages[0].extract_text()
    assert "Pokój dzienny z aneksem" in text
    assert "DEMO-L-002" in text
    assert "16,00 m²" in text
    assert DRAFT_DOCUMENT_NOTICE in text
    assert PREVIEW_SCALE_NOTICE in text
    # Must NOT claim guaranteed scale 1:50
    assert "1:50" not in text

    # Re-verify helper
    recheck = verify_pdf(pdf_path, "Pokój dzienny z aneksem", "DEMO-L-002")
    assert recheck.is_valid is True

    # TEST 16 – No mutation
    assert apartment.model_dump() == snapshot


def test_08_invalid_apartment_blocks_dxf_and_pdf_export_without_overwriting(
    tmp_path: Path,
) -> None:
    """TEST 08 – Samoprzecięcie blokuje eksport DXF i PDF i nie nadpisuje poprawnych plików."""
    valid_apt = _load_example("apartment_rectangle.json")
    invalid_apt = _load_example("apartment_invalid.json")

    dxf_path = tmp_path / "inventory.dxf"
    pdf_path = tmp_path / "inventory.pdf"

    export_dxf(valid_apt, dxf_path)
    export_pdf(valid_apt, pdf_path)
    valid_dxf_bytes = dxf_path.read_bytes()
    valid_pdf_bytes = pdf_path.read_bytes()

    with pytest.raises(ExportBlockedError) as dxf_exc:
        export_dxf(invalid_apt, dxf_path)
    assert dxf_exc.value.report.is_valid is False

    with pytest.raises(ExportBlockedError) as pdf_exc:
        export_pdf(invalid_apt, pdf_path)
    assert pdf_exc.value.report.is_valid is False

    # Existing valid artifacts remain byte-for-byte untouched
    assert dxf_path.read_bytes() == valid_dxf_bytes
    assert pdf_path.read_bytes() == valid_pdf_bytes

    # Verify fresh DXF verification helper on intact file
    assert verify_dxf(dxf_path, valid_apt).is_valid is True
