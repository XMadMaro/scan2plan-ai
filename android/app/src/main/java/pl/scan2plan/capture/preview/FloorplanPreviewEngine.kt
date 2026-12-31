package pl.scan2plan.capture.preview

import pl.scan2plan.capture.model.OpeningKind
import pl.scan2plan.capture.model.Point2D
import pl.scan2plan.capture.model.RoomMode
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Pure Kotlin 2D visual sketch engine for the Android field UI.
 * DISCLAIMER: Visual preview ONLY — deterministic final geometry & validation always run in Python on PC.
 */

data class PreviewOpeningSpec(
    val openingId: String,
    val kind: OpeningKind,
    val segmentIndex: Int,
    val distanceFromStartM: Double,
    val widthM: Double,
)

data class PreviewOpeningGeom(
    val openingId: String,
    val kind: OpeningKind,
    val start: Point2D,
    val end: Point2D,
)

data class PreviewRoomSpec(
    val roomId: String,
    val roomName: String,
    val mode: RoomMode,
    val widthM: Double? = null,
    val lengthM: Double? = null,
    val sideLengthsM: List<Double> = emptyList(),
    val diagonals: List<Triple<Int, Int, Double>> = emptyList(),
    val cornersM: List<Point2D> = emptyList(),
    val openings: List<PreviewOpeningSpec> = emptyList(),
)

data class PreviewLinkSpec(
    val linkId: String,
    val fromRoomId: String,
    val fromSegmentIndex: Int,
    val toRoomId: String,
    val toSegmentIndex: Int,
    val offsetAlongM: Double = 0.0,
    val wallThicknessM: Double? = null,
)

data class PreviewSegment(
    val roomId: String,
    val index: Int,
    val p0: Point2D,
    val p1: Point2D,
    val lengthM: Double,
    val mid: Point2D,
    val outwardNormal: Point2D,
)

data class PreviewRoomGeometry(
    val roomId: String,
    val roomName: String,
    val mode: RoomMode,
    val polygon: List<Point2D>,
    val segments: List<PreviewSegment>,
    val openings: List<PreviewOpeningGeom>,
    val diagonals: List<Pair<Point2D, Point2D>>,
    val centroid: Point2D,
    val areaM2: Double,
    val disconnected: Boolean,
    val isUnverifiedAr: Boolean,
)

data class PreviewStitchHighlight(
    val linkId: String,
    val fromMid: Point2D,
    val toMid: Point2D,
    val wallThicknessM: Double?,
    val missingThickness: Boolean,
)

data class FloorplanPreviewScene(
    val rooms: List<PreviewRoomGeometry>,
    val stitchHighlights: List<PreviewStitchHighlight>,
    val sharedSegmentKeys: Set<Pair<String, Int>> = emptySet(),
    val minX: Double,
    val maxX: Double,
    val minY: Double,
    val maxY: Double,
    val totalAreaM2: Double,
    val warningsPl: List<String>,
)

data class WallHit(val roomId: String, val segmentIndex: Int, val distanceM: Double)

object FloorplanPreviewEngine {

    private fun signedArea(pts: List<Point2D>): Double {
        if (pts.size < 3) return 0.0
        var sum = 0.0
        for (i in pts.indices) {
            val a = pts[i]
            val b = pts[(i + 1) % pts.size]
            sum += a.x * b.y - b.x * a.y
        }
        return 0.5 * sum
    }

    private fun applySe2(pt: Point2D, thetaRad: Double, tx: Double, ty: Double): Point2D {
        val c = cos(thetaRad)
        val s = sin(thetaRad)
        return Point2D(pt.x * c - pt.y * s + tx, pt.x * s + pt.y * c + ty)
    }

