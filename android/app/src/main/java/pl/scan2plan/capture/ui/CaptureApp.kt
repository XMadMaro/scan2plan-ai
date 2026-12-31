package pl.scan2plan.capture.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import androidx.compose.foundation.Image
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SecondaryTabRow
import androidx.compose.material3.Surface
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import pl.scan2plan.capture.BuildConfig
import pl.scan2plan.capture.ar.ArCaptureResult
import pl.scan2plan.capture.ar.ArCoreStatus
import pl.scan2plan.capture.ar.ArProjectionMath
import pl.scan2plan.capture.audio.VoiceNoteRecorder
import pl.scan2plan.capture.bundle.CaptureBundleWriter
import pl.scan2plan.capture.model.CaptureBundle
import pl.scan2plan.capture.model.CaptureInputParser
import pl.scan2plan.capture.model.CapturedOpening
import pl.scan2plan.capture.model.CapturedRoom
import pl.scan2plan.capture.model.DeviceMetadata
import pl.scan2plan.capture.model.OpeningKind
import pl.scan2plan.capture.model.PhotoEntry
import pl.scan2plan.capture.model.Point2D
import pl.scan2plan.capture.model.RecordingEntry
import pl.scan2plan.capture.model.RoomMode
import pl.scan2plan.capture.model.StitchLink
import pl.scan2plan.capture.preview.FloorplanPreviewEngine
import pl.scan2plan.capture.preview.PreviewLinkSpec
import pl.scan2plan.capture.preview.PreviewOpeningSpec
import pl.scan2plan.capture.preview.PreviewRoomSpec
import java.io.File
import java.util.Locale

private const val MAX_PHOTOS = 50
private const val MAX_RECORDINGS = 20
private const val DRAFT_FILE_NAME = "draft_v1.json"

private data class OpeningDraft(
    val openingId: String,
    val kind: OpeningKind,
    val segmentIndex: Int,
    val distRaw: String,
    val widthRaw: String,
    val heightRaw: String = "",
    val sillRaw: String = "",
)

private data class RoomDraft(
    val roomId: String,
    val roomName: String,
    val mode: RoomMode,
    val widthRaw: String = "",
    val lengthRaw: String = "",
    val heightRaw: String = "",
    val sidesRaw: String = "",
    val diagonalsRaw: String = "",
    val triSideInputs: List<String> = emptyList(),
    val triDiagInputs: List<String> = emptyList(),
    val triExtraDiagsRaw: String = "",
    val arCorners: List<Point2D> = emptyList(),
    val arSideHints: List<String> = emptyList(),
    val arDiagHints: List<String> = emptyList(),
    val arHeightHint: String = "",
    val openings: List<OpeningDraft> = emptyList(),
)

private fun resolveTriangulationSlots(room: RoomDraft): Triple<List<String>, List<String>, String> {
    if (room.triSideInputs.size >= FingerSketchMath.MIN_POLYGON_CORNERS) {
        val (s, d) = FingerSketchMath.resizeTriangulationSlots(
            room.triSideInputs,
            room.triDiagInputs,
            room.triSideInputs.size,
        )
        return Triple(s, d, room.triExtraDiagsRaw)
    }
    val parsedSides = room.sidesRaw.split(';', ' ', '\n', '\t')
        .map { it.trim() }
        .filter { it.isNotEmpty() }
    val vertexCount = if (parsedSides.isEmpty()) 4 else parsedSides.size.coerceIn(
        FingerSketchMath.MIN_POLYGON_CORNERS,
        FingerSketchMath.MAX_POLYGON_CORNERS,
    )
    val sides = List(vertexCount) { idx -> parsedSides.getOrElse(idx) { "" } }
    val reqDiags = FingerSketchMath.requiredFanDiagonals(vertexCount)
    val parsedDiags = CaptureInputParser.parseDiagonals(room.diagonalsRaw).orEmpty()
    val usedKeys = mutableSetOf<Pair<Int, Int>>()
    val diagSlots = reqDiags.map { (a, b) ->
        val found = parsedDiags.firstOrNull {
            (it.fromVertexIndex == a && it.toVertexIndex == b) || (it.fromVertexIndex == b && it.toVertexIndex == a)
        }
        if (found != null) {
            usedKeys.add(minOf(a, b) to maxOf(a, b))
            String.format(Locale.forLanguageTag("pl-PL"), "%.2f", found.lengthM)
        } else {
            ""
        }
    }
    val extras = parsedDiags
        .filter { (minOf(it.fromVertexIndex, it.toVertexIndex) to maxOf(it.fromVertexIndex, it.toVertexIndex)) !in usedKeys }
        .joinToString("; ") { d ->
            "${d.fromVertexIndex}-${d.toVertexIndex}:" +
                String.format(Locale.forLanguageTag("pl-PL"), "%.2f", d.lengthM)
        }
    return Triple(sides, diagSlots, extras)
}

private data class LinkDraft(
    val linkId: String,
    val fromRoomId: String,
    val fromSegRaw: String = "1",
    val toRoomId: String,
    val toSegRaw: String = "3",
    val thicknessRaw: String = "",
    val offsetRaw: String = "0",
)

private data class PhotoDraft(
    val archivePath: String,
    val storedPath: String,
    val sizeBytes: Long,
    val elementKind: String = "general",
    val elementId: String? = null,
    val caption: String,
)

private data class RecordingDraft(
    val archivePath: String,
    val storedPath: String,
    val sizeBytes: Long,
    val durationSec: Int,
    val note: String,
)

