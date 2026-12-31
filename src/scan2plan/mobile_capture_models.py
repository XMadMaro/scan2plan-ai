"""Pydantic v2 contracts for Android & non-LiDAR capture bundles (v1.2 – TASK 012A).

Design guarantees:
- Works equally well for manual non-BLE laser rangefinders (e.g. Parkside), optional BLE meters,
  and optional ARCore corner-picking on Android.
- Zero assumptions about 90° corners, wall thickness, or room height (missing values stay ``None``).
- All numeric inputs reject ``bool``, ``NaN``, and ``Inf``.
- Archive relative paths strictly disallow traversal (``..``), absolute paths, backslashes, and URLs.
"""

from __future__ import annotations

import math
import posixpath
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from scan2plan.models import (
    ControlMeasurement,
    MeasurementSource,
    NonBlankStr,
    OpeningType,
    Point2D,
)
from scan2plan.scene import _reject_bool
from scan2plan.triangulation import DiagonalMeasurement

CAPTURE_BUNDLE_SCHEMA_VERSION: str = "1.0"
MAX_CAPTURE_ROOMS: int = 50
MAX_CAPTURE_LINKS: int = 100
MAX_CAPTURE_PHOTOS: int = 50
MAX_CAPTURE_RECORDINGS: int = 20
MAX_CAPTURE_CONTROLS: int = 100
MAX_CAPTURE_VERTICES_PER_ROOM: int = 40
MAX_CAPTURE_OPENINGS_PER_ROOM: int = 30

_SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://|^(?:data|javascript|file):", re.IGNORECASE)
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _validate_safe_id(value: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.match(value):
        raise ValueError(
            "Identyfikator musi zaczynać się od litery/cyfry i zawierać [A-Za-z0-9_-] (maks. 64 znaki)."
        )
    return value


def _validate_archive_rel_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("Ścieżka w paczce capture nie może być pusta ani zawierać znaku NUL.")
    raw = value.strip()
    if "\\" in raw or ":" in raw or raw.startswith("/") or _URL_SCHEME_RE.match(raw) or _WIN_DRIVE_RE.match(raw):
        raise ValueError(f"Niedozwolona ścieżka w paczce capture: '{raw}'.")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Niedozwolony segment ścieżki w paczce capture: '{raw}'.")
    norm = posixpath.normpath(raw)
    if norm != raw:
        raise ValueError(f"Ścieżka w paczce capture musi być znormalizowana: '{raw}'.")
    return norm


def _require_finite_pos(value: float) -> float:
    _reject_bool(value)
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"Wymagana dodatnia liczba skończona (podano {value!r}).")
    return float(value)


def _require_finite_non_neg(value: float) -> float:
    _reject_bool(value)
    if not math.isfinite(value) or value < 0.0:
        raise ValueError(f"Wymagana nieujemna liczba skończona (podano {value!r}).")
    return float(value)


def _require_finite(value: float) -> float:
    _reject_bool(value)
    if not math.isfinite(value):
        raise ValueError(f"Wymagana liczba skończona (podano {value!r}).")
    return float(value)


def _validate_non_neg_int(value: int) -> int:
    _reject_bool(value)
    if not isinstance(value, int) or value < 0:
        raise ValueError(f"Wymagana nieujemna liczba całkowita (podano {value!r}).")
    return value


def _validate_orientation(value: int) -> int:
    _reject_bool(value)
    if value not in (-1, 1):
        raise ValueError(f"Orientacja trójkąta musi wynosić -1 lub 1 (podano {value!r}).")
    return value


SafeCaptureId = Annotated[str, BeforeValidator(_validate_safe_id)]
ArchiveRelPath = Annotated[str, BeforeValidator(_validate_archive_rel_path)]
StrictPosFloat = Annotated[float, BeforeValidator(_require_finite_pos)]
StrictNonNegFloat = Annotated[float, BeforeValidator(_require_finite_non_neg)]
StrictFiniteFloat = Annotated[float, BeforeValidator(_require_finite)]
StrictNonNegInt = Annotated[int, BeforeValidator(_validate_non_neg_int)]
StrictOrientation = Annotated[int, BeforeValidator(_validate_orientation)]


