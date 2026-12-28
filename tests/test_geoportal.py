"""Offline import, geodesy, SSRF defense, ULDK/ORTO WMS 1.1.1, and workspace storage tests (TASK 008B)."""

from __future__ import annotations

import io
import json
import math
import urllib.parse
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfWriter

from scan2plan.geoportal import (
    GeoportalError,
    GeoportalNetworkDisabledError,
    GeoportalResponseError,
    GeoportalSecurityError,
    build_orto_wms_111_url,
    build_uldk_parcel_by_id_url,
    build_uldk_parcel_by_xy_url,
    compute_epsg2180_north_angle_deg,
    decode_xml_bytes_safely,
    epsg2180_to_wgs84,
    fetch_geoportal_bytes,
    fetch_orthophoto_wms,
    fetch_uldk_parcel_by_id,
    import_site_context_bytes,
    import_site_context_file,
    parse_uldk_response,
    validate_context_filename,
    validate_geoportal_url,
    wgs84_to_epsg2180,
)
from scan2plan.property_models import GEOPORTAL_DISCLAIMER_PL
from scan2plan.workspace import WorkspaceSecurityError, WorkspaceStore


class _FakeResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._buf = io.BytesIO(body)
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}

    def getheader(self, name: str) -> str | None:
        return self._headers.get(name.lower())

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)


class _FakeConnection:
    def __init__(self, script: list[_FakeResponse], seen_urls: list[tuple[str, str, str]]) -> None:
        self._script = script
        self._seen = seen_urls
        self._host = ""
        self._ip = ""

    def request(self, method: str, target: str, headers: dict[str, str] | None = None) -> None:
        self._seen.append((method, f"{self._host}@{self._ip}", target))

    def getresponse(self) -> _FakeResponse:
        return self._script.pop(0)

    def close(self) -> None:
        return None


def _make_png_bytes(w: int = 64, h: int = 64) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (100, 150, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_bytes(w: int = 64, h: int = 64) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 150, 100)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_pdf_bytes() -> bytes:
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def test_epsg2180_wgs84_roundtrip_and_meridian_convergence_sign() -> None:
    # Warsaw landmark: 52.2297 N, 21.0122 E -> ~ E=637400, N=485900 (PUWG 1992)
    lat0, lon0 = 52.2297, 21.0122
    e, n = wgs84_to_epsg2180(lat0, lon0)
    assert 636_500.0 < e < 638_500.0
    assert 485_000.0 < n < 487_500.0

    lat_back, lon_back = epsg2180_to_wgs84(e, n)
    assert lat_back == pytest.approx(lat0, abs=1e-6)
    assert lon_back == pytest.approx(lon0, abs=1e-6)

    # Verify convergence sign numerically by moving slightly north along true meridian!
    e2, n2 = wgs84_to_epsg2180(lat0 + 0.001, lon0)
    # Bearing clockwise from grid +Y axis = atan2(de, dn) wrapped to [0, 360)
    num_bearing = math.degrees(math.atan2(e2 - e, n2 - n)) % 360.0
    formula_bearing = compute_epsg2180_north_angle_deg(lat0, lon0)
    # East of 19°E true north leans slightly west (~358.4 deg)
    assert 357.0 < formula_bearing < 360.0
    assert formula_bearing == pytest.approx(num_bearing, abs=0.05)

    # West of 19°E (Szczecin ~14.55°E) true north leans slightly east (>0, <5 deg)
    assert 0.5 < compute_epsg2180_north_angle_deg(53.4285, 14.5528) < 5.0


