package pl.scan2plan.capture.bundle

import org.json.JSONArray
import org.json.JSONObject
import pl.scan2plan.capture.model.CaptureBundle
import pl.scan2plan.capture.model.CaptureInputParser
import pl.scan2plan.capture.model.PhotoEntry
import pl.scan2plan.capture.model.RecordingEntry
import pl.scan2plan.capture.model.RoomMode
import java.io.ByteArrayOutputStream
import java.security.MessageDigest
import java.util.Locale
import java.util.zip.Deflater
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * Deterministic `.s2p-capture.zip` writer matching `src/scan2plan/capture_io.py` and
 * `src/scan2plan/mobile_capture_models.py` 1:1 (including trim(), openings, recordings, enums, limits).
 */
object CaptureBundleWriter {
    private val ALLOWED_PLATFORMS = setOf("android", "desktop_manual", "other")
    private val ALLOWED_SOURCES = setOf(
        "manual_measurement",
        "laser_measurement",
        "roomplan",
        "arkit",
        "arcore",
        "imported_pdf",
        "imported_dxf",
        "archived_document",
        "user_statement",
        "video_estimation",
        "ai_estimation",
        "calculated",
    )
    private val ALLOWED_ELEMENT_KINDS = setOf("general", "room", "wall", "opening", "segment")
    private val ALLOWED_RECORDING_EXTS = setOf(".m4a", ".mp3", ".wav", ".ogg", ".opus", ".flac", ".aac", ".mp4", ".mov", ".webm")
    const val MAX_ZIP_COMPRESSED_BYTES: Long = 50L * 1024L * 1024L
    const val MAX_ZIP_UNCOMPRESSED_BYTES: Long = 200L * 1024L * 1024L

    fun sha256Hex(data: ByteArray): String {
        val md = MessageDigest.getInstance("SHA-256")
        val digest = md.digest(data)
        val sb = StringBuilder(digest.size * 2)
        for (b in digest) {
            sb.append(String.format(Locale.ROOT, "%02x", b))
        }
        return sb.toString()
    }

    private fun requireFinitePos(value: Double?, label: String, max: Double = 500.0): Double {
        require(value != null && value.isFinite() && value > 0.0 && value <= max) {
            "Wymagana dodatnia liczba skończona (<= $max) w polu '$label'."
        }
        return value
    }

    private fun requireFiniteNonNeg(value: Double, label: String, max: Double = 500.0): Double {
        require(value.isFinite() && value >= 0.0 && value <= max) {
            "Wymagana nieujemna liczba skończona (<= $max) w polu '$label'."
        }
        return value
    }

    private fun requireFiniteRange(value: Double, label: String, min: Double, max: Double): Double {
        require(value.isFinite() && value in min..max) {
            "Wartość w polu '$label' musi być skończona w zakresie [$min, $max]."
        }
        return value
    }

    private fun requireFinite(value: Double, label: String): Double {
        require(value.isFinite()) { "Wartość w polu '$label' musi być skończona (bez NaN/Infinity)." }
        return value
    }

    private fun requireMaxLen(value: String?, max: Int, label: String) {
        if (value != null) {
            require(value.length <= max) { "Pole '$label' przekracza maksymalną długość ($max znaków)." }
        }
    }

    private fun validateArchivePath(raw: String): String {
        require(raw.isNotEmpty() && raw == raw.trim() && !raw.contains('\u0000')) {
            "Ścieżka zasobu w paczce nie może być pusta, zawierać NUL ani brzegowych spacji."
        }
        require(!raw.contains('\\') && !raw.contains(':') && !raw.startsWith('/')) {
            "Niedozwolona ścieżka w paczce: '$raw'."
        }
        val parts = raw.split('/')
        require(parts.none { it.isEmpty() || it == "." || it == ".." }) {
            "Niedozwolony segment ścieżki (Zip Slip): '$raw'."
        }
        return raw
    }

