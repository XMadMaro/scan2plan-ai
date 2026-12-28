"""Regression tests reproducing all CRITICAL, HIGH, MEDIUM, and LOW audit findings (RED -> GREEN)."""

from __future__ import annotations

import math
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.dxf_export import export_dxf, verify_dxf
from scan2plan.geometry import (
    build_room_polygon,
    build_wall_geometry,
    calculate_apartment_metrics,
    calculate_opening_geometry,
    calculate_room_metrics,
    compute_segment_outward_normal,
    rotate_apartment,
)
from scan2plan.models import (
    Apartment,
    BoundarySegment,
    MeasurementSource,
    Opening,
    OpeningType,
    Point2D,
    Room,
    StructuralType,
    SwingDirection,
    ValidationSeverity,
    VerificationStatus,
    Vertex,
    Wall,
)
from scan2plan.pdf_export import export_pdf, verify_pdf
from scan2plan.svg_export import export_svg, verify_svg
from scan2plan.triangulation import (
    DiagonalMeasurement,
    RoomMeasurementInput,
    TriangulationError,
    build_apartment_from_measurements,
    reconstruct_polygon_from_measurements,
)
from scan2plan.validation import validate_apartment

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _load_example(filename: str) -> Apartment:
    return Apartment.model_validate_json((EXAMPLES_DIR / filename).read_text(encoding="utf-8"))


# --- CRITICAL-1: Concave triangulation must never silently inflate room area ---


def test_critical_1_concave_dart_and_l_shape_triangulation_with_check_diagonal() -> None:
    """CRITICAL-1: Triangulacja wklęsłego czworokąta i pokoju L odtwarza dokładne pole (nie +25%/+67%)."""
    # Concave dart: (0,0), (4,0), (2,1), (0,4) -> exact area = 6.0 m²
    dart_pts = [(0.0, 0.0), (4.0, 0.0), (2.0, 1.0), (0.0, 4.0)]
    dart_sides = [
        math.hypot(dart_pts[(i + 1) % 4][0] - dart_pts[i][0], dart_pts[(i + 1) % 4][1] - dart_pts[i][1])
        for i in range(4)
    ]
    d13 = math.hypot(0.0 - 4.0, 4.0 - 0.0)
    d02 = math.hypot(2.0 - 0.0, 1.0 - 0.0)

    # With check diagonal (0,2), solver must resolve concave orientation and reconstruct area = 6.0 m²
    dart_apt, dart_res = build_apartment_from_measurements(
        RoomMeasurementInput(
            project_id="DART-1",
            side_lengths_m=tuple(dart_sides),
            diagonals=(
                DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=d13),
                DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=d02),
            ),
        )
    )
    assert dart_res.within_tolerance is True
    assert dart_res.max_discrepancy_m < 1e-6
    assert calculate_room_metrics(dart_apt).area_m2 == pytest.approx(6.0, abs=1e-6)

    # Without check diagonal, dart anchored at v1 is ambiguous -> must NOT silently mark as verified/unique
    ambiguous_apt, ambiguous_res = build_apartment_from_measurements(
        RoomMeasurementInput(
            project_id="DART-AMB",
            side_lengths_m=tuple(dart_sides),
            diagonals=(DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=d13),),
        )
    )
    assert ambiguous_res.convexity_unverified is True
    assert ambiguous_apt.vertices[0].status == VerificationStatus.UNVERIFIED

    # L-shape anchored at v1=(5,0) with check diagonal (0,3) -> exact area = 16.0 m² (NOT 20.0 m²!)
    l_pts = [(0.0, 0.0), (5.0, 0.0), (5.0, 2.0), (3.0, 2.0), (3.0, 4.0), (0.0, 4.0)]
    l_sides = [
        math.hypot(l_pts[(i + 1) % 6][0] - l_pts[i][0], l_pts[(i + 1) % 6][1] - l_pts[i][1])
        for i in range(6)
    ]
    l_diags = (
        DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=math.hypot(3 - 5, 2 - 0)),
        DiagonalMeasurement(from_vertex_index=1, to_vertex_index=4, length_m=math.hypot(3 - 5, 4 - 0)),
        DiagonalMeasurement(from_vertex_index=1, to_vertex_index=5, length_m=math.hypot(0 - 5, 4 - 0)),
        DiagonalMeasurement(from_vertex_index=0, to_vertex_index=3, length_m=math.hypot(3 - 0, 2 - 0)),
    )
    l_apt, l_res = build_apartment_from_measurements(
        RoomMeasurementInput(project_id="L-TRI", side_lengths_m=tuple(l_sides), diagonals=l_diags)
    )
    assert l_res.within_tolerance is True
    assert calculate_room_metrics(l_apt).area_m2 == pytest.approx(16.0, abs=1e-6)