def test_offline_imports_geojson_wkt_gml_raster_pdf_and_magic_checks(tmp_path: Path) -> None:
    # 1. GeoJSON with EPSG:2180
    gj = {
        "type": "Feature",
        "crs": {"type": "name", "properties": {"name": "EPSG:2180"}},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[637400, 485900], [637420, 485900], [637420, 485930], [637400, 485930], [637400, 485900]]],
        },
        "properties": {"opis": "Kamienica Łódź"},
    }
    res_gj = import_site_context_bytes(
        "dzialka.geojson",
        json.dumps(gj, ensure_ascii=False).encode("utf-8"),
        owner_kind="building",
        owner_id="bld_1",
        parcel_teryt_id="146501_1.0001.1/2",
    )
    assert res_gj.record.verification_status == "unverified"
    assert res_gj.record.disclaimer_pl == GEOPORTAL_DISCLAIMER_PL
    assert res_gj.record.crs == "EPSG:2180"
    assert res_gj.record.bbox_epsg2180 == pytest.approx((637400.0, 485900.0, 637420.0, 485930.0))
    assert res_gj.record.north_angle_deg is not None
    assert res_gj.record.centroid_lat is not None and 52.0 < res_gj.record.centroid_lat < 52.5

    # Also reject malformed/non-2180 substring codes like EPSG:32180.
    gj_sub = {"type": "Polygon", "crs": {"type": "name", "properties": {"name": "EPSG:32180"}}, "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
    res_sub = import_site_context_bytes("sub.geojson", json.dumps(gj_sub).encode("utf-8"), owner_kind="building", owner_id="b1")
    assert res_sub.record.bbox_epsg2180 is None
    assert res_sub.record.north_angle_deg is None

    # 2. GeoJSON with UNKNOWN CRS -> never guesses bbox_epsg2180 or north_angle_deg!
    gj_nocrs = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [10, 0], [10, 10], [0, 0]]],
    }
    res_nocrs = import_site_context_bytes(
        "brak_crs.json",
        json.dumps(gj_nocrs).encode("utf-8"),
        owner_kind="building",
        owner_id="bld_1",
    )
    assert res_nocrs.record.crs is None
    assert res_nocrs.record.bbox_epsg2180 is None
    assert res_nocrs.record.north_angle_deg is None

    # 3. WKT with SRID=2180;
    wkt = "SRID=2180;POLYGON((637400 485900, 637410 485900, 637410 485910, 637400 485910, 637400 485900))"
    res_wkt = import_site_context_bytes("parcel.wkt", wkt.encode("utf-8"), owner_kind="unit", owner_id="u_1")
    assert res_wkt.record.crs == "EPSG:2180"
    assert res_wkt.record.bbox_epsg2180 is not None

    # 4. GML valid Polish XML
    gml = """<?xml version="1.0" encoding="UTF-8"?>
    <gml:Polygon xmlns:gml="http://www.opengis.net/gml/3.2" srsName="EPSG:2180">
      <gml:exterior><gml:LinearRing>
        <gml:posList>637400 485900 637415 485900 637415 485920 637400 485920 637400 485900</gml:posList>
      </gml:LinearRing></gml:exterior>
    </gml:Polygon>"""
    res_gml = import_site_context_bytes("bdot.gml", gml.encode("utf-8"), owner_kind="building", owner_id="bld_1")
    assert res_gml.record.crs == "EPSG:2180"
    assert res_gml.record.bbox_epsg2180 == pytest.approx((637400.0, 485900.0, 637415.0, 485920.0))

    # 5. PNG / JPEG / PDF valid + spoofed magic rejected
    assert import_site_context_bytes("orto.png", _make_png_bytes(), owner_kind="building", owner_id="b1").asset_content_type == "image/png"
    assert import_site_context_bytes("foto.jpg", _make_jpeg_bytes(), owner_kind="building", owner_id="b1").asset_content_type == "image/jpeg"
    assert import_site_context_bytes("mapa.pdf", _make_pdf_bytes(), owner_kind="building", owner_id="b1").asset_content_type == "application/pdf"

    with pytest.raises(GeoportalSecurityError):
        import_site_context_bytes("fake.png", b"<xml>not png</xml>", owner_kind="building", owner_id="b1")
    with pytest.raises(GeoportalSecurityError):
        import_site_context_bytes("fake.pdf", b"not pdf bytes", owner_kind="building", owner_id="b1")

    # 6. File read via import_site_context_file rejects symlinks
    real = tmp_path / "ok.wkt"
    real.write_text(wkt, encoding="utf-8")
    link = tmp_path / "link.wkt"
    link.symlink_to(real)
    assert import_site_context_file(real, owner_kind="building", owner_id="b1").record.crs == "EPSG:2180"
    with pytest.raises(GeoportalSecurityError):
        import_site_context_file(link, owner_kind="building", owner_id="b1")


