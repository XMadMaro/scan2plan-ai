"""Safe read-only import of archival PNG, JPG, PDF, and DXF floor-plan underlays (v0.3)."""

from __future__ import annotations

import hashlib
import io
import math
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from scan2plan.calibration import (
    PT_PER_INCH,
    calibration_from_declared_scale,
    calibration_from_dxf_units,
)
from scan2plan.dxf_import import DxfImportError, inspect_dxf_underlay
from scan2plan.models import (
    UnderlayCoordinateSpace,
    UnderlayFormat,
    UnderlayReference,
)

MAX_UNDERLAY_PIXELS: int = 80_000_000
DEFAULT_PDF_DPI: float = 150.0
MIN_PDF_DPI: float = 72.0
MAX_PDF_DPI: float = 600.0
PDFTOPPM_TIMEOUT_SECONDS: int = 60
_PILLOW_LIMIT_LOCK = threading.Lock()


class UnderlayImportError(ValueError):
    """Raised when an archival floor-plan file cannot be safely imported."""


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _atomic_save_png(image: Image.Image, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            safe_img = image
            if image.mode not in ("1", "L", "LA", "I", "I;16", "P", "RGB", "RGBA"):
                safe_img = image.convert("RGBA" if "A" in image.mode else "RGB")
            safe_img.save(fh, format="PNG")
        tmp_path.replace(target_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _load_image_checked(path: Path, max_pixels: int) -> tuple[int, int, int]:
    """Open an image safely respecting pixel-count bomb guard and return (w, h, exif_orient)."""
    with _PILLOW_LIMIT_LOCK:
        old_limit = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = max_pixels
        try:
            with Image.open(path) as im:
                raw_w, raw_h = im.size
                if raw_w <= 0 or raw_h <= 0:
                    raise UnderlayImportError(f"Nieprawidłowe wymiary obrazu '{path}': {raw_w}x{raw_h}.")
                if raw_w * raw_h > max_pixels:
                    raise UnderlayImportError(
                        f"Obraz '{path}' ({raw_w}x{raw_h} = {raw_w * raw_h} px) przekracza "
                        f"limit rozdzielczości ({max_pixels} pikseli)."
                    )
                exif = im.getexif()
                exif_orient = int(exif.get(274, 1)) if exif else 1
                transposed = ImageOps.exif_transpose(im)
                return transposed.size[0], transposed.size[1], exif_orient
        except Image.DecompressionBombError as exc:
            raise UnderlayImportError(
                f"Obraz '{path}' przekracza dopuszczalny limit pikseli ({max_pixels}): {exc}"
            ) from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise UnderlayImportError(f"Nie można odczytać obrazu '{path}': {exc}") from exc
        finally:
            Image.MAX_IMAGE_PIXELS = old_limit


def _import_raster_image(
    source_path: Path,
    fmt: UnderlayFormat,
    underlay_id: str,
    sha256: str,
    *,
    render_png_path: Path | None,
    max_pixels: int,
) -> UnderlayReference:
    width_px, height_px, exif_orient = _load_image_checked(source_path, max_pixels)
    notes: list[str] = []
    out_render: str | None = None

    if render_png_path is not None:
        with _PILLOW_LIMIT_LOCK:
            old_limit = Image.MAX_IMAGE_PIXELS
            Image.MAX_IMAGE_PIXELS = max_pixels
            try:
                with Image.open(source_path) as im:
                    transposed = ImageOps.exif_transpose(im)
                    _atomic_save_png(transposed, render_png_path)
                out_render = str(render_png_path)
            finally:
                Image.MAX_IMAGE_PIXELS = old_limit

    if exif_orient != 1:
        notes.append(
            f"Zastosowano korekcję orientacji EXIF (tag 274={exif_orient}) bez modyfikacji pliku źródłowego."
        )
    notes.append("Podkład rastrowy nie posiada wiarygodnej skali – wymagana kalibracja 2-punktowa.")

    return UnderlayReference(
        id=underlay_id,
        source_path=str(source_path),
        source_format=fmt,
        source_sha256=sha256,
        coordinate_space=UnderlayCoordinateSpace.IMAGE_PX,
        width_units=float(width_px),
        height_units=float(height_px),
        render_image_path=out_render,
        notes=tuple(notes),
    )


def _render_pdf_with_pdftoppm(
    source_path: Path,
    pdf_page: int,
    pdf_dpi: float,
    render_png_path: Path,
    max_pixels: int,
) -> tuple[int, int]:
    pdftoppm_bin = shutil.which("pdftoppm")
    if pdftoppm_bin is None:
        raise FileNotFoundError("pdftoppm")

    render_png_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scan2plan_pdf_") as tmp_dir:
        prefix = Path(tmp_dir) / "page"
        cmd = [
            pdftoppm_bin,
            "-png",
            "-cropbox",
            "-r",
            f"{pdf_dpi:.6g}",
            "-f",
            str(pdf_page),
            "-l",
            str(pdf_page),
            "-singlefile",
            "--",
            str(source_path),
            str(prefix),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=PDFTOPPM_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UnderlayImportError(f"Błąd renderowania strony PDF przez pdftoppm: {exc}") from exc

        generated = prefix.with_suffix(".png")
        if proc.returncode != 0 or not generated.is_file():
            detail = (proc.stderr or proc.stdout).strip()
            raise UnderlayImportError(
                f"Nie udało się zrasteryzować strony {pdf_page} PDF przez pdftoppm: {detail or 'brak pliku PNG'}"
            )

        width_px, height_px, _ = _load_image_checked(generated, max_pixels)
        tmp_dest: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=render_png_path.parent,
                prefix=f".{render_png_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_dest = Path(fh.name)
            shutil.copy2(generated, tmp_dest)
            tmp_dest.replace(render_png_path)
            tmp_dest = None
        finally:
            if tmp_dest is not None and tmp_dest.exists():
                tmp_dest.unlink(missing_ok=True)
        return width_px, height_px


def _extract_embedded_pdf_image(
    page: object,
    render_png_path: Path,
    max_pixels: int,
    *,
    page_rotation_deg: int = 0,
) -> tuple[int, int] | None:
    """Fallback for scanned PDFs when pdftoppm is absent: extract the largest embedded raster.

    Applies PDF /Rotate (clockwise) so pixel orientation matches displayed page.
    Does NOT estimate physical DPI because CTM placement matrix is not parsed here.
    """
    images = list(getattr(page, "images", []))
    if not images:
        return None
    with _PILLOW_LIMIT_LOCK:
        old_limit = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = max_pixels
        try:
            best_bytes: bytes | None = None
            best_area = -1
            for img_obj in images:
                try:
                    with Image.open(io.BytesIO(img_obj.data)) as cand:
                        cw, ch = cand.size
                        if cw * ch > max_pixels:
                            raise UnderlayImportError(
                                f"Osadzony obraz PDF ({cw}x{ch}) przekracza limit pikseli ({max_pixels})."
                            )
                        if cw * ch > best_area:
                            best_area = cw * ch
                            best_bytes = img_obj.data
                except UnderlayImportError:
                    raise  # it is a ValueError, but an exceeded limit must not be skipped
                except (UnidentifiedImageError, OSError, ValueError):
                    continue
            if best_bytes is None:
                return None

            with Image.open(io.BytesIO(best_bytes)) as im:
                transposed = ImageOps.exif_transpose(im)
                rot = page_rotation_deg % 360
                if rot in (90, 180, 270):
                    transposed = transposed.rotate(-rot, expand=True)
                _atomic_save_png(transposed, render_png_path)
                return transposed.size[0], transposed.size[1]
        except Image.DecompressionBombError as exc:
            raise UnderlayImportError(
                f"Osadzony obraz PDF przekracza limit pikseli ({max_pixels}): {exc}"
            ) from exc
        finally:
            Image.MAX_IMAGE_PIXELS = old_limit


def _import_pdf(
    source_path: Path,
    underlay_id: str,
    sha256: str,
    *,
    pdf_page: int,
    pdf_dpi: float,
    render_png_path: Path | None,
    declared_scale: int | None,
    max_pixels: int,
) -> UnderlayReference:
    if not math.isfinite(pdf_dpi) or pdf_dpi < MIN_PDF_DPI or pdf_dpi > MAX_PDF_DPI:
        raise UnderlayImportError(
            f"Nieprawidłowa rozdzielczość DPI: {pdf_dpi}. Dozwolony zakres: {MIN_PDF_DPI:.0f}..{MAX_PDF_DPI:.0f}."
        )
    if pdf_page < 1:
        raise UnderlayImportError(f"Numer strony PDF musi być >= 1 (podano {pdf_page}).")

    try:
        reader = PdfReader(str(source_path))
    except (OSError, PdfReadError, ValueError) as exc:
        raise UnderlayImportError(f"Nie można otworzyć pliku PDF '{source_path}': {exc}") from exc

    if reader.is_encrypted:
        raise UnderlayImportError(
            f"Plik PDF '{source_path}' jest zaszyfrowany. Odszyfruj dokument przed importem."
        )

    page_count = len(reader.pages)
    if page_count < 1 or pdf_page > page_count:
        raise UnderlayImportError(
            f"Nieprawidłowy numer strony PDF ({pdf_page}). Plik zawiera {page_count} stron."
        )

    page = reader.pages[pdf_page - 1]
    box = page.cropbox if page.cropbox is not None else page.mediabox
    page_w_pt = float(box.width)
    page_h_pt = float(box.height)
    page_rotation = int(getattr(page, "rotation", 0) or 0) % 360
    if page_rotation in (90, 270):
        page_w_pt, page_h_pt = page_h_pt, page_w_pt
    if not (math.isfinite(page_w_pt) and math.isfinite(page_h_pt)) or page_w_pt <= 0.0 or page_h_pt <= 0.0:
        raise UnderlayImportError(
            f"Nieprawidłowe wymiary strony {pdf_page} PDF: {page_w_pt}x{page_h_pt} pt."
        )

    notes: list[str] = []
    coord_space = UnderlayCoordinateSpace.PDF_PT
    width_units = page_w_pt
    height_units = page_h_pt
    effective_dpi: float | None = None
    out_render: str | None = None

    if render_png_path is not None:
        est_px = math.ceil((page_w_pt / PT_PER_INCH) * pdf_dpi) * math.ceil(
            (page_h_pt / PT_PER_INCH) * pdf_dpi
        )
        if est_px > max_pixels:
            raise UnderlayImportError(
                f"Render strony PDF przy {pdf_dpi:.0f} DPI (~{est_px} px) przekracza limit ({max_pixels} px)."
            )
        try:
            w_px, h_px = _render_pdf_with_pdftoppm(
                source_path, pdf_page, pdf_dpi, render_png_path, max_pixels
            )
            effective_dpi = float(f"{pdf_dpi:.6g}")
            notes.append(
                f"Zrasteryzowano stronę {pdf_page}/{page_count} przez pdftoppm -cropbox ({effective_dpi:g} DPI)."
            )
        except FileNotFoundError:
            extracted = _extract_embedded_pdf_image(
                page, render_png_path, max_pixels, page_rotation_deg=page_rotation
            )
            if extracted is None:
                raise UnderlayImportError(
                    "Brak narzędzia systemowego 'pdftoppm' (poppler-utils) do rasteryzacji wektorowej "
                    "strony PDF. Na Windows/Linux zainstaluj poppler-utils (pdftoppm w PATH) "
                    "lub zaimportuj plik jako obraz PNG/JPG."
                ) from None
            w_px, h_px = extracted
            effective_dpi = None
            notes.append(
                f"Brak pdftoppm – wyekstrahowano największy osadzony obraz raster ({w_px}x{h_px} px). "
                f"Nie wyznaczono DPI ani skali deklarowanej – wymagana kalibracja 2-punktowa."
            )
        coord_space = UnderlayCoordinateSpace.IMAGE_PX
        width_units = float(w_px)
        height_units = float(h_px)
        out_render = str(render_png_path)

    calibration = None
    if declared_scale is not None:
        if coord_space == UnderlayCoordinateSpace.IMAGE_PX and effective_dpi is None:
            notes.append(
                f"Pominięto deklarowaną skalę 1:{declared_scale}, ponieważ tryb fallback nie zna fizycznego DPI obrazu."
            )
        else:
            calibration = calibration_from_declared_scale(
                coord_space,
                declared_scale,
                dpi=effective_dpi,
                width_units=width_units,
                height_units=height_units,
                y_axis_inverted=True,
            )
            notes.append(
                f"Ustawiono wstępną skalę deklarowaną 1:{declared_scale} ze statusem UNVERIFIED – "
                f"potwierdź skalę pomiarem kontrolnym (kserokopie i skany często zmieniają rozmiar)."
            )

    return UnderlayReference(
        id=underlay_id,
        source_path=str(source_path),
        source_format=UnderlayFormat.PDF,
        source_sha256=sha256,
        coordinate_space=coord_space,
        width_units=width_units,
        height_units=height_units,
        render_image_path=out_render,
        pdf_page=pdf_page,
        pdf_page_count=page_count,
        pdf_page_width_pt=page_w_pt,
        pdf_page_height_pt=page_h_pt,
        pdf_dpi=effective_dpi,
        calibration=calibration,
        notes=tuple(notes),
    )


def _import_dxf(
    source_path: Path,
    underlay_id: str,
    *,
    dxf_units: str | None,
    dxf_layer: str | None,
) -> UnderlayReference:
    try:
        insp = inspect_dxf_underlay(
            source_path,
            override_units=dxf_units,
            layer_filter=dxf_layer,
        )
    except DxfImportError as exc:
        raise UnderlayImportError(str(exc)) from exc

    if insp.bounds is not None:
        min_u, min_v, max_u, max_v = insp.bounds
        width_units = max(max_u - min_u, 1e-6)
        height_units = max(max_v - min_v, 1e-6)
    else:
        width_units = 1.0
        height_units = 1.0

    calibration = None
    if insp.declared_units is not None:
        calibration = calibration_from_dxf_units(insp.units_code)

    return UnderlayReference(
        id=underlay_id,
        source_path=str(source_path),
        source_format=UnderlayFormat.DXF,
        source_sha256=insp.sha256,
        coordinate_space=UnderlayCoordinateSpace.DXF_UNITS,
        width_units=width_units,
        height_units=height_units,
        dxf_units_code=insp.units_code,
        dxf_declared_units=insp.declared_units,
        dxf_layer_filter=dxf_layer,
        dxf_layers=insp.layers,
        dxf_unsupported_entity_counts=dict(insp.unsupported_entity_counts),
        calibration=calibration,
        notes=insp.notes,
    )


def import_underlay(
    source_path: Path,
    *,
    underlay_id: str | None = None,
    pdf_page: int = 1,
    pdf_dpi: float = DEFAULT_PDF_DPI,
    render_png_path: Path | None = None,
    declared_scale: int | None = None,
    dxf_units: str | None = None,
    dxf_layer: str | None = None,
    max_pixels: int = MAX_UNDERLAY_PIXELS,
) -> UnderlayReference:
    """Import an archival PDF, PNG, JPG, or DXF floor plan read-only with SHA-256 provenance."""
    if not source_path.is_file():
        raise UnderlayImportError(f"Nie znaleziono pliku podkładu: '{source_path}'.")

    ext = source_path.suffix.lower()
    if ext == ".dwg":
        raise UnderlayImportError(
            "Format DWG nie jest obsługiwany (brak zweryfikowanego lokalnego konwertera open-source). "
            "Wyeksportuj rysunek do formatu DXF (R2010+) lub PDF."
        )

    eff_id = underlay_id or f"underlay_{source_path.stem}"
    if not eff_id.strip():
        raise UnderlayImportError("Identyfikator podkładu nie może być pusty.")

    sha256 = compute_file_sha256(source_path)

    if ext == ".png":
        return _import_raster_image(
            source_path,
            UnderlayFormat.PNG,
            eff_id,
            sha256,
            render_png_path=render_png_path,
            max_pixels=max_pixels,
        )
    if ext in (".jpg", ".jpeg"):
        return _import_raster_image(
            source_path,
            UnderlayFormat.JPG,
            eff_id,
            sha256,
            render_png_path=render_png_path,
            max_pixels=max_pixels,
        )
    if ext == ".pdf":
        return _import_pdf(
            source_path,
            eff_id,
            sha256,
            pdf_page=pdf_page,
            pdf_dpi=pdf_dpi,
            render_png_path=render_png_path,
            declared_scale=declared_scale,
            max_pixels=max_pixels,
        )
    if ext == ".dxf":
        return _import_dxf(
            source_path,
            eff_id,
            dxf_units=dxf_units,
            dxf_layer=dxf_layer,
        )

    raise UnderlayImportError(
        f"Nieobsługiwane rozszerzenie pliku podkładu: '{ext}'. Obsługiwane formaty: PDF, PNG, JPG, DXF."
    )
