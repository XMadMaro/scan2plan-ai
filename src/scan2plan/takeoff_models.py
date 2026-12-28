"""Pydantic v2 contracts for Quantity Takeoff (v0.9 – TASK 009A).

Design guarantees:
- Keeps ``Apartment`` (schema 1.0–1.2) untouched; finishes, waste rates, and deduction rules live
  in a separate versioned ``TakeoffProfile`` sidecar.
- Default ``waste_pct`` is ``0.0`` (pure geometry); one-click preset ``PRESET_TYPICAL_WASTE``
  provides typical Polish construction allowances (+10% tiles/baseboards, +7% flooring, +5% paint/plaster).
- Zero unit prices in data models (pure quantity takeoff).
- Missing dimensions stay ``None`` (never coerced to ``0.0``).
- All numeric inputs reject ``bool``, ``NaN``, and ``Inf``.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from scan2plan.diff_engine import StructuralWarning
from scan2plan.dxf_export import DRAFT_NOTICE
from scan2plan.models import ApartmentState, NonBlankStr, StructuralType
from scan2plan.scene import _reject_bool

TAKEOFF_SCHEMA_VERSION: str = "1.0"

FLAT_CEILING_NOTE_PL: str = "Sufit płaski (model 2.5D bez skosów i podciągów)."
HEIGHT_NORM_NOTE_PL: str = (
    "Wskaźnik redukcji wysokości ma charakter wyłącznie informacyjny (model 2.5D przyjmuje płaski "
    "strop bez skosów; nie zastępuje formalnego obliczenia wg PN-ISO 9836 / PN-70/B-02365)."
)
STRUCTURAL_TAKEOFF_DISCLAIMER_PL: str = (
    "Typ konstrukcyjny 'unknown' nie oznacza ściany działowej – przed wyburzeniem lub wykuciem "
    "wymagana jest ocena uprawnionego specjalisty."
)

FloorFinishKind = Literal["none", "panels", "parquet", "tiles", "screed", "carpet", "other"]
WallFinishKind = Literal["none", "paint", "plaster", "tiles", "wallpaper", "other"]
CeilingFinishKind = Literal["none", "paint", "plaster", "suspended_flat", "other"]
OpeningDeductionMode = Literal["exact_net", "knr_threshold"]
TakeoffWarningSeverity = Literal["INFO", "WARNING", "CRITICAL"]
MaterialCategory = Literal[
    "flooring",
    "floor_tiles",
    "ceiling",
    "wall_plaster",
    "wall_paint",
    "wall_tiles",
    "baseboard",
    "demolition_wall",
    "new_wall",
    "bricked_up_opening",
    "pierced_opening",
]
MaterialUnit = Literal["m2", "m", "m3", "pcs"]

StrictFloat = Annotated[float, BeforeValidator(_reject_bool)]
StrictInt = Annotated[int, BeforeValidator(_reject_bool)]
StrictOptFloat = Annotated[float | None, BeforeValidator(_reject_bool)]
WastePct = Annotated[float, BeforeValidator(_reject_bool), Field(ge=0.0, le=100.0)]

MAX_PROFILE_NAME_CHARS: int = 160
MAX_TAKEOFF_NOTES_CHARS: int = 2_000
DEFAULT_KNR_THRESHOLD_M2: float = 1.0


class TakeoffError(ValueError):
    """Raised when quantity takeoff input or profile data is invalid."""


class WasteRates(BaseModel):
    """Material waste allowances in percent ``[0, 100]``. Default is strictly ``0.0``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    tiles_pct: WastePct = 0.0
    flooring_pct: WastePct = 0.0
    baseboards_pct: WastePct = 0.0
    paint_pct: WastePct = 0.0
    plaster_pct: WastePct = 0.0
    ceiling_pct: WastePct = 0.0


PRESET_TYPICAL_WASTE = WasteRates(
    tiles_pct=10.0,
    flooring_pct=7.0,
    baseboards_pct=10.0,
    paint_pct=5.0,
    plaster_pct=5.0,
    ceiling_pct=5.0,
)


