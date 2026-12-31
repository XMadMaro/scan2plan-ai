package pl.scan2plan.capture.model

/**
 * Pure Kotlin domain models matching `src/scan2plan/mobile_capture_models.py` (schema_version="1.0").
 * Zero Android framework dependencies so core validation & serialization run in pure JVM unit tests.
 */

enum class RoomMode(val wireValue: String, val labelPl: String) {
    RECTANGLE("rectangle", "Prostokąt (dalmierz ręczny)"),
    TRIANGULATION("triangulation", "Triangulacja (boki + przekątne)"),
    ARCORE_CORNERS("arcore_corners", "ARCore (opcjonalne narożniki)"),
}

enum class OpeningKind(val wireValue: String, val labelPl: String) {
    DOOR("door", "Drzwi"),
    WINDOW("window", "Okno"),
    PASSAGE("passage", "Przejście"),
}

data class Point2D(val x: Double, val y: Double)

data class DiagonalMeasurement(
    val fromVertexIndex: Int,
    val toVertexIndex: Int,
    val lengthM: Double,
)

data class CapturedOpening(
    val openingId: String,
    val openingType: OpeningKind = OpeningKind.DOOR,
    val segmentIndex: Int,
    val distanceFromStartM: Double,
    val widthM: Double,
    val heightM: Double? = null,
    val sillHeightM: Double? = null,
    val note: String? = null,
)

data class DeviceMetadata(
    val platform: String = "android",
    val deviceModel: String? = null,
    val appVersion: String = "1.2.0",
    val arcoreAvailable: Boolean? = null,
    val hasLidar: Boolean = false,
    val rangefinderModel: String? = "Parkside",
    val rangefinderHasBluetooth: Boolean = false,
)

data class CapturedRoom(
    val roomId: String,
    val roomName: String,
    val mode: RoomMode,
    val widthM: Double? = null,
    val lengthM: Double? = null,
    val sideLengthsM: List<Double> = emptyList(),
    val diagonals: List<DiagonalMeasurement> = emptyList(),
    val cornersM: List<Point2D> = emptyList(),
    val heightM: Double? = null,
    val source: String = "laser_measurement",
    val openings: List<CapturedOpening> = emptyList(),
    val note: String? = null,
) {
    /** ARCore rooms ALWAYS emit `arcore` provenance (desktop forces UNVERIFIED). */
    val effectiveSource: String
        get() = if (mode == RoomMode.ARCORE_CORNERS) "arcore" else source
}

data class StitchLink(
    val linkId: String,
    val fromRoomId: String,
    val fromSegmentIndex: Int,
    val toRoomId: String,
    val toSegmentIndex: Int,
    val offsetAlongM: Double = 0.0,
    val wallThicknessM: Double? = null,
    val note: String? = null,
)

data class PhotoEntry(
    val archivePath: String,
    val bytes: ByteArray,
    val elementKind: String = "general",
    val elementId: String? = null,
    val caption: String? = null,
)

data class RecordingEntry(
    val archivePath: String,
    val bytes: ByteArray,
    val note: String? = null,
)

data class CaptureBundle(
    val projectId: String,
    val apartmentName: String,
    val device: DeviceMetadata,
    val rooms: List<CapturedRoom>,
    val stitchLinks: List<StitchLink> = emptyList(),
    val photos: List<PhotoEntry> = emptyList(),
    val recordings: List<RecordingEntry> = emptyList(),
    val notes: String? = null,
)

object CaptureInputParser {
    private val SAFE_ID_REGEX = Regex("^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    private val DECIMAL_REGEX = Regex("^[+-]?(?:\\d+(?:[.,]\\d*)?|[.,]\\d+)$")
    private val DIAGONAL_REGEX = Regex("^(\\d+)\\s*-\\s*(\\d+)\\s*[:=]\\s*(.+)$")

    fun isSafeId(raw: String): Boolean = SAFE_ID_REGEX.matches(raw.trim())

    /** Locale-safe Polish decimal parser rejecting ambiguous mixed separators (`1,234.56`). */
    fun parseDecimal(raw: String): Double? {
        val cleaned = raw.trim().replace(" ", "").replace("\u00a0", "")
        if (cleaned.isEmpty()) return null
        if (cleaned.contains(',') && cleaned.contains('.')) return null
        if (!DECIMAL_REGEX.matches(cleaned)) return null
        val parsed = cleaned.replace(',', '.').toDoubleOrNull() ?: return null
        return if (parsed.isFinite()) parsed else null
    }

    fun parsePositiveDecimal(raw: String): Double? {
        val value = parseDecimal(raw) ?: return null
        return if (value > 0.0) value else null
    }

    fun parseNonNegativeDecimal(raw: String): Double? {
        val value = parseDecimal(raw) ?: return null
        return if (value >= 0.0) value else null
    }

    fun parseSideLengths(raw: String): List<Double>? {
        val parts = raw.split(';', ' ', '\n', '\t')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        if (parts.isEmpty()) return emptyList()
        val out = mutableListOf<Double>()
        for (p in parts) {
            val v = parsePositiveDecimal(p) ?: return null
            out.add(v)
        }
        return out
    }

    fun parseDiagonals(raw: String): List<DiagonalMeasurement>? {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return emptyList()
        val out = mutableListOf<DiagonalMeasurement>()
        for (part in trimmed.split(';').map { it.trim() }.filter { it.isNotEmpty() }) {
            val m = DIAGONAL_REGEX.matchEntire(part) ?: return null
            val from = m.groupValues[1].toIntOrNull() ?: return null
            val to = m.groupValues[2].toIntOrNull() ?: return null
            val len = parsePositiveDecimal(m.groupValues[3]) ?: return null
            out.add(DiagonalMeasurement(fromVertexIndex = from, toVertexIndex = to, lengthM = len))
        }
        return out
    }

    fun sanitizeFilenameStem(raw: String): String {
        val cleaned = raw.trim()
            .replace(Regex("[^A-Za-z0-9_-]+"), "_")
            .trim('_', '.')
            .take(64)
        return cleaned.ifEmpty { "scan2plan_capture" }
    }
}
