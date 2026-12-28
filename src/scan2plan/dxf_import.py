"""Read-only DXF underlay inspector and 2D segment extractor (ezdxf, v0.3)."""

from __future__ import annotations

import hashlib
import io
import math
import os
import stat
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from ezdxf.lldxf.validator import dxf_info

from scan2plan.calibration import DXF_UNIT_METERS
from scan2plan.models import PointUV

MAX_DXF_FILE_BYTES: int = 25 * 1024 * 1024  # 25 MB safety guard
MAX_DXF_ENTITIES: int = 250_000

DXF_UNIT_NAME_TO_CODE: dict[str, int] = {
    "in": 1,
    "ft": 2,
    "mm": 4,
    "cm": 5,
    "m": 6,
}

_SUPPORTED_DXF_TYPES = frozenset({"LINE", "LWPOLYLINE", "POLYLINE"})


class DxfImportError(ValueError):
    """Raised when an archival DXF underlay cannot be safely parsed."""


@dataclass(frozen=True, slots=True)
class DxfSegment2D:
    """Extracted 2D linear segment from a DXF underlay in native DXF units."""

    layer: str
    start: PointUV
    end: PointUV
    entity_type: str


@dataclass(frozen=True, slots=True)
class DxfInspectionResult:
    """Summary metadata and extracted segments for a read-only DXF underlay."""

    path: Path
    sha256: str
    units_code: int
    declared_units: str | None
    layers: tuple[str, ...]
    segments: tuple[DxfSegment2D, ...]
    bounds: tuple[float, float, float, float] | None
    unsupported_entity_counts: dict[str, int]
    notes: tuple[str, ...]


def _append_segment(
    segments: list[DxfSegment2D],
    layer: str,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    entity_type: str,
) -> None:
    if not (math.isfinite(x1) and math.isfinite(y1) and math.isfinite(x2) and math.isfinite(y2)):
        raise DxfImportError(
            f"Encja {entity_type} na warstwie '{layer}' zawiera nieskończone współrzędne."
        )
    if math.hypot(x2 - x1, y2 - y1) <= 1e-12:
        return
    segments.append(
        DxfSegment2D(
            layer=layer,
            start=PointUV(u=float(x1), v=float(y1)),
            end=PointUV(u=float(x2), v=float(y2)),
            entity_type=entity_type,
        )
    )


