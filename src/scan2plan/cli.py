"""Command-line interface for Scan2Plan AI."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from scan2plan.calibration import (
    CalibrationError,
    calibrate_underlay,
    load_calibration_input_json,
    load_underlay_json,
    save_underlay_json,
)
from scan2plan.dxf_export import DxfVerificationError, ExportBlockedError, export_dxf
from scan2plan.dxf_import import DxfImportError
from scan2plan.geometry import GeometryError, calculate_apartment_metrics, format_pl_number
from scan2plan.models import ValidationReport
from scan2plan.pdf_export import (
    PdfFontError,
    PdfScaleOverflowError,
    PdfVerificationError,
    export_pdf,
)
from scan2plan.svg_export import (
    SvgVerificationError,
    export_svg,
    export_underlay_overlay_svg,
)
from scan2plan.triangulation import (
    TriangulationError,
    build_apartment_from_measurements,
    load_measurement_input_json,
)
from scan2plan.underlay_import import (
    DEFAULT_PDF_DPI,
    UnderlayImportError,
    import_underlay,
)
from scan2plan.validation import (
    load_and_validate_json,
    report_with_rejected_errors,
    validate_apartment,
    write_validation_report,
)
from scan2plan.vectorization import (
    VectorizationError,
    load_vectorization_input_json,
    vectorize_from_underlay,
)
from scan2plan.workspace import WorkspaceError, WorkspaceNotFoundError, WorkspaceStore


def _format_pl_number(value: float, decimals: int = 2) -> str:
    return format_pl_number(value, decimals=decimals)


def _format_optional_metric(value: float | None, unit: str) -> str:
    if value is None:
        return "brak danych"
    return f"{format_pl_number(value)} {unit}"


def _parse_scale_arg(scale_str: str | None) -> int | None:
    if scale_str is None or scale_str.lower() == "preview":
        return None
    cleaned = scale_str.strip()
    if cleaned.startswith("1:"):
        cleaned = cleaned[2:]
    try:
        denom = int(cleaned)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Nieprawidłowa skala '{scale_str}'. Użyj: preview, 1:20, 1:50 lub 1:100."
        ) from exc
    if denom not in (20, 50, 100):
        raise argparse.ArgumentTypeError(
            f"Nieobsługiwana skala 1:{denom}. Dozwolone: preview, 1:20, 1:50, 1:100."
        )
    return denom


def _print_validation_summary(report: ValidationReport, *, file=sys.stdout) -> None:
    print(f"Walidacja: {report.status.polish_label}", file=file)
    print(
        f"Podsumowanie: błędy={report.error_count}, "
        f"ostrzeżenia={report.warning_count}, informacje={report.info_count}",
        file=file,
    )
    if report.issues:
        for issue in report.issues:
            elem = f" [{issue.affected_element_id}]" if issue.affected_element_id else ""
            print(f"  - {issue.severity.value} ({issue.code}){elem}: {issue.message}", file=file)


def _cmd_validate(args: argparse.Namespace) -> int:
    input_path = Path(args.input_file)
    _, report = load_and_validate_json(input_path)

    if args.report:
        report_path = Path(args.report)
        write_validation_report(report, report_path)
        print(f"Zapisano raport walidacji: {report_path}")

    target_stream = sys.stdout if report.is_valid else sys.stderr
    _print_validation_summary(report, file=target_stream)
    return 0 if report.is_valid else 1


def _cmd_inspect(args: argparse.Namespace) -> int:
    input_path = Path(args.input_file)
    apartment, report = load_and_validate_json(input_path)

    if not report.is_valid or apartment is None:
        print("Nie można przeprowadzić inspekcji – model zawiera błędy walidacji.", file=sys.stderr)
        _print_validation_summary(report, file=sys.stderr)
        return 1

    try:
        apt_metrics = calculate_apartment_metrics(apartment)
    except GeometryError as exc:
        print(f"Błąd obliczeń geometrycznych: {exc}", file=sys.stderr)
        return 1

    print(f"Projekt: {apartment.project_id}")

    if apt_metrics.room_count == 1:
        rm = apt_metrics.rooms[0]
        print(f"Pomieszczenie: {rm.room_name}")
        print()
        print(f"Powierzchnia geometryczna: {format_pl_number(rm.area_m2)} m²")
        print(f"Obwód: {format_pl_number(rm.perimeter_m)} m")
        print(f"Wysokość: {_format_optional_metric(rm.height_m, 'm')}")
        print(f"Kubatura: {_format_optional_metric(rm.volume_m3, 'm³')}")
        print(f"Powierzchnia ścian brutto: {_format_optional_metric(rm.gross_wall_surface_m2, 'm²')}")
        if rm.opening_count > 0:
            print(
                f"Powierzchnia otworów ({rm.opening_count}): "
                f"{_format_optional_metric(rm.openings_area_m2, 'm²')}"
            )
            print(f"Powierzchnia ścian netto: {_format_optional_metric(rm.net_wall_surface_m2, 'm²')}")
    else:
        print(f"Nazwa: {apartment.name}")
        print(f"Pomieszczenia ({apt_metrics.room_count}):")
        for rm in apt_metrics.rooms:
            print(f"  - {rm.room_name} ({rm.room_id}):")
            print(f"      Powierzchnia geometryczna: {format_pl_number(rm.area_m2)} m²")
            print(f"      Obwód: {format_pl_number(rm.perimeter_m)} m")
            print(f"      Wysokość: {_format_optional_metric(rm.height_m, 'm')}")
            print(f"      Kubatura: {_format_optional_metric(rm.volume_m3, 'm³')}")
            print(
                f"      Powierzchnia ścian brutto: "
                f"{_format_optional_metric(rm.gross_wall_surface_m2, 'm²')}"
            )
            print(
                f"      Powierzchnia ścian netto: "
                f"{_format_optional_metric(rm.net_wall_surface_m2, 'm²')}"
            )
        print()
        print(
            f"Łączna powierzchnia geometryczna: "
            f"{format_pl_number(apt_metrics.total_geometric_floor_area_m2)} m²"
        )
        print(f"Łączna kubatura: {_format_optional_metric(apt_metrics.total_volume_m3, 'm³')}")
        print(
            f"Łączna powierzchnia ścian brutto: "
            f"{_format_optional_metric(apt_metrics.total_gross_wall_surface_m2, 'm²')}"
        )
        print(
            f"Łączna powierzchnia otworów ({apt_metrics.opening_count}): "
            f"{_format_optional_metric(apt_metrics.total_openings_area_m2, 'm²')}"
        )
        print(
            f"Łączna powierzchnia ścian netto: "
            f"{_format_optional_metric(apt_metrics.total_net_wall_surface_m2, 'm²')}"
        )
        if apt_metrics.wall_count > 0:
            print(f"Ściany fizyczne: {apt_metrics.wall_count}")

    print()
    print(f"Walidacja: {report.status.polish_label}")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    input_path = Path(args.input_file)
    output_dir = Path(args.output)
    dxf_path = output_dir / "inventory.dxf"
    pdf_path = output_dir / "inventory.pdf"
    svg_path = output_dir / "inventory.svg"
    default_report_path = output_dir / "validation.json"

    apartment, report = load_and_validate_json(input_path)
    report = report_with_rejected_errors(report)

    if not report.is_valid or apartment is None:
        print(
            "Eksport zablokowany: dane wejściowe zawierają błędy walidacji. "
            "Nie utworzono ani nie nadpisano plików DXF, PDF ani SVG.",
            file=sys.stderr,
        )
        _print_validation_summary(report, file=sys.stderr)

        if args.report:
            report_path = Path(args.report)
            write_validation_report(report, report_path)
            print(f"Zapisano raport błędów walidacji: {report_path}", file=sys.stderr)
        elif not dxf_path.exists() and not pdf_path.exists() and not svg_path.exists():
            write_validation_report(report, default_report_path)
            print(f"Zapisano raport błędów walidacji: {default_report_path}", file=sys.stderr)
        else:
            print(
                "Zachowano istniejące pliki wynikowe w katalogu wyjściowym. "
                "Użyj flagi --report <ścieżka>, aby zapisać raport błędów w osobnym pliku.",
                file=sys.stderr,
            )
        return 1

    # Transactional staging: generate & verify ALL outputs in a staging directory before replacing any target file
    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=".scan2plan_stage_", dir=output_dir))
    report_target = Path(args.report) if args.report else default_report_path

    try:
        staged_dxf = staging_dir / "inventory.dxf"
        staged_pdf = staging_dir / "inventory.pdf"
        staged_svg = staging_dir / "inventory.svg"
        staged_val = staging_dir / "validation.json"

        dxf_result = export_dxf(apartment, staged_dxf)
        pdf_result = export_pdf(
            apartment,
            staged_pdf,
            scale=args.scale,
            paper_size=args.paper,
        )
        with_underlay = bool(getattr(args, "with_underlay", False))
        if with_underlay and (
            apartment.underlay is None or apartment.underlay.calibration is None
        ):
            print(
                "Ostrzeżenie: flaga --with-underlay została zignorowana – model nie zawiera skalibrowanego podkładu archiwalnego.",
                file=sys.stderr,
            )
        svg_result = export_svg(
            apartment,
            staged_svg,
            include_underlay=with_underlay,
            underlay_base_dir=input_path.parent,
        )
        write_validation_report(report, staged_val)

        # Commit all verified artifacts atomically
        staged_dxf.replace(dxf_path)
        staged_pdf.replace(pdf_path)
        staged_svg.replace(svg_path)
        if args.report:
            write_validation_report(report, report_target)
        else:
            staged_val.replace(default_report_path)
    except (
        ExportBlockedError,
        DxfVerificationError,
        DxfImportError,
        PdfVerificationError,
        PdfFontError,
        PdfScaleOverflowError,
        SvgVerificationError,
        GeometryError,
        ValueError,
        OSError,
    ) as exc:
        print(f"Błąd eksportu: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    scale_desc = (
        f"1:{args.scale} ({args.paper})"
        if args.scale is not None
        else f"poglądowy ({args.paper})"
    )
    print(f"Projekt: {apartment.project_id}")
    print(f"Wygenerowano i zweryfikowano DXF: {dxf_path}")
    print(
        f"  - jednostki: mm ($INSUNITS={dxf_result.units_code}), "
        f"odcinki: {dxf_result.line_count}/{dxf_result.expected_line_count}, "
        f"drzwi: {dxf_result.door_entity_count}, okna: {dxf_result.window_entity_count}, "
        f"błędy audytu: {dxf_result.audit_error_count}, poprawki audytu: {dxf_result.audit_fix_count}"
    )
    print(f"Wygenerowano i zweryfikowano PDF: {pdf_path}")
    print(f"  - tryb: {scale_desc}, strony: {pdf_result.page_count}, weryfikacja pypdf: OK")
    print(f"Wygenerowano i zweryfikowano SVG: {svg_path}")
    print(
        f"  - pokoje: {len(svg_result.room_ids_found)}, ściany: {len(svg_result.wall_ids_found)}, "
        f"drzwi: {len(svg_result.door_ids_found)}, okna: {len(svg_result.window_ids_found)}, "
        f"odwrócona oś Y: {'OK' if svg_result.y_axis_inverted_ok else 'BŁĄD'}"
    )
    print(f"Zapisano raport walidacji: {report_target}")
    print(f"Walidacja: {report.status.polish_label}")
    return 0


def _cmd_triangulate(args: argparse.Namespace) -> int:
    input_path = Path(args.measurements_file)
    output_path = Path(args.output)

    if not input_path.exists():
        print(f"Nie znaleziono pliku pomiarów: '{input_path}'.", file=sys.stderr)
        return 1

    try:
        measurement = load_measurement_input_json(input_path)
        apartment, result = build_apartment_from_measurements(measurement)
    except (
        OSError,
        json.JSONDecodeError,
        ValidationError,
        TriangulationError,
        GeometryError,
    ) as exc:
        print(f"Błąd triangulacji pomiarów: {exc}", file=sys.stderr)
        return 1

    val_report = validate_apartment(apartment)
    if not val_report.is_valid:
        print("Zrekonstruowany model nie przeszedł walidacji:", file=sys.stderr)
        _print_validation_summary(val_report, file=sys.stderr)
        return 1

    if result.check_discrepancies_m and not result.within_tolerance:
        print(
            f"Ostrzeżenie: przekątna kontrolna przekracza tolerancję "
            f"({result.max_discrepancy_m * 1000.0:.2f} mm > "
            f"{measurement.check_tolerance_m * 1000.0:.2f} mm).",
            file=sys.stderr,
        )
        for pair_key, disc_m in result.check_discrepancies_m.items():
            print(
                f"  - przekątna {pair_key}: rozbieżność {disc_m * 1000.0:.2f} mm",
                file=sys.stderr,
            )
        return 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")
    payload = json.dumps(
        apartment.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    try:
        tmp_path.write_text(payload + "\n", encoding="utf-8")
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    angles_str = ", ".join(f"{format_pl_number(a, 1)}°" for a in result.interior_angles_deg)
    print(f"Zrekonstruowano geometrię pomieszczenia '{measurement.room_name}' -> {output_path}")
    print(f"  - narożniki: {len(result.coordinates)}, kąty wewnętrzne: {angles_str}")
    if result.convexity_unverified:
        print(
            f"  - UWAGA: istnieje {result.alternative_valid_solutions} możliwych rozwiązań "
            f"(w tym wklęsłe); status ustawiono jako UNVERIFIED – zmierz dodatkową przekątną kontrolną."
        )
    if result.check_discrepancies_m:
        print(
            f"  - kontrola przekątnych (cross-check): maks. odchyłka "
            f"{result.max_discrepancy_m * 1000.0:.2f} mm (OK)"
        )
    return 0


def _cmd_import_underlay(args: argparse.Namespace) -> int:
    source_path = Path(args.input_file)
    output_path = Path(args.output)
    render_png = Path(args.render_png) if args.render_png else None

    if output_path.is_dir():
        print(f"Błąd importu podkładu: ścieżka wyjściowa '{output_path}' jest katalogiem.", file=sys.stderr)
        return 1
    if render_png is not None and render_png.is_dir():
        print(f"Błąd importu podkładu: ścieżka '--render-png' ('{render_png}') jest katalogiem.", file=sys.stderr)
        return 1

    staged_png: Path | None = None
    try:
        if render_png is not None:
            render_png.parent.mkdir(parents=True, exist_ok=True)
            staged_png = render_png.with_name(f".{render_png.name}.stage.png")
        underlay = import_underlay(
            source_path,
            underlay_id=args.underlay_id,
            pdf_page=args.page,
            pdf_dpi=args.dpi,
            render_png_path=staged_png,
            declared_scale=args.declared_scale,
            dxf_units=args.units,
            dxf_layer=args.layer,
        )
        if render_png is not None and underlay.render_image_path is not None:
            underlay = underlay.model_copy(update={"render_image_path": str(render_png)})
        elif render_png is not None:
            print(
                f"Ostrzeżenie: flaga --render-png została zignorowana dla podkładu formatu '{underlay.source_format.value}'.",
                file=sys.stderr,
            )
        save_underlay_json(underlay, output_path)
        if staged_png is not None and render_png is not None and staged_png.exists():
            staged_png.replace(render_png)
    except (UnderlayImportError, CalibrationError, ValueError, OSError) as exc:
        print(f"Błąd importu podkładu: {exc}", file=sys.stderr)
        return 1
    finally:
        if staged_png is not None and staged_png.exists():
            staged_png.unlink(missing_ok=True)

    print(f"Zaimportowano podkład archiwalny '{underlay.id}' -> {output_path}")
    print(
        f"  - format: {underlay.source_format.value}, przestrzeń: {underlay.coordinate_space.value}, "
        f"wymiary: {format_pl_number(underlay.width_units, 1)} x {format_pl_number(underlay.height_units, 1)}"
    )
    print(f"  - SHA-256: {underlay.source_sha256}")
    if underlay.render_image_path:
        print(f"  - obraz podkładu: {underlay.render_image_path}")
    if underlay.calibration is not None:
        print(
            f"  - wstępna skala: {underlay.calibration.meters_per_unit:.8f} m/jedn. "
            f"(status: {underlay.calibration.status.value})"
        )
    else:
        print("  - skala: brak (wymagana kalibracja 2-punktowa)")
    for note in underlay.notes:
        print(f"  - INFO: {note}")
    return 0


def _cmd_calibrate(args: argparse.Namespace) -> int:
    underlay_path = Path(args.underlay_json)
    cal_input_path = Path(args.calibration_json)
    output_path = Path(args.output)

    try:
        underlay = load_underlay_json(underlay_path)
        cal_input = load_calibration_input_json(cal_input_path)
        calibrated = calibrate_underlay(underlay, cal_input)
        save_underlay_json(calibrated, output_path)
    except (
        OSError,
        json.JSONDecodeError,
        ValidationError,
        CalibrationError,
        ValueError,
    ) as exc:
        print(f"Błąd kalibracji podkładu: {exc}", file=sys.stderr)
        return 1

    cal = calibrated.calibration
    assert cal is not None
    print(f"Skalibrowano podkład '{calibrated.id}' -> {output_path}")
    print(
        f"  - skala: {cal.meters_per_unit:.8f} m/jedn., obrót: {format_pl_number(cal.rotation_deg, 2)}°, "
        f"odwrócenie osi Y: {'tak' if cal.y_axis_inverted else 'nie'}"
    )
    print(f"  - status kalibracji: {cal.status.value}")
    if cal.control_checks:
        for chk in cal.control_checks:
            state_lbl = "OK" if chk.within_tolerance else "PRZEKROCZONA TOLERANCJA"
            print(
                f"  - pomiar kontrolny '{chk.measurement_id}': "
                f"{format_pl_number(chk.calibrated_distance_m, 3)} m vs {format_pl_number(chk.expected_distance_m, 3)} m "
                f"(Δ={format_pl_number(chk.discrepancy_m * 1000.0, 1)} mm, {format_pl_number(chk.discrepancy_pct, 2)}% – {state_lbl})"
            )
    else:
        print("  - UWAGA: brak pomiarów kontrolnych – status pozostaje UNVERIFIED.")
    if cal.anisotropy_suspected and cal.anisotropy_ratio is not None:
        pct = (cal.anisotropy_ratio - 1.0) * 100.0
        print(
            f"  - OSTRZEŻENIE: podejrzenie anizotropii/skurczu skanu (~{format_pl_number(pct, 2)}%). "
            f"Zachowano rzeczywiste kąty bez rozciągania osi."
        )
    return 0


def _cmd_vectorize(args: argparse.Namespace) -> int:
    spec_path = Path(args.spec_json)
    output_path = Path(args.output)
    overlay_svg_path = Path(args.overlay_svg) if args.overlay_svg else None

    try:
        spec = load_vectorization_input_json(spec_path)
        apartment = vectorize_from_underlay(spec, base_dir=spec_path.parent)
    except (
        OSError,
        json.JSONDecodeError,
        ValidationError,
        VectorizationError,
        CalibrationError,
        ValueError,
    ) as exc:
        print(f"Błąd wektoryzacji podkładu: {exc}", file=sys.stderr)
        return 1

    report = validate_apartment(apartment)
    if not report.is_valid:
        print("Wektoryzacja zablokowana: wynikowy model zawiera błędy walidacji.", file=sys.stderr)
        _print_validation_summary(report, file=sys.stderr)
        return 1

    if output_path.is_dir():
        print(f"Błąd wektoryzacji podkładu: ścieżka wyjściowa '{output_path}' jest katalogiem.", file=sys.stderr)
        return 1
    if overlay_svg_path is not None and overlay_svg_path.is_dir():
        print(f"Błąd wektoryzacji podkładu: ścieżka '--overlay-svg' ('{overlay_svg_path}') jest katalogiem.", file=sys.stderr)
        return 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_json = output_path.with_name(f".{output_path.name}.tmp")
    tmp_svg: Path | None = None
    payload = json.dumps(
        apartment.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    try:
        tmp_json.write_text(payload + "\n", encoding="utf-8")
        if overlay_svg_path is not None:
            overlay_svg_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_svg = overlay_svg_path.with_name(f".{overlay_svg_path.name}.stage.svg")
            export_underlay_overlay_svg(
                apartment,
                tmp_svg,
                base_dir=spec_path.parent,
                embed_image=True,
            )
        tmp_json.replace(output_path)
        if tmp_svg is not None and overlay_svg_path is not None and tmp_svg.exists():
            tmp_svg.replace(overlay_svg_path)
    except (SvgVerificationError, ExportBlockedError, DxfImportError, ValueError, OSError) as exc:
        print(f"Błąd zapisu wyników wektoryzacji: {exc}", file=sys.stderr)
        return 1
    finally:
        if tmp_json.exists():
            tmp_json.unlink(missing_ok=True)
        if tmp_svg is not None and tmp_svg.exists():
            tmp_svg.unlink(missing_ok=True)

    print(f"Zwektoryzowano model mieszkania ({apartment.state.value}, schema {apartment.schema_version}) -> {output_path}")
    print(f"  - pokoje: {len(apartment.rooms)}, narożniki: {len(apartment.vertices)}, ściany: {len(apartment.walls)}, otwory: {len(apartment.openings)}")
    if overlay_svg_path is not None:
        print(f"  - podgląd weryfikacyjny overlay SVG: {overlay_svg_path}")
    print(f"Walidacja: {report.status.polish_label}")
    return 0


def _printable(text: str) -> str:
    """Drop control characters, so text from a model cannot drive the terminal."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c)[0] != "C")


