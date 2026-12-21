"""End-to-end CLI tests for import-underlay, calibrate, and vectorize (v0.3)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scan2plan", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_underlay_pipeline_import_calibrate_vectorize_export(tmp_path: Path) -> None:
    png_path = tmp_path / "archival.png"
    im = Image.new("RGB", (800, 600), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([100, 200, 500, 500], outline=(0, 0, 0), width=2)
    im.save(png_path)

    und_json = tmp_path / "underlay.json"
    res_imp = _run_cli("import-underlay", str(png_path), "--output", str(und_json))
    assert res_imp.returncode == 0, res_imp.stderr
    assert und_json.is_file()

    cal_input = tmp_path / "cal_in.json"
    cal_input.write_text(
        json.dumps(
            {
                "point_a": {"u": 100, "v": 500},
                "point_b": {"u": 500, "v": 500},
                "known_distance_m": 4.0,
                "tolerance_m": 0.02,
                "control_measurements": [
                    {
                        "id": "c1",
                        "point_a": {"u": 100, "v": 500},
                        "point_b": {"u": 100, "v": 200},
                        "expected_distance_m": 3.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cal_json = tmp_path / "underlay_cal.json"
    res_cal = _run_cli("calibrate", str(und_json), str(cal_input), "--output", str(cal_json))
    assert res_cal.returncode == 0, res_cal.stderr
    assert "cross_checked" in res_cal.stdout.lower() or "zweryfikowano krzyżowo" in res_cal.stdout.lower()

    vec_spec = tmp_path / "vec_spec.json"
    vec_spec.write_text(
        json.dumps(
            {
                "project_id": "CLI-ARCH-01",
                "name": "Mieszkanie z podkładu CLI",
                "underlay_path": str(cal_json),
                "vertices": [
                    {"id": "v1", "u": 100, "v": 500},
                    {"id": "v2", "u": 500, "v": 500},
                    {"id": "v3", "u": 500, "v": 200},
                    {"id": "v4", "u": 100, "v": 200},
                ],
                "boundary_segments": [
                    {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2"},
                    {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3"},
                    {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4"},
                    {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1"},
                ],
                "rooms": [
                    {"id": "r1", "name": "Pokój", "vertex_ids": ["v1", "v2", "v3", "v4"]}
                ],
            }
        ),
        encoding="utf-8",
    )
    apt_json = tmp_path / "apartment_archival.json"
    overlay_svg = tmp_path / "overlay.svg"
    res_vec = _run_cli(
        "vectorize",
        str(vec_spec),
        "--output",
        str(apt_json),
        "--overlay-svg",
        str(overlay_svg),
    )
    assert res_vec.returncode == 0, res_vec.stderr
    assert apt_json.is_file()
    assert overlay_svg.is_file()

    # Full downstream compatibility: validate -> inspect -> export
    assert _run_cli("validate", str(apt_json)).returncode == 0
    res_insp = _run_cli("inspect", str(apt_json))
    assert res_insp.returncode == 0, res_insp.stderr
    assert "12,00 m²" in res_insp.stdout

    out_dir = tmp_path / "export_out"
    res_exp = _run_cli("export", str(apt_json), "--output", str(out_dir), "--with-underlay")
    assert res_exp.returncode == 0, res_exp.stderr
    assert (out_dir / "inventory.dxf").is_file()
    assert (out_dir / "inventory.pdf").is_file()
    assert (out_dir / "inventory.svg").is_file()
    assert "layer-underlay" in (out_dir / "inventory.svg").read_text(encoding="utf-8")


def test_cli_vectorize_invalid_geometry_returns_nonzero_and_leaves_no_output(tmp_path: Path) -> None:
    png_path = tmp_path / "archival.png"
    Image.new("RGB", (600, 600), color=(255, 255, 255)).save(png_path)
    und_json = tmp_path / "underlay.json"
    assert _run_cli("import-underlay", str(png_path), "--output", str(und_json)).returncode == 0

    cal_input = tmp_path / "cal_in.json"
    cal_input.write_text(
        json.dumps({"point_a": {"u": 0, "v": 0}, "point_b": {"u": 400, "v": 0}, "known_distance_m": 4.0}),
        encoding="utf-8",
    )
    cal_json = tmp_path / "underlay_cal.json"
    assert _run_cli("calibrate", str(und_json), str(cal_input), "--output", str(cal_json)).returncode == 0

    # Self-intersecting bowtie polygon
    bad_spec = tmp_path / "bad_vec.json"
    bad_spec.write_text(
        json.dumps(
            {
                "project_id": "BAD-VEC",
                "name": "Bowtie",
                "underlay_path": str(cal_json),
                "vertices": [
                    {"id": "v1", "u": 0, "v": 0},
                    {"id": "v2", "u": 400, "v": 400},
                    {"id": "v3", "u": 0, "v": 400},
                    {"id": "v4", "u": 400, "v": 0},
                ],
                "boundary_segments": [
                    {"id": "s1", "start_vertex_id": "v1", "end_vertex_id": "v2"},
                    {"id": "s2", "start_vertex_id": "v2", "end_vertex_id": "v3"},
                    {"id": "s3", "start_vertex_id": "v3", "end_vertex_id": "v4"},
                    {"id": "s4", "start_vertex_id": "v4", "end_vertex_id": "v1"},
                ],
                "rooms": [
                    {"id": "r1", "name": "Bad", "vertex_ids": ["v1", "v2", "v3", "v4"]}
                ],
            }
        ),
        encoding="utf-8",
    )
    out_apt = tmp_path / "should_not_exist.json"
    out_svg = tmp_path / "should_not_exist.svg"
    res = _run_cli("vectorize", str(bad_spec), "--output", str(out_apt), "--overlay-svg", str(out_svg))
    assert res.returncode != 0
    assert not out_apt.exists()
    assert not out_svg.exists()