# --- CRITICAL-2: 2-face wall overlap interval (unequal, disjoint, tapered) ---


def test_critical_2_disjoint_unequal_and_tapered_wall_faces() -> None:
    """CRITICAL-2: Rozłączne lica = ERROR; różne długości i zbieżna ściana mierzone na strefie pokrycia."""
    # (A) Disjoint shifted faces: y=0..2 vs y=3..5 -> MUST be rejected (DISJOINT_WALL_FACES)
    disjoint_apt = Apartment(
        schema_version="1.1",
        project_id="DISJ-1",
        name="Rozłączne lica",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=4.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=4.0, y=2.0, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=0.0, y=2.0, status=VerificationStatus.MEASURED),
            Vertex(id="v5", x=4.15, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v6", x=7.0, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v7", x=7.0, y=5.0, status=VerificationStatus.MEASURED),
            Vertex(id="v8", x=4.15, y=5.0, status=VerificationStatus.MEASURED),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s5", start_vertex_id="v5", end_vertex_id="v6", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s6", start_vertex_id="v6", end_vertex_id="v7", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s7", start_vertex_id="v7", end_vertex_id="v8", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s8", start_vertex_id="v8", end_vertex_id="v5", status=VerificationStatus.MEASURED),
        ),
        rooms=(
            Room(id="r1", name="P1", vertex_ids=("v1", "v2", "v3", "v4"), height_m=2.8, height_status=VerificationStatus.MEASURED),
            Room(id="r2", name="P2", vertex_ids=("v5", "v6", "v7", "v8"), height_m=2.8, height_status=VerificationStatus.MEASURED),
        ),
        walls=(Wall(id="w_disj", face_segment_ids=("s2", "s8"), thickness_m=0.15, status=VerificationStatus.MEASURED),),
    )
    rep_disj = validate_apartment(disjoint_apt)
    assert rep_disj.is_valid is False
    assert any(i.code == "DISJOINT_WALL_FACES" for i in rep_disj.issues)

    # (B) Unequal parallel faces (5m vs 2m) with 3rd room adjacent at y=3..5, x=4.05..7.0
    unequal_apt = Apartment(
        schema_version="1.1",
        project_id="UNEQ-1",
        name="Różne długości lic",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=4.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=4.0, y=5.0, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=0.0, y=5.0, status=VerificationStatus.MEASURED),
            Vertex(id="v5", x=4.15, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v6", x=7.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v7", x=7.0, y=2.0, status=VerificationStatus.MEASURED),
            Vertex(id="v8", x=4.15, y=2.0, status=VerificationStatus.MEASURED),
            Vertex(id="v9", x=4.05, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v10", x=7.0, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v11", x=7.0, y=5.0, status=VerificationStatus.MEASURED),
            Vertex(id="v12", x=4.05, y=5.0, status=VerificationStatus.MEASURED),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s5", start_vertex_id="v5", end_vertex_id="v6", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s6", start_vertex_id="v6", end_vertex_id="v7", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s7", start_vertex_id="v7", end_vertex_id="v8", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s8", start_vertex_id="v8", end_vertex_id="v5", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s9", start_vertex_id="v9", end_vertex_id="v10", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s10", start_vertex_id="v10", end_vertex_id="v11", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s11", start_vertex_id="v11", end_vertex_id="v12", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s12", start_vertex_id="v12", end_vertex_id="v9", status=VerificationStatus.MEASURED),
        ),
        rooms=(
            Room(id="r1", name="Salon", vertex_ids=("v1", "v2", "v3", "v4"), height_m=2.8, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
            Room(id="r2", name="Łazienka", vertex_ids=("v5", "v6", "v7", "v8"), height_m=2.8, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
            Room(id="r3", name="Kuchnia", vertex_ids=("v9", "v10", "v11", "v12"), height_m=2.8, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
        ),
        walls=(Wall(id="w_shared", face_segment_ids=("s2", "s8"), thickness_m=0.15, status=VerificationStatus.MEASURED),),
    )
    rep_uneq = validate_apartment(unequal_apt)
    assert rep_uneq.is_valid is True, rep_uneq.issues
    wgeom = build_wall_geometry(unequal_apt, unequal_apt.walls[0])
    # Overlap zone is strictly y=0..2 -> footprint 2.0 * 0.15 = 0.30 m² (NOT 0.525 m²!)
    assert wgeom.footprint_area_m2 == pytest.approx(0.30, abs=1e-9)

    # (C) Tapered unequal faces (5m vs 1m, gap 0.20..0.30m)
    taper_apt = Apartment(
        schema_version="1.1",
        project_id="TAPER-UNEQ",
        name="Zbieżna nierówna",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=4.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=4.0, y=5.0, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=0.0, y=5.0, status=VerificationStatus.MEASURED),
            Vertex(id="v5", x=4.20, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v6", x=7.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v7", x=7.0, y=1.0, status=VerificationStatus.MEASURED),
            Vertex(id="v8", x=4.30, y=1.0, status=VerificationStatus.MEASURED),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v4", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s4", start_vertex_id="v4", end_vertex_id="v1", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s5", start_vertex_id="v5", end_vertex_id="v6", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s6", start_vertex_id="v6", end_vertex_id="v7", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s7", start_vertex_id="v7", end_vertex_id="v8", status=VerificationStatus.MEASURED),
            BoundarySegment(id="s8", start_vertex_id="v8", end_vertex_id="v5", status=VerificationStatus.MEASURED),
        ),
        rooms=(
            Room(id="r1", name="P1", vertex_ids=("v1", "v2", "v3", "v4"), height_m=3.0, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
            Room(id="r2", name="P2", vertex_ids=("v5", "v6", "v7", "v8"), height_m=3.0, height_source=MeasurementSource.MANUAL_MEASUREMENT, height_status=VerificationStatus.MEASURED),
        ),
        walls=(
            Wall(
                id="w_taper_uneq",
                face_segment_ids=("s2", "s8"),
                thickness_m=0.25,
                uncertainty_m=0.06,
                status=VerificationStatus.MEASURED,
            ),
        ),
    )
    rep_taper = validate_apartment(taper_apt)
    assert rep_taper.is_valid is True, rep_taper.issues
    tgeom = build_wall_geometry(taper_apt, taper_apt.walls[0])
    assert tgeom.measured_gap_m == pytest.approx(0.25, abs=0.01)
    assert tgeom.max_gap_m == pytest.approx(0.30, abs=0.01)


# --- CRITICAL-3: Transactional CLI export must not partially overwrite DXF on PDF overflow ---


def test_critical_3_cli_export_atomic_on_pdf_scale_overflow(tmp_path: Path) -> None:
    """CRITICAL-3: Błąd skali PDF nie może nadpisać wcześniej wygenerowanego inventory.dxf."""
    out_dir = tmp_path / "out"
    res1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "scan2plan",
            "export",
            str(EXAMPLES_DIR / "apartment_rectangle.json"),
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
    assert res1.returncode == 0
    orig_dxf = (out_dir / "inventory.dxf").read_bytes()
    orig_pdf = (out_dir / "inventory.pdf").read_bytes()
    orig_svg = (out_dir / "inventory.svg").read_bytes()
    orig_val = (out_dir / "validation.json").read_bytes()

    # Now fail on PDF 1:20 overflow -> ALL 4 files MUST stay byte-for-byte untouched
    res2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "scan2plan",
            "export",
            str(EXAMPLES_DIR / "apartment_multi_room.json"),
            "--output",
            str(out_dir),
            "--scale",
            "1:20",
            "--paper",
            "A4",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res2.returncode != 0
    assert (out_dir / "inventory.dxf").read_bytes() == orig_dxf
    assert (out_dir / "inventory.pdf").read_bytes() == orig_pdf
    assert (out_dir / "inventory.svg").read_bytes() == orig_svg
    assert (out_dir / "validation.json").read_bytes() == orig_val


# --- CRITICAL-4: Single Opening on shared wall projects to both rooms without double counting ---


def test_critical_4_single_shared_wall_door_subtracts_from_both_rooms_without_double_count(
    tmp_path: Path,
) -> None:
    """CRITICAL-4: Jedne drzwi na ścianie wspólnej odejmują pole w obu pokojach i dają 1 drzwi w SVG."""
    apt = _load_example("apartment_multi_room.json")
    # Keep only physical openings (no duplicate opposite-face door record)
    physical_openings = tuple(op for op in apt.openings if op.id != "door_kuchnia_face")
    apt_single = apt.model_copy(update={"openings": physical_openings})

    assert validate_apartment(apt_single).is_valid is True
    metrics = calculate_apartment_metrics(apt_single)

    assert metrics.opening_count == 4  # 2 doors + 2 windows
    salon = metrics.rooms[0]
    kuchnia = metrics.rooms[1]
    assert salon.openings_area_m2 == pytest.approx(5.94, abs=1e-9)
    assert salon.net_wall_surface_m2 == pytest.approx(35.82, abs=1e-9)
    # Kuchnia MUST also deduct the shared door (0.9 * 2.05 = 1.845) + window (1.2 * 1.4 = 1.68) = 3.525 m²
    assert kuchnia.openings_area_m2 == pytest.approx(3.525, abs=1e-9)
    assert kuchnia.net_wall_surface_m2 == pytest.approx(32.435, abs=1e-9)

    svg_path = tmp_path / "shared_door.svg"
    svg_res = export_svg(apt_single, svg_path)
    assert svg_res.is_valid is True
    assert set(svg_res.door_ids_found) == {"door_entry", "door_salon_kuchnia"}


# --- HIGH-1: Door hinge invariance to reference_vertex_id ---


def test_high_1_door_hinge_is_invariant_to_reference_vertex_id(tmp_path: Path) -> None:
    """HIGH-1: Zmiana reference_vertex_id (v1 <-> v2) nie może odwracać strony zawiasu drzwi."""
    apt = _load_example("apartment_multi_room.json")
    # door_entry is on seg_s_south (v1=(0,0) -> v2=(4,0)), [0.8, 1.7]
    d_v1 = apt.openings[0]
    d_v2 = d_v1.model_copy(update={"reference_vertex_id": "v2", "distance_from_ref_m": 2.3})

    apt1 = apt.model_copy(update={"openings": (d_v1,)})
    apt2 = apt.model_copy(update={"openings": (d_v2,)})

    svg1 = tmp_path / "d1.svg"
    svg2 = tmp_path / "d2.svg"
    assert export_svg(apt1, svg1).is_valid is True
    assert export_svg(apt2, svg2).is_valid is True

    def _door_paths(svg_file: Path) -> list[str]:
        root = ET.fromstring(svg_file.read_text(encoding="utf-8"))
        return [
            e.attrib["d"]
            for g in root.iter()
            if g.attrib.get("data-door-id") == d_v1.id
            for e in g.iter()
            if e.tag.endswith("path")
        ]

    assert _door_paths(svg1) == _door_paths(svg2)


# --- HIGH-2: Rotated flush-to-corner opening must not crash after validation passes ---


def test_high_2_rotated_flush_opening_does_not_crash() -> None:
    """HIGH-2: Obrócony otwór stykający się z narożnikiem przechodzi walidację i obliczenia."""
    apt = _load_example("apartment_multi_room.json")
    flush_door = apt.openings[0].model_copy(update={"distance_from_ref_m": 3.1, "width_m": 0.9})
    apt_flush = apt.model_copy(update={"openings": (flush_door,)})
    rotated = rotate_apartment(apt_flush, math.radians(40.0))

    assert validate_apartment(rotated).is_valid is True
    geom = calculate_opening_geometry(rotated, rotated.openings[0])
    assert geom.width_m == pytest.approx(0.9, abs=1e-9)


# --- HIGH-3: NaN/Infinity in Wall.axis_start/end must be caught by validation ---


def test_high_3_non_finite_wall_axis_is_rejected() -> None:
    """HIGH-3: NaN/Inf w Wall.axis_start/end musi być wykrywane jako ERROR walidacji."""
    apt = _load_example("apartment_multi_room.json")
    bad_wall = apt.walls[0].model_copy(
        update={
            "axis_start": Point2D(x=float("nan"), y=0.0),
            "axis_end": Point2D(x=float("inf"), y=3.2),
        }
    )
    apt_bad = apt.model_copy(update={"walls": (bad_wall, *apt.walls[1:])})
    rep = validate_apartment(apt_bad)
    assert rep.is_valid is False
    assert any(i.code == "NON_FINITE_COORDINATE" and i.affected_element_id == bad_wall.id for i in rep.issues)


# --- HIGH-4: PASSAGE bypass, wall_id mismatch, floating opening on unused segment ---


def test_high_4_opening_validation_gaps() -> None:
    """HIGH-4: PASSAGE na zewnętrznej ścianie nie znosi kolizji; niezgodny wall_id i wiszący otwór = ERROR."""
    apt = _load_example("apartment_multi_room.json")

    # 1. Flush rooms + PASSAGE on unrelated exterior wall -> still SHARED_INNER_BOUNDARY_COLLISION!
    flush_vertices = tuple(
        v.model_copy(update={"x": 4.0}) if v.id in ("v5", "v8") else v for v in apt.vertices
    )
    unrelated_passage = Opening(
        id="pass_fake",
        opening_type=OpeningType.PASSAGE,
        segment_id="seg_s_south",
        reference_vertex_id="v1",
        distance_from_ref_m=1.0,
        width_m=1.0,
        height_m=2.1,
        connects_room_ids=("room_salon", "room_kuchnia"),
    )
    apt_fake_pass = apt.model_copy(
        update={"vertices": flush_vertices, "walls": (), "openings": (unrelated_passage,)}
    )
    rep_fp = validate_apartment(apt_fake_pass)
    assert rep_fp.is_valid is False
    assert any(i.code == "SHARED_INNER_BOUNDARY_COLLISION" for i in rep_fp.issues)

    # 2. Opening wall_id mismatch
    bad_wall_op = apt.openings[0].model_copy(update={"wall_id": "wall_ext_north_kuchnia"})
    rep_wm = validate_apartment(apt.model_copy(update={"openings": (bad_wall_op,)}))
    assert rep_wm.is_valid is False
    assert any(i.code == "OPENING_WALL_MISMATCH" for i in rep_wm.issues)

    # 3. Floating opening on unused segment
    extra_vs = (Vertex(id="vx1", x=20.0, y=20.0), Vertex(id="vx2", x=24.0, y=20.0))
    extra_seg = BoundarySegment(id="seg_unused", start_vertex_id="vx1", end_vertex_id="vx2")
    float_op = Opening(
        id="op_float",
        opening_type=OpeningType.DOOR,
        segment_id="seg_unused",
        reference_vertex_id="vx1",
        distance_from_ref_m=0.5,
        width_m=0.9,
        height_m=2.0,
    )
    rep_fl = validate_apartment(
        apt.model_copy(
            update={
                "vertices": (*apt.vertices, *extra_vs),
                "boundary_segments": (*apt.boundary_segments, extra_seg),
                "openings": (float_op,),
            }
        )
    )
    assert rep_fl.is_valid is False
    assert any(i.code == "OPENING_ON_UNUSED_SEGMENT" for i in rep_fl.issues)


# --- HIGH-5: PDF landscape table line collision with scale bar & 10-room pagination ---


def test_high_5_pdf_table_does_not_collide_with_scale_bar_or_footer(tmp_path: Path) -> None:
    """HIGH-5: Tabela nie przecina podziałki w landscape i nie wylewa się na stopkę dla 10 pokoi."""
    import re
    from pypdf import PdfReader
    from reportlab.lib.units import mm

    apt = _load_example("apartment_multi_room.json")
    pdf_multi = tmp_path / "multi_50.pdf"
    res = export_pdf(apt, pdf_multi, scale=50, paper_size="A4")
    assert res.is_valid is True

    # Verify horizontal summary separator line stops left of scale bar (x < 200 mm)
    stream = PdfReader(str(pdf_multi)).pages[0].get_contents().get_data().decode("latin-1")
    lines = re.findall(
        r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+m\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+l",
        stream,
    )
    for x1_s, y1_s, x2_s, y2_s in lines:
        x1_mm, y1_mm = float(x1_s) / mm, float(y1_s) / mm
        x2_mm, y2_mm = float(x2_s) / mm, float(y2_s) / mm
        # In the vertical band of the scale bar (y in 32..46 mm), no horizontal line should span into scalebar x >= 200 mm
        if abs(y1_mm - y2_mm) < 0.2 and 32.0 <= y1_mm <= 46.0:
            assert max(x1_mm, x2_mm) < 200.0, f"Line crosses scalebar: ({x1_mm}, {y1_mm})->({x2_mm}, {y2_mm})"

    # 10-room apartment at 1:100 on A4: must paginate summary onto page 2 instead of spilling into footer
    vertices = []
    segments = []
    rooms = []
    for idx in range(10):
        x0 = (idx % 5) * 1.5
        y0 = (idx // 5) * 1.5
        vids = [f"r{idx}_v{k}" for k in range(4)]
        pts = [(x0, y0), (x0 + 1.2, y0), (x0 + 1.2, y0 + 1.2), (x0, y0 + 1.2)]
        for vid, (px, py) in zip(vids, pts, strict=True):
            vertices.append(Vertex(id=vid, x=px, y=py, status=VerificationStatus.MEASURED))
        for k in range(4):
            segments.append(
                BoundarySegment(
                    id=f"r{idx}_s{k}",
                    start_vertex_id=vids[k],
                    end_vertex_id=vids[(k + 1) % 4],
                    status=VerificationStatus.MEASURED,
                )
            )
        rooms.append(
            Room(
                id=f"room_{idx}",
                name=f"Pokój {idx + 1}",
                vertex_ids=tuple(vids),
                height_m=2.7,
                height_source=MeasurementSource.MANUAL_MEASUREMENT,
                height_status=VerificationStatus.MEASURED,
            )
        )
    ten_room_apt = Apartment(
        schema_version="1.1",
        project_id="TEN-ROOMS",
        name="Mieszkanie 10 pokoi",
        vertices=tuple(vertices),
        boundary_segments=tuple(segments),
        rooms=tuple(rooms),
    )
    pdf_10 = tmp_path / "ten_rooms.pdf"
    res10 = export_pdf(ten_room_apt, pdf_10, scale=100, paper_size="A4")
    assert res10.is_valid is True
    assert res10.page_count >= 2


# --- HIGH-6: Triangulate rejects negative height and marks failed cross-check as UNVERIFIED ---


def test_high_6_triangulate_validates_height_and_failed_cross_check_status(tmp_path: Path) -> None:
    """HIGH-6: Triangulate odrzuca ujemną wysokość i oznacza nieudany cross-check jako UNVERIFIED."""
    with pytest.raises(TriangulationError, match="Wysokość"):
        build_apartment_from_measurements(
            RoomMeasurementInput(
                project_id="BAD-H",
                side_lengths_m=(3.0, 4.0, 5.0),
                height_m=-2.5,
            )
        )

    bad_meas = tmp_path / "bad_height.json"
    bad_meas.write_text(
        '{"project_id": "BAD-H", "side_lengths_m": [3.0, 4.0, 5.0], "height_m": -2.5}',
        encoding="utf-8",
    )
    out_json = tmp_path / "out.json"
    cli_res = subprocess.run(
        [sys.executable, "-m", "scan2plan", "triangulate", str(bad_meas), "--output", str(out_json)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cli_res.returncode != 0
    assert not out_json.exists()

    apt_fail_cc, tri_fail = build_apartment_from_measurements(
        RoomMeasurementInput(
            project_id="FAIL-CC",
            side_lengths_m=(4.0, 3.0, 4.0, 3.0),
            diagonals=(
                DiagonalMeasurement(from_vertex_index=0, to_vertex_index=2, length_m=5.0),
                DiagonalMeasurement(from_vertex_index=1, to_vertex_index=3, length_m=5.5),
            ),
            check_tolerance_m=0.01,
        )
    )
    assert tri_fail.within_tolerance is False
    assert apt_fail_cc.vertices[0].status == VerificationStatus.UNVERIFIED


# --- MEDIUM-1..5 & LOW-2, LOW-4 ---


def test_medium_1_passage_exported_in_dxf_and_verified_in_svg(tmp_path: Path) -> None:
    """MEDIUM-1: PASSAGE tworzy encje w DXF i jest sprawdzane w verify_svg."""
    apt = _load_example("apartment_multi_room.json")
    passage = Opening(
        id="pass_1",
        opening_type=OpeningType.PASSAGE,
        segment_id="seg_s_east",
        reference_vertex_id="v2",
        distance_from_ref_m=1.0,
        width_m=1.0,
        height_m=2.1,
        wall_id="wall_shared_001",
        connects_room_ids=("room_salon", "room_kuchnia"),
    )
    apt_pass = apt.model_copy(update={"openings": (passage,)})
    dxf_res = export_dxf(apt_pass, tmp_path / "pass.dxf")
    assert dxf_res.is_valid is True
    assert dxf_res.door_entity_count > 0

    svg_res = export_svg(apt_pass, tmp_path / "pass.svg")
    assert svg_res.is_valid is True
    assert "pass_1" in svg_res.passage_ids_found


def test_medium_2_whitespace_only_ids_and_names_are_rejected() -> None:
    """MEDIUM-2: Same białe znaki jako ID/nazwa są odrzucane przez model Pydantic."""
    with pytest.raises(ValidationError):
        Vertex(id="   ", x=0.0, y=0.0)
    with pytest.raises(ValidationError):
        Room(id="r1", name="   ", vertex_ids=("v1", "v2", "v3"))


def test_medium_3_reversed_edge_outward_normal_fallback() -> None:
    """MEDIUM-3: compute_segment_outward_normal działa poprawnie także dla odwróconych wąskich krawędzi."""
    verts = (
        Vertex(id="v1", x=0.0, y=0.0),
        Vertex(id="v2", x=4.0, y=0.0),
        Vertex(id="v3", x=4.0, y=5e-7),
        Vertex(id="v4", x=0.0, y=5e-7),
    )
    room = Room(id="r1", name="Thin", vertex_ids=("v1", "v2", "v3", "v4"))
    poly = build_room_polygon(room, verts)
    n_fwd = compute_segment_outward_normal(poly, (0.0, 0.0), (4.0, 0.0))
    n_rev = compute_segment_outward_normal(poly, (4.0, 0.0), (0.0, 0.0))
    assert n_fwd == pytest.approx((0.0, -1.0), abs=1e-9)
    assert n_rev == pytest.approx((0.0, -1.0), abs=1e-9)


def test_medium_4_outward_door_stays_inside_svg_viewbox(tmp_path: Path) -> None:
    """MEDIUM-4: Drzwi OUTWARD_LEFT nie wychodzą poza viewBox SVG."""
    apt = _load_example("apartment_rectangle.json").model_copy(
        update={
            "schema_version": "1.1",
            "openings": (
                Opening(
                    id="door_out",
                    opening_type=OpeningType.DOOR,
                    segment_id="segment_004",
                    reference_vertex_id="v1",
                    distance_from_ref_m=0.5,
                    width_m=1.4,
                    height_m=2.1,
                    swing_direction=SwingDirection.OUTWARD_LEFT,
                ),
            ),
        }
    )
    svg_path = tmp_path / "outward.svg"
    res = export_svg(apt, svg_path)
    assert res.is_valid is True
    assert res.viewbox is not None
    vb_w = res.viewbox[2]

    root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
    for elem in root.iter():
        if elem.attrib.get("data-door-id") == "door_out":
            for line in elem.iter():
                if line.tag.endswith("line"):
                    for attr in ("x1", "x2"):
                        val = float(line.attrib[attr])
                        assert 0.0 <= val <= vb_w, f"Door line clipped outside viewBox: {val}"


def test_medium_5_wall_unused_segment_schema_10_and_nested_opening_overlaps() -> None:
    """MEDIUM-5: Ściana na nieużywanym odcinku, v1.1 pola w schema 1.0 i pełny sweep-line otworów."""
    apt = _load_example("apartment_multi_room.json")

    # 1. Wall on unused segment
    extra_vs = (Vertex(id="u1", x=30.0, y=0.0), Vertex(id="u2", x=33.0, y=0.0))
    extra_seg = BoundarySegment(id="seg_u", start_vertex_id="u1", end_vertex_id="u2")
    w_unused = Wall(id="w_u", face_segment_ids=("seg_u",), thickness_m=None)
    rep_wu = validate_apartment(
        apt.model_copy(
            update={
                "vertices": (*apt.vertices, *extra_vs),
                "boundary_segments": (*apt.boundary_segments, extra_seg),
                "walls": (*apt.walls, w_unused),
            }
        )
    )
    assert rep_wu.is_valid is False
    assert any(i.code == "WALL_ON_UNUSED_SEGMENT" and i.affected_element_id == "w_u" for i in rep_wu.issues)

    # 2. v1.0 schema rejects v1.1 walls/openings
    rect = _load_example("apartment_rectangle.json")
    rect_with_op = rect.model_copy(
        update={
            "openings": (
                Opening(
                    id="op_v10",
                    opening_type=OpeningType.DOOR,
                    segment_id="segment_001",
                    reference_vertex_id="v1",
                    distance_from_ref_m=0.5,
                    width_m=0.9,
                    height_m=2.0,
                ),
            )
        }
    )
    rep_v10 = validate_apartment(rect_with_op)
    assert rep_v10.is_valid is False
    assert any(i.code == "UNSUPPORTED_SCHEMA_FEATURE" for i in rep_v10.issues)

    # 3. Sweep-line catches BOTH overlaps when wide opening covers two disjoint smaller openings
    wide = Opening(id="op_a", opening_type=OpeningType.WINDOW, segment_id="seg_s_south", reference_vertex_id="v1", distance_from_ref_m=0.2, width_m=3.5, height_m=1.2)
    small1 = Opening(id="op_b", opening_type=OpeningType.WINDOW, segment_id="seg_s_south", reference_vertex_id="v1", distance_from_ref_m=0.5, width_m=0.5, height_m=1.2)
    small2 = Opening(id="op_c", opening_type=OpeningType.WINDOW, segment_id="seg_s_south", reference_vertex_id="v1", distance_from_ref_m=2.0, width_m=0.5, height_m=1.2)
    rep_sw = validate_apartment(apt.model_copy(update={"openings": (wide, small1, small2)}))
    overlap_ids = {i.affected_element_id for i in rep_sw.issues if i.code == "OVERLAPPING_OPENINGS"}
    assert {"op_b", "op_c"} <= overlap_ids


def test_low_2_and_low_4_immutable_metrics_and_half_up_rounding() -> None:
    """LOW-2 & LOW-4: Niemutowalny słownik metryk i zaokrąglanie prezentacyjne ROUND_HALF_UP."""
    from scan2plan.cli import _format_pl_number

    assert _format_pl_number(32.435) == "32,44"
    assert _format_pl_number(12.4 * 2.9 - (0.9 * 2.05 + 1.2 * 1.4)) == "32,44"
    assert _format_pl_number(68.255) == "68,26"
    assert _format_pl_number(9.465) == "9,47"

    apt = _load_example("apartment_rectangle.json")
    metrics = calculate_room_metrics(apt)
    with pytest.raises(TypeError):
        metrics.segment_lengths_m["hacked"] = 999.0  # type: ignore[index]


def test_reaudit_new_1_shared_wall_opening_without_wall_id_projects_to_both_rooms() -> None:
    """NEW-1: Otwór na licu ściany 2-licowej rzutuje się na oba pokoje nawet bez wall_id/connects_room_ids."""
    apt = _load_example("apartment_multi_room.json")
    door_minimal = Opening(
        id="door_no_wall_id",
        opening_type=OpeningType.DOOR,
        segment_id="seg_s_east",
        reference_vertex_id="v2",
        distance_from_ref_m=1.1,
        width_m=0.9,
        height_m=2.05,
        wall_id=None,
        connects_room_ids=(),
    )
    apt_min = apt.model_copy(update={"openings": (door_minimal,)})
    rep = validate_apartment(apt_min)
    assert rep.is_valid is True, rep.issues
    metrics = calculate_apartment_metrics(apt_min)
    rm_by_id = {rm.room_id: rm for rm in metrics.rooms}
    assert rm_by_id["room_salon"].openings_area_m2 == pytest.approx(1.845, abs=1e-9)
    assert rm_by_id["room_kuchnia"].openings_area_m2 == pytest.approx(1.845, abs=1e-9)
    assert metrics.opening_count == 1
    assert metrics.total_openings_area_m2 == pytest.approx(3.69, abs=1e-9)


def test_reaudit_new_2_partial_passage_on_zero_gap_seam_does_not_bypass_collision() -> None:
    """NEW-2: Krótkie PASSAGE (0,5 m) na styku 3,2 m nie wycisza SHARED_INNER_BOUNDARY_COLLISION; pełne 3,2 m przechodzi."""
    apt = _load_example("apartment_multi_room.json")
    flush_vertices = tuple(
        v.model_copy(update={"x": 4.0}) if v.id in ("v5", "v8") else v
        for v in apt.vertices
    )
    short_passage = Opening(
        id="pass_short",
        opening_type=OpeningType.PASSAGE,
        segment_id="seg_s_east",
        reference_vertex_id="v2",
        distance_from_ref_m=1.0,
        width_m=0.5,
        height_m=2.5,
        connects_room_ids=("room_salon", "room_kuchnia"),
    )
    rep_short = validate_apartment(
        apt.model_copy(update={"vertices": flush_vertices, "walls": (), "openings": (short_passage,)})
    )
    assert rep_short.is_valid is False
    assert any(i.code == "SHARED_INNER_BOUNDARY_COLLISION" for i in rep_short.issues)

    full_passage = short_passage.model_copy(
        update={"id": "pass_full", "distance_from_ref_m": 0.0, "width_m": 3.2}
    )
    rep_full = validate_apartment(
        apt.model_copy(update={"vertices": flush_vertices, "walls": (), "openings": (full_passage,)})
    )
    assert rep_full.is_valid is True, rep_full.issues
