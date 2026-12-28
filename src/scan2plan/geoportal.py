"""Offline site-context importer and opt-in GUGiK/Geoportal HTTPS client (v0.8 – TASK 008B).

Security & data-integrity guarantees:
- Offline-first: ``allow_network=False`` by default; zero sockets opened unless explicitly enabled.
- Zero paid API keys and zero new mandatory dependencies (pure stdlib + existing Pillow/pypdf).
- Strict HTTPS allow-list (``uldk.gugik.gov.pl``, ``mapy.geoportal.gov.pl``), no credentials/custom ports,
  DNS resolution checked with ``ip.is_global`` for EVERY record, pinned-IP TLS with SNI/hostname
  verification (defeats DNS rebinding), manual validated redirects (max 3), timeout and byte caps.
- Orthophoto strictly uses **WMS 1.1.1** (``SRS=EPSG:2180&BBOX=minX,minY,maxX,maxY``) to avoid
  WMS 1.3.0 inverted axis order returning blank tiles.
- ``BDOT10k`` and full building footprints are handled via offline import (``.geojson``, ``.json``,
  ``.gml``, ``.xml``, ``.wkt``, ``.png``, ``.jpg``, ``.jpeg``, ``.pdf``) — GUGiK WFS ``NoweBudynki``
  only lists new buildings, not historic tenements.
- XML/GML parsing handles UTF-32/UTF-16/UTF-8 BOMs and rejects ``<!DOCTYPE``, ``<!ENTITY``,
  ``SYSTEM``, ``PUBLIC`` before ``ElementTree.fromstring``.
- Every returned ``SiteContextRecord`` is locked to ``verification_status="unverified"`` and carries
  ``GEOPORTAL_DISCLAIMER_PL``. Unknown CRS/dimensions stay ``None`` (never guessed).
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import stat
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from scan2plan.property_models import (
    GEOPORTAL_DISCLAIMER_PL,
    OwnerKind,
    SiteContextRecord,
    SiteContextSourceKind,
)
from scan2plan.underlay_import import _PILLOW_LIMIT_LOCK, MAX_UNDERLAY_PIXELS

ALLOWED_GEOPORTAL_HOSTS: frozenset[str] = frozenset(
    {
        "uldk.gugik.gov.pl",
        "mapy.geoportal.gov.pl",
    }
)
ULDK_ENDPOINT: str = "https://uldk.gugik.gov.pl/"
ORTO_WMS_ENDPOINT: str = (
    "https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WMS/StandardResolution"
)

MAX_SITE_CONTEXT_BYTES: int = 10 * 1024 * 1024  # 10 MB safety guard
MAX_GEOPORTAL_REDIRECTS: int = 3
DEFAULT_GEOPORTAL_TIMEOUT_S: float = 15.0
MAX_GEOPORTAL_TIMEOUT_S: float = 30.0
MAX_WKT_VERTICES: int = 100_000
MIN_ORTO_PX: int = 64
MAX_ORTO_PX: int = 2048
SUPPORTED_CONTEXT_EXTENSIONS: frozenset[str] = frozenset(
    {".geojson", ".json", ".gml", ".xml", ".wkt", ".png", ".jpg", ".jpeg", ".pdf"}
)

_WINDOWS_RESERVED_STEMS: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PDF_MAGIC = b"%PDF-"
_DANGEROUS_XML_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_DANGEROUS_XML_KEYWORD_RE = re.compile(r"<!\s*ENTITY[^>]+(?:SYSTEM|PUBLIC)\b", re.IGNORECASE)
_SRID_PREFIX_RE = re.compile(r"\ASRID\s*=\s*(\d+)\s*;\s*", re.IGNORECASE)
_ULDK_SPLIT_RE = re.compile(
    r"\A([^|;\t,]+?)\s*[|;\t,]\s*((?:SRID\s*=\s*\d+\s*;\s*)?(?:MULTI)?POLYGON\b.*)\Z",
    re.IGNORECASE | re.DOTALL,
)
_WKT_TOP_RE = re.compile(r"\A(POLYGON|MULTIPOLYGON)\s*(\(.*\))\Z", re.IGNORECASE | re.DOTALL)
_SAFE_TERYT_RE = re.compile(r"\A[0-9A-Za-z._/\- ]{3,80}\Z")
_NUM_TOKEN = r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_NUM_RE = re.compile(_NUM_TOKEN)
_WKT_PAIR_RE = re.compile(rf"\A\s*({_NUM_TOKEN})\s+({_NUM_TOKEN})\s*\Z")
_FORBIDDEN_FILENAME_CHARS = frozenset(':*?"<>|')
_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
_MAX_PDF_CONTEXT_PAGES = 500
_EXACT_EPSG2180_RE = re.compile(
    r"\A(?:EPSG:2180|urn:ogc:def:crs:EPSG::2180|https?://www\.opengis\.net/def/crs/EPSG/0/2180)\Z",
    re.IGNORECASE,
)
_EXACT_EPSG4326_RE = re.compile(
    r"\A(?:EPSG:4326|urn:ogc:def:crs:EPSG::4326|https?://www\.opengis\.net/def/crs/EPSG/0/4326)\Z",
    re.IGNORECASE,
)
_EXACT_CRS84_RE = re.compile(
    r"\A(?:CRS84|OGC:CRS84|urn:ogc:def:crs:OGC:1\.3:CRS84|https?://www\.opengis\.net/def/crs/OGC/1\.3/CRS84)\Z",
    re.IGNORECASE,
)
_OGC_AXIS_ORDER_RE = re.compile(
    r"\A(?:urn:ogc:def:crs:EPSG::|https?://www\.opengis\.net/def/crs/EPSG/0/)(?:2180|4326)\Z",
    re.IGNORECASE,
)

# GRS80 / EPSG:2180 (PUWG 1992) Transverse Mercator constants
_GRS80_A = 6378137.0
_GRS80_F = 1.0 / 298.257222101
_GRS80_E2 = 2.0 * _GRS80_F - _GRS80_F * _GRS80_F
_GRS80_EP2 = _GRS80_E2 / (1.0 - _GRS80_E2)
_PUWG92_K0 = 0.9993
_PUWG92_LON0_DEG = 19.0
_PUWG92_FE = 500000.0
_PUWG92_FN = -5300000.0


class GeoportalError(ValueError):
    """Base error for offline import and opt-in GUGiK/Geoportal operations."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class GeoportalNetworkDisabledError(GeoportalError):
    """Raised when an online GUGiK/Geoportal fetch is attempted while allow_network=False."""


class GeoportalSecurityError(GeoportalError):
    """Raised on SSRF, disallowed host/scheme, unsafe redirect, XXE, or file-type violation."""


class GeoportalResponseError(GeoportalError):
    """Raised on invalid/empty/error responses from ULDK or ORTO WMS services."""


@dataclass(frozen=True, slots=True)
class SiteContextImportResult:
    """Typed output of an offline import or opt-in GUGiK fetch."""

    record: SiteContextRecord
    asset_bytes: bytes | None = None
    asset_filename: str | None = None
    asset_content_type: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedUldkParcel:
    """Structured parcel geometry extracted from a ULDK GetParcel* response."""

    teryt_id: str | None
    crs: str
    geometry_geojson: dict[str, Any]
    bbox_epsg2180: tuple[float, float, float, float] | None
    bbox_wgs84: tuple[float, float, float, float] | None
    centroid_lat: float | None
    centroid_lon: float | None
    north_angle_deg: float | None