    fun validate(bundle: CaptureBundle) {
        val projectId = bundle.projectId.trim()
        val apartmentName = bundle.apartmentName.trim()
        require(projectId.isNotEmpty() && projectId.length <= 120) {
            "Identyfikator projektu musi mieć 1..120 znaków."
        }
        require(apartmentName.isNotEmpty() && apartmentName.length <= 160) {
            "Nazwa lokalu musi mieć 1..160 znaków."
        }
        require(bundle.device.platform in ALLOWED_PLATFORMS) {
            "Nieprawidłowa platforma urządzenia: '${bundle.device.platform}'."
        }
        requireMaxLen(bundle.device.deviceModel, 120, "device_model")
        requireMaxLen(bundle.device.appVersion, 40, "app_version")
        requireMaxLen(bundle.device.rangefinderModel, 120, "rangefinder_model")
        requireMaxLen(bundle.notes, 2000, "notes")

        require(bundle.rooms.isNotEmpty()) { "Dodaj co najmniej jedno pomieszczenie." }
        require(bundle.rooms.size <= 50) { "Maksymalna liczba pomieszczeń w pakiecie: 50." }
        require(bundle.stitchLinks.size <= 100) { "Maksymalna liczba połączeń: 100." }
        require(bundle.photos.size <= 50) { "Maksymalna liczba zdjęć: 50." }
        require(bundle.recordings.size <= 20) { "Maksymalna liczba nagrań głosowych: 20." }

        val roomIds = mutableSetOf<String>()
        for (room in bundle.rooms) {
            val rid = room.roomId.trim()
            val rname = room.roomName.trim()
            require(CaptureInputParser.isSafeId(rid)) {
                "Nieprawidłowe room_id '$rid' (dozwolone [A-Za-z0-9_-], maks. 64)."
            }
            require(roomIds.add(rid)) { "Zduplikowane room_id: '$rid'." }
            require(rname.isNotEmpty() && rname.length <= 120) {
                "Nazwa pokoju '$rid' musi mieć 1..120 znaków."
            }
            require(room.effectiveSource in ALLOWED_SOURCES) {
                "Nieprawidłowe źródło pomiaru: '${room.effectiveSource}'."
            }
            requireMaxLen(room.note, 1000, "$rid.note")
            if (room.heightM != null) {
                requireFinitePos(room.heightM, "$rid.height_m", max = 50.0)
            }
            val segCount = when (room.mode) {
                RoomMode.RECTANGLE -> {
                    requireFinitePos(room.widthM, "$rid.width_m")
                    requireFinitePos(room.lengthM, "$rid.length_m")
                    4
                }

                RoomMode.TRIANGULATION -> {
                    require(room.sideLengthsM.size in 3..40) {
                        "Pokój '$rid' (triangulacja): wymagane od 3 do 40 boków."
                    }
                    room.sideLengthsM.forEachIndexed { idx, len ->
                        requireFinitePos(len, "$rid.side_lengths_m[$idx]")
                    }
                    for (d in room.diagonals) {
                        require(d.fromVertexIndex >= 0 && d.toVertexIndex >= 0) {
                            "Indeksy przekątnych muszą być nieujemne."
                        }
                        requireFinitePos(d.lengthM, "$rid.diagonals.length_m")
                    }
                    room.sideLengthsM.size
                }

                RoomMode.ARCORE_CORNERS -> {
                    require(room.cornersM.size in 3..40) {
                        "Pokój '$rid' (ARCore): wymagane od 3 do 40 narożników."
                    }
                    room.cornersM.forEachIndexed { idx, pt ->
                        requireFinite(pt.x, "$rid.corners_m[$idx].x")
                        requireFinite(pt.y, "$rid.corners_m[$idx].y")
                    }
                    room.cornersM.size
                }
            }

            require(room.openings.size <= 30) { "Pokój '$rid': maks. 30 otworów." }
            val opIds = mutableSetOf<String>()
            for (op in room.openings) {
                val oid = op.openingId.trim()
                require(CaptureInputParser.isSafeId(oid)) { "Nieprawidłowe opening_id '$oid'." }
                require(opIds.add(oid)) { "Zduplikowane opening_id '$oid' w pokoju '$rid'." }
                require(op.segmentIndex in 0 until segCount) {
                    "Otwór '$oid' w pokoju '$rid' wskazuje nieprawidłową ścianę #${op.segmentIndex}."
                }
                requireFiniteNonNeg(op.distanceFromStartM, "$rid.$oid.distance_from_start_m", 500.0)
                requireFinitePos(op.widthM, "$rid.$oid.width_m", 50.0)
                if (op.heightM != null) requireFinitePos(op.heightM, "$rid.$oid.height_m", 20.0)
                if (op.sillHeightM != null) requireFiniteNonNeg(op.sillHeightM, "$rid.$oid.sill_height_m", 20.0)
                requireMaxLen(op.note, 500, "$rid.$oid.note")
            }
        }

        val linkIds = mutableSetOf<String>()
        for (lk in bundle.stitchLinks) {
            val lid = lk.linkId.trim()
            val fromId = lk.fromRoomId.trim()
            val toId = lk.toRoomId.trim()
            require(CaptureInputParser.isSafeId(lid)) { "Nieprawidłowe link_id '$lid'." }
            require(linkIds.add(lid)) { "Zduplikowane link_id: '$lid'." }
            require(fromId in roomIds) { "Połączenie '$lid' wskazuje nieznany pokój '$fromId'." }
            require(toId in roomIds) { "Połączenie '$lid' wskazuje nieznany pokój '$toId'." }
            require(fromId != toId) { "Połączenie '$lid' musi łączyć dwa różne pokoje." }
            require(lk.fromSegmentIndex >= 0 && lk.toSegmentIndex >= 0) {
                "Indeksy odcinków w połączeniu '$lid' muszą być >= 0."
            }
            requireFiniteRange(lk.offsetAlongM, "$lid.offset_along_m", -500.0, 500.0)
            requireMaxLen(lk.note, 500, "$lid.note")
            if (lk.wallThicknessM != null) {
                requireFinitePos(lk.wallThicknessM, "$lid.wall_thickness_m", max = 3.0)
            }
        }

        val seenPaths = mutableSetOf<String>()
        for (ph in bundle.photos) {
            val path = validateArchivePath(ph.archivePath)
            require(seenPaths.add(path.lowercase(Locale.ROOT))) { "Zduplikowana ścieżka zasobu: '$path'." }
            require(ph.bytes.isNotEmpty()) { "Plik zdjęcia '$path' jest pusty." }
            require(ph.elementKind in ALLOWED_ELEMENT_KINDS) { "Nieprawidłowe element_kind: '${ph.elementKind}'." }
            requireMaxLen(ph.elementId, 120, "$path.element_id")
            requireMaxLen(ph.caption, 500, "$path.caption")
            if (ph.elementKind != "general") {
                require(!ph.elementId.isNullOrBlank()) {
                    "Zdjęcie '$path' z element_kind='${ph.elementKind}' wymaga element_id."
                }
            }
        }
        for (rec in bundle.recordings) {
            val path = validateArchivePath(rec.archivePath)
            require(seenPaths.add(path.lowercase(Locale.ROOT))) { "Zduplikowana ścieżka zasobu: '$path'." }
            require(rec.bytes.isNotEmpty()) { "Plik nagrania '$path' jest pusty." }
            val dot = path.lastIndexOf('.')
            val ext = if (dot >= 0) path.substring(dot).lowercase(Locale.ROOT) else ""
            require(ext in ALLOWED_RECORDING_EXTS) { "Nieobsługiwane rozszerzenie nagrania: '$ext'." }
            requireMaxLen(rec.note, 500, "$path.note")
        }
    }

