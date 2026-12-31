package pl.scan2plan.capture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import pl.scan2plan.capture.model.OpeningKind
import pl.scan2plan.capture.model.Point2D
import pl.scan2plan.capture.model.RoomMode
import pl.scan2plan.capture.preview.FloorplanPreviewEngine
import pl.scan2plan.capture.preview.PreviewLinkSpec
import pl.scan2plan.capture.preview.PreviewOpeningSpec
import pl.scan2plan.capture.preview.PreviewRoomSpec

class FloorplanPreviewEngineTest {

    @Test
    fun buildsStitchedTwoRectanglesAndDetectsWallTap() {
        val scene = FloorplanPreviewEngine.buildScene(
            roomSpecs = listOf(
                PreviewRoomSpec("salon", "Salon", RoomMode.RECTANGLE, widthM = 4.0, lengthM = 3.0),
                PreviewRoomSpec("kuchnia", "Kuchnia", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0),
            ),
            links = listOf(
                PreviewLinkSpec("l1", "salon", 1, "kuchnia", 3, wallThicknessM = 0.2),
            ),
        )
        assertEquals(2, scene.rooms.size)
        assertEquals(21.0, scene.totalAreaM2, 1e-6)
        assertFalse(scene.stitchHighlights.first().missingThickness)
        // Kuchnia should sit at x = 4.2 .. 7.2
        val kuchnia = scene.rooms[1]
        assertEquals(4.2, kuchnia.polygon.minOf { it.x }, 1e-6)
        assertEquals(7.2, kuchnia.polygon.maxOf { it.x }, 1e-6)

        // Tap near Salon wall 1 (x=4.0, y=1.5)
        val hit = FloorplanPreviewEngine.findNearestWall(scene, 3.95, 1.5, maxDistM = 0.3)
        assertNotNull(hit)
        assertEquals("salon", hit!!.roomId)
        assertEquals(1, hit.segmentIndex)

        // Tap inside Kuchnia (x=5.5, y=1.5)
        assertEquals("kuchnia", FloorplanPreviewEngine.findRoomContaining(scene, 5.5, 1.5))
    }

    @Test
    fun reconstructsTriangulatedNon90RoomAndFlagsMissingWallThickness() {
        // 3-4-5 right trapezoid / non-90° quadrilateral
        val scene = FloorplanPreviewEngine.buildScene(
            roomSpecs = listOf(
                PreviewRoomSpec(
                    roomId = "kamienica",
                    roomName = "Pokój 1",
                    mode = RoomMode.TRIANGULATION,
                    sideLengthsM = listOf(4.0, 3.0, 4.0, 3.0),
                    diagonals = listOf(Triple(0, 2, 5.0)),
                ),
                PreviewRoomSpec("hol", "Hol", RoomMode.RECTANGLE, widthM = 2.0, lengthM = 3.0),
            ),
            links = listOf(
                PreviewLinkSpec("l1", "kamienica", 1, "hol", 3, wallThicknessM = null),
            ),
        )
        assertEquals(2, scene.rooms.size)
        assertEquals(18.0, scene.totalAreaM2, 1e-6)
        assertEquals(1, scene.rooms[0].diagonals.size)
        assertTrue(scene.stitchHighlights.first().missingThickness)
        assertTrue(scene.warningsPl.any { it.contains("Brak grubości ściany") })
    }

    @Test
    fun stitchesClockwiseArCoreToCcwRectangleWithoutOverlap() {
        val scene = FloorplanPreviewEngine.buildScene(
            roomSpecs = listOf(
                PreviewRoomSpec(
                    roomId = "ar1",
                    roomName = "AR",
                    mode = RoomMode.ARCORE_CORNERS,
                    cornersM = listOf(Point2D(0.0, 0.0), Point2D(0.0, 3.0), Point2D(4.0, 3.0), Point2D(4.0, 0.0)),
                ),
                PreviewRoomSpec("r2", "Rect", RoomMode.RECTANGLE, widthM = 3.0, lengthM = 3.0),
            ),
            links = listOf(
                PreviewLinkSpec("l1", "ar1", 2, "r2", 3, wallThicknessM = 0.2),
            ),
        )
        assertEquals(2, scene.rooms.size)
        assertTrue(scene.rooms[0].isUnverifiedAr)
        assertEquals(4.2, scene.rooms[1].polygon.minOf { it.x }, 1e-6)
    }

    @Test
    fun placesOpeningsAlongWallsAndWarnsOnOverflowOrDuplicateRoomId() {
        val scene = FloorplanPreviewEngine.buildScene(
            roomSpecs = listOf(
                PreviewRoomSpec(
                    roomId = "salon",
                    roomName = "Salon",
                    mode = RoomMode.RECTANGLE,
                    widthM = 4.0,
                    lengthM = 3.0,
                    openings = listOf(
                        PreviewOpeningSpec("d1", OpeningKind.DOOR, segmentIndex = 0, distanceFromStartM = 0.8, widthM = 0.9),
                        PreviewOpeningSpec("w1", OpeningKind.WINDOW, segmentIndex = 2, distanceFromStartM = 3.5, widthM = 1.2),
                    ),
                ),
                PreviewRoomSpec(
                    roomId = "salon",
                    roomName = "Duplikat",
                    mode = RoomMode.RECTANGLE,
                    widthM = 2.0,
                    lengthM = 2.0,
                ),
            ),
            links = emptyList(),
        )
        assertEquals(1, scene.rooms.size)
        val ops = scene.rooms[0].openings
        assertEquals(2, ops.size)
        assertEquals(0.8, ops[0].start.x, 1e-6)
        assertEquals(1.7, ops[0].end.x, 1e-6)
        assertEquals(0.0, ops[0].start.y, 1e-6)
        assertTrue(scene.warningsPl.any { it.contains("wykracza poza ścianę") })
        assertTrue(scene.warningsPl.any { it.contains("Zduplikowane ID pokoju") })
    }
}