def test_xml_utf16_bom_xxe_and_windows_reserved_names_blocked() -> None:
    xxe_payload = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><r>&xxe;</r>'
    for enc in ("utf-8", "utf-8-sig", "utf-16-le", "utf-16-be", "utf-32-le"):
        bom = {
            "utf-16-le": b"\xff\xfe",
            "utf-16-be": b"\xfe\xff",
            "utf-32-le": b"\xff\xfe\x00\x00",
        }.get(enc, b"")
        raw = bom + xxe_payload.encode(enc)
        with pytest.raises(GeoportalSecurityError) as exc_info:
            decode_xml_bytes_safely(raw)
        assert exc_info.value.code == "XML_XXE_BLOCKED"

    for bad_name in ("CON.geojson", "nul.xml", "COM1.png", "lpt9.pdf", "bad..name ", "a/b.png", "evil.exe"):
        with pytest.raises(GeoportalSecurityError):
            validate_context_filename(bad_name)


def test_network_disabled_by_default_and_ssrf_allowlist_redirect_defense() -> None:
    # allow_network=False MUST fail before opening any socket
    with pytest.raises(GeoportalNetworkDisabledError):
        fetch_uldk_parcel_by_id("146501_1.0001.1/2", owner_kind="building", owner_id="b1")
    with pytest.raises(GeoportalNetworkDisabledError):
        fetch_orthophoto_wms((637400.0, 485900.0, 637500.0, 486000.0), owner_kind="building", owner_id="b1")

    for bad_url in (
        "http://uldk.gugik.gov.pl/?request=GetParcelById",
        "https://evil.example.com/",
        "https://user:pass@uldk.gugik.gov.pl/",
        "https://uldk.gugik.gov.pl:8443/",
    ):
        with pytest.raises(GeoportalSecurityError):
            validate_geoportal_url(bad_url)

    # Non-global IPs (loopback, private, link-local, IPv4-mapped IPv6) blocked!
    for private_ip in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "::1", "::ffff:127.0.0.1"):
        with pytest.raises(GeoportalSecurityError) as exc_info:
            fetch_geoportal_bytes(
                "https://uldk.gugik.gov.pl/?request=GetParcelById",
                allow_network=True,
                _resolver=lambda _h, _p, ip=private_ip: ip,
                _connector=lambda h, ip, t: pytest.fail("Should never connect to non-global IP!"),
            )
        assert exc_info.value.code == "SSRF_BLOCKED"

    # Redirect to evil host MUST be blocked before connecting to second host!
    seen: list[tuple[str, str, str]] = []
    script = [_FakeResponse(302, b"", {"Location": "https://evil.example.com/steal"})]

    def _mk_conn(h: str, ip: str, _t: float) -> _FakeConnection:
        c = _FakeConnection(script, seen)
        c._host, c._ip = h, ip
        return c

    with pytest.raises(GeoportalSecurityError) as exc_info:
        fetch_geoportal_bytes(
            "https://uldk.gugik.gov.pl/?request=GetParcelById",
            allow_network=True,
            _resolver=lambda _h, _p: "91.223.135.1",
            _connector=_mk_conn,
        )
    assert exc_info.value.code == "FORBIDDEN_HOST"
    assert len(seen) == 1


