package pl.scan2plan.capture.ar

import pl.scan2plan.capture.model.Point2D
import kotlin.math.abs
import kotlin.math.hypot

/**
 * Pure Kotlin 3D projection and geometry helpers for the optional ARCore wireframe overlay.
 * Coordinate convention: ARCore world space is right-handed Y-up (meters); floor vertices map
 * to Scan2Plan 2D `(x = world.x, y = -world.z)`.
 *
 * DISCLAIMER: ARCore points are ALWAYS tagged `source="arcore"` -> `UNVERIFIED` on PC.
 * Visual wireframe tick height (when ceiling is unmeasured) is NEVER persisted as `height_m`.
 */
data class Point3D(val x: Double, val y: Double, val z: Double)

data class ScreenPoint(val x: Float, val y: Float)

data class ProjectedSegment(val a: ScreenPoint, val b: ScreenPoint)

object ArProjectionMath {
    const val UNMEASURED_VISUAL_TICK_M: Double = 0.35
    const val DEFAULT_SNAP_RADIUS_M: Double = 0.25
    const val MIN_CEILING_HEIGHT_M: Double = 1.2
    const val MAX_CEILING_HEIGHT_M: Double = 12.0
    const val MAX_CEILING_RAY_MISS_M: Double = 0.9
    const val FLOOR_Y_STRICT_TOL_M: Double = 0.08
    const val FLOOR_Y_INITIAL_TOL_M: Double = 0.30
    const val MIN_WALL_LENGTH_M: Double = 0.05
    const val MAX_WALL_LENGTH_M: Double = 500.0

    /** Column-major OpenGL 4x4 matrix multiplication: returns `a * b`. */
    fun multiplyMat4(a: FloatArray, b: FloatArray): FloatArray {
        require(a.size == 16 && b.size == 16) { "Expected 4x4 column-major matrices." }
        val out = FloatArray(16)
        for (col in 0..3) {
            val b0 = b[col * 4]
            val b1 = b[col * 4 + 1]
            val b2 = b[col * 4 + 2]
            val b3 = b[col * 4 + 3]
            for (row in 0..3) {
                out[col * 4 + row] =
                    a[row] * b0 +
                    a[4 + row] * b1 +
                    a[8 + row] * b2 +
                    a[12 + row] * b3
            }
        }
        return out
    }

    private fun toClip(p: Point3D, vp: FloatArray): FloatArray {
        val x = p.x.toFloat()
        val y = p.y.toFloat()
        val z = p.z.toFloat()
        return floatArrayOf(
            vp[0] * x + vp[4] * y + vp[8] * z + vp[12],
            vp[1] * x + vp[5] * y + vp[9] * z + vp[13],
            vp[2] * x + vp[6] * y + vp[10] * z + vp[14],
            vp[3] * x + vp[7] * y + vp[11] * z + vp[15],
        )
    }

    private fun clipToScreen(c: FloatArray, viewW: Float, viewH: Float): ScreenPoint? {
        val w = c[3]
        if (!w.isFinite() || w <= 1e-5f) return null
        val ndcX = c[0] / w
        val ndcY = c[1] / w
        if (!ndcX.isFinite() || !ndcY.isFinite()) return null
        val sx = (ndcX + 1f) * 0.5f * viewW
        val sy = (1f - ndcY) * 0.5f * viewH
        if (!sx.isFinite() || !sy.isFinite()) return null
        return ScreenPoint(sx, sy)
    }

    /** Projects a single 3D world point to screen pixels, rejecting points behind near plane. */
    fun projectPoint(
        p: Point3D,
        vp: FloatArray,
        viewW: Float,
        viewH: Float,
        nearClipW: Float = 0.05f,
    ): ScreenPoint? {
        if (vp.size != 16 || !viewW.isFinite() || !viewH.isFinite() || viewW <= 0f || viewH <= 0f) return null
        val c = toClip(p, vp)
        if (c.any { !it.isFinite() } || c[3] <= nearClipW) return null
        return clipToScreen(c, viewW, viewH)
    }