# ---------------------------------------------------------------------------
# Pure stdlib GRS80 <-> EPSG:2180 (PUWG 1992) Transverse Mercator math
# ---------------------------------------------------------------------------


def _meridional_arc(lat_rad: float) -> float:
    e2 = _GRS80_E2
    e4 = e2 * e2
    e6 = e4 * e2
    return _GRS80_A * (
        (1.0 - e2 / 4.0 - 3.0 * e4 / 64.0 - 5.0 * e6 / 256.0) * lat_rad
        - (3.0 * e2 / 8.0 + 3.0 * e4 / 32.0 + 45.0 * e6 / 1024.0) * math.sin(2.0 * lat_rad)
        + (15.0 * e4 / 256.0 + 45.0 * e6 / 1024.0) * math.sin(4.0 * lat_rad)
        - (35.0 * e6 / 3072.0) * math.sin(6.0 * lat_rad)
    )


def wgs84_to_epsg2180(lat_deg: float, lon_deg: float) -> tuple[float, float]:
    """Convert WGS84 (lat, lon degrees) to PUWG 1992 / EPSG:2180 (Easting, Northing meters)."""
    if not (math.isfinite(lat_deg) and math.isfinite(lon_deg)):
        raise GeoportalError("INVALID_COORDS", "Współrzędne WGS84 muszą być skończonymi liczbami.")
    if not (-90.0 <= lat_deg <= 90.0 and -180.0 <= lon_deg <= 180.0):
        raise GeoportalError("INVALID_COORDS", "Współrzędne WGS84 wykraczają poza dozwolony zakres.")
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    lon0 = math.radians(_PUWG92_LON0_DEG)
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    tan_lat = math.tan(lat)
    n_val = _GRS80_A / math.sqrt(1.0 - _GRS80_E2 * sin_lat * sin_lat)
    t_val = tan_lat * tan_lat
    c_val = _GRS80_EP2 * cos_lat * cos_lat
    a_val = (lon - lon0) * cos_lat
    m_val = _meridional_arc(lat)

    easting = _PUWG92_FE + _PUWG92_K0 * n_val * (
        a_val
        + (1.0 - t_val + c_val) * (a_val**3) / 6.0
        + (5.0 - 18.0 * t_val + t_val * t_val + 72.0 * c_val - 58.0 * _GRS80_EP2)
        * (a_val**5)
        / 120.0
    )
    northing = _PUWG92_FN + _PUWG92_K0 * (
        m_val
        + n_val
        * tan_lat
        * (
            (a_val * a_val) / 2.0
            + (5.0 - t_val + 9.0 * c_val + 4.0 * c_val * c_val) * (a_val**4) / 24.0
            + (61.0 - 58.0 * t_val + t_val * t_val + 600.0 * c_val - 330.0 * _GRS80_EP2)
            * (a_val**6)
            / 720.0
        )
    )
    return (easting, northing)


def epsg2180_to_wgs84(easting_m: float, northing_m: float) -> tuple[float, float]:
    """Convert PUWG 1992 / EPSG:2180 (Easting, Northing meters) to WGS84 (lat, lon degrees)."""
    if not (math.isfinite(easting_m) and math.isfinite(northing_m)):
        raise GeoportalError("INVALID_COORDS", "Współrzędne EPSG:2180 muszą być skończonymi liczbami.")
    if abs(easting_m) > 2_000_000.0 or not (-10_000_000.0 <= northing_m <= 10_000_000.0):
        raise GeoportalError(
            "INVALID_COORDS",
            f"Współrzędne EPSG:2180 poza rozsądnym zakresem odwzorowania ({easting_m}, {northing_m}).",
        )
    x = easting_m - _PUWG92_FE
    y = northing_m - _PUWG92_FN
    e2 = _GRS80_E2
    e1 = (1.0 - math.sqrt(1.0 - e2)) / (1.0 + math.sqrt(1.0 - e2))
    m_val = y / _PUWG92_K0
    mu = m_val / (
        _GRS80_A * (1.0 - e2 / 4.0 - 3.0 * e2 * e2 / 64.0 - 5.0 * (e2**3) / 256.0)
    )
    phi1 = (
        mu
        + (3.0 * e1 / 2.0 - 27.0 * (e1**3) / 32.0) * math.sin(2.0 * mu)
        + (21.0 * e1 * e1 / 16.0 - 55.0 * (e1**4) / 32.0) * math.sin(4.0 * mu)
        + (151.0 * (e1**3) / 96.0) * math.sin(6.0 * mu)
        + (1097.0 * (e1**4) / 512.0) * math.sin(8.0 * mu)
    )
    sin_p = math.sin(phi1)
    cos_p = math.cos(phi1)
    if abs(cos_p) <= 1e-12:
        raise GeoportalError("INVALID_COORDS", "Współrzędne EPSG:2180 w obszarze bieguna są nieobsługiwane.")
    tan_p = math.tan(phi1)
    c1 = _GRS80_EP2 * cos_p * cos_p
    t1 = tan_p * tan_p
    n1 = _GRS80_A / math.sqrt(1.0 - e2 * sin_p * sin_p)
    r1 = _GRS80_A * (1.0 - e2) / ((1.0 - e2 * sin_p * sin_p) ** 1.5)
    d_val = x / (n1 * _PUWG92_K0)

    lat_rad = phi1 - (n1 * tan_p / r1) * (
        (d_val * d_val) / 2.0
        - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * c1 * c1 - 9.0 * _GRS80_EP2) * (d_val**4) / 24.0
        + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * t1 * t1 - 252.0 * _GRS80_EP2 - 3.0 * c1 * c1)
        * (d_val**6)
        / 720.0
    )
    lon_rad = math.radians(_PUWG92_LON0_DEG) + (
        d_val
        - (1.0 + 2.0 * t1 + c1) * (d_val**3) / 6.0
        + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * c1 * c1 + 8.0 * _GRS80_EP2 + 24.0 * t1 * t1)
        * (d_val**5)
        / 120.0
    ) / cos_p
    return (math.degrees(lat_rad), math.degrees(lon_rad))


def compute_epsg2180_north_angle_deg(lat_deg: float, lon_deg: float) -> float:
    """Return bearing of true north clockwise from EPSG:2180 grid north (+Y), in [0, 360).

    East of the 19°E central meridian, meridians converge west of grid north (small negative
    angle, wrapped into [350°, 360°)); west of 19°E, true north leans east of grid north.
    """
    if not (math.isfinite(lat_deg) and math.isfinite(lon_deg)):
        raise GeoportalError("INVALID_COORDS", "Współrzędne do obliczenia północy muszą być skończone.")
    gamma_deg = (lon_deg - _PUWG92_LON0_DEG) * math.sin(math.radians(lat_deg))
    angle = (-gamma_deg) % 360.0
    if angle >= 360.0 or angle <= 0.0:
        return 0.0
    return angle


# ---------------------------------------------------------------------------
# Security validators (filenames, XML/XXE, magic bytes, URL/SSRF)
# ---------------------------------------------------------------------------