def _cmd_transcribe(args: argparse.Namespace) -> int:
    from scan2plan.audio import RecordingError, prepare_recording, transcript_id_for
    from scan2plan.gemini_adapter import DEFAULT_TRANSCRIPTION_MODEL, GeminiTranscriber
    from scan2plan.llm_adapter import LlmAdapterError

    try:
        store = WorkspaceStore(Path(args.workspace))
        transcriber = GeminiTranscriber(args.model or DEFAULT_TRANSCRIPTION_MODEL)
        recording = prepare_recording(store, args.recording)
        existing = store.transcript_path(transcript_id_for(recording))
        if existing.exists():
            print(
                f"BŁĄD: Transkrypcja tego nagrania już istnieje: {store.to_relative_posix(existing)}. "
                "Aby zlecić ją ponownie, usuń ten plik.",
                file=sys.stderr,
            )
            return 1
        for warning in recording.warnings:
            print(f"OSTRZEŻENIE: {warning}")
        print(f"Wysyłam nagranie ({format_pl_number(recording.duration_s, decimals=1)} s) do Google Gemini...")
        transcript = transcriber.transcribe(recording)
        # Shown before saving, so paid-for text is not lost when the disk refuses it.
        print(f"\n{_printable(transcript.text)}\n")
        path = store.write_transcript(transcript)
    except (WorkspaceError, WorkspaceNotFoundError, RecordingError, LlmAdapterError, ValueError) as exc:
        print(f"BŁĄD: {exc}", file=sys.stderr)
        return 1
    print(f"Zapisano: {store.to_relative_posix(path)}")
    print("Sprawdź liczby i w razie potrzeby popraw pole \"text\" w tym pliku.")
    return 0


_PROPOSAL_STATUS_LABELS = {
    "ready_for_preview": "gotowa do podglądu",
    "requires_clarification": "wymaga doprecyzowania",
    "blocked_policy": "zablokowana przez zasady",
    "rejected": "odrzucona",
}