class RoomFinishSpec(BaseModel):
    """Finish assignment for one room (never alters ``Apartment`` geometry)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    room_id: NonBlankStr
    floor_finish: FloorFinishKind = "none"
    wall_finish: WallFinishKind = "paint"
    ceiling_finish: CeilingFinishKind = "paint"
    include_plaster: bool = True
    include_baseboard: bool = True
    tile_height_m: StrictOptFloat = Field(default=None, gt=0.0, le=20.0)
    notes: str | None = Field(default=None, max_length=MAX_TAKEOFF_NOTES_CHARS)


class TakeoffProfile(BaseModel):
    """Versioned takeoff rules and per-room finish overrides (pure geometry by default)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    profile_name: NonBlankStr = Field(
        default="Domyślny (geometria netto, zapas 0%)",
        max_length=MAX_PROFILE_NAME_CHARS,
    )
    waste_rates: WasteRates = Field(default_factory=WasteRates)
    opening_deduction_mode: OpeningDeductionMode = "exact_net"
    deduction_threshold_m2: StrictFloat = Field(default=DEFAULT_KNR_THRESHOLD_M2, gt=0.0, le=50.0)
    paint_above_tiles: bool = True
    include_ceiling_paint: bool = True
    include_default_plaster: bool = True
    include_default_baseboard: bool = True
    room_finishes: tuple[RoomFinishSpec, ...] = ()
    notes: str | None = Field(default=None, max_length=MAX_TAKEOFF_NOTES_CHARS)

    @model_validator(mode="after")
    def _check_unique_rooms(self) -> TakeoffProfile:
        seen: set[str] = set()
        for spec in self.room_finishes:
            if spec.room_id in seen:
                raise ValueError(f"Duplikat przypisania wykończeń dla pomieszczenia '{spec.room_id}'.")
            seen.add(spec.room_id)
        return self


class QuantityValue(BaseModel):
    """Net geometry quantity paired with waste allowance percentage and gross order quantity."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    net: StrictOptFloat = Field(default=None, ge=0.0)
    waste_pct: WastePct = 0.0
    gross: StrictOptFloat = Field(default=None, ge=0.0)

    @model_validator(mode="after")
    def _check_consistency(self) -> QuantityValue:
        if (self.net is None) != (self.gross is None):
            raise ValueError("Pola 'net' i 'gross' muszą być jednocześnie określone albo jednocześnie None.")
        if self.net is not None and self.gross is not None:
            expected = self.net * (1.0 + self.waste_pct / 100.0)
            if not math.isclose(self.gross, expected, rel_tol=1e-9, abs_tol=1e-9):
                raise ValueError(
                    f"Pole 'gross' ({self.gross}) nie odpowiada 'net * (1 + waste_pct/100)' ({expected})."
                )
        return self

    @classmethod
    def from_net(cls, net: float | None, waste_pct: float = 0.0) -> QuantityValue:
        if net is None:
            return cls(net=None, waste_pct=waste_pct, gross=None)
        safe_net = 0.0 if abs(net) <= 1e-12 else net
        if safe_net < 0.0:
            raise TakeoffError(f"Ilość przedmiarowa netto nie może być ujemna: {net}")
        return cls(
            net=safe_net,
            waste_pct=waste_pct,
            gross=safe_net * (1.0 + waste_pct / 100.0),
        )


class TakeoffWarning(BaseModel):
    """Structured Polish warning describing missing inputs or assumptions in takeoff results."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    code: NonBlankStr
    severity: TakeoffWarningSeverity
    message_pl: NonBlankStr
    affected_element_id: str | None = None


class NormAreaIndicators(BaseModel):
    """Informational flat-ceiling height reduction indicators (2.5D model, no sloped roofs)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    pn_70_b_02365_factor: StrictOptFloat = Field(default=None, ge=0.0, le=1.0)
    pn_70_b_02365_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    pn_iso_9836_factor: StrictOptFloat = Field(default=None, ge=0.0, le=1.0)
    pn_iso_9836_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    note_pl: str = HEIGHT_NORM_NOTE_PL


class RoomTakeoff(BaseModel):
    """Deterministic quantity breakdown for a single room."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    room_id: NonBlankStr
    room_name: NonBlankStr
    finish: RoomFinishSpec
    floor_area_m2: StrictFloat = Field(ge=0.0)
    ceiling_area_flat_m2: StrictFloat = Field(ge=0.0)
    perimeter_m: StrictFloat = Field(ge=0.0)
    height_m: StrictOptFloat = Field(default=None, gt=0.0)
    volume_m3: StrictOptFloat = Field(default=None, ge=0.0)
    gross_wall_surface_m2: StrictOptFloat = Field(default=None, ge=0.0)
    openings_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    net_wall_surface_m2: StrictOptFloat = Field(default=None, ge=0.0)
    opening_count: StrictInt = Field(default=0, ge=0)
    plaster_deduction_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    plaster_wall_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    paint_wall_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    tile_wall_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    baseboard_length_m: StrictOptFloat = Field(default=None, ge=0.0)
    floor_tiles_area_m2: StrictFloat = Field(default=0.0, ge=0.0)
    flooring_area_m2: StrictFloat = Field(default=0.0, ge=0.0)
    ceiling_paint_area_m2: StrictFloat = Field(default=0.0, ge=0.0)
    norm_indicators: NormAreaIndicators
    warnings: tuple[TakeoffWarning, ...] = ()


