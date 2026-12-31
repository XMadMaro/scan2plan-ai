package pl.scan2plan.capture.ar

import android.content.Context
import android.graphics.Paint
import android.graphics.Typeface
import android.hardware.display.DisplayManager
import android.opengl.GLES11Ext
import android.opengl.GLES20
import android.opengl.GLSurfaceView
import android.os.Handler
import android.os.Looper
import android.view.Display
import android.view.Surface as AndroidSurface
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
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.ar.core.Anchor
import com.google.ar.core.Config
import com.google.ar.core.Coordinates2d
import com.google.ar.core.InstantPlacementPoint
import com.google.ar.core.Plane
import com.google.ar.core.Point
import com.google.ar.core.Pose
import com.google.ar.core.Session
import com.google.ar.core.TrackingFailureReason
import com.google.ar.core.TrackingState
import pl.scan2plan.capture.model.CaptureInputParser
import pl.scan2plan.capture.model.Point2D
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/** Result returned by ARCore corner picker; `heightM` stays null unless explicitly measured. */
data class ArCaptureResult(
    val cornersM: List<Point2D>,
    val heightM: Double?,
)

private data class CornerNode(
    var point: Point3D,
    val anchor: Anchor?,
)

private data class ArOverlaySnapshot(
    val corners: List<Point3D> = emptyList(),
    val planePolygons: List<List<Point3D>> = emptyList(),
    val featurePoints: List<Point3D> = emptyList(),
    val featurePointCount: Int = 0,
    val reticlePoint: Point3D? = null,
    val hasPlaneLock: Boolean = false,
    val snapToClose: Boolean = false,
    val vpMatrix: FloatArray? = null,
    val viewW: Float = 0f,
    val viewH: Float = 0f,
    val liveCeilingCornerIdx: Int? = null,
    val liveCeilingHeightM: Double? = null,
    val floorPlaneCount: Int = 0,
    val floorModePl: String = "brak",
    val trackingLabelPl: String = "inicjalizacja",
    val hitSourcePl: String = "brak",
    val isTracking: Boolean = false,
    val hitIsApproximate: Boolean = false,
    val recessTrackingLost: Boolean = false,
)

/**
 * Optional ARCore 3D wireframe corner-picking screen (magicplan-style point-to-point capture).
 * - Targets ARCore-certified phones such as Samsung Galaxy A51 5G (SM-A516).
 * - Uses a lightweight Compose Canvas 3D wireframe overlay projected by `projectionMatrix * viewMatrix`
 *   (no Unity / Sceneform, 100% offline, zero INTERNET permission).
 * - Short vertical ticks before ceiling measurement are strictly visual; `heightM` remains `null`
 *   until the user explicitly aims at a ceiling corner and confirms `Zatwierdź wys. ↑`.
 * - Every corner captured here carries `source="arcore"` -> desktop forces `UNVERIFIED`.
 */