    /**
     * Projects a 3D line segment with exact clip-space near-plane clipping (`w >= nearClipW`)
     * so wall/floor edges passing behind the camera never invert across the viewport.
     */
    fun projectSegmentClipped(
        a: Point3D,
        b: Point3D,
        vp: FloatArray,
        viewW: Float,
        viewH: Float,
        nearClipW: Float = 0.05f,
    ): ProjectedSegment? {
        if (vp.size != 16 || !viewW.isFinite() || !viewH.isFinite() || viewW <= 0f || viewH <= 0f) return null
        val ca = toClip(a, vp)
        val cb = toClip(b, vp)
        if (ca.any { !it.isFinite() } || cb.any { !it.isFinite() }) return null

        val aIn = ca[3] >= nearClipW
        val bIn = cb[3] >= nearClipW
        if (!aIn && !bIn) return null

        var p0 = ca
        var p1 = cb
        if (!aIn || !bIn) {
            val dw = cb[3] - ca[3]
            if (abs(dw) < 1e-6f) return null
            val t = (nearClipW - ca[3]) / dw
            val clipped = floatArrayOf(
                ca[0] + t * (cb[0] - ca[0]),
                ca[1] + t * (cb[1] - ca[1]),
                ca[2] + t * (cb[2] - ca[2]),
                nearClipW,
            )
            if (!aIn) p0 = clipped else p1 = clipped
        }

        val sa = clipToScreen(p0, viewW, viewH) ?: return null
        val sb = clipToScreen(p1, viewW, viewH) ?: return null
        return ProjectedSegment(sa, sb)
    }

    /**
     * Intersects a 3D ray `origin + t * unitDir` (`t > 0`) with a horizontal floor plane `y = planeY`.
     * Normalizes `rayDir` so `t` and tilt thresholds are always scale-independent (meters / radians).
     * Requires the ray origin to lie above `planeY` and aim downward (`unitDir.y < -0.03`).
     */
    fun intersectRayWithHorizontalPlane(
        rayOrigin: Point3D,
        rayDir: Point3D,
        planeY: Double,
        minDistM: Double = 0.15,
        maxDistM: Double = 20.0,
    ): Point3D? {
        if (!planeY.isFinite() || !rayOrigin.y.isFinite() || !rayDir.x.isFinite() || !rayDir.y.isFinite() || !rayDir.z.isFinite()) {
            return null
        }
        val len = kotlin.math.sqrt(rayDir.x * rayDir.x + rayDir.y * rayDir.y + rayDir.z * rayDir.z)
        if (!len.isFinite() || len < 1e-6) return null
        val ux = rayDir.x / len
        val uy = rayDir.y / len
        val uz = rayDir.z / len
        // Camera must be above floor plane and aiming downward (>= ~1.7 deg below horizon)
        if (rayOrigin.y <= planeY + 0.05 || uy >= -0.03) return null
        val t = (planeY - rayOrigin.y) / uy
        if (!t.isFinite() || t <= 0.05) return null
        val hitX = rayOrigin.x + t * ux
        val hitZ = rayOrigin.z + t * uz
        if (!hitX.isFinite() || !hitZ.isFinite()) return null
        val horizDist = hypot(hitX - rayOrigin.x, hitZ - rayOrigin.z)
        if (!horizDist.isFinite() || horizDist < minDistM || horizDist > maxDistM) return null
        return Point3D(hitX, planeY, hitZ)
    }

