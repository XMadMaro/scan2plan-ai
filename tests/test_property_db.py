"""TASK 008A tests: property_models Pydantic contracts and SQLite/FTS5 PropertyCatalogDB."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from scan2plan.documentation import DossierMetadata
from scan2plan.property_db import PropertyCatalogDB
from scan2plan.property_models import (
    BuildingCreate,
    BuildingUpdate,
    PropertyConflictError,
    PropertyDocumentRecord,
    PropertyNotFoundError,
    PropertySecurityError,
    SiteContextRecord,
    UnitCreate,
    UnitUpdate,
    normalize_search_text,
)
from scan2plan.workspace import WorkspaceStore

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _setup_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "m1.json")
    shutil.copy(EXAMPLES_DIR / "apartment_invalid.json", ws / "invalid.json")
    return ws


def test_models_reject_bool_control_chars_and_non_unverified_context() -> None:
    with pytest.raises(ValidationError):
        BuildingCreate(name="Kamienica", year_built=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        BuildingCreate(name="Kamienica", north_angle_deg=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        BuildingCreate(name="Kamienica", north_angle_deg=360.0)
    with pytest.raises(ValidationError):
        BuildingCreate(building_id="bad\n", name="Kamienica")
    with pytest.raises(ValidationError):
        BuildingCreate(name="Bad\x00Name")

    # SiteContextRecord must reject any status other than "unverified".
    with pytest.raises(ValidationError):
        SiteContextRecord(
            context_id="ctx_1",
            owner_kind="building",
            owner_id="b_1",
            source_kind="uldk",
            verification_status="measured",  # type: ignore[arg-type]
            attribution_pl="GUGiK ULDK",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )

    assert normalize_search_text("Łódź, ul. Ściana 5") == "lodz, ul. sciana 5"


def test_buildings_units_documents_context_crud_and_null_preservation(tmp_path: Path) -> None:
    ws = _setup_ws(tmp_path)
    db = PropertyCatalogDB(ws)
    assert db.search_engine == "fts5"

    b = db.create_building(
        BuildingCreate(
            building_id="bld_lodz",
            name="Kamienica Łódź Śródmieście",
            address="ul. Piotrkowska 10",
            city="Łódź",
            parcel_teryt_id="106101_1.0001.123/4",
        )
    )
    assert b.year_built is None
    assert b.floors_count is None
    assert b.north_angle_deg is None

    # Update keeps unset fields and allows explicit None clear.
    b2 = db.update_building(b.building_id, BuildingUpdate(year_built=1912, north_angle_deg=15.5))
    assert b2.year_built == 1912
    assert b2.north_angle_deg == 15.5
    b3 = db.update_building(b.building_id, BuildingUpdate(north_angle_deg=None))
    assert b3.north_angle_deg is None
    assert b3.year_built == 1912

    u = db.create_unit(
        UnitCreate(
            unit_id="u_12",
            building_id=b.building_id,
            label="Lokal mieszkalny nr 12",
            unit_number="12",
            floor_label="II piętro",
            project_id="DEMO-1",
            tags=("kamienica", "Kamienica", "remont"),
        )
    )
    assert u.tags == ("kamienica", "remont")

    # Restricted delete blocks while unit exists.
    with pytest.raises(PropertyConflictError):
        db.delete_building(b.building_id)

    doc = db.register_document(
        PropertyDocumentRecord(
            document_id="doc_1",
            owner_kind="unit",
            owner_id=u.unit_id,
            title="Protokół zdawczo-odbiorczy",
            category="protocol",
            relative_path="documents/u_12/protokol.pdf",
            filename="protokol.pdf",
            content_type="application/pdf",
            size_bytes=1234,
            sha256="a" * 64,
            created_at_utc="2026-12-28T00:00:00+00:00",
        )
    )
    assert doc.owner_id == u.unit_id

    ctx = db.save_site_context(
        SiteContextRecord(
            context_id="ctx_uldk_1",
            owner_kind="building",
            owner_id=b.building_id,
            source_kind="uldk",
            parcel_teryt_id="106101_1.0001.123/4",
            crs="EPSG:2180",
            north_angle_deg=0.0,
            attribution_pl="GUGiK – usługa ULDK",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )
    )
    assert ctx.verification_status == "unverified"
    ctx_upd = db.update_site_context_north_angle(ctx.context_id, 42.5)
    assert ctx_upd.north_angle_deg == 42.5

    # DB-level CHECK rejects tampering verification_status.
    with pytest.raises(sqlite3.IntegrityError):
        conn = sqlite3.connect(str(db.db_path))
        try:
            conn.execute("UPDATE site_contexts SET verification_status = 'measured'")
        finally:
            conn.close()

    # Duplicate ID rejected.
    with pytest.raises(PropertyConflictError):
        db.create_unit(UnitCreate(unit_id="u_12", building_id=b.building_id, label="Dup"))

    # Missing owner rejected.
    with pytest.raises(PropertyNotFoundError):
        db.create_unit(UnitCreate(building_id="nonexistent", label="X"))

    # Force update unit and verify counts.
    u_upd = db.update_unit(u.unit_id, UnitUpdate(floor_label="III piętro"))
    assert u_upd.floor_label == "III piętro"
    assert u_upd.document_count == 1

    # Delete unit restricted while document exists, then delete document & unit & context & building.
    with pytest.raises(PropertyConflictError):
        db.delete_unit(u.unit_id)
    db.delete_document(doc.document_id)
    db.delete_unit(u.unit_id)
    db.delete_site_context(ctx.context_id)
    db.delete_building(b.building_id)
    assert db.list_buildings() == ()


@pytest.mark.parametrize("force_like", [False, True])
def test_reindex_polish_search_injection_safety_and_backup_roundtrip(
    tmp_path: Path, force_like: bool
) -> None:
    ws = _setup_ws(tmp_path)
    store = WorkspaceStore(ws)
    _, apt, _ = store.read_apartment("m1.json")
    store.write_dossier(
        store.read_dossier("m1.json")
        or _make_dossier(apt.project_id, "m1.json")
    )
    store.record_change_event(
        apt,
        "m1.json",
        event_kind="saved",
        revision=1,
        summary_pl="Pomiar ściany nośnej w Łodzi.",
    )

    db = PropertyCatalogDB(ws, force_like_fallback=force_like)
    b = db.create_building(
        BuildingCreate(building_id="b1", name="Kamienica Łódzka", city="Łódź", address="ul. Główna 3")
    )
    u = db.create_unit(
        UnitCreate(unit_id="u1", building_id=b.building_id, label="Mieszkanie Śródmieście", tags=("ścianka",))
    )
    db.link_inventory_file("m1.json", u.unit_id)

    stats = db.reindex_workspace(store)
    assert stats.building_count == 1
    assert stats.unit_count == 1
    assert stats.inventory_file_count == 2
    assert stats.linked_inventory_file_count == 1
    assert stats.change_event_count == 1
    assert stats.search_engine == ("like" if force_like else "fts5")

    # Invalid apartment has geometric_floor_area_m2 == None (never 0.0).
    inv = {f.relative_path: f for f in db.list_inventory_files()}
    assert inv["m1.json"].is_valid is True
    assert inv["m1.json"].geometric_floor_area_m2 is not None
    assert inv["m1.json"].geometric_floor_area_m2 > 0
    assert inv["invalid.json"].is_valid is False
    assert inv["invalid.json"].geometric_floor_area_m2 is None

    # Polish diacritics + ł/Ł folding works for both FTS5 and LIKE fallback.
    res_lodz = db.search("lodz")
    assert any(i.kind == "building" and i.entity_id == "b1" for i in res_lodz.items)
    assert any(i.kind == "history" for i in res_lodz.items)

    res_scian = db.search("scianka")
    assert any(i.kind == "unit" and i.entity_id == "u1" for i in res_scian.items)

    # FTS5 operator / SQL injection strings never crash.
    res_weird = db.search('"foo"* OR DROP TABLE buildings; -- NEAR/1')
    assert res_weird.total == 0

    # Portable JSON backup roundtrip into a fresh workspace.
    backup = db.export_backup()
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    db2 = PropertyCatalogDB(ws2, force_like_fallback=force_like)
    db2.import_backup(backup)
    assert db2.list_buildings()[0].building_id == "b1"
    assert db2.list_units()[0].unit_id == "u1"
    # Duplicate import fails cleanly without overwrite_existing.
    with pytest.raises(PropertyConflictError):
        db2.import_backup(backup, overwrite_existing=False)
    # Overwrite succeeds idempotently.
    db2.import_backup(backup, overwrite_existing=True)
    assert db2.stats().building_count == 1


def _make_dossier(project_id: str, rel_path: str):
    from scan2plan.documentation import DocumentationDossier

    return DocumentationDossier(
        project_id=project_id,
        linked_relative_path=rel_path,
        metadata=DossierMetadata(city="Łódź", general_notes="Wysoki sufit w salonie."),
    )


def test_property_db_rejects_symlinks_and_non_dir_catalog(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    # Symlinked catalog/ directory blocked (even if inside workspace).
    internal_dir = ws / "real_cat"
    internal_dir.mkdir()
    (ws / "catalog").symlink_to(internal_dir)
    with pytest.raises(PropertySecurityError):
        PropertyCatalogDB(ws)
    (ws / "catalog").unlink()

    # Regular file named catalog blocked.
    (ws / "catalog").write_text("not a dir", encoding="utf-8")
    with pytest.raises(PropertySecurityError):
        PropertyCatalogDB(ws)
    (ws / "catalog").unlink()

    # Symlinked db file blocked.
    (ws / "catalog").mkdir()
    (outside / "ext.sqlite3").write_bytes(b"")
    (ws / "catalog" / "scan2plan.sqlite3").symlink_to(outside / "ext.sqlite3")
    with pytest.raises(PropertySecurityError):
        PropertyCatalogDB(ws)
    (ws / "catalog" / "scan2plan.sqlite3").unlink()

    # Symlinked WAL sidecar blocked.
    (ws / "catalog" / "scan2plan.sqlite3-wal").symlink_to(outside / "ext.wal")
    with pytest.raises(PropertySecurityError):
        PropertyCatalogDB(ws)


def test_audit_008a_regressions_search_sync_collisions_validation_and_backup(tmp_path: Path) -> None:
    from scan2plan.documentation import DocumentationDossier, PhotoAttachment

    ws = _setup_ws(tmp_path)
    shutil.copy(EXAMPLES_DIR / "apartment_multi_room.json", ws / "m2.json")
    store = WorkspaceStore(ws)
    _, apt1, _ = store.read_apartment("m1.json")
    _, apt2, _ = store.read_apartment("m2.json")

    # Dossier with multiline caption + photo matching PhotoAttachment limits.
    store.write_dossier(
        DocumentationDossier(
            project_id=apt1.project_id,
            linked_relative_path="m1.json",
            metadata=DossierMetadata(city="Łódź", general_notes="Wysoki sufit w salonie."),
            photos=(
                PhotoAttachment(
                    photo_id="ph_1",
                    relative_path="photos/m1/ph_1.jpg",
                    filename="salon.jpg",
                    sha256="b" * 64,
                    caption="Pęknięcie tynku\nprzy oknie w Łodzi",
                    linked_element_kind="room",
                    linked_element_id="r" * 180,
                    content_type="image/jpeg",
                ),
            ),
        )
    )
    # Duplicate entry_id across two projects must NOT collide on reindex!
    log1 = store.record_change_event(apt1, "m1.json", event_kind="saved", revision=1, summary_pl="Zdarzenie A")
    same_eid = log1.entries[0].entry_id
    log2 = store.record_change_event(apt2, "m2.json", event_kind="saved", revision=1, summary_pl="Zdarzenie B")
    # Force identical entry_id on m2 history sidecar JSON to simulate copied history.
    log2_path = store.change_log_path("m2.json")
    log2_path.write_text(
        log2_path.read_text(encoding="utf-8").replace(log2.entries[0].entry_id, same_eid),
        encoding="utf-8",
    )

    # Corrupt dossier sidecar on invalid.json must NOT crash reindex_workspace.
    bad_dossier = store.dossier_path("invalid.json")
    bad_dossier.parent.mkdir(parents=True, exist_ok=True)
    bad_dossier.write_text("{corrupt", encoding="utf-8")

    db = PropertyCatalogDB(ws)
    b1 = db.create_building(BuildingCreate(building_id="b1", name="Budynek Stary", city="Kraków"))
    db.create_building(BuildingCreate(building_id="b2", name="Budynek Nowy", city="Gdańsk"))
    u1 = db.create_unit(UnitCreate(unit_id="u1", building_id="b1", label="Lokal Stary"))

    # Path normalization stored on model (Windows slashes / duplicate slashes collapsed).
    doc = db.register_document(
        PropertyDocumentRecord(
            document_id="doc_norm",
            owner_kind="unit",
            owner_id="u1",
            title="Umowa",
            category="contract",
            relative_path="documents\\\\u1//umowa.pdf",
            filename="umowa.pdf",
            content_type="application/pdf",
            size_bytes=42,
            sha256="c" * 64,
            created_at_utc="2026-12-28T00:00:00+00:00",
        )
    )
    assert doc.relative_path == "documents/u1/umowa.pdf"

    # Cross-owner / source overwrite on save_site_context rejected with SITE_CONTEXT_CONFLICT.
    ctx = db.save_site_context(
        SiteContextRecord(
            context_id="ctx_1",
            owner_kind="building",
            owner_id="b1",
            source_kind="uldk",
            parcel_teryt_id="106101_1.0001.1/1",
            bbox_epsg2180=(500000.0, 400000.0, 500100.0, 400100.0),
            bbox_wgs84=(19.4, 51.7, 19.5, 51.8),
            centroid_lat=51.75,
            centroid_lon=19.45,
            geometry_geojson_json='{"type":"Point","coordinates":[19.45,51.75]}',
            attribution_pl="GUGiK ULDK",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )
    )
    with pytest.raises(PropertyConflictError) as exc_ctx:
        db.save_site_context(ctx.model_copy(update={"owner_id": "b2"}))
    assert exc_ctx.value.code == "SITE_CONTEXT_CONFLICT"

    # Validation checks: bool in bbox, inverted bbox, >2MB UTF-8 GeoJSON, slash in filename.
    with pytest.raises(ValidationError):
        SiteContextRecord(
            context_id="ctx_bad",
            owner_kind="building",
            owner_id="b1",
            source_kind="uldk",
            bbox_wgs84=(True, 50.0, 20.0, 52.0),  # type: ignore[arg-type]
            attribution_pl="GUGiK",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )
    with pytest.raises(ValidationError):
        SiteContextRecord(
            context_id="ctx_bad2",
            owner_kind="building",
            owner_id="b1",
            source_kind="uldk",
            bbox_wgs84=(20.0, 50.0, 19.0, 52.0),
            attribution_pl="GUGiK",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )
    with pytest.raises(ValidationError):
        SiteContextRecord(
            context_id="ctx_bad3",
            owner_kind="building",
            owner_id="b1",
            source_kind="uldk",
            geometry_geojson_json="ł" * 1_100_000,  # >2.2 MB UTF-8 even though <2M chars
            attribution_pl="GUGiK",
            fetched_at_utc="2026-12-28T00:00:00+00:00",
        )
    with pytest.raises(ValidationError):
        PropertyDocumentRecord(
            document_id="doc_bad_fn",
            owner_kind="unit",
            owner_id="u1",
            title="Bad",
            relative_path="documents/u1/a.pdf",
            filename="../evil.pdf",
            content_type="application/pdf",
            size_bytes=1,
            sha256="d" * 64,
            created_at_utc="2026-12-28T00:00:00+00:00",
        )

    # Reindex succeeds with duplicate entry_id & corrupt dossier; photo & dossier_notes searchable.
    stats = db.reindex_workspace(store)
    assert stats.photo_count == 1
    assert stats.change_event_count == 2
    assert len(db.list_photos()) == 1
    assert any(i.kind == "photo" for i in db.search("pekniecie", kinds=("photo",)).items)
    assert any(i.kind == "inventory_file" for i in db.search("wysoki sufit").items)
    assert len(db.search("zdarzenie", kinds=("history",)).items) == 2

    # Link updates search_index owner_label/unit_id immediately + dossier_notes preserved!
    db.link_inventory_file("m1.json", u1.unit_id)
    hit_linked = next(i for i in db.search("wysoki sufit", kinds=("inventory_file",)).items if i.entity_id == "m1.json")
    assert hit_linked.unit_id == "u1"
    assert hit_linked.building_id == "b1"
    assert len(db.list_inventory_files(unit_id="u1")) == 1
    assert len(db.list_photos(unit_id="u1")) == 1

    # Rename building & unit updates search_index for linked docs/files/units.
    db.update_building(b1.building_id, BuildingUpdate(name="Nowa Nazwa Budynku"))
    db.update_unit(u1.unit_id, UnitUpdate(label="Lokal Po Zmianie"))
    hit_doc = db.search("umowa", kinds=("document",)).items[0]
    assert hit_doc.owner_label == "Lokal Po Zmianie"
    hit_inv = next(i for i in db.search("m1", kinds=("inventory_file",)).items if i.entity_id == "m1.json")
    assert hit_inv.owner_label == "Lokal Po Zmianie"

    # UnitUpdate(tags=None) rejected explicitly.
    from scan2plan.property_models import PropertyCatalogError

    with pytest.raises(PropertyCatalogError):
        db.update_unit(u1.unit_id, UnitUpdate(tags=None))

    # delete_unit(force=False) blocked when linked inventory files exist.
    with pytest.raises(PropertyConflictError):
        db.delete_unit(u1.unit_id)

    # Full backup/restore with documents + site_contexts (bbox_*, geojson) preserves all fields.
    backup = db.export_backup()
    assert len(backup.documents) == 1
    assert backup.site_contexts[0].bbox_wgs84 == (19.4, 51.7, 19.5, 51.8)
    ws_copy = tmp_path / "ws_copy"
    ws_copy.mkdir()
    db_copy = PropertyCatalogDB(ws_copy)
    db_copy.import_backup(backup)
    assert db_copy.get_site_context("ctx_1").bbox_epsg2180 == (500000.0, 400000.0, 500100.0, 400100.0)
    assert db_copy.get_document("doc_norm").relative_path == "documents/u1/umowa.pdf"

    # delete_building(force=True) removes dependents and clears unit_id/building_id in search_index.
    db.delete_building(b1.building_id, force=True)
    assert db.search("Lokal Po Zmianie", kinds=("unit",)).total == 0
    assert db.search("umowa", kinds=("document",)).total == 0
    hit_detached = next(i for i in db.search("m1", kinds=("inventory_file",)).items if i.entity_id == "m1.json")
    assert hit_detached.unit_id is None
    assert hit_detached.building_id is None

    # Unlink on valid path is idempotent & reindex skips vanished file cleanly.
    db.unlink_inventory_file("m1.json")
    (ws / "m2.json").unlink()
    stats_after = db.reindex_workspace(store)
    assert stats_after.inventory_file_count == 2


def test_like_fallback_and_reindex_race_resilience(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scan2plan.models import Apartment

    ws = tmp_path / "ws_like"
    ws.mkdir()
    apt = Apartment.model_validate_json(
        (EXAMPLES_DIR / "apartment_multi_room.json").read_text(encoding="utf-8")
    )
    store = WorkspaceStore(ws)
    store.write_apartment_atomic("lodz_a.json", apt, create_only=True)
    store.write_apartment_atomic("lodz_b.json", apt.model_copy(update={"project_id": "P2"}), create_only=True)

    db = PropertyCatalogDB(ws, force_like_fallback=True)
    assert db.search_engine == "like"
    b = db.create_building(BuildingCreate(building_id="b_lodz", name="Kamienica Łódź", city="Łódź"))
    db.create_unit(UnitCreate(unit_id="u_lodz", building_id=b.building_id, label="Lokal żółty"))
    res = db.search("lodz")
    assert res.engine == "like"
    assert res.total >= 2
    assert any(item.entity_id == "b_lodz" for item in res.items)
    res_zolty = db.search("zolty")
    assert any(item.entity_id == "u_lodz" for item in res_zolty.items)

    # Simulate file disappearing between list_projects() and read_apartment() during reindex.
    orig_read = store.read_apartment

    def _racy_read(rel_path: str):
        if rel_path == "lodz_b.json":
            raise FileNotFoundError("vanished mid-reindex")
        return orig_read(rel_path)

    monkeypatch.setattr(store, "read_apartment", _racy_read)
    stats = db.reindex_workspace(store)
    assert stats.inventory_file_count == 1
    assert [f.relative_path for f in db.list_inventory_files()] == ["lodz_a.json"]