def _cmd_propose(args: argparse.Namespace) -> int:
    from scan2plan.ai_proposals import FieldNoteTranscript, evaluate_proposal_batch
    from scan2plan.gemini_adapter import DEFAULT_PROPOSAL_MODEL, GeminiProposalExtractor
    from scan2plan.llm_adapter import LlmAdapterError, build_context_summary

    if (args.transcript is None) == (args.text is None):
        print("BŁĄD: Podaj plik transkrypcji albo treść notatki w opcji --text.", file=sys.stderr)
        return 1
    try:
        store = WorkspaceStore(Path(args.workspace))
        extractor = GeminiProposalExtractor(args.model or DEFAULT_PROPOSAL_MODEL)
        project_path, apartment, _ = store.read_apartment(args.project)
        if not validate_apartment(apartment).is_valid:
            print("BŁĄD: Projekt zawiera błędy. Sprawdź go poleceniem 'validate'.", file=sys.stderr)
            return 1
        if args.text is None:
            transcript = store.read_transcript(args.transcript)
        elif args.text.strip():
            transcript = FieldNoteTranscript(transcript_id="note_typed", text=args.text, origin="typed_text")
        else:
            print("BŁĄD: Treść notatki jest pusta.", file=sys.stderr)
            return 1
        print("Wysyłam notatkę i listę elementów mieszkania do Google Gemini...")
        batch = extractor.extract(transcript, build_context_summary(apartment))
        result = evaluate_proposal_batch(
            apartment,
            batch,
            transcript,
            base_revision=0,
            include_proposed_scene=False,
            underlay_base_dir=project_path.parent,
            allowed_root=store.root,
        )
    except ValidationError:
        print("BŁĄD: Notatka jest zbyt długa (limit: 20 000 znaków) albo niepoprawna.", file=sys.stderr)
        return 1
    except (WorkspaceError, WorkspaceNotFoundError, LlmAdapterError, ValueError) as exc:
        print(f"BŁĄD: {exc}", file=sys.stderr)
        return 1

    lines = [f"\nPropozycje: {len(result.assessments)}"]
    for number, assessment in enumerate(result.assessments, start=1):
        proposal = assessment.proposal
        lines.append(f"{number}. [{_PROPOSAL_STATUS_LABELS[proposal.status.value]}] „{proposal.raw_source_excerpt}”")
        if assessment.preview is not None:
            lines.append(f"   Zmiana: {assessment.preview.operation_summary_pl}")
        lines += [f"   Pytanie: {question.text_pl}" for question in proposal.clarification_questions]
        lines += [f"   Powód: {issue.message_pl}" for issue in proposal.issues]
        lines += [f"   Uwaga: {warning}" for warning in proposal.warnings]
    lines += [f"Dawny stan (bez zmian w modelu): „{d.raw_source_excerpt}”" for d in result.historical_declarations]
    lines += [f"Pytanie: {question.text_pl}" for question in result.clarification_questions]
    lines += [f"Uwaga: {issue.message_pl}" for issue in result.issues]
    lines.append("\nProgram niczego nie zmienił w projekcie.")
    print(_printable("\n".join(lines)))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    host = str(args.host).strip().lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"BŁĄD BEZPIECZEŃSTWA: Serwer Scan2Plan AI może wiązać się wyłącznie z interfejsem "
            f"lokalnym (127.0.0.1, localhost lub ::1). Odrzucono --host '{args.host}'.",
            file=sys.stderr,
        )
        return 1

    port = int(args.port)
    if port < 1 or port > 65535:
        print(f"BŁĄD: Nieprawidłowy numer portu: {port} (dozwolony zakres 1..65535).", file=sys.stderr)
        return 1

    workspace = Path(args.workspace)
    if not workspace.exists() or not workspace.is_dir():
        print(
            f"BŁĄD: Katalog roboczy (--workspace) nie istnieje lub nie jest katalogiem: '{workspace}'.",
            file=sys.stderr,
        )
        return 1

    frontend_dist: Path | None = None
    if args.frontend_dist is not None:
        frontend_dist = Path(args.frontend_dist)
        if not frontend_dist.exists() or not frontend_dist.is_dir():
            print(
                f"BŁĄD: Katalog --frontend-dist nie istnieje lub nie jest katalogiem: '{frontend_dist}'.",
                file=sys.stderr,
            )
            return 1

    try:
        import uvicorn
        from scan2plan.api import create_app
    except ImportError as exc:
        print(
            f"BŁĄD: Brak opcjonalnych zależności serwera [web] (FastAPI / Uvicorn): {exc}. "
            f"Zainstaluj: pip install -e '.[web]'.",
            file=sys.stderr,
        )
        return 1

    try:
        app = create_app(
            workspace=workspace,
            port=port,
            frontend_dist=frontend_dist,
        )
    except Exception as exc:
        print(f"BŁĄD inicjalizacji serwera lokalnego: {exc}", file=sys.stderr)
        return 1

    url_host = f"[{host}]" if ":" in host else host
    print(f"Scan2Plan AI – lokalny serwer API: http://{url_host}:{port}")
    print(f"Katalog roboczy (--workspace): {workspace.resolve()}")
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _parse_optional_scale(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    if cleaned.startswith("1:"):
        cleaned = cleaned[2:]
    if cleaned not in ("20", "50", "100"):
        raise ValueError(f"Nieobsługiwana skala '{raw}'. Dozwolone: 1:20, 1:50, 1:100.")
    return int(cleaned)


def _load_cli_dossier(dossier_arg: str | None):
    from scan2plan.documentation import DocumentationDossier

    if not dossier_arg:
        return None
    dpath = Path(dossier_arg)
    if not dpath.is_file():
        raise FileNotFoundError(f"Plik dossier nie istnieje: '{dpath}'.")
    return DocumentationDossier.model_validate_json(dpath.read_bytes())


def _sanitize_cli_stem(project_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", project_id.strip()).strip("._")
    return cleaned or "scan2plan_export"


def _cmd_export_docs(args: argparse.Namespace) -> int:
    from scan2plan.documentation import DocsDependencyError, DocumentationError
    from scan2plan.docx_export import DocxVerificationError, export_docx
    from scan2plan.photo_pdf_export import PhotoPdfError, PhotoPdfVerificationError, export_photo_pdf
    from scan2plan.xlsx_export import XlsxVerificationError, export_xlsx

    try:
        input_path = Path(args.input_file)
        apartment, report = load_and_validate_json(input_path)
        report = report_with_rejected_errors(report)
    except (OSError, ValidationError, ValueError) as exc:
        print(f"BŁĄD: Nie udało się wczytać modelu mieszkania: {exc}", file=sys.stderr)
        return 1
    if not report.is_valid:
        print(
            f"BŁĄD: Eksport dokumentacji zablokowany przez {report.error_count} błędów walidacji.",
            file=sys.stderr,
        )
        return 1

    try:
        dossier = _load_cli_dossier(args.dossier)
        out_dir = Path(args.output)
        photo_root = Path(args.photo_root) if args.photo_root else input_path.resolve().parent
        stem = _sanitize_cli_stem(apartment.project_id)
        linked_name = dossier.linked_relative_path if dossier is not None else input_path.name
        fmt = args.format

        # Stage all artifacts in a temp directory first so partial failures never overwrite valid outputs.
        staged: list[tuple[Path, str]] = []
        with tempfile.TemporaryDirectory(prefix="scan2plan_docs_") as stage_dir_str:
            stage = Path(stage_dir_str)
            if fmt in ("all", "docx"):
                fname = f"{stem}_karta_lokalu.docx"
                r = export_docx(
                    apartment,
                    stage / fname,
                    dossier,
                    linked_relative_path=linked_name,
                    include_floor_plan=not args.no_floor_plan,
                )
                staged.append((r.path, fname))
            if fmt in ("all", "xlsx"):
                fname = f"{stem}_zestawienie.xlsx"
                r = export_xlsx(
                    apartment,
                    stage / fname,
                    dossier,
                    linked_relative_path=linked_name,
                )
                staged.append((r.path, fname))
            if fmt in ("all", "photos_pdf"):
                fname = f"{stem}_dokumentacja_foto.pdf"
                r = export_photo_pdf(
                    apartment,
                    stage / fname,
                    dossier,
                    photo_root=photo_root,
                    linked_relative_path=linked_name,
                )
                staged.append((r.path, fname))

            out_dir.mkdir(parents=True, exist_ok=True)
            for staged_path, fname in staged:
                target = out_dir / fname
                fd, tmp_name = tempfile.mkstemp(dir=out_dir, prefix=f".{fname}.", suffix=".tmp")
                tmp_path = Path(tmp_name)
                try:
                    os.close(fd)
                    shutil.copyfile(staged_path, tmp_path)
                    os.replace(tmp_path, target)
                except BaseException:
                    tmp_path.unlink(missing_ok=True)
                    raise
                print(f"OK: {target}")
        return 0
    except (
        DocsDependencyError,
        DocumentationError,
        ExportBlockedError,
        GeometryError,
        PhotoPdfError,
        XlsxVerificationError,
        DocxVerificationError,
        PhotoPdfVerificationError,
        PdfFontError,
        OSError,
        ValidationError,
        ValueError,
    ) as exc:
        print(f"BŁĄD eksportu dokumentacji: {exc}", file=sys.stderr)
        return 1


def _cmd_export_package(args: argparse.Namespace) -> int:
    from scan2plan.documentation import DocsDependencyError, DocumentationError
    from scan2plan.docx_export import DocxVerificationError
    from scan2plan.package_export import ZipVerificationError, export_documentation_package
    from scan2plan.photo_pdf_export import PhotoPdfError, PhotoPdfVerificationError
    from scan2plan.xlsx_export import XlsxVerificationError

    try:
        input_path = Path(args.input_file)
        apartment, report = load_and_validate_json(input_path)
        report = report_with_rejected_errors(report)
    except (OSError, ValidationError, ValueError) as exc:
        print(f"BŁĄD: Nie udało się wczytać modelu mieszkania: {exc}", file=sys.stderr)
        return 1
    if not report.is_valid:
        print(
            f"BŁĄD: Eksport paczki ZIP zablokowany przez {report.error_count} błędów walidacji.",
            file=sys.stderr,
        )
        return 1

    try:
        dossier = _load_cli_dossier(args.dossier)
        scale = _parse_optional_scale(args.scale)
        in_parent = input_path.resolve().parent
        photo_root = Path(args.photo_root) if args.photo_root else in_parent
        linked_name = dossier.linked_relative_path if dossier is not None else input_path.name
        res = export_documentation_package(
            apartment,
            Path(args.output),
            dossier,
            photo_root=photo_root,
            linked_relative_path=linked_name,
            pdf_scale=scale,
            paper_size=args.paper,
            underlay_base_dir=in_parent,
            allowed_root=photo_root,
            include_docx=not args.no_docx,
            include_xlsx=not args.no_xlsx,
            include_photo_pdf=not args.no_photo_pdf,
            include_floor_plan_in_docx=not args.no_floor_plan,
        )
        print(f"ZIP OK: {res.path} (plików: {res.entry_count}, CRC OK: {res.crc_ok})")
        return 0
    except (
        DocsDependencyError,
        DocumentationError,
        ExportBlockedError,
        GeometryError,
        DxfVerificationError,
        PdfFontError,
        PdfScaleOverflowError,
        PdfVerificationError,
        SvgVerificationError,
        PhotoPdfError,
        XlsxVerificationError,
        DocxVerificationError,
        PhotoPdfVerificationError,
        ZipVerificationError,
        OSError,
        ValidationError,
        ValueError,
    ) as exc:
        print(f"BŁĄD eksportu paczki ZIP: {exc}", file=sys.stderr)
        return 1


def _atomic_copy_to(src_path: Path, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target_path.parent, prefix=f".{target_path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as dst, src_path.open("rb") as src:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(tmp_path, target_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _cmd_clone_state(args: argparse.Namespace) -> int:
    from scan2plan.change_history import ChangeHistoryError, clone_apartment_to_state
    from scan2plan.models import ApartmentState

    try:
        target_state = ApartmentState(args.state)
    except ValueError:
        print(
            f"BŁĄD: Nieprawidłowy stan '{args.state}'. "
            "Dozwolone: archival, observed, proposed, as_built.",
            file=sys.stderr,
        )
        return 1

    try:
        if args.workspace:
            store = WorkspaceStore(Path(args.workspace))
            src_resolved, src_apt, _ = store.read_apartment(args.input_file)
            report = validate_apartment(src_apt)
            if not report.is_valid:
                print(
                    f"BŁĄD: Klonowanie stanu zablokowane przez {report.error_count} błędów walidacji.",
                    file=sys.stderr,
                )
                return 1
            src_rel = store.to_relative_posix(src_resolved)
            saved_path, _, _, _ = store.clone_project_state(
                src_rel,
                args.output,
                target_state,
                source_apartment=src_apt,
                source_revision=0,
                new_name=args.name,
                note=args.note,
                overwrite=args.overwrite,
            )
            print(f"OK: Sklonowano '{src_rel}' -> '{store.to_relative_posix(saved_path)}' ({target_state.value})")
            return 0

        input_path = Path(args.input_file)
        apartment, report = load_and_validate_json(input_path)
        if apartment is None or not report.is_valid:
            _print_validation_summary(report, file=sys.stderr)
            return 1
        out_path = Path(args.output)
        if out_path.exists() and not args.overwrite:
            print(
                f"BŁĄD: Plik docelowy '{out_path}' już istnieje (użyj --overwrite, aby nadpisać).",
                file=sys.stderr,
            )
            return 1
        cloned = clone_apartment_to_state(apartment, target_state, new_name=args.name)
        payload = (cloned.model_dump_json(indent=2) + "\n").encode("utf-8")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=f".{out_path.name}.", suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, out_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        print(f"OK: Sklonowano '{input_path}' -> '{out_path}' ({target_state.value})")
        return 0
    except (ChangeHistoryError, WorkspaceError, WorkspaceNotFoundError, OSError, ValidationError, ValueError) as exc:
        print(f"BŁĄD klonowania stanu: {exc}", file=sys.stderr)
        return 1


def _cmd_diff(args: argparse.Namespace) -> int:
    from scan2plan.diff_docs_export import DiffDocxVerificationError, DiffXlsxVerificationError
    from scan2plan.diff_dxf_export import DiffDxfVerificationError, export_diff_dxf
    from scan2plan.diff_engine import (
        DiffBlockedError,
        DiffMode,
        DiffOptions,
        DiffViewMode,
        compare_apartments,
    )
    from scan2plan.diff_pdf_export import (
        DiffPdfVerificationError,
        export_diff_pdf,
        export_diff_report_pdf,
    )
    from scan2plan.diff_svg_export import DiffSvgVerificationError, export_diff_svg
    from scan2plan.documentation import DocsDependencyError
    from scan2plan.package_export import ZipVerificationError, export_diff_package

    fmt = args.format
    include_docs = not args.no_docs
    needs_docs = fmt in ("xlsx", "docx") or (fmt in ("all", "zip") and include_docs)

    try:
        if needs_docs:
            from scan2plan.docx_export import _require_python_docx
            from scan2plan.xlsx_export import _require_openpyxl

            _require_openpyxl()
            _require_python_docx()

        base_path = Path(args.baseline_file)
        tgt_path = Path(args.target_file)
        baseline, b_report = load_and_validate_json(base_path)
        if baseline is None or not b_report.is_valid:
            print(f"BŁĄD walidacji stanu bazowego '{base_path}':", file=sys.stderr)
            _print_validation_summary(b_report, file=sys.stderr)
            return 1
        target, t_report = load_and_validate_json(tgt_path)
        if target is None or not t_report.is_valid:
            print(f"BŁĄD walidacji stanu docelowego '{tgt_path}':", file=sys.stderr)
            _print_validation_summary(t_report, file=sys.stderr)
            return 1
        mode = DiffMode(args.mode)
        view_mode = DiffViewMode(args.view)
        scale = _parse_optional_scale(args.scale)
        opts = DiffOptions(mode=mode, tolerance_m=args.tolerance)
        diff = compare_apartments(
            baseline,
            target,
            options=opts,
            baseline_label=base_path.name,
            target_label=tgt_path.name,
            baseline_path=base_path.name,
            target_path=tgt_path.name,
        )
        out = Path(args.output)

        if fmt == "all":
            if out.exists() and not out.is_dir():
                print(
                    f"BŁĄD: Ścieżka wyjściowa '{out}' istnieje i nie jest katalogiem.",
                    file=sys.stderr,
                )
                return 1
            staged: list[tuple[Path, str]] = []
            with tempfile.TemporaryDirectory(prefix="scan2plan_diff_cli_") as stage_dir_str:
                stage = Path(stage_dir_str)
                diff_json_p = stage / "diff.json"
                diff_json_p.write_text(diff.model_dump_json(indent=2) + "\n", encoding="utf-8")
                staged.append((diff_json_p, "diff.json"))

                rep_p = stage / "raport_roznic.pdf"
                export_diff_report_pdf(diff, baseline, target, rep_p, paper=args.paper)
                staged.append((rep_p, "raport_roznic.pdf"))

                for vm, stem in (
                    (DiffViewMode.DEMOLITION, "rzut_wyburzen"),
                    (DiffViewMode.NEW_ELEMENTS, "rzut_nowych_elementow"),
                    (DiffViewMode.COMBINED, "porownanie_laczne"),
                ):
                    svg_p = stage / f"{stem}.svg"
                    export_diff_svg(diff, baseline, target, svg_p, view_mode=vm)
                    staged.append((svg_p, f"{stem}.svg"))

                    dxf_p = stage / f"{stem}.dxf"
                    export_diff_dxf(diff, baseline, target, dxf_p, view_mode=vm)
                    staged.append((dxf_p, f"{stem}.dxf"))

                    pdf_p = stage / f"{stem}.pdf"
                    export_diff_pdf(
                        diff, baseline, target, pdf_p, view_mode=vm, scale=scale, paper=args.paper
                    )
                    staged.append((pdf_p, f"{stem}.pdf"))

                if include_docs:
                    from scan2plan.diff_docs_export import export_diff_docx, export_diff_xlsx

                    xlsx_p = stage / "raport_roznic.xlsx"
                    export_diff_xlsx(diff, xlsx_p)
                    staged.append((xlsx_p, "raport_roznic.xlsx"))

                    docx_p = stage / "raport_roznic.docx"
                    export_diff_docx(diff, baseline, target, docx_p)
                    staged.append((docx_p, "raport_roznic.docx"))

                # Transactional batch commit with backup rollback if any rename fails.
                out.mkdir(parents=True, exist_ok=True)
                backups: list[tuple[Path, bytes | None]] = []
                for _, fname in staged:
                    dst = out / fname
                    if dst.exists() and not dst.is_file():
                        raise ValueError(f"Element docelowy '{dst}' istnieje i nie jest zwykłym plikiem.")
                    backups.append((dst, dst.read_bytes() if dst.is_file() else None))
                try:
                    for staged_path, fname in staged:
                        _atomic_copy_to(staged_path, out / fname)
                except BaseException:
                    for dst, prev_bytes in backups:
                        if prev_bytes is None:
                            try:
                                dst.unlink(missing_ok=True)
                            except OSError:
                                pass
                        else:
                            bp: Path | None = None
                            try:
                                with tempfile.NamedTemporaryFile(dir=out, delete=False) as bf:
                                    bp = Path(bf.name)
                                    bf.write(prev_bytes)
                                    bf.flush()
                                    os.fsync(bf.fileno())
                                os.replace(bp, dst)
                                bp = None
                            except OSError:
                                pass
                            finally:
                                if bp is not None:
                                    try:
                                        bp.unlink(missing_ok=True)
                                    except OSError:
                                        pass
                    raise
                for _, fname in staged:
                    print(f"OK: {out / fname}")
        elif fmt == "json":
            with tempfile.TemporaryDirectory(prefix="scan2plan_diff_cli_") as stage_dir_str:
                p = Path(stage_dir_str) / "diff.json"
                p.write_text(diff.model_dump_json(indent=2) + "\n", encoding="utf-8")
                _atomic_copy_to(p, out)
            print(f"OK: {out}")
        elif fmt == "svg":
            export_diff_svg(diff, baseline, target, out, view_mode=view_mode)
            print(f"OK: {out}")
        elif fmt == "dxf":
            export_diff_dxf(diff, baseline, target, out, view_mode=view_mode)
            print(f"OK: {out}")
        elif fmt == "pdf":
            export_diff_pdf(diff, baseline, target, out, view_mode=view_mode, scale=scale, paper=args.paper)
            print(f"OK: {out}")
        elif fmt == "report_pdf":
            export_diff_report_pdf(diff, baseline, target, out, paper=args.paper)
            print(f"OK: {out}")
        elif fmt == "xlsx":
            from scan2plan.diff_docs_export import export_diff_xlsx

            export_diff_xlsx(diff, out)
            print(f"OK: {out}")
        elif fmt == "docx":
            from scan2plan.diff_docs_export import export_diff_docx

            export_diff_docx(diff, baseline, target, out)
            print(f"OK: {out}")
        else:
            res = export_diff_package(
                diff,
                baseline,
                target,
                out,
                scale=scale,
                paper=args.paper,
                include_docs=include_docs,
            )
            print(f"ZIP OK: {res.path} (plików: {res.entry_count}, CRC OK: {res.crc_ok})")

        if diff.summary.structural_warning_count > 0:
            print(
                f"UWAGA: Ostrzeżenia konstrukcyjne: {diff.summary.structural_warning_count} "
                f"(krytyczne: {diff.summary.critical_warning_count})."
            )
        return 0
    except (
        DocsDependencyError,
        DiffBlockedError,
        DiffSvgVerificationError,
        DiffDxfVerificationError,
        DiffPdfVerificationError,
        DiffXlsxVerificationError,
        DiffDocxVerificationError,
        ZipVerificationError,
        PdfFontError,
        PdfScaleOverflowError,
        GeometryError,
        OSError,
        ValidationError,
        ValueError,
    ) as exc:
        print(f"BŁĄD porównania różnicowego: {exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    """Create top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="scan2plan",
        description="Scan2Plan AI – deterministyczny rdzeń geometryczny i lokalny edytor (v0.4).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser(
        "validate",
        help="Waliduj plik JSON z modelem mieszkania (v1.0, v1.1 lub v1.2).",
    )
    validate_parser.add_argument("input_file", help="Ścieżka do pliku JSON modelu mieszkania.")
    validate_parser.add_argument(
        "--report",
        default=None,
        help="Opcjonalna ścieżka zapisu raportu walidacji JSON.",
    )
    validate_parser.set_defaults(func=_cmd_validate)

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="Wyświetl obliczone metryki geometryczne pomieszczeń (brutto i netto).",
    )
    inspect_parser.add_argument("input_file", help="Ścieżka do pliku JSON modelu mieszkania.")
    inspect_parser.set_defaults(func=_cmd_inspect)

    export_parser = subparsers.add_parser(
        "export",
        help="Wygeneruj i zweryfikuj inventory.dxf, inventory.pdf, inventory.svg oraz validation.json.",
    )
    export_parser.add_argument("input_file", help="Ścieżka do pliku JSON modelu mieszkania.")
    export_parser.add_argument(
        "--output",
        "-o",
        required=True,
        help="Katalog docelowy plików wynikowych.",
    )
    export_parser.add_argument(
        "--scale",
        type=_parse_scale_arg,
        default=None,
        help="Skala wydruku PDF: preview (domyślnie), 1:20, 1:50 lub 1:100.",
    )
    export_parser.add_argument(
        "--paper",
        choices=("A4", "A3"),
        default="A4",
        help="Format arkusza PDF: A4 (domyślnie) lub A3.",
    )
    export_parser.add_argument(
        "--report",
        default=None,
        help="Opcjonalna ścieżka zapisu raportu walidacji JSON.",
    )
    export_parser.add_argument(
        "--with-underlay",
        action="store_true",
        help="Osadź skalibrowany podkład archiwalny i linie kalibracji w eksportowanym pliku SVG (schema 1.2).",
    )
    export_parser.set_defaults(func=_cmd_export)

    tri_parser = subparsers.add_parser(
        "triangulate",
        help="Przelicz pomiary z dalmierza (długości boków + przekątne) na model mieszkania JSON.",
    )
    tri_parser.add_argument(
        "measurements_file",
        help="Ścieżka do pliku JSON z pomiarami dalmierza.",
    )
    tri_parser.add_argument(
        "--output",
        "-o",
        required=True,
        help="Ścieżka docelowa wygenerowanego pliku apartment.json.",
    )
    tri_parser.set_defaults(func=_cmd_triangulate)

    imp_parser = subparsers.add_parser(
        "import-underlay",
        help="Zaimportuj archiwalny rzut (PDF, JPG, PNG, DXF) jako niemodyfikowany podkład referencyjny.",
    )
    imp_parser.add_argument("input_file", help="Ścieżka do pliku PDF, JPG, PNG lub DXF.")
    imp_parser.add_argument("--output", "-o", required=True, help="Ścieżka wyjściowa underlay.json.")
    imp_parser.add_argument("--id", dest="underlay_id", default=None, help="Opcjonalny identyfikator podkładu.")
    imp_parser.add_argument("--page", type=int, default=1, help="Numer strony PDF (domyślnie 1).")
    imp_parser.add_argument("--dpi", type=float, default=DEFAULT_PDF_DPI, help="DPI rasteryzacji PDF (72..600).")
    imp_parser.add_argument("--render-png", default=None, help="Opcjonalna ścieżka zapisu zrasteryzowanego PNG.")
    imp_parser.add_argument("--units", default=None, help="Jawne jednostki dla DXF (mm, cm, m, in, ft).")
    imp_parser.add_argument("--declared-scale", type=int, default=None, help="Deklarowany mianownik skali PDF (np. 50 dla 1:50).")
    imp_parser.add_argument("--layer", default=None, help="Opcjonalny filtr warstwy DXF.")
    imp_parser.set_defaults(func=_cmd_import_underlay)

    cal_parser = subparsers.add_parser(
        "calibrate",
        help="Wykonaj izotropową kalibrację 2-punktową podkładu z pomiarami kontrolnymi (cross-check).",
    )
    cal_parser.add_argument("underlay_json", help="Ścieżka do pliku underlay.json.")
    cal_parser.add_argument("calibration_json", help="Ścieżka do pliku specyfikacji kalibracji JSON.")
    cal_parser.add_argument("--output", "-o", required=True, help="Ścieżka zapisu skalibrowanego podkładu JSON.")
    cal_parser.set_defaults(func=_cmd_calibrate)

    vec_parser = subparsers.add_parser(
        "vectorize",
        help="Przekształć ręcznie odczytane punkty z podkładu w zwalidowany model Apartment JSON (schema 1.2).",
    )
    vec_parser.add_argument("spec_json", help="Ścieżka do pliku specyfikacji wektoryzacji JSON.")
    vec_parser.add_argument("--output", "-o", required=True, help="Ścieżka docelowa apartment.json.")
    vec_parser.add_argument("--overlay-svg", default=None, help="Opcjonalna ścieżka weryfikacyjnego pliku overlay.svg.")
    vec_parser.set_defaults(func=_cmd_vectorize)

    transcribe_parser = subparsers.add_parser(
        "transcribe",
        help="Zamień notatkę głosową na tekst w Google Gemini (wymaga własnego klucza GEMINI_API_KEY).",
    )
    transcribe_parser.add_argument("recording", help="Ścieżka nagrania względem katalogu roboczego.")
    transcribe_parser.add_argument("--workspace", required=True, help="Katalog roboczy z nagraniem.")
    transcribe_parser.add_argument("--model", default=None, help="Opcjonalna nazwa modelu transkrypcji Gemini.")
    transcribe_parser.set_defaults(func=_cmd_transcribe)

    propose_parser = subparsers.add_parser(
        "propose",
        help="Pokaż propozycje zmian z notatki (Google Gemini, wymaga GEMINI_API_KEY; nie zmienia projektu).",
    )
    propose_parser.add_argument("project", help="Ścieżka projektu JSON względem katalogu roboczego.")
    propose_parser.add_argument("transcript", nargs="?", default=None, help="Plik transkrypcji z polecenia transcribe.")
    propose_parser.add_argument("--text", default=None, help="Treść notatki wpisana ręcznie zamiast pliku.")
    propose_parser.add_argument("--workspace", required=True, help="Katalog roboczy z projektem.")
    propose_parser.add_argument("--model", default=None, help="Opcjonalna nazwa modelu Gemini.")
    propose_parser.set_defaults(func=_cmd_propose)

    serve_parser = subparsers.add_parser(
        "serve",
        help="Uruchom lokalny serwer FastAPI edytora (wyłącznie interfejs loopback 127.0.0.1).",
    )
    serve_parser.add_argument(
        "--workspace",
        required=True,
        help="Katalog roboczy z projektami JSON (dostęp plikowy ograniczony wyłącznie do tego katalogu).",
    )
    serve_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Adres bindowania (domyślnie i wyłącznie loopback: 127.0.0.1, localhost lub ::1).",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port HTTP lokalnego serwera (domyślnie 8000).",
    )
    serve_parser.add_argument(
        "--frontend-dist",
        default=None,
        help="Opcjonalna ścieżka do zbudowanego katalogu frontend/dist.",
    )
    serve_parser.set_defaults(func=_cmd_serve)

    export_docs_parser = subparsers.add_parser(
        "export-docs",
        help="Wygeneruj robocze dokumenty DOCX, XLSX i PDF foto (opcjonalna grupa [docs]).",
    )
    export_docs_parser.add_argument("input_file", help="Ścieżka do pliku JSON modelu mieszkania.")
    export_docs_parser.add_argument("--output", "-o", required=True, help="Katalog wyjściowy.")
    export_docs_parser.add_argument("--dossier", default=None, help="Opcjonalny plik DocumentationDossier JSON.")
    export_docs_parser.add_argument(
        "--photo-root", default=None, help="Katalog główny dla zdjęć z dossier (domyślnie katalog projektu)."
    )
    export_docs_parser.add_argument(
        "--format",
        choices=("all", "docx", "xlsx", "photos_pdf"),
        default="all",
        help="Zakres generowanych dokumentów (domyślnie all).",
    )
    export_docs_parser.add_argument("--no-floor-plan", action="store_true", help="Pomiń rzut 2D w DOCX.")
    export_docs_parser.set_defaults(func=_cmd_export_docs)

    export_pkg_parser = subparsers.add_parser(
        "export-package",
        help="Wygeneruj transakcyjną paczkę ZIP z manifestem SHA-256 i testzip().",
    )
    export_pkg_parser.add_argument("input_file", help="Ścieżka do pliku JSON modelu mieszkania.")
    export_pkg_parser.add_argument("--output", "-o", required=True, help="Docelowa ścieżka pliku .zip.")
    export_pkg_parser.add_argument("--dossier", default=None, help="Opcjonalny plik DocumentationDossier JSON.")
    export_pkg_parser.add_argument(
        "--photo-root", default=None, help="Katalog główny dla zdjęć/podkładów (domyślnie katalog projektu)."
    )
    export_pkg_parser.add_argument("--scale", default=None, help="Opcjonalna skala PDF: 1:20, 1:50 lub 1:100.")
    export_pkg_parser.add_argument("--paper", choices=("A4", "A3"), default="A4", help="Format arkusza PDF.")
    export_pkg_parser.add_argument("--no-docx", action="store_true", help="Pomiń kartę DOCX w paczce.")
    export_pkg_parser.add_argument("--no-xlsx", action="store_true", help="Pomiń zestawienie XLSX w paczce.")
    export_pkg_parser.add_argument("--no-photo-pdf", action="store_true", help="Pomiń PDF foto w paczce.")
    export_pkg_parser.add_argument("--no-floor-plan", action="store_true", help="Pomiń rzut 2D w DOCX.")
    export_pkg_parser.set_defaults(func=_cmd_export_package)

    clone_parser = subparsers.add_parser(
        "clone-state",
        help="Sklonuj model lokalu do nowego stanu cyklu życia z zachowaniem project_id i blokad APPROVED.",
    )
    clone_parser.add_argument("input_file", help="Ścieżka do źródłowego pliku JSON (lub względna w --workspace).")
    clone_parser.add_argument(
        "--state",
        required=True,
        choices=("archival", "observed", "proposed", "as_built"),
        help="Docelowy stan cyklu życia modelu.",
    )
    clone_parser.add_argument("--output", "-o", required=True, help="Ścieżka pliku docelowego JSON.")
    clone_parser.add_argument("--name", default=None, help="Opcjonalna nowa nazwa lokalu.")
    clone_parser.add_argument("--note", default=None, help="Opcjonalna notatka do rodowodu (lineage).")
    clone_parser.add_argument(
        "--workspace",
        default=None,
        help="Opcjonalny katalog roboczy (zapisuje także sidecar history/ z lineage).",
    )
    clone_parser.add_argument("--overwrite", action="store_true", help="Pozwól nadpisać istniejący plik.")
    clone_parser.set_defaults(func=_cmd_clone_state)

    diff_parser = subparsers.add_parser(
        "diff",
        help="Porównaj dwa stany lokalu i wygeneruj raport różnic oraz rzuty wyburzeń/nowych elementów.",
    )
    diff_parser.add_argument("baseline_file", help="Ścieżka do pliku JSON stanu bazowego.")
    diff_parser.add_argument("target_file", help="Ścieżka do pliku JSON stanu docelowego.")
    diff_parser.add_argument(
        "--output",
        "-o",
        required=True,
        help="Katalog docelowy (dla --format all) lub ścieżka pliku (dla pojedynczego formatu).",
    )
    diff_parser.add_argument(
        "--mode",
        choices=("id_and_geometry", "id_only"),
        default="id_and_geometry",
        help="Tryb parowania elementów (domyślnie id_and_geometry).",
    )
    diff_parser.add_argument(
        "--view",
        choices=("demolition", "new_elements", "combined"),
        default="combined",
        help="Widok pojedynczego rzutu SVG/DXF/PDF (domyślnie combined).",
    )
    diff_parser.add_argument(
        "--format",
        choices=("all", "json", "svg", "dxf", "pdf", "report_pdf", "xlsx", "docx", "zip"),
        default="all",
        help="Format eksportu (domyślnie all).",
    )
    diff_parser.add_argument("--scale", default=None, help="Opcjonalna skala PDF: 1:20, 1:50 lub 1:100.")
    diff_parser.add_argument("--paper", choices=("A4", "A3"), default="A4", help="Format arkusza PDF.")
    diff_parser.add_argument("--tolerance", type=float, default=0.01, help="Tolerancja geometryczna [m] (domyślnie 0.01).")
    diff_parser.add_argument(
        "--no-docs",
        action="store_true",
        help="Pomiń opcjonalne raporty XLSX/DOCX ([docs]) w trybach all i zip.",
    )
    diff_parser.set_defaults(func=_cmd_diff)

    # ---- v0.8 Property catalog CLI (`catalog`, `building`, `unit`, `context`) ----
    cat_parser = subparsers.add_parser("catalog", help="Lokalny katalog SQLite nieruchomości (v0.8).")
    cat_sub = cat_parser.add_subparsers(dest="catalog_action", required=True)
    for name, help_txt in (
        ("stats", "Pokaż statystyki katalogu."),
        ("reindex", "Odbuduj indeksy z plików JSON/dossiers/history."),
    ):
        sp = cat_sub.add_parser(name, help=help_txt)
        sp.add_argument("--workspace", required=True, help="Katalog przestrzeni roboczej.")
        sp.set_defaults(func=_cmd_catalog)
    cs = cat_sub.add_parser("search", help="Przeszukaj katalog (FTS5 / fallback LIKE).")
    cs.add_argument("query", help="Fraza wyszukiwania (polskie znaki składane).")
    cs.add_argument("--workspace", required=True)
    cs.add_argument(
        "--kind",
        choices=("building", "unit", "inventory_file", "photo", "document", "history", "site_context"),
        default=None,
    )
    cs.add_argument("--limit", type=int, default=20)
    cs.set_defaults(func=_cmd_catalog)
    ce = cat_sub.add_parser("export-backup", help="Wyeksportuj kopię JSON katalogu.")
    ce.add_argument("--workspace", required=True)
    ce.add_argument("--output", "-o", required=True)
    ce.set_defaults(func=_cmd_catalog)
    ci = cat_sub.add_parser("import-backup", help="Zaimportuj kopię JSON katalogu.")
    ci.add_argument("input_file")
    ci.add_argument("--workspace", required=True)
    ci.add_argument("--overwrite", action="store_true")
    ci.set_defaults(func=_cmd_catalog)

    bld_parser = subparsers.add_parser("building", help="Zarządzanie budynkami w katalogu.")
    bld_sub = bld_parser.add_subparsers(dest="building_action", required=True)
    bl = bld_sub.add_parser("list", help="Lista budynków.")
    bl.add_argument("--workspace", required=True)
    bl.set_defaults(func=_cmd_building)
    ba = bld_sub.add_parser("add", help="Dodaj budynek.")
    ba.add_argument("--workspace", required=True)
    ba.add_argument("--id", default=None)
    ba.add_argument("--name", required=True)
    ba.add_argument("--address", default=None)
    ba.add_argument("--city", default=None)
    ba.add_argument("--postal-code", default=None)
    ba.add_argument("--year-built", type=int, default=None)
    ba.add_argument("--floors", type=int, default=None)
    ba.add_argument("--teryt", default=None)
    ba.add_argument("--north-angle", type=float, default=None)
    ba.add_argument("--notes", default=None)
    ba.set_defaults(func=_cmd_building)
    bd = bld_sub.add_parser("delete", help="Usuń budynek.")
    bd.add_argument("building_id")
    bd.add_argument("--workspace", required=True)
    bd.add_argument("--force", action="store_true")
    bd.set_defaults(func=_cmd_building)

    unit_parser = subparsers.add_parser("unit", help="Zarządzanie lokalami w katalogu.")
    unit_sub = unit_parser.add_subparsers(dest="unit_action", required=True)
    ul = unit_sub.add_parser("list", help="Lista lokali.")
    ul.add_argument("--workspace", required=True)
    ul.add_argument("--building", default=None)
    ul.set_defaults(func=_cmd_unit)
    ua = unit_sub.add_parser("add", help="Dodaj lokal.")
    ua.add_argument("--workspace", required=True)
    ua.add_argument("--building", required=True)
    ua.add_argument("--id", default=None)
    ua.add_argument("--label", required=True)
    ua.add_argument("--number", default=None)
    ua.add_argument("--floor", default=None)
    ua.add_argument("--project-id", default=None)
    ua.add_argument("--tags", default=None, help="Tagi rozdzielone przecinkiem.")
    ua.add_argument("--notes", default=None)
    ua.set_defaults(func=_cmd_unit)
    ulk = unit_sub.add_parser("link", help="Powiąż plik inwentaryzacji JSON z lokalem.")
    ulk.add_argument("relative_path")
    ulk.add_argument("unit_id")
    ulk.add_argument("--workspace", required=True)
    ulk.set_defaults(func=_cmd_unit)
    uul = unit_sub.add_parser("unlink", help="Odepnij plik inwentaryzacji od lokalu.")
    uul.add_argument("relative_path")
    uul.add_argument("--workspace", required=True)
    uul.set_defaults(func=_cmd_unit)
    ud = unit_sub.add_parser("delete", help="Usuń lokal.")
    ud.add_argument("unit_id")
    ud.add_argument("--workspace", required=True)
    ud.add_argument("--force", action="store_true")
    ud.set_defaults(func=_cmd_unit)

    ctx_parser = subparsers.add_parser("context", help="Kontekst działki i opt-in GUGiK/Geoportal.")
    ctx_sub = ctx_parser.add_subparsers(dest="context_action", required=True)
    xl = ctx_sub.add_parser("list", help="Lista kontekstów działki.")
    xl.add_argument("--workspace", required=True)
    xl.add_argument("--owner-kind", choices=("building", "unit"), default=None)
    xl.add_argument("--owner-id", default=None)
    xl.set_defaults(func=_cmd_context)
    xi = ctx_sub.add_parser("import", help="Zaimportuj lokalny plik kontekstu (offline).")
    xi.add_argument("input_file")
    xi.add_argument("--workspace", required=True)
    xi.add_argument("--owner-kind", choices=("building", "unit"), required=True)
    xi.add_argument("--owner-id", required=True)
    xi.add_argument("--crs", default=None)
    xi.add_argument("--teryt", default=None)
    xi.add_argument("--notes", default=None)
    xi.set_defaults(func=_cmd_context)
    xu = ctx_sub.add_parser("fetch-uldk", help="Pobierz działkę z GUGiK ULDK (wymaga --allow-network).")
    xu.add_argument("--workspace", required=True)
    xu.add_argument("--owner-kind", choices=("building", "unit"), required=True)
    xu.add_argument("--owner-id", required=True)
    xu.add_argument("--teryt", default=None)
    xu.add_argument("--xy", type=float, nargs=2, default=None, metavar=("X", "Y"))
    xu.add_argument("--srid", type=int, choices=(2180, 4326), default=2180)
    xu.add_argument("--allow-network", action="store_true", help="Jawnie włącz połączenie HTTPS do GUGiK.")
    xu.add_argument("--notes", default=None)
    xu.set_defaults(func=_cmd_context)
    xo = ctx_sub.add_parser("fetch-ortho", help="Pobierz ortofotomapę ORTO WMS 1.1.1 (wymaga --allow-network).")
    xo.add_argument("--workspace", required=True)
    xo.add_argument("--owner-kind", choices=("building", "unit"), required=True)
    xo.add_argument("--owner-id", required=True)
    xo.add_argument("--bbox", type=float, nargs=4, required=True, metavar=("MINX", "MINY", "MAXX", "MAXY"))
    xo.add_argument("--width", type=int, default=1024)
    xo.add_argument("--height", type=int, default=1024)
    xo.add_argument("--teryt", default=None)
    xo.add_argument("--allow-network", action="store_true", help="Jawnie włącz połączenie HTTPS do Geoportal.")
    xo.add_argument("--notes", default=None)
    xo.set_defaults(func=_cmd_context)
    xd = ctx_sub.add_parser("delete", help="Usuń kontekst działki.")
    xd.add_argument("context_id")
    xd.add_argument("--workspace", required=True)
    xd.set_defaults(func=_cmd_context)

    # ---- v0.9 Quantity Takeoff CLI (`takeoff`) ----
    to_parser = subparsers.add_parser(
        "takeoff",
        help="Wylicz deterministyczny przedmiar ilościowy i wyeksportuj JSON, CSV (UTF-8 BOM) lub XLSX (v0.9).",
    )
    to_parser.add_argument("input_file", help="Ścieżka do pliku JSON modelu mieszkania.")
    to_parser.add_argument("--baseline", default=None, help="Opcjonalny plik JSON stanu bazowego do rozbiórek.")
    to_parser.add_argument("--profile", default=None, help="Opcjonalny plik JSON profilu TakeoffProfile.")
    to_parser.add_argument(
        "--preset-waste",
        action="store_true",
        help="Użyj typowego zapasu materiałowego (+10% płytki/listwy, +7% okładziny, +5% farby/tynki).",
    )
    to_parser.add_argument(
        "--deduction-mode",
        choices=("exact_net", "knr_threshold"),
        default=None,
        help="Tryb odliczania otworów (domyślnie exact_net).",
    )
    to_parser.add_argument(
        "--deduction-threshold",
        type=float,
        default=None,
        help="Próg KNR [m²] dla otworów nieodliczanych (domyślnie 1.0).",
    )
    to_parser.add_argument(
        "--mode",
        choices=("id_and_geometry", "id_only"),
        default="id_and_geometry",
        help="Tryb parowania elementów przy --baseline.",
    )
    to_parser.add_argument(
        "--tolerance",
        type=float,
        default=0.01,
        help="Tolerancja geometryczna [m] przy --baseline (domyślnie 0.01).",
    )
    to_parser.add_argument(
        "--format",
        choices=("json", "csv", "xlsx"),
        default="json",
        help="Format wyjściowy (domyślnie json).",
    )
    to_parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Plik docelowy (wymagany dla csv/xlsx; dla json bez -o wypisuje na stdout).",
    )
    to_parser.set_defaults(func=_cmd_takeoff)

    # ---- v1.0 Business Pilot CLI (`pilot`) ----
    pilot_parser = subparsers.add_parser(
        "pilot",
        help="Rejestr pilotażu mieszkań, pomiar dokładności/czasu i raporty PDF/CSV/JSON/XLSX (v1.0).",
    )
    pilot_sub = pilot_parser.add_subparsers(dest="pilot_action", required=True)

    p_init = pilot_sub.add_parser("init", help="Utwórz nowy przypadek pilotażowy.")
    p_init.add_argument("--workspace", required=True)
    p_init.add_argument("--case-id", required=True)
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--project", default=None)
    p_init.add_argument("--reference", default=None)
    p_init.add_argument("--object-profile", default=None)
    p_init.add_argument(
        "--method",
        choices=("triangulation", "underlay_vectorization", "editor_manual", "imported_scan", "mixed"),
        default="triangulation",
    )
    p_init.set_defaults(func=_cmd_pilot)

    p_list = pilot_sub.add_parser("list", help="Lista przypadków pilotażowych i podsumowanie.")
    p_list.add_argument("--workspace", required=True)
    p_list.set_defaults(func=_cmd_pilot)

    p_time = pilot_sub.add_parser("log-time", help="Dodaj wpis czasu pracy dla fazy pilotażu.")
    p_time.add_argument("--workspace", required=True)
    p_time.add_argument("--case-id", required=True)
    p_time.add_argument("--entry-id", required=True)
    p_time.add_argument(
        "--phase",
        choices=(
            "field_measurement",
            "underlay_calibration",
            "vectorization_editing",
            "documentation_photos",
            "takeoff_export",
            "review_qa",
            "other",
        ),
        required=True,
    )
    p_time.add_argument(
        "--role",
        choices=("operator", "architect", "inspector", "owner", "other"),
        default="operator",
    )
    p_time.add_argument("--minutes", type=float, required=True)
    p_time.add_argument("--baseline-minutes", type=float, default=None)
    p_time.add_argument("--baseline-source", default=None)
    p_time.add_argument("--note", default=None)
    p_time.set_defaults(func=_cmd_pilot)

    p_sample = pilot_sub.add_parser("add-sample", help="Dodaj próbkę kontrolną z dalmierza/taśmy.")
    p_sample.add_argument("--workspace", required=True)
    p_sample.add_argument("--case-id", required=True)
    p_sample.add_argument("--sample-id", required=True)
    p_sample.add_argument("--label", required=True)
    p_sample.add_argument("--reference-m", type=float, required=True)
    p_sample.add_argument("--measured-m", type=float, required=True)
    p_sample.add_argument("--element-id", default=None)
    p_sample.set_defaults(func=_cmd_pilot)

    p_chk = pilot_sub.add_parser("check", help="Ustaw status punktu checklisty pilotażowej.")
    p_chk.add_argument("--workspace", required=True)
    p_chk.add_argument("--case-id", required=True)
    p_chk.add_argument("--item-id", required=True)
    p_chk.add_argument("--status", choices=("pending", "passed", "failed", "not_applicable"), required=True)
    p_chk.add_argument("--note", default=None)
    p_chk.set_defaults(func=_cmd_pilot)

    p_fb = pilot_sub.add_parser("feedback", help="Dodaj uwagę architekta/inspektora/operatora.")
    p_fb.add_argument("--workspace", required=True)
    p_fb.add_argument("--case-id", required=True)
    p_fb.add_argument("--feedback-id", required=True)
    p_fb.add_argument("--role", choices=("operator", "architect", "inspector", "owner", "other"), required=True)
    p_fb.add_argument("--severity", choices=("BLOCKER", "HIGH", "MEDIUM", "LOW", "PRAISE"), required=True)
    p_fb.add_argument("--area", required=True)
    p_fb.add_argument("--message", required=True)
    p_fb.set_defaults(func=_cmd_pilot)

    p_eval = pilot_sub.add_parser("evaluate", help="Wylicz deterministyczną ocenę przypadku lub kohorty.")
    p_eval.add_argument("--workspace", required=True)
    p_eval.add_argument("--case-id", default=None)
    p_eval.set_defaults(func=_cmd_pilot)

    p_rep = pilot_sub.add_parser("report", help="Wyeksportuj zweryfikowany raport pilotażowy.")
    p_rep.add_argument("--workspace", required=True)
    p_rep.add_argument("--case-id", default=None)
    p_rep.add_argument("--format", choices=("json", "csv", "pdf", "xlsx"), default="pdf")
    p_rep.add_argument("--output", "-o", required=True)
    p_rep.set_defaults(func=_cmd_pilot)

    # ---- v1.2 Android / non-LiDAR Capture CLI (`capture`) ----
    cap_parser = subparsers.add_parser(
        "capture",
        help="Łączenie wielu pokoi SE(2), walidacja/import paczek .s2p-capture.zip i dekodery BLE (v1.2).",
    )
    cap_sub = cap_parser.add_subparsers(dest="capture_action", required=True)

    c_stitch = cap_sub.add_parser("stitch", help="Złóż wiele pokoi z pliku MobileCaptureBundle JSON.")
    c_stitch.add_argument("input_file")
    c_stitch.add_argument("--output", "-o", default=None)
    c_stitch.set_defaults(func=_cmd_capture)

    c_val = cap_sub.add_parser("validate-bundle", help="Zweryfikuj paczkę .s2p-capture.zip (SHA-256, Zip Slip/Bomb, EXIF).")
    c_val.add_argument("bundle_zip")
    c_val.set_defaults(func=_cmd_capture)

    c_imp = cap_sub.add_parser("import", help="Zaimportuj paczkę .s2p-capture.zip lub JSON do katalogu roboczego.")
    c_imp.add_argument("input_file")
    c_imp.add_argument("--workspace", required=True)
    c_imp.add_argument("--target", required=True, help="Docelowa ścieżka JSON w workspace.")
    c_imp.add_argument("--overwrite", action="store_true")
    c_imp.set_defaults(func=_cmd_capture)

    c_ble = cap_sub.add_parser("parse-ble", help="Zdekoduj pojedynczą ramkę BLE (hex lub ASCII).")
    c_ble.add_argument("--profile", choices=("generic_ascii", "leica_disto_float32_le", "bosch_mt_float32_le"), default="generic_ascii")
    c_ble.add_argument("--hex", dest="frame_hex", default=None)
    c_ble.add_argument("--text", dest="text_ascii", default=None)
    c_ble.set_defaults(func=_cmd_capture)

    return parser