    /** Inverts a column-major 4x4 matrix; returns null if singular. */
    fun invertMat4(m: FloatArray): FloatArray? {
        if (m.size != 16 || m.any { !it.isFinite() }) return null
        val inv = FloatArray(16)
        inv[0] = m[5] * m[10] * m[15] - m[5] * m[11] * m[14] - m[9] * m[6] * m[15] + m[9] * m[7] * m[14] + m[13] * m[6] * m[11] - m[13] * m[7] * m[10]
        inv[4] = -m[4] * m[10] * m[15] + m[4] * m[11] * m[14] + m[8] * m[6] * m[15] - m[8] * m[7] * m[14] - m[12] * m[6] * m[11] + m[12] * m[7] * m[10]
        inv[8] = m[4] * m[9] * m[15] - m[4] * m[11] * m[13] - m[8] * m[5] * m[15] + m[8] * m[7] * m[13] + m[12] * m[5] * m[11] - m[12] * m[7] * m[9]
        inv[12] = -m[4] * m[9] * m[14] + m[4] * m[10] * m[13] + m[8] * m[5] * m[14] - m[8] * m[6] * m[13] - m[12] * m[5] * m[10] + m[12] * m[6] * m[9]
        inv[1] = -m[1] * m[10] * m[15] + m[1] * m[11] * m[14] + m[9] * m[2] * m[15] - m[9] * m[3] * m[14] - m[13] * m[2] * m[11] + m[13] * m[3] * m[10]
        inv[5] = m[0] * m[10] * m[15] - m[0] * m[11] * m[14] - m[8] * m[2] * m[15] + m[8] * m[3] * m[14] + m[12] * m[2] * m[11] - m[12] * m[3] * m[10]
        inv[9] = -m[0] * m[9] * m[15] + m[0] * m[11] * m[13] + m[8] * m[1] * m[15] - m[8] * m[3] * m[13] - m[12] * m[1] * m[11] + m[12] * m[3] * m[9]
        inv[13] = m[0] * m[9] * m[14] - m[0] * m[10] * m[13] - m[8] * m[1] * m[14] + m[8] * m[2] * m[13] + m[12] * m[1] * m[10] - m[12] * m[2] * m[9]
        inv[2] = m[1] * m[6] * m[15] - m[1] * m[7] * m[14] - m[5] * m[2] * m[15] + m[5] * m[3] * m[14] + m[13] * m[2] * m[7] - m[13] * m[3] * m[6]
        inv[6] = -m[0] * m[6] * m[15] + m[0] * m[7] * m[14] + m[4] * m[2] * m[15] - m[4] * m[3] * m[14] - m[12] * m[2] * m[7] + m[12] * m[3] * m[6]
        inv[10] = m[0] * m[5] * m[15] - m[0] * m[7] * m[13] - m[4] * m[1] * m[15] + m[4] * m[3] * m[13] + m[12] * m[1] * m[7] - m[12] * m[3] * m[5]
        inv[14] = -m[0] * m[5] * m[14] + m[0] * m[6] * m[13] + m[4] * m[1] * m[14] - m[4] * m[2] * m[13] - m[12] * m[1] * m[6] + m[12] * m[2] * m[5]
        inv[3] = -m[1] * m[6] * m[11] + m[1] * m[7] * m[10] + m[5] * m[2] * m[11] - m[5] * m[3] * m[10] - m[9] * m[2] * m[7] + m[9] * m[3] * m[6]
        inv[7] = m[0] * m[6] * m[11] - m[0] * m[7] * m[10] - m[4] * m[2] * m[11] + m[4] * m[3] * m[10] + m[8] * m[2] * m[7] - m[8] * m[3] * m[6]
        inv[11] = -m[0] * m[5] * m[11] + m[0] * m[7] * m[9] + m[4] * m[1] * m[11] - m[4] * m[3] * m[9] - m[8] * m[1] * m[7] + m[8] * m[3] * m[5]
        inv[15] = m[0] * m[5] * m[10] - m[0] * m[6] * m[9] - m[4] * m[1] * m[10] + m[4] * m[2] * m[9] + m[8] * m[1] * m[6] - m[8] * m[2] * m[5]
        val det = m[0] * inv[0] + m[1] * inv[4] + m[2] * inv[8] + m[3] * inv[12]
        if (!det.isFinite() || abs(det) < 1e-8f) return null
        val invDet = 1f / det
        for (i in 0..15) inv[i] *= invDet
        return if (inv.any { !it.isFinite() }) null else inv
    }

