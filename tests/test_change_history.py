"""Unit tests for sidecar persistent change history and state cloning (TASK 007A)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scan2plan.change_history import (
    ChangeHistoryError,
    PersistentChangeEntry,
    ProjectChangeLog,
    ProjectLineage,
    SnapshotRecord,
    apartment_sha256,
    append_change_entry,
    append_snapshot_record,
    clone_apartment_to_state,
    create_empty_change_log,
    sidecar_filename_for_path,
    snapshot_dir_name_for_path,
)
from scan2plan.documentation import dossier_filename_for_path
from scan2plan.models import Apartment, ApartmentState, VerificationStatus

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "diff"


def _load_baseline() -> Apartment:
    return Apartment.model_validate_json((FIXTURES_DIR / "renovation_baseline.json").read_text(encoding="utf-8"))


def test_sidecar_filename_matches_dossier_convention_and_blocks_traversal() -> None:
    rel = "projekty/lokal_12/stan_istniejacy.json"
    assert sidecar_filename_for_path(rel) == dossier_filename_for_path(rel)
    assert snapshot_dir_name_for_path(rel) == sidecar_filename_for_path(rel)[:-5]

    for bad in ("", "/abs/file.json", "../escape.json", "C:/win/a.json", "file://etc/passwd", "a\x00b.json"):
        with pytest.raises(ChangeHistoryError):
            sidecar_filename_for_path(bad)


def test_clone_apartment_to_state_preserves_project_id_and_approved_locks() -> None:
    base = _load_baseline()
    before_json = base.model_dump_json()

    cloned = clone_apartment_to_state(
        base,
        ApartmentState.PROPOSED,
        new_name="  Projekt przebudowy  ",
    )
    # Input strictly unchanged.
    assert base.model_dump_json() == before_json
    assert base.state == ApartmentState.OBSERVED

    assert cloned.state == ApartmentState.PROPOSED
    assert cloned.name == "Projekt przebudowy"
    assert cloned.project_id == base.project_id
    assert cloned.schema_version == base.schema_version
    assert cloned.vertices == base.vertices
    assert cloned.boundary_segments == base.boundary_segments
    assert cloned.rooms == base.rooms
    assert cloned.openings == base.openings

    # APPROVED lock and source provenance strictly preserved.
    load_wall = next(w for w in cloned.walls if w.id == "wall_load_south_s")
    assert load_wall.status == VerificationStatus.APPROVED

    with pytest.raises(ChangeHistoryError):
        clone_apartment_to_state(base, ApartmentState.AS_BUILT, new_name="   ")


def test_change_log_fifo_and_snapshot_limit_enforcement() -> None:
    base = _load_baseline()
    sha = apartment_sha256(base)
    lineage = ProjectLineage(
        parent_relative_path="stan_obserwowany.json",
        parent_state=ApartmentState.OBSERVED,
        parent_sha256=sha,
        parent_revision=3,
        cloned_at_utc="2026-12-27T21:00:00+00:00",
        note="Wariant A",
    )
    log = create_empty_change_log(base, "stan_projektowany.json", lineage=lineage)

    # FIFO cap on entries.
    for idx in range(5):
        log = append_change_entry(
            log,
            PersistentChangeEntry(
                entry_id=f"e_{idx}",
                timestamp_utc=f"2026-12-27T21:0{idx}:00+00:00",
                event_kind="saved",
                revision=idx,
                sha256=sha,
                summary_pl=f"Zapis {idx}",
            ),
            max_entries=3,
        )
    assert [e.entry_id for e in log.entries] == ["e_2", "e_3", "e_4"]

    # Duplicate entry rejected.
    with pytest.raises(ChangeHistoryError):
        append_change_entry(log, log.entries[-1])

    # Snapshot limit raises instead of silently orphaning files on disk.
    snap_dir = snapshot_dir_name_for_path(log.linked_relative_path)
    for idx in range(2):
        log = append_snapshot_record(
            log,
            SnapshotRecord(
                snapshot_id=f"snap_{idx}",
                label=f"Migawka {idx}",
                state=ApartmentState.OBSERVED,
                revision=idx,
                sha256=sha,
                relative_path=f"snapshots/{snap_dir}/snap_{idx}.json",
                created_at_utc=f"2026-12-27T21:1{idx}:00+00:00",
                size_bytes=1024,
            ),
            max_snapshots=2,
        )
    with pytest.raises(ChangeHistoryError):
        append_snapshot_record(
            log,
            SnapshotRecord(
                snapshot_id="snap_2",
                label="Migawka 2",
                state=ApartmentState.OBSERVED,
                revision=2,
                sha256=sha,
                relative_path=f"snapshots/{snap_dir}/snap_2.json",
                created_at_utc="2026-12-27T21:12:00+00:00",
                size_bytes=1024,
            ),
            max_snapshots=2,
        )

    reparsed = ProjectChangeLog.model_validate_json(log.model_dump_json())
    assert reparsed == log


def test_clone_apartment_with_v12_underlay_does_not_crash() -> None:
    from scan2plan.models import UnderlayCoordinateSpace, UnderlayFormat, UnderlayReference

    base = _load_baseline()
    v12 = base.model_copy(
        update={
            "schema_version": "1.2",
            "underlay": UnderlayReference(
                id="ul_1",
                source_path="plan.dxf",
                source_format=UnderlayFormat.DXF,
                source_sha256="a" * 64,
                coordinate_space=UnderlayCoordinateSpace.DXF_UNITS,
                width_units=1000.0,
                height_units=800.0,
                dxf_unsupported_entity_counts={"SPLINE": 2, "ARC": 1},
            ),
        }
    )
    cloned = clone_apartment_to_state(v12, ApartmentState.PROPOSED, new_name="Wariant v1.2")
    assert cloned.state == ApartmentState.PROPOSED
    assert cloned.underlay is not None
    assert dict(cloned.underlay.dxf_unsupported_entity_counts) == {"SPLINE": 2, "ARC": 1}

    # Hash must be invariant to dict insertion order inside dxf_unsupported_entity_counts.
    v12_reordered = v12.model_copy(
        update={
            "underlay": v12.underlay.model_copy(
                update={"dxf_unsupported_entity_counts": {"ARC": 1, "SPLINE": 2}}
            )
        }
    )
    assert apartment_sha256(v12) == apartment_sha256(v12_reordered)


def test_change_history_rejects_control_chars_bool_ints_bad_timestamps_and_self_lineage() -> None:
    base = _load_baseline()
    sha = "0" * 64
    with pytest.raises(ValueError):
        SnapshotRecord(
            snapshot_id="ok_1",
            label="bad\x1b[31m",
            state=ApartmentState.OBSERVED,
            revision=0,
            sha256=sha,
            relative_path="snapshots/p/ok_1.json",
            created_at_utc="2026-12-27T21:00:00+00:00",
            size_bytes=1,
        )
    with pytest.raises(ValueError):
        SnapshotRecord(
            snapshot_id="ok_1",
            label="ok",
            state=ApartmentState.OBSERVED,
            revision=True,  # type: ignore[arg-type]
            sha256=sha,
            relative_path="snapshots/p/ok_1.json",
            created_at_utc="2026-12-27T21:00:00+00:00",
            size_bytes=1,
        )
    with pytest.raises(ValueError):
        SnapshotRecord(
            snapshot_id="ok_1",
            label="ok",
            state=ApartmentState.OBSERVED,
            revision=0,
            sha256=sha,
            relative_path="snapshots/p/ok_1.json",
            created_at_utc="not-a-timestamp",
            size_bytes=1,
        )
    with pytest.raises(ValueError):
        ProjectLineage(
            parent_relative_path="dir/sub\tfile.json",
            parent_state=ApartmentState.OBSERVED,
            parent_sha256=sha,
            parent_revision=0,
            cloned_at_utc="2026-12-27T21:00:00+00:00",
        )
    with pytest.raises(ValueError):
        create_empty_change_log(
            base,
            "same.json",
            lineage=ProjectLineage(
                parent_relative_path="same.json",
                parent_state=ApartmentState.OBSERVED,
                parent_sha256=sha,
                parent_revision=0,
                cloned_at_utc="2026-12-27T21:00:00+00:00",
            ),
        )
    with pytest.raises(ValueError):
        ProjectChangeLog(
            project_id=base.project_id,
            linked_relative_path="proj_a.json",
            state=ApartmentState.OBSERVED,
            snapshots=(
                SnapshotRecord(
                    snapshot_id="s1",
                    label="Cross",
                    state=ApartmentState.OBSERVED,
                    revision=0,
                    sha256=sha,
                    relative_path="snapshots/other_project/s1.json",
                    created_at_utc="2026-12-27T21:00:00+00:00",
                    size_bytes=10,
                ),
            ),
        )
    with pytest.raises(ValueError):
        PersistentChangeEntry(
            entry_id="bad\x00id",
            timestamp_utc="2026-12-27T21:00:00+00:00",
            event_kind="saved",
            revision=0,
            sha256=sha,
            summary_pl="Test",
        )
    with pytest.raises(ValueError):
        SnapshotRecord(
            snapshot_id="ok_1\n",
            label="ok",
            state=ApartmentState.OBSERVED,
            revision=0,
            sha256=sha,
            relative_path="snapshots/p/ok_1.json",
            created_at_utc="2026-12-27T21:00:00+00:00",
            size_bytes=1,
        )
    with pytest.raises(ValueError):
        PersistentChangeEntry(
            entry_id="e1\n",
            timestamp_utc="2026-12-27T21:00:00+00:00",
            event_kind="saved",
            revision=0,
            sha256=sha,
            summary_pl="Test",
        )
    with pytest.raises(ChangeHistoryError):
        clone_apartment_to_state(base, ApartmentState.PROPOSED, new_name="bad\x1bname")
    log = create_empty_change_log(base, "proj_a.json")
    for bad_max in (True, 0, 501):
        with pytest.raises(ChangeHistoryError):
            append_change_entry(
                log,
                PersistentChangeEntry(
                    entry_id="e1",
                    timestamp_utc="2026-12-27T21:00:00+00:00",
                    event_kind="saved",
                    revision=0,
                    sha256=sha,
                    summary_pl="Test",
                ),
                max_entries=bad_max,  # type: ignore[arg-type]
            )


def test_snapshot_record_rejects_unsafe_ids_and_paths() -> None:
    sha = "0" * 64
    with pytest.raises(ValueError):
        SnapshotRecord(
            snapshot_id="../bad",
            label="Bad",
            state=ApartmentState.OBSERVED,
            revision=0,
            sha256=sha,
            relative_path="snapshots/p/bad.json",
            created_at_utc="2026-12-27T21:00:00+00:00",
            size_bytes=1,
        )
    with pytest.raises(ValueError):
        SnapshotRecord(
            snapshot_id="ok_1",
            label="Bad path",
            state=ApartmentState.OBSERVED,
            revision=0,
            sha256=sha,
            relative_path="../escape.json",
            created_at_utc="2026-12-27T21:00:00+00:00",
            size_bytes=1,
        )
