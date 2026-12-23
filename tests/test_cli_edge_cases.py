"""CLI error paths, run in-process: exit code, Polish message, and no partial output files."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from scan2plan import cli
from scan2plan.geometry import GeometryError

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
RECT = str(EXAMPLES_DIR / "apartment_rectangle.json")
MULTI = str(EXAMPLES_DIR / "apartment_multi_room.json")
INVALID = str(EXAMPLES_DIR / "apartment_invalid.json")


def _names(path: Path) -> set[str]:
    return {item.name for item in path.iterdir()}


def _write(path: Path, payload: Any) -> str:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


@pytest.fixture
def underlay(tmp_path: Path) -> Path:
    image = tmp_path / "plan.png"
    Image.new("RGB", (800, 600), "white").save(image)
    out = tmp_path / "underlay.json"
    assert cli.main(["import-underlay", str(image), "-o", str(out)]) == 0
    return out


@pytest.mark.parametrize("scale", ["1:75", "abc", "0"])
def test_unsupported_scale_is_a_usage_error(tmp_path: Path, scale: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["export", RECT, "-o", str(tmp_path / "out"), "--scale", scale])
    assert exc.value.code == 2 and "1:100" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_export_preview_scale_with_separate_report(tmp_path: Path) -> None:
    out, report = tmp_path / "out", tmp_path / "report.json"
    assert cli.main(["export", RECT, "-o", str(out), "--scale", "preview", "--report", str(report)]) == 0
    assert {"inventory.dxf", "inventory.pdf", "inventory.svg"} <= _names(out)
    assert json.loads(report.read_text(encoding="utf-8"))["is_valid"] is True


def test_invalid_export_keeps_previous_files_and_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"
    assert cli.main(["export", RECT, "-o", str(out)]) == 0
    before = {name: (out / name).read_bytes() for name in _names(out)}
    assert cli.main(["export", INVALID, "-o", str(out)]) == 1
    assert "Zachowano istniejące pliki" in capsys.readouterr().err
    assert {name: (out / name).read_bytes() for name in _names(out)} == before


def test_inspect_single_room_with_openings_and_geometry_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = json.loads(Path(RECT).read_text(encoding="utf-8"))
    segment = data["boundary_segments"][0]
    data["schema_version"] = "1.1"
    data["openings"] = [
        {
            "id": "door",
            "opening_type": "door",
            "segment_id": segment["id"],
            "reference_vertex_id": segment["start_vertex_id"],
            "distance_from_ref_m": 0.5,
            "width_m": 1.0,
            "height_m": 2.0,
            "source": "manual_measurement",
            "status": "measured",
        }
    ]
    path = _write(tmp_path / "with_door.json", data)
    assert cli.main(["inspect", path]) == 0
    out = capsys.readouterr().out
    # 14 m perimeter * 2.8 m = 39.2 m2 gross, minus the 2 m2 door.
    assert "Powierzchnia otworów (1): 2,00 m²" in out and "Powierzchnia ścian netto: 37,20 m²" in out

    def broken(_: object) -> None:
        raise GeometryError("test")

    monkeypatch.setattr(cli, "calculate_apartment_metrics", broken)
    assert cli.main(["inspect", RECT]) == 1
    assert "Błąd obliczeń geometrycznych" in capsys.readouterr().err


def test_triangulate_errors_leave_no_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out" / "apartment.json"
    assert cli.main(["triangulate", str(tmp_path / "missing.json"), "-o", str(out)]) == 1
    assert "Nie znaleziono pliku pomiarów" in capsys.readouterr().err

    data = json.loads((EXAMPLES_DIR / "measurements_kamienica.json").read_text(encoding="utf-8"))
    data["diagonals"][1]["length_m"] += 0.05
    assert cli.main(["triangulate", _write(tmp_path / "off.json", data), "-o", str(out)]) == 1
    assert "50.00 mm" in capsys.readouterr().err
    assert not out.exists()


def test_triangulate_reports_ambiguous_shape(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # With one diagonal, the short triangle may point outwards (convex) or inwards (concave).
    data = json.loads((EXAMPLES_DIR / "measurements_kamienica.json").read_text(encoding="utf-8"))
    data["side_lengths_m"] = [4.0, 4.0, 2.0, 2.0]
    data["diagonals"] = [{"from_vertex_index": 0, "to_vertex_index": 2, "length_m": 3.0}]
    out = tmp_path / "apartment.json"
    assert cli.main(["triangulate", _write(tmp_path / "one.json", data), "-o", str(out)]) == 0
    assert "istnieje 2 możliwych rozwiązań" in capsys.readouterr().out
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert {segment["status"] for segment in saved["boundary_segments"]} == {"unverified"}


def test_import_underlay_errors(tmp_path: Path, underlay: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = _names(tmp_path)
    image, out = str(tmp_path / "plan.png"), str(tmp_path / "new.json")
    assert cli.main(["import-underlay", str(tmp_path / "missing.png"), "-o", out]) == 1
    assert cli.main(["import-underlay", image, "-o", out, "--render-png", str(tmp_path)]) == 1
    assert "jest katalogiem" in capsys.readouterr().err
    assert _names(tmp_path) == before


def test_import_underlay_with_rendered_png(tmp_path: Path, underlay: Path, capsys: pytest.CaptureFixture[str]) -> None:
    render = tmp_path / "render.png"
    out = tmp_path / "new.json"
    assert cli.main(["import-underlay", str(tmp_path / "plan.png"), "-o", str(out), "--render-png", str(render)]) == 0
    assert "obraz podkładu" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8"))["render_image_path"] == str(render)
    with Image.open(render) as image:
        assert image.size == (800, 600)


def test_calibrate_errors_and_anisotropy_warning(
    tmp_path: Path, underlay: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "calibrated.json"
    zero = {"point_a": {"u": 0, "v": 0}, "point_b": {"u": 0, "v": 0}, "known_distance_m": 4.0}
    assert cli.main(["calibrate", str(underlay), _write(tmp_path / "zero.json", zero), "-o", str(out)]) == 1
    assert "Błąd kalibracji podkładu" in capsys.readouterr().err and not out.exists()

    # The scan is stretched: 100 px/m horizontally, 110 px/m vertically.
    stretched = {
        "point_a": {"u": 0, "v": 500},
        "point_b": {"u": 400, "v": 500},
        "known_distance_m": 4.0,
        "control_measurements": [
            {"id": "h", "point_a": {"u": 0, "v": 0}, "point_b": {"u": 400, "v": 0}, "expected_distance_m": 4.0},
            {"id": "v", "point_a": {"u": 0, "v": 0}, "point_b": {"u": 0, "v": 440}, "expected_distance_m": 4.0},
        ],
    }
    cli.main(["calibrate", str(underlay), _write(tmp_path / "s.json", stretched), "-o", str(out)])
    captured = capsys.readouterr()
    assert "anizotrop" in (captured.out + captured.err).lower()
    calibration = json.loads(out.read_text(encoding="utf-8"))["calibration"]
    assert calibration["status"] == "unverified" and calibration["anisotropy_suspected"] is True


def test_vectorize_errors(tmp_path: Path, underlay: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "apartment.json"
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert cli.main(["vectorize", str(broken), "-o", str(out)]) == 1
    assert "Błąd wektoryzacji podkładu" in capsys.readouterr().err and not out.exists()


# ---------------------------------------------------------------------------
# serve
# ---------------------------------------------------------------------------

def test_serve_refuses_bad_arguments(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = str(tmp_path)
    for args, message in (
        (["--workspace", workspace, "--host", "0.0.0.0"], "BŁĄD BEZPIECZEŃSTWA"),
        (["--workspace", workspace, "--port", "70000"], "numer portu"),
        (["--workspace", str(tmp_path / "missing")], "--workspace"),
        (["--workspace", workspace, "--frontend-dist", str(tmp_path / "missing")], "--frontend-dist"),
    ):
        assert cli.main(["serve", *args]) == 1
        assert message in capsys.readouterr().err


@pytest.mark.parametrize(("host", "shown"), [("127.0.0.1", "http://127.0.0.1:8123"), ("::1", "http://[::1]:8123")])
def test_serve_binds_only_the_requested_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], host: str, shown: str
) -> None:
    import uvicorn

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    shutil.copy2(RECT, tmp_path / "rect.json")
    assert cli.main(["serve", "--workspace", str(tmp_path), "--host", host, "--port", "8123"]) == 0
    assert [(call["host"], call["port"]) for call in calls] == [(host, 8123)]
    assert shown in capsys.readouterr().out