def test_uldk_parser_and_orto_wms_111_protocol() -> None:
    # Check WMS 1.1.1 query parameters explicitly (never 1.3.0!)
    wms_url = build_orto_wms_111_url((637400.0, 485900.0, 637500.0, 486000.0), width_px=512, height_px=512)
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(wms_url).query)
    assert qs["VERSION"] == ["1.1.1"]
    assert qs["SRS"] == ["EPSG:2180"]
    assert "CRS" not in qs

    # ULDK URLs
    assert "request=GetParcelById" in build_uldk_parcel_by_id_url("146501_1.0001.1/2")
    assert "srid=2180" in build_uldk_parcel_by_xy_url(637400.0, 485900.0, srid=2180)
    with pytest.raises(GeoportalError):
        build_uldk_parcel_by_xy_url(1.0, 2.0, srid=3857)

    # ULDK status 0 with `|` and `SRID=2180;`
    raw_ok = (
        b"0\n"
        b"146501_1.0001.1/2|SRID=2180;POLYGON((637400 485900, 637420 485900, 637420 485920, 637400 485920, 637400 485900))\n"
    )
    p = parse_uldk_response(raw_ok)
    assert p.teryt_id == "146501_1.0001.1/2"
    assert p.crs == "EPSG:2180"
    assert p.bbox_epsg2180 == pytest.approx((637400.0, 485900.0, 637420.0, 485920.0))

    # ULDK status 0 with `;` separator and without SRID prefix
    raw_semi = b"0\n146501_1.0001.9/9;POLYGON((637400 485900, 637410 485900, 637410 485910, 637400 485900))\n"
    p2 = parse_uldk_response(raw_semi)
    assert p2.teryt_id == "146501_1.0001.9/9"

    # ULDK status -1 error
    with pytest.raises(GeoportalResponseError) as exc_info:
        parse_uldk_response(b"-1 brak wynikow\n")
    assert exc_info.value.code == "ULDK_NOT_FOUND"

    # ORTO WMS returning HTTP 200 XML ServiceExceptionReport must fail magic check!
    xml_err = b'<?xml version="1.0"?><ServiceExceptionReport><ServiceException>Bad BBOX</ServiceException></ServiceExceptionReport>'
    with pytest.raises(GeoportalResponseError) as exc_wms:
        fetch_orthophoto_wms(
            (637400.0, 485900.0, 637500.0, 486000.0),
            owner_kind="building",
            owner_id="b1",
            allow_network=True,
            _resolver=lambda _h, _p: "91.223.135.1",
            _connector=lambda h, ip, t: _FakeConnection([_FakeResponse(200, xml_err)], []),
        )
    assert exc_wms.value.code == "WMS_INVALID_IMAGE"

    # ORTO WMS returning valid PNG yields unverified SiteContextRecord + PNG asset
    png_data = _make_png_bytes(64, 64)
    res_orto = fetch_orthophoto_wms(
        (637400.0, 485900.0, 637500.0, 486000.0),
        owner_kind="building",
        owner_id="b1",
        width_px=64,
        height_px=64,
        allow_network=True,
        _resolver=lambda _h, _p: "91.223.135.1",
        _connector=lambda h, ip, t: _FakeConnection([_FakeResponse(200, png_data)], []),
    )
    assert res_orto.record.verification_status == "unverified"
    assert res_orto.asset_bytes == png_data
    assert res_orto.asset_content_type == "image/png"


def test_workspace_catalog_documents_context_storage_and_symlinks(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path)
    db_path = store.catalog_db_path()
    assert db_path == (tmp_path / "catalog" / "scan2plan.sqlite3").resolve()

    # Save & resolve document
    doc_rel, doc_abs, doc_sha = store.save_document_bytes("building", "bld_1", "protokół.pdf", _make_pdf_bytes())
    assert doc_rel.startswith("documents/building/bld_1/")
    assert store.resolve_document_path(doc_rel) == doc_abs
    assert len(doc_sha) == 64

    # Save & resolve context asset (hash-prefixed to avoid sanitization collisions)
    ctx_rel, ctx_abs, _ = store.save_context_asset_bytes("ctx_01", "orto.png", _make_png_bytes())
    assert ctx_rel.startswith("context/ctx_01/") and ctx_rel.endswith("_orto.png")
    assert store.resolve_context_asset_path(ctx_rel) == ctx_abs

    # Distinct content with same name creates distinct hash-prefixed file (zero silent overwrite)
    ctx_rel2, _, _ = store.save_context_asset_bytes("ctx_01", "orto.png", _make_png_bytes(80, 64))
    assert ctx_rel2 != ctx_rel

    # Reserved Windows filename & forbidden chars rejected
    for bad in ("CON.png", "bad:name.png"):
        with pytest.raises(WorkspaceSecurityError):
            store.save_context_asset_bytes("ctx_01", bad, _make_png_bytes())

    # Pre-normpath `..`, trailing slash, and trailing space rejected
    for bad_rel in (
        "documents/building/../unit/u1/x.pdf",
        f"{ctx_rel} ",
        f"{ctx_rel}/",
    ):
        with pytest.raises(WorkspaceSecurityError):
            store.resolve_context_asset_path(bad_rel) if bad_rel.startswith("context/") else store.resolve_document_path(bad_rel)

    # Symlinked -wal sidecar rejected by catalog_db_path()
    wal_sym = tmp_path / "catalog" / "scan2plan.sqlite3-wal"
    wal_sym.symlink_to(tmp_path / "real.png" if (tmp_path / "real.png").exists() else ctx_abs)
    with pytest.raises(WorkspaceSecurityError) as exc_wal:
        store.catalog_db_path()
    assert exc_wal.value.code == "SYMLINK_ESCAPE"
    wal_sym.unlink()

    # Per-segment symlink attack rejected (even inside workspace!)
    sym_dir = tmp_path / "context" / "ctx_sym"
    sym_dir.symlink_to(tmp_path / "context" / "ctx_01")
    with pytest.raises(WorkspaceSecurityError) as exc_sym:
        store.resolve_context_asset_path(f"context/ctx_sym/{Path(ctx_rel).name}")
    assert exc_sym.value.code == "SYMLINK_ESCAPE"


