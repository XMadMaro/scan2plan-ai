package pl.scan2plan.capture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import pl.scan2plan.capture.ar.ArProjectionMath
import pl.scan2plan.capture.ar.Point3D
import pl.scan2plan.capture.model.Point2D
import kotlin.math.tan

class ArProjectionMathTest {

    private fun perspectiveMatrix(fovYDeg: Double, aspect: Double, near: Double, far: Double): FloatArray {
        val f = (1.0 / tan(Math.toRadians(fovYDeg) * 0.5)).toFloat()
        val nf = (1.0 / (near - far)).toFloat()
        return floatArrayOf(
            f / aspect.toFloat(), 0f, 0f, 0f,
            0f, f, 0f, 0f,
            0f, 0f, (far + near).toFloat() * nf, -1f,
            0f, 0f, (2.0 * far * near).toFloat() * nf, 0f,
        )
    }

    private fun identity(): FloatArray = floatArrayOf(
        1f, 0f, 0f, 0f,
        0f, 1f, 0f, 0f,
        0f, 0f, 1f, 0f,
        0f, 0f, 0f, 1f,
    )

    @Test
    fun projectsCenterPointAndClipsSegmentCrossingBehindCamera() {
        val vp = ArProjectionMath.multiplyMat4(perspectiveMatrix(60.0, 1.0, 0.1, 50.0), identity())
        val center = ArProjectionMath.projectPoint(Point3D(0.0, 0.0, -3.0), vp, 1000f, 1000f)
        assertNotNull(center)
        assertEquals(500f, center!!.x, 1e-2f)
        assertEquals(500f, center.y, 1e-2f)

        // Point behind camera must return null
        assertNull(ArProjectionMath.projectPoint(Point3D(0.0, 0.0, 2.0), vp, 1000f, 1000f))

        // Segment going from behind camera (z=+1) to in front (z=-4) clips cleanly without NaN/Inf
        val clipped = ArProjectionMath.projectSegmentClipped(
            a = Point3D(0.0, 0.0, 1.0),
            b = Point3D(0.5, 0.0, -4.0),
            vp = vp,
            viewW = 1000f,
            viewH = 1000f,
        )
        assertNotNull(clipped)
        assertTrue(clipped!!.a.x.isFinite() && clipped.a.y.isFinite())
        assertTrue(clipped.b.x.isFinite() && clipped.b.y.isFinite())
        assertTrue(clipped.b.x > 500f)

        // Reverse direction: a in front (z=-4) to b behind camera (z=+1)
        val clippedRev = ArProjectionMath.projectSegmentClipped(
            a = Point3D(-0.5, 0.0, -4.0),
            b = Point3D(0.0, 0.0, 1.0),
            vp = vp,
            viewW = 1000f,
            viewH = 1000f,
        )
        assertNotNull(clippedRev)
        assertTrue(clippedRev!!.a.x < 500f && clippedRev.b.x.isFinite() && clippedRev.b.y.isFinite())
    }

    @Test
    fun detectsSnapToFirstCornerOnlyWhenThreeOrMoreCornersExist() {
        val p0 = Point3D(0.0, 0.0, 0.0)
        assertFalse(ArProjectionMath.isSnapToFirst(p0, Point3D(0.1, 0.0, 0.0), cornerCount = 2))
        assertTrue(ArProjectionMath.isSnapToFirst(p0, Point3D(0.15, 0.0, 0.15), cornerCount = 3))
        assertFalse(ArProjectionMath.isSnapToFirst(p0, Point3D(0.5, 0.0, 0.0), cornerCount = 4))
    }

    @Test
    fun estimatesCeilingHeightFromCameraRayAboveCorner() {
        val corners = listOf(
            Point3D(0.0, 0.0, 0.0),
            Point3D(3.0, 0.0, 0.0),
            Point3D(3.0, 0.0, -4.0),
        )
        // Camera at (3, 1.5, -1) looking up toward ceiling corner (3, 2.75, -4): dz = -3, dy = +1.25
        val best = ArProjectionMath.estimateBestCeilingHeight(
            corners = corners,
            rayOrigin = Point3D(3.0, 1.5, -1.0),
            rayDir = Point3D(0.0, 1.25, -3.0),
        )
        assertNotNull(best)
        assertEquals(2, best!!.first)
        assertEquals(2.75, best.second, 1e-6)

        // Looking straight vertically -> ill-conditioned -> null
        assertNull(
            ArProjectionMath.estimateBestCeilingHeight(
                corners = corners,
                rayOrigin = Point3D(1.0, 1.5, -1.0),
                rayDir = Point3D(0.0, 1.0, 0.0),
            ),
        )

        // Looking down below minHeightM (1.2 m) -> null
        assertNull(
            ArProjectionMath.estimateBestCeilingHeight(
                corners = corners,
                rayOrigin = Point3D(3.0, 1.5, -1.0),
                rayDir = Point3D(0.0, -1.0, -3.0),
            ),
        )
    }