    fun toCaptureJsonBytes(bundle: CaptureBundle): ByteArray {
        validate(bundle)
        val root = JSONObject()
        root.put("schema_version", "1.0")
        root.put("project_id", bundle.projectId.trim())
        root.put("apartment_name", bundle.apartmentName.trim())

        val dev = JSONObject()
        dev.put("platform", bundle.device.platform)
        dev.put("device_model", bundle.device.deviceModel ?: JSONObject.NULL)
        dev.put("app_version", bundle.device.appVersion)
        dev.put("arcore_available", bundle.device.arcoreAvailable ?: JSONObject.NULL)
        dev.put("has_lidar", bundle.device.hasLidar)
        dev.put("rangefinder_model", bundle.device.rangefinderModel ?: JSONObject.NULL)
        dev.put("rangefinder_has_bluetooth", bundle.device.rangefinderHasBluetooth)
        root.put("device", dev)

        val roomsArr = JSONArray()
        for (room in bundle.rooms) {
            val ro = JSONObject()
            ro.put("room_id", room.roomId.trim())
            ro.put("room_name", room.roomName.trim())
            ro.put("mode", room.mode.wireValue)
            when (room.mode) {
                RoomMode.RECTANGLE -> {
                    ro.put("width_m", room.widthM)
                    ro.put("length_m", room.lengthM)
                }

                RoomMode.TRIANGULATION -> {
                    val sidesArr = JSONArray()
                    room.sideLengthsM.forEach { sidesArr.put(it) }
                    ro.put("side_lengths_m", sidesArr)
                    val diagArr = JSONArray()
                    for (d in room.diagonals) {
                        val dobj = JSONObject()
                        dobj.put("from_vertex_index", d.fromVertexIndex)
                        dobj.put("to_vertex_index", d.toVertexIndex)
                        dobj.put("length_m", d.lengthM)
                        diagArr.put(dobj)
                    }
                    ro.put("diagonals", diagArr)
                }

                RoomMode.ARCORE_CORNERS -> {
                    val cornersArr = JSONArray()
                    for (pt in room.cornersM) {
                        val pobj = JSONObject()
                        pobj.put("x", pt.x)
                        pobj.put("y", pt.y)
                        cornersArr.put(pobj)
                    }
                    ro.put("corners_m", cornersArr)
                }
            }
            ro.put("height_m", room.heightM ?: JSONObject.NULL)
            ro.put("source", room.effectiveSource)
            val opsArr = JSONArray()
            for (op in room.openings) {
                val oo = JSONObject()
                oo.put("opening_id", op.openingId.trim())
                oo.put("opening_type", op.openingType.wireValue)
                oo.put("segment_index", op.segmentIndex)
                oo.put("distance_from_start_m", op.distanceFromStartM)
                oo.put("width_m", op.widthM)
                oo.put("height_m", op.heightM ?: JSONObject.NULL)
                oo.put("sill_height_m", op.sillHeightM ?: JSONObject.NULL)
                oo.put("note", op.note ?: JSONObject.NULL)
                opsArr.put(oo)
            }
            ro.put("openings", opsArr)
            ro.put("note", room.note ?: JSONObject.NULL)
            roomsArr.put(ro)
        }
        root.put("rooms", roomsArr)

        val linksArr = JSONArray()
        for (lk in bundle.stitchLinks) {
            val lo = JSONObject()
            lo.put("link_id", lk.linkId.trim())
            lo.put("from_room_id", lk.fromRoomId.trim())
            lo.put("from_segment_index", lk.fromSegmentIndex)
            lo.put("to_room_id", lk.toRoomId.trim())
            lo.put("to_segment_index", lk.toSegmentIndex)
            lo.put("offset_along_m", lk.offsetAlongM)
            lo.put("wall_thickness_m", lk.wallThicknessM ?: JSONObject.NULL)
            lo.put("alignment", "collinear_opposite")
            lo.put("note", lk.note ?: JSONObject.NULL)
            linksArr.put(lo)
        }
        root.put("stitch_links", linksArr)

        val photosArr = JSONArray()
        for (ph in bundle.photos) {
            photosArr.put(buildPhotoJson(ph))
        }
        root.put("photos", photosArr)

        val recsArr = JSONArray()
        for (rec in bundle.recordings) {
            recsArr.put(buildRecordingJson(rec))
        }
        root.put("recordings", recsArr)
        root.put("notes", bundle.notes ?: JSONObject.NULL)

        return (root.toString(2) + "\n").toByteArray(Charsets.UTF_8)
    }

