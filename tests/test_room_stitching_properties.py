"""Property-based tests (Hypothesis) for SE(2) room stitching invariants (v1.2 – TASK 012A)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scan2plan.geometry import calculate_apartment_metrics
from scan2plan.mobile_capture_models import (
    CapturedRoomInput,
    MobileCaptureBundle,
    RoomStitchLink,
)
from scan2plan.room_stitching import stitch_capture_bundle

_dim = st.floats(min_value=1.0, max_value=12.0, allow_nan=False, allow_infinity=False)
_gap = st.floats(min_value=0.05, max_value=0.6, allow_nan=False, allow_infinity=False)
_offset = st.floats(min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False)


@given(w1=_dim, l1=_dim, w2=_dim, l2=_dim, gap=_gap, offset=_offset)
@settings(max_examples=50, deadline=None)
def test_rigid_se2_stitching_preserves_areas_and_prevents_overlap(
    w1: float,
    l1: float,
    w2: float,
    l2: float,
    gap: float,
    offset: float,
) -> None:
    bundle = MobileCaptureBundle(
        project_id="PROP-STITCH",
        rooms=(
            CapturedRoomInput(room_id="r1", room_name="R1", mode="rectangle", width_m=w1, length_m=l1),
            CapturedRoomInput(room_id="r2", room_name="R2", mode="rectangle", width_m=w2, length_m=l2),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="l1",
                from_room_id="r1",
                from_segment_index=1,
                to_room_id="r2",
                to_segment_index=3,
                wall_thickness_m=gap,
                offset_along_m=offset,
            ),
        ),
    )
    apt, diag, report = stitch_capture_bundle(bundle)
    assert report.is_valid
    assert diag.disconnected_room_ids == ()
    metrics = calculate_apartment_metrics(apt)
    assert metrics.total_geometric_floor_area_m2 == pytest.approx(w1 * l1 + w2 * l2, abs=1e-6)
    reloaded = MobileCaptureBundle.model_validate_json(bundle.model_dump_json())
    assert reloaded == bundle
