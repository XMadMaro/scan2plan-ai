"""CLI tests for ``scan2plan capture`` (v1.2 – TASK 012B)."""

from __future__ import annotations

import json
from pathlib import Path

from scan2plan.capture_io import pack_capture_zip
from scan2plan.cli import main
from scan2plan.mobile_capture_models import (
    CapturedRoomInput,
    MobileCaptureBundle,
    RoomStitchLink,
)


def test_cli_capture_stitch_validate_import_and_parse_ble(tmp_path: Path, capsys) -> None:
    bundle = MobileCaptureBundle(
        project_id="CLI-CAP",
        rooms=(
            CapturedRoomInput(room_id="r1", room_name="Salon", mode="rectangle", width_m=4.0, length_m=3.0),
            CapturedRoomInput(room_id="r2", room_name="Hol", mode="rectangle", width_m=2.0, length_m=3.0),
        ),
        stitch_links=(
            RoomStitchLink(
                link_id="l1",
                from_room_id="r1",
                from_segment_index=1,
                to_room_id="r2",
                to_segment_index=3,
                wall_thickness_m=0.12,
            ),
        ),
    )
    bundle_json = tmp_path / "bundle.json"
    bundle_json.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    bundle_zip = tmp_path / "bundle.s2p-capture.zip"
    pack_capture_zip(bundle, output_path=bundle_zip)

    assert main(["capture", "stitch", str(bundle_json)]) == 0
    stitched = json.loads(capsys.readouterr().out)
    assert stitched["validation"]["is_valid"] is True
    assert len(stitched["apartment"]["rooms"]) == 2

    assert main(["capture", "validate-bundle", str(bundle_zip)]) == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["valid"] is True
    assert val_out["room_count"] == 2

    ws = tmp_path / "ws"
    ws.mkdir()
    assert (
        main(
            [
                "capture",
                "import",
                str(bundle_zip),
                "--workspace",
                str(ws),
                "--target",
                "mob.json",
            ]
        )
        == 0
    )
    assert (ws / "mob.json").is_file()

    capsys.readouterr()
    assert main(["capture", "parse-ble", "--profile", "generic_ascii", "--text", "2850 mm"]) == 0
    ble_out = json.loads(capsys.readouterr().out)
    assert ble_out["distance_m"] == 2.85

    # Error paths return exit code 1 cleanly.
    assert main(["capture", "validate-bundle", str(tmp_path / "missing.zip")]) == 1
    assert main(["capture", "parse-ble", "--profile", "generic_ascii", "--text", "3.45 km"]) == 1
    out_stitched = tmp_path / "stitched.json"
    assert main(["capture", "stitch", str(bundle_json), "--output", str(out_stitched)]) == 0
    assert out_stitched.is_file()