    /**
     * Reconstruct local fan-triangulated polygon from side lengths + diagonals anchored at vertex 0.
     * Falls back cleanly to null if measurements are incomplete or violate triangle inequality.
     */
    private fun reconstructTriangulated(
        sides: List<Double>,
        diagonals: List<Triple<Int, Int, Double>>,
    ): Pair<List<Point2D>, List<Pair<Int, Int>>>? {
        val n = sides.size
        if (n < 3 || sides.any { !it.isFinite() || it <= 1e-4 }) return null
        val diagMap = mutableMapOf<Pair<Int, Int>, Double>()
        for ((a, b, len) in diagonals) {
            if (len.isFinite() && len > 1e-4 && a in 0 until n && b in 0 until n && a != b) {
                val key = if (a < b) a to b else b to a
                diagMap[key] = len
            }
        }
        val pts = mutableListOf(Point2D(0.0, 0.0), Point2D(sides[0], 0.0))
        val usedDiags = mutableListOf<Pair<Int, Int>>()

        for (k in 2 until n) {
            val r0 = if (k == n - 1) {
                sides[n - 1]
            } else {
                diagMap[0 to k] ?: return null
            }
            if (k < n - 1) usedDiags.add(0 to k)
            val rk = sides[k - 1]
            val prev = pts[k - 1]
            val d = hypot(prev.x, prev.y)
            if (d <= 1e-6) return null
            if (d + r0 < rk - 1e-3 || abs(d - r0) > rk + 1e-3) return null
            val cosA = ((d * d + r0 * r0 - rk * rk) / (2.0 * d * r0)).coerceIn(-1.0, 1.0)
            val sinSq = (1.0 - cosA * cosA).coerceAtLeast(0.0)
            val baseAngle = atan2(prev.y, prev.x)
            val angle = baseAngle + atan2(sqrt(sinSq), cosA)
            pts.add(Point2D(r0 * cos(angle), r0 * sin(angle)))
        }
        for ((a, b, _) in diagonals) {
            val pair = if (a < b) a to b else b to a
            if (pair.first in 0 until n && pair.second in 0 until n && pair !in usedDiags) {
                usedDiags.add(pair)
            }
        }
        return pts to usedDiags
    }

    private fun localPolygon(spec: PreviewRoomSpec): Pair<List<Point2D>, List<Pair<Int, Int>>>? {
        return when (spec.mode) {
            RoomMode.RECTANGLE -> {
                val w = spec.widthM ?: return null
                val l = spec.lengthM ?: return null
                if (!w.isFinite() || !l.isFinite() || w <= 0.0 || l <= 0.0) return null
                listOf(
                    Point2D(0.0, 0.0),
                    Point2D(w, 0.0),
                    Point2D(w, l),
                    Point2D(0.0, l),
                ) to emptyList()
            }

            RoomMode.TRIANGULATION -> reconstructTriangulated(spec.sideLengthsM, spec.diagonals)

            RoomMode.ARCORE_CORNERS -> {
                if (spec.cornersM.size < 3) return null
                if (spec.cornersM.any { !it.x.isFinite() || !it.y.isFinite() }) return null
                if (abs(signedArea(spec.cornersM)) <= 1e-6) return null
                spec.cornersM to emptyList()
            }
        }
    }

    private data class SegFrame(
        val p0: Point2D,
        val p1: Point2D,
        val ux: Double,
        val uy: Double,
        val nxOut: Double,
        val nyOut: Double,
        val len: Double,
    )

    private fun segmentFrame(pts: List<Point2D>, idx: Int): SegFrame? {
        if (idx !in pts.indices) return null
        val p0 = pts[idx]
        val p1 = pts[(idx + 1) % pts.size]
        val dx = p1.x - p0.x
        val dy = p1.y - p0.y
        val len = hypot(dx, dy)
        if (len <= 1e-6) return null
        val ux = dx / len
        val uy = dy / len
        val ccw = signedArea(pts) >= 0.0
        val nx = if (ccw) uy else -uy
        val ny = if (ccw) -ux else ux
        return SegFrame(p0, p1, ux, uy, nx, ny, len)
    }

    private fun computeSe2(
        srcWorld: List<Point2D>,
        dstLocal: List<Point2D>,
        link: PreviewLinkSpec,
        reverse: Boolean,
    ): Triple<Double, Double, Double>? {
        val srcIdx = if (reverse) link.toSegmentIndex else link.fromSegmentIndex
        val dstIdx = if (reverse) link.fromSegmentIndex else link.toSegmentIndex
        val sf = segmentFrame(srcWorld, srcIdx) ?: return null
        val df = segmentFrame(dstLocal, dstIdx) ?: return null
        val gap = link.wallThicknessM?.takeIf { it.isFinite() && it > 0.0 } ?: 0.0

        val sameOrient = (signedArea(srcWorld) >= 0.0) == (signedArea(dstLocal) >= 0.0)
        val theta: Double
        val expD0: Point2D
        if (sameOrient) {
            theta = atan2(-sf.uy, -sf.ux) - atan2(df.uy, df.ux)
            val effOff = if (reverse) link.offsetAlongM + sf.len - df.len else link.offsetAlongM
            expD0 = Point2D(
                sf.p1.x + sf.nxOut * gap + (-sf.ux) * effOff,
                sf.p1.y + sf.nyOut * gap + (-sf.uy) * effOff,
            )
        } else {
            theta = atan2(sf.uy, sf.ux) - atan2(df.uy, df.ux)
            val sign = if (reverse) -1.0 else 1.0
            expD0 = Point2D(
                sf.p0.x + sf.nxOut * gap + sign * sf.ux * link.offsetAlongM,
                sf.p0.y + sf.nyOut * gap + sign * sf.uy * link.offsetAlongM,
            )
        }
        val rotD0 = applySe2(df.p0, theta, 0.0, 0.0)
        return Triple(theta, expD0.x - rotD0.x, expD0.y - rotD0.y)
    }