def test_audit_008b_fixes_gml_axes_360_nan_wkt_ssrf_and_trunc_png() -> None:
    # 1. GML 3.2 urn:ogc:def:crs:EPSG::4326 uses (lat, lon) axis order!
    gml_4326 = """<?xml version="1.0" encoding="UTF-8"?>
    <gml:Polygon xmlns:gml="http://www.opengis.net/gml/3.2" srsName="urn:ogc:def:crs:EPSG::4326">
      <gml:exterior><gml:LinearRing>
        <gml:posList>52.23 21.01 52.23 21.02 52.24 21.02 52.24 21.01 52.23 21.01</gml:posList>
      </gml:LinearRing></gml:exterior>
    </gml:Polygon>"""
    res_4326 = import_site_context_bytes("w.gml", gml_4326.encode("utf-8"), owner_kind="building", owner_id="b1")
    assert res_4326.record.centroid_lat == pytest.approx(52.235, abs=1e-4)
    assert res_4326.record.centroid_lon == pytest.approx(21.015, abs=1e-4)
    assert res_4326.record.north_angle_deg is not None and 357.0 < res_4326.record.north_angle_deg < 360.0

    # GML 3.2 srsDimension="3" on enclosing Polygon is inherited by posList cleanly.
    gml_3d_parent = """<?xml version="1.0" encoding="UTF-8"?>
    <root srsName="urn:ogc:def:crs:EPSG::4326">
      <gml:Polygon xmlns:gml="http://www.opengis.net/gml/3.2" srsName="EPSG:2180" srsDimension="3">
        <gml:exterior><gml:LinearRing>
          <gml:posList>637400 485900 100 637410 485900 100 637410 485910 100 637400 485900 100</gml:posList>
        </gml:LinearRing></gml:exterior>
      </gml:Polygon>
    </root>"""
    res_3d = import_site_context_bytes("d3.gml", gml_3d_parent.encode("utf-8"), owner_kind="building", owner_id="b1")
    assert res_3d.record.crs == "EPSG:2180"
    assert res_3d.record.bbox_epsg2180 == pytest.approx((637400.0, 485900.0, 637410.0, 485910.0))

    # GML NaN / non-numeric token rejected strictly (never silently dropped).
    gml_nan = """<?xml version="1.0" encoding="UTF-8"?>
    <gml:posList xmlns:gml="http://www.opengis.net/gml/3.2" srsName="EPSG:2180">637400 485900 NaN 637410 485910 637400 485900</gml:posList>"""
    with pytest.raises(GeoportalError):
        import_site_context_bytes("nan.gml", gml_nan.encode("utf-8"), owner_kind="building", owner_id="b1")

    # 2. north_angle_deg never returns 360.0!
    assert 0.0 <= compute_epsg2180_north_angle_deg(52.0, 19.0 + 1e-14) < 360.0

    # 3. GeoJSON NaN / Infinity rejected strictly + CRS conflict rejected.
    with pytest.raises(GeoportalError):
        import_site_context_bytes(
            "nan.geojson",
            b'{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1],[0,0]]],"properties":{"x":NaN}}',
            owner_kind="building",
            owner_id="b1",
        )
    with pytest.raises(GeoportalError) as exc_crs:
        import_site_context_bytes(
            "conflict.wkt",
            b"SRID=2180;POLYGON((637400 485900, 637410 485900, 637410 485910, 637400 485900))",
            owner_kind="building",
            owner_id="b1",
            crs="EPSG:4326",
        )
    assert exc_crs.value.code == "CRS_CONFLICT"

    # 4. ULDK comma + SRID=2180; splits properly (not on semicolon inside SRID=2180;).
    p_comma = parse_uldk_response(
        b"0\n146501_1.0001.1/2,SRID=2180;POLYGON((637400 485900, 637420 485900, 637420 485920, 637400 485900))\n"
    )
    assert p_comma.teryt_id == "146501_1.0001.1/2"

    # 5. WKT 3D / trailing garbage / non-numeric pair rejected.
    for bad_wkt in (
        b"POLYGON Z((0 0 1, 1 0 1, 1 1 1, 0 0 1))",
        b"POLYGON((0 0, 1 0, 1 1, 0 0)) GARBAGE",
        b"POLYGON((0 abc 0, 1 0, 1 1, 0 0))",
        b"POLYGON((0 0, 1 0, 1 1))",
    ):
        with pytest.raises(GeoportalResponseError):
            parse_uldk_response(b"0\n" + bad_wkt + b"\n")

    # 6. Multicast, NAT64 non-global, and IPv6 zone-ID blocked.
    for bad_ip in ("224.0.0.1", "64:ff9b::127.0.0.1", "fe80::1%eth0"):
        with pytest.raises(GeoportalSecurityError) as exc_ssrf:
            fetch_geoportal_bytes(
                "https://uldk.gugik.gov.pl/?request=GetParcelById",
                allow_network=True,
                _resolver=lambda _h, _p, ip=bad_ip: ip,
                _connector=lambda h, ip, t: pytest.fail("Should never connect!"),
            )
        assert exc_ssrf.value.code == "SSRF_BLOCKED"

    # 7. Truncated PNG rejected by im.load().
    trunc_png = _make_png_bytes(64, 64)[:50]
    with pytest.raises(GeoportalSecurityError) as exc_img:
        import_site_context_bytes("trunc.png", trunc_png, owner_kind="building", owner_id="b1")
    assert exc_img.value.code == "INVALID_IMAGE"

    # 8. Invalid XML encoding raises GeoportalError (not raw UnicodeDecodeError).
    with pytest.raises(GeoportalError):
        decode_xml_bytes_safely(b"\xff\x00\xfe")

    # 9. epsg2180_to_wgs84 domain guard rejects absurd coordinates.
    with pytest.raises(GeoportalError):
        epsg2180_to_wgs84(1e12, 500000.0)


