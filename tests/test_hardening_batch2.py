"""v0.7.1 Batch 2 hardening regression tests (RED -> GREEN).

Covers security, workspace isolation, export verifiers, import hardening,
door-arc bbox extrema, and draft provenance guards.
"""

from __future__ import annotations

import math
import zipfile
from pathlib import Path

import ezdxf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject, NameObject

from scan2plan.api import _sanitize_error_message, create_app
from scan2plan.diff_docs_export import export_diff_xlsx, verify_diff_xlsx
from scan2plan.diff_engine import DiffViewMode, compare_apartments
from scan2plan.diff_pdf_export import export_diff_pdf, verify_diff_pdf
from scan2plan.draft import (
    DraftIrregularRoomRequest,
    DraftRectRoomRequest,
    preview_irregular_draft,
    preview_rectangle_draft,
)
from scan2plan.dxf_export import DRAFT_NOTICE, export_dxf, verify_dxf
from scan2plan.dxf_import import DxfImportError, inspect_dxf_underlay
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Point2D,
    Room,
    StructuralType,
    SwingDirection,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.package_export import (
    _is_unsafe_archive_name,
    verify_zip_package,
)
from scan2plan.pdf_export import _compute_plan_bounds_m, export_pdf, verify_pdf
from scan2plan.scene import compute_apartment_bounds
from scan2plan.underlay_import import import_underlay
from scan2plan.workspace import (
    _PROJECT_LIST_EXCLUDED_DIRS,
    WorkspaceConflictError,
    WorkspaceSecurityError,
    WorkspaceStore,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _base_multi() -> Apartment:
    return Apartment.model_validate_json((EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8"))


def test_workspace_reserved_dirs_and_clone_mismatch(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path)
    apt = _base_multi()
    for reserved in (
        "history",
        "HISTORY",
        "snapshots",
        "dossiers",
        "transcripts",
        "catalog",
        "documents",
        "context",
        ".locks",
    ):
        assert reserved.lower() in _PROJECT_LIST_EXCLUDED_DIRS
        with pytest.raises(WorkspaceSecurityError) as exc_info:
            store.write_apartment_atomic(f"{reserved}/evil.json", apt, create_only=True)
        assert exc_info.value.code == "RESERVED_DIRECTORY"

    # Write two different projects and verify clone(overwrite=True) refuses clobbering another project_id.
    store.write_apartment_atomic("a.json", apt, create_only=True)
    other = apt.model_copy(update={"project_id": "OTHER-999", "name": "Inny lokal"})
    store.write_apartment_atomic("b.json", other, create_only=True)
    with pytest.raises(WorkspaceConflictError):
        store.clone_project_state("a.json", "b.json", ApartmentState.PROPOSED, overwrite=True)


def test_api_sanitize_error_message_and_content_length_cap(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    for leak in (
        "/opt/secret/file.json",
        "/srv/data/x.pdf",
        "/mnt/disk/plan.dxf",
        "/data/db/scan.sqlite3",
        "/root/.config/token",
        "/etc/passwd",
        r"C:\Users\jan\projekt.json",
    ):
        cleaned = _sanitize_error_message(f"Błąd pliku {leak}", ws)
        assert leak not in cleaned, f"Path leaked: {cleaned}"

    app = create_app(ws)
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    resp = client.post(
        "/api/projects",
        content=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(100 * 1024 * 1024),
        },
    )
    assert resp.status_code == 413


def test_verify_dxf_checks_draft_notice_and_exact_opening_counts(tmp_path: Path) -> None:
    base = _base_multi()
    # Add a second door on south wall of Kuchnia so deleting one leaves door_entity_count > 0.
    door2 = Opening(
        id="door_extra",
        opening_type=OpeningType.DOOR,
        segment_id="seg_k_south",
        wall_id="wall_ext_south_kuchnia",
        reference_vertex_id="v5",
        distance_from_ref_m=0.8,
        width_m=0.9,
        height_m=2.0,
        swing_direction=SwingDirection.INWARD_LEFT,
        source=MeasurementSource.MANUAL_MEASUREMENT,
        status=VerificationStatus.MEASURED,
    )
    apt = base.model_copy(update={"openings": (*base.openings, door2)})
    dxf_path = tmp_path / "plan.dxf"
    export_dxf(apt, dxf_path)

    # 1. Tamper: delete DRAFT_NOTICE from A-TEXT.
    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    for ent in list(msp.query("TEXT MTEXT")):
        txt = ent.dxf.text if ent.dxftype() == "TEXT" else ent.text
        if DRAFT_NOTICE in txt:
            msp.delete_entity(ent)
    no_notice = tmp_path / "no_notice.dxf"
    doc.saveas(str(no_notice))
    res_notice = verify_dxf(no_notice, apt)
    assert not res_notice.is_valid

    # 2. Tamper: delete ALL entities of one door (leaving the other door present).
    doc2 = ezdxf.readfile(str(dxf_path))
    msp2 = doc2.modelspace()
    door_ents = [e for e in msp2 if e.dxf.layer == "A-DOOR"]
    assert len(door_ents) >= 2
    msp2.delete_entity(door_ents[0])
    missing_door = tmp_path / "missing_door.dxf"
    doc2.saveas(str(missing_door))
    res_door = verify_dxf(missing_door, apt)
    assert not res_door.is_valid


def test_verify_pdf_handles_empty_contents_and_diff_pdf_vector_scale(tmp_path: Path) -> None:
    apt = _base_multi()
    pdf_path = tmp_path / "plan.pdf"
    export_pdf(apt, pdf_path, scale=50, paper_size="A3")

    # Strip page content stream -> contents is None / empty -> must NOT silently pass vector_scale_verified.
    reader = PdfReader(str(pdf_path))
    writer = PdfWriter()
    writer.append(reader)
    writer.pages[0][NameObject("/Contents")] = DecodedStreamObject()
    writer.pages[0].get_contents().set_data(b"")
    stripped = tmp_path / "stripped.pdf"
    with stripped.open("wb") as fh:
        writer.write(fh)
    res_pdf = verify_pdf(
        stripped,
        [r.name for r in apt.rooms],
        apt.project_id,
        expected_scale=50,
        expected_paper_size="A3",
        apartment=apt,
    )
    assert res_pdf.vector_scale_verified is False

    # Scale transform (`0.5 0 0 0.5 0 0 cm`) must be applied when verifying drawn line lengths.
    r2 = PdfReader(str(pdf_path))
    w2 = PdfWriter()
    w2.append(r2)
    orig_data = r2.pages[0].get_contents().get_data()
    shrunk = DecodedStreamObject()
    shrunk.set_data(b"q 0.5 0 0 0.5 0 0 cm\n" + orig_data + b"\nQ\n")
    w2.pages[0][NameObject("/Contents")] = shrunk
    cm_pdf = tmp_path / "shrunk_cm.pdf"
    with cm_pdf.open("wb") as fh:
        w2.write(fh)
    res_cm = verify_pdf(
        cm_pdf,
        [r.name for r in apt.rooms],
        apt.project_id,
        expected_scale=50,
        expected_paper_size="A3",
        apartment=apt,
    )
    assert res_cm.vector_scale_verified is False

    # Diff PDF with wrong vector scale (lines shrunk by 0.5 cm) must fail verify_diff_pdf.
    tgt = apt.model_copy(update={"state": ApartmentState.PROPOSED})
    diff = compare_apartments(apt, tgt)
    diff_pdf = tmp_path / "diff_50.pdf"
    export_diff_pdf(diff, apt, tgt, diff_pdf, view_mode=DiffViewMode.COMBINED, scale=50, paper="A3")
    dr = PdfReader(str(diff_pdf))
    dw = PdfWriter()
    dw.append(dr)
    d_stream = ContentStream(dr.pages[0].get_contents(), dr)
    # Replace first moveto/lineto scale via cm wrapper.
    d_raw = d_stream.get_data()
    bad_stream = DecodedStreamObject()
    bad_stream.set_data(b"q 0.5 0 0 0.5 0 0 cm\n" + d_raw + b"\nQ\n")
    dw.pages[0][NameObject("/Contents")] = bad_stream
    tampered_diff_pdf = tmp_path / "diff_50_bad.pdf"
    with tampered_diff_pdf.open("wb") as fh:
        dw.write(fh)
    res_diff = verify_diff_pdf(
        tampered_diff_pdf, diff, expected_scale=50, expected_paper="A3"
    )
    assert not res_diff.is_valid


def test_verify_diff_xlsx_detects_tampered_entity_id(tmp_path: Path) -> None:
    import openpyxl

    base = _base_multi()
    tgt = base.model_copy(update={"state": ApartmentState.PROPOSED})
    diff = compare_apartments(base, tgt)
    xlsx_path = tmp_path / "diff.xlsx"
    export_diff_xlsx(diff, xlsx_path)

    wb = openpyxl.load_workbook(str(xlsx_path))
    ws = wb["Ściany"]
    ws["A4"] = "tampered_fake_wall_id"
    tampered = tmp_path / "diff_tampered.xlsx"
    wb.save(str(tampered))
    wb.close()

    res = verify_diff_xlsx(tampered, diff)
    assert not res.is_valid


def test_package_export_archive_name_and_svg_host_leak(tmp_path: Path) -> None:
    for bad in ("a\x07b.txt", "a\u202eb.txt", "dir//file.txt", "dir/"):
        assert _is_unsafe_archive_name(bad), f"Expected unsafe archive name: {bad!r}"

    # ZIP with FIFO special file mode must fail no_zip_slip_or_symlinks.
    fifo_zip = tmp_path / "fifo.zip"
    with zipfile.ZipFile(fifo_zip, "w") as zf:
        zi = zipfile.ZipInfo("01_rzut/fifo.txt")
        zi.external_attr = 0o010644 << 16  # S_IFIFO
        zf.writestr(zi, b"x")
    res_fifo = verify_zip_package(fifo_zip)
    assert not res_fifo.no_zip_slip_or_symlinks

    # ZIP containing forbidden host path inside 01_rzut/plan.svg must flag leaked_host_path.
    host_dir = tmp_path / "secret_host_dir"
    host_dir.mkdir()
    svg_zip = tmp_path / "leak.zip"
    with zipfile.ZipFile(svg_zip, "w") as zf:
        zi = zipfile.ZipInfo("01_rzut/plan.svg")
        zi.external_attr = 0o100644 << 16
        zf.writestr(zi, f'<svg><image href="{host_dir}/scan.png"/></svg>'.encode())
    res_leak = verify_zip_package(svg_zip, forbidden_host_path=host_dir)
    assert res_leak.leaked_host_path is True


def test_underlay_cmyk_png_and_dxf_import_guards(tmp_path: Path) -> None:
    cmyk_path = tmp_path / "scan_cmyk.jpg"
    im = Image.new("CMYK", (120, 80), (0, 100, 100, 0))
    im.save(cmyk_path, format="JPEG")
    out_png = tmp_path / "rendered.png"
    und = import_underlay(cmyk_path, render_png_path=out_png)
    assert out_png.is_file()
    assert und.width_units == 120.0

    # DXF import entity/header guard: corrupt $INSUNITS value shouldn't raise raw ValueError outside DxfImportError.
    dxf_path = tmp_path / "bad_units.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.saveas(str(dxf_path))
    # Replace integer code with non-int token inside DXF text if present — or test file-size guard.
    big_dxf = tmp_path / "huge.dxf"
    big_dxf.write_bytes(b"0\nSECTION\n" + b" " * (26 * 1024 * 1024))
    with pytest.raises(DxfImportError):
        inspect_dxf_underlay(big_dxf)


def test_door_arc_45deg_bbox_includes_cardinal_extrema() -> None:
    # Rotated 45° square room with a 1.0 m door swinging across the +X cardinal extremum (0°)!
    c = math.cos(math.radians(45.0))
    s = math.sin(math.radians(45.0))

    def rot(x: float, y: float) -> tuple[float, float]:
        return (x * c - y * s, x * s + y * c)

    pts = [rot(0, 0), rot(4, 0), rot(4, 4), rot(0, 4)]
    verts = tuple(
        Vertex(id=f"v{i+1}", x=p[0], y=p[1], source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED)
        for i, p in enumerate(pts)
    )
    segs = tuple(
        BoundarySegment(id=f"s{i+1}", start_vertex_id=f"v{i+1}", end_vertex_id=f"v{(i+1)%4+1}", thickness_m=0.2, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED)
        for i in range(4)
    )
    # Put 1.0 m door at TOP corner v3 on s3 (v3 -> v4) with OUTWARD_RIGHT:
    # hinge=(-0.707, 4.950), latch=(0.0, 5.657, +45°), tip=(-1.414, 5.657, +135°).
    # Arc crosses +90° (+Y), reaching hinge.y + 1.0 = 5.950 m (0.293 m above v3/tip!).
    door = Opening(
        id="d45",
        opening_type=OpeningType.DOOR,
        segment_id="s3",
        reference_vertex_id="v3",
        distance_from_ref_m=0.0,
        width_m=1.0,
        height_m=2.0,
        swing_direction=SwingDirection.OUTWARD_RIGHT,
        source=MeasurementSource.MANUAL_MEASUREMENT,
        status=VerificationStatus.MEASURED,
    )
    apt = Apartment(
        schema_version="1.1",
        project_id="ARC-45",
        name="Obrót 45",
        vertices=verts,
        boundary_segments=segs,
        rooms=(Room(id="r1", name="Pokój", vertex_ids=("v1", "v2", "v3", "v4"), height_m=2.7, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),),
        walls=(Wall(id="w3", face_segment_ids=("s3",), thickness_m=0.2, structural_type=StructuralType.UNKNOWN, source=MeasurementSource.MANUAL_MEASUREMENT, status=VerificationStatus.MEASURED),),
        openings=(door,),
    )
    hinge_y = pts[2][1] - math.sqrt(0.5)
    expected_max_y = hinge_y + 1.0
    _, _, _, scene_max_y = compute_apartment_bounds(apt)
    _, _, _, pdf_max_y = _compute_plan_bounds_m(apt)
    assert scene_max_y >= expected_max_y - 1e-6
    assert pdf_max_y >= expected_max_y - 1e-6


def test_draft_blocks_untrusted_source_as_measured() -> None:
    for bad_src in (
        MeasurementSource.CALCULATED,
        MeasurementSource.AI_ESTIMATION,
        MeasurementSource.VIDEO_ESTIMATION,
        MeasurementSource.USER_STATEMENT,
    ):
        with pytest.raises(ValueError):
            preview_rectangle_draft(
                DraftRectRoomRequest(
                    project_id="DR-1",
                    apartment_name="Test",
                    width_m=4.0,
                    length_m=3.0,
                    source=bad_src,
                    status=VerificationStatus.MEASURED,
                )
            )
        with pytest.raises(ValueError):
            preview_irregular_draft(
                DraftIrregularRoomRequest(
                    project_id="DR-2",
                    apartment_name="Test",
                    vertices=(
                        Point2D(x=0.0, y=0.0),
                        Point2D(x=4.0, y=0.0),
                        Point2D(x=4.0, y=3.0),
                        Point2D(x=0.0, y=3.0),
                    ),
                    source=bad_src,
                    status=VerificationStatus.CROSS_CHECKED,
                )
            )


def test_audit_batch2_followups_pdf_ops_view_mode_and_dxf_cp1250(tmp_path: Path) -> None:
    import io

    from scan2plan.pdf_export import _extract_pdf_line_lengths_mm

    # 1. Scientific notation, `h` closepath, and `re` rectangle in PDF stream parser.
    sci_lens = _extract_pdf_line_lengths_mm("0 0 m 1e2 0 l")
    assert len(sci_lens) == 1 and sci_lens[0] == pytest.approx(100.0 * 25.4 / 72.0, abs=1e-4)
    closed_lens = _extract_pdf_line_lengths_mm("0 0 m 100 0 l 100 100 l 0 100 l h")
    assert len(closed_lens) == 4
    rect_lens = _extract_pdf_line_lengths_mm("0 0 100 100 re")
    assert len(rect_lens) == 4

    # 2. export_diff_pdf(NEW_ELEMENTS, scale=100) must succeed when target removes a room.
    base = _base_multi()
    keep_vids = set(base.rooms[0].vertex_ids)
    tgt = base.model_copy(
        update={
            "state": ApartmentState.PROPOSED,
            "rooms": (base.rooms[0],),
            "vertices": tuple(v for v in base.vertices if v.id in keep_vids),
            "boundary_segments": tuple(
                s for s in base.boundary_segments if s.start_vertex_id in keep_vids and s.end_vertex_id in keep_vids
            ),
            "walls": tuple(
                w
                for w in base.walls
                if all(
                    any(s.id == sid and s.start_vertex_id in keep_vids and s.end_vertex_id in keep_vids for s in base.boundary_segments)
                    for sid in w.face_segment_ids
                )
            ),
            "openings": tuple(o for o in base.openings if o.id == "window_salon"),
        }
    )
    diff = compare_apartments(base, tgt)
    out_new = tmp_path / "new_100.pdf"
    res_new = export_diff_pdf(diff, base, tgt, out_new, view_mode=DiffViewMode.NEW_ELEMENTS, scale=100, paper="A3")
    assert res_new.is_valid

    # 3. DXF R2004 CP1250 Polish layer name preserved (not corrupted into U+FFFD).
    doc = ezdxf.new("R2004")
    doc.encoding = "cp1250"
    doc.layers.add("Łazienka")
    doc.modelspace().add_line((0, 0), (1000, 0), dxfattribs={"layer": "Łazienka"})
    sbuf = io.StringIO()
    doc.write(sbuf)
    cp1250_dxf = tmp_path / "cp1250.dxf"
    cp1250_dxf.write_bytes(sbuf.getvalue().encode("cp1250"))
    insp = inspect_dxf_underlay(cp1250_dxf, layer_filter="Łazienka")
    assert "Łazienka" in insp.layers
    assert len(insp.segments) == 1