def _cmd_catalog(args: argparse.Namespace) -> int:
    import errno
    import sqlite3
    import stat

    from scan2plan.property_db import PropertyCatalogDB
    from scan2plan.property_models import CatalogBackupPayload, PropertyCatalogError
    from scan2plan.workspace import MAX_PROJECT_JSON_BYTES

    try:
        store = WorkspaceStore(Path(args.workspace))
        store.catalog_db_path()
        db = PropertyCatalogDB(store.root)
        action = args.catalog_action
        if action == "stats":
            print(db.stats().model_dump_json(indent=2))
            return 0
        if action == "reindex":
            print(db.reindex_workspace(store).model_dump_json(indent=2))
            return 0
        if action == "search":
            if not (1 <= args.limit <= 200):
                print("BŁĄD: Parametr --limit musi mieścić się w zakresie 1–200.", file=sys.stderr)
                return 1
            kinds = (args.kind,) if args.kind else None
            print(db.search(args.query, kinds=kinds, limit=args.limit).model_dump_json(indent=2))
            return 0
        if action == "export-backup":
            out = Path(args.output)
            if out.exists() and out.is_dir():
                print(f"BŁĄD: Ścieżka wyjściowa '{out}' jest katalogiem.", file=sys.stderr)
                return 1
            out.parent.mkdir(parents=True, exist_ok=True)
            data = (db.export_backup().model_dump_json(indent=2) + "\n").encode("utf-8")
            fd, tmp_name = tempfile.mkstemp(prefix=".s2p_cat_", suffix=".json", dir=str(out.parent))
            tmp_p = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_p, out)
            except BaseException:
                tmp_p.unlink(missing_ok=True)
                raise
            print(f"OK: Zapisano kopię katalogu: {out}")
            return 0
        if action == "import-backup":
            in_path = Path(args.input_file)
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                fd = os.open(in_path, flags)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    print("BŁĄD: Odczyt pliku kopii katalogu przez link symboliczny jest zabroniony.", file=sys.stderr)
                    return 1
                raise
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    print("BŁĄD: Ścieżka pliku kopii katalogu nie jest zwykłym plikiem.", file=sys.stderr)
                    return 1
                if st.st_size > MAX_PROJECT_JSON_BYTES:
                    print(
                        f"BŁĄD: Plik kopii katalogu przekracza limit {MAX_PROJECT_JSON_BYTES} B.",
                        file=sys.stderr,
                    )
                    return 1
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_PROJECT_JSON_BYTES:
                        print(
                            f"BŁĄD: Plik kopii katalogu przekracza limit {MAX_PROJECT_JSON_BYTES} B.",
                            file=sys.stderr,
                        )
                        return 1
                    chunks.append(chunk)
                raw_text = b"".join(chunks).decode("utf-8")
            finally:
                os.close(fd)
            payload = CatalogBackupPayload.model_validate_json(raw_text)
            stats = db.import_backup(payload, overwrite_existing=bool(args.overwrite))
            print(stats.model_dump_json(indent=2))
            return 0
        print(f"BŁĄD: Nieznana akcja katalogu '{action}'.", file=sys.stderr)
        return 1
    except (OSError, ValidationError, ValueError, WorkspaceError, PropertyCatalogError, sqlite3.Error) as exc:
        print(f"BŁĄD katalogu: {exc}", file=sys.stderr)
        return 1