private fun decodeThumbnail(path: String, maxDimPx: Int = 256): Bitmap? {
    return try {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(path, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        var sample = 1
        while (bounds.outWidth / sample > maxDimPx * 2 || bounds.outHeight / sample > maxDimPx * 2) {
            sample *= 2
        }
        val opts = BitmapFactory.Options().apply { inSampleSize = sample }
        BitmapFactory.decodeFile(path, opts)
    } catch (_: Throwable) {
        null
    }
}

@Composable
private fun PhotoThumbnail(path: String, modifier: Modifier = Modifier) {
    val bmp by produceState<Bitmap?>(initialValue = null, key1 = path) {
        value = withContext(Dispatchers.IO) { decodeThumbnail(path) }
    }
    if (bmp != null) {
        Image(
            bitmap = bmp!!.asImageBitmap(),
            contentDescription = "Miniatura zdjęcia",
            contentScale = ContentScale.Crop,
            modifier = modifier
                .size(64.dp)
                .clip(RoundedCornerShape(8.dp))
                .border(1.dp, Color(0xFFCBD5E1), RoundedCornerShape(8.dp)),
        )
    } else {
        Surface(
            color = Color(0xFFE2E8F0),
            shape = RoundedCornerShape(8.dp),
            modifier = modifier.size(64.dp),
        ) {
            Column(
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("JPG", style = MaterialTheme.typography.labelSmall, color = Color(0xFF475569))
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CaptureApp(
    arStatus: ArCoreStatus,
    onRequestCameraPhoto: (onCaptured: (storedPath: String, sizeBytes: Long) -> Unit) -> Unit,
    onRequestAudioPermission: (onGranted: () -> Unit) -> Unit,
    onRequestArCorners: (onCornersSaved: (ArCaptureResult) -> Unit) -> Unit,
    onRequestFingerSketch: (defaultRoomName: String, onRoomSaved: (FingerSketchResult) -> Unit) -> Unit,
    onShareZip: (fileName: String, zipBytes: ByteArray) -> Boolean,
    onSaveZipToDevice: (fileName: String, zipBytes: ByteArray) -> Boolean,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val plLocale = remember { Locale.forLanguageTag("pl-PL") }
    val draftFile = remember { File(context.filesDir, DRAFT_FILE_NAME) }
    val draftMutex = remember { Mutex() }
    val voiceRecorder = remember { VoiceNoteRecorder(context.applicationContext) }

    var tabIndex by remember { mutableIntStateOf(0) }
    var projectId by remember { mutableStateOf("MOB-001") }
    var apartmentName by remember { mutableStateOf("Inwentaryzacja mobilna") }
    var rangefinderModel by remember { mutableStateOf("Parkside") }
    var nextRoomSeq by remember { mutableIntStateOf(2) }
    var nextLinkSeq by remember { mutableIntStateOf(1) }
    var nextPhotoSeq by remember { mutableIntStateOf(1) }
    var nextRecSeq by remember { mutableIntStateOf(1) }
    var nextOpeningSeq by remember { mutableIntStateOf(1) }
    var exportBusy by remember { mutableStateOf(false) }
    var errorMsg by remember { mutableStateOf<String?>(null) }
    var infoMsg by remember { mutableStateOf<String?>(null) }
    var draftLoaded by remember { mutableStateOf(false) }
    var corruptDraftBlocked by remember { mutableStateOf(false) }

    // Voice recording UI state
    var isRecordingAudio by remember { mutableStateOf(false) }
    var recordingBusy by remember { mutableStateOf(false) }
    var recordingSec by remember { mutableIntStateOf(0) }

    // Quick Add Opening dialog state (always empty by default — AGENTS.md: never fabricate dimensions)
    var openingDialogTarget by remember { mutableStateOf<Pair<String, Int>?>(null) }
    var opKind by remember { mutableStateOf(OpeningKind.DOOR) }
    var opDistRaw by remember { mutableStateOf("") }
    var opWidthRaw by remember { mutableStateOf("") }
    var opHeightRaw by remember { mutableStateOf("") }
    var opSillRaw by remember { mutableStateOf("") }
    var openingDialogError by remember { mutableStateOf<String?>(null) }

    // Quick ARCore single-wall correction dialog state (always empty input — never pre-fills unverified length)
    var arWallEditTarget by remember { mutableStateOf<Pair<String, Int>?>(null) }
    var arWallEditRaw by remember { mutableStateOf("") }
    var arWallEditError by remember { mutableStateOf<String?>(null) }
    val roomUndoStacks = remember { mutableStateMapOf<String, List<RoomDraft>>() }

    val rooms = remember {
        mutableStateListOf(
            RoomDraft(roomId = "salon", roomName = "Salon", mode = RoomMode.RECTANGLE),
        )
    }
    val links = remember { mutableStateListOf<LinkDraft>() }
    val photos = remember { mutableStateListOf<PhotoDraft>() }
    val recordings = remember { mutableStateListOf<RecordingDraft>() }

    var selectedRoomId by remember { mutableStateOf("salon") }
    var selectedWall by remember { mutableStateOf<Pair<String, Int>?>(null) }
    var linkStartWall by remember { mutableStateOf<Pair<String, Int>?>(null) }
    var showAdvancedId by remember { mutableStateOf(false) }
    var roomIdDraft by remember { mutableStateOf("salon") }
    var roomIdError by remember { mutableStateOf<String?>(null) }

    DisposableEffect(Unit) {
        onDispose {
            if (voiceRecorder.isRecording) {
                voiceRecorder.abort()
            }
        }
    }

    LaunchedEffect(isRecordingAudio) {
        if (!isRecordingAudio) {
            recordingSec = 0
            return@LaunchedEffect
        }
        while (isRecordingAudio) {
            delay(1000L)
            recordingSec += 1
        }
    }

    // Restore persisted draft on first launch / after HyperOS process death.
    LaunchedEffect(Unit) {
        val referencedPhotos = mutableSetOf<String>()
        val referencedRecs = mutableSetOf<String>()
        var draftReadFailed = false
        try {
            val draftJson = withContext(Dispatchers.IO) {
                if (draftFile.isFile) draftFile.readText(Charsets.UTF_8) else null
            }
            if (draftJson != null) {
                val root = JSONObject(draftJson)
                projectId = root.optString("projectId", projectId)
                apartmentName = root.optString("apartmentName", apartmentName)
                rangefinderModel = root.optString("rangefinderModel", rangefinderModel)
                nextRoomSeq = root.optInt("nextRoomSeq", nextRoomSeq).coerceAtLeast(1)
                nextLinkSeq = root.optInt("nextLinkSeq", nextLinkSeq).coerceAtLeast(1)
                nextPhotoSeq = root.optInt("nextPhotoSeq", nextPhotoSeq).coerceAtLeast(1)
                nextRecSeq = root.optInt("nextRecSeq", nextRecSeq).coerceAtLeast(1)
                nextOpeningSeq = root.optInt("nextOpeningSeq", nextOpeningSeq).coerceAtLeast(1)

                val rArr = root.optJSONArray("rooms")
                if (rArr != null && rArr.length() > 0) {
                    rooms.clear()
                    for (i in 0 until rArr.length()) {
                        val o = rArr.getJSONObject(i)
                        val mode = RoomMode.entries.firstOrNull { it.wireValue == o.optString("mode") } ?: RoomMode.RECTANGLE
                        val cArr = o.optJSONArray("arCorners")
                        val pts = mutableListOf<Point2D>()
                        if (cArr != null) {
                            for (j in 0 until cArr.length()) {
                                val p = cArr.getJSONObject(j)
                                pts.add(Point2D(p.getDouble("x"), p.getDouble("y")))
                            }
                        }
                        val oArr = o.optJSONArray("openings")
                        val ops = mutableListOf<OpeningDraft>()
                        if (oArr != null) {
                            for (j in 0 until oArr.length()) {
                                val opObj = oArr.getJSONObject(j)
                                val kind = OpeningKind.entries.firstOrNull { it.wireValue == opObj.optString("kind") }
                                    ?: OpeningKind.DOOR
                                ops.add(
                                    OpeningDraft(
                                        openingId = opObj.optString("openingId"),
                                        kind = kind,
                                        segmentIndex = opObj.optInt("segmentIndex", 0),
                                        distRaw = opObj.optString("distRaw", ""),
                                        widthRaw = opObj.optString("widthRaw", ""),
                                        heightRaw = opObj.optString("heightRaw", ""),
                                        sillRaw = opObj.optString("sillRaw", ""),
                                    ),
                                )
                            }
                        }
                        val tsArr = o.optJSONArray("triSideInputs")
                        val triSides = mutableListOf<String>()
                        if (tsArr != null) {
                            for (j in 0 until tsArr.length()) triSides.add(tsArr.optString(j, ""))
                        }
                        val tdArr = o.optJSONArray("triDiagInputs")
                        val triDiags = mutableListOf<String>()
                        if (tdArr != null) {
                            for (j in 0 until tdArr.length()) triDiags.add(tdArr.optString(j, ""))
                        }
                        val shArr = o.optJSONArray("arSideHints")
                        val arSideHints = mutableListOf<String>()
                        if (shArr != null) {
                            for (j in 0 until shArr.length()) arSideHints.add(shArr.optString(j, ""))
                        }
                        val dhArr = o.optJSONArray("arDiagHints")
                        val arDiagHints = mutableListOf<String>()
                        if (dhArr != null) {
                            for (j in 0 until dhArr.length()) arDiagHints.add(dhArr.optString(j, ""))
                        }
                        rooms.add(
                            RoomDraft(
                                roomId = o.optString("roomId"),
                                roomName = o.optString("roomName"),
                                mode = mode,
                                widthRaw = o.optString("widthRaw", ""),
                                lengthRaw = o.optString("lengthRaw", ""),
                                heightRaw = o.optString("heightRaw", ""),
                                sidesRaw = o.optString("sidesRaw", ""),
                                diagonalsRaw = o.optString("diagonalsRaw", ""),
                                triSideInputs = triSides,
                                triDiagInputs = triDiags,
                                triExtraDiagsRaw = o.optString("triExtraDiagsRaw", ""),
                                arCorners = pts,
                                arSideHints = arSideHints,
                                arDiagHints = arDiagHints,
                                arHeightHint = o.optString("arHeightHint", ""),
                                openings = ops,
                            ),
                        )
                    }
                }
                val lArr = root.optJSONArray("links")
                if (lArr != null) {
                    links.clear()
                    for (i in 0 until lArr.length()) {
                        val o = lArr.getJSONObject(i)
                        links.add(
                            LinkDraft(
                                linkId = o.optString("linkId"),
                                fromRoomId = o.optString("fromRoomId"),
                                fromSegRaw = o.optString("fromSegRaw", "1"),
                                toRoomId = o.optString("toRoomId"),
                                toSegRaw = o.optString("toSegRaw", "3"),
                                thicknessRaw = o.optString("thicknessRaw", ""),
                                offsetRaw = o.optString("offsetRaw", "0"),
                            ),
                        )
                    }
                }
                val pArr = root.optJSONArray("photos")
                if (pArr != null) {
                    photos.clear()
                    for (i in 0 until pArr.length()) {
                        val o = pArr.getJSONObject(i)
                        val sp = o.optString("storedPath")
                        val f = File(sp)
                        if (sp.isNotBlank() && f.isFile && f.length() > 0L) {
                            referencedPhotos.add(f.canonicalPath)
                            val kind = o.optString("elementKind", "general")
                            val elId = if (o.isNull("elementId")) null else o.optString("elementId", "").ifBlank { null }
                            photos.add(
                                PhotoDraft(
                                    archivePath = o.optString("archivePath"),
                                    storedPath = sp,
                                    sizeBytes = f.length(),
                                    elementKind = if (kind == "room" && elId != null) "room" else "general",
                                    elementId = if (kind == "room") elId else null,
                                    caption = o.optString("caption"),
                                ),
                            )
                        }
                    }
                }
                val recArr = root.optJSONArray("recordings")
                if (recArr != null) {
                    recordings.clear()
                    for (i in 0 until recArr.length()) {
                        val o = recArr.getJSONObject(i)
                        val sp = o.optString("storedPath")
                        val f = File(sp)
                        if (sp.isNotBlank() && f.isFile && f.length() > 0L) {
                            referencedRecs.add(f.canonicalPath)
                            recordings.add(
                                RecordingDraft(
                                    archivePath = o.optString("archivePath"),
                                    storedPath = sp,
                                    sizeBytes = f.length(),
                                    durationSec = o.optInt("durationSec", 0),
                                    note = o.optString("note", "Notatka głosowa"),
                                ),
                            )
                        }
                    }
                }
                selectedRoomId = rooms.firstOrNull()?.roomId ?: ""
            }
        } catch (_: Exception) {
            draftReadFailed = true
            corruptDraftBlocked = true
            val backupName = "draft_v1.corrupt.${System.currentTimeMillis()}.json"
            withContext(Dispatchers.IO) {
                try {
                    if (draftFile.isFile) {
                        draftFile.copyTo(File(context.filesDir, backupName), overwrite = true)
                    }
                } catch (_: Exception) {
                }
            }
            errorMsg = "Uszkodzony plik szkicu (utworzono kopię $backupName). Zdjęcia i nagrania nie zostały usunięte."
        }
        if (!draftReadFailed) {
            withContext(Dispatchers.IO) {
                File(context.filesDir, "photos").takeIf { it.isDirectory }?.listFiles()?.forEach { f ->
                    if (f.isFile && f.name.startsWith("cap_") && f.canonicalPath !in referencedPhotos) {
                        f.delete()
                    }
                }
                File(context.filesDir, "recordings").takeIf { it.isDirectory }?.listFiles()?.forEach { f ->
                    if (f.isFile && f.name.startsWith("rec_") && f.canonicalPath !in referencedRecs) {
                        f.delete()
                    }
                }
            }
        }
        draftLoaded = true
    }

    suspend fun persistDraftSnapshot() {
        if (!draftLoaded || corruptDraftBlocked) return
        val obj = JSONObject()
        obj.put("projectId", projectId)
        obj.put("apartmentName", apartmentName)
        obj.put("rangefinderModel", rangefinderModel)
        obj.put("nextRoomSeq", nextRoomSeq)
        obj.put("nextLinkSeq", nextLinkSeq)
        obj.put("nextPhotoSeq", nextPhotoSeq)
        obj.put("nextRecSeq", nextRecSeq)
        obj.put("nextOpeningSeq", nextOpeningSeq)
        val rArr = JSONArray()
        for (r in rooms) {
            val ro = JSONObject()
            ro.put("roomId", r.roomId)
            ro.put("roomName", r.roomName)
            ro.put("mode", r.mode.wireValue)
            ro.put("widthRaw", r.widthRaw)
            ro.put("lengthRaw", r.lengthRaw)
            ro.put("heightRaw", r.heightRaw)
            ro.put("sidesRaw", r.sidesRaw)
            ro.put("diagonalsRaw", r.diagonalsRaw)
            val tsArr = JSONArray()
            r.triSideInputs.forEach { tsArr.put(it) }
            ro.put("triSideInputs", tsArr)
            val tdArr = JSONArray()
            r.triDiagInputs.forEach { tdArr.put(it) }
            ro.put("triDiagInputs", tdArr)
            ro.put("triExtraDiagsRaw", r.triExtraDiagsRaw)
            val cArr = JSONArray()
            for (pt in r.arCorners) {
                cArr.put(JSONObject().put("x", pt.x).put("y", pt.y))
            }
            ro.put("arCorners", cArr)
            val shArr = JSONArray()
            r.arSideHints.forEach { shArr.put(it) }
            ro.put("arSideHints", shArr)
            val dhArr = JSONArray()
            r.arDiagHints.forEach { dhArr.put(it) }
            ro.put("arDiagHints", dhArr)
            ro.put("arHeightHint", r.arHeightHint)
            val oArr = JSONArray()
            for (op in r.openings) {
                oArr.put(
                    JSONObject()
                        .put("openingId", op.openingId)
                        .put("kind", op.kind.wireValue)
                        .put("segmentIndex", op.segmentIndex)
                        .put("distRaw", op.distRaw)
                        .put("widthRaw", op.widthRaw)
                        .put("heightRaw", op.heightRaw)
                        .put("sillRaw", op.sillRaw),
                )
            }
            ro.put("openings", oArr)
            rArr.put(ro)
        }
        obj.put("rooms", rArr)
        val lArr = JSONArray()
        for (lk in links) {
            lArr.put(
                JSONObject()
                    .put("linkId", lk.linkId)
                    .put("fromRoomId", lk.fromRoomId)
                    .put("fromSegRaw", lk.fromSegRaw)
                    .put("toRoomId", lk.toRoomId)
                    .put("toSegRaw", lk.toSegRaw)
                    .put("thicknessRaw", lk.thicknessRaw)
                    .put("offsetRaw", lk.offsetRaw),
            )
        }
        obj.put("links", lArr)
        val pArr = JSONArray()
        for (ph in photos) {
            pArr.put(
                JSONObject()
                    .put("archivePath", ph.archivePath)
                    .put("storedPath", ph.storedPath)
                    .put("elementKind", ph.elementKind)
                    .put("elementId", ph.elementId ?: JSONObject.NULL)
                    .put("caption", ph.caption),
            )
        }
        obj.put("photos", pArr)
        val recArr = JSONArray()
        for (rec in recordings) {
            recArr.put(
                JSONObject()
                    .put("archivePath", rec.archivePath)
                    .put("storedPath", rec.storedPath)
                    .put("durationSec", rec.durationSec)
                    .put("note", rec.note),
            )
        }
        obj.put("recordings", recArr)
        val payload = obj.toString()
        draftMutex.withLock {
            withContext(Dispatchers.IO) {
                val tmp = File.createTempFile("draft_", ".tmp", draftFile.parentFile)
                try {
                    tmp.outputStream().use { fos ->
                        fos.write(payload.toByteArray(Charsets.UTF_8))
                        fos.flush()
                        fos.fd.sync()
                    }
                    if (!tmp.renameTo(draftFile)) {
                        draftFile.delete()
                        check(tmp.renameTo(draftFile)) { "Nie udało się zapisać draft_v1.json." }
                    }
                } catch (_: Exception) {
                    tmp.delete()
                }
            }
        }
    }

    LaunchedEffect(
        draftLoaded,
        projectId,
        apartmentName,
        rangefinderModel,
        nextRoomSeq,
        nextLinkSeq,
        nextPhotoSeq,
        nextRecSeq,
        nextOpeningSeq,
        rooms.toList(),
        links.toList(),
        photos.toList(),
        recordings.toList(),
    ) {
        persistDraftSnapshot()
    }

    // Live 2D visual sketch computed purely from current drafts (visual preview only; PC does authoritative math).
    val previewScene = remember(rooms.toList(), links.toList()) {
        val pRooms = rooms.map { r ->
            val pOps = r.openings.mapNotNull { op ->
                val d = CaptureInputParser.parseNonNegativeDecimal(op.distRaw) ?: return@mapNotNull null
                val w = CaptureInputParser.parsePositiveDecimal(op.widthRaw) ?: return@mapNotNull null
                PreviewOpeningSpec(op.openingId, op.kind, op.segmentIndex, d, w)
            }
            PreviewRoomSpec(
                roomId = r.roomId,
                roomName = r.roomName.ifBlank { r.roomId },
                mode = r.mode,
                widthM = CaptureInputParser.parsePositiveDecimal(r.widthRaw),
                lengthM = CaptureInputParser.parsePositiveDecimal(r.lengthRaw),
                sideLengthsM = CaptureInputParser.parseSideLengths(r.sidesRaw).orEmpty(),
                diagonals = CaptureInputParser.parseDiagonals(r.diagonalsRaw)
                    .orEmpty()
                    .map { Triple(it.fromVertexIndex, it.toVertexIndex, it.lengthM) },
                cornersM = r.arCorners,
                openings = pOps,
            )
        }
        val pLinks = links.mapNotNull { lk ->
            val fSeg = lk.fromSegRaw.trim().toIntOrNull() ?: return@mapNotNull null
            val tSeg = lk.toSegRaw.trim().toIntOrNull() ?: return@mapNotNull null
            PreviewLinkSpec(
                linkId = lk.linkId,
                fromRoomId = lk.fromRoomId,
                fromSegmentIndex = fSeg,
                toRoomId = lk.toRoomId,
                toSegmentIndex = tSeg,
                offsetAlongM = CaptureInputParser.parseDecimal(lk.offsetRaw) ?: 0.0,
                wallThicknessM = CaptureInputParser.parsePositiveDecimal(lk.thicknessRaw),
            )
        }
        FloorplanPreviewEngine.buildScene(pRooms, pLinks)
    }

    val roomNamesById = remember(rooms.toList()) { rooms.associate { it.roomId to it.roomName.ifBlank { it.roomId } } }
    val activeRoomIdx = rooms.indexOfFirst { it.roomId == selectedRoomId }.let { if (it >= 0) it else 0 }
    val activeRoom = rooms.getOrNull(activeRoomIdx)
    val missingThicknessCount = links.count { CaptureInputParser.parsePositiveDecimal(it.thicknessRaw) == null }

    fun finishVoiceRecording(prefixMsg: String? = null) {
        if (recordingBusy || !voiceRecorder.isRecording) {
            isRecordingAudio = false
            return
        }
        val dur = recordingSec.coerceAtLeast(1)
        val roomLabel = activeRoom?.roomName?.ifBlank { activeRoom.roomId } ?: "Lokal"
        recordingBusy = true
        isRecordingAudio = false
        scope.launch {
            val res = withContext(Dispatchers.IO) { voiceRecorder.stop() }
            recordingBusy = false
            res.onSuccess { (file, size) ->
                val seq = nextRecSeq++
                recordings.add(
                    RecordingDraft(
                        archivePath = String.format(Locale.ROOT, "recordings/rec_%03d.m4a", seq),
                        storedPath = file.absolutePath,
                        sizeBytes = size,
                        durationSec = dur,
                        note = "Notatka głosowa #$seq ($roomLabel)",
                    ),
                )
                val base = String.format(Locale.ROOT, "rec_%03d.m4a (%ds, %d KB)", seq, dur, size / 1024)
                infoMsg = if (prefixMsg != null) "$prefixMsg ($base)" else "Zapisano notatkę głosową $base."
            }.onFailure { err ->
                errorMsg = "Nie udało się zapisać nagrania: ${err.message ?: err.javaClass.simpleName}"
            }
        }
    }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if ((event == Lifecycle.Event.ON_PAUSE || event == Lifecycle.Event.ON_STOP) && voiceRecorder.isRecording) {
                finishVoiceRecording("Zatrzymano i zapisano notatkę po przejściu w tło")
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    fun toggleVoiceRecording() {
        if (recordingBusy) return
        errorMsg = null
        if (isRecordingAudio) {
            finishVoiceRecording()
        } else {
            if (recordings.size >= MAX_RECORDINGS) {
                errorMsg = "Osiągnięto limit $MAX_RECORDINGS nagrań głosowych."
                return
            }
            onRequestAudioPermission {
                if (recordingBusy || isRecordingAudio) return@onRequestAudioPermission
                recordingBusy = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        voiceRecorder.start(
                            onMaxSizeReached = {
                                scope.launch {
                                    finishVoiceRecording("Osiągnięto limit 20 MB — zapisano notatkę")
                                }
                            },
                        )
                    }
                    recordingBusy = false
                    res.onSuccess {
                        recordingSec = 0
                        isRecordingAudio = true
                        infoMsg = "Nagrywanie notatki głosowej (OFFLINE .m4a)..."
                    }.onFailure { err ->
                        errorMsg = "Nie można uruchomić mikrofonu: ${err.message ?: err.javaClass.simpleName}"
                    }
                }
            }
        }
    }

    fun isUntouchedStarterRoom(): Boolean =
        rooms.size == 1 &&
            rooms[0].roomId == "salon" &&
            rooms[0].roomName == "Salon" &&
            rooms[0].mode == RoomMode.RECTANGLE &&
            rooms[0].widthRaw.isBlank() &&
            rooms[0].lengthRaw.isBlank() &&
            rooms[0].heightRaw.isBlank() &&
            rooms[0].sidesRaw.isBlank() &&
            rooms[0].diagonalsRaw.isBlank() &&
            rooms[0].triSideInputs.all { it.isBlank() } &&
            rooms[0].triDiagInputs.all { it.isBlank() } &&
            rooms[0].triExtraDiagsRaw.isBlank() &&
            rooms[0].arCorners.isEmpty() &&
            rooms[0].openings.isEmpty() &&
            links.isEmpty() &&
            photos.none { it.elementId == "salon" }

    fun pushRoomUndo(snapshot: RoomDraft) {
        val stack = roomUndoStacks[snapshot.roomId].orEmpty()
        roomUndoStacks[snapshot.roomId] = (stack + snapshot).takeLast(10)
    }

    fun undoLastRoomEdit(roomId: String) {
        val stack = roomUndoStacks[roomId].orEmpty()
        if (stack.isEmpty()) return
        val idx = rooms.indexOfFirst { it.roomId == roomId }
        if (idx < 0) return
        val prev = stack.last()
        if (stack.size == 1) {
            roomUndoStacks.remove(roomId)
        } else {
            roomUndoStacks[roomId] = stack.dropLast(1)
        }
        rooms[idx] = prev
        selectedRoomId = prev.roomId
        errorMsg = null
        infoMsg = "Cofnięto ostatnią zmianę w pokoju „${prev.roomName}”."
    }

    fun openArWallEditDialog(roomId: String, wallIdx: Int) {
        arWallEditRaw = ""
        arWallEditError = null
        arWallEditTarget = roomId to wallIdx
    }

    fun convertArRoomToParkside(roomId: String) {
        val idx = rooms.indexOfFirst { it.roomId == roomId }
        if (idx < 0) return
        val r = rooms[idx]
        if (r.mode != RoomMode.ARCORE_CORNERS || r.arCorners.size < 3) return
        pushRoomUndo(r)
        val n = r.arCorners.size
        val sideHints = ArProjectionMath.computeEdgeLengths2D(r.arCorners).map {
            String.format(plLocale, "%.2f", it)
        }
        val diagHints = ArProjectionMath.computeFanDiagonalLengths2D(r.arCorners).map {
            String.format(plLocale, "%.2f", it)
        }
        val reqDiagCount = FingerSketchMath.requiredFanDiagonals(n).size
        rooms[idx] = r.copy(
            mode = RoomMode.TRIANGULATION,
            heightRaw = "",
            sidesRaw = "",
            diagonalsRaw = "",
            triSideInputs = List(n) { "" },
            triDiagInputs = List(reqDiagCount) { "" },
            triExtraDiagsRaw = "",
            arCorners = emptyList(),
            arSideHints = sideHints,
            arDiagHints = diagHints,
            arHeightHint = r.heightRaw.trim(),
        )
        errorMsg = null
        infoMsg = "Przełączono „${r.roomName}” na dalmierz Parkside ($n pkt). Pola (w tym wysokość) są puste — wpisz realne wymiary z lasera (szare wartości to tylko orientacja z AR)."
    }

    fun addOrReplaceStarterRoom(newRoom: RoomDraft) {
        if (isUntouchedStarterRoom()) {
            rooms[0] = newRoom
        } else {
            rooms.add(newRoom)
        }
        selectedRoomId = newRoom.roomId
        selectedWall = null
    }

    fun openAddOpeningDialog(roomId: String, segIdx: Int, kind: OpeningKind) {
        opKind = kind
        opDistRaw = ""
        opWidthRaw = ""
        opHeightRaw = ""
        opSillRaw = ""
        openingDialogError = null
        openingDialogTarget = roomId to segIdx
    }

    fun handleCanvasWallTap(roomId: String, segIdx: Int) {
        selectedRoomId = roomId
        selectedWall = roomId to segIdx
        errorMsg = null
        if (tabIndex == 1) {
            val start = linkStartWall
            if (start == null) {
                linkStartWall = roomId to segIdx
                infoMsg = "Wybrano 1. ścianę: ${roomNamesById[roomId] ?: roomId} (#$segIdx). Dotknij ścianę innego pokoju."
            } else if (start.first == roomId) {
                linkStartWall = roomId to segIdx
                infoMsg = "Zmieniono 1. ścianę na: ${roomNamesById[roomId] ?: roomId} (#$segIdx). Wybierz drugi pokój."
            } else {
                val existingIdx = links.indexOfFirst {
                    (it.fromRoomId == start.first && it.toRoomId == roomId) ||
                        (it.fromRoomId == roomId && it.toRoomId == start.first)
                }
                if (existingIdx >= 0) {
                    val prev = links[existingIdx]
                    links[existingIdx] = prev.copy(
                        fromRoomId = start.first,
                        fromSegRaw = start.second.toString(),
                        toRoomId = roomId,
                        toSegRaw = segIdx.toString(),
                    )
                    infoMsg = "Zaktualizowano połączenie ${prev.linkId}: ${roomNamesById[start.first]} (#${start.second}) ↔ ${roomNamesById[roomId]} (#$segIdx)."
                } else {
                    val n = nextLinkSeq++
                    links.add(
                        LinkDraft(
                            linkId = "l$n",
                            fromRoomId = start.first,
                            fromSegRaw = start.second.toString(),
                            toRoomId = roomId,
                            toSegRaw = segIdx.toString(),
                            thicknessRaw = "",
                        ),
                    )
                    infoMsg = "Połączono ${roomNamesById[start.first]} (#${start.second}) ↔ ${roomNamesById[roomId]} (#$segIdx). Wpisz grubość ściany!"
                }
                linkStartWall = null
            }
        }
    }

    fun attachNewRoomToWall(fromRoomId: String, fromSegIdx: Int) {
        val n = nextRoomSeq++
        val newId = "pokoj_$n"
        rooms.add(
            RoomDraft(
                roomId = newId,
                roomName = "Pokój $n",
                mode = RoomMode.RECTANGLE,
            ),
        )
        val lSeq = nextLinkSeq++
        links.add(
            LinkDraft(
                linkId = "l$lSeq",
                fromRoomId = fromRoomId,
                fromSegRaw = fromSegIdx.toString(),
                toRoomId = newId,
                toSegRaw = "3",
                thicknessRaw = "",
            ),
        )
        selectedRoomId = newId
        selectedWall = null
        infoMsg = "Doklejono „Pokój $n” do ${roomNamesById[fromRoomId] ?: fromRoomId} (#$fromSegIdx). Wpisz wymiary pokoju i grubość ściany."
    }

    fun buildAndPackZip(isSavePicker: Boolean, onReady: (String, ByteArray) -> Boolean) {
        if (exportBusy) return
        if (isRecordingAudio) {
            errorMsg = "Zatrzymaj najpierw nagrywanie notatki głosowej."
            return
        }
        errorMsg = null
        val roomSnapshot = rooms.toList()
        val linkSnapshot = links.toList()
        val photoSnapshot = photos.toList()
        val recSnapshot = recordings.toList()
        val pid = projectId.trim()
        val aptName = apartmentName.trim()
        val rfModel = rangefinderModel.trim().ifEmpty { null }

        val builtRooms = mutableListOf<CapturedRoom>()
        for (rd in roomSnapshot) {
            val h = if (rd.heightRaw.isBlank()) null else {
                CaptureInputParser.parsePositiveDecimal(rd.heightRaw)
                    ?: run {
                        errorMsg = "Nieprawidłowa wysokość w pokoju '${rd.roomName}'."
                        return
                    }
            }
            val builtOpenings = mutableListOf<CapturedOpening>()
            for (op in rd.openings) {
                val dist = CaptureInputParser.parseNonNegativeDecimal(op.distRaw)
                val wid = CaptureInputParser.parsePositiveDecimal(op.widthRaw)
                if (dist == null || wid == null) {
                    errorMsg = "Nieprawidłowe wymiary otworu '${op.openingId}' w pokoju '${rd.roomName}'."
                    return
                }
                val opH = if (op.heightRaw.isBlank()) null else {
                    CaptureInputParser.parsePositiveDecimal(op.heightRaw)
                        ?: run {
                            errorMsg = "Nieprawidłowa wysokość otworu '${op.openingId}'."
                            return
                        }
                }
                val opSill = if (op.sillRaw.isBlank()) null else {
                    CaptureInputParser.parseNonNegativeDecimal(op.sillRaw)
                        ?: run {
                            errorMsg = "Nieprawidłowa wysokość parapetu otworu '${op.openingId}'."
                            return
                        }
                }
                builtOpenings.add(
                    CapturedOpening(
                        openingId = op.openingId,
                        openingType = op.kind,
                        segmentIndex = op.segmentIndex,
                        distanceFromStartM = dist,
                        widthM = wid,
                        heightM = opH,
                        sillHeightM = opSill,
                    ),
                )
            }
            when (rd.mode) {
                RoomMode.RECTANGLE -> {
                    val w = CaptureInputParser.parsePositiveDecimal(rd.widthRaw)
                    val l = CaptureInputParser.parsePositiveDecimal(rd.lengthRaw)
                    if (w == null || l == null) {
                        errorMsg = "Podaj dodatnią szerokość i długość w pokoju '${rd.roomName}'."
                        return
                    }
                    builtRooms.add(
                        CapturedRoom(
                            roomId = rd.roomId,
                            roomName = rd.roomName,
                            mode = RoomMode.RECTANGLE,
                            widthM = w,
                            lengthM = l,
                            heightM = h,
                            openings = builtOpenings,
                        ),
                    )
                }

                RoomMode.TRIANGULATION -> {
                    if (rd.triSideInputs.isNotEmpty() && rd.triSideInputs.any { it.isBlank() }) {
                        errorMsg = "Pokój '${rd.roomName}': uzupełnij długości wszystkich ${rd.triSideInputs.size} ścian."
                        return
                    }
                    val sides = CaptureInputParser.parseSideLengths(rd.sidesRaw)
                    if (sides == null || sides.size < 3) {
                        errorMsg = "Pokój '${rd.roomName}': podaj min. 3 dodatnie boki (np. 4,5; 3,2; 4,5; 3,2)."
                        return
                    }
                    val diags = CaptureInputParser.parseDiagonals(rd.diagonalsRaw)
                    if (diags == null) {
                        errorMsg = "Pokój '${rd.roomName}': błędny format przekątnych (np. 0-2:5,52; 1-3:5,52)."
                        return
                    }
                    val triErr = FingerSketchMath.validateFanTriangles(sides, diags)
                    if (triErr != null) {
                        errorMsg = "Pokój '${rd.roomName}': $triErr"
                        return
                    }
                    builtRooms.add(
                        CapturedRoom(
                            roomId = rd.roomId,
                            roomName = rd.roomName,
                            mode = RoomMode.TRIANGULATION,
                            sideLengthsM = sides,
                            diagonals = diags,
                            heightM = h,
                            openings = builtOpenings,
                        ),
                    )
                }

                RoomMode.ARCORE_CORNERS -> {
                    if (rd.arCorners.size < 3) {
                        errorMsg = "Pokój ARCore '${rd.roomName}' wymaga min. 3 narożników."
                        return
                    }
                    builtRooms.add(
                        CapturedRoom(
                            roomId = rd.roomId,
                            roomName = rd.roomName,
                            mode = RoomMode.ARCORE_CORNERS,
                            cornersM = rd.arCorners,
                            heightM = h,
                            source = "arcore",
                            openings = builtOpenings,
                        ),
                    )
                }
            }
        }

        val validRoomIds = builtRooms.map { it.roomId.trim() }.toSet()
        val builtLinks = mutableListOf<StitchLink>()
        for (ld in linkSnapshot) {
            val fRaw = ld.fromSegRaw.trim()
            val tRaw = ld.toSegRaw.trim()
            val fSeg = if (fRaw.all { it.isDigit() }) fRaw.toIntOrNull() else null
            val tSeg = if (tRaw.all { it.isDigit() }) tRaw.toIntOrNull() else null
            if (fSeg == null || tSeg == null) {
                errorMsg = "Indeksy odcinków w połączeniu '${ld.linkId}' muszą być liczbami >= 0."
                return
            }
            val off = if (ld.offsetRaw.isBlank()) 0.0 else {
                CaptureInputParser.parseDecimal(ld.offsetRaw)
                    ?: run {
                        errorMsg = "Nieprawidłowe przesunięcie w połączeniu '${ld.linkId}'."
                        return
                    }
            }
            val th = if (ld.thicknessRaw.isBlank()) null else {
                CaptureInputParser.parsePositiveDecimal(ld.thicknessRaw)
                    ?: run {
                        errorMsg = "Nieprawidłowa grubość ściany w połączeniu '${ld.linkId}'."
                        return
                    }
            }
            builtLinks.add(
                StitchLink(
                    linkId = ld.linkId,
                    fromRoomId = ld.fromRoomId,
                    fromSegmentIndex = fSeg,
                    toRoomId = ld.toRoomId,
                    toSegmentIndex = tSeg,
                    offsetAlongM = off,
                    wallThicknessM = th,
                ),
            )
        }

        exportBusy = true
        scope.launch {
            try {
                val (fname, zipBytes) = withContext(Dispatchers.IO) {
                    val photoEntries = photoSnapshot.map { pd ->
                        val f = File(pd.storedPath)
                        require(f.isFile) { "Brak pliku zdjęcia na urządzeniu: ${pd.archivePath}" }
                        val validLinkedRoom = pd.elementKind == "room" && pd.elementId != null && pd.elementId.trim() in validRoomIds
                        PhotoEntry(
                            archivePath = pd.archivePath,
                            bytes = f.readBytes(),
                            elementKind = if (validLinkedRoom) "room" else "general",
                            elementId = if (validLinkedRoom) pd.elementId else null,
                            caption = pd.caption,
                        )
                    }
                    val recEntries = recSnapshot.map { rd ->
                        val f = File(rd.storedPath)
                        require(f.isFile) { "Brak pliku nagrania: ${rd.archivePath}" }
                        RecordingEntry(
                            archivePath = rd.archivePath,
                            bytes = f.readBytes(),
                            note = rd.note,
                        )
                    }
                    val bundle = CaptureBundle(
                        projectId = pid,
                        apartmentName = aptName,
                        device = DeviceMetadata(
                            platform = "android",
                            deviceModel = Build.MODEL,
                            appVersion = BuildConfig.VERSION_NAME,
                            arcoreAvailable = arStatus.available,
                            hasLidar = false,
                            rangefinderModel = rfModel,
                            rangefinderHasBluetooth = false,
                        ),
                        rooms = builtRooms,
                        stitchLinks = builtLinks,
                        photos = photoEntries,
                        recordings = recEntries,
                    )
                    val zip = CaptureBundleWriter.packToZipBytes(bundle)
                    val fileName = "${CaptureInputParser.sanitizeFilenameStem(bundle.projectId)}.s2p-capture.zip"
                    fileName to zip
                }
                val dispatched = onReady(fname, zipBytes)
                if (dispatched) {
                    infoMsg = if (isSavePicker) {
                        "Otwarto okno zapisu dla $fname (${zipBytes.size / 1024} KB)."
                    } else {
                        "Udostępniono $fname (${zipBytes.size / 1024} KB)."
                    }
                }
            } catch (e: Exception) {
                errorMsg = "Błąd pakowania ZIP: ${e.message ?: e.javaClass.simpleName}"
            } finally {
                exportBusy = false
            }
        }
    }

    // Add Door / Window / Passage modal
    openingDialogTarget?.let { (targetRoomId, targetSegIdx) ->
        val roomIdx = rooms.indexOfFirst { it.roomId == targetRoomId }
        val wallLen = previewScene.rooms
            .firstOrNull { it.roomId == targetRoomId }
            ?.segments
            ?.firstOrNull { it.index == targetSegIdx }
            ?.lengthM
        AlertDialog(
            onDismissRequest = {
                openingDialogTarget = null
                openingDialogError = null
            },
            title = {
                Text(
                    "Dodaj otwór — ${roomNamesById[targetRoomId] ?: targetRoomId} (#$targetSegIdx)",
                    style = MaterialTheme.typography.titleMedium,
                )
            },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OpeningKind.entries.forEach { k ->
                            FilterChip(
                                selected = opKind == k,
                                onClick = {
                                    opKind = k
                                    openingDialogError = null
                                    if (k != OpeningKind.WINDOW) opSillRaw = ""
                                },
                                label = { Text(k.labelPl) },
                            )
                        }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedTextField(
                            value = opDistRaw,
                            onValueChange = { opDistRaw = it; openingDialogError = null },
                            label = { Text("Od narożn. [m]") },
                            placeholder = { Text("np. 0,80") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedTextField(
                            value = opWidthRaw,
                            onValueChange = { opWidthRaw = it; openingDialogError = null },
                            label = { Text("Szer. [m]") },
                            placeholder = { Text(if (opKind == OpeningKind.WINDOW) "np. 1,20" else "np. 0,90") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedTextField(
                            value = opHeightRaw,
                            onValueChange = { opHeightRaw = it; openingDialogError = null },
                            label = { Text("Wys. [m] (opcj.)") },
                            placeholder = { Text("opcj.") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                            singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        if (opKind == OpeningKind.WINDOW) {
                            OutlinedTextField(
                                value = opSillRaw,
                                onValueChange = { opSillRaw = it; openingDialogError = null },
                                label = { Text("Parapet [m]") },
                                placeholder = { Text("np. 0,85") },
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                singleLine = true,
                                modifier = Modifier.weight(1f),
                            )
                        }
                    }
                    openingDialogError?.let { dErr ->
                        Text(
                            text = dErr,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            },
            confirmButton = {
                Button(
                    onClick = {
                        val dist = CaptureInputParser.parseNonNegativeDecimal(opDistRaw)
                        val wid = CaptureInputParser.parsePositiveDecimal(opWidthRaw)
                        if (dist == null || wid == null) {
                            openingDialogError = "Wpisz poprawną odległość (>= 0) i szerokość (> 0) z dalmierza."
                            return@Button
                        }
                        if (opHeightRaw.isNotBlank() && CaptureInputParser.parsePositiveDecimal(opHeightRaw) == null) {
                            openingDialogError = "Wysokość otworu musi być dodatnią liczbą (lub zostaw puste)."
                            return@Button
                        }
                        if (opKind == OpeningKind.WINDOW && opSillRaw.isNotBlank() && CaptureInputParser.parseNonNegativeDecimal(opSillRaw) == null) {
                            openingDialogError = "Wysokość parapetu musi być >= 0 (lub zostaw puste)."
                            return@Button
                        }
                        if (wallLen != null && dist + wid > wallLen + 1e-3) {
                            openingDialogError = String.format(
                                plLocale,
                                "Otwór (%.2f + %.2f m) nie mieści się na ścianie #%d (%.2f m).",
                                dist,
                                wid,
                                targetSegIdx,
                                wallLen,
                            )
                            return@Button
                        }
                        if (roomIdx >= 0) {
                            val r = rooms[roomIdx]
                            val seq = nextOpeningSeq++
                            val prefix = when (opKind) {
                                OpeningKind.DOOR -> "d"
                                OpeningKind.WINDOW -> "w"
                                OpeningKind.PASSAGE -> "p"
                            }
                            rooms[roomIdx] = r.copy(
                                openings = r.openings + OpeningDraft(
                                    openingId = "${prefix}$seq",
                                    kind = opKind,
                                    segmentIndex = targetSegIdx,
                                    distRaw = opDistRaw.trim(),
                                    widthRaw = opWidthRaw.trim(),
                                    heightRaw = opHeightRaw.trim(),
                                    sillRaw = if (opKind == OpeningKind.WINDOW) opSillRaw.trim() else "",
                                ),
                            )
                            infoMsg = "Dodano ${opKind.labelPl.lowercase(plLocale)} na ścianie #$targetSegIdx (${opWidthRaw.trim()} m)."
                        }
                        openingDialogError = null
                        openingDialogTarget = null
                    },
                ) {
                    Text("Dodaj")
                }
            },
            dismissButton = {
                TextButton(
                    onClick = {
                        openingDialogError = null
                        openingDialogTarget = null
                    },
                ) { Text("Anuluj") }
            },
        )
    }

    // Quick single-wall length correction dialog for saved ARCore rooms
    arWallEditTarget?.let { (targetRoomId, wallIdx) ->
        val roomIdx = rooms.indexOfFirst { it.roomId == targetRoomId }
        val room = rooms.getOrNull(roomIdx)
        val edges = if (room != null && room.mode == RoomMode.ARCORE_CORNERS) {
            ArProjectionMath.computeEdgeLengths2D(room.arCorners)
        } else {
            emptyList()
        }
        val curLen = edges.getOrNull(wallIdx)
        val n = room?.arCorners?.size ?: 0
        val endIdx = if (n > 0) (wallIdx + 1) % n else 0
        AlertDialog(
            onDismissRequest = {
                arWallEditTarget = null
                arWallEditError = null
            },
            title = {
                Text(
                    "Korekta ściany #$wallIdx ($wallIdx→$endIdx)",
                    style = MaterialTheme.typography.titleMedium,
                )
            },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = if (curLen != null) {
                            String.format(
                                plLocale,
                                "Aktualna długość AR: ~%.2f m. Wpisz zmierzoną długość z dalmierza Parkside — przesunie narożnik #%d wzdłuż tej ściany (pokój zostaje UNVERIFIED).",
                                curLen,
                                endIdx,
                            )
                        } else {
                            "Wpisz zmierzoną długość ściany z dalmierza Parkside."
                        },
                        style = MaterialTheme.typography.bodySmall,
                    )
                    OutlinedTextField(
                        value = arWallEditRaw,
                        onValueChange = { arWallEditRaw = it; arWallEditError = null },
                        label = { Text("Poprawna długość [m]") },
                        placeholder = {
                            Text(
                                if (curLen != null) {
                                    String.format(plLocale, "AR ~%.2f", curLen)
                                } else {
                                    "np. 2,10"
                                },
                            )
                        },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    arWallEditError?.let { wErr ->
                        Text(wErr, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                    }
                }
            },
            confirmButton = {
                Button(
                    onClick = {
                        val targetLen = CaptureInputParser.parsePositiveDecimal(arWallEditRaw)
                        if (targetLen == null) {
                            arWallEditError = "Wpisz dodatnią długość w metrach (np. 2,10)."
                            return@Button
                        }
                        if (room == null || room.mode != RoomMode.ARCORE_CORNERS) {
                            arWallEditTarget = null
                            return@Button
                        }
                        val (nextCorners, adjErr) = ArProjectionMath.adjustWallLength2D(
                            corners = room.arCorners,
                            wallIndex = wallIdx,
                            newLengthM = targetLen,
                        )
                        if (adjErr != null || nextCorners == null) {
                            arWallEditError = adjErr ?: "Nie udało się przeliczyć ściany."
                            return@Button
                        }
                        val nextEdges = ArProjectionMath.computeEdgeLengths2D(nextCorners)
                        val badOpening = room.openings.firstOrNull { op ->
                            if (op.segmentIndex != wallIdx && op.segmentIndex != endIdx) return@firstOrNull false
                            val dist = CaptureInputParser.parseNonNegativeDecimal(op.distRaw) ?: return@firstOrNull false
                            val wid = CaptureInputParser.parsePositiveDecimal(op.widthRaw) ?: return@firstOrNull false
                            val segLen = nextEdges.getOrNull(op.segmentIndex) ?: return@firstOrNull false
                            dist + wid > segLen + 1e-3
                        }
                        if (badOpening != null) {
                            arWallEditError = String.format(
                                plLocale,
                                "Otwór %s na ścianie #%d nie zmieści się po korekcie (%.2f m). Usuń go lub dostosuj długość.",
                                badOpening.openingId,
                                badOpening.segmentIndex,
                                nextEdges.getOrElse(badOpening.segmentIndex) { 0.0 },
                            )
                            return@Button
                        }
                        pushRoomUndo(room)
                        rooms[roomIdx] = room.copy(arCorners = nextCorners)
                        errorMsg = null
                        infoMsg = String.format(
                            plLocale,
                            "Skorygowano ścianę #%d na %.2f m (zmieniono róg #%d; status nadal ARCore / UNVERIFIED).",
                            wallIdx,
                            targetLen,
                            endIdx,
                        )
                        arWallEditError = null
                        arWallEditTarget = null
                    },
                ) {
                    Text("Zastosuj")
                }
            },
            dismissButton = {
                TextButton(
                    onClick = {
                        arWallEditError = null
                        arWallEditTarget = null
                    },
                ) { Text("Anuluj") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("Scan2Plan Capture", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Text(
                            "OFFLINE · Parkside · DOKUMENTACJA ROBOCZA",
                            style = MaterialTheme.typography.labelSmall,
                            color = Color(0xFF475569),
                        )
                    }
                },
                actions = {
                    Button(
                        enabled = !recordingBusy,
                        onClick = { toggleVoiceRecording() },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = if (isRecordingAudio) Color(0xFFDC2626) else Color(0xFF1E293B),
                        ),
                        modifier = Modifier.padding(end = 8.dp),
                    ) {
                        val timer = String.format(Locale.ROOT, "%02d:%02d", recordingSec / 60, recordingSec % 60)
                        Text(
                            if (isRecordingAudio) "Stop $timer" else "Notatka głos.",
                            style = MaterialTheme.typography.labelSmall,
                        )
                    }
                },
            )
        },
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
        ) {
            val tabs = listOf(
                "Pokoje (${rooms.size})",
                if (missingThicknessCount > 0) "Połączenia (!)" else "Połączenia (${links.size})",
                "Media i eksport",
            )
            SecondaryTabRow(selectedTabIndex = tabIndex) {
                tabs.forEachIndexed { idx, label ->
                    Tab(
                        selected = tabIndex == idx,
                        onClick = {
                            tabIndex = idx
                            if (idx != 1) linkStartWall = null
                        },
                        text = { Text(label, maxLines = 1) },
                    )
                }
            }

            // Pinned error / info banners so export validation errors are ALWAYS visible even when scrolled down
            errorMsg?.let { msg ->
                Surface(
                    color = MaterialTheme.colorScheme.errorContainer,
                    shape = RoundedCornerShape(8.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 10.dp, vertical = 4.dp),
                ) {
                    Text(
                        msg,
                        color = MaterialTheme.colorScheme.onErrorContainer,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.padding(10.dp),
                    )
                }
            }
            infoMsg?.let { msg ->
                Surface(
                    color = Color(0xFFDBEAFE),
                    shape = RoundedCornerShape(8.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 10.dp, vertical = 4.dp),
                ) {
                    Text(
                        msg,
                        color = Color(0xFF1E3A8A),
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.padding(10.dp),
                    )
                }
            }

            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .verticalScroll(rememberScrollState())
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                if (tabIndex == 0 || tabIndex == 1) {
                    FloorplanSketchCanvas(
                        scene = previewScene,
                        selectedRoomId = activeRoom?.roomId,
                        selectedWall = selectedWall,
                        linkStartWall = linkStartWall,
                        showAllBadges = (tabIndex == 1),
                        onLoadSample = if (previewScene.rooms.isEmpty()) {
                            {
                                rooms.clear()
                                rooms.add(
                                    RoomDraft(roomId = "salon", roomName = "Salon", mode = RoomMode.RECTANGLE, widthRaw = "4,00", lengthRaw = "3,00"),
                                )
                                rooms.add(
                                    RoomDraft(roomId = "kuchnia", roomName = "Kuchnia", mode = RoomMode.RECTANGLE, widthRaw = "3,00", lengthRaw = "3,00"),
                                )
                                links.clear()
                                links.add(
                                    LinkDraft(linkId = "l1", fromRoomId = "salon", fromSegRaw = "1", toRoomId = "kuchnia", toSegRaw = "3", thicknessRaw = ""),
                                )
                                nextRoomSeq = 3
                                nextLinkSeq = 2
                                selectedRoomId = "salon"
                                infoMsg = "Wstawiono przykładowy szkic poglądowy — nadpisz wymiary własnymi pomiarami z dalmierza Parkside."
                            }
                        } else {
                            null
                        },
                        onWallTapped = { rid, segIdx -> handleCanvasWallTap(rid, segIdx) },
                        onRoomTapped = { rid ->
                            selectedRoomId = rid
                            selectedWall = null
                        },
                    )
                }

                    if (corruptDraftBlocked) {
                        Surface(
                            color = Color(0xFFFEF3C7),
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                modifier = Modifier.padding(10.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    "Auto-zapis wstrzymany, aby chronić uszkodzony szkic.",
                                    style = MaterialTheme.typography.bodySmall,
                                    modifier = Modifier.weight(1f),
                                )
                                TextButton(
                                    onClick = {
                                        corruptDraftBlocked = false
                                        errorMsg = null
                                        infoMsg = "Wznowiono auto-zapis nowego szkicu (kopia uszkodzonego została zachowana)."
                                    },
                                ) {
                                    Text("Nowy szkic")
                                }
                            }
                        }
                    }

                    when (tabIndex) {
                    0 -> {
                        // Quick action bar when a wall (#0, #1...) is tapped on the 2D sketch
                        selectedWall?.let { (wRoomId, wSegIdx) ->
                            val wSeg = previewScene.rooms
                                .firstOrNull { it.roomId == wRoomId }
                                ?.segments
                                ?.firstOrNull { it.index == wSegIdx }
                            Surface(
                                color = Color(0xFFEFF6FF),
                                shape = RoundedCornerShape(8.dp),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .border(1.dp, Color(0xFF93C5FD), RoundedCornerShape(8.dp)),
                            ) {
                                Column(
                                    modifier = Modifier.padding(8.dp),
                                    verticalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    Text(
                                        text = if (wSeg != null) {
                                            String.format(
                                                plLocale,
                                                "Ściana: %s · #%d (%.2f m)",
                                                roomNamesById[wRoomId] ?: wRoomId,
                                                wSegIdx,
                                                wSeg.lengthM,
                                            )
                                        } else {
                                            "Ściana: ${roomNamesById[wRoomId] ?: wRoomId} · #$wSegIdx"
                                        },
                                        style = MaterialTheme.typography.labelMedium,
                                        fontWeight = FontWeight.SemiBold,
                                        color = Color(0xFF1D4ED8),
                                    )
                                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                        Button(
                                            onClick = { openAddOpeningDialog(wRoomId, wSegIdx, OpeningKind.DOOR) },
                                            modifier = Modifier.weight(1f),
                                        ) {
                                            Text("+ Drzwi", maxLines = 1)
                                        }
                                        Button(
                                            onClick = { openAddOpeningDialog(wRoomId, wSegIdx, OpeningKind.WINDOW) },
                                            modifier = Modifier.weight(1f),
                                        ) {
                                            Text("+ Okno", maxLines = 1)
                                        }
                                        val isArWall = rooms.firstOrNull { it.roomId == wRoomId }?.mode == RoomMode.ARCORE_CORNERS
                                        if (isArWall) {
                                            OutlinedButton(
                                                onClick = { openArWallEditDialog(wRoomId, wSegIdx) },
                                                modifier = Modifier.weight(1.1f),
                                            ) {
                                                Text("Popraw dł.", maxLines = 1)
                                            }
                                        } else {
                                            OutlinedButton(
                                                onClick = { attachNewRoomToWall(wRoomId, wSegIdx) },
                                                modifier = Modifier.weight(1.1f),
                                            ) {
                                                Text("+ Pokój", maxLines = 1)
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // Always-visible room creation actions (no hidden horizontal scroll for A51 5G / Redmi)
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            OutlinedButton(
                                onClick = {
                                    val n = nextRoomSeq++
                                    val newId = "pokoj_$n"
                                    rooms.add(RoomDraft(roomId = newId, roomName = "Pokój $n", mode = RoomMode.RECTANGLE))
                                    selectedRoomId = newId
                                    selectedWall = null
                                },
                                modifier = Modifier.weight(0.95f),
                            ) {
                                Text("+ Pokój", maxLines = 1)
                            }
                            Button(
                                enabled = !isRecordingAudio && !recordingBusy,
                                onClick = {
                                    if (isRecordingAudio) {
                                        errorMsg = "Zatrzymaj najpierw nagrywanie notatki głosowej, aby otworzyć szkicownik."
                                        return@Button
                                    }
                                    val nextLabel = if (isUntouchedStarterRoom()) "Pokój 1" else "Pokój $nextRoomSeq"
                                    onRequestFingerSketch(nextLabel) { res ->
                                        val n = if (isUntouchedStarterRoom()) 1 else nextRoomSeq++
                                        val newId = "szkic_$n"
                                        addOrReplaceStarterRoom(
                                            RoomDraft(
                                                roomId = newId,
                                                roomName = res.roomName.ifBlank { "Pokój $n" },
                                                mode = RoomMode.TRIANGULATION,
                                                sidesRaw = res.sidesRaw,
                                                diagonalsRaw = res.diagonalsRaw,
                                                triSideInputs = res.sideSlots,
                                                triDiagInputs = res.diagSlots,
                                                triExtraDiagsRaw = res.extraDiagsRaw,
                                                heightRaw = res.heightRaw,
                                            ),
                                        )
                                        errorMsg = null
                                        infoMsg = "Zapisano pokój ze szkicu 2D (triangulacja z dalmierza Parkside)."
                                    }
                                },
                                modifier = Modifier.weight(1.25f),
                            ) {
                                Text("+ Rysuj palcem", maxLines = 1)
                            }
                            if (arStatus.canLaunchSession) {
                                Button(
                                    enabled = !isRecordingAudio && !recordingBusy,
                                    colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF0F766E)),
                                    onClick = {
                                        if (isRecordingAudio) {
                                            errorMsg = "Zatrzymaj najpierw nagrywanie notatki głosowej, aby uruchomić ARCore."
                                            return@Button
                                        }
                                        onRequestArCorners { res ->
                                            val n = if (isUntouchedStarterRoom()) 1 else nextRoomSeq++
                                            val newId = "ar_$n"
                                            val heightStr = res.heightM?.let { String.format(plLocale, "%.2f", it) }.orEmpty()
                                            addOrReplaceStarterRoom(
                                                RoomDraft(
                                                    roomId = newId,
                                                    roomName = "Pokój AR $n",
                                                    mode = RoomMode.ARCORE_CORNERS,
                                                    arCorners = res.cornersM,
                                                    heightRaw = heightStr,
                                                ),
                                            )
                                            errorMsg = null
                                            val hNote = if (heightStr.isNotEmpty()) ", wys. $heightStr m" else ", wys.: brak"
                                            infoMsg = "Zapisano pokój ARCore (${res.cornersM.size} pkt$hNote, status UNVERIFIED)."
                                        }
                                    },
                                    modifier = Modifier.weight(1.05f),
                                ) {
                                    Text("+ ARCore", maxLines = 1)
                                }
                            }
                        }

                        // Room switcher pills
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            rooms.forEach { rm ->
                                val area = previewScene.rooms.firstOrNull { it.roomId == rm.roomId }?.areaM2
                                val label = if (area != null) {
                                    String.format(plLocale, "%s · %.1f m²", rm.roomName.ifBlank { rm.roomId }, area)
                                } else {
                                    rm.roomName.ifBlank { rm.roomId }
                                }
                                FilterChip(
                                    selected = rm.roomId == activeRoom?.roomId,
                                    onClick = {
                                        selectedRoomId = rm.roomId
                                        selectedWall = null
                                    },
                                    label = { Text(label) },
                                )
                            }
                        }

                        // Focused active room editor card
                        if (activeRoom != null) {
                            Card(
                                modifier = Modifier.fillMaxWidth(),
                                colors = CardDefaults.cardColors(),
                            ) {
                                Column(
                                    modifier = Modifier.padding(12.dp),
                                    verticalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        OutlinedTextField(
                                            value = activeRoom.roomName,
                                            onValueChange = { rooms[activeRoomIdx] = activeRoom.copy(roomName = it) },
                                            label = { Text("Nazwa pokoju") },
                                            singleLine = true,
                                            modifier = Modifier.weight(1f),
                                        )
                                        TextButton(
                                            onClick = {
                                                showAdvancedId = !showAdvancedId
                                                if (showAdvancedId) {
                                                    roomIdDraft = activeRoom.roomId
                                                    roomIdError = null
                                                }
                                            },
                                        ) {
                                            Text(if (showAdvancedId) "Ukryj ID" else "ID")
                                        }
                                    }

                                    if (showAdvancedId) {
                                        LaunchedEffect(activeRoom.roomId) {
                                            roomIdDraft = activeRoom.roomId
                                            roomIdError = null
                                        }
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            OutlinedTextField(
                                                value = roomIdDraft,
                                                onValueChange = {
                                                    roomIdDraft = it
                                                    roomIdError = null
                                                },
                                                label = { Text("Techniczne ID (opcjonalnie)") },
                                                isError = roomIdError != null,
                                                singleLine = true,
                                                modifier = Modifier.weight(1f),
                                            )
                                            OutlinedButton(
                                                onClick = {
                                                    val oldId = activeRoom.roomId
                                                    val newId = roomIdDraft.trim()
                                                    if (!CaptureInputParser.isSafeId(newId)) {
                                                        roomIdError = "Dozwolone znaki: A-Z, a-z, 0-9, _, - (maks. 64)."
                                                        return@OutlinedButton
                                                    }
                                                    if (newId == oldId) {
                                                        roomIdError = null
                                                        return@OutlinedButton
                                                    }
                                                    if (rooms.any { it !== activeRoom && it.roomId == newId }) {
                                                        roomIdError = "ID '$newId' jest już zajęte przez inny pokój."
                                                        return@OutlinedButton
                                                    }
                                                    rooms[activeRoomIdx] = activeRoom.copy(roomId = newId)
                                                    selectedRoomId = newId
                                                    val oldUndo = roomUndoStacks.remove(oldId)
                                                    if (oldUndo != null) {
                                                        roomUndoStacks[newId] = oldUndo.map { it.copy(roomId = newId) }
                                                    }
                                                    links.forEachIndexed { li, lk ->
                                                        var nextLk = lk
                                                        if (lk.fromRoomId == oldId) nextLk = nextLk.copy(fromRoomId = newId)
                                                        if (lk.toRoomId == oldId) nextLk = nextLk.copy(toRoomId = newId)
                                                        if (nextLk !== lk) links[li] = nextLk
                                                    }
                                                    photos.forEachIndexed { pi, ph ->
                                                        if (ph.elementKind == "room" && ph.elementId == oldId) {
                                                            photos[pi] = ph.copy(elementId = newId)
                                                        }
                                                    }
                                                    roomIdError = null
                                                    infoMsg = "Zmieniono ID pokoju na '$newId'."
                                                },
                                            ) {
                                                Text("Zastosuj")
                                            }
                                        }
                                        roomIdError?.let { rErr ->
                                            Text(rErr, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                                        }
                                    }

                                    if (activeRoom.mode != RoomMode.ARCORE_CORNERS) {
                                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            FilterChip(
                                                selected = activeRoom.mode == RoomMode.RECTANGLE,
                                                onClick = { rooms[activeRoomIdx] = activeRoom.copy(mode = RoomMode.RECTANGLE) },
                                                label = { Text("Prostokąt") },
                                            )
                                            FilterChip(
                                                selected = activeRoom.mode == RoomMode.TRIANGULATION,
                                                onClick = { rooms[activeRoomIdx] = activeRoom.copy(mode = RoomMode.TRIANGULATION) },
                                                label = { Text("Nieregularny (dalmierz)") },
                                            )
                                        }
                                    } else {
                                        val arEdges = ArProjectionMath.computeEdgeLengths2D(activeRoom.arCorners)
                                        Text(
                                            "Tryb ARCore — ${activeRoom.arCorners.size} narożników (zawsze UNVERIFIED — sprawdź dalmierzem Parkside).",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.error,
                                        )
                                        if (arEdges.isNotEmpty()) {
                                            Text(
                                                "Szybka korekta ściany (dotknij ścianę, aby wpisać wymiar z dalmierza):",
                                                style = MaterialTheme.typography.labelMedium,
                                                fontWeight = FontWeight.SemiBold,
                                            )
                                            Row(
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .horizontalScroll(rememberScrollState()),
                                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                            ) {
                                                arEdges.forEachIndexed { eIdx, eLen ->
                                                    OutlinedButton(
                                                        onClick = { openArWallEditDialog(activeRoom.roomId, eIdx) },
                                                    ) {
                                                        Text(String.format(plLocale, "#%d · %.2f m", eIdx, eLen), maxLines = 1)
                                                    }
                                                }
                                            }
                                        }
                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                                        ) {
                                            if (roomUndoStacks[activeRoom.roomId]?.isNotEmpty() == true) {
                                                OutlinedButton(
                                                    onClick = { undoLastRoomEdit(activeRoom.roomId) },
                                                    modifier = Modifier.weight(0.8f),
                                                ) {
                                                    Text("Cofnij", maxLines = 1)
                                                }
                                            }
                                            OutlinedButton(
                                                onClick = { convertArRoomToParkside(activeRoom.roomId) },
                                                modifier = Modifier.weight(1.5f),
                                            ) {
                                                Text(
                                                    if (roomUndoStacks[activeRoom.roomId]?.isNotEmpty() == true) {
                                                        "Dalmierz Parkside"
                                                    } else {
                                                        "Przepisz na dalmierz Parkside"
                                                    },
                                                    maxLines = 1,
                                                )
                                            }
                                        }
                                        OutlinedTextField(
                                            value = activeRoom.heightRaw,
                                            onValueChange = { rooms[activeRoomIdx] = activeRoom.copy(heightRaw = it) },
                                            label = { Text("Wysokość [m] (opcjonalna — ARCore / Parkside)") },
                                            placeholder = { Text("opcjonalnie") },
                                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                            singleLine = true,
                                            modifier = Modifier.fillMaxWidth(),
                                        )
                                    }

                                    if (activeRoom.mode == RoomMode.RECTANGLE) {
                                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            OutlinedTextField(
                                                value = activeRoom.widthRaw,
                                                onValueChange = { rooms[activeRoomIdx] = activeRoom.copy(widthRaw = it) },
                                                label = { Text("Szer. #0/#2 [m]") },
                                                placeholder = { Text("np. 4,00") },
                                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                singleLine = true,
                                                modifier = Modifier.weight(1f),
                                            )
                                            OutlinedTextField(
                                                value = activeRoom.lengthRaw,
                                                onValueChange = { rooms[activeRoomIdx] = activeRoom.copy(lengthRaw = it) },
                                                label = { Text("Dł. #1/#3 [m]") },
                                                placeholder = { Text("np. 3,00") },
                                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                singleLine = true,
                                                modifier = Modifier.weight(1f),
                                            )
                                            OutlinedTextField(
                                                value = activeRoom.heightRaw,
                                                onValueChange = { rooms[activeRoomIdx] = activeRoom.copy(heightRaw = it) },
                                                label = { Text("Wys. [m]") },
                                                placeholder = { Text("opcj.") },
                                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                singleLine = true,
                                                modifier = Modifier.weight(0.9f),
                                            )
                                        }
                                    } else if (activeRoom.mode == RoomMode.TRIANGULATION) {
                                        val (curSides, curDiags, curExtra) = resolveTriangulationSlots(activeRoom)
                                        val nPts = curSides.size
                                        val reqDiags = FingerSketchMath.requiredFanDiagonals(nPts)

                                        fun applyTriangulationUpdate(
                                            nextSides: List<String>,
                                            nextDiags: List<String>,
                                            nextExtra: String,
                                            clearHints: Boolean = false,
                                        ) {
                                            val nextReq = FingerSketchMath.requiredFanDiagonals(nextSides.size)
                                            val allSidesFilled = nextSides.all { it.trim().isNotEmpty() }
                                            rooms[activeRoomIdx] = activeRoom.copy(
                                                triSideInputs = nextSides,
                                                triDiagInputs = nextDiags,
                                                triExtraDiagsRaw = nextExtra,
                                                sidesRaw = if (allSidesFilled) FingerSketchMath.formatSideLengthsRaw(nextSides) else "",
                                                diagonalsRaw = FingerSketchMath.combineDiagonalsRaw(nextReq, nextDiags, nextExtra),
                                                arSideHints = if (clearHints) emptyList() else activeRoom.arSideHints,
                                                arDiagHints = if (clearHints) emptyList() else activeRoom.arDiagHints,
                                            )
                                        }

                                        if (roomUndoStacks[activeRoom.roomId]?.isNotEmpty() == true &&
                                            roomUndoStacks[activeRoom.roomId]?.lastOrNull()?.mode == RoomMode.ARCORE_CORNERS
                                        ) {
                                            OutlinedButton(
                                                onClick = { undoLastRoomEdit(activeRoom.roomId) },
                                                modifier = Modifier.fillMaxWidth(),
                                            ) {
                                                Text("Cofnij konwersję do ARCore")
                                            }
                                        }

                                        Row(
                                            modifier = Modifier.fillMaxWidth(),
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Text(
                                                text = "Narożniki pokoju: $nPts pkt (3–${FingerSketchMath.MAX_POLYGON_CORNERS})",
                                                style = MaterialTheme.typography.labelLarge,
                                                fontWeight = FontWeight.SemiBold,
                                            )
                                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                                OutlinedButton(
                                                    enabled = nPts > FingerSketchMath.MIN_POLYGON_CORNERS,
                                                    onClick = {
                                                        val (ns, nd) = FingerSketchMath.resizeTriangulationSlots(curSides, curDiags, nPts - 1)
                                                        applyTriangulationUpdate(ns, nd, curExtra, clearHints = true)
                                                    },
                                                ) { Text("-1 pkt") }
                                                OutlinedButton(
                                                    enabled = nPts < FingerSketchMath.MAX_POLYGON_CORNERS,
                                                    onClick = {
                                                        val (ns, nd) = FingerSketchMath.resizeTriangulationSlots(curSides, curDiags, nPts + 1)
                                                        applyTriangulationUpdate(ns, nd, curExtra, clearHints = true)
                                                    },
                                                ) { Text("+1 pkt") }
                                            }
                                        }

                                        // 2-column grid of per-wall Parkside length fields (#0..#(nPts-1))
                                        var wi = 0
                                        while (wi < nPts) {
                                            val leftIdx = wi
                                            val rightIdx = wi + 1
                                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                                val nextL = (leftIdx + 1) % nPts
                                                val hintL = activeRoom.arSideHints.getOrNull(leftIdx)?.takeIf { it.isNotBlank() }
                                                OutlinedTextField(
                                                    value = curSides[leftIdx],
                                                    onValueChange = { v ->
                                                        val next = curSides.toMutableList().also { it[leftIdx] = v }
                                                        applyTriangulationUpdate(next, curDiags, curExtra)
                                                    },
                                                    label = { Text("Śc. #$leftIdx ($leftIdx→$nextL) [m]") },
                                                    placeholder = { Text(if (hintL != null) "AR ~$hintL" else "np. 3,50") },
                                                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                    singleLine = true,
                                                    modifier = Modifier.weight(1f),
                                                )
                                                if (rightIdx < nPts) {
                                                    val nextR = (rightIdx + 1) % nPts
                                                    val hintR = activeRoom.arSideHints.getOrNull(rightIdx)?.takeIf { it.isNotBlank() }
                                                    OutlinedTextField(
                                                        value = curSides[rightIdx],
                                                        onValueChange = { v ->
                                                            val next = curSides.toMutableList().also { it[rightIdx] = v }
                                                            applyTriangulationUpdate(next, curDiags, curExtra)
                                                        },
                                                        label = { Text("Śc. #$rightIdx ($rightIdx→$nextR) [m]") },
                                                        placeholder = { Text(if (hintR != null) "AR ~$hintR" else "np. 3,20") },
                                                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                        singleLine = true,
                                                        modifier = Modifier.weight(1f),
                                                    )
                                                } else {
                                                    Spacer(Modifier.weight(1f))
                                                }
                                            }
                                            wi += 2
                                        }

                                        if (reqDiags.isNotEmpty()) {
                                            Text(
                                                "Przekątne [m] (bez założenia 90° — od rogu #0)",
                                                style = MaterialTheme.typography.labelMedium,
                                                fontWeight = FontWeight.SemiBold,
                                            )
                                            var di = 0
                                            while (di < reqDiags.size) {
                                                val lIdx = di
                                                val rIdx = di + 1
                                                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                                    val (la, lb) = reqDiags[lIdx]
                                                    val dHintL = activeRoom.arDiagHints.getOrNull(lIdx)?.takeIf { it.isNotBlank() }
                                                    OutlinedTextField(
                                                        value = curDiags.getOrElse(lIdx) { "" },
                                                        onValueChange = { v ->
                                                            val next = curDiags.toMutableList().also { it[lIdx] = v }
                                                            applyTriangulationUpdate(curSides, next, curExtra)
                                                        },
                                                        label = { Text("Przek. $la-$lb [m]") },
                                                        placeholder = { Text(if (dHintL != null) "AR ~$dHintL" else "np. 5,48") },
                                                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                        singleLine = true,
                                                        modifier = Modifier.weight(1f),
                                                    )
                                                    if (rIdx < reqDiags.size) {
                                                        val (ra, rb) = reqDiags[rIdx]
                                                        val dHintR = activeRoom.arDiagHints.getOrNull(rIdx)?.takeIf { it.isNotBlank() }
                                                        OutlinedTextField(
                                                            value = curDiags.getOrElse(rIdx) { "" },
                                                            onValueChange = { v ->
                                                                val next = curDiags.toMutableList().also { it[rIdx] = v }
                                                                applyTriangulationUpdate(curSides, next, curExtra)
                                                            },
                                                            label = { Text("Przek. $ra-$rb [m]") },
                                                            placeholder = { Text(if (dHintR != null) "AR ~$dHintR" else "np. 4,90") },
                                                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                                            singleLine = true,
                                                            modifier = Modifier.weight(1f),
                                                        )
                                                    } else {
                                                        Spacer(Modifier.weight(1f))
                                                    }
                                                }
                                                di += 2
                                            }
                                            OutlinedTextField(
                                                value = curExtra,
                                                onValueChange = { v -> applyTriangulationUpdate(curSides, curDiags, v) },
                                                label = { Text("Przekątna kontrolna (opcj., np. 1-3:5,50)") },
                                                placeholder = { Text("np. 1-3:5,50") },
                                                singleLine = true,
                                                modifier = Modifier.fillMaxWidth(),
                                            )
                                        }
                                        OutlinedTextField(
                                            value = activeRoom.heightRaw,
                                            onValueChange = { rooms[activeRoomIdx] = activeRoom.copy(heightRaw = it) },
                                            label = { Text("Wysokość [m] (opcjonalna — puste = brak danych)") },
                                            placeholder = {
                                                Text(
                                                    if (activeRoom.arHeightHint.isNotBlank()) {
                                                        "AR ~${activeRoom.arHeightHint}"
                                                    } else {
                                                        "opcjonalnie"
                                                    },
                                                )
                                            },
                                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                            singleLine = true,
                                            modifier = Modifier.fillMaxWidth(),
                                        )
                                    }

                                    // Quick Door / Window row inside active room card
                                    HorizontalDivider()
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        val defSeg = if (selectedWall?.first == activeRoom.roomId) selectedWall!!.second else 0
                                        OutlinedButton(
                                            onClick = { openAddOpeningDialog(activeRoom.roomId, defSeg, OpeningKind.DOOR) },
                                            modifier = Modifier.weight(1f),
                                        ) {
                                            Text("+ Drzwi (#$defSeg)")
                                        }
                                        OutlinedButton(
                                            onClick = { openAddOpeningDialog(activeRoom.roomId, defSeg, OpeningKind.WINDOW) },
                                            modifier = Modifier.weight(1f),
                                        ) {
                                            Text("+ Okno (#$defSeg)")
                                        }
                                    }

                                    if (activeRoom.openings.isNotEmpty()) {
                                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                            activeRoom.openings.forEachIndexed { oIdx, op ->
                                                Row(
                                                    modifier = Modifier.fillMaxWidth(),
                                                    horizontalArrangement = Arrangement.SpaceBetween,
                                                    verticalAlignment = Alignment.CenterVertically,
                                                ) {
                                                    Text(
                                                        "${op.kind.labelPl} (${op.openingId}) · śc. #${op.segmentIndex} · od ${op.distRaw} m · szer. ${op.widthRaw} m",
                                                        style = MaterialTheme.typography.bodySmall,
                                                        modifier = Modifier.weight(1f),
                                                    )
                                                    TextButton(
                                                        onClick = {
                                                            rooms[activeRoomIdx] = activeRoom.copy(
                                                                openings = activeRoom.openings.filterIndexed { i, _ -> i != oIdx },
                                                            )
                                                        },
                                                    ) {
                                                        Text("Usuń", color = MaterialTheme.colorScheme.error)
                                                    }
                                                }
                                            }
                                        }
                                    }

                                    if (rooms.size > 1) {
                                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                                            TextButton(
                                                onClick = {
                                                    val removedId = activeRoom.roomId
                                                    roomUndoStacks.remove(removedId)
                                                    rooms.removeAt(activeRoomIdx)
                                                    links.removeAll { it.fromRoomId == removedId || it.toRoomId == removedId }
                                                    photos.forEachIndexed { pi, ph ->
                                                        if (ph.elementKind == "room" && ph.elementId == removedId) {
                                                            photos[pi] = ph.copy(elementKind = "general", elementId = null)
                                                        }
                                                    }
                                                    selectedRoomId = rooms.firstOrNull()?.roomId ?: ""
                                                    selectedWall = null
                                                },
                                            ) {
                                                Text("Usuń pokój", color = MaterialTheme.colorScheme.error)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    1 -> {
                        Surface(
                            color = if (linkStartWall != null) Color(0xFFFFEDD5) else Color(0xFFF1F5F9),
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                modifier = Modifier.padding(10.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    text = if (linkStartWall != null) {
                                        "1. ściana: ${roomNamesById[linkStartWall!!.first]} (#${linkStartWall!!.second}) → teraz dotknij ścianę drugiego pokoju na rysunku."
                                    } else {
                                        "Aby połączyć 2 pokoje, dotknij na rysunku kolejno ścianę 1. pokoju i ścianę 2. pokoju."
                                    },
                                    style = MaterialTheme.typography.bodySmall,
                                    modifier = Modifier.weight(1f),
                                )
                                if (linkStartWall != null) {
                                    TextButton(onClick = { linkStartWall = null }) { Text("Anuluj") }
                                }
                            }
                        }

                        if (links.isEmpty()) {
                            Text(
                                "Brak połączeń — pokoje są ustawione osobno. Dotknij dwóch ścian na szkicu powyżej.",
                                style = MaterialTheme.typography.bodySmall,
                                color = Color(0xFF64748B),
                            )
                        }

                        links.forEachIndexed { idx, lk ->
                            val missingThick = CaptureInputParser.parsePositiveDecimal(lk.thicknessRaw) == null
                            Card(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .border(
                                        width = if (missingThick) 1.5.dp else 0.5.dp,
                                        color = if (missingThick) Color(0xFFF59E0B) else Color(0xFFCBD5E1),
                                        shape = RoundedCornerShape(12.dp),
                                    ),
                            ) {
                                Column(
                                    modifier = Modifier.padding(10.dp),
                                    verticalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        Text(
                                            text = "${roomNamesById[lk.fromRoomId] ?: lk.fromRoomId} (#${lk.fromSegRaw})  ↔  ${roomNamesById[lk.toRoomId] ?: lk.toRoomId} (#${lk.toSegRaw})",
                                            style = MaterialTheme.typography.titleSmall,
                                            fontWeight = FontWeight.SemiBold,
                                        )
                                        TextButton(onClick = { links.removeAt(idx) }) {
                                            Text("Usuń", color = MaterialTheme.colorScheme.error)
                                        }
                                    }

                                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                        OutlinedTextField(
                                            value = lk.thicknessRaw,
                                            onValueChange = { links[idx] = lk.copy(thicknessRaw = it) },
                                            label = { Text("Grubość ściany [m] *") },
                                            placeholder = { Text("np. 0,15") },
                                            isError = missingThick,
                                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                            singleLine = true,
                                            modifier = Modifier.weight(1.3f),
                                        )
                                        OutlinedTextField(
                                            value = lk.offsetRaw,
                                            onValueChange = { links[idx] = lk.copy(offsetRaw = it) },
                                            label = { Text("Przesunięcie [m]") },
                                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                            singleLine = true,
                                            modifier = Modifier.weight(1f),
                                        )
                                    }
                                    if (missingThick) {
                                        Text(
                                            "Wpisz zmierzoną grubość ściany (np. 0,15 m) — bez niej edytor PC zablokuje import (nie zgadujemy grubości).",
                                            style = MaterialTheme.typography.labelSmall,
                                            color = Color(0xFFB45309),
                                        )
                                    }
                                }
                            }
                        }
                    }

                    2 -> {
                        // Photos with real downsampled thumbnails + room assignment
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text("Zdjęcia (${photos.size}/$MAX_PHOTOS)", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                            Button(
                                enabled = photos.size < MAX_PHOTOS && !isRecordingAudio && !recordingBusy,
                                onClick = {
                                    if (photos.size >= MAX_PHOTOS) return@Button
                                    if (isRecordingAudio) {
                                        errorMsg = "Zatrzymaj najpierw nagrywanie notatki głosowej, aby użyć aparatu."
                                        return@Button
                                    }
                                    onRequestCameraPhoto { storedPath, sizeBytes ->
                                        val seq = nextPhotoSeq++
                                        val targetRoom = activeRoom?.roomId
                                        photos.add(
                                            PhotoDraft(
                                                archivePath = String.format(Locale.ROOT, "photos/foto_%03d.jpg", seq),
                                                storedPath = storedPath,
                                                sizeBytes = sizeBytes,
                                                elementKind = if (targetRoom != null) "room" else "general",
                                                elementId = targetRoom,
                                                caption = "Zdjęcie #$seq",
                                            ),
                                        )
                                        infoMsg = "Dodano zdjęcie (${sizeBytes / 1024} KB). Importer PC usuwa EXIF/GPS."
                                    }
                                },
                            ) {
                                Text("Zrób zdjęcie")
                            }
                        }

                        if (photos.isEmpty()) {
                            Text(
                                "Brak zdjęć — zrób zdjęcia aparatem CameraX (zapisywane lokalnie, EXIF/GPS usuwane na PC).",
                                style = MaterialTheme.typography.bodySmall,
                                color = Color(0xFF64748B),
                            )
                        } else {
                            photos.forEachIndexed { idx, ph ->
                                Card(modifier = Modifier.fillMaxWidth()) {
                                    Row(
                                        modifier = Modifier.padding(8.dp),
                                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        PhotoThumbnail(ph.storedPath)
                                        Column(
                                            modifier = Modifier.weight(1f),
                                            verticalArrangement = Arrangement.spacedBy(4.dp),
                                        ) {
                                            Text(
                                                "${ph.archivePath} (${ph.sizeBytes / 1024} KB)",
                                                style = MaterialTheme.typography.labelMedium,
                                                fontWeight = FontWeight.Medium,
                                            )
                                            Row(
                                                modifier = Modifier.horizontalScroll(rememberScrollState()),
                                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                                            ) {
                                                FilterChip(
                                                    selected = ph.elementKind == "general",
                                                    onClick = {
                                                        photos[idx] = ph.copy(elementKind = "general", elementId = null)
                                                    },
                                                    label = { Text("Cały lokal") },
                                                )
                                                rooms.forEach { rm ->
                                                    FilterChip(
                                                        selected = ph.elementKind == "room" && ph.elementId == rm.roomId,
                                                        onClick = {
                                                            photos[idx] = ph.copy(elementKind = "room", elementId = rm.roomId)
                                                        },
                                                        label = { Text(rm.roomName.ifBlank { rm.roomId }) },
                                                    )
                                                }
                                            }
                                        }
                                        TextButton(
                                            onClick = {
                                                val removed = photos.removeAt(idx)
                                                File(removed.storedPath).delete()
                                            },
                                        ) {
                                            Text("Usuń", color = MaterialTheme.colorScheme.error)
                                        }
                                    }
                                }
                            }
                        }

                        HorizontalDivider()

                        // Voice notes section (.m4a offline)
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text("Notatki głosowe (${recordings.size}/$MAX_RECORDINGS)", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                            OutlinedButton(
                                enabled = !recordingBusy,
                                onClick = { toggleVoiceRecording() },
                            ) {
                                Text(if (isRecordingAudio) "Zatrzymaj (${recordingSec}s)" else "Nagraj .m4a")
                            }
                        }

                        if (recordings.isEmpty()) {
                            Text(
                                "Brak nagrań — notatki .m4a trafiają do paczki i możesz je transkrybować w edytorze PC (v0.5).",
                                style = MaterialTheme.typography.bodySmall,
                                color = Color(0xFF64748B),
                            )
                        } else {
                            recordings.forEachIndexed { idx, rec ->
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        "${rec.archivePath} · ${rec.durationSec}s (${rec.sizeBytes / 1024} KB)",
                                        style = MaterialTheme.typography.bodySmall,
                                        modifier = Modifier.weight(1f),
                                    )
                                    TextButton(
                                        onClick = {
                                            val removed = recordings.removeAt(idx)
                                            File(removed.storedPath).delete()
                                        },
                                    ) {
                                        Text("Usuń", color = MaterialTheme.colorScheme.error)
                                    }
                                }
                            }
                        }

                        HorizontalDivider()
                        Text("Eksport paczki na PC (.s2p-capture.zip)", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)

                        Surface(
                            color = if (missingThicknessCount > 0) Color(0xFFFEF3C7) else Color(0xFFDCFCE7),
                            shape = RoundedCornerShape(8.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                val totalOpenings = rooms.sumOf { it.openings.size }
                                Text(
                                    text = String.format(
                                        plLocale,
                                        "Pokoje: %d · Otwory: %d · ~%.2f m² · Foto: %d · Audio: %d",
                                        rooms.size,
                                        totalOpenings,
                                        previewScene.totalAreaM2,
                                        photos.size,
                                        recordings.size,
                                    ),
                                    style = MaterialTheme.typography.bodySmall,
                                    fontWeight = FontWeight.SemiBold,
                                )
                                Text(
                                    text = if (missingThicknessCount > 0) {
                                        "Uwaga: $missingThicknessCount połączeń bez grubości ściany — uzupełnij w zakładce Połączenia, inaczej PC zablokuje import."
                                    } else {
                                        "Gotowe do eksportu i importu w Scan2Plan AI (USB / Dysk Google)."
                                    },
                                    style = MaterialTheme.typography.labelSmall,
                                )
                                Text(
                                    text = "Urządzenie: ${Build.MODEL} · ${arStatus.labelPl}",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = Color(0xFF475569),
                                )
                            }
                        }

                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = projectId,
                                onValueChange = { projectId = it },
                                label = { Text("ID projektu") },
                                singleLine = true,
                                modifier = Modifier.weight(0.42f),
                            )
                            OutlinedTextField(
                                value = apartmentName,
                                onValueChange = { apartmentName = it },
                                label = { Text("Nazwa lokalu") },
                                singleLine = true,
                                modifier = Modifier.weight(0.58f),
                            )
                        }
                        OutlinedTextField(
                            value = rangefinderModel,
                            onValueChange = { rangefinderModel = it },
                            label = { Text("Dalmierz (bez Bluetooth)") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )

                        Spacer(Modifier.height(2.dp))
                        Button(
                            enabled = !exportBusy && !isRecordingAudio && !recordingBusy,
                            onClick = { buildAndPackZip(isSavePicker = false, onReady = onShareZip) },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(if (exportBusy) "Pakowanie..." else "Udostępnij .s2p-capture.zip (USB / Dysk Google)")
                        }
                        OutlinedButton(
                            enabled = !exportBusy && !isRecordingAudio && !recordingBusy,
                            onClick = { buildAndPackZip(isSavePicker = true, onReady = onSaveZipToDevice) },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("Zapisz .s2p-capture.zip na telefonie")
                        }
                    }
                }
            }
        }
    }
}
