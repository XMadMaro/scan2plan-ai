"""Validation engine tests covering TEST 08, TEST 10, TEST 14, warnings, and no-mutation."""

from __future__ import annotations

import copy
from pathlib import Path

from scan2plan.models import (
    Apartment,
    BoundarySegment,
    MeasurementSource,
    Room,
    StructuralType,
    ValidationSeverity,
    ValidationStatus,
    VerificationStatus,
    Vertex,
)
from scan2plan.validation import validate_apartment, validate_apartment_data

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _valid_rectangle_apartment() -> Apartment:
    return Apartment(
        project_id="VAL-001",
        name="Mieszkanie walidacja",
        units="m",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v2", x=4.0, y=0.0, status=VerificationStatus.MEASURED),
            Vertex(id="v3", x=4.0, y=3.0, status=VerificationStatus.MEASURED),
            Vertex(id="v4", x=0.0, y=3.0, status=VerificationStatus.MEASURED),
        ),
        boundary_segments=(
            BoundarySegment(
                id="s1",
                start_vertex_id="v1",
                end_vertex_id="v2",
                structural_type=StructuralType.PARTITION,
                thickness_m=0.12,
                status=VerificationStatus.MEASURED,
            ),
            BoundarySegment(
                id="s2",
                start_vertex_id="v2",
                end_vertex_id="v3",
                structural_type=StructuralType.PARTITION,
                thickness_m=0.12,
                status=VerificationStatus.MEASURED,
            ),
            BoundarySegment(
                id="s3",
                start_vertex_id="v3",
                end_vertex_id="v4",
                structural_type=StructuralType.PARTITION,
                thickness_m=0.12,
                status=VerificationStatus.MEASURED,
            ),
            BoundarySegment(
                id="s4",
                start_vertex_id="v4",
                end_vertex_id="v1",
                structural_type=StructuralType.PARTITION,
                thickness_m=0.12,
                status=VerificationStatus.MEASURED,
            ),
        ),
        rooms=(
            Room(
                id="r1",
                name="Salon",
                vertex_ids=("v1", "v2", "v3", "v4"),
                height_m=2.8,
                height_source=MeasurementSource.LASER_MEASUREMENT,
                height_status=VerificationStatus.MEASURED,
            ),
        ),
    )


def test_fully_verified_apartment_is_valid_without_warnings() -> None:
    report = validate_apartment(_valid_rectangle_apartment())
    assert report.is_valid is True
    assert report.status == ValidationStatus.VALID
    assert report.error_count == 0
    assert report.warning_count == 0


def test_08_self_intersection_is_detected_as_blocking_error() -> None:
    """TEST 08 – Samoprzecięcie (0,0), (4,4), (0,4), (4,0)."""
    raw = (EXAMPLES_DIR / "apartment_invalid.json").read_text(encoding="utf-8")
    apartment = Apartment.model_validate_json(raw)
    report = validate_apartment(apartment)

    assert report.is_valid is False
    assert report.status == ValidationStatus.INVALID
    codes = {issue.code for issue in report.issues if issue.severity == ValidationSeverity.ERROR}
    assert "SELF_INTERSECTING_POLYGON" in codes


def test_10_missing_vertex_reference_reports_affected_element_id() -> None:
    """TEST 10 – Odcinek odwołuje się do nieistniejącego narożnika."""
    apt = _valid_rectangle_apartment()
    broken_seg = BoundarySegment(
        id="seg_broken",
        start_vertex_id="v1",
        end_vertex_id="v_nonexistent",
    )
    apt_broken = apt.model_copy(
        update={"boundary_segments": (*apt.boundary_segments, broken_seg)}
    )
    report = validate_apartment(apt_broken)

    assert report.is_valid is False
    matching = [
        issue
        for issue in report.issues
        if issue.code == "MISSING_VERTEX_REFERENCE" and issue.affected_element_id == "seg_broken"
    ]
    assert len(matching) == 1
    assert "v_nonexistent" in matching[0].message