class _RaisingConnection:
    def __init__(self, exc: BaseException, where: str) -> None:
        self._exc = exc
        self._where = where

    def request(self, method: str, target: str, headers: dict[str, str] | None = None) -> None:
        if self._where == "request":
            raise self._exc

    def getresponse(self) -> _FakeResponse:
        raise self._exc

    def close(self) -> None:
        return None


def test_live_transport_failures_become_structured_geoportal_errors() -> None:
    """Live test showed ULDK read timeout leaked as raw TimeoutError (HTTP 500 in API)."""
    import http.client
    import ssl

    cases = [
        (TimeoutError("The read operation timed out"), "getresponse", "NETWORK_TIMEOUT"),
        (TimeoutError("timed out"), "request", "NETWORK_TIMEOUT"),
        (ConnectionResetError(104, "Connection reset by peer"), "getresponse", "NETWORK_ERROR"),
        (ssl.SSLCertVerificationError("certificate verify failed"), "request", "TLS_ERROR"),
        (http.client.RemoteDisconnected("closed"), "getresponse", "NETWORK_ERROR"),
    ]
    for exc, where, expected_code in cases:
        with pytest.raises(GeoportalResponseError) as info:
            fetch_geoportal_bytes(
                "https://uldk.gugik.gov.pl/?request=GetParcelById",
                allow_network=True,
                _resolver=lambda _h, _p: "91.223.135.1",
                _connector=lambda _h, _ip, _t, e=exc, w=where: _RaisingConnection(e, w),
            )
        assert info.value.code == expected_code, (exc, info.value.code)
        assert "/home/" not in str(info.value)


def test_uldk_urls_keep_literal_commas_required_by_live_server() -> None:
    """Live: ULDK GetParcelByXY hangs on %2C in `xy`; literal commas answer in <1 s."""
    from scan2plan.geoportal import build_uldk_parcel_by_id_url, build_uldk_parcel_by_xy_url

    url_xy = build_uldk_parcel_by_xy_url(677046.0, 481593.0, srid=2180)
    assert "xy=677046.0,481593.0,2180" in url_xy
    assert "%2C" not in url_xy
    assert "result=teryt,geom_wkt" in url_xy
    url_id = build_uldk_parcel_by_id_url("141201_1.0001.6509")
    assert "%2C" not in url_id

    from scan2plan.geoportal import build_orto_wms_111_url

    url_wms = build_orto_wms_111_url((677000.0, 481540.0, 677100.0, 481640.0), width_px=512, height_px=512)
    assert "BBOX=677000.000,481540.000,677100.000,481640.000" in url_wms
    assert "%2C" not in url_wms
