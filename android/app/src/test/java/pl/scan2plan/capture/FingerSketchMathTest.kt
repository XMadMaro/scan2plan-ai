package pl.scan2plan.capture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import pl.scan2plan.capture.model.DiagonalMeasurement
import pl.scan2plan.capture.model.Point2D
import pl.scan2plan.capture.ui.FingerSketchMath

class FingerSketchMathTest {

    @Test
    fun computesRequiredFanDiagonalsForArbitraryPolygons() {
        assertEquals(emptyList<Pair<Int, Int>>(), FingerSketchMath.requiredFanDiagonals(3))
        assertEquals(listOf(0 to 2), FingerSketchMath.requiredFanDiagonals(4))
        assertEquals(listOf(0 to 2, 0 to 3), FingerSketchMath.requiredFanDiagonals(5))
    }

    @Test
    fun validatesFanTrianglesAndRejectsImpossibleMeasurements() {
        // 3-4-5 right quadrilateral
        assertNull(
            FingerSketchMath.validateFanTriangles(
                sides = listOf(4.0, 3.0, 4.0, 3.0),
                diagonals = listOf(DiagonalMeasurement(0, 2, 5.0)),
            ),
        )
        // Impossible diagonal (too long for 4 + 3 = 7)
        val err = FingerSketchMath.validateFanTriangles(
            sides = listOf(4.0, 3.0, 4.0, 3.0),
            diagonals = listOf(DiagonalMeasurement(0, 2, 8.0)),
        )
        assertNotNull(err)
        assertTrue(err!!.contains("Niemożliwy trójkąt"))
    }

    @Test
    fun formatsPolishStringsMatchingCaptureInputParser() {
        assertEquals("4,5; 3,2; 4,5; 3,2", FingerSketchMath.formatSideLengthsRaw(listOf("4,5 ", " 3,2", "4,5", "3,2")))
        assertEquals(
            "0-2:5,52; 0-3:4,10",
            FingerSketchMath.formatDiagonalsRaw(listOf(0 to 2, 0 to 3), listOf("5,52 ", "4,10")),
        )
        val tri = listOf(Point2D(10.0, 10.0), Point2D(100.0, 10.0), Point2D(100.0, 100.0))
        assertTrue(FingerSketchMath.isCloseToFirstCorner(tri, Point2D(20.0, 15.0), 25.0))
        assertFalse(FingerSketchMath.isCloseToFirstCorner(tri, Point2D(60.0, 60.0), 25.0))
        assertTrue(FingerSketchMath.isTooCloseToLast(tri, Point2D(105.0, 102.0), 15.0))
        assertFalse(FingerSketchMath.isTooCloseToLast(tri, Point2D(130.0, 100.0), 15.0))
    }

    @Test
    fun rejectsMissingRequiredDiagonal() {
        val err = FingerSketchMath.validateFanTriangles(
            sides = listOf(4.0, 3.0, 4.0, 3.0),
            diagonals = emptyList(),
        )
        assertNotNull(err)
        assertTrue(err!!.contains("Brakuje przekątnej 0-2"))
    }

    @Test
    fun resizesArbitraryPolygonSlotsUpTo40WithoutFabricatingValues() {
        val (s6, d6) = FingerSketchMath.resizeTriangulationSlots(
            currentSides = listOf("4,0", "3,0", "2,0"),
            currentDiags = emptyList(),
            targetVertices = 6,
        )
        assertEquals(6, s6.size)
        assertEquals(listOf("4,0", "3,0", "2,0", "", "", ""), s6)
        assertEquals(3, d6.size)
        assertTrue(d6.all { it.isEmpty() })

        val (s40, d40) = FingerSketchMath.resizeTriangulationSlots(s6, d6, targetVertices = 99)
        assertEquals(40, s40.size)
        assertEquals(37, d40.size)

        val (s3, d3) = FingerSketchMath.resizeTriangulationSlots(s6, listOf("5,0", "4,5", "3,2"), targetVertices = 2)
        assertEquals(3, s3.size)
        assertEquals(0, d3.size)

        assertEquals(
            "0-2:5,0; 1-3:4,9",
            FingerSketchMath.combineDiagonalsRaw(listOf(0 to 2, 0 to 3), listOf("5,0", ""), "1-3:4,9"),
        )
    }
}