    fun buildScene(
        roomSpecs: List<PreviewRoomSpec>,
        links: List<PreviewLinkSpec>,
    ): FloorplanPreviewScene {
        val warnings = mutableListOf<String>()
        val localPolys = linkedMapOf<String, Pair<PreviewRoomSpec, Pair<List<Point2D>, List<Pair<Int, Int>>>>>()
        for (spec in roomSpecs) {
            if (spec.roomId in localPolys) {
                warnings.add("Zduplikowane ID pokoju '${spec.roomId}' — pominięto duplikat w podglądzie.")
                continue
            }
            val poly = localPolygon(spec)
            if (poly == null) {
                warnings.add("Niepełne wymiary pokoju '${spec.roomName}' — uzupełnij boki/przekątne.")
            } else {
                localPolys[spec.roomId] = spec to poly
            }
        }
        if (localPolys.isEmpty()) {
            return FloorplanPreviewScene(
                rooms = emptyList(),
                stitchHighlights = emptyList(),
                minX = 0.0,
                maxX = 4.0,
                minY = 0.0,
                maxY = 3.0,
                totalAreaM2 = 0.0,
                warningsPl = warnings,
            )
        }

        val adj = mutableMapOf<String, MutableList<Triple<String, PreviewLinkSpec, Boolean>>>()
        for (id in localPolys.keys) adj[id] = mutableListOf()
        for (lk in links) {
            if (lk.wallThicknessM == null) {
                warnings.add("Brak grubości ściany w '${lk.linkId}' (podgląd 0,0 m — wpisz przed importem na PC).")
            }
            if (lk.fromRoomId in localPolys && lk.toRoomId in localPolys && lk.fromRoomId != lk.toRoomId) {
                adj[lk.fromRoomId]?.add(Triple(lk.toRoomId, lk, false))
                adj[lk.toRoomId]?.add(Triple(lk.fromRoomId, lk, true))
            }
        }

        val placed = linkedMapOf<String, List<Point2D>>()
        val disconnectedIds = mutableSetOf<String>()
        val firstId = localPolys.keys.first()
        placed[firstId] = localPolys.getValue(firstId).second.first
        val queue = ArrayDeque<String>()
        queue.add(firstId)

        while (true) {
            while (queue.isNotEmpty()) {
                val curr = queue.removeFirst()
                val currPts = placed.getValue(curr)
                for ((nxt, lk, isRev) in adj[curr].orEmpty()) {
                    if (nxt in placed) continue
                    val nxtLocal = localPolys.getValue(nxt).second.first
                    val se2 = computeSe2(currPts, nxtLocal, lk, reverse = isRev) ?: continue
                    val (theta, tx, ty) = se2
                    placed[nxt] = nxtLocal.map { applySe2(it, theta, tx, ty) }
                    queue.add(nxt)
                }
            }
            val remaining = localPolys.keys.firstOrNull { it !in placed } ?: break
            disconnectedIds.add(remaining)
            val maxX = placed.values.flatten().maxOf { it.x }
            val nxtLocal = localPolys.getValue(remaining).second.first
            val minLocalX = nxtLocal.minOf { it.x }
            val tx = (maxX + 1.3) - minLocalX
            placed[remaining] = nxtLocal.map { Point2D(it.x + tx, it.y) }
            queue.add(remaining)
        }

        val outRooms = mutableListOf<PreviewRoomGeometry>()
        val segLookup = mutableMapOf<Pair<String, Int>, PreviewSegment>()
        for ((rid, entry) in localPolys) {
            val (spec, localPair) = entry
            val worldPts = placed.getValue(rid)
            val segs = worldPts.indices.map { i ->
                val f = segmentFrame(worldPts, i)!!
                val seg = PreviewSegment(
                    roomId = rid,
                    index = i,
                    p0 = f.p0,
                    p1 = f.p1,
                    lengthM = f.len,
                    mid = Point2D((f.p0.x + f.p1.x) * 0.5, (f.p0.y + f.p1.y) * 0.5),
                    outwardNormal = Point2D(f.nxOut, f.nyOut),
                )
                segLookup[rid to i] = seg
                seg
            }
            val diagLines = localPair.second.mapNotNull { (a, b) ->
                if (a in worldPts.indices && b in worldPts.indices) worldPts[a] to worldPts[b] else null
            }
            val opGeoms = spec.openings.mapNotNull { op ->
                val seg = segs.getOrNull(op.segmentIndex) ?: return@mapNotNull null
                if (seg.lengthM <= 1e-4 || !op.distanceFromStartM.isFinite() || !op.widthM.isFinite()) return@mapNotNull null
                if (op.distanceFromStartM < 0.0 || op.widthM <= 0.0 || op.distanceFromStartM + op.widthM > seg.lengthM + 1e-3) {
                    warnings.add("Otwór '${op.openingId}' w '${spec.roomName}' wykracza poza ścianę #${op.segmentIndex}.")
                }
                val t0 = (op.distanceFromStartM / seg.lengthM).coerceIn(0.0, 1.0)
                val t1 = ((op.distanceFromStartM + op.widthM) / seg.lengthM).coerceIn(0.0, 1.0)
                if (t1 <= t0 + 1e-4) return@mapNotNull null
                val dx = seg.p1.x - seg.p0.x
                val dy = seg.p1.y - seg.p0.y
                PreviewOpeningGeom(
                    openingId = op.openingId,
                    kind = op.kind,
                    start = Point2D(seg.p0.x + dx * t0, seg.p0.y + dy * t0),
                    end = Point2D(seg.p0.x + dx * t1, seg.p0.y + dy * t1),
                )
            }
            val cx = worldPts.sumOf { it.x } / worldPts.size
            val cy = worldPts.sumOf { it.y } / worldPts.size
            outRooms.add(
                PreviewRoomGeometry(
                    roomId = rid,
                    roomName = spec.roomName,
                    mode = spec.mode,
                    polygon = worldPts,
                    segments = segs,
                    openings = opGeoms,
                    diagonals = diagLines,
                    centroid = Point2D(cx, cy),
                    areaM2 = abs(signedArea(worldPts)),
                    disconnected = rid in disconnectedIds,
                    isUnverifiedAr = spec.mode == RoomMode.ARCORE_CORNERS,
                ),
            )
        }

        val sharedSegs = mutableSetOf<Pair<String, Int>>()
        val highlights = links.mapNotNull { lk ->
            val sA = segLookup[lk.fromRoomId to lk.fromSegmentIndex] ?: return@mapNotNull null
            val sB = segLookup[lk.toRoomId to lk.toSegmentIndex] ?: return@mapNotNull null
            sharedSegs.add(lk.fromRoomId to lk.fromSegmentIndex)
            sharedSegs.add(lk.toRoomId to lk.toSegmentIndex)
            PreviewStitchHighlight(
                linkId = lk.linkId,
                fromMid = sA.mid,
                toMid = sB.mid,
                wallThicknessM = lk.wallThicknessM,
                missingThickness = lk.wallThicknessM == null,
            )
        }

        val allPts = outRooms.flatMap { it.polygon }
        return FloorplanPreviewScene(
            rooms = outRooms,
            stitchHighlights = highlights,
            sharedSegmentKeys = sharedSegs,
            minX = allPts.minOf { it.x },
            maxX = allPts.maxOf { it.x },
            minY = allPts.minOf { it.y },
            maxY = allPts.maxOf { it.y },
            totalAreaM2 = outRooms.sumOf { it.areaM2 },
            warningsPl = warnings,
        )
    }