def _cmd_building(args: argparse.Namespace) -> int:
    import sqlite3

    from scan2plan.property_api import cleanup_deleted_catalog_files
    from scan2plan.property_db import PropertyCatalogDB
    from scan2plan.property_models import BuildingCreate, PropertyCatalogError

    try:
        store = WorkspaceStore(Path(args.workspace))
        store.catalog_db_path()
        db = PropertyCatalogDB(store.root)
        action = args.building_action
        if action == "list":
            items = [b.model_dump(mode="json") for b in db.list_buildings()]
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        if action == "add":
            rec = db.create_building(
                BuildingCreate(
                    building_id=args.id,
                    name=args.name,
                    address=args.address,
                    city=args.city,
                    postal_code=args.postal_code,
                    year_built=args.year_built,
                    floors_count=args.floors,
                    parcel_teryt_id=args.teryt,
                    north_angle_deg=args.north_angle,
                    notes=args.notes,
                )
            )
            print(rec.model_dump_json(indent=2))
            return 0
        if action == "delete":
            docs, ctxs = db.delete_building_with_dependents(args.building_id, force=bool(args.force))
            warnings = cleanup_deleted_catalog_files(store, docs, ctxs)
            for w in warnings:
                print(f"OSTRZEŻENIE: {w}", file=sys.stderr)
            print(f"OK: Usunięto budynek '{args.building_id}'.")
            return 0
        print(f"BŁĄD: Nieznana akcja budynku '{action}'.", file=sys.stderr)
        return 1
    except (OSError, ValidationError, ValueError, WorkspaceError, PropertyCatalogError, sqlite3.Error) as exc:
        print(f"BŁĄD budynku: {exc}", file=sys.stderr)
        return 1


