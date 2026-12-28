"""TASK 008C tests: CLI commands `catalog`, `building`, `unit`, and `context`."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scan2plan", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_cli_catalog_building_unit_and_context_flow(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "m1.json")

    # Building add & list
    rb = _run_cli("building", "add", "--workspace", str(ws), "--id", "b1", "--name", "Kamienica Łódź", "--city", "Łódź")
    assert rb.returncode == 0, rb.stderr
    assert json.loads(rb.stdout)["year_built"] is None

    # Unit add, reindex, link, Polish search
    ru = _run_cli(
        "unit", "add", "--workspace", str(ws), "--building", "b1", "--id", "u1", "--label", "Lokal żółty", "--tags", "parter,stary"
    )
    assert ru.returncode == 0, ru.stderr

    rr = _run_cli("catalog", "reindex", "--workspace", str(ws))
    assert rr.returncode == 0, rr.stderr
    assert json.loads(rr.stdout)["inventory_file_count"] == 1

    assert _run_cli("unit", "link", "m1.json", "u1", "--workspace", str(ws)).returncode == 0

    rs = _run_cli("catalog", "search", "lodz", "--workspace", str(ws))
    assert rs.returncode == 0, rs.stderr
    assert any(item["entity_id"] == "b1" for item in json.loads(rs.stdout)["items"])

    # Context offline import
    gj_file = tmp_path / "parcel.geojson"
    gj_file.write_text(
        json.dumps(
            {
                "type": "Polygon",
                "crs": {"type": "name", "properties": {"name": "EPSG:2180"}},
                "coordinates": [[[637400, 485900], [637420, 485900], [637420, 485920], [637400, 485900]]],
            }
        ),
        encoding="utf-8",
    )
    ri = _run_cli(
        "context", "import", str(gj_file), "--workspace", str(ws), "--owner-kind", "building", "--owner-id", "b1"
    )
    assert ri.returncode == 0, ri.stderr
    ctx = json.loads(ri.stdout)
    assert ctx["verification_status"] == "unverified"
    assert ctx["local_asset_path"].startswith("context/")

    # Online fetch without --allow-network MUST fail cleanly without writing anything!
    rf = _run_cli(
        "context", "fetch-uldk", "--workspace", str(ws), "--owner-kind", "building", "--owner-id", "b1", "--teryt", "146501_1.0001.1/2"
    )
    assert rf.returncode == 1
    assert "allow_network=False" in rf.stderr

    # Backup export & import into fresh workspace
    bk_path = tmp_path / "backup.json"
    assert _run_cli("catalog", "export-backup", "--workspace", str(ws), "-o", str(bk_path)).returncode == 0
    assert bk_path.is_file()
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    imp = _run_cli("catalog", "import-backup", str(bk_path), "--workspace", str(ws2))
    assert imp.returncode == 0, imp.stderr
    assert json.loads(imp.stdout)["building_count"] == 1
    assert json.loads(imp.stdout)["site_context_count"] == 1

    # Delete context & unlink unit
    assert _run_cli("context", "delete", ctx["context_id"], "--workspace", str(ws)).returncode == 0
    assert _run_cli("unit", "unlink", "m1.json", "--workspace", str(ws)).returncode == 0
    assert _run_cli("building", "delete", "b1", "--workspace", str(ws), "--force").returncode == 0


def test_cli_audit_regressions_cleanup_guards_and_corrupt_db(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "m1.json")

    assert _run_cli("building", "add", "--workspace", str(ws), "--id", "b1", "--name", "Budynek").returncode == 0
    assert _run_cli("unit", "add", "--workspace", str(ws), "--building", "b1", "--id", "u1", "--label", "Lokal").returncode == 0

    # Context file attached to building MUST be deleted from disk by `building delete --force`
    gj_file = tmp_path / "parcel.geojson"
    gj_file.write_text(
        json.dumps(
            {
                "type": "Polygon",
                "crs": {"type": "name", "properties": {"name": "EPSG:2180"}},
                "coordinates": [[[637400, 485900], [637420, 485900], [637420, 485920], [637400, 485900]]],
            }
        ),
        encoding="utf-8",
    )
    ri = _run_cli(
        "context", "import", str(gj_file), "--workspace", str(ws), "--owner-kind", "building", "--owner-id", "b1"
    )
    assert ri.returncode == 0, ri.stderr
    asset_path = ws / json.loads(ri.stdout)["local_asset_path"]
    assert asset_path.is_file()

    # unit link blocks reserved directory
    (ws / "dossiers").mkdir(exist_ok=True)
    (ws / "dossiers" / "fake.json").write_text("{}", encoding="utf-8")
    rl = _run_cli("unit", "link", "dossiers/fake.json", "u1", "--workspace", str(ws))
    assert rl.returncode == 1
    assert "katalogu pomocniczego" in rl.stderr

    # search --limit out of bounds fails cleanly
    assert _run_cli("catalog", "search", "budynek", "--workspace", str(ws), "--limit", "500").returncode == 1

    # export-backup to directory fails cleanly
    out_dir = tmp_path / "out_dir"
    out_dir.mkdir()
    assert _run_cli("catalog", "export-backup", "--workspace", str(ws), "-o", str(out_dir)).returncode == 1

    # import-backup symlink rejected
    real_bk = tmp_path / "bk.json"
    assert _run_cli("catalog", "export-backup", "--workspace", str(ws), "-o", str(real_bk)).returncode == 0
    sym_bk = tmp_path / "bk_link.json"
    sym_bk.symlink_to(real_bk)
    r_sym = _run_cli("catalog", "import-backup", str(sym_bk), "--workspace", str(ws))
    assert r_sym.returncode == 1
    assert "link symboliczny" in r_sym.stderr

    # fetch-uldk mutually exclusive --teryt and --xy rejected
    r_mx = _run_cli(
        "context",
        "fetch-uldk",
        "--workspace",
        str(ws),
        "--owner-kind",
        "building",
        "--owner-id",
        "b1",
        "--teryt",
        "146501_1.0001.1/2",
        "--xy",
        "637400",
        "485900",
        "--allow-network",
    )
    assert r_mx.returncode == 1
    assert "wyłącznie jedno" in r_mx.stderr

    # building delete --force removes asset file from disk
    r_del = _run_cli("building", "delete", "b1", "--workspace", str(ws), "--force")
    assert r_del.returncode == 0, r_del.stderr
    assert not asset_path.exists()

    # corrupt SQLite returns clean exit 1 without traceback
    ws_bad = tmp_path / "ws_bad"
    (ws_bad / "catalog").mkdir(parents=True)
    (ws_bad / "catalog" / "scan2plan.sqlite3").write_bytes(b"corrupt sqlite bytes" * 8)
    r_bad = _run_cli("catalog", "stats", "--workspace", str(ws_bad))
    assert r_bad.returncode == 1
    assert "Traceback" not in r_bad.stderr
