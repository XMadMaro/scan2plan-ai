package pl.scan2plan.capture

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import pl.scan2plan.capture.bundle.CaptureBundleWriter
import pl.scan2plan.capture.model.CaptureBundle
import pl.scan2plan.capture.model.CaptureInputParser
import pl.scan2plan.capture.model.CapturedOpening
import pl.scan2plan.capture.model.CapturedRoom
import pl.scan2plan.capture.model.DeviceMetadata
import pl.scan2plan.capture.model.DiagonalMeasurement
import pl.scan2plan.capture.model.OpeningKind
import pl.scan2plan.capture.model.PhotoEntry
import pl.scan2plan.capture.model.Point2D
import pl.scan2plan.capture.model.RecordingEntry
import pl.scan2plan.capture.model.RoomMode
import pl.scan2plan.capture.model.StitchLink
import java.awt.image.BufferedImage
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.ZipInputStream
import javax.imageio.ImageIO

class CaptureBundleWriterTest {

    @Test
    fun polishDecimalParserHandlesCommasDotsAndRejectsMixed() {
        assertEquals(4.55, CaptureInputParser.parseDecimal("4,55")!!, 1e-9)
        assertEquals(4.55, CaptureInputParser.parseDecimal("4.55")!!, 1e-9)
        assertEquals(2.7, CaptureInputParser.parseDecimal(" 2,70 ")!!, 1e-9)
        assertNull(CaptureInputParser.parseDecimal("1,234.56"))
        assertNull(CaptureInputParser.parseDecimal("abc"))
        assertNull(CaptureInputParser.parsePositiveDecimal("0"))
        assertNull(CaptureInputParser.parsePositiveDecimal("-1,5"))
    }

    @Test
    fun arcoreForcesSourceAndNullDimensionsStayNull() {
        val bundle = CaptureBundle(
            projectId = "ANDROID-TEST-01",
            apartmentName = "Kamienica Redmi",
            device = DeviceMetadata(
                platform = "android",
                deviceModel = "Redmi Note 15",
                arcoreAvailable = false,
                hasLidar = false,
                rangefinderModel = "Parkside",
                rangefinderHasBluetooth = false,
            ),
            rooms = listOf(
                CapturedRoom(
                    roomId = "salon",
                    roomName = "Salon",
                    mode = RoomMode.RECTANGLE,
                    widthM = 4.5,
                    lengthM = 3.0,
                    heightM = null,
                ),
                CapturedRoom(
                    roomId = "ar_hol",
                    roomName = "Hol AR",
                    mode = RoomMode.ARCORE_CORNERS,
                    cornersM = listOf(Point2D(0.0, 0.0), Point2D(2.0, 0.0), Point2D(2.0, 2.5), Point2D(0.0, 2.5)),
                    source = "laser_measurement", // MUST be forced to "arcore"!
                ),
                CapturedRoom(
                    roomId = "kuchnia",
                    roomName = "Kuchnia",
                    mode = RoomMode.TRIANGULATION,
                    sideLengthsM = listOf(3.0, 4.0, 3.0, 4.0),
                    diagonals = listOf(
                        DiagonalMeasurement(0, 2, 5.0),
                        DiagonalMeasurement(1, 3, 5.0),
                    ),
                ),
            ),
            stitchLinks = listOf(
                StitchLink(
                    linkId = "l1",
                    fromRoomId = "salon",
                    fromSegmentIndex = 1,
                    toRoomId = "kuchnia",
                    toSegmentIndex = 3,
                    wallThicknessM = 0.15,
                ),
            ),
        )
        val json = JSONObject(String(CaptureBundleWriter.toCaptureJsonBytes(bundle), Charsets.UTF_8))
        val rooms = json.getJSONArray("rooms")
        assertTrue(rooms.getJSONObject(0).isNull("height_m"))
        assertEquals("arcore", rooms.getJSONObject(1).getString("source"))
        assertEquals("triangulation", rooms.getJSONObject(2).getString("mode"))
        assertFalse(json.getJSONObject("device").getBoolean("rangefinder_has_bluetooth"))
    }