class StrictPoint2D(Point2D):
    """Strict 2D point rejecting bool/NaN/Inf in capture inputs (accepts Point2D instances)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    x: StrictFiniteFloat
    y: StrictFiniteFloat

    @model_validator(mode="before")
    @classmethod
    def _coerce_point2d(cls, value: Any) -> Any:
        if isinstance(value, Point2D) and not isinstance(value, cls):
            return {"x": value.x, "y": value.y}
        return value


class StrictPointUV(BaseModel):
    """Strict 2D underlay point rejecting bool/NaN/Inf (accepts PointUV instances)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    u: StrictFiniteFloat
    v: StrictFiniteFloat

    @model_validator(mode="before")
    @classmethod
    def _coerce_point_uv(cls, value: Any) -> Any:
        if isinstance(value, BaseModel) and not isinstance(value, cls):
            return value.model_dump()
        return value


class StrictDiagonalMeasurement(DiagonalMeasurement):
    """Strict diagonal spec rejecting bool vertex indices and NaN/Inf/non-positive lengths."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    from_vertex_index: StrictNonNegInt
    to_vertex_index: StrictNonNegInt
    length_m: StrictPosFloat = Field(le=500.0)

    @model_validator(mode="before")
    @classmethod
    def _coerce_diagonal(cls, value: Any) -> Any:
        if isinstance(value, DiagonalMeasurement) and not isinstance(value, cls):
            return {
                "from_vertex_index": value.from_vertex_index,
                "to_vertex_index": value.to_vertex_index,
                "length_m": value.length_m,
            }
        return value


class StrictControlMeasurement(ControlMeasurement):
    """Strict control measurement rejecting bool/NaN/Inf nested values."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    point_a: StrictPointUV  # type: ignore[assignment]
    point_b: StrictPointUV  # type: ignore[assignment]
    expected_distance_m: StrictPosFloat = Field(le=500.0)

    @model_validator(mode="before")
    @classmethod
    def _coerce_control(cls, value: Any) -> Any:
        if isinstance(value, ControlMeasurement) and not isinstance(value, cls):
            return value.model_dump()
        return value

CaptureRoomMode = Literal["rectangle", "triangulation", "arcore_corners"]
BleProfileName = Literal["generic_ascii", "leica_disto_float32_le", "bosch_mt_float32_le"]
StitchAlignment = Literal["collinear_opposite"]


class MobileCaptureError(ValueError):
    """Raised on invalid capture bundles or stitching failures."""


class DeviceMetadata(BaseModel):
    """Informational metadata about the capture device (no PII required)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    platform: Literal["android", "desktop_manual", "other"] = "android"
    device_model: str | None = Field(default=None, max_length=120)
    app_version: str | None = Field(default=None, max_length=40)
    arcore_available: bool | None = None
    has_lidar: bool = False
    rangefinder_model: str | None = Field(default=None, max_length=120)
    rangefinder_has_bluetooth: bool = False


class BleRangefinderReading(BaseModel):
    """Decoded single distance measurement from a Bluetooth rangefinder (with raw hex trace)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    profile: BleProfileName
    distance_m: StrictPosFloat = Field(le=500.0)
    unit_detected: Literal["m", "cm", "mm"]
    raw_hex: NonBlankStr = Field(max_length=256)
    warnings_pl: tuple[str, ...] = ()


