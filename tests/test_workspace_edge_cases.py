"""Workspace containment, unreadable files, and failed writes that had no direct test."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from scan2plan import workspace
from scan2plan.models import Apartment
from scan2plan.workspace import (
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceSecurityError,
    WorkspaceStore,
)

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def store(tmp_path: Path) -> WorkspaceStore:
    root = tmp_path / "ws"
    root.mkdir()
    shutil.copy2(EXAMPLES_DIR / "apartment_rectangle.json", root / "rect.json")
    return WorkspaceStore(root)


@pytest.fixture
def apartment(store: WorkspaceStore) -> Apartment:
    return store.read_apartment("rect.json")[1]


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def test_root_must_be_an_existing_directory(store: WorkspaceStore) -> None:
    for bad in (store.root / "missing", store.root / "rect.json"):
        with pytest.raises(WorkspaceNotFoundError):
            WorkspaceStore(bad)


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("   ", "INVALID_PATH"),
        ("dir/", "INVALID_PATH"),
        ("C:/plan.json", "PATH_TRAVERSAL"),
        ("a/./b.json", "PATH_TRAVERSAL"),
        ("\\\\server\\plan.json", "EXTERNAL_URL_FORBIDDEN"),
        ("plan.txt", "INVALID_PROJECT_EXTENSION"),
        ("x" * 5000 + ".json", "INVALID_PATH"),
    ],
)
def test_bad_project_paths(store: WorkspaceStore, raw: str, code: str) -> None:
    with pytest.raises(WorkspaceError) as exc:
        store.resolve_workspace_path(raw, require_json=True)
    assert exc.value.code == code


def test_file_cannot_act_as_a_parent_directory(store: WorkspaceStore, apartment: Apartment) -> None:
    with pytest.raises(WorkspaceNotFoundError):
        store.read_apartment("rect.json/child.json")
    with pytest.raises(WorkspaceSecurityError) as exc:
        store.write_apartment_atomic("rect.json/child.json", apartment)
    assert exc.value.code == "INVALID_FILE_TYPE"
    assert store.read_apartment("rect.json")[1] == apartment


def test_directory_and_symlink_loop_are_not_projects(store: WorkspaceStore, apartment: Apartment) -> None:
    (store.root / "dir.json").mkdir()
    with pytest.raises(WorkspaceSecurityError) as exc:
        store.read_apartment("dir.json")
    assert exc.value.code == "INVALID_FILE_TYPE"
    with pytest.raises(WorkspaceError):
        store.write_apartment_atomic("dir.json", apartment, allow_overwrite=True)

    (store.root / "loop.json").symlink_to(store.root / "loop.json")
    with pytest.raises(WorkspaceError):
        store.read_apartment("loop.json")
    with pytest.raises(WorkspaceSecurityError):
        store.to_relative_posix(store.root.parent / "outside.json")


def test_listing_skips_hidden_ignored_and_broken_files(store: WorkspaceStore) -> None:
    source = (store.root / "rect.json").read_bytes()
    for name in ("node_modules", ".git", "projects"):
        (store.root / name).mkdir()
        (store.root / name / "flat.json").write_bytes(source)
        (store.root / name / "plan.png").write_bytes(b"x")
    (store.root / ".hidden.json").write_bytes(source)
    (store.root / ".hidden.png").write_bytes(b"x")
    (store.root / "list.json").write_text("[]", encoding="utf-8")
    (store.root / "broken.json").write_text("{", encoding="utf-8")
    (store.root / "latin.json").write_bytes(b"\xff\xfe")
    (store.root / "link").symlink_to(store.root / "projects")
    (store.root / "link.png").symlink_to(store.root / "projects" / "plan.png")

    assert {p.relative_path for p in store.list_projects()} == {"rect.json", "projects/flat.json"}
    assert [u.relative_path for u in store.list_underlay_files()] == ["projects/plan.png"]


def test_unreadable_or_oversized_project(store: WorkspaceStore, monkeypatch: pytest.MonkeyPatch) -> None:
    (store.root / "broken.json").write_text("{", encoding="utf-8")
    with pytest.raises(WorkspaceError):
        store.read_apartment("broken.json")
    monkeypatch.setattr(workspace, "MAX_PROJECT_JSON_BYTES", 10)
    with pytest.raises(WorkspaceSecurityError) as exc:
        store.read_apartment("rect.json")
    assert exc.value.code == "FILE_TOO_LARGE"
    assert store.list_projects() == []


def test_project_deleted_outside_the_editor(store: WorkspaceStore) -> None:
    path, apartment, sha = store.read_apartment("rect.json")
    path.unlink()
    assert store.check_external_change(path, sha) is True
    with pytest.raises(WorkspaceConflictError) as exc:
        store.write_apartment_atomic("rect.json", apartment, expected_sha256=sha)
    assert exc.value.code == "EXTERNAL_FILE_CONFLICT" and not path.exists()
    store.write_apartment_atomic("rect.json", apartment, expected_sha256=sha, force_external_conflict=True)
    assert store.read_apartment("rect.json")[1] == apartment


def test_oversized_model_is_not_written(
    store: WorkspaceStore, apartment: Apartment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace, "MAX_PROJECT_JSON_BYTES", 10)
    with pytest.raises(WorkspaceSecurityError) as exc:
        store.write_apartment_atomic("new.json", apartment)
    assert exc.value.code == "FILE_TOO_LARGE" and _files(store.root) == {"rect.json"}


def test_failed_disk_write_keeps_the_old_file_and_no_leftovers(
    store: WorkspaceStore, apartment: Apartment, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = (store.root / "rect.json").read_bytes()

    def full_disk(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", full_disk)
    changed = apartment.model_copy(update={"name": "Nowa nazwa"})
    with pytest.raises(WorkspaceError) as exc:
        store.write_apartment_atomic("rect.json", changed, allow_overwrite=True)
    assert exc.value.code == "IO_ERROR"
    with pytest.raises(WorkspaceError) as exc:
        store.save_underlay_upload("plan.png", b"data")
    assert exc.value.code == "IO_ERROR"
    assert (store.root / "rect.json").read_bytes() == original
    assert _files(store.root) == {"rect.json"}


def test_upload_deduplicates_identical_content_only(store: WorkspaceStore) -> None:
    first, created = store.save_underlay_upload_tracked("Rzut piętra.png", b"one")
    assert created and first.read_bytes() == b"one"
    assert store.save_underlay_upload_tracked("Rzut piętra.png", b"one") == (first, False)

    # A different file already sitting under the generated name must not be overwritten.
    first.write_bytes(b"edited by hand")
    second, created = store.save_underlay_upload_tracked("Rzut piętra.png", b"one")
    assert created and second != first
    assert first.read_bytes() == b"edited by hand" and second.read_bytes() == b"one"


@pytest.mark.parametrize(
    ("name", "payload", "code"),
    [
        ("plan.exe", b"x", "UNDERLAY_UNSUPPORTED_FORMAT"),
        ("plan", b"x", "UNDERLAY_UNSUPPORTED_FORMAT"),
        ("plan.dwg", b"x", "UNDERLAY_UNSUPPORTED_FORMAT"),
        ("plan.png", b"", "UNDERLAY_EMPTY_FILE"),
        ("plan.png", b"12345678901", "FILE_TOO_LARGE"),
        ("../plan.png", b"x", "PATH_TRAVERSAL"),
    ],
)
def test_rejected_uploads(
    store: WorkspaceStore, monkeypatch: pytest.MonkeyPatch, name: str, payload: bytes, code: str
) -> None:
    monkeypatch.setattr(workspace, "MAX_UNDERLAY_UPLOAD_BYTES", 10)
    with pytest.raises(WorkspaceError) as exc:
        store.save_underlay_upload(name, payload)
    assert exc.value.code == code and _files(store.root) == {"rect.json"}


def test_upload_directory_blocked_by_a_file(store: WorkspaceStore) -> None:
    (store.root / "underlays").write_text("not a directory", encoding="utf-8")
    with pytest.raises(WorkspaceSecurityError) as exc:
        store.save_underlay_upload("plan.png", b"x")
    assert exc.value.code == "INVALID_FILE_TYPE"


def test_underlay_assets_by_absolute_and_relative_path(store: WorkspaceStore) -> None:
    project = store.root / "rect.json"
    image = store.root / "plan.png"
    image.write_bytes(b"x")
    (store.root / "folder.png").mkdir()
    assert store.resolve_underlay_asset(str(image), project_file=project) == image
    for raw in ("folder.png", str(store.root / "folder.png"), "plan.png/"):
        with pytest.raises(WorkspaceSecurityError):
            store.resolve_underlay_asset(raw, project_file=project)
    for raw in ("missing.png", str(store.root / "missing.png")):
        with pytest.raises(WorkspaceNotFoundError):
            store.resolve_underlay_asset(raw, project_file=project)