    private fun buildPhotoJson(ph: PhotoEntry): JSONObject {
        val po = JSONObject()
        po.put("archive_path", ph.archivePath)
        po.put("sha256", sha256Hex(ph.bytes))
        po.put("element_kind", ph.elementKind)
        po.put("element_id", if (ph.elementKind == "general") JSONObject.NULL else ph.elementId?.trim())
        po.put("caption", ph.caption ?: JSONObject.NULL)
        return po
    }

    private fun buildRecordingJson(rec: RecordingEntry): JSONObject {
        val ro = JSONObject()
        ro.put("archive_path", rec.archivePath)
        ro.put("sha256", sha256Hex(rec.bytes))
        ro.put("note", rec.note ?: JSONObject.NULL)
        return ro
    }

    fun packToZipBytes(bundle: CaptureBundle): ByteArray {
        val captureBytes = toCaptureJsonBytes(bundle)

        val entries = JSONArray()
        entries.put(manifestEntry("capture.json", captureBytes))

        val files = mutableListOf<Pair<String, ByteArray>>("capture.json" to captureBytes)
        var totalUncompressed = captureBytes.size.toLong()
        for (ph in bundle.photos) {
            totalUncompressed += ph.bytes.size.toLong()
            entries.put(manifestEntry(ph.archivePath, ph.bytes))
            files.add(ph.archivePath to ph.bytes)
        }
        for (rec in bundle.recordings) {
            totalUncompressed += rec.bytes.size.toLong()
            entries.put(manifestEntry(rec.archivePath, rec.bytes))
            files.add(rec.archivePath to rec.bytes)
        }
        require(totalUncompressed <= MAX_ZIP_UNCOMPRESSED_BYTES) {
            "Łączny rozmiar danych w paczce przekracza limit 200 MB — usuń część zdjęć lub nagrań."
        }

        val manifest = JSONObject()
        manifest.put("bundle_type", "scan2plan_mobile_capture")
        manifest.put("schema_version", "1.0")
        manifest.put("entries", entries)
        val manifestBytes = (manifest.toString(2) + "\n").toByteArray(Charsets.UTF_8)

        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zos ->
            zos.setLevel(Deflater.DEFAULT_COMPRESSION)
            zos.putNextEntry(ZipEntry("manifest.json"))
            zos.write(manifestBytes)
            zos.closeEntry()
            for ((path, data) in files) {
                zos.putNextEntry(ZipEntry(path))
                zos.write(data)
                zos.closeEntry()
            }
        }
        val zipBytes = out.toByteArray()
        require(zipBytes.size.toLong() <= MAX_ZIP_COMPRESSED_BYTES) {
            "Paczka ZIP (${zipBytes.size / (1024 * 1024)} MB) przekracza limit 50 MB importera PC — usuń część zdjęć lub nagrań."
        }
        return zipBytes
    }

    private fun manifestEntry(path: String, data: ByteArray): JSONObject {
        val obj = JSONObject()
        obj.put("archive_path", path)
        obj.put("sha256", sha256Hex(data))
        obj.put("size_bytes", data.size)
        return obj
    }
}
