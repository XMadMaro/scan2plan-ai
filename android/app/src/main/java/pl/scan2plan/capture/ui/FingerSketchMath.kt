package pl.scan2plan.capture.ui

import pl.scan2plan.capture.ar.ArProjectionMath
import pl.scan2plan.capture.model.DiagonalMeasurement
import pl.scan2plan.capture.model.Point2D
import kotlin.math.abs

/**
 * Pure Kotlin helpers for 2D point-by-point finger sketching + Parkside triangulation input.
 * The drawn outline is topology-only (zero fabricated dimensions); real lengths come from user input.
 */
object FingerSketchMath {
    const val MIN_POLYGON_CORNERS: Int = 3
    const val MAX_POLYGON_CORNERS: Int = 40

    /**
     * Fan triangulation diagonals anchored at vertex 0 required to determine an n-gon (`n >= 3`).
     * - 3 corners: none
     * - 4 corners: `0-2`
     * - 5 corners: `0-2`, `0-3`
     */
    fun requiredFanDiagonals(vertexCount: Int): List<Pair<Int, Int>> {
        if (vertexCount < 4) return emptyList()
        return (2 until vertexCount - 1).map { k -> 0 to k }
    }

    /**
     * Resizes per-wall and per-diagonal raw string slots cleanly to `targetVertices` (`3..40`),
     * preserving existing user inputs and filling any newly added slots with empty strings `""`.
     */
    fun resizeTriangulationSlots(
        currentSides: List<String>,
        currentDiags: List<String>,
        targetVertices: Int,
    ): Pair<List<String>, List<String>> {
        val n = targetVertices.coerceIn(MIN_POLYGON_CORNERS, MAX_POLYGON_CORNERS)
        val nextSides = List(n) { idx -> currentSides.getOrElse(idx) { "" } }
        val diagCount = requiredFanDiagonals(n).size
        val nextDiags = List(diagCount) { idx -> currentDiags.getOrElse(idx) { "" } }
        return nextSides to nextDiags
    }

    /** Combines fan diagonal slots (skipping blank entries) with optional extra control diagonals. */
    fun combineDiagonalsRaw(
        requiredDiags: List<Pair<Int, Int>>,
        diagSlots: List<String>,
        extraDiagsRaw: String,
    ): String {
        val parts = mutableListOf<String>()
        requiredDiags.forEachIndexed { idx, (a, b) ->
            val v = diagSlots.getOrElse(idx) { "" }.trim()
            if (v.isNotEmpty()) {
                parts.add("$a-$b:$v")
            }
        }
        val extra = extraDiagsRaw.trim()
        if (extra.isNotEmpty()) {
            parts.add(extra)
        }
        return parts.joinToString("; ")
    }

    /** Formats side lengths as Polish semicolon-separated raw string matching `RoomDraft.sidesRaw`. */
    fun formatSideLengthsRaw(sidesRaw: List<String>): String =
        sidesRaw.joinToString("; ") { it.trim() }

    /** Formats fan diagonals as `0-2:5,52; 0-3:4,10` matching `CaptureInputParser.parseDiagonals`. */
    fun formatDiagonalsRaw(diags: List<Pair<Int, Int>>, raws: List<String>): String =
        diags.indices.joinToString("; ") { idx ->
            val (a, b) = diags[idx]
            "$a-$b:${raws[idx].trim()}"
        }

    /** Returns true if a tapped 2D canvas point is close enough to close the polygon back to vertex 0. */
    fun isCloseToFirstCorner(pts: List<Point2D>, candidate: Point2D, snapDistPx: Double): Boolean {
        if (pts.size < 3) return false
        val dx = candidate.x - pts[0].x
        val dy = candidate.y - pts[0].y
        return dx * dx + dy * dy <= snapDistPx * snapDistPx
    }

    /**
     * Validates triangle inequality for every triangle `(0, k-1, k)` in the fan anchored at vertex 0.
     * Returns a Polish error message on violation or `null` when physically possible.
     */
    fun validateFanTriangles(
        sides: List<Double>,
        diagonals: List<DiagonalMeasurement>,
        tolM: Double = 1e-3,
    ): String? {
        val n = sides.size
        if (n < 3) return "Wymagane są co najmniej 3 boki."
        if (sides.any { !it.isFinite() || it <= 0.0 }) return "Wszystkie boki muszą być dodatnie."

        val diagMap = mutableMapOf<Pair<Int, Int>, Double>()
        for (d in diagonals) {
            if (!d.lengthM.isFinite() || d.lengthM <= 0.0) {
                return "Przekątna ${d.fromVertexIndex}-${d.toVertexIndex} musi być dodatnia."
            }
            val key = if (d.fromVertexIndex < d.toVertexIndex) {
                d.fromVertexIndex to d.toVertexIndex
            } else {
                d.toVertexIndex to d.fromVertexIndex
            }
            diagMap[key] = d.lengthM
        }

        for (k in 2 until n) {
            val a = if (k == 2) sides[0] else (diagMap[0 to (k - 1)] ?: return "Brakuje przekątnej 0-${k - 1}.")
            val b = sides[k - 1]
            val c = if (k == n - 1) sides[n - 1] else (diagMap[0 to k] ?: return "Brakuje przekątnej 0-$k.")

            if (a + b <= c + tolM || a + c <= b + tolM || b + c <= a + tolM) {
                val labelA = if (k == 2) "bok #0" else "przekątna 0-${k - 1}"
                val labelB = "bok #${k - 1}"
                val labelC = if (k == n - 1) "bok #${n - 1}" else "przekątna 0-$k"
                return "Niemożliwy trójkąt ($labelA, $labelB, $labelC) — sprawdź odczyty z dalmierza."
            }
        }
        return null
    }

    fun hasSelfIntersection(pts: List<Point2D>): Boolean = ArProjectionMath.hasSelfIntersection2D(pts)

    /** Removes degenerate near-duplicate consecutive corner tap (within `minDistPx`). */
    fun isTooCloseToLast(pts: List<Point2D>, candidate: Point2D, minDistPx: Double): Boolean {
        val last = pts.lastOrNull() ?: return false
        val dx = candidate.x - last.x
        val dy = candidate.y - last.y
        return abs(dx) < minDistPx && abs(dy) < minDistPx && (dx * dx + dy * dy) < minDistPx * minDistPx
    }
}