def test_14_duplicate_ids() -> None:
    """TEST 14 – Powtarzające się ID narożników i odcinków."""
    apt = _valid_rectangle_apartment()
    dup_vertices = apt.model_copy(update={"vertices": (*apt.vertices, apt.vertices[0])})
    report_v = validate_apartment(dup_vertices)
    assert report_v.is_valid is False
    assert any(i.code == "DUPLICATE_VERTEX_ID" for i in report_v.issues)

    dup_segments = apt.model_copy(
        update={"boundary_segments": (*apt.boundary_segments, apt.boundary_segments[0])}
    )
    report_s = validate_apartment(dup_segments)
    assert report_s.is_valid is False
    assert any(i.code == "DUPLICATE_SEGMENT_ID" for i in report_s.issues)


def test_14_zero_length_segment() -> None:
    """TEST 14 – Zerowa długość odcinka (identyczny start/end oraz pokrywające się współrzędne)."""
    apt = _valid_rectangle_apartment()
    same_id_seg = BoundarySegment(id="s_zero", start_vertex_id="v1", end_vertex_id="v1")
    report1 = validate_apartment(
        apt.model_copy(update={"boundary_segments": (*apt.boundary_segments, same_id_seg)})
    )
    assert report1.is_valid is False
    assert any(
        i.code == "ZERO_LENGTH_SEGMENT" and i.affected_element_id == "s_zero"
        for i in report1.issues
    )

    coincident_v = Vertex(id="v_dup_xy", x=0.0, y=0.0)
    coincident_seg = BoundarySegment(id="s_zero2", start_vertex_id="v1", end_vertex_id="v_dup_xy")
    report2 = validate_apartment(
        apt.model_copy(
            update={
                "vertices": (*apt.vertices, coincident_v),
                "boundary_segments": (*apt.boundary_segments, coincident_seg),
            }
        )
    )
    assert report2.is_valid is False
    assert any(
        i.code == "ZERO_LENGTH_SEGMENT" and i.affected_element_id == "s_zero2"
        for i in report2.issues
    )


def test_14_negative_and_zero_height_and_invalid_thickness() -> None:
    """TEST 14 – Ujemna/zerowa wysokość oraz nieprawidłowa grubość ściany."""
    apt = _valid_rectangle_apartment()

    for bad_height in (-2.5, 0.0, float("nan"), float("inf")):
        bad_room = apt.rooms[0].model_copy(update={"height_m": bad_height})
        report = validate_apartment(apt.model_copy(update={"rooms": (bad_room,)}))
        assert report.is_valid is False
        assert any(i.code == "INVALID_ROOM_HEIGHT" for i in report.issues)

    for bad_thickness in (-0.1, 0.0, float("inf")):
        bad_seg = apt.boundary_segments[0].model_copy(update={"thickness_m": bad_thickness})
        report = validate_apartment(
            apt.model_copy(update={"boundary_segments": (bad_seg, *apt.boundary_segments[1:])})
        )
        assert report.is_valid is False
        assert any(i.code == "INVALID_WALL_THICKNESS" for i in report.issues)


def test_14_invalid_units_and_non_finite_coordinates() -> None:
    """TEST 14 – Błędne jednostki oraz NaN / Infinity w współrzędnych."""
    apt = _valid_rectangle_apartment()

    bad_units = apt.model_copy(update={"units": "cm"})
    report_u = validate_apartment(bad_units)
    assert report_u.is_valid is False
    assert any(i.code == "UNSUPPORTED_UNITS" for i in report_u.issues)

    for bad_val in (float("nan"), float("inf"), float("-inf")):
        bad_v = apt.vertices[1].model_copy(update={"x": bad_val})
        report_nf = validate_apartment(
            apt.model_copy(update={"vertices": (apt.vertices[0], bad_v, *apt.vertices[2:])})
        )
        assert report_nf.is_valid is False
        assert any(
            i.code == "NON_FINITE_COORDINATE" and i.affected_element_id == "v2"
            for i in report_nf.issues
        )