class CapturedOpeningInput(BaseModel):
    """Door, window, or passage placed along a captured room segment."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    opening_id: SafeCaptureId
    opening_type: OpeningType = OpeningType.DOOR
    segment_index: StrictNonNegInt
    distance_from_start_m: StrictNonNegFloat = Field(le=500.0)
    width_m: StrictPosFloat = Field(le=50.0)
    height_m: StrictPosFloat | None = Field(default=None, le=20.0)
    sill_height_m: StrictNonNegFloat | None = Field(default=None, le=20.0)
    note: str | None = Field(default=None, max_length=500)


class CapturedRoomInput(BaseModel):
    """One room captured via manual rangefinder, rectangle dimensions, or optional ARCore corners."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    room_id: SafeCaptureId
    room_name: NonBlankStr = Field(max_length=120)
    mode: CaptureRoomMode
    # rectangle mode
    width_m: StrictPosFloat | None = Field(default=None, le=500.0)
    length_m: StrictPosFloat | None = Field(default=None, le=500.0)
    # triangulation mode (non-90° tenement rooms from laser sides + diagonals)
    side_lengths_m: tuple[StrictPosFloat, ...] = ()
    diagonals: tuple[StrictDiagonalMeasurement, ...] = ()
    triangle_orientations: tuple[StrictOrientation, ...] | None = None
    check_tolerance_m: StrictFiniteFloat = Field(default=0.01, ge=0.0, le=0.1)
    # optional ARCore corner-picking mode (2D floor projection in meters)
    corners_m: tuple[StrictPoint2D, ...] = ()
    # common optional metadata (missing stays None)
    height_m: StrictPosFloat | None = Field(default=None, le=50.0)
    source: MeasurementSource = MeasurementSource.LASER_MEASUREMENT
    openings: tuple[CapturedOpeningInput, ...] = ()
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _validate_mode_payload(self) -> CapturedRoomInput:
        if len(self.openings) > MAX_CAPTURE_OPENINGS_PER_ROOM:
            raise ValueError(
                f"Liczba otworów w pokoju nie może przekraczać {MAX_CAPTURE_OPENINGS_PER_ROOM}."
            )
        op_ids: set[str] = set()
        for op in self.openings:
            if op.opening_id in op_ids:
                raise ValueError(
                    f"Zduplikowane opening_id '{op.opening_id}' w pokoju '{self.room_id}'."
                )
            op_ids.add(op.opening_id)
        if self.mode == "rectangle":
            if self.width_m is None or self.length_m is None:
                raise ValueError("Tryb 'rectangle' wymaga pól width_m oraz length_m.")
        elif self.mode == "triangulation":
            if len(self.side_lengths_m) < 3:
                raise ValueError("Tryb 'triangulation' wymaga co najmniej 3 boków.")
            if len(self.side_lengths_m) > MAX_CAPTURE_VERTICES_PER_ROOM:
                raise ValueError(
                    f"Liczba boków nie może przekraczać {MAX_CAPTURE_VERTICES_PER_ROOM}."
                )
        elif self.mode == "arcore_corners":
            if len(self.corners_m) < 3:
                raise ValueError("Tryb 'arcore_corners' wymaga co najmniej 3 narożników.")
            if len(self.corners_m) > MAX_CAPTURE_VERTICES_PER_ROOM:
                raise ValueError(
                    f"Liczba narożników nie może przekraczać {MAX_CAPTURE_VERTICES_PER_ROOM}."
                )
        return self


class RoomStitchLink(BaseModel):
    """Explicit topological constraint joining two room segments side-by-side (SE(2) rigid)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    link_id: SafeCaptureId
    from_room_id: SafeCaptureId
    from_segment_index: StrictNonNegInt
    to_room_id: SafeCaptureId
    to_segment_index: StrictNonNegInt
    offset_along_m: StrictFiniteFloat = Field(default=0.0, ge=-500.0, le=500.0)
    wall_thickness_m: StrictPosFloat | None = Field(default=None, le=3.0)
    alignment: StitchAlignment = "collinear_opposite"
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_distinct_rooms(self) -> RoomStitchLink:
        if self.from_room_id == self.to_room_id:
            raise ValueError("Połączenie między pokojami musi wskazywać dwa różne pomieszczenia.")
        return self


class CapturedPhotoRef(BaseModel):
    """Metadata entry for a photo packaged inside ``photos/`` of a ``.s2p-capture.zip`` bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    archive_path: ArchiveRelPath
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    element_kind: Literal["general", "room", "wall", "opening", "segment"] = "general"
    element_id: str | None = Field(default=None, max_length=120)
    caption: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_element_link(self) -> CapturedPhotoRef:
        if self.element_kind != "general" and (self.element_id is None or not self.element_id.strip()):
            raise ValueError(
                f"Zdjęcie '{self.archive_path}' z element_kind='{self.element_kind}' wymaga element_id."
            )
        return self