    /** Unprojects a screen pixel `(sx, sy)` into a world-space ray `(origin, direction)` via `invVp`. */
    fun screenPointToWorldRay(
        sx: Float,
        sy: Float,
        viewW: Float,
        viewH: Float,
        vp: FloatArray,
    ): Pair<Point3D, Point3D>? {
        if (!viewW.isFinite() || !viewH.isFinite() || viewW <= 0f || viewH <= 0f) return null
        val inv = invertMat4(vp) ?: return null
        val ndcX = (2f * sx / viewW) - 1f
        val ndcY = 1f - (2f * sy / viewH)

        fun unproj(zNdc: Float): Point3D? {
            val x = inv[0] * ndcX + inv[4] * ndcY + inv[8] * zNdc + inv[12]
            val y = inv[1] * ndcX + inv[5] * ndcY + inv[9] * zNdc + inv[13]
            val z = inv[2] * ndcX + inv[6] * ndcY + inv[10] * zNdc + inv[14]
            val w = inv[3] * ndcX + inv[7] * ndcY + inv[11] * zNdc + inv[15]
            if (!w.isFinite() || abs(w) < 1e-6f) return null
            val px = (x / w).toDouble()
            val py = (y / w).toDouble()
            val pz = (z / w).toDouble()
            return if (px.isFinite() && py.isFinite() && pz.isFinite()) Point3D(px, py, pz) else null
        }

        val nearPt = unproj(-1f) ?: return null
        val farPt = unproj(1f) ?: return null
        val dx = farPt.x - nearPt.x
        val dy = farPt.y - nearPt.y
        val dz = farPt.z - nearPt.z
        val len = kotlin.math.sqrt(dx * dx + dy * dy + dz * dz)
        if (!len.isFinite() || len < 1e-6) return null
        return nearPt to Point3D(dx / len, dy / len, dz / len)
    }

    /**
     * Estimates floor elevation `y` from real ARCore 3D SLAM feature points when ARCore's strict
     * plane detector still reports 0 planes (e.g. dark smooth laminate / dim hallways).
     * Filters points in `[cameraY - 2.30, cameraY - 0.45]`, bins into `binSizeM` slices, and selects
     * the LOWEST well-supported elevation cluster (avoids locking onto tables above the floor while
     * rejecting isolated outlier points below the floor).
     */
    fun estimateFloorYFromPointCloud(
        points: List<Point3D>,
        cameraY: Double,
        minInliers: Int = 12,
        binSizeM: Double = 0.03,
    ): Double? {
        if (!cameraY.isFinite() || abs(cameraY) > 1e4 || binSizeM <= 1e-4 || minInliers < 3) return null
        val minFloorY = cameraY - 2.30
        val maxFloorY = cameraY - 0.45
        val band = points.mapNotNull { p ->
            if (p.y.isFinite() && abs(p.y) < 1e4 && p.y in minFloorY..maxFloorY) p.y else null
        }
        if (band.size < minInliers) return null

        val bins = HashMap<Int, MutableList<Double>>()
        for (y in band) {
            val b = kotlin.math.floor(y / binSizeM).toInt()
            bins.getOrPut(b) { mutableListOf() }.add(y)
        }

        var maxSupport = 0
        val windowCounts = HashMap<Int, Int>()
        for (b in bins.keys) {
            val count = (bins[b - 1]?.size ?: 0) + (bins[b]?.size ?: 0) + (bins[b + 1]?.size ?: 0)
            windowCounts[b] = count
            if (count > maxSupport) maxSupport = count
        }
        if (maxSupport < minInliers) return null

        val minRequired = maxOf(minInliers, (maxSupport * 0.25).toInt())
        val lowestValidBin = windowCounts.entries
            .filter { it.value >= minRequired }
            .minByOrNull { it.key }
            ?.key ?: return null

        val inliers = ArrayList<Double>(windowCounts[lowestValidBin] ?: minInliers)
        bins[lowestValidBin - 1]?.let(inliers::addAll)
        bins[lowestValidBin]?.let(inliers::addAll)
        bins[lowestValidBin + 1]?.let(inliers::addAll)
        if (inliers.isEmpty()) return null
        inliers.sort()
        val mid = inliers.size / 2
        return if (inliers.size % 2 == 1) inliers[mid] else 0.5 * (inliers[mid - 1] + inliers[mid])
    }

    fun horizontalDistanceM(a: Point3D, b: Point3D): Double = hypot(b.x - a.x, b.z - a.z)

    fun toFloorPoint2D(p: Point3D): Point2D = Point2D(x = p.x, y = -p.z)

    fun isSnapToFirst(
        first: Point3D,
        candidate: Point3D,
        cornerCount: Int,
        snapRadiusM: Double = DEFAULT_SNAP_RADIUS_M,
    ): Boolean {
        if (cornerCount < 3) return false
        val d = horizontalDistanceM(first, candidate)
        return d.isFinite() && d <= snapRadiusM
    }

