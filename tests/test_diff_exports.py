"""Tests for differential SVG, DXF, PDF, and core-only ZIP exports (TASK 007B)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import ezdxf
import pytest
from pypdf import PdfReader

from scan2plan.diff_dxf_export import REQUIRED_DIFF_DXF_LAYERS, export_diff_dxf
from scan2plan.diff_engine import DiffViewMode, compare_apartments
from scan2plan.diff_pdf_export import export_diff_pdf, export_diff_report_pdf
from scan2plan.diff_svg_export import export_diff_svg
from scan2plan.models import Apartment
from scan2plan.package_export import export_diff_package, verify_diff_zip_package
from scan2plan.pdf_export import PREVIEW_SCALE_NOTICE, PdfScaleOverflowError

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "diff"


def _load(name: str) -> Apartment:
    return Apartment.model_validate_json((FIXTURES_DIR / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("mode", [DiffViewMode.DEMOLITION, DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED])
def test_export_diff_svg_all_modes(tmp_path: Path, mode: DiffViewMode) -> None:
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)

    out = tmp_path / f"diff_{mode.value}.svg"
    res = export_diff_svg(diff, base, tgt, out, view_mode=mode)
    assert res.is_valid
    assert res.xml_valid
    assert res.has_draft_notice
    assert res.has_legend
    assert res.has_patterns
    assert res.room_count >= 2
    assert res.wall_count >= 6
    assert res.opening_count >= 2

    root = ET.fromstring(out.read_text(encoding="utf-8"))
    assert root.attrib["data-diff-view-mode"] == mode.value
    assert root.attrib["data-coordinate-system"] == "svg_y_down"


def test_export_diff_svg_escapes_room_name_xml_safely(tmp_path: Path) -> None:
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    tgt = tgt.model_copy(
        update={
            "rooms": tuple(
                r.model_copy(update={"name": "Pokój <A> & \"B\""}) if r.id == "room_salon" else r
                for r in tgt.rooms
            )
        }
    )
    diff = compare_apartments(base, tgt)
    out = tmp_path / "escaped.svg"
    res = export_diff_svg(diff, base, tgt, out)
    assert res.is_valid
    assert "Pokój &lt;A&gt; &amp;" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", [DiffViewMode.DEMOLITION, DiffViewMode.NEW_ELEMENTS, DiffViewMode.COMBINED])
def test_export_diff_dxf_all_modes_layers_units_and_audit(tmp_path: Path, mode: DiffViewMode) -> None:
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)

    out = tmp_path / f"diff_{mode.value}.dxf"
    res = export_diff_dxf(diff, base, tgt, out, view_mode=mode)
    assert res.is_valid
    assert res.units_valid
    assert res.units_code == 4
    assert res.missing_layers == ()
    assert res.has_draft_notice
    assert res.audit_error_count == 0
    assert res.wall_entity_count > 0
    assert res.opening_entity_count > 0
    if mode in (DiffViewMode.DEMOLITION, DiffViewMode.COMBINED):
        assert res.hatch_count >= 1
    if mode == DiffViewMode.NEW_ELEMENTS:
        assert res.hatch_count >= 1

    doc = ezdxf.readfile(str(out))
    layer_names = {lyr.dxf.name for lyr in doc.layers}
    assert set(REQUIRED_DIFF_DXF_LAYERS).issubset(layer_names)


def test_export_diff_pdf_preview_true_scale_overflow_and_report(tmp_path: Path) -> None:
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(base, tgt)

    # Preview PDF carries BOTH notices.
    prev_out = tmp_path / "preview.pdf"
    prev_res = export_diff_pdf(diff, base, tgt, prev_out, view_mode=DiffViewMode.COMBINED, scale=None)
    assert prev_res.is_valid
    assert prev_res.has_draft_notice
    assert prev_res.has_preview_scale_notice
    assert PREVIEW_SCALE_NOTICE in (PdfReader(str(prev_out)).pages[0].extract_text() or "")

    # True-scale 1:50 fits A4 landscape cleanly.
    sc_out = tmp_path / "scale_1_50.pdf"
    sc_res = export_diff_pdf(diff, base, tgt, sc_out, view_mode=DiffViewMode.DEMOLITION, scale=50, paper="A4")
    assert sc_res.is_valid
    assert sc_res.has_true_scale_notice
    assert sc_res.scale == 50

    # 1:20 overflows A4 and raises without leaving output file.
    ov_out = tmp_path / "overflow_1_20.pdf"
    with pytest.raises(PdfScaleOverflowError):
        export_diff_pdf(diff, base, tgt, ov_out, view_mode=DiffViewMode.COMBINED, scale=20, paper="A4")
    assert not ov_out.exists()

    # Multi-page report PDF with missing height shown as 'brak danych'.
    base_no_h = base.model_copy(
        update={"rooms": tuple(r.model_copy(update={"height_m": None, "height_source": None}) for r in base.rooms)}
    )
    diff_no_h = compare_apartments(base_no_h, tgt)
    rep_out = tmp_path / "report.pdf"
    rep_res = export_diff_report_pdf(diff_no_h, base_no_h, tgt, rep_out)
    assert rep_res.is_valid
    assert rep_res.is_report
    rep_text = "\n".join(p.extract_text() or "" for p in PdfReader(str(rep_out)).pages)
    assert "brak danych" in rep_text
    assert "LOAD_BEARING_WALL_PIERCED" in rep_text or "Wykuto nowy otwór" in rep_text


def test_export_diff_package_core_only_and_tamper_detection(tmp_path: Path) -> None:
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(
        base, tgt, baseline_path=str(tmp_path / "secret_host_base.json"), target_path=str(tmp_path / "secret_host_tgt.json")
    )

    out_zip = tmp_path / "diff_core.zip"
    res = export_diff_package(diff, base, tgt, out_zip, include_docs=False, scale=50, paper="A4")
    assert res.is_valid
    assert res.crc_ok
    assert res.manifest_verified
    assert res.draft_notice_verified
    assert res.no_zip_slip_or_symlinks
    assert not res.leaked_host_path

    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "README_PACZKI.txt" in names
        assert "00_raport/diff.json" in names
        assert "00_raport/raport_roznic.pdf" in names
        assert "01_rzuty/rzut_wyburzen.svg" in names
        assert "01_rzuty/rzut_nowych_elementow.dxf" in names
        assert "01_rzuty/porownanie_laczne.pdf" in names
        assert not any(n.endswith((".xlsx", ".docx")) for n in names)
        diff_json = zf.read("00_raport/diff.json").decode("utf-8")
        assert "secret_host_base.json" not in diff_json

    # Tampered ZIP must fail SHA-256 manifest verification.
    bad_zip = tmp_path / "tampered.zip"
    with zipfile.ZipFile(out_zip, "r") as zin, zipfile.ZipFile(bad_zip, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "README_PACZKI.txt":
                data = data + b"\ntampered"
            zout.writestr(info, data)
    bad_res = verify_diff_zip_package(bad_zip)
    assert not bad_res.is_valid
    assert not bad_res.manifest_verified

    # Verify all 9 drawing files are included in ZIP.
    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        for stem in ("rzut_wyburzen", "rzut_nowych_elementow", "porownanie_laczne"):
            for ext in (".svg", ".dxf", ".pdf"):
                assert f"01_rzuty/{stem}{ext}" in names


def test_svg_xml_control_chars_narrow_viewbox_and_canonical_notice(tmp_path: Path) -> None:
    from scan2plan.models import BoundarySegment, Room, Vertex

    tiny = Apartment(
        schema_version="1.1",
        project_id="TINY-A",
        name="Mała\x0bŁazienka",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=2.0, y=0.0),
            Vertex(id="v3", x=2.0, y=2.0),
            Vertex(id="v4", x=0.0, y=2.0),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4"),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1"),
        ),
        rooms=(Room(id="r1", name="Łazienka\x0b1", vertex_ids=("v1", "v2", "v3", "v4")),),
    )
    diff = compare_apartments(tiny, tiny).model_copy(update={"draft_notice": ""})
    out = tmp_path / "tiny_ctrl.svg"
    res = export_diff_svg(diff, tiny, tiny, out)
    assert res.is_valid
    assert res.has_draft_notice
    assert res.viewbox is not None
    assert res.viewbox[2] >= 860.0

    # DXF also strips control chars/newlines cleanly and verifies AC1024 / canonical notice.
    dxf_out = tmp_path / "tiny_ctrl.dxf"
    d_res = export_diff_dxf(diff, tiny, tiny, dxf_out)
    assert d_res.is_valid
    assert d_res.has_draft_notice

    # PDF verifies canonical notice and mediabox; existing file is not clobbered on overflow.
    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    d_ren = compare_apartments(base, tgt)
    keep_out = tmp_path / "keep.pdf"
    keep_out.write_bytes(b"ORIGINAL")
    with pytest.raises(PdfScaleOverflowError):
        export_diff_pdf(d_ren, base, tgt, keep_out, scale=20, paper="A4")
    assert keep_out.read_bytes() == b"ORIGINAL"


def test_mismatched_diff_and_zip_security_guards(tmp_path: Path) -> None:
    import stat

    base = _load("renovation_baseline.json")
    tgt = _load("renovation_target.json")
    diff = compare_apartments(
        base,
        tgt,
        baseline_label=f"Plik w {tmp_path}/tajny",
        baseline_path=str(tmp_path / "tajny" / "base.json"),
    )

    with pytest.raises(ValueError):
        export_diff_svg(diff, tgt, base, tmp_path / "wrong.svg")

    out_zip = tmp_path / "pkg_redacted.zip"
    z_res = export_diff_package(diff, base, tgt, out_zip, include_docs=False)
    assert z_res.is_valid
    assert not z_res.leaked_host_path
    with zipfile.ZipFile(out_zip) as zf:
        assert str(tmp_path) not in zf.read("00_raport/diff.json").decode("utf-8")

    # Crafted ZIP with Zip Slip + POSIX symlink + missing manifest/README fails verification.
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../evil.txt", b"x")
        s_info = zipfile.ZipInfo("link.txt")
        s_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(s_info, b"/etc/passwd")
    sr = verify_diff_zip_package(slip_zip)
    assert not sr.is_valid
    assert not sr.no_zip_slip_or_symlinks
    assert not sr.draft_notice_verified
    assert not sr.manifest_verified

    # Host-path leak inside 00_raport/diff.json is caught by verifier.
    leak_zip = tmp_path / "leak.zip"
    with zipfile.ZipFile(leak_zip, "w") as zf:
        zf.writestr("00_raport/diff.json", f'{{"p":"{tmp_path}/x"}}'.encode())
        zf.writestr("README_PACZKI.txt", b"DOKUMENTACJA ROBOCZA")
    lr = verify_diff_zip_package(leak_zip, forbidden_host_paths=(tmp_path,))
    assert not lr.is_valid
    assert lr.leaked_host_path