class MaterialSummaryLine(BaseModel):
    """Aggregated material / work quantity row with explicit net / waste % / gross."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    line_id: NonBlankStr
    category: MaterialCategory
    label_pl: NonBlankStr
    unit: MaterialUnit
    quantity: QuantityValue
    is_complete: bool
    missing_room_ids: tuple[str, ...] = ()
    note_pl: str | None = None


class DemolitionTakeoffItem(BaseModel):
    """Demolition, new-build, bricked-up, or pierced item derived from ``ApartmentDiff``."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    diff_id: NonBlankStr
    element_kind: Literal["wall", "opening"]
    change_kind: NonBlankStr
    baseline_id: str | None = None
    target_id: str | None = None
    structural_type: StructuralType
    length_m: StrictOptFloat = Field(default=None, ge=0.0)
    thickness_m: StrictOptFloat = Field(default=None, ge=0.0)
    height_m: StrictOptFloat = Field(default=None, gt=0.0)
    area_footprint_m2: StrictOptFloat = Field(default=None, ge=0.0)
    area_elevation_m2: StrictOptFloat = Field(default=None, ge=0.0)
    volume_m3: StrictOptFloat = Field(default=None, ge=0.0)
    warning_codes: tuple[str, ...] = ()
    warning_severity: TakeoffWarningSeverity | None = None


class TakeoffReport(BaseModel):
    """Complete deterministic quantity takeoff report (pure quantities, zero unit prices)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["1.0"] = "1.0"
    project_id: NonBlankStr
    project_name: NonBlankStr
    state: ApartmentState
    profile: TakeoffProfile
    draft_notice: str = DRAFT_NOTICE
    flat_ceiling_note_pl: str = FLAT_CEILING_NOTE_PL
    height_norm_note_pl: str = HEIGHT_NORM_NOTE_PL
    structural_disclaimer_pl: str = STRUCTURAL_TAKEOFF_DISCLAIMER_PL
    has_diff: bool = False
    baseline_project_id: str | None = None
    room_count: StrictInt = Field(ge=0)
    total_floor_area_m2: StrictFloat = Field(ge=0.0)
    total_ceiling_area_flat_m2: StrictFloat = Field(ge=0.0)
    total_volume_m3: StrictOptFloat = Field(default=None, ge=0.0)
    total_gross_wall_surface_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_openings_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_net_wall_surface_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_plaster_wall_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_paint_wall_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_wall_tiles_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_floor_tiles_area_m2: StrictFloat = Field(default=0.0, ge=0.0)
    total_flooring_area_m2: StrictFloat = Field(default=0.0, ge=0.0)
    total_ceiling_paint_area_m2: StrictFloat = Field(default=0.0, ge=0.0)
    total_baseboard_length_m: StrictOptFloat = Field(default=None, ge=0.0)
    total_pn_70_b_02365_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_pn_iso_9836_area_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_demolished_wall_length_m: StrictOptFloat = Field(default=None, ge=0.0)
    total_demolished_wall_area_footprint_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_demolished_wall_volume_m3: StrictOptFloat = Field(default=None, ge=0.0)
    total_added_wall_length_m: StrictOptFloat = Field(default=None, ge=0.0)
    total_added_wall_area_footprint_m2: StrictOptFloat = Field(default=None, ge=0.0)
    total_added_wall_volume_m3: StrictOptFloat = Field(default=None, ge=0.0)
    rooms: tuple[RoomTakeoff, ...]
    materials: tuple[MaterialSummaryLine, ...]
    demolition_and_new: tuple[DemolitionTakeoffItem, ...] = ()
    warnings: tuple[TakeoffWarning, ...] = ()
    structural_warnings: tuple[StructuralWarning, ...] = ()