    /**
     * Estimates room height above a specific floor corner by finding the closest point between the
     * camera forward ray and the vertical axis passing through `(corner.x, *, corner.z)`.
     * Returns null if ray looks nearly straight up/down, misses horizontally, or falls outside bounds.
     */
    fun estimateCeilingHeightFromRay(
        corner: Point3D,
        rayOrigin: Point3D,
        rayDir: Point3D,
        minHeightM: Double = MIN_CEILING_HEIGHT_M,
        maxHeightM: Double = MAX_CEILING_HEIGHT_M,
        maxHorizMissM: Double = MAX_CEILING_RAY_MISS_M,
    ): Pair<Double, Double>? {
        val dirHorizSq = rayDir.x * rayDir.x + rayDir.z * rayDir.z
        if (!dirHorizSq.isFinite() || dirHorizSq < 1e-4) return null
        val vx = corner.x - rayOrigin.x
        val vz = corner.z - rayOrigin.z
        val t = (vx * rayDir.x + vz * rayDir.z) / dirHorizSq
        if (!t.isFinite() || t <= 0.1) return null

        val hitX = rayOrigin.x + t * rayDir.x
        val hitY = rayOrigin.y + t * rayDir.y
        val hitZ = rayOrigin.z + t * rayDir.z
        val horizMiss = hypot(hitX - corner.x, hitZ - corner.z)
        if (!horizMiss.isFinite() || horizMiss > maxHorizMissM) return null

        val heightM = hitY - corner.y
        if (!heightM.isFinite() || heightM < minHeightM || heightM > maxHeightM) return null
        return heightM to horizMiss
    }

    /** Finds the floor corner whose vertical axis passes closest to the camera center ray. */
    fun estimateBestCeilingHeight(
        corners: List<Point3D>,
        rayOrigin: Point3D,
        rayDir: Point3D,
        minHeightM: Double = MIN_CEILING_HEIGHT_M,
        maxHeightM: Double = MAX_CEILING_HEIGHT_M,
        maxHorizMissM: Double = MAX_CEILING_RAY_MISS_M,
    ): Pair<Int, Double>? {
        var bestIdx = -1
        var bestHeight = 0.0
        var bestMiss = Double.POSITIVE_INFINITY
        corners.forEachIndexed { idx, corner ->
            val res = estimateCeilingHeightFromRay(
                corner = corner,
                rayOrigin = rayOrigin,
                rayDir = rayDir,
                minHeightM = minHeightM,
                maxHeightM = maxHeightM,
                maxHorizMissM = maxHorizMissM,
            )
            if (res != null && res.second < bestMiss) {
                bestIdx = idx
                bestHeight = res.first
                bestMiss = res.second
            }
        }
        return if (bestIdx >= 0) bestIdx to bestHeight else null
    }

    fun polygonAreaM2(pts: List<Point2D>): Double {
        if (pts.size < 3) return 0.0
        var sum = 0.0
        for (i in pts.indices) {
            val a = pts[i]
            val b = pts[(i + 1) % pts.size]
            sum += a.x * b.y - b.x * a.y
        }
        return abs(0.5 * sum)
    }

    /** Returns edge lengths `#0..#(n-1)` for a closed 2D polygon (`n >= 3`). */
    fun computeEdgeLengths2D(pts: List<Point2D>): List<Double> {
        val n = pts.size
        if (n < 3) return emptyList()
        return List(n) { i ->
            val a = pts[i]
            val b = pts[(i + 1) % n]
            hypot(b.x - a.x, b.y - a.y)
        }
    }

    /** Returns fan diagonal lengths `(0-2, 0-3, ..., 0-(n-2))` for an n-gon (`n >= 4`). */
    fun computeFanDiagonalLengths2D(pts: List<Point2D>): List<Double> {
        val n = pts.size
        if (n < 4) return emptyList()
        val p0 = pts[0]
        return (2 until n - 1).map { k ->
            val pk = pts[k]
            hypot(pk.x - p0.x, pk.y - p0.y)
        }
    }