    @Test
    fun computesAreaAndDetectsSelfIntersectionWithout90DegAssumption() {
        val rect = listOf(Point2D(0.0, 0.0), Point2D(4.0, 0.0), Point2D(4.0, 3.0), Point2D(0.0, 3.0))
        assertEquals(12.0, ArProjectionMath.polygonAreaM2(rect), 1e-9)
        assertFalse(ArProjectionMath.hasSelfIntersection2D(rect))

        val bowtie = listOf(Point2D(0.0, 0.0), Point2D(4.0, 3.0), Point2D(4.0, 0.0), Point2D(0.0, 3.0))
        assertTrue(ArProjectionMath.hasSelfIntersection2D(bowtie))

        // Collinear touching non-adjacent edges must also be flagged
        val collinear = listOf(Point2D(0.0, 0.0), Point2D(4.0, 0.0), Point2D(4.0, 2.0), Point2D(2.0, 0.0))
        assertTrue(ArProjectionMath.hasSelfIntersection2D(collinear))
    }

    @Test
    fun intersectsRayWithInfiniteFloorPlaneAndUnprojectsCenterScreenTap() {
        // Camera at (0, 1.5, 0) looking forward & down along (0, -0.5, -1.0) -> hits y=0 at t=3.0 -> (0, 0, -3)
        val hit = ArProjectionMath.intersectRayWithHorizontalPlane(
            rayOrigin = Point3D(0.0, 1.5, 0.0),
            rayDir = Point3D(0.0, -0.5, -1.0),
            planeY = 0.0,
        )
        assertNotNull(hit)
        assertEquals(0.0, hit!!.x, 1e-6)
        assertEquals(0.0, hit.y, 1e-6)
        assertEquals(-3.0, hit.z, 1e-6)

        // Looking upward toward ceiling -> null (does not place floor corner behind camera)
        assertNull(
            ArProjectionMath.intersectRayWithHorizontalPlane(
                rayOrigin = Point3D(0.0, 1.5, 0.0),
                rayDir = Point3D(0.0, 0.5, -1.0),
                planeY = 0.0,
            ),
        )

        // Unproject center pixel through perspective matrix should yield normalized forward ray along -Z
        val vp = ArProjectionMath.multiplyMat4(perspectiveMatrix(60.0, 1.0, 0.05, 50.0), identity())
        val ray = ArProjectionMath.screenPointToWorldRay(500f, 500f, 1000f, 1000f, vp)
        assertNotNull(ray)
        assertEquals(0.0, ray!!.second.x, 1e-3)
        assertEquals(0.0, ray.second.y, 1e-3)
        assertEquals(-1.0, ray.second.z, 1e-3)

        // End-to-end chain with near=0.05, far=50.0 targeting a close corner (~1 m ahead on floor y=-1.5)
        // Must NOT be dropped by unnormalized ray length (~49.95 m)!
        val floorRay = ArProjectionMath.screenPointToWorldRay(500f, 1000f, 1000f, 1000f, vp)
        // Camera looking forward at (0,0,0), bottom of 60-deg FOV points down 30 deg -> hits y=-1.5 at z = -1.5 / tan(30) ≈ -2.598
        val nearHit = ArProjectionMath.intersectRayWithHorizontalPlane(
            rayOrigin = floorRay!!.first,
            rayDir = floorRay.second,
            planeY = -1.5,
        )
        assertNotNull(nearHit)
        assertEquals(-1.5, nearHit!!.y, 1e-4)
        assertTrue(nearHit.z < -2.4 && nearHit.z > -2.8)

        // Very close corner (< 1 m horizontal distance) with unnormalized long rayDir (length ~50 m) still hits cleanly
        val closeUnnorm = ArProjectionMath.intersectRayWithHorizontalPlane(
            rayOrigin = Point3D(0.0, 1.5, 0.0),
            rayDir = Point3D(0.0, -40.0, -30.0),
            planeY = 0.0,
        )
        assertNotNull(closeUnnorm)
        assertEquals(-1.125, closeUnnorm!!.z, 1e-4)
    }