    private fun minimalValidJpegBytes(): ByteArray {
        val img = BufferedImage(4, 4, BufferedImage.TYPE_INT_RGB)
        val baos = ByteArrayOutputStream()
        ImageIO.write(img, "jpg", baos)
        return baos.toByteArray()
    }

    @Test
    fun packsVerifiedZipWithManifestSha256() {
        val validPhoto = minimalValidJpegBytes()
        val fakeRec = byteArrayOf(0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70)
        val bundle = CaptureBundle(
            projectId = "PARITY-01",
            apartmentName = "Test Parity",
            device = DeviceMetadata(deviceModel = "Redmi Note 15", rangefinderModel = "Parkside"),
            rooms = listOf(
                CapturedRoom(
                    "r1",
                    "Salon",
                    RoomMode.RECTANGLE,
                    widthM = 4.5,
                    lengthM = 3.0,
                    heightM = 2.7,
                    openings = listOf(
                        CapturedOpening("d1", OpeningKind.DOOR, segmentIndex = 0, distanceFromStartM = 0.8, widthM = 0.9, heightM = null),
                        CapturedOpening("w1", OpeningKind.WINDOW, segmentIndex = 2, distanceFromStartM = 1.0, widthM = 1.5, sillHeightM = 0.85),
                    ),
                ),
                CapturedRoom("r2", "Kuchnia", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0, heightM = null),
            ),
            stitchLinks = listOf(StitchLink("l1", "r1", 1, "r2", 3, wallThicknessM = 0.15)),
            photos = listOf(PhotoEntry("photos/foto_001.jpg", validPhoto, elementKind = "room", elementId = "r1")),
            recordings = listOf(RecordingEntry("recordings/rec_001.m4a", fakeRec, note = "Notatka z salonu")),
        )
        val zipBytes = CaptureBundleWriter.packToZipBytes(bundle)
        val contents = mutableMapOf<String, ByteArray>()
        ZipInputStream(ByteArrayInputStream(zipBytes)).use { zis ->
            var entry = zis.nextEntry
            while (entry != null) {
                contents[entry.name] = zis.readBytes()
                entry = zis.nextEntry
            }
        }
        assertNotNull(contents["manifest.json"])
        assertNotNull(contents["capture.json"])
        assertNotNull(contents["photos/foto_001.jpg"])
        assertNotNull(contents["recordings/rec_001.m4a"])

        val manifest = JSONObject(String(contents["manifest.json"]!!, Charsets.UTF_8))
        assertEquals("scan2plan_mobile_capture", manifest.getString("bundle_type"))
        val entries = manifest.getJSONArray("entries")
        assertEquals(3, entries.length())
        for (i in 0 until entries.length()) {
            val e = entries.getJSONObject(i)
            val path = e.getString("archive_path")
            val data = contents[path]!!
            assertEquals(data.size, e.getInt("size_bytes"))
            assertEquals(CaptureBundleWriter.sha256Hex(data), e.getString("sha256"))
        }

        // Optional cross-language export hook consumed by Python `read_and_verify_capture_zip`.
        val exportPath = System.getProperty("s2p.exportTestZip")
        if (!exportPath.isNullOrBlank()) {
            File(exportPath).writeBytes(zipBytes)
        }
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsZipSlipPhotoPath() {
        val bundle = CaptureBundle(
            projectId = "BAD",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(CapturedRoom("r1", "Salon", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0)),
            photos = listOf(PhotoEntry("../evil.jpg", byteArrayOf(1, 2, 3))),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsNanDimension() {
        val bundle = CaptureBundle(
            projectId = "BAD-NAN",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(CapturedRoom("r1", "Salon", RoomMode.RECTANGLE, widthM = Double.NaN, lengthM = 3.0)),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsTrimmedDuplicateRoomIds() {
        val bundle = CaptureBundle(
            projectId = "DUP-TRIM",
            apartmentName = "Dup",
            device = DeviceMetadata(),
            rooms = listOf(
                CapturedRoom("salon", "Salon", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0),
                CapturedRoom("salon ", "Salon 2", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0),
            ),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsLeadingSpaceArchivePath() {
        val bundle = CaptureBundle(
            projectId = "BAD-PATH",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(CapturedRoom("r1", "Salon", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0)),
            photos = listOf(PhotoEntry(" photos/a.jpg", byteArrayOf(1, 2, 3))),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsMissingElementIdForRoomPhoto() {
        val bundle = CaptureBundle(
            projectId = "BAD-EL",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(CapturedRoom("r1", "Salon", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0)),
            photos = listOf(PhotoEntry("photos/a.jpg", byteArrayOf(1, 2, 3), elementKind = "room", elementId = null)),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsOutOfRangeOffsetAlong() {
        val bundle = CaptureBundle(
            projectId = "BAD-OFF",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(
                CapturedRoom("r1", "A", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0),
                CapturedRoom("r2", "B", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0),
            ),
            stitchLinks = listOf(StitchLink("l1", "r1", 1, "r2", 3, offsetAlongM = 600.0)),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test
    fun parsesSidesDiagonalsAndSanitizesStem() {
        assertEquals(listOf(4.5, 3.2, 4.5, 3.2), CaptureInputParser.parseSideLengths("4,5; 3,2 4.5; 3.2"))
        assertNull(CaptureInputParser.parseSideLengths("4,5; -1"))
        val diags = CaptureInputParser.parseDiagonals("0-2:5,52; 1-3:5.50")!!
        assertEquals(2, diags.size)
        assertEquals(5.52, diags[0].lengthM, 1e-9)
        assertNull(CaptureInputParser.parseDiagonals("0-2:bad"))
        assertEquals("lokal_nr_1", CaptureInputParser.sanitizeFilenameStem(" lokal/nr:1 "))
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsOpeningOutOfSegmentBounds() {
        val bundle = CaptureBundle(
            projectId = "BAD-OP-SEG",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(
                CapturedRoom(
                    "r1",
                    "Salon",
                    RoomMode.RECTANGLE,
                    widthM = 4.0,
                    lengthM = 3.0,
                    openings = listOf(CapturedOpening("d1", OpeningKind.DOOR, segmentIndex = 4, distanceFromStartM = 0.5, widthM = 0.9)),
                ),
            ),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsDuplicateOpeningId() {
        val bundle = CaptureBundle(
            projectId = "BAD-OP-DUP",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(
                CapturedRoom(
                    "r1",
                    "Salon",
                    RoomMode.RECTANGLE,
                    widthM = 4.0,
                    lengthM = 3.0,
                    openings = listOf(
                        CapturedOpening("d1", OpeningKind.DOOR, segmentIndex = 0, distanceFromStartM = 0.5, widthM = 0.9),
                        CapturedOpening("d1 ", OpeningKind.WINDOW, segmentIndex = 2, distanceFromStartM = 0.5, widthM = 1.2),
                    ),
                ),
            ),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsNegativeSillHeight() {
        val bundle = CaptureBundle(
            projectId = "BAD-SILL",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(
                CapturedRoom(
                    "r1",
                    "Salon",
                    RoomMode.RECTANGLE,
                    widthM = 4.0,
                    lengthM = 3.0,
                    openings = listOf(
                        CapturedOpening("w1", OpeningKind.WINDOW, segmentIndex = 0, distanceFromStartM = 0.5, widthM = 1.2, sillHeightM = -0.1),
                    ),
                ),
            ),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsUnsupportedRecordingExtension() {
        val bundle = CaptureBundle(
            projectId = "BAD-REC-EXT",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(CapturedRoom("r1", "Salon", RoomMode.RECTANGLE, widthM = 4.0, lengthM = 3.0)),
            recordings = listOf(RecordingEntry("recordings/clip.exe", byteArrayOf(1, 2, 3))),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsPhotoAndRecordingArchivePathCollision() {
        val bundle = CaptureBundle(
            projectId = "BAD-COLLIDE",
            apartmentName = "Bad",
            device = DeviceMetadata(),
            rooms = listOf(CapturedRoom("r1", "Salon", RoomMode.RECTANGLE, widthM = 4.0, lengthM = 3.0)),
            photos = listOf(PhotoEntry("media/item.m4a", byteArrayOf(1, 2, 3))),
            recordings = listOf(RecordingEntry("MEDIA/ITEM.M4A", byteArrayOf(4, 5, 6))),
        )
        CaptureBundleWriter.packToZipBytes(bundle)
    }
}