    /**
     * Pure helper for quick field correction of a single wall length on a saved ARCore polygon.
     * Moves only the end corner `(wallIndex + 1) % n` along the wall's unit direction vector so the
     * remaining `n - 2` walls stay untouched. Rejects invalid lengths, zero-length edges, degenerate
     * areas, and self-intersections without mutating `corners`.
     *
     * NOTE: Caller must keep `source="arcore"` (`UNVERIFIED`) until full Parkside triangulation.
     */
    fun adjustWallLength2D(
        corners: List<Point2D>,
        wallIndex: Int,
        newLengthM: Double,
    ): Pair<List<Point2D>?, String?> {
        val n = corners.size
        if (n < 3) return null to "Pokój wymaga co najmniej 3 narożników."
        if (wallIndex !in 0 until n) return null to "Nieprawidłowy numer ściany (#$wallIndex)."
        if (!newLengthM.isFinite() || newLengthM < MIN_WALL_LENGTH_M || newLengthM > MAX_WALL_LENGTH_M) {
            return null to "Długość ściany musi być w zakresie 0,05 – 500,00 m."
        }
        val a = corners[wallIndex]
        val endIdx = (wallIndex + 1) % n
        val b = corners[endIdx]
        val dx = b.x - a.x
        val dy = b.y - a.y
        val curLen = hypot(dx, dy)
        if (!curLen.isFinite() || curLen < 1e-4) {
            return null to "Nie można skorygować zerowej ściany (#$wallIndex)."
        }
        val scale = newLengthM / curLen
        val moved = Point2D(x = a.x + dx * scale, y = a.y + dy * scale)
        if (!moved.x.isFinite() || !moved.y.isFinite()) {
            return null to "Obliczone współrzędne są nieprawidłowe."
        }
        val next = corners.toMutableList()
        next[endIdx] = moved
        if (hasSelfIntersection2D(next)) {
            return null to "Nowa długość powoduje przecięcie ścian — sprawdź wynik lub cofnij."
        }
        val area = polygonAreaM2(next)
        if (!area.isFinite() || area <= 1e-4) {
            return null to "Nowa długość spłaszcza powierzchnię pokoju do zera."
        }
        return next.toList() to null
    }

    /**
     * Checks whether a closed 2D polygon has crossing non-adjacent edges.
     * Reuses strict cross-product orientation without assuming 90-degree corners.
     */
    fun hasSelfIntersection2D(pts: List<Point2D>): Boolean {
        val n = pts.size
        if (n < 4) return false
        for (i in 0 until n) {
            val a1 = pts[i]
            val a2 = pts[(i + 1) % n]
            for (j in i + 2 until n) {
                if (i == 0 && j == n - 1) continue
                val b1 = pts[j]
                val b2 = pts[(j + 1) % n]
                if (segmentsIntersect(a1, a2, b1, b2)) return true
            }
        }
        return false
    }

    private fun cross(o: Point2D, a: Point2D, b: Point2D): Double =
        (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x)

    private fun onSegment(a: Point2D, b: Point2D, p: Point2D, eps: Double = 1e-9): Boolean =
        p.x >= minOf(a.x, b.x) - eps && p.x <= maxOf(a.x, b.x) + eps &&
            p.y >= minOf(a.y, b.y) - eps && p.y <= maxOf(a.y, b.y) + eps

    private fun segmentsIntersect(a1: Point2D, a2: Point2D, b1: Point2D, b2: Point2D): Boolean {
        val d1 = cross(b1, b2, a1)
        val d2 = cross(b1, b2, a2)
        val d3 = cross(a1, a2, b1)
        val d4 = cross(a1, a2, b2)
        val eps = 1e-9
        if (((d1 > eps && d2 < -eps) || (d1 < -eps && d2 > eps)) &&
            ((d3 > eps && d4 < -eps) || (d3 < -eps && d4 > eps))
        ) {
            return true
        }
        if (abs(d1) <= eps && onSegment(b1, b2, a1)) return true
        if (abs(d2) <= eps && onSegment(b1, b2, a2)) return true
        if (abs(d3) <= eps && onSegment(a1, a2, b1)) return true
        if (abs(d4) <= eps && onSegment(a1, a2, b2)) return true
        return false
    }
}