    /** Find the nearest wall segment within `maxDistM` of tap coordinates `(wx, wy)` in meters. */
    fun findNearestWall(scene: FloorplanPreviewScene, wx: Double, wy: Double, maxDistM: Double): WallHit? {
        var best: WallHit? = null
        for (room in scene.rooms) {
            for (seg in room.segments) {
                val d = distPointToSegment(wx, wy, seg.p0, seg.p1)
                if (d <= maxDistM && (best == null || d < best.distanceM)) {
                    best = WallHit(room.roomId, seg.index, d)
                }
            }
        }
        return best
    }

    /** Point-in-polygon check (ray casting) so tapping inside a room selects that room cleanly. */
    fun findRoomContaining(scene: FloorplanPreviewScene, wx: Double, wy: Double): String? {
        for (room in scene.rooms) {
            val pts = room.polygon
            var inside = false
            var j = pts.lastIndex
            for (i in pts.indices) {
                val pi = pts[i]
                val pj = pts[j]
                val intersects = ((pi.y > wy) != (pj.y > wy)) &&
                    (wx < (pj.x - pi.x) * (wy - pi.y) / ((pj.y - pi.y).takeIf { abs(it) > 1e-12 } ?: 1e-12) + pi.x)
                if (intersects) inside = !inside
                j = i
            }
            if (inside) return room.roomId
        }
        return null
    }

    private fun distPointToSegment(px: Double, py: Double, a: Point2D, b: Point2D): Double {
        val dx = b.x - a.x
        val dy = b.y - a.y
        val lenSq = dx * dx + dy * dy
        if (lenSq <= 1e-12) return hypot(px - a.x, py - a.y)
        val t = (((px - a.x) * dx + (py - a.y) * dy) / lenSq).coerceIn(0.0, 1.0)
        return hypot(px - (a.x + t * dx), py - (a.y + t * dy))
    }
}