class CapturedRecordingRef(BaseModel):
    """Metadata entry for an optional voice note inside ``recordings/`` of a capture bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    archive_path: ArchiveRelPath
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    note: str | None = Field(default=None, max_length=500)


class MobileCaptureBundle(BaseModel):
    """Self-contained capture bundle exported from Android (or entered manually for stitching)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    project_id: NonBlankStr = Field(max_length=120)
    apartment_name: NonBlankStr = Field(default="Inwentaryzacja mobilna", max_length=160)
    device: DeviceMetadata = Field(default_factory=DeviceMetadata)
    rooms: tuple[CapturedRoomInput, ...]
    stitch_links: tuple[RoomStitchLink, ...] = ()
    control_measurements: tuple[StrictControlMeasurement, ...] = ()
    photos: tuple[CapturedPhotoRef, ...] = ()
    recordings: tuple[CapturedRecordingRef, ...] = ()
    notes: str | None = Field(default=None, max_length=2_000)

    @model_validator(mode="after")
    def _validate_references_and_limits(self) -> MobileCaptureBundle:
        if not self.rooms:
            raise ValueError("Pakiet musi zawierać co najmniej jedno pomieszczenie.")
        if len(self.rooms) > MAX_CAPTURE_ROOMS:
            raise ValueError(f"Maksymalna liczba pomieszczeń w pakiecie: {MAX_CAPTURE_ROOMS}.")
        if len(self.stitch_links) > MAX_CAPTURE_LINKS:
            raise ValueError(f"Maksymalna liczba połączeń w pakiecie: {MAX_CAPTURE_LINKS}.")
        if len(self.photos) > MAX_CAPTURE_PHOTOS:
            raise ValueError(f"Maksymalna liczba zdjęć w pakiecie: {MAX_CAPTURE_PHOTOS}.")
        if len(self.recordings) > MAX_CAPTURE_RECORDINGS:
            raise ValueError(f"Maksymalna liczba nagrań w pakiecie: {MAX_CAPTURE_RECORDINGS}.")
        if len(self.control_measurements) > MAX_CAPTURE_CONTROLS:
            raise ValueError(f"Maksymalna liczba pomiarów kontrolnych: {MAX_CAPTURE_CONTROLS}.")

        room_ids: set[str] = set()
        for r in self.rooms:
            if r.room_id in room_ids:
                raise ValueError(f"Zduplikowane room_id: '{r.room_id}'.")
            room_ids.add(r.room_id)

        link_ids: set[str] = set()
        for lk in self.stitch_links:
            if lk.link_id in link_ids:
                raise ValueError(f"Zduplikowane link_id: '{lk.link_id}'.")
            link_ids.add(lk.link_id)
            if lk.from_room_id not in room_ids:
                raise ValueError(f"Połączenie '{lk.link_id}' odwołuje się do nieznanego pokoju '{lk.from_room_id}'.")
            if lk.to_room_id not in room_ids:
                raise ValueError(f"Połączenie '{lk.link_id}' odwołuje się do nieznanego pokoju '{lk.to_room_id}'.")

        seen_paths: set[str] = set()
        for ref in (*self.photos, *self.recordings):
            low = ref.archive_path.lower()
            if low in seen_paths:
                raise ValueError(f"Zduplikowana ścieżka zasobu w pakiecie: '{ref.archive_path}'.")
            seen_paths.add(low)
        return self