def _cmd_unit(args: argparse.Namespace) -> int:
    import sqlite3

    from scan2plan.property_api import cleanup_deleted_catalog_files
    from scan2plan.property_db import PropertyCatalogDB
    from scan2plan.property_models import PropertyCatalogError, UnitCreate
    from scan2plan.workspace import _PROJECT_LIST_EXCLUDED_DIRS

    try:
        store = WorkspaceStore(Path(args.workspace))
        store.catalog_db_path()
        db = PropertyCatalogDB(store.root)
        action = args.unit_action
        if action == "list":
            items = [u.model_dump(mode="json") for u in db.list_units(building_id=args.building)]
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        if action == "add":
            tags = tuple(t.strip() for t in args.tags.split(",") if t.strip()) if args.tags else ()
            rec = db.create_unit(
                UnitCreate(
                    unit_id=args.id,
                    building_id=args.building,
                    label=args.label,
                    unit_number=args.number,
                    floor_label=args.floor,
                    project_id=args.project_id,
                    tags=tags,
                    notes=args.notes,
                )
            )
            print(rec.model_dump_json(indent=2))
            return 0
        if action == "link":
            resolved = store.resolve_workspace_path(args.relative_path, require_json=True, must_exist=True)
            rel = store.to_relative_posix(resolved)
            top_dir = rel.split("/", 1)[0].lower()
            if top_dir in _PROJECT_LIST_EXCLUDED_DIRS:
                print(
                    f"BŁĄD lokalu: Nie można powiązać pliku z katalogu pomocniczego '{top_dir}'.",
                    file=sys.stderr,
                )
                return 1
            db.link_inventory_file(rel, args.unit_id)
            print(f"OK: Powiązano '{rel}' z lokalem '{args.unit_id}'.")
            return 0
        if action == "unlink":
            resolved = store.resolve_workspace_path(args.relative_path, require_json=True, must_exist=False)
            rel = store.to_relative_posix(resolved)
            db.unlink_inventory_file(rel)
            print(f"OK: Odpięto '{rel}' od lokalu.")
            return 0
        if action == "delete":
            docs, ctxs = db.delete_unit_with_dependents(args.unit_id, force=bool(args.force))
            warnings = cleanup_deleted_catalog_files(store, docs, ctxs)
            for w in warnings:
                print(f"OSTRZEŻENIE: {w}", file=sys.stderr)
            print(f"OK: Usunięto lokal '{args.unit_id}'.")
            return 0
        print(f"BŁĄD: Nieznana akcja lokalu '{action}'.", file=sys.stderr)
        return 1
    except (OSError, ValidationError, ValueError, WorkspaceError, PropertyCatalogError, sqlite3.Error) as exc:
        print(f"BŁĄD lokalu: {exc}", file=sys.stderr)
        return 1


