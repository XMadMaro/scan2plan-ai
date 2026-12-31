package pl.scan2plan.capture.ui

import android.graphics.Paint
import android.graphics.Typeface
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import pl.scan2plan.capture.model.OpeningKind
import pl.scan2plan.capture.model.Point2D
import pl.scan2plan.capture.preview.FloorplanPreviewEngine
import pl.scan2plan.capture.preview.FloorplanPreviewScene
import java.util.Locale
import kotlin.math.max
import kotlin.math.min

/**
 * Interactive 2D visual sketch Canvas for field measurements (Parkside / non-LiDAR).
 * Draws stitched rooms to scale with numbered walls (0, 1, 2, 3...), lengths in meters,
 * dashed diagonals for triangulated rooms, and amber callouts for missing wall thickness.
 */
@Composable
fun FloorplanSketchCanvas(
    scene: FloorplanPreviewScene,
    selectedRoomId: String?,
    selectedWall: Pair<String, Int>?,
    linkStartWall: Pair<String, Int>?,
    onWallTapped: (roomId: String, segmentIndex: Int) -> Unit,
    onRoomTapped: (roomId: String) -> Unit,
    showAllBadges: Boolean = false,
    onLoadSample: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val density = LocalDensity.current
    val plLocale = remember { Locale.forLanguageTag("pl-PL") }
    val hasMissingThickness = scene.stitchHighlights.any { it.missingThickness }

    val roomLabelPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(15, 23, 42)
            textSize = with(density) { 12.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }
    val areaLabelPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(51, 65, 85)
            textSize = with(density) { 10.dp.toPx() }
            textAlign = Paint.Align.CENTER
        }
    }
    val edgeBadgeTextPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.WHITE
            textSize = with(density) { 9.5.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }
    val edgeLenPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(30, 41, 59)
            textSize = with(density) { 9.5.dp.toPx() }
            textAlign = Paint.Align.CENTER
        }
    }
    val linkWarnPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(180, 83, 9)
            textSize = with(density) { 9.5.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }

    val linkOkPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(22, 101, 52)
            textSize = with(density) { 9.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }

    Box(
        modifier = modifier
            .fillMaxWidth()
            .height(236.dp)
            .background(Color(0xFFF8FAFC), RoundedCornerShape(10.dp))
            .border(1.dp, Color(0xFFCBD5E1), RoundedCornerShape(10.dp)),
    ) {
        if (scene.rooms.isEmpty()) {
            Column(
                modifier = Modifier.align(Alignment.Center).padding(16.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = "Wpisz szerokość i długość z dalmierza Parkside, aby zobaczyć szkic 2D.",
                    style = MaterialTheme.typography.bodySmall,
                    color = Color(0xFF64748B),
                )
                if (onLoadSample != null) {
                    OutlinedButton(onClick = onLoadSample) {
                        Text("Wstaw przykładowy szkic (podgląd)")
                    }
                }
            }
        } else {
            Canvas(
                modifier = Modifier
                    .fillMaxSize()
                    .pointerInput(scene) {
                        detectTapGestures { tap ->
                            val wPx = size.width.toFloat()
                            val hPx = size.height.toFloat()
                            val padTop = 44f * density.density
                            val padBottom = 36f * density.density
                            val padSide = 26f * density.density
                            val availW = max(wPx - padSide * 2f, 20f)
                            val availH = max(hPx - padTop - padBottom, 20f)
                            val spanX = max((scene.maxX - scene.minX).toFloat(), 0.5f)
                            val spanY = max((scene.maxY - scene.minY).toFloat(), 0.5f)
                            val scale = min(availW / spanX, availH / spanY)
                            val offsetX = padSide + (availW - spanX * scale) * 0.5f
                            val offsetY = padTop + (availH - spanY * scale) * 0.5f

                            val wx = scene.minX + (tap.x - offsetX) / scale
                            val wy = scene.maxY - (tap.y - offsetY) / scale
                            val hitTolM = ((22f * density.density) / scale).toDouble()

                            val wallHit = FloorplanPreviewEngine.findNearestWall(scene, wx, wy, hitTolM)
                            if (wallHit != null) {
                                onWallTapped(wallHit.roomId, wallHit.segmentIndex)
                            } else {
                                val roomId = FloorplanPreviewEngine.findRoomContaining(scene, wx, wy)
                                if (roomId != null) onRoomTapped(roomId)
                            }
                        }
                    },
            ) {
                val padTop = 44.dp.toPx()
                val padBottom = 36.dp.toPx()
                val padSide = 26.dp.toPx()
                val availW = max(size.width - padSide * 2f, 20f)
                val availH = max(size.height - padTop - padBottom, 20f)
                val spanX = max((scene.maxX - scene.minX).toFloat(), 0.5f)
                val spanY = max((scene.maxY - scene.minY).toFloat(), 0.5f)
                val scale = min(availW / spanX, availH / spanY)
                val offsetX = padSide + (availW - spanX * scale) * 0.5f
                val offsetY = padTop + (availH - spanY * scale) * 0.5f

                fun toPx(pt: Point2D): Offset = Offset(
                    x = offsetX + ((pt.x - scene.minX) * scale).toFloat(),
                    y = offsetY + ((scene.maxY - pt.y) * scale).toFloat(),
                )

                // Subtle bounded background grid (adapts step for large coordinates, max 80 lines/axis)
                var gridStep = 1.0
                val maxSpan = max(scene.maxX - scene.minX, scene.maxY - scene.minY).coerceAtLeast(1.0)
                while (maxSpan / gridStep > 40.0) {
                    gridStep *= 2.0
                }
                var gx = kotlin.math.floor(scene.minX / gridStep) * gridStep - gridStep
                var gxCount = 0
                while (gx <= scene.maxX + gridStep && gxCount < 80) {
                    val x = offsetX + ((gx - scene.minX) * scale).toFloat()
                    if (x in 0f..size.width) {
                        drawLine(Color(0xFFE2E8F0), Offset(x, 0f), Offset(x, size.height), strokeWidth = 1f)
                    }
                    gx += gridStep
                    gxCount += 1
                }
                var gy = kotlin.math.floor(scene.minY / gridStep) * gridStep - gridStep
                var gyCount = 0
                while (gy <= scene.maxY + gridStep && gyCount < 80) {
                    val y = offsetY + ((scene.maxY - gy) * scale).toFloat()
                    if (y in 0f..size.height) {
                        drawLine(Color(0xFFE2E8F0), Offset(0f, y), Offset(size.width, y), strokeWidth = 1f)
                    }
                    gy += gridStep
                    gyCount += 1
                }

                // Draw room polygons + diagonals + wall numbers + lengths
                for (room in scene.rooms) {
                    val isSelectedRoom = room.roomId == selectedRoomId
                    val path = Path()
                    room.polygon.forEachIndexed { idx, pt ->
                        val p = toPx(pt)
                        if (idx == 0) path.moveTo(p.x, p.y) else path.lineTo(p.x, p.y)
                    }
                    path.close()

                    val fillColor = when {
                        room.isUnverifiedAr -> Color(0xFFFEF3C7)
                        isSelectedRoom -> Color(0xFFDBEAFE)
                        else -> Color(0xFFEFF6FF)
                    }
                    drawPath(path, color = fillColor)

                    // Triangulation diagonals (dashed teal)
                    for ((dA, dB) in room.diagonals) {
                        drawLine(
                            color = Color(0xFF0D9488),
                            start = toPx(dA),
                            end = toPx(dB),
                            strokeWidth = 1.5.dp.toPx(),
                            pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f), 0f),
                        )
                    }

                    // Individual walls so tapped / link-start wall stands out clearly
                    for (seg in room.segments) {
                        val key = room.roomId to seg.index
                        val isLinkStart = linkStartWall == key
                        val isWallSelected = selectedWall == key
                        val wallColor = when {
                            isLinkStart -> Color(0xFFEA580C)
                            isWallSelected -> Color(0xFF2563EB)
                            room.isUnverifiedAr -> Color(0xFFD97706)
                            isSelectedRoom -> Color(0xFF1E3A8A)
                            else -> Color(0xFF334155)
                        }
                        val wallStroke = when {
                            isLinkStart || isWallSelected -> 4.dp.toPx()
                            isSelectedRoom -> 2.4.dp.toPx()
                            else -> 1.8.dp.toPx()
                        }
                        val a = toPx(seg.p0)
                        val b = toPx(seg.p1)
                        drawLine(wallColor, a, b, strokeWidth = wallStroke, cap = StrokeCap.Round)

                        // Numbered wall badge (#0, #1, #2...) + lengths only where readable (avoid shared-wall overlap)
                        val mid = toPx(seg.mid)
                        val inX = (-seg.outwardNormal.x).toFloat()
                        val inY = (seg.outwardNormal.y).toFloat() // screen Y inverted
                        val showBadge = showAllBadges || isSelectedRoom || isWallSelected || isLinkStart
                        if (showBadge) {
                            val badgeR = if (showAllBadges && !isSelectedRoom) 7.dp.toPx() else 8.dp.toPx()
                            val bx = mid.x + inX * 12.5.dp.toPx()
                            val by = mid.y + inY * 12.5.dp.toPx()
                            val badgeBg = when {
                                isLinkStart -> Color(0xFFEA580C)
                                isWallSelected -> Color(0xFF2563EB)
                                else -> Color(0xFF475569)
                            }
                            drawCircle(badgeBg, radius = badgeR, center = Offset(bx, by))
                            drawContext.canvas.nativeCanvas.drawText(
                                "${seg.index}",
                                bx,
                                by + edgeBadgeTextPaint.textSize * 0.35f,
                                edgeBadgeTextPaint,
                            )
                        }
                        val isShared = key in scene.sharedSegmentKeys
                        if (isSelectedRoom && !showAllBadges) {
                            val lenText = String.format(plLocale, "%.2f", seg.lengthM)
                            if (isShared) {
                                // Place shared wall length inside selected room, opposite the top-shifted gr.?/cm pill
                                val signY = if (b.y >= a.y) 1f else -1f
                                val lx = mid.x + (b.x - a.x) * 0.28f * signY + inX * 15.dp.toPx()
                                val ly = mid.y + kotlin.math.abs(b.y - a.y) * 0.28f + inY * 14.dp.toPx()
                                drawContext.canvas.nativeCanvas.drawText(
                                    lenText,
                                    lx,
                                    ly + edgeLenPaint.textSize * 0.35f,
                                    edgeLenPaint,
                                )
                            } else {
                                val lx = mid.x + (-inX) * 11.dp.toPx()
                                val ly = mid.y + (-inY) * 11.dp.toPx()
                                drawContext.canvas.nativeCanvas.drawText(
                                    lenText,
                                    lx,
                                    ly + edgeLenPaint.textSize * 0.35f,
                                    edgeLenPaint,
                                )
                            }
                        }
                    }

                    // Room openings (doors, windows, passages) drawn directly on walls
                    for (op in room.openings) {
                        val a = toPx(op.start)
                        val b = toPx(op.end)
                        // Clear white wall break underneath symbol
                        drawLine(Color(0xFFF8FAFC), a, b, strokeWidth = 5.5.dp.toPx(), cap = StrokeCap.Butt)
                        when (op.kind) {
                            OpeningKind.DOOR -> {
                                drawLine(Color(0xFF16A34A), a, b, strokeWidth = 3.2.dp.toPx(), cap = StrokeCap.Round)
                            }

                            OpeningKind.WINDOW -> {
                                drawLine(Color(0xFF0284C7), a, b, strokeWidth = 4.dp.toPx(), cap = StrokeCap.Butt)
                                drawLine(Color.White, a, b, strokeWidth = 1.4.dp.toPx(), cap = StrokeCap.Butt)
                            }

                            OpeningKind.PASSAGE -> {
                                drawLine(
                                    Color(0xFF64748B),
                                    a,
                                    b,
                                    strokeWidth = 2.dp.toPx(),
                                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 6f), 0f),
                                )
                            }
                        }
                    }

                    // Room name + area at centroid
                    val c = toPx(room.centroid)
                    drawContext.canvas.nativeCanvas.drawText(room.roomName, c.x, c.y - 2.dp.toPx(), roomLabelPaint)
                    val areaStr = String.format(plLocale, "%.2f m²", room.areaM2)
                    drawContext.canvas.nativeCanvas.drawText(
                        areaStr,
                        c.x,
                        c.y + areaLabelPaint.textSize + 1.dp.toPx(),
                        areaLabelPaint,
                    )
                }

                // Stitch link highlights (crisp white-backed pill offset away from wall badges)
                for (hl in scene.stitchHighlights) {
                    val a = toPx(hl.fromMid)
                    val b = toPx(hl.toMid)
                    val mid = Offset((a.x + b.x) * 0.5f, (a.y + b.y) * 0.5f)
                    if (!hl.missingThickness) {
                        drawLine(Color(0xFF16A34A), a, b, strokeWidth = 3.dp.toPx(), cap = StrokeCap.Round)
                    }
                    val pillText = if (hl.missingThickness) {
                        "gr.?"
                    } else {
                        String.format(plLocale, "%.0f cm", (hl.wallThicknessM ?: 0.0) * 100.0)
                    }
                    val pillW = if (hl.missingThickness) 28.dp.toPx() else 36.dp.toPx()
                    val pillH = 15.dp.toPx()
                    val pillCenterY = mid.y - 18.dp.toPx()
                    val topLeft = Offset(mid.x - pillW * 0.5f, pillCenterY - pillH * 0.5f)
                    drawRoundRect(
                        color = if (hl.missingThickness) Color(0xFFFEF3C7) else Color(0xFFDCFCE7),
                        topLeft = topLeft,
                        size = Size(pillW, pillH),
                        cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                    )
                    drawRoundRect(
                        color = if (hl.missingThickness) Color(0xFFF59E0B) else Color(0xFF16A34A),
                        topLeft = topLeft,
                        size = Size(pillW, pillH),
                        cornerRadius = CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                        style = Stroke(width = 1.2.dp.toPx()),
                    )
                    val paint = if (hl.missingThickness) linkWarnPaint else linkOkPaint
                    drawContext.canvas.nativeCanvas.drawText(
                        pillText,
                        mid.x,
                        pillCenterY + paint.textSize * 0.35f,
                        paint,
                    )
                }
            }
        }

        // Top overlay pills
        Row(
            modifier = Modifier
                .align(Alignment.TopCenter)
                .fillMaxWidth()
                .padding(horizontal = 8.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Surface(
                color = Color(0xE6FFFFFF),
                shape = RoundedCornerShape(6.dp),
                shadowElevation = 1.dp,
            ) {
                Text(
                    text = "Szkic 2D (obliczenia końcowe: PC)",
                    style = MaterialTheme.typography.labelSmall,
                    color = Color(0xFF334155),
                    modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                )
            }
            if (scene.rooms.isNotEmpty()) {
                Surface(
                    color = if (hasMissingThickness) Color(0xFFFEF3C7) else Color(0xFFDCFCE7),
                    shape = RoundedCornerShape(6.dp),
                    shadowElevation = 1.dp,
                ) {
                    Text(
                        text = if (hasMissingThickness) {
                            String.format(plLocale, "~%.2f m² · wpisz gr. ściany!", scene.totalAreaM2)
                        } else {
                            String.format(plLocale, "~%.2f m² · OK", scene.totalAreaM2)
                        },
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = if (hasMissingThickness) Color(0xFF92400E) else Color(0xFF166534),
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
            }
        }

        // Bottom tap hint
        Text(
            text = if (linkStartWall != null) {
                "Dotknij drugą ścianę innego pokoju, aby połączyć"
            } else {
                "Dotknij ściany (#0, #1...) lub pokoju na rysunku"
            },
            style = MaterialTheme.typography.labelSmall,
            color = Color(0xFF64748B),
            modifier = Modifier
                .align(Alignment.BottomCenter)
                .padding(bottom = 4.dp),
        )
    }
}