    @Test
    fun estimatesFloorYFromPointCloudIgnoringTablesAndStrayOutliers() {
        val pts = mutableListOf<Point3D>()
        // 30 real points on floor around y = -1.35 m
        repeat(30) { i -> pts.add(Point3D(i * 0.1, -1.35 + ((i % 3) - 1) * 0.008, -2.0)) }
        // 50 stronger points on a table above the floor around y = -0.60 m
        repeat(50) { i -> pts.add(Point3D(i * 0.05, -0.60 + ((i % 3) - 1) * 0.005, -1.5)) }
        // 3 stray noise outliers below floor around y = -2.10 m
        repeat(3) { i -> pts.add(Point3D(0.0, -2.10 + i * 0.01, -3.0)) }

        val floorY = ArProjectionMath.estimateFloorYFromPointCloud(pts, cameraY = 0.0)
        assertNotNull(floorY)
        assertEquals(-1.35, floorY!!, 0.03)

        // Insufficient points -> null
        assertNull(ArProjectionMath.estimateFloorYFromPointCloud(pts.take(5), cameraY = 0.0))
    }

    @Test
    fun adjustsSingleWallLengthWithoutMutatingOtherWallsOrCreatingSelfIntersection() {
        // L-shaped room with niche (6 corners)
        val lShape = listOf(
            Point2D(0.0, 0.0),
            Point2D(4.0, 0.0),
            Point2D(4.0, 2.0),
            Point2D(2.0, 2.0),
            Point2D(2.0, 3.5),
            Point2D(0.0, 3.5),
        )
        val origEdges = ArProjectionMath.computeEdgeLengths2D(lShape)
        assertEquals(6, origEdges.size)
        assertEquals(4.0, origEdges[0], 1e-9)
        assertEquals(2.0, origEdges[1], 1e-9)

        val fanDiags = ArProjectionMath.computeFanDiagonalLengths2D(lShape)
        assertEquals(3, fanDiags.size)
        assertEquals(kotlin.math.hypot(4.0, 2.0), fanDiags[0], 1e-9)

        // Correct wall #1 (index 1: (4,0)->(4,2)) from 2.0 m to 2.4 m; only vertex #2 moves
        val (adjusted, err) = ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 1, newLengthM = 2.4)
        assertNull(err)
        assertNotNull(adjusted)
        val nextEdges = ArProjectionMath.computeEdgeLengths2D(adjusted!!)
        assertEquals(2.4, nextEdges[1], 1e-9)
        // Original list must stay untouched
        assertEquals(2.0, lShape[2].y, 1e-9)
        // Walls not incident to vertex #2 stay identical
        assertEquals(origEdges[0], nextEdges[0], 1e-9)
        assertEquals(origEdges[3], nextEdges[3], 1e-9)
        assertEquals(origEdges[4], nextEdges[4], 1e-9)
        assertEquals(origEdges[5], nextEdges[5], 1e-9)

        // Wrap-around correction on closing wall #5 ((0,3.5)->(0,0)) moves vertex #0 cleanly
        val (adjClose, errClose) = ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 5, newLengthM = 3.8)
        assertNull(errClose)
        assertNotNull(adjClose)
        assertEquals(3.8, ArProjectionMath.computeEdgeLengths2D(adjClose!!)[5], 1e-9)

        // Self-intersection rejection: pushing wall #2 ((4,2)->(2,2)) to 5.0 m crosses wall #5
        val (badCross, errCross) = ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 2, newLengthM = 5.0)
        assertNull(badCross)
        assertNotNull(errCross)

        // Invalid lengths & boundary checks rejected
        assertNull(ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 0, newLengthM = 0.0).first)
        assertNull(ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 0, newLengthM = 0.04).first)
        assertNull(ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 0, newLengthM = 500.1).first)
        assertNull(ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 0, newLengthM = Double.NaN).first)
        assertNull(ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 0, newLengthM = Double.POSITIVE_INFINITY).first)
        assertNull(ArProjectionMath.adjustWallLength2D(lShape, wallIndex = 9, newLengthM = 2.0).first)
        assertNull(ArProjectionMath.adjustWallLength2D(lShape.take(2), wallIndex = 0, newLengthM = 2.0).first)

        // Zero-length edge, degenerate collinear area, and NaN untouched vertex rejected
        val zeroEdge = listOf(Point2D(0.0, 0.0), Point2D(0.0, 0.0), Point2D(2.0, 2.0))
        assertNull(ArProjectionMath.adjustWallLength2D(zeroEdge, wallIndex = 0, newLengthM = 2.0).first)
        val nanVert = listOf(Point2D(0.0, 0.0), Point2D(2.0, 0.0), Point2D(Double.NaN, 2.0))
        assertNull(ArProjectionMath.adjustWallLength2D(nanVert, wallIndex = 0, newLengthM = 3.0).first)
        val thinTri = listOf(Point2D(0.0, 0.0), Point2D(2.0, 0.0), Point2D(4.0, 1e-6))
        assertNull(ArProjectionMath.adjustWallLength2D(thinTri, wallIndex = 0, newLengthM = 2.0).first)
    }
}