def _cmd_context(args: argparse.Namespace) -> int:
    import sqlite3

    from scan2plan.geoportal import (
        GeoportalError,
        GeoportalNetworkDisabledError,
        fetch_orthophoto_wms,
        fetch_uldk_parcel_by_id,
        fetch_uldk_parcel_by_xy,
        import_site_context_file,
    )
    from scan2plan.property_db import PropertyCatalogDB
    from scan2plan.property_models import PropertyCatalogError

    try:
        store = WorkspaceStore(Path(args.workspace))
        store.catalog_db_path()
        db = PropertyCatalogDB(store.root)
        action = args.context_action
        if action == "list":
            items = [
                c.model_dump(mode="json")
                for c in db.list_site_contexts(owner_kind=args.owner_kind, owner_id=args.owner_id)
            ]
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        if action == "import":
            if args.owner_kind == "building":
                db.get_building(args.owner_id)
            else:
                db.get_unit(args.owner_id)
            result = import_site_context_file(
                Path(args.input_file),
                owner_kind=args.owner_kind,
                owner_id=args.owner_id,
                crs=args.crs,
                parcel_teryt_id=args.teryt,
                notes=args.notes,
            )
            record = result.record
            saved_abs: Path | None = None
            created = False
            if result.asset_bytes is not None and result.asset_filename is not None:
                rel, saved_abs, sha, created = store.save_context_asset_bytes_tracked(
                    record.context_id, result.asset_filename, result.asset_bytes
                )
                record = record.model_copy(update={"local_asset_path": rel, "sha256": sha})
            try:
                saved = db.save_site_context(record)
            except BaseException:
                if created and saved_abs is not None:
                    saved_abs.unlink(missing_ok=True)
                raise
            print(saved.model_dump_json(indent=2))
            return 0
        if action == "fetch-uldk":
            if not args.allow_network:
                raise GeoportalNetworkDisabledError(
                    "NETWORK_DISABLED",
                    "Dostęp sieciowy do GUGiK/Geoportal jest domyślnie wyłączony (allow_network=False). "
                    "Użyj --allow-network lub importu offline.",
                )
            if args.teryt and args.xy is not None:
                print("BŁĄD: Podaj wyłącznie jedno z: --teryt albo --xy X Y.", file=sys.stderr)
                return 1
            if args.owner_kind == "building":
                db.get_building(args.owner_id)
            else:
                db.get_unit(args.owner_id)
            if args.teryt:
                result = fetch_uldk_parcel_by_id(
                    args.teryt,
                    owner_kind=args.owner_kind,
                    owner_id=args.owner_id,
                    allow_network=True,
                    notes=args.notes,
                )
            elif args.xy is not None:
                result = fetch_uldk_parcel_by_xy(
                    args.xy[0],
                    args.xy[1],
                    srid=args.srid,
                    owner_kind=args.owner_kind,
                    owner_id=args.owner_id,
                    allow_network=True,
                    notes=args.notes,
                )
            else:
                print("BŁĄD: Podaj --teryt albo --xy X Y.", file=sys.stderr)
                return 1
            print(db.save_site_context(result.record).model_dump_json(indent=2))
            return 0
        if action == "fetch-ortho":
            if not args.allow_network:
                raise GeoportalNetworkDisabledError(
                    "NETWORK_DISABLED",
                    "Dostęp sieciowy do GUGiK/Geoportal jest domyślnie wyłączony (allow_network=False). "
                    "Użyj --allow-network lub importu offline.",
                )
            if args.owner_kind == "building":
                db.get_building(args.owner_id)
            else:
                db.get_unit(args.owner_id)
            result = fetch_orthophoto_wms(
                tuple(args.bbox),  # type: ignore[arg-type]
                owner_kind=args.owner_kind,
                owner_id=args.owner_id,
                width_px=args.width,
                height_px=args.height,
                parcel_teryt_id=args.teryt,
                allow_network=True,
                notes=args.notes,
            )
            record = result.record
            saved_abs = None
            created = False
            if result.asset_bytes is not None and result.asset_filename is not None:
                rel, saved_abs, sha, created = store.save_context_asset_bytes_tracked(
                    record.context_id, result.asset_filename, result.asset_bytes
                )
                record = record.model_copy(update={"local_asset_path": rel, "sha256": sha})
            try:
                saved = db.save_site_context(record)
            except BaseException:
                if created and saved_abs is not None:
                    saved_abs.unlink(missing_ok=True)
                raise
            print(saved.model_dump_json(indent=2))
            return 0
        if action == "delete":
            from scan2plan.property_api import cleanup_deleted_catalog_files

            deleted = db.delete_site_context(args.context_id)
            warnings = cleanup_deleted_catalog_files(store, [], [deleted])
            for w in warnings:
                print(f"OSTRZEŻENIE: {w}", file=sys.stderr)
            print(f"OK: Usunięto kontekst działki '{args.context_id}'.")
            return 0
        print(f"BŁĄD: Nieznana akcja kontekstu '{action}'.", file=sys.stderr)
        return 1
    except (OSError, ValidationError, ValueError, WorkspaceError, PropertyCatalogError, GeoportalError, sqlite3.Error) as exc:
        print(f"BŁĄD kontekstu działki: {exc}", file=sys.stderr)
        return 1


