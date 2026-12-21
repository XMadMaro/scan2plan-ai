"""Tests for workspace path containment, symlink defense, atomic saves, and external conflict detection (TASK 004B)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scan2plan.validation import load_and_validate_json
from scan2plan.workspace import (
    WorkspaceConflictError,
    WorkspaceNotFoundError,
    WorkspaceSecurityError,
    WorkspaceStore,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _seed_workspace(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy2(EXAMPLES_DIR / "apartment_multi_room.json", ws / "multi.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", ws / "rect.json")
    shutil.copy2(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    shutil.copy2(EXAMPLES_DIR / "measurements_kamienica.json", ws / "not_an_apartment.json")
    (outside / "secret.json").write_text('{"secret": true}\n', encoding="utf-8")
    (outside / "secret.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return ws, outside


def test_workspace_list_and_read_filters_non_apartments_and_blocks_escapes(tmp_path: Path) -> None:
    ws, outside = _seed_workspace(tmp_path)
    # Symlink inside workspace pointing outside
    (ws / "escape.json").symlink_to(outside / "secret.json")
    (ws / "escape_dir").symlink_to(outside)

    store = WorkspaceStore(ws)
    projects = store.list_projects()
    rel_paths = {p.relative_path for p in projects}
    assert rel_paths == {"multi.json", "rect.json", "invalid.json"}
    by_path = {p.relative_path: p for p in projects}
    assert by_path["multi.json"].is_valid_apartment is True
    assert by_path["invalid.json"].is_valid_apartment is False

    # Path traversal, absolute paths, external URLs, and symlinks outside workspace MUST be blocked
    for bad in (
        "../outside/secret.json",
        "/etc/passwd",
        str(outside / "secret.json"),
        "http://example.com/plan.json",
        "https://example.com/plan.json",
        "file:///etc/passwd",
        "escape.json",
        "escape_dir/secret.json",
        "bad\x00.json",
    ):
        with pytest.raises(WorkspaceSecurityError):
            store.resolve_workspace_path(bad, require_json=True)


def test_workspace_atomic_save_overwrite_protection_and_external_conflict(tmp_path: Path) -> None:
    ws, outside = _seed_workspace(tmp_path)
    store = WorkspaceStore(ws)

    path, apt, sha = store.read_apartment("rect.json")
    assert path == (ws / "rect.json").resolve()
    assert store.check_external_change(path, sha) is False

    # Create-only refuses overwriting existing file without allow_overwrite=True
    with pytest.raises(WorkspaceConflictError) as exc_exists:
        store.write_apartment_atomic("multi.json", apt, create_only=True, allow_overwrite=False)
    assert exc_exists.value.code == "FILE_ALREADY_EXISTS"

    # External disk edit triggers EXTERNAL_FILE_CONFLICT unless force_external_conflict=True
    mutated = apt.model_copy(update={"name": "Zmienione poza edytorem"})
    path.write_text(mutated.model_dump_json(indent=2), encoding="utf-8")
    assert store.check_external_change(path, sha) is True

    with pytest.raises(WorkspaceConflictError) as exc_ext:
        store.write_apartment_atomic("rect.json", apt, expected_sha256=sha)
    assert exc_ext.value.code == "EXTERNAL_FILE_CONFLICT"

    # Force overwrite succeeds atomically and updates sha
    saved_path, new_sha = store.write_apartment_atomic(
        "rect.json", apt, expected_sha256=sha, force_external_conflict=True
    )
    assert saved_path == path
    assert store.check_external_change(path, new_sha) is False
    _, reloaded_apt, reloaded_sha = store.read_apartment("rect.json")
    assert reloaded_sha == new_sha
    assert reloaded_apt == apt

    # Writing through a symlink (even inside workspace) is refused
    (ws / "link_in.json").symlink_to(ws / "rect.json")
    with pytest.raises(WorkspaceSecurityError):
        store.write_apartment_atomic("link_in.json", apt, create_only=False, allow_overwrite=True)

    # Reading nonexistent file raises WorkspaceNotFoundError
    with pytest.raises(WorkspaceNotFoundError):
        store.read_apartment("does_not_exist.json")


def test_workspace_underlay_asset_blocks_symlink_and_external_url(tmp_path: Path) -> None:
    ws, outside = _seed_workspace(tmp_path)
    (ws / "sub").mkdir()
    (ws / "sub" / "plan.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (ws / "sub" / "evil_link.png").symlink_to(outside / "secret.png")

    store = WorkspaceStore(ws)
    proj = ws / "sub" / "apt.json"
    proj.write_text("{}", encoding="utf-8")

    ok = store.resolve_underlay_asset("plan.png", project_file=proj)
    assert ok == (ws / "sub" / "plan.png").resolve()

    for bad_asset in (
        "evil_link.png",
        "../../outside/secret.png",
        str(outside / "secret.png"),
        "https://evil.example/img.png",
        "file:///etc/passwd",
    ):
        with pytest.raises(WorkspaceSecurityError):
            store.resolve_underlay_asset(bad_asset, project_file=proj)
