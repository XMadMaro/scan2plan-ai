"""Tests for Pydantic v2 data models and JSON roundtrip."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.geometry import RoomPolygon, build_room_polygon, calculate_room_metrics
from scan2plan.models import (
    Apartment,
    ApartmentState,
    BoundarySegment,
    MeasurementSource,
    Room,
    StructuralType,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
    ValidationStatus,
    VerificationStatus,
    Vertex,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def test_defaults_preserve_safety_and_honesty() -> None:
    vertex = Vertex(id="v1", x=0.0, y=0.0)
    assert vertex.source == MeasurementSource.MANUAL_MEASUREMENT
    assert vertex.status == VerificationStatus.UNVERIFIED
    assert vertex.uncertainty_m is None

    segment = BoundarySegment(id="s1", start_vertex_id="v1", end_vertex_id="v2")
    assert segment.structural_type == StructuralType.UNKNOWN
    assert segment.thickness_m is None
    assert segment.status == VerificationStatus.UNVERIFIED

    room = Room(id="r1", name="Salon", vertex_ids=("v1", "v2", "v3"))
    assert room.height_m is None
    assert room.height_source is None


def test_models_forbid_extra_fields_and_invalid_enums() -> None:
    with pytest.raises(ValidationError):
        Vertex(id="v1", x=0.0, y=0.0, invented_field=123)  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        BoundarySegment(
            id="s1",
            start_vertex_id="v1",
            end_vertex_id="v2",
            structural_type="definitely_load_bearing",  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        Apartment(
            project_id="P1",
            name="Test",
            state="invalid_state",  # type: ignore[arg-type]
            vertices=(),
            boundary_segments=(),
            rooms=(),
        )


def test_models_are_immutable() -> None:
    vertex = Vertex(id="v1", x=1.25, y=2.5)
    with pytest.raises(ValidationError):
        vertex.x = 9.0  # type: ignore[misc]


def test_json_roundtrip_preserves_exact_floating_point_coordinates() -> None:
    raw_json = (EXAMPLES_DIR / "apartment_irregular.json").read_text(encoding="utf-8")
    apartment = Apartment.model_validate_json(raw_json)
    serialized = apartment.model_dump_json()
    restored = Apartment.model_validate_json(serialized)

    assert restored == apartment
    assert restored.state == ApartmentState.OBSERVED
    assert restored.vertices[3].x == pytest.approx(0.38998189889647194, abs=0.0)
    assert restored.vertices[3].y == pytest.approx(3.1761476852522304, abs=0.0)


def test_public_geometry_api_does_not_expose_shapely_objects() -> None:
    raw_json = (EXAMPLES_DIR / "apartment_rectangle.json").read_text(encoding="utf-8")
    apartment = Apartment.model_validate_json(raw_json)

    polygon = build_room_polygon(apartment.rooms[0], apartment.vertices)
    metrics = calculate_room_metrics(apartment)

    assert isinstance(polygon, RoomPolygon)
    assert not type(polygon).__module__.startswith("shapely")
    assert not type(polygon.label_point).__module__.startswith("shapely")
    assert not type(metrics).__module__.startswith("shapely")


def test_validation_report_status_aggregation() -> None:
    valid_report = ValidationReport.from_issues([], project_id="P1")
    assert valid_report.is_valid is True
    assert valid_report.status == ValidationStatus.VALID
    assert valid_report.status.polish_label == "POPRAWNA"

    warn_report = ValidationReport.from_issues(
        [
            ValidationIssue(
                code="W1",
                severity=ValidationSeverity.WARNING,
                message="Ostrzeżenie testowe",
            )
        ],
        project_id="P1",
    )
    assert warn_report.is_valid is True
    assert warn_report.status == ValidationStatus.VALID_WITH_WARNINGS
    assert warn_report.status.polish_label == "POPRAWNA Z OSTRZEŻENIAMI"

    err_report = ValidationReport.from_issues(
        [
            ValidationIssue(
                code="E1",
                severity=ValidationSeverity.ERROR,
                message="Błąd testowy",
            )
        ],
        project_id="P1",
    )
    assert err_report.is_valid is False
    assert err_report.status == ValidationStatus.INVALID
    assert err_report.status.polish_label == "NIEPOPRAWNA"