def _cmd_takeoff(args: argparse.Namespace) -> int:
    import errno
    import stat

    from scan2plan.diff_engine import DiffBlockedError, DiffMode, DiffOptions, compare_apartments
    from scan2plan.documentation import DocsDependencyError
    from scan2plan.dxf_export import ExportBlockedError
    from scan2plan.takeoff_engine import calculate_takeoff
    from scan2plan.takeoff_models import (
        DEFAULT_KNR_THRESHOLD_M2,
        PRESET_TYPICAL_WASTE,
        TakeoffError,
        TakeoffProfile,
        WasteRates,
    )
    from scan2plan.takeoff_xlsx_export import (
        TakeoffExportVerificationError,
        export_takeoff_csv,
        export_takeoff_json,
        export_takeoff_xlsx,
    )
    from scan2plan.workspace import MAX_TAKEOFF_PROFILE_JSON_BYTES

    try:
        fmt: str = args.format
        if args.output is not None and not args.output.strip():
            print("BŁĄD przedmiaru: Ścieżka wyjściowa --output / -o nie może być pusta.", file=sys.stderr)
            return 1
        if args.profile is not None and not args.profile.strip():
            print("BŁĄD przedmiaru: Ścieżka pliku --profile nie może być pusta.", file=sys.stderr)
            return 1
        if args.baseline is not None and not args.baseline.strip():
            print("BŁĄD przedmiaru: Ścieżka pliku --baseline nie może być pusta.", file=sys.stderr)
            return 1
        if fmt in ("csv", "xlsx") and args.output is None:
            print(f"BŁĄD przedmiaru: Format '{fmt}' wymaga podania ścieżki wyjściowej --output / -o.", file=sys.stderr)
            return 1
        out_path = Path(args.output) if args.output is not None else None
        if out_path is not None and out_path.exists() and out_path.is_dir():
            print(f"BŁĄD przedmiaru: Ścieżka wyjściowa '{out_path}' jest katalogiem.", file=sys.stderr)
            return 1

        # Always validate diff options even without --baseline so invalid flags fail fast.
        diff_opts = DiffOptions(
            mode=DiffMode(args.mode),
            tolerance_m=args.tolerance,
        )

        if args.profile is not None and (
            args.preset_waste or args.deduction_mode is not None or args.deduction_threshold is not None
        ):
            print(
                "BŁĄD przedmiaru: Nie można łączyć --profile z flagami --preset-waste / --deduction-mode / --deduction-threshold.",
                file=sys.stderr,
            )
            return 1

        if args.profile is not None:
            prof_path = Path(args.profile)
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                fd = os.open(prof_path, flags)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    print(
                        "BŁĄD przedmiaru: Odczyt pliku profilu przez link symboliczny jest zabroniony.",
                        file=sys.stderr,
                    )
                    return 1
                raise
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    print("BŁĄD przedmiaru: Ścieżka pliku profilu nie jest zwykłym plikiem.", file=sys.stderr)
                    return 1
                if st.st_size > MAX_TAKEOFF_PROFILE_JSON_BYTES:
                    print(
                        f"BŁĄD przedmiaru: Plik profilu przekracza limit {MAX_TAKEOFF_PROFILE_JSON_BYTES} B.",
                        file=sys.stderr,
                    )
                    return 1
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_TAKEOFF_PROFILE_JSON_BYTES:
                        print(
                            f"BŁĄD przedmiaru: Plik profilu przekracza limit {MAX_TAKEOFF_PROFILE_JSON_BYTES} B.",
                            file=sys.stderr,
                        )
                        return 1
                    chunks.append(chunk)
                profile_text = b"".join(chunks).decode("utf-8")
            finally:
                os.close(fd)
            profile = TakeoffProfile.model_validate_json(profile_text)
        else:
            if args.deduction_threshold is not None and args.deduction_mode != "knr_threshold":
                print(
                    "BŁĄD przedmiaru: Parametr --deduction-threshold wymaga --deduction-mode knr_threshold.",
                    file=sys.stderr,
                )
                return 1
            profile = TakeoffProfile(
                profile_name=(
                    "Typowe zapasy (+10%/+7%/+5%)"
                    if args.preset_waste
                    else "Domyślny (geometria netto, zapas 0%)"
                ),
                waste_rates=PRESET_TYPICAL_WASTE if args.preset_waste else WasteRates(),
                opening_deduction_mode=args.deduction_mode or "exact_net",
                deduction_threshold_m2=(
                    args.deduction_threshold
                    if args.deduction_threshold is not None
                    else DEFAULT_KNR_THRESHOLD_M2
                ),
            )

        apt, raw_t_report = load_and_validate_json(Path(args.input_file))
        t_report = report_with_rejected_errors(raw_t_report)
        if not t_report.is_valid:
            raise ExportBlockedError(
                t_report,
                "Nie można wyliczyć przedmiaru – model mieszkania zawiera błędy blokujące lub elementy odrzucone.",
            )

        baseline = None
        diff = None
        if args.baseline is not None:
            baseline, raw_b_report = load_and_validate_json(Path(args.baseline))
            b_report = report_with_rejected_errors(raw_b_report)
            if not b_report.is_valid:
                raise ExportBlockedError(
                    b_report,
                    "Nie można wyliczyć przedmiaru rozbiórek – stan bazowy zawiera błędy blokujące lub elementy odrzucone.",
                )
            diff = compare_apartments(
                baseline,
                apt,
                options=diff_opts,
                baseline_label=Path(args.baseline).name,
                target_label=Path(args.input_file).name,
            )

        report = calculate_takeoff(apt, profile=profile, baseline=baseline, diff=diff)

        if fmt == "json":
            if out_path is None:
                print(report.model_dump_json(indent=2))
            else:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                res_j = export_takeoff_json(report, out_path)
                print(f"OK: {res_j.path} (pokoi: {res_j.room_count}, pozycji: {res_j.material_count})")
        elif fmt == "csv":
            assert out_path is not None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            res_c = export_takeoff_csv(report, out_path)
            print(f"OK: {res_c.path} (pozycji: {res_c.material_row_count}, UTF-8 BOM: {res_c.has_utf8_bom})")
        else:
            assert out_path is not None
            from scan2plan.xlsx_export import _require_openpyxl

            _require_openpyxl()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            res_x = export_takeoff_xlsx(report, out_path)
            print(
                f"OK: {res_x.path} (arkuszy: {len(res_x.sheet_names)}, formuł: {res_x.formula_count})"
            )

        if report.warnings or report.structural_warnings:
            print(
                f"UWAGA: Ostrzeżenia przedmiarowe: {len(report.warnings)}, "
                f"ostrzeżenia konstrukcyjne: {len(report.structural_warnings)}.",
                file=sys.stderr,
            )
        return 0
    except (
        DocsDependencyError,
        ExportBlockedError,
        DiffBlockedError,
        TakeoffError,
        TakeoffExportVerificationError,
        GeometryError,
        OSError,
        ValidationError,
        ValueError,
        WorkspaceError,
    ) as exc:
        print(f"BŁĄD przedmiaru: {exc}", file=sys.stderr)
        return 1


def _cmd_pilot(args: argparse.Namespace) -> int:
    from scan2plan.documentation import DocsDependencyError
    from scan2plan.pilot_engine import evaluate_pilot_case, summarize_pilot_cohort
    from scan2plan.pilot_export import (
        export_pilot_csv,
        export_pilot_json,
        export_pilot_pdf,
        export_pilot_xlsx,
    )
    from scan2plan.pilot_models import (
        ControlCheckSample,
        PilotCase,
        PilotError,
        PilotFeedbackItem,
        TimeEntry,
        utc_now_iso,
    )

    try:
        store = WorkspaceStore(Path(args.workspace))
        action = args.pilot_action

        if action == "init":
            case = PilotCase(
                case_id=args.case_id,
                title=args.title,
                project_relative_path=args.project,
                reference_relative_path=args.reference,
                object_profile=args.object_profile,
                capture_method=args.method,
            )
            _p, saved = store.save_pilot_case(case, overwrite=False)
            print(saved.model_dump_json(indent=2))
            return 0

        if action == "list":
            cases = store.list_pilot_cases()
            evals = [evaluate_pilot_case(c) for c in cases]
            print(summarize_pilot_cohort(evals).model_dump_json(indent=2))
            return 0

        if action == "log-time":
            case = store.read_pilot_case(args.case_id)
            entry = TimeEntry(
                entry_id=args.entry_id,
                phase=args.phase,
                actor_role=args.role,
                actual_minutes=args.minutes,
                baseline_minutes=args.baseline_minutes,
                baseline_source=args.baseline_source,
                note=args.note,
            )
            updated = case.model_copy(update={"time_entries": (*case.time_entries, entry)})
            _p, saved = store.save_pilot_case(updated, overwrite=True)
            print(saved.model_dump_json(indent=2))
            return 0

        if action == "add-sample":
            case = store.read_pilot_case(args.case_id)
            sample = ControlCheckSample(
                sample_id=args.sample_id,
                label=args.label,
                reference_m=args.reference_m,
                measured_m=args.measured_m,
                element_id=args.element_id,
            )
            updated = case.model_copy(update={"control_samples": (*case.control_samples, sample)})
            _p, saved = store.save_pilot_case(updated, overwrite=True)
            print(saved.model_dump_json(indent=2))
            return 0

        if action == "check":
            case = store.read_pilot_case(args.case_id)
            found = False
            next_items = []
            for item in case.checklist:
                if item.item_id == args.item_id:
                    found = True
                    next_items.append(
                        item.model_copy(
                            update={
                                "status": args.status,
                                "note": args.note if args.note is not None else item.note,
                                "updated_at_utc": utc_now_iso(),
                            }
                        )
                    )
                else:
                    next_items.append(item)
            if not found:
                raise PilotError(f"Nie znaleziono punktu checklisty '{args.item_id}'.")
            updated = case.model_copy(update={"checklist": tuple(next_items)})
            _p, saved = store.save_pilot_case(updated, overwrite=True)
            print(saved.model_dump_json(indent=2))
            return 0

        if action == "feedback":
            case = store.read_pilot_case(args.case_id)
            fb = PilotFeedbackItem(
                feedback_id=args.feedback_id,
                actor_role=args.role,
                severity=args.severity,
                area=args.area,
                message_pl=args.message,
            )
            updated = case.model_copy(update={"feedback": (*case.feedback, fb)})
            _p, saved = store.save_pilot_case(updated, overwrite=True)
            print(saved.model_dump_json(indent=2))
            return 0

        def _eval_case(c: PilotCase):
            p_apt = store.read_apartment(c.project_relative_path)[1] if c.project_relative_path else None
            r_apt = store.read_apartment(c.reference_relative_path)[1] if c.reference_relative_path else None
            return evaluate_pilot_case(c, pilot_apt=p_apt, reference_apt=r_apt)

        if action == "evaluate":
            if args.case_id:
                ev = _eval_case(store.read_pilot_case(args.case_id))
                print(ev.model_dump_json(indent=2))
            else:
                evals = [_eval_case(c) for c in store.list_pilot_cases()]
                print(summarize_pilot_cohort(evals).model_dump_json(indent=2))
            return 0

        if action == "report":
            cases = [store.read_pilot_case(args.case_id)] if args.case_id else store.list_pilot_cases()
            evals = [_eval_case(c) for c in cases]
            out_path = Path(args.output)
            if args.format == "json":
                receipt = export_pilot_json(evals, out_path)
            elif args.format == "csv":
                receipt = export_pilot_csv(evals, out_path)
            elif args.format == "pdf":
                receipt = export_pilot_pdf(evals, out_path)
            else:
                receipt = export_pilot_xlsx(evals, out_path)
            print(f"OK: Zapisano i zweryfikowano raport pilotażowy ({receipt.format}): {receipt.path}")
            return 0

        print(f"BŁĄD pilotażu: nieznana akcja '{action}'.", file=sys.stderr)
        return 1
    except (DocsDependencyError, PilotError, OSError, ValidationError, ValueError, WorkspaceError) as exc:
        print(f"BŁĄD pilotażu: {exc}", file=sys.stderr)
        return 1


def _cmd_capture(args: argparse.Namespace) -> int:
    from scan2plan.ble_rangefinder import decode_ble_frame
    from scan2plan.capture_io import (
        MAX_CAPTURE_JSON_BYTES,
        MAX_CAPTURE_ZIP_COMPRESSED_BYTES,
        ParsedCaptureBundle,
        import_capture_into_workspace,
        read_and_verify_capture_zip,
    )
    from scan2plan.mobile_capture_models import MobileCaptureBundle, MobileCaptureError
    from scan2plan.room_stitching import stitch_capture_bundle
    from scan2plan.workspace import _write_atomic

    def _read_bounded_file(path: Path, max_bytes: int, label: str) -> bytes:
        size = path.stat().st_size
        if size > max_bytes:
            raise MobileCaptureError(
                f"Plik {label} przekracza limit rozmiaru ({size} B > {max_bytes} B)."
            )
        return path.read_bytes()

    try:
        action = args.capture_action
        if action == "stitch":
            raw_json = _read_bounded_file(Path(args.input_file), MAX_CAPTURE_JSON_BYTES, "capture JSON")
            bundle = MobileCaptureBundle.model_validate_json(raw_json)
            apt, diag, report = stitch_capture_bundle(bundle)
            out_obj = {
                "apartment": json.loads(apt.model_dump_json()),
                "diagnostics": json.loads(diag.model_dump_json()),
                "validation": json.loads(report.model_dump_json()),
            }
            payload = json.dumps(out_obj, indent=2, ensure_ascii=False) + "\n"
            if args.output:
                out_path = Path(args.output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                _write_atomic(out_path, payload.encode("utf-8"), "Nie udało się zapisać złożonego modelu.")
                print(f"OK: Zapisano złożony model: {args.output}")
            else:
                print(payload, end="")
            return 0 if report.is_valid else 1

        if action == "validate-bundle":
            raw_zip = _read_bounded_file(
                Path(args.bundle_zip), MAX_CAPTURE_ZIP_COMPRESSED_BYTES, "paczki ZIP"
            )
            parsed = read_and_verify_capture_zip(raw_zip)
            apt, diag, report = stitch_capture_bundle(parsed.bundle)
            print(
                json.dumps(
                    {
                        "valid": report.is_valid,
                        "project_id": apt.project_id,
                        "room_count": len(apt.rooms),
                        "photo_count": len(parsed.bundle.photos),
                        "recording_count": len(parsed.bundle.recordings),
                        "exif_stripped_count": len(parsed.exif_stripped_paths),
                        "warnings_pl": list(diag.warnings_pl),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0 if report.is_valid else 1

        if action == "import":
            in_path = Path(args.input_file)
            if in_path.suffix.lower() == ".zip":
                raw_zip = _read_bounded_file(in_path, MAX_CAPTURE_ZIP_COMPRESSED_BYTES, "paczki ZIP")
                parsed = read_and_verify_capture_zip(raw_zip)
            else:
                raw_json = _read_bounded_file(in_path, MAX_CAPTURE_JSON_BYTES, "capture JSON")
                bundle = MobileCaptureBundle.model_validate_json(raw_json)
                parsed = ParsedCaptureBundle(
                    bundle=bundle,
                    photos_bytes={},
                    photo_dims={},
                    recordings_bytes={},
                    exif_stripped_paths=(),
                    manifest=None,
                )
            store = WorkspaceStore(Path(args.workspace))
            res = import_capture_into_workspace(
                parsed, store, args.target, allow_overwrite=args.overwrite
            )
            print(
                f"OK: Zaimportowano '{res.relative_path}' "
                f"(pokoje={len(res.apartment.rooms)}, zdjęcia={res.imported_photos}, "
                f"EXIF usunięty={res.exif_stripped_count})."
            )
            return 0

        if action == "parse-ble":
            if args.frame_hex is not None:
                raw = bytes.fromhex(args.frame_hex.strip().replace(" ", ""))
            elif args.text_ascii is not None:
                raw = args.text_ascii.encode("ascii")
            else:
                raise MobileCaptureError("Podaj --hex lub --text.")
            reading = decode_ble_frame(raw, args.profile)
            print(reading.model_dump_json(indent=2))
            return 0

        print(f"BŁĄD capture: nieznana akcja '{action}'.", file=sys.stderr)
        return 1
    except (MobileCaptureError, OSError, ValidationError, ValueError, WorkspaceError) as exc:
        print(f"BŁĄD capture: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for `python -m scan2plan` and `scan2plan` console script."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