def inspect_dxf_underlay(
    path: Path,
    *,
    override_units: str | None = None,
    layer_filter: str | None = None,
) -> DxfInspectionResult:
    """Read a DXF file strictly read-only, preserving native coordinates and unit honesty."""
    if not path.is_file():
        raise DxfImportError(f"Nie znaleziono pliku DXF: '{path}'.")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise DxfImportError(f"Nie można otworzyć pliku DXF '{path}': {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise DxfImportError(f"Ścieżka DXF nie wskazuje na zwykły plik: '{path}'.")
        if st.st_size > MAX_DXF_FILE_BYTES:
            raise DxfImportError(
                f"Plik DXF przekracza maksymalny limit rozmiaru ({MAX_DXF_FILE_BYTES} B)."
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DXF_FILE_BYTES:
                raise DxfImportError(
                    f"Plik DXF przekracza maksymalny limit rozmiaru ({MAX_DXF_FILE_BYTES} B)."
                )
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
    finally:
        os.close(fd)

    sha256 = hashlib.sha256(raw_bytes).hexdigest()

    try:
        info = dxf_info(io.TextIOWrapper(io.BytesIO(raw_bytes), encoding="ascii", errors="ignore"))
        encoding = info.encoding or "utf-8"
        try:
            text = raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            text = raw_bytes.decode("cp1250", errors="replace")
        doc = ezdxf.read(io.StringIO(text))
        raw_units_code = int(doc.header.get("$INSUNITS", 0))
    except (OSError, ezdxf.DXFError, ValueError, TypeError, LookupError) as exc:
        raise DxfImportError(f"Nie można odczytać pliku DXF '{path}': {exc}") from exc
    notes: list[str] = []
    if override_units is not None:
        key = override_units.strip().lower()
        if key not in DXF_UNIT_NAME_TO_CODE:
            raise DxfImportError(
                f"Nieobsługiwana jednostka DXF: '{override_units}'. "
                f"Dozwolone: {', '.join(DXF_UNIT_NAME_TO_CODE)}."
            )
        units_code = DXF_UNIT_NAME_TO_CODE[key]
        declared_units: str | None = key
        notes.append(
            f"Jednostki DXF nadpisano jawnie przez użytkownika na '{key}' ($INSUNITS w pliku={raw_units_code})."
        )
    else:
        units_code = raw_units_code
        unit_info = DXF_UNIT_METERS.get(units_code)
        declared_units = unit_info[0] if unit_info is not None else None
        if declared_units is None:
            notes.append(
                f"Plik DXF nie deklaruje rozpoznawalnych jednostek ($INSUNITS={units_code}). "
                f"Nie zgadnięto skali – użyj --units lub kalibracji 2-punktowej."
            )

    msp = doc.modelspace()
    layers_seen: set[str] = set()
    segments: list[DxfSegment2D] = []
    unsupported_counter: Counter[str] = Counter()

    entity_count = 0
    for entity in msp:
        entity_count += 1
        if entity_count > MAX_DXF_ENTITIES:
            raise DxfImportError(
                f"Plik DXF przekracza maksymalny limit liczby encji ({MAX_DXF_ENTITIES})."
            )
        dxftype = entity.dxftype()
        layer = str(entity.dxf.layer) if entity.dxf.hasattr("layer") else "0"
        layers_seen.add(layer)

        if layer_filter is not None and layer != layer_filter:
            continue

        if dxftype not in _SUPPORTED_DXF_TYPES:
            unsupported_counter[dxftype] += 1
            continue

        if dxftype == "LINE":
            start = entity.dxf.start
            end = entity.dxf.end
            _append_segment(segments, layer, start.x, start.y, end.x, end.y, "LINE")
        elif dxftype == "LWPOLYLINE":
            raw_pts = [(float(p[0]), float(p[1]), float(p[2])) for p in entity.get_points("xyb")]
            if any(abs(b) > 1e-12 for _x, _y, b in raw_pts):
                unsupported_counter["LWPOLYLINE_ARC"] += 1
                continue
            pts = [(x, y) for x, y, _b in raw_pts]
            if len(pts) >= 2:
                for i in range(len(pts) - 1):
                    _append_segment(segments, layer, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], "LWPOLYLINE")
                if bool(entity.closed) and len(pts) >= 3:
                    _append_segment(segments, layer, pts[-1][0], pts[-1][1], pts[0][0], pts[0][1], "LWPOLYLINE")
        elif dxftype == "POLYLINE":
            if bool(getattr(entity, "is_poly_face_mesh", False)):
                unsupported_counter["POLYFACE"] += 1
                continue
            if bool(getattr(entity, "is_polygon_mesh", False)):
                unsupported_counter["POLYMESH"] += 1
                continue
            if any(abs(float(v.dxf.get("bulge", 0.0))) > 1e-12 for v in entity.vertices):
                unsupported_counter["POLYLINE_ARC"] += 1
                continue
            if bool(getattr(entity, "is_3d_polyline", False)):
                notes.append(
                    f"Encja POLYLINE 3D na warstwie '{layer}' została zrzutowana na płaszczyznę XY (pominięto współrzędną Z)."
                )
            pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in entity.vertices]
            if len(pts) >= 2:
                for i in range(len(pts) - 1):
                    _append_segment(segments, layer, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], "POLYLINE")
                if bool(entity.is_closed) and len(pts) >= 3:
                    _append_segment(segments, layer, pts[-1][0], pts[-1][1], pts[0][0], pts[0][1], "POLYLINE")

    if unsupported_counter:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(unsupported_counter.items()))
        notes.append(
            f"Pominięto nieobsługiwane encje DXF podczas ekstrakcji odcinków: {summary}."
        )

    bounds: tuple[float, float, float, float] | None = None
    if segments:
        xs = [coord for seg in segments for coord in (seg.start.u, seg.end.u)]
        ys = [coord for seg in segments for coord in (seg.start.v, seg.end.v)]
        bounds = (min(xs), min(ys), max(xs), max(ys))

    return DxfInspectionResult(
        path=path,
        sha256=sha256,
        units_code=units_code,
        declared_units=declared_units,
        layers=tuple(sorted(layers_seen)),
        segments=tuple(segments),
        bounds=bounds,
        unsupported_entity_counts=dict(sorted(unsupported_counter.items())),
        notes=tuple(notes),
    )


def extract_dxf_segments(
    path: Path,
    *,
    layer_filter: str | None = None,
) -> tuple[DxfSegment2D, ...]:
    """Extract 2D linear segments from a DXF underlay, optionally filtered by layer."""
    return inspect_dxf_underlay(path, layer_filter=layer_filter).segments