@Composable
fun ArCornerPickerScreen(
    onSaveResult: (ArCaptureResult) -> Unit,
    onCancel: () -> Unit,
) {
    val context = LocalContext.current
    val density = LocalDensity.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    val plLocale = remember { Locale.forLanguageTag("pl-PL") }

    var cornerCount by remember { mutableStateOf(0) }
    var polygonClosed by remember { mutableStateOf(false) }
    var measuringCeiling by remember { mutableStateOf(false) }
    var measuredHeightM by remember { mutableStateOf<Double?>(null) }
    var overlay by remember { mutableStateOf(ArOverlaySnapshot()) }
    var statusMsg by remember { mutableStateOf("Skieruj kółko na podłogę i powoli poruszaj telefonem.") }
    var errorMsg by remember { mutableStateOf<String?>(null) }
    var floorDialogOpen by remember { mutableStateOf(false) }
    var phoneHeightRaw by remember { mutableStateOf("") }
    var floorDialogError by remember { mutableStateOf<String?>(null) }
    var manualFloorCalibrated by remember { mutableStateOf(false) }

    val captureCornerRequested = remember { AtomicBoolean(false) }
    val pendingTapNorm = remember { AtomicReference<Pair<Float, Float>?>(null) }
    val captureCeilingRequested = remember { AtomicBoolean(false) }
    val manualFloorYRef = remember { AtomicReference<Double?>(null) }
    val calibrateFloorOffsetMRef = remember { AtomicReference<Double?>(null) }
    val measuringCeilingFlag = remember { AtomicBoolean(false) }
    val polygonClosedFlag = remember { AtomicBoolean(false) }
    val overlayPostPending = remember { AtomicBoolean(false) }

    val sessionLock = remember { Any() }
    val cornerNodes = remember { mutableListOf<CornerNode>() }
    var arSession by remember { mutableStateOf<Session?>(null) }
    val glViewRef = remember { mutableStateOf<GLSurfaceView?>(null) }

    val labelPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.WHITE
            textSize = with(density) { 11.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }
    val dimPaint = remember(density) {
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = android.graphics.Color.rgb(15, 23, 42)
            textSize = with(density) { 10.5.dp.toPx() }
            textAlign = Paint.Align.CENTER
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        }
    }

    fun detachNodeSafe(node: CornerNode) {
        try {
            node.anchor?.detach()
        } catch (_: Throwable) {
        }
    }

    fun syncCornerCountOnMain(nodes: List<Point3D>, closed: Boolean, msg: String? = null) {
        mainHandler.post {
            cornerCount = nodes.size
            polygonClosed = closed
            if (msg != null) statusMsg = msg
        }
    }

    val renderer = remember {
        ArWireframeRenderer(
            context = context.applicationContext,
            sessionLock = sessionLock,
            sessionProvider = { arSession },
            cornerNodes = cornerNodes,
            captureCornerRequested = captureCornerRequested,
            pendingTapNorm = pendingTapNorm,
            captureCeilingRequested = captureCeilingRequested,
            manualFloorYRef = manualFloorYRef,
            calibrateFloorOffsetMRef = calibrateFloorOffsetMRef,
            measuringCeilingFlag = measuringCeilingFlag,
            polygonClosedFlag = polygonClosedFlag,
            onManualFloorChanged = { calibrated, msg ->
                mainHandler.post {
                    manualFloorCalibrated = calibrated
                    statusMsg = msg
                }
            },
            onCornerAdded = { pts, snappedClosed, approxStart ->
                if (snappedClosed) {
                    val floorPts = pts.map(ArProjectionMath::toFloorPoint2D)
                    if (ArProjectionMath.hasSelfIntersection2D(floorPts)) {
                        polygonClosedFlag.set(false)
                        syncCornerCountOnMain(
                            pts,
                            false,
                            "Nie można zamknąć bryły — krawędzie się przecinają. Cofnij ostatni narożnik.",
                        )
                    } else {
                        syncCornerCountOnMain(
                            pts,
                            true,
                            String.format(
                                plLocale,
                                "Domknięto bryłę (%d rogów, ~%.2f m²). Opcjonalnie zmierz sufit lub zapisz.",
                                pts.size,
                                ArProjectionMath.polygonAreaM2(floorPts),
                            ),
                        )
                    }
                } else {
                    val lastLen = if (pts.size >= 2) {
                        ArProjectionMath.horizontalDistanceM(pts[pts.lastIndex - 1], pts.last())
                    } else {
                        null
                    }
                    val msg = if (lastLen != null) {
                        String.format(plLocale, "Dodano róg #%d (ściana %.2f m).", pts.lastIndex, lastLen)
                    } else if (approxStart) {
                        "Dodano róg #0 (szybki AR ~2 m — dla wnęk lepiej kliknij „Cofnij pkt” i „Ustaw podłogę”)."
                    } else {
                        "Dodano róg #0. Przejdź powoli do następnego rogu podłogi."
                    }
                    syncCornerCountOnMain(pts, false, msg)
                }
            },
            onCeilingMeasured = { _, heightM ->
                measuringCeilingFlag.set(false)
                mainHandler.post {
                    measuredHeightM = heightM
                    measuringCeiling = false
                    statusMsg = String.format(
                        plLocale,
                        "Zmierzono wysokość sufitu: ↑ %.2f m (UNVERIFIED — sprawdź Parkside).",
                        heightM,
                    )
                }
            },
            onOverlayFrame = { snapshot ->
                if (overlayPostPending.compareAndSet(false, true)) {
                    mainHandler.post {
                        overlayPostPending.set(false)
                        overlay = snapshot
                    }
                }
            },
            onStatus = { msg -> mainHandler.post { statusMsg = msg } },
            onError = { msg -> mainHandler.post { errorMsg = msg } },
        )
    }

    DisposableEffect(lifecycleOwner) {
        val created = try {
            Session(context).also { s ->
                // Best-practice SLAM stability for mid-range Samsung Exynos (e.g. Galaxy A51 5G):
                // - FocusMode.FIXED prevents continuous autofocus hunting that drops tracking
                // - HORIZONTAL_AND_VERTICAL accelerates indoor SLAM convergence (we still filter UPWARD planes for floor)
                // - InstantPlacementMode.LOCAL_Y_UP allows immediate Tier 4 fallback when 0 planes exist
                // - DepthMode.DISABLED + LightEstimationMode.DISABLED keeps frame rate steady
                val primaryCfg = Config(s).apply {
                    planeFindingMode = Config.PlaneFindingMode.HORIZONTAL_AND_VERTICAL
                    updateMode = Config.UpdateMode.LATEST_CAMERA_IMAGE
                    focusMode = Config.FocusMode.FIXED
                    instantPlacementMode = Config.InstantPlacementMode.LOCAL_Y_UP
                    depthMode = Config.DepthMode.DISABLED
                    lightEstimationMode = Config.LightEstimationMode.DISABLED
                }
                try {
                    s.configure(primaryCfg)
                } catch (_: Throwable) {
                    val safeCfg = Config(s).apply {
                        planeFindingMode = Config.PlaneFindingMode.HORIZONTAL
                        updateMode = Config.UpdateMode.LATEST_CAMERA_IMAGE
                        focusMode = Config.FocusMode.FIXED
                        instantPlacementMode = Config.InstantPlacementMode.DISABLED
                        depthMode = Config.DepthMode.DISABLED
                        lightEstimationMode = Config.LightEstimationMode.DISABLED
                    }
                    s.configure(safeCfg)
                }
            }
        } catch (t: Throwable) {
            errorMsg = "Nie udało się uruchomić sesji ARCore (${t.javaClass.simpleName}): ${t.message ?: "brak wsparcia"}. Użyj trybu 2D palcem lub Parkside."
            null
        }
        synchronized(sessionLock) {
            arSession = created
        }

        fun resumeAr() {
            synchronized(sessionLock) {
                val s = arSession ?: return
                try {
                    s.resume()
                    glViewRef.value?.onResume()
                } catch (t: Throwable) {
                    errorMsg = "Błąd wznowienia ARCore (${t.javaClass.simpleName}). Użyj trybu 2D palcem lub Parkside."
                }
            }
        }

        fun pauseAr() {
            glViewRef.value?.onPause()
            synchronized(sessionLock) {
                try {
                    arSession?.pause()
                } catch (_: Throwable) {
                }
            }
        }

        if (lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
            resumeAr()
        }

        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_RESUME -> resumeAr()
                Lifecycle.Event.ON_PAUSE -> pauseAr()
                else -> Unit
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)

        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            glViewRef.value?.onPause()
            glViewRef.value = null
            synchronized(sessionLock) {
                cornerNodes.forEach(::detachNodeSafe)
                cornerNodes.clear()
                try {
                    arSession?.pause()
                } catch (_: Throwable) {
                }
                try {
                    arSession?.close()
                } catch (_: Throwable) {
                }
                arSession = null
            }
            mainHandler.removeCallbacksAndMessages(null)
        }
    }

    fun handleUndo() {
        if (measuringCeiling) {
            measuringCeiling = false
            measuringCeilingFlag.set(false)
            statusMsg = "Anulowano pomiar sufitu."
            return
        }
        if (polygonClosed) {
            polygonClosed = false
            polygonClosedFlag.set(false)
            statusMsg = "Otwarto obrys — możesz dostawić kolejny narożnik."
            return
        }
        val remaining = synchronized(sessionLock) {
            if (cornerNodes.isNotEmpty()) {
                val removed = cornerNodes.removeAt(cornerNodes.lastIndex)
                detachNodeSafe(removed)
            }
            cornerNodes.map { it.point }
        }
        cornerCount = remaining.size
        val hadHeight = measuredHeightM != null
        measuredHeightM = null
        if (remaining.isEmpty()) {
            statusMsg = "Usunięto ostatni róg. Wskaż narożnik #0."
        } else if (hadHeight) {
            statusMsg = "Cofnięto róg (zostało: ${remaining.size}) — zresetowano wysokość sufitu, zmierz ją ponownie."
        } else {
            statusMsg = "Cofnięto róg. Aktualna liczba rogów: ${remaining.size}."
        }
    }

    fun currentCorners2D(): List<Point2D> = synchronized(sessionLock) {
        cornerNodes.map { ArProjectionMath.toFloorPoint2D(it.point) }
    }

    val liveFloorAreaM2 = remember(overlay.corners) {
        ArProjectionMath.polygonAreaM2(overlay.corners.map(ArProjectionMath::toFloorPoint2D))
    }
    val selfIntersects = remember(overlay.corners) {
        overlay.corners.size >= 4 && ArProjectionMath.hasSelfIntersection2D(
            overlay.corners.map(ArProjectionMath::toFloorPoint2D),
        )
    }

    Surface(modifier = Modifier.fillMaxSize()) {
        Box(modifier = Modifier.fillMaxSize()) {
            if (arSession != null) {
                AndroidView(
                    modifier = Modifier.fillMaxSize(),
                    factory = { ctx ->
                        GLSurfaceView(ctx).apply {
                            preserveEGLContextOnPause = true
                            setEGLContextClientVersion(2)
                            setRenderer(renderer)
                            renderMode = GLSurfaceView.RENDERMODE_CONTINUOUSLY
                            glViewRef.value = this
                        }
                    },
                    onRelease = { view ->
                        view.onPause()
                        if (glViewRef.value === view) glViewRef.value = null
                    },
                )
            }

            // Lightweight 3D wireframe overlay projected straight from ARCore view * projection matrix.
            // Also accepts direct tap on camera feed to place a corner right where the user taps.
            Canvas(
                modifier = Modifier
                    .fillMaxSize()
                    .pointerInput(polygonClosed, measuringCeiling, floorDialogOpen, arSession) {
                        detectTapGestures { tap ->
                            if (arSession == null || polygonClosed || measuringCeiling || floorDialogOpen) return@detectTapGestures
                            val topBannerGuardPx = 124f * density.density
                            if (tap.y < topBannerGuardPx) return@detectTapGestures
                            val nx = (tap.x / size.width.toFloat().coerceAtLeast(1f)).coerceIn(0f, 1f)
                            val ny = (tap.y / size.height.toFloat().coerceAtLeast(1f)).coerceIn(0f, 1f)
                            pendingTapNorm.set(nx to ny)
                        }
                    },
            ) {
                val snap = overlay
                val vp = snap.vpMatrix
                val pts = snap.corners
                val wPx = size.width
                val hPx = size.height
                val wallVisualH = when {
                    measuringCeiling && snap.liveCeilingHeightM != null -> snap.liveCeilingHeightM
                    measuredHeightM != null -> measuredHeightM!!
                    else -> ArProjectionMath.UNMEASURED_VISUAL_TICK_M
                }
                val hasFullWallMesh = measuredHeightM != null || (measuringCeiling && snap.liveCeilingHeightM != null)

                if (vp != null && snap.viewW > 0f && snap.viewH > 0f) {
                    val sxRatio = wPx / snap.viewW
                    val syRatio = hPx / snap.viewH

                    fun projPt(p: Point3D): Offset? {
                        val sp = ArProjectionMath.projectPoint(p, vp, snap.viewW, snap.viewH) ?: return null
                        return Offset(sp.x * sxRatio, sp.y * syRatio)
                    }

                    fun projSeg(a: Point3D, b: Point3D): Pair<Offset, Offset>? {
                        val s = ArProjectionMath.projectSegmentClipped(a, b, vp, snap.viewW, snap.viewH) ?: return null
                        return Offset(s.a.x * sxRatio, s.a.y * syRatio) to Offset(s.b.x * sxRatio, s.b.y * syRatio)
                    }

                    // Draw live ARCore feature-point dots (shows instantly where camera sees usable texture)
                    if (snap.floorPlaneCount == 0 && snap.featurePoints.isNotEmpty()) {
                        for (fp in snap.featurePoints) {
                            projPt(fp)?.let { sp ->
                                drawCircle(
                                    color = Color(0xBBFDE047),
                                    radius = 2.4.dp.toPx(),
                                    center = sp,
                                )
                            }
                        }
                    }

                    // Draw detected ARCore horizontal floor plane(s) so user sees immediately where floor is locked
                    for (planePoly in snap.planePolygons) {
                        if (planePoly.size < 3) continue
                        val pPath = Path()
                        var allVisible = true
                        for (i in planePoly.indices) {
                            val sp = projPt(planePoly[i])
                            if (sp == null) {
                                allVisible = false
                                break
                            }
                            if (i == 0) pPath.moveTo(sp.x, sp.y) else pPath.lineTo(sp.x, sp.y)
                        }
                        if (allVisible) {
                            pPath.close()
                            drawPath(pPath, color = Color(0x1C38BDF8))
                        }
                        for (i in planePoly.indices) {
                            val a = planePoly[i]
                            val b = planePoly[(i + 1) % planePoly.size]
                            projSeg(a, b)?.let { (s0, s1) ->
                                drawLine(
                                    color = Color(0x9938BDF8),
                                    start = s0,
                                    end = s1,
                                    strokeWidth = 1.4.dp.toPx(),
                                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(8f, 6f), 0f),
                                )
                            }
                        }
                    }

                    fun drawDimPill(pos: Offset, text: String, bg: Color = Color(0xE6FFFFFF)) {
                        val pillW = max(text.length * 7.2f * density.density, 44f * density.density)
                        val pillH = 18f * density.density
                        drawRoundRect(
                            color = bg,
                            topLeft = Offset(pos.x - pillW * 0.5f, pos.y - pillH * 0.5f),
                            size = androidx.compose.ui.geometry.Size(pillW, pillH),
                            cornerRadius = androidx.compose.ui.geometry.CornerRadius(5.dp.toPx(), 5.dp.toPx()),
                        )
                        drawContext.canvas.nativeCanvas.drawText(
                            text,
                            pos.x,
                            pos.y + dimPaint.textSize * 0.35f,
                            dimPaint,
                        )
                    }

                    // Draw translucent 3D wall faces + vertical wireframe grid + ceiling ring
                    val edgeCount = when {
                        pts.size < 2 -> 0
                        polygonClosed -> pts.size
                        else -> pts.size - 1
                    }
                    for (i in 0 until edgeCount) {
                        val a = pts[i]
                        val b = pts[(i + 1) % pts.size]
                        val aTop = Point3D(a.x, a.y + wallVisualH, a.z)
                        val bTop = Point3D(b.x, b.y + wallVisualH, b.z)

                        if (hasFullWallMesh) {
                            val pA = projPt(a)
                            val pB = projPt(b)
                            val pATop = projPt(aTop)
                            val pBTop = projPt(bTop)
                            if (pA != null && pB != null && pATop != null && pBTop != null) {
                                val quad = Path().apply {
                                    moveTo(pA.x, pA.y)
                                    lineTo(pB.x, pB.y)
                                    lineTo(pBTop.x, pBTop.y)
                                    lineTo(pATop.x, pATop.y)
                                    close()
                                }
                                drawPath(quad, color = Color(0x2822C55E))
                            }
                            // Subtle vertical mesh ribs along wall (magicplan visual feel)
                            val ribs = 3
                            for (r in 1..ribs) {
                                val frac = r.toDouble() / (ribs + 1)
                                val rb = Point3D(
                                    a.x + (b.x - a.x) * frac,
                                    a.y + (b.y - a.y) * frac,
                                    a.z + (b.z - a.z) * frac,
                                )
                                val rt = Point3D(rb.x, rb.y + wallVisualH, rb.z)
                                projSeg(rb, rt)?.let { (s0, s1) ->
                                    drawLine(Color(0x554ADE80), s0, s1, strokeWidth = 1.dp.toPx())
                                }
                            }
                            // Top ceiling edge
                            projSeg(aTop, bTop)?.let { (s0, s1) ->
                                drawLine(Color(0xCC4ADE80), s0, s1, strokeWidth = 2.dp.toPx(), cap = StrokeCap.Round)
                            }
                        }

                        // Floor edge + length label
                        projSeg(a, b)?.let { (s0, s1) ->
                            drawLine(
                                color = if (selfIntersects) Color(0xFFEF4444) else Color(0xFF22C55E),
                                start = s0,
                                end = s1,
                                strokeWidth = 3.2.dp.toPx(),
                                cap = StrokeCap.Round,
                            )
                            val mid = Offset((s0.x + s1.x) * 0.5f, (s0.y + s1.y) * 0.5f)
                            val lenM = ArProjectionMath.horizontalDistanceM(a, b)
                            drawDimPill(mid, String.format(plLocale, "%.2f m", lenM))
                        }
                    }

                    // Dashed preview closing edge if >= 3 corners and not yet closed
                    if (!polygonClosed && pts.size >= 3) {
                        projSeg(pts.last(), pts.first())?.let { (s0, s1) ->
                            drawLine(
                                color = Color(0xAA94A3B8),
                                start = s0,
                                end = s1,
                                strokeWidth = 1.6.dp.toPx(),
                                pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f), 0f),
                            )
                        }
                    }

                    // Vertical corner edges (short visual tick when ceiling unmeasured, full line when measured)
                    pts.forEachIndexed { idx, c ->
                        val isHighlightedCeiling = measuringCeiling && snap.liveCeilingCornerIdx == idx
                        val top = Point3D(c.x, c.y + wallVisualH, c.z)
                        projSeg(c, top)?.let { (s0, s1) ->
                            drawLine(
                                color = when {
                                    isHighlightedCeiling -> Color(0xFF38BDF8)
                                    hasFullWallMesh -> Color(0xDD4ADE80)
                                    else -> Color(0xCCFFFFFF)
                                },
                                start = s0,
                                end = s1,
                                strokeWidth = if (isHighlightedCeiling) 3.dp.toPx() else 2.dp.toPx(),
                                cap = StrokeCap.Round,
                            )
                            if (isHighlightedCeiling && snap.liveCeilingHeightM != null) {
                                val mid = Offset((s0.x + s1.x) * 0.5f, (s0.y + s1.y) * 0.5f)
                                drawDimPill(
                                    mid,
                                    String.format(plLocale, "↑ %.2f m", snap.liveCeilingHeightM),
                                    bg = Color(0xE6E0F2FE),
                                )
                            } else if (idx == 0 && measuredHeightM != null) {
                                val mid = Offset((s0.x + s1.x) * 0.5f, (s0.y + s1.y) * 0.5f)
                                drawDimPill(
                                    mid,
                                    String.format(plLocale, "↑ %.2f m", measuredHeightM),
                                    bg = Color(0xE6DCFCE7),
                                )
                            }
                        }

                        // Corner badge #0, #1, #2...
                        projPt(c)?.let { sp ->
                            val isSnapTarget = idx == 0 && snap.snapToClose && !polygonClosed && !measuringCeiling
                            drawCircle(
                                color = if (isSnapTarget) Color(0xFFF97316) else Color(0xFF16A34A),
                                radius = if (isSnapTarget) 14.dp.toPx() else 10.dp.toPx(),
                                center = sp,
                            )
                            drawCircle(
                                color = Color.White,
                                radius = if (isSnapTarget) 14.dp.toPx() else 10.dp.toPx(),
                                center = sp,
                                style = Stroke(width = 2.dp.toPx()),
                            )
                            drawContext.canvas.nativeCanvas.drawText(
                                "$idx",
                                sp.x,
                                sp.y + labelPaint.textSize * 0.35f,
                                labelPaint,
                            )
                        }
                    }

                    // Live rubber-band line from last corner to current floor reticle
                    val reticle = snap.reticlePoint
                    if (!polygonClosed && !measuringCeiling && reticle != null) {
                        if (pts.isNotEmpty()) {
                            val targetPt = if (snap.snapToClose) pts.first() else reticle
                            projSeg(pts.last(), targetPt)?.let { (s0, s1) ->
                                drawLine(
                                    color = if (snap.snapToClose) Color(0xFFF97316) else Color(0xFFFACC15),
                                    start = s0,
                                    end = s1,
                                    strokeWidth = 2.8.dp.toPx(),
                                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(12f, 8f), 0f),
                                )
                                val mid = Offset((s0.x + s1.x) * 0.5f, (s0.y + s1.y) * 0.5f)
                                val dist = ArProjectionMath.horizontalDistanceM(pts.last(), targetPt)
                                drawDimPill(
                                    mid,
                                    if (snap.snapToClose) "Zamknij" else String.format(plLocale, "%.2f m", dist),
                                    bg = if (snap.snapToClose) Color(0xE6FFEDD5) else Color(0xE6FEF9C3),
                                )
                            }
                        }
                        // Grounded reticle ring on floor plane
                        projPt(reticle)?.let { rp ->
                            val rColor = if (snap.snapToClose) Color(0xFFF97316) else Color(0xFF22C55E)
                            drawCircle(rColor, radius = 16.dp.toPx(), center = rp, style = Stroke(width = 2.4.dp.toPx()))
                            drawCircle(rColor, radius = 3.dp.toPx(), center = rp)
                        }
                    }
                }

                // Fixed center screen crosshair
                val cx = wPx * 0.5f
                val cy = hPx * 0.5f
                val reticleColor = when {
                    measuringCeiling && snap.liveCeilingHeightM != null -> Color(0xFF38BDF8)
                    measuringCeiling -> Color(0xFFFACC15)
                    snap.snapToClose -> Color(0xFFF97316)
                    snap.hasPlaneLock -> Color(0xFF22C55E)
                    else -> Color.White
                }
                val arm = 12.dp.toPx()
                drawLine(reticleColor, Offset(cx - arm, cy), Offset(cx + arm, cy), strokeWidth = 2.2.dp.toPx(), cap = StrokeCap.Round)
                drawLine(reticleColor, Offset(cx, cy - arm), Offset(cx, cy + arm), strokeWidth = 2.2.dp.toPx(), cap = StrokeCap.Round)
            }

            // Top disclaimer banner (respects Samsung status bar / punch-hole cutout)
            Surface(
                color = Color(0xE6FEF3C7),
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .statusBarsPadding()
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                shape = RoundedCornerShape(8.dp),
            ) {
                Text(
                    text = "ARCore (opcjonalne) — zawsze UNVERIFIED. Zweryfikuj wymiary dalmierzem Parkside!",
                    style = MaterialTheme.typography.labelSmall,
                    color = Color(0xFF78350F),
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp),
                )
            }

            // Top-right live diagnostic pill (helps verify tracking, feature points, planes, and hit tier on phone)
            Surface(
                color = if (overlay.hasPlaneLock) Color(0xCC065F46) else Color(0xCC0F172A),
                shape = RoundedCornerShape(8.dp),
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .statusBarsPadding()
                    .padding(end = 12.dp, top = 56.dp),
            ) {
                Column(
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 5.dp),
                    horizontalAlignment = Alignment.End,
                ) {
                    Text(
                        text = "Śledz.: ${overlay.trackingLabelPl} · Pkt: ${overlay.featurePointCount}",
                        style = MaterialTheme.typography.labelSmall,
                        color = if (overlay.isTracking) Color(0xFF86EFAC) else Color(0xFFFDE68A),
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        text = "Podłoga: ${overlay.floorModePl} (${overlay.floorPlaneCount}) · ${overlay.hitSourcePl}",
                        style = MaterialTheme.typography.labelSmall,
                        color = Color.White,
                    )
                }
            }

            // Top-left mini 2D top-down preview inset
            if (overlay.corners.isNotEmpty()) {
                Box(
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .statusBarsPadding()
                        .padding(start = 12.dp, top = 56.dp)
                        .size(92.dp)
                        .background(Color(0xCC0F172A), RoundedCornerShape(10.dp))
                        .border(1.dp, Color(0x8894A3B8), RoundedCornerShape(10.dp))
                        .padding(8.dp),
                ) {
                    Canvas(modifier = Modifier.fillMaxSize()) {
                        val floorPts = overlay.corners.map(ArProjectionMath::toFloorPoint2D)
                        val minX = floorPts.minOf { it.x }
                        val maxX = floorPts.maxOf { it.x }
                        val minY = floorPts.minOf { it.y }
                        val maxY = floorPts.maxOf { it.y }
                        val spanX = max(maxX - minX, 0.5).toFloat()
                        val spanY = max(maxY - minY, 0.5).toFloat()
                        val scale = min(size.width / spanX, size.height / spanY) * 0.86f
                        val ox = (size.width - spanX * scale) * 0.5f
                        val oy = (size.height - spanY * scale) * 0.5f
                        fun mPt(p: Point2D): Offset = Offset(
                            x = ox + ((p.x - minX) * scale).toFloat(),
                            y = oy + ((maxY - p.y) * scale).toFloat(),
                        )
                        val path = Path()
                        floorPts.forEachIndexed { idx, p ->
                            val o = mPt(p)
                            if (idx == 0) path.moveTo(o.x, o.y) else path.lineTo(o.x, o.y)
                        }
                        if (polygonClosed || floorPts.size >= 3) path.close()
                        drawPath(path, color = if (selfIntersects) Color(0x55EF4444) else Color(0x4422C55E))
                        drawPath(
                            path,
                            color = if (selfIntersects) Color(0xFFEF4444) else Color(0xFF4ADE80),
                            style = Stroke(width = 1.8.dp.toPx()),
                        )
                        floorPts.forEachIndexed { idx, p ->
                            drawCircle(
                                color = if (idx == 0) Color(0xFFF97316) else Color.White,
                                radius = 2.6.dp.toPx(),
                                center = mPt(p),
                            )
                        }
                    }
                    if (overlay.corners.size >= 3) {
                        Text(
                            text = String.format(plLocale, "~%.1f m²", liveFloorAreaM2),
                            style = MaterialTheme.typography.labelSmall,
                            color = Color.White,
                            modifier = Modifier.align(Alignment.BottomCenter),
                        )
                    }
                }
            }

            // Bottom control dock (respects Samsung 3-button / gesture navigation bar)
            Column(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .navigationBarsPadding()
                    .fillMaxWidth()
                    .padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                errorMsg?.let { msg ->
                    Surface(color = MaterialTheme.colorScheme.errorContainer, shape = RoundedCornerShape(8.dp)) {
                        Text(
                            text = msg,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.padding(10.dp),
                        )
                    }
                }
                if (selfIntersects) {
                    Surface(color = Color(0xFFFEE2E2), shape = RoundedCornerShape(8.dp)) {
                        Text(
                            text = "Uwaga: krawędzie się przecinają — cofnij ostatni narożnik.",
                            color = Color(0xFF991B1B),
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.padding(8.dp),
                        )
                    }
                }
                if (overlay.recessTrackingLost) {
                    Surface(color = Color(0xFFFEF3C7), shape = RoundedCornerShape(8.dp)) {
                        Text(
                            text = "Utracono orientację (np. we wnęce) — zatrzymaj się i spójrz na chwilę na poprzednią ścianę, aby ARCore odzyskało mapę.",
                            color = Color(0xFF92400E),
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.padding(8.dp),
                        )
                    }
                } else if (cornerCount == 0 && !manualFloorCalibrated && overlay.hitIsApproximate) {
                    Surface(color = Color(0xFFFEF3C7), shape = RoundedCornerShape(8.dp)) {
                        Text(
                            text = "Tryb „szybki AR” (~2 m orientacyjnie) — dla wnęk i dokładnej skali lepiej kliknij „Ustaw podłogę”.",
                            color = Color(0xFF92400E),
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.padding(8.dp),
                        )
                    }
                }
                Surface(
                    color = MaterialTheme.colorScheme.surface.copy(alpha = 0.94f),
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        val heightBadge = measuredHeightM?.let {
                            String.format(plLocale, " · wys. ↑ %.2f m", it)
                        } ?: " · wys.: brak"
                        Text(
                            text = "$statusMsg (rogów: $cornerCount$heightBadge)",
                            style = MaterialTheme.typography.bodySmall,
                        )

                        if (measuringCeiling) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                OutlinedButton(
                                    onClick = { handleUndo() },
                                    modifier = Modifier.weight(1f),
                                ) {
                                    Text("Anuluj wys.")
                                }
                                Button(
                                    onClick = { captureCeilingRequested.set(true) },
                                    enabled = arSession != null && overlay.liveCeilingHeightM != null,
                                    colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF0284C7)),
                                    modifier = Modifier.weight(1.2f),
                                ) {
                                    val liveH = overlay.liveCeilingHeightM
                                    Text(
                                        if (liveH != null) {
                                            String.format(plLocale, "Zatwierdź ↑ %.2f m", liveH)
                                        } else {
                                            "Celuj w sufit ↑"
                                        },
                                    )
                                }
                            }
                        } else {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                if (cornerCount == 0 && !polygonClosed) {
                                    OutlinedButton(
                                        onClick = {
                                            floorDialogError = null
                                            floorDialogOpen = true
                                        },
                                        enabled = arSession != null,
                                        modifier = Modifier.weight(1f),
                                    ) {
                                        Text(if (manualFloorCalibrated) "Podłoga (OK)" else "Ustaw podłogę")
                                    }
                                } else {
                                    OutlinedButton(
                                        onClick = { handleUndo() },
                                        enabled = cornerCount > 0 || polygonClosed,
                                        modifier = Modifier.weight(0.9f),
                                    ) {
                                        Text(if (polygonClosed) "Otwórz" else "Cofnij pkt")
                                    }
                                }
                                if (!polygonClosed) {
                                    Button(
                                        onClick = { captureCornerRequested.set(true) },
                                        enabled = arSession != null,
                                        modifier = Modifier.weight(1.3f),
                                    ) {
                                        Text(
                                            when {
                                                overlay.snapToClose -> "Zamknij bryłę"
                                                cornerCount == 0 -> "Dodaj róg #0"
                                                else -> "Dodaj róg #$cornerCount"
                                            },
                                        )
                                    }
                                } else {
                                    Button(
                                        onClick = {
                                            measuringCeiling = true
                                            measuringCeilingFlag.set(true)
                                            statusMsg = "Unieś telefon i skieruj + na styk ściany z sufitem nad narożnikiem."
                                        },
                                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF0284C7)),
                                        modifier = Modifier.weight(1.3f),
                                    ) {
                                        Text(if (measuredHeightM == null) "Zmierz sufit ↑" else "Popraw sufit ↑")
                                    }
                                }
                            }
                        }

                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            OutlinedButton(onClick = onCancel, modifier = Modifier.weight(1f)) {
                                Text("Anuluj")
                            }
                            if (!polygonClosed && cornerCount >= 3 && !measuringCeiling) {
                                OutlinedButton(
                                    onClick = {
                                        val pts = currentCorners2D()
                                        if (pts.size < 3) return@OutlinedButton
                                        if (ArProjectionMath.hasSelfIntersection2D(pts)) {
                                            errorMsg = "Nie można zamknąć bryły — krawędzie się przecinają. Cofnij ostatni róg."
                                            return@OutlinedButton
                                        }
                                        errorMsg = null
                                        polygonClosed = true
                                        polygonClosedFlag.set(true)
                                        statusMsg = "Bryła zamknięta — możesz zmierzyć sufit ↑ lub zapisać."
                                    },
                                    modifier = Modifier.weight(1f),
                                ) {
                                    Text("Zamknij")
                                }
                            }
                            Button(
                                onClick = {
                                    val pts = currentCorners2D()
                                    if (pts.size < 3) return@Button
                                    if (ArProjectionMath.hasSelfIntersection2D(pts)) {
                                        errorMsg = "Nie można zapisać — krawędzie bryły się przecinają."
                                        return@Button
                                    }
                                    errorMsg = null
                                    onSaveResult(ArCaptureResult(cornersM = pts, heightM = measuredHeightM))
                                },
                                enabled = cornerCount >= 3 && !measuringCeiling && !selfIntersects,
                                modifier = Modifier.weight(1f),
                            ) {
                                Text("Zapisz ($cornerCount)")
                            }
                        }
                    }
                }
            }

            if (floorDialogOpen) {
                AlertDialog(
                    onDismissRequest = {
                        floorDialogOpen = false
                        floorDialogError = null
                    },
                    title = { Text("Ustaw poziom podłogi", style = MaterialTheme.typography.titleMedium) },
                    text = {
                        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text(
                                "Gdy podłoga jest ciemna lub gładka (0 płaszczyzn), ustaw jej poziom ręcznie — wtedy celownik złapie każdy narożnik pokoju:",
                                style = MaterialTheme.typography.bodySmall,
                            )
                            OutlinedTextField(
                                value = phoneHeightRaw,
                                onValueChange = { phoneHeightRaw = it; floorDialogError = null },
                                label = { Text("Wysokość telefonu nad podłogą [m]") },
                                placeholder = { Text("zmierz Parkside w dół, np. 1,25") },
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            Button(
                                onClick = {
                                    val h = CaptureInputParser.parsePositiveDecimal(phoneHeightRaw)
                                    if (h == null || h < 0.15 || h > 2.50) {
                                        floorDialogError = "Wpisz wysokość z dalmierza w zakresie 0,15 – 2,50 m."
                                        return@Button
                                    }
                                    calibrateFloorOffsetMRef.set(h)
                                    floorDialogOpen = false
                                    floorDialogError = null
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text("Ustaw poziom wg Parkside")
                            }
                            OutlinedButton(
                                onClick = {
                                    calibrateFloorOffsetMRef.set(0.0)
                                    floorDialogOpen = false
                                    floorDialogError = null
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text("Telefon leży płasko na podłodze (0,00 m)")
                            }
                            if (manualFloorCalibrated) {
                                TextButton(
                                    onClick = {
                                        manualFloorYRef.set(null)
                                        manualFloorCalibrated = false
                                        statusMsg = "Zresetowano ręczny poziom podłogi — wrócono do trybu auto."
                                        floorDialogOpen = false
                                        floorDialogError = null
                                    },
                                ) {
                                    Text("Resetuj ręczny poziom podłogi")
                                }
                            }
                            floorDialogError?.let { err ->
                                Text(err, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    },
                    confirmButton = {},
                    dismissButton = {
                        TextButton(
                            onClick = {
                                floorDialogOpen = false
                                floorDialogError = null
                            },
                        ) { Text("Zamknij") }
                    },
                )
            }
        }
    }
}

private class ArWireframeRenderer(
    private val context: Context,
    private val sessionLock: Any,
    private val sessionProvider: () -> Session?,
    private val cornerNodes: MutableList<CornerNode>,
    private val captureCornerRequested: AtomicBoolean,
    private val pendingTapNorm: AtomicReference<Pair<Float, Float>?>,
    private val captureCeilingRequested: AtomicBoolean,
    private val manualFloorYRef: AtomicReference<Double?>,
    private val calibrateFloorOffsetMRef: AtomicReference<Double?>,
    private val measuringCeilingFlag: AtomicBoolean,
    private val polygonClosedFlag: AtomicBoolean,
    private val onManualFloorChanged: (calibrated: Boolean, msg: String) -> Unit,
    private val onCornerAdded: (List<Point3D>, snappedClosed: Boolean, approxStart: Boolean) -> Unit,
    private val onCeilingMeasured: (cornerIdx: Int, heightM: Double) -> Unit,
    private val onOverlayFrame: (ArOverlaySnapshot) -> Unit,
    private val onStatus: (String) -> Unit,
    private val onError: (String) -> Unit,
) : GLSurfaceView.Renderer {
    private val displayManager: DisplayManager? =
        context.getSystemService(Context.DISPLAY_SERVICE) as? DisplayManager

    private var textureId = -1
    private var textureBoundSession: Session? = null
    private var program = 0
    private var posAttr = 0
    private var texAttr = 0
    private var texUniform = 0
    private var viewW = 1
    private var viewH = 1
    private var lastDisplayRotation = -1
    private var lastGeomW = -1
    private var lastGeomH = -1
    private var lastPlaneMsgMs = 0L
    private var lastOverlayEmitMs = 0L
    private var lastErrorReported: String? = null

    private val viewMatrix = FloatArray(16)
    private val projMatrix = FloatArray(16)
    private val recentFloorCloud = ArrayDeque<Point3D>(320)
    private var cachedAutoFloorY: Double? = null

    private val quadVerts: FloatBuffer = ByteBuffer.allocateDirect(8 * 4)
        .order(ByteOrder.nativeOrder()).asFloatBuffer().apply {
            put(floatArrayOf(-1f, -1f, 1f, -1f, -1f, 1f, 1f, 1f))
            position(0)
        }
    private val texVerts: FloatBuffer = ByteBuffer.allocateDirect(8 * 4)
        .order(ByteOrder.nativeOrder()).asFloatBuffer().apply {
            put(floatArrayOf(0f, 1f, 1f, 1f, 0f, 0f, 1f, 0f))
            position(0)
        }

    private fun currentDisplayRotation(): Int {
        return try {
            displayManager?.getDisplay(Display.DEFAULT_DISPLAY)?.rotation ?: AndroidSurface.ROTATION_0
        } catch (_: Throwable) {
            AndroidSurface.ROTATION_0
        }
    }

    private fun syncDisplayGeometryIfNeeded(session: Session) {
        val rot = currentDisplayRotation()
        if (rot != lastDisplayRotation || viewW != lastGeomW || viewH != lastGeomH) {
            session.setDisplayGeometry(rot, viewW, viewH)
            lastDisplayRotation = rot
            lastGeomW = viewW
            lastGeomH = viewH
        }
    }

    override fun onSurfaceCreated(gl: GL10?, config: EGLConfig?) {
        val textures = IntArray(1)
        GLES20.glGenTextures(1, textures, 0)
        textureId = textures[0]
        textureBoundSession = null
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, textureId)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        program = buildProgram()
        posAttr = GLES20.glGetAttribLocation(program, "a_Position")
        texAttr = GLES20.glGetAttribLocation(program, "a_TexCoord")
        texUniform = GLES20.glGetUniformLocation(program, "sTexture")
        lastDisplayRotation = -1
    }

    override fun onSurfaceChanged(gl: GL10?, width: Int, height: Int) {
        viewW = width.coerceAtLeast(1)
        viewH = height.coerceAtLeast(1)
        GLES20.glViewport(0, 0, viewW, viewH)
        lastDisplayRotation = -1
        synchronized(sessionLock) {
            try {
                sessionProvider()?.let(::syncDisplayGeometryIfNeeded)
            } catch (t: Throwable) {
                reportErrorOnce("Błąd geometrii obrazu ARCore: ${t.javaClass.simpleName}")
            }
        }
    }

    override fun onDrawFrame(gl: GL10?) {
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT or GLES20.GL_DEPTH_BUFFER_BIT)
        synchronized(sessionLock) {
            val session = sessionProvider() ?: return
            if (textureId == -1) return
            try {
                if (textureBoundSession !== session) {
                    session.setCameraTextureName(textureId)
                    textureBoundSession = session
                }
                syncDisplayGeometryIfNeeded(session)
                val frame = session.update()
                if (frame.timestamp == 0L) return

                quadVerts.rewind()
                texVerts.rewind()
                frame.transformCoordinates2d(
                    Coordinates2d.OPENGL_NORMALIZED_DEVICE_COORDINATES,
                    quadVerts,
                    Coordinates2d.TEXTURE_NORMALIZED,
                    texVerts,
                )
                GLES20.glDepthMask(false)
                GLES20.glDisable(GLES20.GL_DEPTH_TEST)
                GLES20.glUseProgram(program)
                GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
                GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, textureId)
                GLES20.glUniform1i(texUniform, 0)
                quadVerts.rewind()
                GLES20.glEnableVertexAttribArray(posAttr)
                GLES20.glVertexAttribPointer(posAttr, 2, GLES20.GL_FLOAT, false, 0, quadVerts)
                texVerts.rewind()
                GLES20.glEnableVertexAttribArray(texAttr)
                GLES20.glVertexAttribPointer(texAttr, 2, GLES20.GL_FLOAT, false, 0, texVerts)
                GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
                GLES20.glDisableVertexAttribArray(posAttr)
                GLES20.glDisableVertexAttribArray(texAttr)
                GLES20.glDepthMask(true)

                // Keep anchored corners aligned with refined ARCore world map
                for (node in cornerNodes) {
                    val a = node.anchor ?: continue
                    if (a.trackingState == TrackingState.TRACKING) {
                        val p = a.pose
                        node.point = Point3D(p.tx().toDouble(), p.ty().toDouble(), p.tz().toDouble())
                    }
                }
                var liveCorners = cornerNodes.map { it.point }

                val camera = frame.camera
                val isTracking = camera.trackingState == TrackingState.TRACKING
                val trackingLabel = if (isTracking) {
                    "OK"
                } else {
                    if (camera.trackingFailureReason == TrackingFailureReason.BAD_STATE) {
                        recentFloorCloud.clear()
                        cachedAutoFloorY = null
                        if (liveCorners.isEmpty() && manualFloorYRef.getAndSet(null) != null) {
                            onManualFloorChanged(false, "Śledzenie ARCore zresetowane — ustaw poziom podłogi ponownie.")
                        }
                    }
                    trackingFailureLabelPl(camera.trackingFailureReason)
                }

                // Handle manual floor calibration request ("Ustaw podłogę" via Parkside offset or phone-on-floor)
                val requestedFloorOffset = calibrateFloorOffsetMRef.getAndSet(null)
                if (requestedFloorOffset != null) {
                    if (isTracking) {
                        val floorY = camera.pose.ty().toDouble() - requestedFloorOffset
                        manualFloorYRef.set(floorY)
                        val msg = if (requestedFloorOffset <= 1e-4) {
                            "Zapisano poziom podłogi (z pozycji telefonu). Podnieś telefon i stawiaj rogi!"
                        } else {
                            String.format(
                                Locale.forLanguageTag("pl-PL"),
                                "Zapisano poziom podłogi (-%.2f m z Parkside). Teraz stawiaj rogi pokoju!",
                                requestedFloorOffset,
                            )
                        }
                        onManualFloorChanged(true, msg)
                    } else {
                        onStatus("Poczekaj aż Śledz.: OK (poruszaj lekko telefonem), zanim ustawisz podłogę.")
                    }
                }

                // Collect upward-facing floor planes only (never ceilings!)
                val floorPlanes = session.getAllTrackables(Plane::class.java).filter {
                    it.trackingState == TrackingState.TRACKING &&
                        it.type == Plane.Type.HORIZONTAL_UPWARD_FACING &&
                        it.subsumedBy == null
                }

                // Accumulate high-confidence 3D SLAM points for automatic floor-level consensus when 0 planes exist
                val now = System.currentTimeMillis()
                val shouldEmitOverlay = now - lastOverlayEmitMs >= 33L
                val (frameFeaturePts, totalFeaturePts) = if (isTracking && (shouldEmitOverlay || floorPlanes.isEmpty())) {
                    extractFeaturePoints(frame)
                } else {
                    emptyList<Point3D>() to 0
                }
                if (isTracking && floorPlanes.isEmpty() && frameFeaturePts.isNotEmpty()) {
                    val camY = camera.pose.ty().toDouble()
                    val minBandY = camY - 2.30
                    val maxBandY = camY - 0.45
                    for (pt in frameFeaturePts) {
                        if (pt.y in minBandY..maxBandY) {
                            if (recentFloorCloud.size >= 300) recentFloorCloud.removeFirst()
                            recentFloorCloud.addLast(pt)
                        }
                    }
                    cachedAutoFloorY = ArProjectionMath.estimateFloorYFromPointCloud(
                        points = recentFloorCloud,
                        cameraY = camY,
                    )
                }

                val hasAnchoredFloor = liveCorners.isNotEmpty()
                val manualFloorY = manualFloorYRef.get()
                val planeFloorY = floorPlanes.minOfOrNull { it.centerPose.ty().toDouble() }
                val effectiveFloorY: Double?
                val floorModePl: String
                when {
                    hasAnchoredFloor -> {
                        effectiveFloorY = liveCorners.first().y
                        floorModePl = "róg #0"
                    }
                    manualFloorY != null -> {
                        effectiveFloorY = manualFloorY
                        floorModePl = "ręczna"
                    }
                    planeFloorY != null -> {
                        effectiveFloorY = planeFloorY
                        floorModePl = "płaszcz."
                    }
                    cachedAutoFloorY != null -> {
                        effectiveFloorY = cachedAutoFloorY
                        floorModePl = "chmura 3D"
                    }
                    else -> {
                        effectiveFloorY = null
                        floorModePl = "brak"
                    }
                }

                var vp: FloatArray? = null
                var liveCeilingPair: Pair<Int, Double>? = null
                if (isTracking) {
                    camera.getViewMatrix(viewMatrix, 0)
                    camera.getProjectionMatrix(projMatrix, 0, 0.05f, 50.0f)
                    vp = ArProjectionMath.multiplyMat4(projMatrix, viewMatrix)

                    if (measuringCeilingFlag.get() && liveCorners.isNotEmpty()) {
                        val pose = camera.pose
                        val zAxis = pose.zAxis
                        val origin = Point3D(pose.tx().toDouble(), pose.ty().toDouble(), pose.tz().toDouble())
                        val forward = Point3D(-zAxis[0].toDouble(), -zAxis[1].toDouble(), -zAxis[2].toDouble())
                        liveCeilingPair = ArProjectionMath.estimateBestCeilingHeight(liveCorners, origin, forward)
                    }
                }

                // Handle either button center-reticle capture OR direct tap on camera screen
                val tapNorm = pendingTapNorm.getAndSet(null)
                val wantButtonCapture = captureCornerRequested.getAndSet(false)
                val wantCornerCapture = wantButtonCapture || tapNorm != null
                val wantCeilingCapture = captureCeilingRequested.getAndSet(false)

                var reticlePt: Point3D? = null
                var planeLocked = false
                var snapClose = false
                var hitSourcePl = "brak"

                if (!polygonClosedFlag.get() && !measuringCeilingFlag.get() && isTracking && vp != null) {
                    fun addCornerFromResolved(resolved: ResolvedFloorHit) {
                        val pt = resolved.point
                        val shouldSnap = liveCorners.isNotEmpty() &&
                            ArProjectionMath.isSnapToFirst(liveCorners.first(), pt, liveCorners.size)
                        if (shouldSnap) {
                            if (ArProjectionMath.hasSelfIntersection2D(liveCorners.map(ArProjectionMath::toFloorPoint2D))) {
                                onStatus("Nie można zamknąć bryły — krawędzie się przecinają. Cofnij ostatni róg.")
                            } else {
                                polygonClosedFlag.set(true)
                                onCornerAdded(liveCorners, true, false)
                            }
                        } else {
                            if (cornerNodes.size >= 40) {
                                onStatus("Osiągnięto limit 40 narożników (zgodnie z formatem PC). Zamknij lub zapisz bryłę.")
                                return
                            }
                            val anchor = resolved.createAnchor(session)
                            cornerNodes.add(CornerNode(point = pt, anchor = anchor))
                            liveCorners = cornerNodes.map { it.point }
                            onCornerAdded(liveCorners, false, resolved.isApproximate && liveCorners.size == 1)
                        }
                    }

                    val cameraY = camera.pose.ty().toDouble()
                    // Always resolve center reticle when emitting overlay or pressing bottom button
                    if (wantButtonCapture || shouldEmitOverlay) {
                        val centerHit = resolveFloorHit(
                            frame = frame,
                            sx = viewW * 0.5f,
                            sy = viewH * 0.5f,
                            viewW = viewW.toFloat(),
                            viewH = viewH.toFloat(),
                            vp = vp,
                            effectiveFloorY = effectiveFloorY,
                            hasAnchoredFloor = hasAnchoredFloor,
                            hasLockedFloor = hasAnchoredFloor || manualFloorY != null,
                            cameraY = cameraY,
                        )
                        if (centerHit != null) {
                            reticlePt = centerHit.point
                            planeLocked = true
                            hitSourcePl = centerHit.sourceLabelPl
                            snapClose = liveCorners.isNotEmpty() &&
                                ArProjectionMath.isSnapToFirst(liveCorners.first(), reticlePt, liveCorners.size)
                            if (wantButtonCapture) {
                                addCornerFromResolved(centerHit)
                            }
                        } else if (wantButtonCapture) {
                            onStatus(
                                if (floorPlanes.isEmpty()) {
                                    "Brak wykrytej podłogi (0 płaszcz., śledz.: $trackingLabel) — skieruj kamerę w dół i kołysz powoli."
                                } else {
                                    "Celownik nie trafia w podłogę — skieruj + niżej na krawędź ściany i podłogi."
                                },
                            )
                        }
                    }

                    // Direct screen tap only when center-button capture was not triggered in this same frame
                    if (!wantButtonCapture && tapNorm != null) {
                        val tapHit = resolveFloorHit(
                            frame = frame,
                            sx = tapNorm.first * viewW,
                            sy = tapNorm.second * viewH,
                            viewW = viewW.toFloat(),
                            viewH = viewH.toFloat(),
                            vp = vp,
                            effectiveFloorY = effectiveFloorY,
                            hasAnchoredFloor = hasAnchoredFloor,
                            hasLockedFloor = hasAnchoredFloor || manualFloorY != null,
                            cameraY = cameraY,
                        )
                        if (tapHit != null) {
                            hitSourcePl = tapHit.sourceLabelPl
                            addCornerFromResolved(tapHit)
                        } else {
                            onStatus(
                                if (floorPlanes.isEmpty()) {
                                    "Brak wykrytej podłogi — poruszaj telefonem nad podłogą, aż pojawi się niebieska siatka."
                                } else {
                                    "Dotknij narożnika na podłodze (poniżej linii horyzontu)."
                                },
                            )
                        }
                    }
                } else if (wantCornerCapture && !isTracking) {
                    onStatus(
                        if (liveCorners.isNotEmpty()) {
                            "Utracono orientację (np. we wnęce) — spójrz na chwilę na poprzednią ścianę, aby ARCore odzyskało mapę."
                        } else {
                            "ARCore śledzenie wstrzymane: $trackingLabel — popraw światło lub ruch telefonu."
                        },
                    )
                } else if (wantCeilingCapture) {
                    if (liveCeilingPair != null) {
                        onCeilingMeasured(liveCeilingPair.first, liveCeilingPair.second)
                    } else {
                        onStatus("Skieruj + na krawędź ściany i sufitu nad jednym z narożników.")
                    }
                }

                if (shouldEmitOverlay) {
                    lastOverlayEmitMs = now
                    val planePolys = if (isTracking && vp != null) {
                        extractPlanePolygons(floorPlanes)
                    } else {
                        emptyList()
                    }
                    onOverlayFrame(
                        ArOverlaySnapshot(
                            corners = liveCorners,
                            planePolygons = planePolys,
                            featurePoints = if (floorPlanes.isEmpty()) frameFeaturePts else emptyList(),
                            featurePointCount = totalFeaturePts,
                            reticlePoint = reticlePt,
                            hasPlaneLock = planeLocked,
                            snapToClose = snapClose,
                            vpMatrix = vp,
                            viewW = viewW.toFloat(),
                            viewH = viewH.toFloat(),
                            liveCeilingCornerIdx = liveCeilingPair?.first,
                            liveCeilingHeightM = liveCeilingPair?.second,
                            floorPlaneCount = floorPlanes.size,
                            floorModePl = floorModePl,
                            trackingLabelPl = trackingLabel,
                            hitSourcePl = hitSourcePl,
                            isTracking = isTracking,
                            hitIsApproximate = (hitSourcePl == "szybki AR"),
                            recessTrackingLost = (!isTracking && liveCorners.isNotEmpty()),
                        ),
                    )
                }

                if (!planeLocked && liveCorners.isEmpty() && now - lastPlaneMsgMs > 1800L) {
                    lastPlaneMsgMs = now
                    if (!isTracking) {
                        onStatus("Śledzenie: $trackingLabel — powoli przesuwaj telefon nad oświetloną podłogą.")
                    } else if (effectiveFloorY == null) {
                        onStatus("Szukam podłogi... (poruszaj wolno telefonem albo kliknij „Ustaw podłogę”)")
                    }
                }
            } catch (t: Throwable) {
                reportErrorOnce("Błąd kamery/ARCore: ${t.javaClass.simpleName}. Użyj trybu 2D palcem lub Parkside.")
            }
        }
    }

    private class ResolvedFloorHit(
        val point: Point3D,
        val sourceLabelPl: String,
        val isApproximate: Boolean = false,
        private val anchorFactory: (Session) -> Anchor?,
    ) {
        fun createAnchor(session: Session): Anchor? = try {
            anchorFactory(session)
        } catch (_: Throwable) {
            null
        }
    }

    /**
     * 4-tier magicplan-style floor hit resolution:
     * 1) Exact upward-facing plane inside detected polygon (`płaszczyzna`)
     * 2) Extended infinite floor plane (ARCore hit outside polygon OR raycast to `y = floorY`,
     *    tightened to ±0.08 m once floor is locked so niches/recesses stay coplanar!)
     * 3) Real tracked 3D SLAM feature point below camera (`punkt 3D`).
     * 4) ARCore Instant Placement `LOCAL_Y_UP` fallback (`szybki AR`, flagged approximate).
     */
    private fun resolveFloorHit(
        frame: com.google.ar.core.Frame,
        sx: Float,
        sy: Float,
        viewW: Float,
        viewH: Float,
        vp: FloatArray,
        effectiveFloorY: Double?,
        hasAnchoredFloor: Boolean,
        hasLockedFloor: Boolean,
        cameraY: Double,
    ): ResolvedFloorHit? {
        val hits = try {
            frame.hitTest(sx, sy)
        } catch (_: Throwable) {
            emptyList()
        }
        val planeTolM = if (hasLockedFloor) {
            ArProjectionMath.FLOOR_Y_STRICT_TOL_M
        } else {
            ArProjectionMath.FLOOR_Y_INITIAL_TOL_M
        }

        // Tier 1: exact detected upward-facing floor plane polygon
        val polyHit = hits.firstOrNull { hr ->
            val t = hr.trackable
            t is Plane &&
                t.type == Plane.Type.HORIZONTAL_UPWARD_FACING &&
                t.trackingState == TrackingState.TRACKING &&
                t.isPoseInPolygon(hr.hitPose) &&
                (!hasLockedFloor || effectiveFloorY == null || abs(hr.hitPose.ty().toDouble() - effectiveFloorY) <= planeTolM)
        }
        if (polyHit != null) {
            val p = polyHit.hitPose
            val clampedY = if (hasLockedFloor && effectiveFloorY != null) effectiveFloorY else p.ty().toDouble()
            val pt = Point3D(p.tx().toDouble(), clampedY, p.tz().toDouble())
            return ResolvedFloorHit(
                point = pt,
                sourceLabelPl = "płaszczyzna",
                anchorFactory = { s ->
                    if (hasLockedFloor && effectiveFloorY != null) {
                        s.createAnchor(Pose.makeTranslation(pt.x.toFloat(), pt.y.toFloat(), pt.z.toFloat()))
                    } else {
                        polyHit.createAnchor()
                    }
                },
            )
        }

        // Tier 2a: ARCore infinite upward plane hit (outside polygon — covers dim room corners!)
        val extPlaneHit = hits.firstOrNull { hr ->
            val t = hr.trackable
            t is Plane &&
                t.type == Plane.Type.HORIZONTAL_UPWARD_FACING &&
                t.trackingState == TrackingState.TRACKING &&
                (effectiveFloorY == null || abs(hr.hitPose.ty().toDouble() - effectiveFloorY) <= planeTolM)
        }
        if (extPlaneHit != null) {
            val p = extPlaneHit.hitPose
            val clampedY = if (hasLockedFloor && effectiveFloorY != null) effectiveFloorY else p.ty().toDouble()
            val pt = Point3D(p.tx().toDouble(), clampedY, p.tz().toDouble())
            return ResolvedFloorHit(
                point = pt,
                sourceLabelPl = "przedłuż. podłogi",
                anchorFactory = { s ->
                    if (hasLockedFloor && effectiveFloorY != null) {
                        s.createAnchor(Pose.makeTranslation(pt.x.toFloat(), pt.y.toFloat(), pt.z.toFloat()))
                    } else {
                        extPlaneHit.createAnchor()
                    }
                },
            )
        }

        // Tier 2b: direct mathematical ray intersection with locked floorY plane
        if (effectiveFloorY != null) {
            val ray = ArProjectionMath.screenPointToWorldRay(sx, sy, viewW, viewH, vp)
            if (ray != null) {
                val pt = ArProjectionMath.intersectRayWithHorizontalPlane(
                    rayOrigin = ray.first,
                    rayDir = ray.second,
                    planeY = effectiveFloorY,
                )
                if (pt != null) {
                    return ResolvedFloorHit(
                        point = pt,
                        sourceLabelPl = "rzut podłogi",
                        anchorFactory = { s ->
                            s.createAnchor(Pose.makeTranslation(pt.x.toFloat(), pt.y.toFloat(), pt.z.toFloat()))
                        },
                    )
                }
            }
        }

        // Tier 3: real tracked 3D SLAM feature point fallback before any floor plane is established
        // (must lie below camera — never ceiling/upper wall, zero fabricated distances!)
        if (!hasAnchoredFloor && effectiveFloorY == null) {
            val ptHit = hits.firstOrNull { hr ->
                val t = hr.trackable
                t is Point &&
                    t.trackingState == TrackingState.TRACKING &&
                    hr.distance in 0.25f..10.0f &&
                    hr.hitPose.ty().toDouble() < cameraY - 0.30
            }
            if (ptHit != null) {
                val p = ptHit.hitPose
                return ResolvedFloorHit(
                    point = Point3D(p.tx().toDouble(), p.ty().toDouble(), p.tz().toDouble()),
                    sourceLabelPl = "punkt 3D",
                    anchorFactory = { ptHit.createAnchor() },
                )
            }

            // Tier 4: ARCore Instant Placement (LOCAL_Y_UP) fallback when 0 planes & no cloud lock yet.
            // Tagged UNVERIFIED (source="arcore") and refined by ARCore Anchor as the user moves.
            val instantHits = try {
                frame.hitTestInstantPlacement(sx, sy, 2.0f)
            } catch (_: Throwable) {
                emptyList()
            }
            val instHit = instantHits.firstOrNull { hr ->
                val t = hr.trackable
                t is InstantPlacementPoint &&
                    t.trackingState == TrackingState.TRACKING &&
                    hr.hitPose.ty().toDouble() < cameraY - 0.25
            }
            if (instHit != null) {
                val p = instHit.hitPose
                return ResolvedFloorHit(
                    point = Point3D(p.tx().toDouble(), p.ty().toDouble(), p.tz().toDouble()),
                    sourceLabelPl = "szybki AR",
                    isApproximate = true,
                    anchorFactory = { instHit.createAnchor() },
                )
            }
        }
        return null
    }

    private fun extractFeaturePoints(frame: com.google.ar.core.Frame): Pair<List<Point3D>, Int> {
        return try {
            frame.acquirePointCloud().use { pc ->
                val buf = pc.points
                val base = buf.position()
                val total = buf.remaining() / 4
                if (total <= 0) return emptyList<Point3D>() to 0
                val out = mutableListOf<Point3D>()
                var i = 0
                while (i < total && out.size < 120) {
                    val idx = base + i * 4
                    val x = buf.get(idx)
                    val y = buf.get(idx + 1)
                    val z = buf.get(idx + 2)
                    val conf = buf.get(idx + 3)
                    if (conf >= 0.30f && x.isFinite() && y.isFinite() && z.isFinite()) {
                        out.add(Point3D(x.toDouble(), y.toDouble(), z.toDouble()))
                    }
                    i += 1
                }
                out to total
            }
        } catch (_: Throwable) {
            emptyList<Point3D>() to 0
        }
    }

    private fun extractPlanePolygons(floorPlanes: List<Plane>): List<List<Point3D>> {
        val out = mutableListOf<List<Point3D>>()
        val localPt = FloatArray(3)
        val worldPt = FloatArray(3)
        for (plane in floorPlanes.take(4)) {
            val polyBuf = plane.polygon?.duplicate() ?: continue
            val vertCount = polyBuf.limit() / 2
            if (vertCount < 3) continue
            val step = (vertCount / 24).coerceAtLeast(1)
            val pts = mutableListOf<Point3D>()
            val pose = plane.centerPose
            var i = 0
            while (i < vertCount) {
                localPt[0] = polyBuf.get(i * 2)
                localPt[1] = 0f
                localPt[2] = polyBuf.get(i * 2 + 1)
                pose.transformPoint(localPt, 0, worldPt, 0)
                pts.add(Point3D(worldPt[0].toDouble(), worldPt[1].toDouble(), worldPt[2].toDouble()))
                i += step
            }
            if (pts.size >= 3) out.add(pts)
        }
        return out
    }

    private fun trackingFailureLabelPl(reason: TrackingFailureReason): String = when (reason) {
        TrackingFailureReason.NONE -> "inicjalizacja"
        TrackingFailureReason.BAD_STATE -> "błąd stanu"
        TrackingFailureReason.INSUFFICIENT_LIGHT -> "za ciemno"
        TrackingFailureReason.EXCESSIVE_MOTION -> "za szybko"
        TrackingFailureReason.INSUFFICIENT_FEATURES -> "mało detali"
        TrackingFailureReason.CAMERA_UNAVAILABLE -> "kamera zajęta"
    }

    private fun reportErrorOnce(msg: String) {
        if (lastErrorReported != msg) {
            lastErrorReported = msg
            onError(msg)
        }
    }

    private fun buildProgram(): Int {
        val vsCode = """
            attribute vec4 a_Position;
            attribute vec2 a_TexCoord;
            varying vec2 v_TexCoord;
            void main() {
                gl_Position = a_Position;
                v_TexCoord = a_TexCoord;
            }
        """.trimIndent()
        val fsCode = """
            #extension GL_OES_EGL_image_external : require
            precision mediump float;
            varying vec2 v_TexCoord;
            uniform samplerExternalOES sTexture;
            void main() {
                gl_FragColor = texture2D(sTexture, v_TexCoord);
            }
        """.trimIndent()
        val vs = GLES20.glCreateShader(GLES20.GL_VERTEX_SHADER).also {
            GLES20.glShaderSource(it, vsCode)
            GLES20.glCompileShader(it)
        }
        val fs = GLES20.glCreateShader(GLES20.GL_FRAGMENT_SHADER).also {
            GLES20.glShaderSource(it, fsCode)
            GLES20.glCompileShader(it)
        }
        return GLES20.glCreateProgram().also {
            GLES20.glAttachShader(it, vs)
            GLES20.glAttachShader(it, fs)
            GLES20.glLinkProgram(it)
        }
    }
}