def validate_context_filename(filename: str) -> str:
    """Validate an import filename against traversal, control chars, and Windows reserved names."""
    if not filename or not filename.strip():
        raise GeoportalSecurityError("INVALID_FILENAME", "Nazwa pliku kontekstu nie może być pusta.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in filename):
        raise GeoportalSecurityError("INVALID_FILENAME", "Nazwa pliku zawiera niedozwolone znaki sterujące.")
    if "/" in filename or "\\" in filename or filename in (".", ".."):
        raise GeoportalSecurityError("INVALID_FILENAME", "Nazwa pliku nie może zawierać separatorów ścieżek.")
    if any(ch in _FORBIDDEN_FILENAME_CHARS for ch in filename):
        raise GeoportalSecurityError("INVALID_FILENAME", "Nazwa pliku zawiera niedozwolony znak systemowy.")
    if filename.endswith((" ", ".")):
        raise GeoportalSecurityError("INVALID_FILENAME", "Nazwa pliku nie może kończyć się spacją ani kropką.")
    stem = filename.split(".", 1)[0].strip().upper()
    if stem in _WINDOWS_RESERVED_STEMS:
        raise GeoportalSecurityError(
            "RESERVED_FILENAME",
            f"Nazwa pliku '{filename}' jest zastrzeżona przez system operacyjny.",
        )
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_CONTEXT_EXTENSIONS:
        raise GeoportalSecurityError(
            "UNSUPPORTED_EXTENSION",
            f"Nieobsługiwane rozszerzenie pliku kontekstu: '{ext or '<brak>'}'. "
            f"Dozwolone: {', '.join(sorted(SUPPORTED_CONTEXT_EXTENSIONS))}.",
        )
    return filename


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now_utc_iso() -> str:
    return datetime.now(UTC).isoformat()


def _make_context_id(prefix: str = "ctx") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def decode_xml_bytes_safely(raw_bytes: bytes) -> str:
    """Decode XML/GML respecting UTF-32/UTF-16/UTF-8 BOMs and block DTD/XXE declarations."""
    if not raw_bytes:
        raise GeoportalError("EMPTY_FILE", "Plik XML/GML jest pusty.")
    try:
        if raw_bytes.startswith(b"\xff\xfe\x00\x00"):
            text = raw_bytes.decode("utf-32-le")
        elif raw_bytes.startswith(b"\x00\x00\xfe\xff"):
            text = raw_bytes.decode("utf-32-be")
        elif raw_bytes.startswith(b"\xff\xfe"):
            text = raw_bytes.decode("utf-16-le")
        elif raw_bytes.startswith(b"\xfe\xff"):
            text = raw_bytes.decode("utf-16-be")
        elif raw_bytes.startswith(b"\xef\xbb\xbf"):
            text = raw_bytes.decode("utf-8-sig")
        elif b"\x00<\x00?" in raw_bytes[:32]:
            text = raw_bytes.decode("utf-16-be")
        elif b"<\x00?\x00" in raw_bytes[:32]:
            text = raw_bytes.decode("utf-16-le")
        else:
            text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GeoportalError("INVALID_XML", f"Nieprawidłowe kodowanie znaków pliku XML/GML: {exc}") from exc

    if "\x00" in text:
        raise GeoportalSecurityError("XML_SECURITY_ERROR", "Plik XML/GML zawiera niedozwolony bajt NUL.")
    if _DANGEROUS_XML_RE.search(text) or _DANGEROUS_XML_KEYWORD_RE.search(text):
        raise GeoportalSecurityError(
            "XML_XXE_BLOCKED",
            "Zablokowano niebezpieczną deklarację DTD/ENTITY (ochrona XXE) w pliku XML/GML.",
        )
    return text


def _validate_raster_or_pdf_magic(ext: str, raw_bytes: bytes) -> str:
    """Validate file signature and structural readability for PNG, JPEG, and PDF."""
    if ext == ".png":
        if not raw_bytes.startswith(_PNG_MAGIC):
            raise GeoportalSecurityError("INVALID_MAGIC_BYTES", "Plik PNG nie posiada poprawnej sygnatury PNG.")
        with _PILLOW_LIMIT_LOCK:
            old_limit = Image.MAX_IMAGE_PIXELS
            Image.MAX_IMAGE_PIXELS = MAX_UNDERLAY_PIXELS
            try:
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    if im.format != "PNG":
                        raise GeoportalSecurityError("INVALID_MAGIC_BYTES", "Zawartość pliku nie jest obrazem PNG.")
                    if im.size[0] * im.size[1] > MAX_UNDERLAY_PIXELS:
                        raise GeoportalSecurityError("FILE_TOO_LARGE", "Obraz PNG przekracza limit pikseli.")
                    im.load()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                raise GeoportalSecurityError("INVALID_IMAGE", f"Nieprawidłowy obraz PNG: {exc}") from exc
            finally:
                Image.MAX_IMAGE_PIXELS = old_limit
        return "image/png"

    if ext in (".jpg", ".jpeg"):
        if not raw_bytes.startswith(_JPEG_MAGIC):
            raise GeoportalSecurityError("INVALID_MAGIC_BYTES", "Plik JPG nie posiada poprawnej sygnatury JPEG.")
        with _PILLOW_LIMIT_LOCK:
            old_limit = Image.MAX_IMAGE_PIXELS
            Image.MAX_IMAGE_PIXELS = MAX_UNDERLAY_PIXELS
            try:
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    if im.format != "JPEG":
                        raise GeoportalSecurityError("INVALID_MAGIC_BYTES", "Zawartość pliku nie jest obrazem JPEG.")
                    if im.size[0] * im.size[1] > MAX_UNDERLAY_PIXELS:
                        raise GeoportalSecurityError("FILE_TOO_LARGE", "Obraz JPEG przekracza limit pikseli.")
                    im.load()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                raise GeoportalSecurityError("INVALID_IMAGE", f"Nieprawidłowy obraz JPEG: {exc}") from exc
            finally:
                Image.MAX_IMAGE_PIXELS = old_limit
        return "image/jpeg"

    if ext == ".pdf":
        if not raw_bytes.startswith(_PDF_MAGIC):
            raise GeoportalSecurityError("INVALID_MAGIC_BYTES", "Plik PDF nie posiada poprawnej sygnatury %PDF-.")
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            if reader.is_encrypted:
                raise GeoportalSecurityError("INVALID_PDF", "Plik PDF jest zaszyfrowany.")
            page_count = len(reader.pages)
            if page_count < 1:
                raise GeoportalSecurityError("INVALID_PDF", "Plik PDF nie zawiera żadnej strony.")
            if page_count > _MAX_PDF_CONTEXT_PAGES:
                raise GeoportalSecurityError(
                    "FILE_TOO_LARGE",
                    f"Plik PDF przekracza maksymalny limit stron ({_MAX_PDF_CONTEXT_PAGES}).",
                )
        except GeoportalSecurityError:
            raise
        except (PdfReadError, OSError, ValueError, KeyError, RecursionError) as exc:
            raise GeoportalSecurityError("INVALID_PDF", f"Nie można odczytać pliku PDF: {exc}") from exc
        return "application/pdf"

    raise GeoportalSecurityError("UNSUPPORTED_EXTENSION", f"Nieobsługiwany format binarny: '{ext}'.")


# ---------------------------------------------------------------------------
# Geometry helpers (WKT / GeoJSON / GML)
# ---------------------------------------------------------------------------


def _bbox_and_centroid_from_coords(
    pts: list[tuple[float, float]],
) -> tuple[tuple[float, float, float, float], tuple[float, float]]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    # Remove duplicate closing vertex when computing simple vertex centroid
    uniq = pts[:-1] if len(pts) > 2 and pts[0] == pts[-1] else pts
    cx = sum(p[0] for p in uniq) / len(uniq)
    cy = sum(p[1] for p in uniq) / len(uniq)
    return bbox, (cx, cy)


def _canonicalize_crs(crs: str | None) -> str | None:
    if crs is None:
        return None
    cleaned = crs.strip()
    if not cleaned:
        return None
    if _EXACT_EPSG2180_RE.fullmatch(cleaned):
        return "EPSG:2180"
    if _EXACT_EPSG4326_RE.fullmatch(cleaned) or _EXACT_CRS84_RE.fullmatch(cleaned):
        return "EPSG:4326"
    return cleaned[:64]


def _resolve_crs_conflict(caller_crs: str | None, embedded_crs: str | None) -> str | None:
    c_norm = _canonicalize_crs(caller_crs)
    e_norm = _canonicalize_crs(embedded_crs)
    if c_norm is not None and e_norm is not None and c_norm != e_norm:
        raise GeoportalError(
            "CRS_CONFLICT",
            f"Sprzeczny układ współrzędnych: podano '{caller_crs}', a plik zawiera '{embedded_crs}'.",
        )
    return e_norm or c_norm


def _derive_geo_metadata(
    pts: list[tuple[float, float]],
    crs: str | None,
) -> tuple[
    tuple[float, float, float, float] | None,
    tuple[float, float, float, float] | None,
    float | None,
    float | None,
    float | None,
]:
    if not pts:
        return None, None, None, None, None
    bbox, (cx, cy) = _bbox_and_centroid_from_coords(pts)
    norm_crs = _canonicalize_crs(crs)
    if norm_crs == "EPSG:2180":
        lat_min, lon_min = epsg2180_to_wgs84(bbox[0], bbox[1])
        lat_max, lon_max = epsg2180_to_wgs84(bbox[2], bbox[3])
        c_lat, c_lon = epsg2180_to_wgs84(cx, cy)
        bbox_wgs = (
            min(lon_min, lon_max),
            min(lat_min, lat_max),
            max(lon_min, lon_max),
            max(lat_min, lat_max),
        )
        north = compute_epsg2180_north_angle_deg(c_lat, c_lon)
        return bbox, bbox_wgs, c_lat, c_lon, north
    if norm_crs == "EPSG:4326":
        e_min, n_min = wgs84_to_epsg2180(bbox[1], bbox[0])
        e_max, n_max = wgs84_to_epsg2180(bbox[3], bbox[2])
        bbox_2180 = (
            min(e_min, e_max),
            min(n_min, n_max),
            max(e_min, e_max),
            max(n_min, n_max),
        )
        north = compute_epsg2180_north_angle_deg(cy, cx)
        return bbox_2180, bbox, cy, cx, north
    # Unknown CRS: never guess bbox_epsg2180 / bbox_wgs84 / north_angle_deg!
    return None, None, None, None, None


def _split_top_level_parens(text: str) -> list[str]:
    groups: list[str] = []
    depth = 0
    start: int | None = None
    for idx, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = idx + 1
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise GeoportalResponseError("INVALID_WKT", "Nieprawidłowe nawiasy w geometrii WKT.")
            if depth == 0 and start is not None:
                groups.append(text[start:idx])
                start = None
    if depth != 0:
        raise GeoportalResponseError("INVALID_WKT", "Niezamknięte nawiasy w geometrii WKT.")
    return groups


def _parse_wkt_ring(ring_text: str, vertex_budget: list[int]) -> list[list[float]]:
    coords: list[list[float]] = []
    for raw_pair in ring_text.split(","):
        pair_match = _WKT_PAIR_RE.fullmatch(raw_pair)
        if not pair_match:
            raise GeoportalResponseError(
                "INVALID_WKT", "Nieprawidłowa para współrzędnych 2D w WKT (odrzucamy Z/M/śmieci)."
            )
        x, y = float(pair_match.group(1)), float(pair_match.group(2))
        if not (math.isfinite(x) and math.isfinite(y)):
            raise GeoportalResponseError("INVALID_WKT", "Nieskończona współrzędna w WKT.")
        vertex_budget[0] += 1
        if vertex_budget[0] > MAX_WKT_VERTICES:
            raise GeoportalSecurityError("GEOMETRY_TOO_LARGE", "Geometria WKT przekracza limit wierzchołków.")
        coords.append([x, y])
    if len(coords) < 4 or coords[0] != coords[-1]:
        raise GeoportalResponseError(
            "INVALID_WKT", "Pierścień WKT musi być zamknięty i zawierać co najmniej 4 punkty."
        )
    return coords


def parse_wkt_geometry(wkt_raw: str) -> tuple[str | None, dict[str, Any], list[tuple[float, float]]]:
    """Parse strict 2D WKT POLYGON / MULTIPOLYGON (optional ``SRID=...;`` prefix) to GeoJSON."""
    text = wkt_raw.strip()
    crs: str | None = None
    srid_match = _SRID_PREFIX_RE.match(text)
    if srid_match:
        crs = f"EPSG:{srid_match.group(1)}"
        text = text[srid_match.end() :].strip()

    top_match = _WKT_TOP_RE.fullmatch(text)
    if not top_match:
        raise GeoportalResponseError(
            "INVALID_WKT",
            "Nieobsługiwany lub nieprawidłowy zapis WKT (wymagany czysty 2D POLYGON lub MULTIPOLYGON).",
        )
    geom_kind = top_match.group(1).upper()
    body = top_match.group(2)
    outer = _split_top_level_parens(body)
    if len(outer) != 1:
        raise GeoportalResponseError("INVALID_WKT", f"Nieprawidłowa definicja {geom_kind} WKT.")

    budget = [0]
    flat_pts: list[tuple[float, float]] = []

    if geom_kind == "POLYGON":
        rings = [_parse_wkt_ring(g, budget) for g in _split_top_level_parens(outer[0])]
        if not rings:
            raise GeoportalResponseError("INVALID_WKT", "Pusty POLYGON WKT.")
        for ring in rings:
            flat_pts.extend((p[0], p[1]) for p in ring)
        return crs, {"type": "Polygon", "coordinates": rings}, flat_pts

    polys: list[list[list[list[float]]]] = []
    for poly_grp in _split_top_level_parens(outer[0]):
        rings = [_parse_wkt_ring(rg, budget) for rg in _split_top_level_parens(poly_grp)]
        if not rings:
            raise GeoportalResponseError("INVALID_WKT", "Pusty element w MULTIPOLYGON WKT.")
        polys.append(rings)
        for ring in rings:
            flat_pts.extend((p[0], p[1]) for p in ring)
    if not polys:
        raise GeoportalResponseError("INVALID_WKT", "Pusty MULTIPOLYGON WKT.")
    return crs, {"type": "MultiPolygon", "coordinates": polys}, flat_pts


def _collect_geojson_coords(obj: Any, out: list[tuple[float, float]]) -> None:
    if isinstance(obj, dict):
        gtype = obj.get("type")
        if gtype == "FeatureCollection":
            for feat in obj.get("features") or ():
                _collect_geojson_coords(feat, out)
        elif gtype == "Feature":
            _collect_geojson_coords(obj.get("geometry"), out)
        elif gtype == "GeometryCollection":
            for geom in obj.get("geometries") or ():
                _collect_geojson_coords(geom, out)
        elif "coordinates" in obj:
            _walk_coord_arrays(obj["coordinates"], out)


def _walk_coord_arrays(node: Any, out: list[tuple[float, float]]) -> None:
    if not isinstance(node, list) or not node:
        return
    if isinstance(node[0], (int, float)) and not isinstance(node[0], bool) and len(node) >= 2:
        x, y = float(node[0]), float(node[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise GeoportalError("INVALID_COORDS", "GeoJSON zawiera nieskończoną współrzędną.")
        if len(out) >= MAX_WKT_VERTICES:
            raise GeoportalSecurityError("GEOMETRY_TOO_LARGE", "GeoJSON przekracza limit wierzchołków.")
        out.append((x, y))
        return
    for item in node:
        _walk_coord_arrays(item, out)


def _extract_geojson_crs(data: dict[str, Any]) -> str | None:
    crs_obj = data.get("crs")
    if isinstance(crs_obj, dict):
        props = crs_obj.get("properties")
        if isinstance(props, dict) and isinstance(props.get("name"), str):
            return _canonicalize_crs(props["name"])
    return None


def _reject_json_constant(token: str) -> Any:
    raise GeoportalError("INVALID_JSON", f"Plik JSON/GeoJSON zawiera niedozwoloną wartość: {token}.")


def _parse_gml_safely(xml_text: str) -> tuple[str | None, list[tuple[float, float]]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise GeoportalError("INVALID_XML", f"Nieprawidłowy plik XML/GML: {exc}") from exc

    pts: list[tuple[float, float]] = []
    seen_crs: str | None = None
    # Iterative DFS preserves inherited srsName and srsDimension from enclosing elements.
    stack: list[tuple[ET.Element, str, int]] = [(root, "", 2)]
    while stack:
        elem, parent_srs, parent_dim = stack.pop()
        raw_srs = elem.attrib.get("srsName")
        active_srs = raw_srs.strip() if raw_srs and raw_srs.strip() else parent_srs
        dim_raw = elem.attrib.get("srsDimension")
        active_dim = parent_dim
        if dim_raw is not None:
            try:
                active_dim = int(dim_raw)
            except ValueError as exc:
                raise GeoportalError("INVALID_XML", f"Nieprawidłowy srsDimension w GML: '{dim_raw}'.") from exc
            if active_dim not in (2, 3):
                raise GeoportalError("INVALID_XML", f"Nieobsługiwany wymiar srsDimension={active_dim} w GML.")

        local = elem.tag.split("}", 1)[-1]
        if local in ("posList", "pos", "lowerCorner", "upperCorner") and elem.text and elem.text.strip():
            tokens = elem.text.split()
            nums: list[float] = []
            for tok in tokens:
                try:
                    val = float(tok)
                except ValueError as exc:
                    raise GeoportalError("INVALID_COORDS", f"Nieprawidłowa współrzędna GML: '{tok}'.") from exc
                if not math.isfinite(val):
                    raise GeoportalError("INVALID_COORDS", f"Nieskończona współrzędna GML: '{tok}'.")
                nums.append(val)
            if len(nums) < active_dim or len(nums) % active_dim != 0:
                raise GeoportalError(
                    "INVALID_COORDS",
                    f"Liczba współrzędnych w elemencie GML '{local}' ({len(nums)}) nie jest wielokrotnością wymiaru {active_dim}.",
                )
            if active_srs:
                canon = _canonicalize_crs(active_srs)
                if seen_crs is None:
                    seen_crs = canon
                elif canon != seen_crs:
                    raise GeoportalError(
                        "CRS_CONFLICT",
                        f"Plik GML miesza różne układy współrzędnych ('{seen_crs}' vs '{canon}').",
                    )
            swap_xy = bool(_OGC_AXIS_ORDER_RE.fullmatch(active_srs))
            for i in range(0, len(nums), active_dim):
                if len(pts) >= MAX_WKT_VERTICES:
                    raise GeoportalSecurityError(
                        "GEOMETRY_TOO_LARGE", "Plik GML przekracza limit wierzchołków."
                    )
                a, b = nums[i], nums[i + 1]
                pts.append((b, a) if swap_xy else (a, b))

        for child in reversed(list(elem)):
            stack.append((child, active_srs, active_dim))

    if seen_crs is None and root.attrib.get("srsName"):
        seen_crs = _canonicalize_crs(root.attrib["srsName"])
    return seen_crs, pts


# ---------------------------------------------------------------------------
# Strict HTTPS allow-list, DNS-rebinding defense (ip.is_global + pinned IP)
# ---------------------------------------------------------------------------


def validate_geoportal_url(url: str) -> urllib.parse.SplitResult:
    """Validate that ``url`` targets an allow-listed GUGiK/Geoportal host over HTTPS:443."""
    if not url or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise GeoportalSecurityError("INVALID_URL", "Nieprawidłowy adres URL usługi Geoportal.")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise GeoportalSecurityError(
            "FORBIDDEN_SCHEME",
            "Dozwolone są wyłącznie szyfrowane połączenia HTTPS do usług GUGiK/Geoportal.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise GeoportalSecurityError("FORBIDDEN_URL_CREDENTIALS", "Adres URL nie może zawierać poświadczeń.")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_GEOPORTAL_HOSTS:
        raise GeoportalSecurityError(
            "FORBIDDEN_HOST",
            f"Host '{host or '<brak>'}' nie znajduje się na liście dozwolonych usług GUGiK/Geoportal.",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise GeoportalSecurityError("FORBIDDEN_PORT", "Nieprawidłowy numer portu w adresie URL.") from exc
    if port not in (None, 443):
        raise GeoportalSecurityError("FORBIDDEN_PORT", "Dozwolony jest wyłącznie standardowy port HTTPS (443).")
    return parsed


def _assert_global_unicast_ip(ip_str: str, host: str = "") -> None:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise GeoportalSecurityError(
            "SSRF_BLOCKED",
            f"Zablokowano nieprawidłowy adres IP '{ip_str}' dla hosta '{host}'.",
        ) from exc
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        elif ip_obj in _NAT64_WELL_KNOWN:
            embedded_v4 = ipaddress.IPv4Address(int(ip_obj) & 0xFFFFFFFF)
            if not embedded_v4.is_global or embedded_v4.is_multicast:
                raise GeoportalSecurityError(
                    "SSRF_BLOCKED",
                    f"Zablokowano adres NAT64 wskazujący na niepubliczne IP '{ip_str}'.",
                )
    if (
        not ip_obj.is_global
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise GeoportalSecurityError(
            "SSRF_BLOCKED",
            f"Zablokowano połączenie do niepublicznego adresu IP '{ip_str}' dla hosta '{host}'.",
        )


def _default_resolve_global_ip(host: str, port: int = 443) -> str:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise GeoportalResponseError("DNS_ERROR", f"Nie udało się rozwiązać nazwy hosta '{host}': {exc}") from exc
    if not infos:
        raise GeoportalResponseError("DNS_ERROR", f"Brak rekordów DNS dla hosta '{host}'.")
    pinned: str | None = None
    for info in infos:
        ip_str = str(info[4][0])
        _assert_global_unicast_ip(ip_str, host)
        if pinned is None:
            pinned = ip_str
    assert pinned is not None
    return pinned


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a pre-validated global IP with full SNI/cert verification."""

    def __init__(self, host: str, pinned_ip: str, *, timeout: float) -> None:
        ctx = ssl.create_default_context()
        super().__init__(host=host, port=443, timeout=timeout, context=ctx)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        assert self._context is not None
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
        except BaseException:
            raw_sock.close()
            raise


def fetch_geoportal_bytes(
    url: str,
    *,
    allow_network: bool = False,
    timeout_s: float = DEFAULT_GEOPORTAL_TIMEOUT_S,
    max_bytes: int = MAX_SITE_CONTEXT_BYTES,
    _resolver: Callable[[str, int], str] | None = None,
    _connector: Callable[[str, str, float], Any] | None = None,
) -> bytes:
    """Perform a strictly gated, SSRF-hardened HTTPS GET against allow-listed GUGiK services."""
    if not allow_network:
        raise GeoportalNetworkDisabledError(
            "NETWORK_DISABLED",
            "Dostęp sieciowy do GUGiK/Geoportal jest domyślnie wyłączony (allow_network=False). "
            "Użyj importu offline lub jawnie włącz pobieranie.",
        )
    if not math.isfinite(timeout_s) or timeout_s <= 0.0 or timeout_s > MAX_GEOPORTAL_TIMEOUT_S:
        raise GeoportalError(
            "INVALID_TIMEOUT",
            f"Limit czasu musi mieścić się w zakresie (0, {MAX_GEOPORTAL_TIMEOUT_S:.0f}] s.",
        )
    if isinstance(max_bytes, bool) or max_bytes <= 0 or max_bytes > MAX_SITE_CONTEXT_BYTES:
        raise GeoportalError(
            "INVALID_SIZE_LIMIT",
            f"Limit rozmiaru odpowiedzi musi mieścić się w zakresie (0, {MAX_SITE_CONTEXT_BYTES}] B.",
        )

    resolver = _resolver or _default_resolve_global_ip
    connector = _connector or (lambda h, ip, t: _PinnedHTTPSConnection(h, ip, timeout=t))
    current_url = url

    for _hop in range(MAX_GEOPORTAL_REDIRECTS + 1):
        parsed = validate_geoportal_url(current_url)
        host = (parsed.hostname or "").lower()
        pinned_ip = resolver(host, 443)
        # Re-check resolved IP even when custom test resolver is supplied!
        _assert_global_unicast_ip(pinned_ip, host)

        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"

        conn: Any = None
        try:
            try:
                conn = connector(host, pinned_ip, timeout_s)
                conn.request(
                    "GET",
                    target,
                    headers={"User-Agent": "Scan2Plan-AI/0.8 (local-first; opt-in)"},
                )
                resp = conn.getresponse()
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.getheader("Location")
                    if not location:
                        raise GeoportalResponseError(
                            "INVALID_REDIRECT", "Przekierowanie HTTP bez nagłówka Location."
                        )
                    current_url = urllib.parse.urljoin(current_url, location)
                    continue
                if resp.status != 200:
                    raise GeoportalResponseError(
                        "HTTP_ERROR",
                        f"Usługa GUGiK/Geoportal zwróciła kod HTTP {resp.status}.",
                    )
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise GeoportalSecurityError(
                            "RESPONSE_TOO_LARGE",
                            f"Odpowiedź usługi przekracza maksymalny limit ({max_bytes} B).",
                        )
                    chunks.append(chunk)
                return b"".join(chunks)
            except GeoportalError:
                raise
            except TimeoutError as exc:
                raise GeoportalResponseError(
                    "NETWORK_TIMEOUT",
                    f"Usługa '{host}' nie odpowiedziała w limicie {timeout_s:g} s. "
                    "Spróbuj ponownie później lub użyj importu offline.",
                ) from exc
            except ssl.SSLError as exc:
                raise GeoportalResponseError(
                    "TLS_ERROR",
                    f"Nie udało się nawiązać bezpiecznego połączenia TLS z hostem '{host}'.",
                ) from exc
            except (OSError, http.client.HTTPException) as exc:
                raise GeoportalResponseError(
                    "NETWORK_ERROR",
                    f"Błąd połączenia z usługą '{host}': {type(exc).__name__}. "
                    "Spróbuj ponownie później lub użyj importu offline.",
                ) from exc
        finally:
            if conn is not None:
                conn.close()

    raise GeoportalSecurityError(
        "TOO_MANY_REDIRECTS",
        f"Przekroczono maksymalną liczbę przekierowań ({MAX_GEOPORTAL_REDIRECTS}).",
    )


# ---------------------------------------------------------------------------
# ULDK & ORTO WMS 1.1.1 builders and parsers
# ---------------------------------------------------------------------------


def parse_uldk_response(raw_bytes: bytes, *, expected_crs: str = "EPSG:2180") -> ParsedUldkParcel:
    """Parse ULDK ``GetParcel*`` text response (status ``0`` OK, ``-1`` error, ``|;/\\t``)."""
    try:
        text = raw_bytes.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise GeoportalResponseError("INVALID_ULDK", "Odpowiedź ULDK nie jest poprawnym tekstem UTF-8.") from exc
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise GeoportalResponseError("INVALID_ULDK", "Otrzymano pustą odpowiedź z usługi ULDK.")
    status_line = lines[0].split(None, 1)[0]
    if status_line != "0":
        detail = lines[1] if len(lines) > 1 else status_line
        raise GeoportalResponseError(
            "ULDK_NOT_FOUND",
            f"Usługa ULDK nie zwróciła działki (status '{status_line}': {detail[:160]}).",
        )
    if len(lines) < 2:
        raise GeoportalResponseError("INVALID_ULDK", "Odpowiedź ULDK nie zawiera geometrii działki.")

    payload = lines[1]
    teryt: str | None = None
    wkt_part = payload
    uldk_match = _ULDK_SPLIT_RE.fullmatch(payload)
    if uldk_match and not payload.upper().startswith(("POLYGON", "MULTIPOLYGON", "SRID=")):
        teryt = uldk_match.group(1).strip() or None
        wkt_part = uldk_match.group(2).strip()

    parsed_crs, geojson, flat_pts = parse_wkt_geometry(wkt_part)
    crs = parsed_crs or expected_crs
    bbox_2180, bbox_wgs, c_lat, c_lon, north = _derive_geo_metadata(flat_pts, crs)
    return ParsedUldkParcel(
        teryt_id=teryt,
        crs=crs,
        geometry_geojson=geojson,
        bbox_epsg2180=bbox_2180,
        bbox_wgs84=bbox_wgs,
        centroid_lat=c_lat,
        centroid_lon=c_lon,
        north_angle_deg=north,
    )


def build_uldk_parcel_by_id_url(teryt_id: str) -> str:
    cleaned = teryt_id.strip()
    if not _SAFE_TERYT_RE.fullmatch(cleaned):
        raise GeoportalError("INVALID_TERYT", f"Nieprawidłowy identyfikator działki TERYT: '{teryt_id}'.")
    qs = urllib.parse.urlencode(
        {"request": "GetParcelById", "id": cleaned, "result": "teryt,geom_wkt", "srid": "2180"},
        safe=",",
    )
    return f"{ULDK_ENDPOINT}?{qs}"


def build_uldk_parcel_by_xy_url(x: float, y: float, *, srid: int = 2180) -> str:
    if not (math.isfinite(x) and math.isfinite(y)):
        raise GeoportalError("INVALID_COORDS", "Współrzędne zapytania ULDK muszą być skończone.")
    if srid not in (2180, 4326):
        raise GeoportalError("UNSUPPORTED_SRID", f"Nieobsługiwany SRID dla ULDK: {srid} (dozwolone: 2180, 4326).")
    qs = urllib.parse.urlencode(
        {"request": "GetParcelByXY", "xy": f"{x},{y},{srid}", "result": "teryt,geom_wkt", "srid": "2180"},
        safe=",",
    )
    return f"{ULDK_ENDPOINT}?{qs}"


def build_orto_wms_111_url(
    bbox_epsg2180: tuple[float, float, float, float],
    *,
    width_px: int = 1024,
    height_px: int = 1024,
) -> str:
    """Build strictly **WMS 1.1.1** GetMap URL (``SRS=EPSG:2180`` avoids 1.3.0 axis inversion)."""
    min_x, min_y, max_x, max_y = bbox_epsg2180
    if not all(math.isfinite(v) for v in bbox_epsg2180) or min_x >= max_x or min_y >= max_y:
        raise GeoportalError("INVALID_BBOX", "Nieprawidłowy zakres bbox_epsg2180 dla ortofotomapy.")
    if not (MIN_ORTO_PX <= width_px <= MAX_ORTO_PX and MIN_ORTO_PX <= height_px <= MAX_ORTO_PX):
        raise GeoportalError(
            "INVALID_SIZE",
            f"Wymiary ortofotomapy muszą mieścić się w zakresie {MIN_ORTO_PX}–{MAX_ORTO_PX} px.",
        )
    qs = urllib.parse.urlencode(
        {
            "SERVICE": "WMS",
            "VERSION": "1.1.1",
            "REQUEST": "GetMap",
            "LAYERS": "Raster",
            "STYLES": "",
            "FORMAT": "image/png",
            "SRS": "EPSG:2180",
            "BBOX": f"{min_x:.3f},{min_y:.3f},{max_x:.3f},{max_y:.3f}",
            "WIDTH": str(width_px),
            "HEIGHT": str(height_px),
        },
        safe=",",
    )
    return f"{ORTO_WMS_ENDPOINT}?{qs}"


def fetch_uldk_parcel_by_id(
    teryt_id: str,
    *,
    owner_kind: OwnerKind,
    owner_id: str,
    allow_network: bool = False,
    timeout_s: float = DEFAULT_GEOPORTAL_TIMEOUT_S,
    notes: str | None = None,
    _resolver: Callable[[str, int], str] | None = None,
    _connector: Callable[[str, str, float], Any] | None = None,
) -> SiteContextImportResult:
    url = build_uldk_parcel_by_id_url(teryt_id)
    raw = fetch_geoportal_bytes(
        url,
        allow_network=allow_network,
        timeout_s=timeout_s,
        _resolver=_resolver,
        _connector=_connector,
    )
    parsed = parse_uldk_response(raw, expected_crs="EPSG:2180")
    rec = SiteContextRecord(
        context_id=_make_context_id("uldk"),
        owner_kind=owner_kind,
        owner_id=owner_id,
        source_kind="uldk",
        verification_status="unverified",
        parcel_teryt_id=parsed.teryt_id or teryt_id.strip(),
        crs=parsed.crs,
        north_angle_deg=parsed.north_angle_deg,
        bbox_epsg2180=parsed.bbox_epsg2180,
        bbox_wgs84=parsed.bbox_wgs84,
        centroid_lat=parsed.centroid_lat,
        centroid_lon=parsed.centroid_lon,
        geometry_geojson_json=json.dumps(parsed.geometry_geojson, ensure_ascii=False),
        sha256=_sha256_bytes(raw),
        attribution_pl="GUGiK – Usługa Lokalizacji Działek Katastralnych (ULDK)",
        disclaimer_pl=GEOPORTAL_DISCLAIMER_PL,
        fetched_at_utc=_now_utc_iso(),
        notes=notes,
    )
    return SiteContextImportResult(record=rec)


def fetch_uldk_parcel_by_xy(
    x: float,
    y: float,
    *,
    srid: int = 2180,
    owner_kind: OwnerKind,
    owner_id: str,
    allow_network: bool = False,
    timeout_s: float = DEFAULT_GEOPORTAL_TIMEOUT_S,
    notes: str | None = None,
    _resolver: Callable[[str, int], str] | None = None,
    _connector: Callable[[str, str, float], Any] | None = None,
) -> SiteContextImportResult:
    url = build_uldk_parcel_by_xy_url(x, y, srid=srid)
    raw = fetch_geoportal_bytes(
        url,
        allow_network=allow_network,
        timeout_s=timeout_s,
        _resolver=_resolver,
        _connector=_connector,
    )
    parsed = parse_uldk_response(raw, expected_crs="EPSG:2180")
    rec = SiteContextRecord(
        context_id=_make_context_id("uldk"),
        owner_kind=owner_kind,
        owner_id=owner_id,
        source_kind="uldk",
        verification_status="unverified",
        parcel_teryt_id=parsed.teryt_id,
        crs=parsed.crs,
        north_angle_deg=parsed.north_angle_deg,
        bbox_epsg2180=parsed.bbox_epsg2180,
        bbox_wgs84=parsed.bbox_wgs84,
        centroid_lat=parsed.centroid_lat,
        centroid_lon=parsed.centroid_lon,
        geometry_geojson_json=json.dumps(parsed.geometry_geojson, ensure_ascii=False),
        sha256=_sha256_bytes(raw),
        attribution_pl="GUGiK – Usługa Lokalizacji Działek Katastralnych (ULDK)",
        disclaimer_pl=GEOPORTAL_DISCLAIMER_PL,
        fetched_at_utc=_now_utc_iso(),
        notes=notes,
    )
    return SiteContextImportResult(record=rec)


def fetch_orthophoto_wms(
    bbox_epsg2180: tuple[float, float, float, float],
    *,
    owner_kind: OwnerKind,
    owner_id: str,
    width_px: int = 1024,
    height_px: int = 1024,
    parcel_teryt_id: str | None = None,
    allow_network: bool = False,
    timeout_s: float = DEFAULT_GEOPORTAL_TIMEOUT_S,
    notes: str | None = None,
    _resolver: Callable[[str, int], str] | None = None,
    _connector: Callable[[str, str, float], Any] | None = None,
) -> SiteContextImportResult:
    url = build_orto_wms_111_url(bbox_epsg2180, width_px=width_px, height_px=height_px)
    raw = fetch_geoportal_bytes(
        url,
        allow_network=allow_network,
        timeout_s=timeout_s,
        _resolver=_resolver,
        _connector=_connector,
    )
    # GUGiK WMS may return XML ServiceExceptionReport with HTTP 200 — magic check rejects it!
    if not raw.startswith(_PNG_MAGIC):
        raise GeoportalResponseError(
            "WMS_INVALID_IMAGE",
            "Usługa ORTO WMS 1.1.1 nie zwróciła poprawnego obrazu PNG (np. wyjątek WMS).",
        )
    _validate_raster_or_pdf_magic(".png", raw)
    min_x, min_y, max_x, max_y = bbox_epsg2180
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    lat_min, lon_min = epsg2180_to_wgs84(min_x, min_y)
    lat_max, lon_max = epsg2180_to_wgs84(max_x, max_y)
    c_lat, c_lon = epsg2180_to_wgs84(cx, cy)
    north = compute_epsg2180_north_angle_deg(c_lat, c_lon)
    ctx_id = _make_context_id("orto")
    rec = SiteContextRecord(
        context_id=ctx_id,
        owner_kind=owner_kind,
        owner_id=owner_id,
        source_kind="orthophoto",
        verification_status="unverified",
        parcel_teryt_id=parcel_teryt_id,
        crs="EPSG:2180",
        north_angle_deg=north,
        bbox_epsg2180=bbox_epsg2180,
        bbox_wgs84=(
            min(lon_min, lon_max),
            min(lat_min, lat_max),
            max(lon_min, lon_max),
            max(lat_min, lat_max),
        ),
        centroid_lat=c_lat,
        centroid_lon=c_lon,
        sha256=_sha256_bytes(raw),
        attribution_pl="GUGiK – Geoportal Ortofotomapa (WMS 1.1.1, StandardResolution)",
        disclaimer_pl=GEOPORTAL_DISCLAIMER_PL,
        fetched_at_utc=_now_utc_iso(),
        notes=notes,
    )
    return SiteContextImportResult(
        record=rec,
        asset_bytes=raw,
        asset_filename=f"{ctx_id}.png",
        asset_content_type="image/png",
    )


# ---------------------------------------------------------------------------
# Offline import (GeoJSON / JSON / WKT / GML / XML / PNG / JPG / PDF)
# ---------------------------------------------------------------------------


def import_site_context_bytes(
    filename: str,
    raw_bytes: bytes,
    *,
    owner_kind: OwnerKind,
    owner_id: str,
    source_kind: SiteContextSourceKind = "local_import",
    crs: str | None = None,
    parcel_teryt_id: str | None = None,
    attribution_pl: str = "Import lokalny (offline)",
    notes: str | None = None,
) -> SiteContextImportResult:
    """Validate and parse an offline parcel/building/orthophoto context artifact."""
    safe_name = validate_context_filename(filename)
    if not raw_bytes:
        raise GeoportalError("EMPTY_FILE", "Przesłany plik kontekstu jest pusty.")
    if len(raw_bytes) > MAX_SITE_CONTEXT_BYTES:
        raise GeoportalSecurityError(
            "FILE_TOO_LARGE",
            f"Plik kontekstu przekracza maksymalny limit rozmiaru ({MAX_SITE_CONTEXT_BYTES} B).",
        )

    ext = Path(safe_name).suffix.lower()
    sha256 = _sha256_bytes(raw_bytes)
    ctx_id = _make_context_id("ctx")
    eff_crs = crs
    geojson_str: str | None = None
    bbox_2180: tuple[float, float, float, float] | None = None
    bbox_wgs: tuple[float, float, float, float] | None = None
    c_lat: float | None = None
    c_lon: float | None = None
    north: float | None = None
    asset_bytes: bytes | None = raw_bytes
    asset_ctype: str | None = None

    if ext in (".geojson", ".json"):
        try:
            data = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GeoportalError("INVALID_JSON", f"Nieprawidłowy plik JSON/GeoJSON: {exc}") from exc
        if not isinstance(data, dict):
            raise GeoportalError("INVALID_GEOJSON", "Plik JSON/GeoJSON musi być obiektem JSON.")
        eff_crs = _resolve_crs_conflict(crs, _extract_geojson_crs(data))
        pts: list[tuple[float, float]] = []
        _collect_geojson_coords(data, pts)
        bbox_2180, bbox_wgs, c_lat, c_lon, north = _derive_geo_metadata(pts, eff_crs)
        geojson_str = json.dumps(data, ensure_ascii=False, allow_nan=False)
        asset_ctype = "application/geo+json" if ext == ".geojson" else "application/json"
    elif ext == ".wkt":
        try:
            wkt_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GeoportalError("INVALID_WKT", "Plik WKT musi być zakodowany w UTF-8.") from exc
        parsed_crs, geojson_obj, pts = parse_wkt_geometry(wkt_text)
        eff_crs = _resolve_crs_conflict(crs, parsed_crs)
        bbox_2180, bbox_wgs, c_lat, c_lon, north = _derive_geo_metadata(pts, eff_crs)
        geojson_str = json.dumps(geojson_obj, ensure_ascii=False, allow_nan=False)
        asset_ctype = "text/plain; charset=utf-8"
    elif ext in (".gml", ".xml"):
        xml_text = decode_xml_bytes_safely(raw_bytes)
        parsed_crs, pts = _parse_gml_safely(xml_text)
        eff_crs = _resolve_crs_conflict(crs, parsed_crs)
        bbox_2180, bbox_wgs, c_lat, c_lon, north = _derive_geo_metadata(pts, eff_crs)
        asset_ctype = "application/gml+xml" if ext == ".gml" else "application/xml"
    else:
        asset_ctype = _validate_raster_or_pdf_magic(ext, raw_bytes)

    rec = SiteContextRecord(
        context_id=ctx_id,
        owner_kind=owner_kind,
        owner_id=owner_id,
        source_kind=source_kind,
        verification_status="unverified",
        parcel_teryt_id=parcel_teryt_id,
        crs=eff_crs,
        north_angle_deg=north,
        bbox_epsg2180=bbox_2180,
        bbox_wgs84=bbox_wgs,
        centroid_lat=c_lat,
        centroid_lon=c_lon,
        geometry_geojson_json=geojson_str,
        sha256=sha256,
        attribution_pl=attribution_pl,
        disclaimer_pl=GEOPORTAL_DISCLAIMER_PL,
        fetched_at_utc=_now_utc_iso(),
        notes=notes,
    )
    return SiteContextImportResult(
        record=rec,
        asset_bytes=asset_bytes,
        asset_filename=safe_name,
        asset_content_type=asset_ctype,
    )


def import_site_context_file(
    path: Path,
    *,
    owner_kind: OwnerKind,
    owner_id: str,
    source_kind: SiteContextSourceKind = "local_import",
    crs: str | None = None,
    parcel_teryt_id: str | None = None,
    attribution_pl: str = "Import lokalny (offline)",
    notes: str | None = None,
) -> SiteContextImportResult:
    """Safely read a local context file (``O_NOFOLLOW | O_NONBLOCK``, bounded) and import it."""
    safe_name = validate_context_filename(path.name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise GeoportalSecurityError(
                "SYMLINK_ESCAPE", "Odczyt pliku kontekstu przez link symboliczny jest zabroniony."
            ) from exc
        raise GeoportalError("IO_ERROR", f"Nie można otworzyć pliku kontekstu '{safe_name}'.") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GeoportalSecurityError("INVALID_FILE_TYPE", "Ścieżka kontekstu nie jest zwykłym plikiem.")
        if st.st_size > MAX_SITE_CONTEXT_BYTES:
            raise GeoportalSecurityError(
                "FILE_TOO_LARGE",
                f"Plik kontekstu przekracza maksymalny limit rozmiaru ({MAX_SITE_CONTEXT_BYTES} B).",
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_SITE_CONTEXT_BYTES:
                raise GeoportalSecurityError(
                    "FILE_TOO_LARGE",
                    f"Plik kontekstu przekracza maksymalny limit rozmiaru ({MAX_SITE_CONTEXT_BYTES} B).",
                )
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
    finally:
        os.close(fd)

    return import_site_context_bytes(
        safe_name,
        raw_bytes,
        owner_kind=owner_kind,
        owner_id=owner_id,
        source_kind=source_kind,
        crs=crs,
        parcel_teryt_id=parcel_teryt_id,
        attribution_pl=attribution_pl,
        notes=notes,
    )
