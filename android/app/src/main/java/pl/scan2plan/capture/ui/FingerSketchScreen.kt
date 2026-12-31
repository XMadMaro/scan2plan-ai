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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import pl.scan2plan.capture.ar.ArProjectionMath
import pl.scan2plan.capture.model.CaptureInputParser
import pl.scan2plan.capture.model.DiagonalMeasurement
import pl.scan2plan.capture.model.Point2D
import kotlin.math.max
import kotlin.math.min

/**
 * Output of the 2D finger-sketch room wizard. All side/diagonal strings come strictly from user
 * input measured with Parkside laser rangefinder (never fabricated from finger stroke pixels).
 */
data class FingerSketchResult(
    val roomName: String,
    val sidesRaw: String,
    val diagonalsRaw: String,
    val heightRaw: String,
    val sideSlots: List<String> = emptyList(),
    val diagSlots: List<String> = emptyList(),
    val extraDiagsRaw: String = "",
)

/**
 * Point-by-point 2D finger sketching screen (works on every phone without ARCore, e.g. Redmi Note 15).
 * Step 1: tap corners #0 -> #1 -> #2... -> close shape (no 90-degree assumptions).
 * Step 2: guided entry of real Parkside wall lengths & fan diagonals (0-2, 0-3...).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun FingerSketchScreen(
    defaultRoomName: String,
    onSaveRoom: (FingerSketchResult) -> Unit,
    onCancel: () -> Unit,
) {
    val density = LocalDensity.current
    val corners = remember { mutableStateListOf<Point2D>() }
    var closed by remember { mutableStateOf(false) }
    var roomName by remember { mutableStateOf(defaultRoomName) }
    var heightRaw by remember { mutableStateOf("") }
    var errorMsg by remember { mutableStateOf<String?>(null) }

    // Guided measurement raw inputs — always start empty (AGENTS.md: zero invented dimensions)
    val sideRaws = remember { mutableStateListOf<String>() }
    val diagRaws = remember { mutableStateListOf<String>() }
    var extraDiagsRaw by remember { mutableStateOf("") }
    var focusedSideIdx by remember { mutableIntStateOf(-1) }
    var focusedDiagIdx by remember { mutableIntStateOf(-1) }

    val requiredDiags = remember(corners.size, closed) {
        if (closed) FingerSketchMath.requiredFanDiagonals(corners.size) else emptyList()
    }
    val selfIntersects = remember(corners.toList()) {
        corners.size >= 4 && FingerSketchMath.hasSelfIntersection(corners.toList())
    }

    val badgePaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.WHITE
            textSize = with(density) { 10.5.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }
    val edgeLabelPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(15, 23, 42)
            textSize = with(density) { 10.5.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }

    fun closeOutline() {
        errorMsg = null
        if (corners.size < 3) {
            errorMsg = "Postaw co najmniej 3 narożniki."
            return
        }
        if (FingerSketchMath.hasSelfIntersection(corners.toList())) {
            errorMsg = "Krawędzie się przecinają — cofnij narożnik przed zamknięciem obrysu."
            return
        }
        if (ArProjectionMath.polygonAreaM2(corners.toList()) < 1.0) {
            errorMsg = "Obrys jest zbyt mały lub narożniki leżą w jednej linii — rozstaw punkty szerzej."
            return
        }
        // Preserve already typed Parkside readings if vertex count didn't change
        if (sideRaws.size != corners.size) {
            sideRaws.clear()
            repeat(corners.size) { sideRaws.add("") }
        }
        val reqCount = FingerSketchMath.requiredFanDiagonals(corners.size).size
        if (diagRaws.size != reqCount) {
            diagRaws.clear()
            repeat(reqCount) { diagRaws.add("") }
        }
        focusedSideIdx = 0
        focusedDiagIdx = -1
        closed = true
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(
                            if (closed) "Wymiary z dalmierza" else "Rysuj pokój palcem",
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            if (closed) {
                                "Krok 2/2 · ${corners.size} pkt · wpisz realne odczyty Parkside"
                            } else {
                                "Krok 1/2 · narożniki: ${corners.size}/${FingerSketchMath.MAX_POLYGON_CORNERS} (bez wymuszania 90°)"
                            },
                            style = MaterialTheme.typography.labelSmall,
                            color = Color(0xFF475569),
                        )
                    }
                },
                actions = {
                    TextButton(onClick = onCancel) { Text("Anuluj") }
                },
            )
        },
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            // Interactive drawing canvas (Step 1) or highlighted measurement guide (Step 2)
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(if (closed) 230.dp else 400.dp)
                    .background(Color(0xFFF8FAFC), RoundedCornerShape(12.dp))
                    .border(1.dp, Color(0xFFCBD5E1), RoundedCornerShape(12.dp)),
            ) {
                Canvas(
                    modifier = Modifier
                        .fillMaxSize()
                        .pointerInput(closed) {
                            if (closed) return@pointerInput
                            detectTapGestures { tap ->
                                errorMsg = null
                                val pt = Point2D(tap.x.toDouble(), tap.y.toDouble())
                                val snapPx = (30f * density.density).toDouble()
                                val minGapPx = (22f * density.density).toDouble()
                                if (corners.size >= 3 && FingerSketchMath.isCloseToFirstCorner(corners, pt, snapPx)) {
                                    closeOutline()
                                    return@detectTapGestures
                                }
                                if (corners.size >= FingerSketchMath.MAX_POLYGON_CORNERS) {
                                    errorMsg = "Limit ${FingerSketchMath.MAX_POLYGON_CORNERS} narożników w szkicu (zgodnie z formatem PC)."
                                    return@detectTapGestures
                                }
                                if (FingerSketchMath.isTooCloseToLast(corners, pt, minGapPx)) {
                                    return@detectTapGestures
                                }
                                corners.add(pt)
                            }
                        },
                ) {
                    // Dotted sketching grid
                    val step = 28.dp.toPx()
                    var gx = step
                    while (gx < size.width) {
                        drawLine(Color(0xFFE2E8F0), Offset(gx, 0f), Offset(gx, size.height), strokeWidth = 1f)
                        gx += step
                    }
                    var gy = step
                    while (gy < size.height) {
                        drawLine(Color(0xFFE2E8F0), Offset(0f, gy), Offset(size.width, gy), strokeWidth = 1f)
                        gy += step
                    }

                    val rawPts = corners.toList()
                    if (rawPts.isEmpty()) return@Canvas

                    // In Step 2, fit polygon comfortably into the smaller preview box
                    val displayPts: List<Offset> = if (closed) {
                        val minX = rawPts.minOf { it.x }
                        val maxX = rawPts.maxOf { it.x }
                        val minY = rawPts.minOf { it.y }
                        val maxY = rawPts.maxOf { it.y }
                        val spanX = max(maxX - minX, 1.0).toFloat()
                        val spanY = max(maxY - minY, 1.0).toFloat()
                        val padSide = 38.dp.toPx()
                        val padTop = 44.dp.toPx()
                        val padBottom = 26.dp.toPx()
                        val availW = max(size.width - padSide * 2f, 20f)
                        val availH = max(size.height - padTop - padBottom, 20f)
                        val scale = min(availW / spanX, availH / spanY)
                        val ox = padSide + (availW - spanX * scale) * 0.5f
                        val oy = padTop + (availH - spanY * scale) * 0.5f
                        rawPts.map { Offset(ox + ((it.x - minX) * scale).toFloat(), oy + ((it.y - minY) * scale).toFloat()) }
                    } else {
                        rawPts.map { Offset(it.x.toFloat(), it.y.toFloat()) }
                    }

                    // Fill polygon preview when >= 3 points
                    if (displayPts.size >= 3) {
                        val path = Path().apply {
                            displayPts.forEachIndexed { idx, p -> if (idx == 0) moveTo(p.x, p.y) else lineTo(p.x, p.y) }
                            close()
                        }
                        drawPath(
                            path,
                            color = when {
                                selfIntersects -> Color(0x33EF4444)
                                closed -> Color(0x282563EB)
                                else -> Color(0x1E0D9488)
                            },
                        )
                    }

                    // Required fan diagonals (0-2, 0-3...) in Step 2
                    if (closed) {
                        requiredDiags.forEachIndexed { dIdx, (aIdx, bIdx) ->
                            val isActive = dIdx == focusedDiagIdx
                            val a = displayPts[aIdx]
                            val b = displayPts[bIdx]
                            drawLine(
                                color = if (isActive) Color(0xFFEA580C) else Color(0xFF0D9488),
                                start = a,
                                end = b,
                                strokeWidth = if (isActive) 3.4.dp.toPx() else 1.8.dp.toPx(),
                                pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f), 0f),
                            )
                            val mid = Offset((a.x + b.x) * 0.5f, (a.y + b.y) * 0.5f)
                            val diagText = "$aIdx-$bIdx"
                            val pillW = 28.dp.toPx()
                            val pillH = 15.dp.toPx()
                            drawRoundRect(
                                color = Color(0xF0FFFFFF),
                                topLeft = Offset(mid.x - pillW * 0.5f, mid.y - pillH * 0.5f),
                                size = androidx.compose.ui.geometry.Size(pillW, pillH),
                                cornerRadius = androidx.compose.ui.geometry.CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                            )
                            drawContext.canvas.nativeCanvas.drawText(
                                diagText,
                                mid.x,
                                mid.y + edgeLabelPaint.textSize * 0.35f,
                                edgeLabelPaint,
                            )
                        }
                    }

                    // Edges with white-backed label pills offset along outward edge normal
                    val edgeCount = if (closed) displayPts.size else max(displayPts.size - 1, 0)
                    for (i in 0 until edgeCount) {
                        val a = displayPts[i]
                        val b = displayPts[(i + 1) % displayPts.size]
                        val isActive = closed && i == focusedSideIdx
                        drawLine(
                            color = when {
                                selfIntersects -> Color(0xFFEF4444)
                                isActive -> Color(0xFF2563EB)
                                else -> Color(0xFF334155)
                            },
                            start = a,
                            end = b,
                            strokeWidth = if (isActive) 4.dp.toPx() else 2.2.dp.toPx(),
                            cap = StrokeCap.Round,
                        )
                        val mid = Offset((a.x + b.x) * 0.5f, (a.y + b.y) * 0.5f)
                        val dx = b.x - a.x
                        val dy = b.y - a.y
                        val len = kotlin.math.hypot(dx.toDouble(), dy.toDouble()).toFloat().coerceAtLeast(1f)
                        // Perpendicular unit normal offset so label sits cleanly off the edge line
                        val nx = dy / len
                        val ny = -dx / len
                        val lx = mid.x + nx * 14.dp.toPx()
                        val ly = mid.y + ny * 14.dp.toPx()
                        val pillW = 24.dp.toPx()
                        val pillH = 15.dp.toPx()
                        drawRoundRect(
                            color = if (isActive) Color(0xFFDBEAFE) else Color(0xEEFFFFFF),
                            topLeft = Offset(lx - pillW * 0.5f, ly - pillH * 0.5f),
                            size = androidx.compose.ui.geometry.Size(pillW, pillH),
                            cornerRadius = androidx.compose.ui.geometry.CornerRadius(4.dp.toPx(), 4.dp.toPx()),
                        )
                        drawContext.canvas.nativeCanvas.drawText(
                            "#$i",
                            lx,
                            ly + edgeLabelPaint.textSize * 0.35f,
                            edgeLabelPaint,
                        )
                    }

                    // Dashed preview closing line in Step 1
                    if (!closed && displayPts.size >= 3) {
                        drawLine(
                            color = Color(0xFF94A3B8),
                            start = displayPts.last(),
                            end = displayPts.first(),
                            strokeWidth = 1.6.dp.toPx(),
                            pathEffect = PathEffect.dashPathEffect(floatArrayOf(8f, 8f), 0f),
                        )
                    }

                    // Corner nodes #0, #1, #2...
                    displayPts.forEachIndexed { idx, p ->
                        val isFirst = idx == 0
                        if (!closed && isFirst && displayPts.size >= 3) {
                            drawCircle(
                                color = Color(0x55F97316),
                                radius = 20.dp.toPx(),
                                center = p,
                                style = Stroke(width = 2.dp.toPx()),
                            )
                        }
                        drawCircle(
                            color = when {
                                isFirst && !closed && displayPts.size >= 3 -> Color(0xFFEA580C)
                                else -> Color(0xFF1E3A8A)
                            },
                            radius = 11.dp.toPx(),
                            center = p,
                        )
                        drawContext.canvas.nativeCanvas.drawText(
                            "$idx",
                            p.x,
                            p.y + badgePaint.textSize * 0.35f,
                            badgePaint,
                        )
                    }
                }

                if (corners.isEmpty()) {
                    Text(
                        text = "Dotknij miejsca pierwszego narożnika (#0),\na potem przechodź do kolejnych rogów pokoju.",
                        style = MaterialTheme.typography.bodySmall,
                        color = Color(0xFF64748B),
                        modifier = Modifier.align(Alignment.Center).padding(16.dp),
                    )
                } else if (closed) {
                    Surface(
                        color = Color(0xE6FFFFFF),
                        shape = RoundedCornerShape(6.dp),
                        modifier = Modifier.align(Alignment.TopStart).padding(8.dp),
                    ) {
                        Text(
                            text = "Kształt poglądowy — liczą się wymiary Parkside",
                            style = MaterialTheme.typography.labelSmall,
                            color = Color(0xFF334155),
                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                        )
                    }
                }
            }

            errorMsg?.let { msg ->
                Surface(
                    color = MaterialTheme.colorScheme.errorContainer,
                    shape = RoundedCornerShape(8.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        text = msg,
                        color = MaterialTheme.colorScheme.onErrorContainer,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.padding(10.dp),
                    )
                }
            }

            if (!closed) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        onClick = {
                            if (corners.isNotEmpty()) corners.removeAt(corners.lastIndex)
                            errorMsg = null
                        },
                        enabled = corners.isNotEmpty(),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Cofnij pkt")
                    }
                    OutlinedButton(
                        onClick = {
                            corners.clear()
                            errorMsg = null
                        },
                        enabled = corners.isNotEmpty(),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Wyczyść")
                    }
                    Button(
                        onClick = { closeOutline() },
                        enabled = corners.size >= 3 && !selfIntersects,
                        modifier = Modifier.weight(1.3f),
                    ) {
                        Text("Zamknij (${corners.size})")
                    }
                }
                Text(
                    text = if (selfIntersects) {
                        "Uwaga: linie przecinają się. Cofnij ostatni narożnik."
                    } else if (corners.size >= 3) {
                        "Dotknij pomarańczowego kółka przy #0 albo kliknij „Zamknij”."
                    } else {
                        "Rysujesz kolejność rogów — nie musisz trafiać w skalę ani 90°."
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = if (selfIntersects) MaterialTheme.colorScheme.error else Color(0xFF475569),
                )
            } else {
                Column(
                    modifier = Modifier
                        .weight(1f)
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedTextField(
                        value = roomName,
                        onValueChange = { roomName = it },
                        label = { Text("Nazwa pokoju") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )

                    Text("Ściany z dalmierza Parkside [m]", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                    for (i in 0 until sideRaws.size) {
                        val nextIdx = (i + 1) % sideRaws.size
                        OutlinedTextField(
                            value = sideRaws[i],
                            onValueChange = {
                                sideRaws[i] = it
                                errorMsg = null
                            },
                            label = { Text("Ściana #$i (róg $i → $nextIdx) [m]") },
                            placeholder = { Text("np. 4,25") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                            singleLine = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onFocusChanged { if (it.isFocused) { focusedSideIdx = i; focusedDiagIdx = -1 } },
                        )
                    }

                    if (requiredDiags.isNotEmpty()) {
                        Text("Przekątne [m] (bez założenia 90°)", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                        Surface(
                            color = Color(0xFFFEF3C7),
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(
                                text = "Przy pokojach wklęsłych (np. w kształcie L) zacznij od wypukłego narożnika #0. Bez przekątnej kontrolnej edytor PC oznaczy kształt jako UNVERIFIED.",
                                style = MaterialTheme.typography.labelSmall,
                                color = Color(0xFF92400E),
                                modifier = Modifier.padding(8.dp),
                            )
                        }
                        requiredDiags.forEachIndexed { dIdx, (a, b) ->
                            OutlinedTextField(
                                value = diagRaws[dIdx],
                                onValueChange = {
                                    diagRaws[dIdx] = it
                                    errorMsg = null
                                },
                                label = { Text("Przekątna $a-$b [m]") },
                                placeholder = { Text("np. 5,48") },
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                singleLine = true,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .onFocusChanged { if (it.isFocused) { focusedDiagIdx = dIdx; focusedSideIdx = -1 } },
                            )
                        }
                        OutlinedTextField(
                            value = extraDiagsRaw,
                            onValueChange = {
                                extraDiagsRaw = it
                                errorMsg = null
                            },
                            label = { Text("Przekątna kontrolna (opcjonalnie)") },
                            placeholder = {
                                Text(if (corners.size == 4) "np. 1-3:5,50" else "np. 1-3:5,50; 2-4:4,20")
                            },
                            singleLine = true,
                            modifier = Modifier
                                .fillMaxWidth()
                                .onFocusChanged { if (it.isFocused) { focusedSideIdx = -1; focusedDiagIdx = -1 } },
                        )
                    }

                    OutlinedTextField(
                        value = heightRaw,
                        onValueChange = { heightRaw = it; errorMsg = null },
                        label = { Text("Wysokość sufitu [m] (opcjonalna — puste = brak danych)") },
                        placeholder = { Text("opcjonalnie") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        onClick = {
                            closed = false
                            errorMsg = null
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Popraw obrys")
                    }
                    Button(
                        onClick = {
                            val sides = mutableListOf<Double>()
                            for (i in 0 until sideRaws.size) {
                                val v = CaptureInputParser.parsePositiveDecimal(sideRaws[i])
                                if (v == null) {
                                    errorMsg = "Wpisz dodatnią długość ściany #$i [m]."
                                    focusedSideIdx = i
                                    focusedDiagIdx = -1
                                    return@Button
                                }
                                sides.add(v)
                            }
                            val diags = mutableListOf<DiagonalMeasurement>()
                            for (dIdx in requiredDiags.indices) {
                                val (a, b) = requiredDiags[dIdx]
                                val v = CaptureInputParser.parsePositiveDecimal(diagRaws[dIdx])
                                if (v == null) {
                                    errorMsg = "Wpisz dodatnią przekątną $a-$b [m]."
                                    focusedDiagIdx = dIdx
                                    focusedSideIdx = -1
                                    return@Button
                                }
                                diags.add(DiagonalMeasurement(a, b, v))
                            }
                            if (heightRaw.isNotBlank() && CaptureInputParser.parsePositiveDecimal(heightRaw) == null) {
                                errorMsg = "Wysokość sufitu musi być dodatnią liczbą (lub zostaw puste)."
                                return@Button
                            }
                            val triErr = FingerSketchMath.validateFanTriangles(sides, diags)
                            if (triErr != null) {
                                errorMsg = triErr
                                return@Button
                            }
                            val extraTrimmed = extraDiagsRaw.trim()
                            if (extraTrimmed.isNotEmpty()) {
                                val parsedExtra = CaptureInputParser.parseDiagonals(extraTrimmed)
                                if (parsedExtra == null) {
                                    errorMsg = "Błędny format przekątnej kontrolnej (użyj np. 1-3:5,50)."
                                    return@Button
                                }
                                val badIdx = parsedExtra.firstOrNull {
                                    it.fromVertexIndex !in 0 until corners.size ||
                                        it.toVertexIndex !in 0 until corners.size ||
                                        it.fromVertexIndex == it.toVertexIndex
                                }
                                if (badIdx != null) {
                                    errorMsg = "Przekątna kontrolna ${badIdx.fromVertexIndex}-${badIdx.toVertexIndex} wskazuje nieistniejący narożnik."
                                    return@Button
                                }
                            }
                            val baseDiagsRaw = FingerSketchMath.formatDiagonalsRaw(requiredDiags, diagRaws)
                            val combinedDiagsRaw = when {
                                baseDiagsRaw.isEmpty() -> extraTrimmed
                                extraTrimmed.isEmpty() -> baseDiagsRaw
                                else -> "$baseDiagsRaw; $extraTrimmed"
                            }
                            onSaveRoom(
                                FingerSketchResult(
                                    roomName = roomName.trim().ifEmpty { defaultRoomName },
                                    sidesRaw = FingerSketchMath.formatSideLengthsRaw(sideRaws),
                                    diagonalsRaw = combinedDiagsRaw,
                                    heightRaw = heightRaw.trim(),
                                    sideSlots = sideRaws.map { it.trim() },
                                    diagSlots = diagRaws.map { it.trim() },
                                    extraDiagsRaw = extraTrimmed,
                                ),
                            )
                        },
                        modifier = Modifier.weight(1.3f),
                    ) {
                        Text("Zapisz pokój")
                    }
                }
            }
        }
    }
}