def test_14_missing_and_duplicate_boundary_segments() -> None:
    """TEST 14 – Brakujący odcinek obrysu oraz powielony odcinek (także odwrotny)."""
    apt = _valid_rectangle_apartment()

    missing_seg_apt = apt.model_copy(update={"boundary_segments": apt.boundary_segments[:-1]})
    report_missing = validate_apartment(missing_seg_apt)
    assert report_missing.is_valid is False
    assert any(i.code == "MISSING_BOUNDARY_SEGMENT" for i in report_missing.issues)

    reversed_dup = BoundarySegment(id="s_dup_rev", start_vertex_id="v2", end_vertex_id="v1")
    dup_seg_apt = apt.model_copy(
        update={"boundary_segments": (*apt.boundary_segments, reversed_dup)}
    )
    report_dup = validate_apartment(dup_seg_apt)
    assert report_dup.is_valid is False
    assert any(
        i.code == "DUPLICATE_SEGMENT" and i.affected_element_id == "s_dup_rev"
        for i in report_dup.issues
    )


def test_14_unsupported_multi_room_and_zero_area_and_too_few_vertices() -> None:
    """TEST 14 – Więcej niż jedno pomieszczenie, < 3 narożniki, zerowe pole."""
    apt = _valid_rectangle_apartment()

    second_room = Room(id="r2", name="Kuchnia", vertex_ids=("v1", "v2", "v3", "v4"), height_m=2.8)
    report_multi = validate_apartment(apt.model_copy(update={"rooms": (apt.rooms[0], second_room)}))
    assert report_multi.is_valid is False
    assert any(i.code == "UNSUPPORTED_ROOM_COUNT" for i in report_multi.issues)

    too_few = apt.rooms[0].model_copy(update={"vertex_ids": ("v1", "v2")})
    report_few = validate_apartment(apt.model_copy(update={"rooms": (too_few,)}))
    assert report_few.is_valid is False
    assert any(i.code == "INSUFFICIENT_VERTICES" for i in report_few.issues)

    # Collinear points -> zero area
    collinear = Apartment(
        project_id="COL-1",
        name="Współliniowe",
        vertices=(
            Vertex(id="v1", x=0.0, y=0.0),
            Vertex(id="v2", x=2.0, y=0.0),
            Vertex(id="v3", x=4.0, y=0.0),
        ),
        boundary_segments=(
            BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2"),
            BoundarySegment(id="s2", start_vertex_id="v2", end_vertex_id="v3"),
            BoundarySegment(id="s3", start_vertex_id="v3", end_vertex_id="v1"),
        ),
        rooms=(Room(id="r1", name="Linia", vertex_ids=("v1", "v2", "v3")),),
    )
    report_col = validate_apartment(collinear)
    assert report_col.is_valid is False
    assert any(i.code == "ZERO_AREA_POLYGON" for i in report_col.issues)


def test_warnings_for_unknown_thickness_structural_type_height_and_estimations() -> None:
    raw = (EXAMPLES_DIR / "apartment_rectangle.json").read_text(encoding="utf-8")
    apt = Apartment.model_validate_json(raw)
    # Remove height and mark one vertex as AI estimation
    v1_est = apt.vertices[0].model_copy(
        update={
            "source": MeasurementSource.AI_ESTIMATION,
            "status": VerificationStatus.ESTIMATED,
        }
    )
    room_no_h = apt.rooms[0].model_copy(update={"height_m": None})
    apt_warn = apt.model_copy(
        update={
            "vertices": (v1_est, *apt.vertices[1:]),
            "rooms": (room_no_h,),
        }
    )
    report = validate_apartment(apt_warn)

    assert report.is_valid is True
    assert report.status == ValidationStatus.VALID_WITH_WARNINGS
    codes = {i.code for i in report.issues if i.severity == ValidationSeverity.WARNING}
    assert "UNKNOWN_WALL_THICKNESS" in codes
    assert "UNKNOWN_STRUCTURAL_TYPE" in codes
    assert "MISSING_ROOM_HEIGHT" in codes
    assert "ESTIMATED_MEASUREMENT" in codes
    assert "UNVERIFIED_DATA" in codes


def test_validate_apartment_data_handles_schema_errors_without_mutation() -> None:
    raw = {"project_id": "BAD-SCHEMA", "name": "Brak pól"}
    snapshot = copy.deepcopy(raw)
    apartment, report = validate_apartment_data(raw)

    assert apartment is None
    assert report.is_valid is False
    assert any(i.code == "SCHEMA_VALIDATION_ERROR" for i in report.issues)
    assert raw == snapshot
