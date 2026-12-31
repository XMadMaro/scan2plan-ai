package pl.scan2plan.capture

import android.Manifest
import android.content.ClipData
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.focusGroup
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.lifecycle.lifecycleScope
import com.google.ar.core.ArCoreApk
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import pl.scan2plan.capture.ar.ArCaptureResult
import pl.scan2plan.capture.ar.ArCoreAvailability
import pl.scan2plan.capture.ar.ArCornerPickerScreen
import pl.scan2plan.capture.camera.PhotoCaptureScreen
import pl.scan2plan.capture.model.CaptureInputParser
import pl.scan2plan.capture.ui.CaptureApp
import pl.scan2plan.capture.ui.FingerSketchResult
import pl.scan2plan.capture.ui.FingerSketchScreen
import java.io.File
import java.io.IOException

private const val KEY_PENDING_EXPORT_PATH = "pending_export_path"

private enum class ActiveScreen { HOME, CAMERA, AR_CORNERS, FINGER_SKETCH }

class MainActivity : ComponentActivity() {
    private var pendingExportPath: String? = null
    private var pendingCameraAction: (() -> Unit)? = null
    private var pendingAudioAction: (() -> Unit)? = null
    private var arInstallRequested: Boolean = false

    private val cameraPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            pendingCameraAction?.invoke()
        } else {
            Toast.makeText(
                this,
                "Brak uprawnienia do aparatu — tryb ręczny (Parkside) nadal działa.",
                Toast.LENGTH_LONG,
            ).show()
        }
        pendingCameraAction = null
    }

    private val audioPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            pendingAudioAction?.invoke()
        } else {
            Toast.makeText(
                this,
                "Brak uprawnienia do mikrofonu — notatki głosowe wymagają zgody.",
                Toast.LENGTH_LONG,
            ).show()
        }
        pendingAudioAction = null
    }

    private val createZipDocLauncher = registerForActivityResult(
        ActivityResultContracts.CreateDocument("application/zip"),
    ) { uri ->
        val path = pendingExportPath
        pendingExportPath = null
        val srcFile = path?.let { File(it) }
        if (srcFile == null || !srcFile.isFile) return@registerForActivityResult
        if (uri == null) {
            srcFile.delete()
            return@registerForActivityResult
        }
        lifecycleScope.launch {
            try {
                withContext(Dispatchers.IO) {
                    val out = contentResolver.openOutputStream(uri)
                        ?: throw IOException("Nie można otworzyć strumienia zapisu wybranego pliku.")
                    out.use { stream ->
                        srcFile.inputStream().use { inp -> inp.copyTo(stream) }
                    }
                    srcFile.delete()
                }
                Toast.makeText(this@MainActivity, "Zapisano paczkę .s2p-capture.zip.", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                pendingExportPath = path
                Toast.makeText(this@MainActivity, "Błąd zapisu: ${e.message}", Toast.LENGTH_LONG).show()
            }
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (pendingExportPath != null) {
            outState.putString(KEY_PENDING_EXPORT_PATH, pendingExportPath)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        pendingExportPath = savedInstanceState?.getString(KEY_PENDING_EXPORT_PATH)
        cleanStaleCacheFiles(keepExportPath = pendingExportPath)

        enableEdgeToEdge()
        setContent {
            MaterialTheme {
                var arStatus by remember { mutableStateOf(ArCoreAvailability.check(this)) }
                LaunchedEffect(arStatus.isChecking) {
                    var attempts = 0
                    while (arStatus.isChecking && attempts < 6) {
                        delay(400L)
                        arStatus = ArCoreAvailability.check(this@MainActivity)
                        attempts += 1
                    }
                }

                var screen by remember { mutableStateOf(ActiveScreen.HOME) }
                var photoCallback by remember { mutableStateOf<((String, Long) -> Unit)?>(null) }
                var arCallback by remember { mutableStateOf<((ArCaptureResult) -> Unit)?>(null) }
                var fingerCallback by remember { mutableStateOf<((FingerSketchResult) -> Unit)?>(null) }
                var fingerDefaultName by remember { mutableStateOf("Pokój") }
                val focusManager = LocalFocusManager.current

                LaunchedEffect(screen) {
                    if (screen != ActiveScreen.HOME) {
                        focusManager.clearFocus(force = true)
                    }
                }

                BackHandler(enabled = screen != ActiveScreen.HOME) {
                    photoCallback = null
                    arCallback = null
                    fingerCallback = null
                    screen = ActiveScreen.HOME
                }

                // Keep CaptureApp mounted in a Box while sub-screens overlay it so rooms/links/photos/
                // recordings state and draft_v1.json auto-save LaunchedEffect stay alive across returns.
                // Also hide underlying semantics & keyboard focus while overlay is active (TalkBack/Tab).
                Box(modifier = Modifier.fillMaxSize()) {
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .then(
                                if (screen != ActiveScreen.HOME) {
                                    Modifier
                                        .clearAndSetSemantics {}
                                        .focusProperties {
                                            canFocus = false
                                            onEnter = { cancelFocusChange() }
                                        }
                                        .focusGroup()
                                } else {
                                    Modifier
                                },
                            ),
                    ) {
                        CaptureApp(
                            arStatus = arStatus,
                            onRequestCameraPhoto = { cb ->
                                ensureCameraPermission {
                                    photoCallback = cb
                                    screen = ActiveScreen.CAMERA
                                }
                            },
                            onRequestAudioPermission = { onGranted ->
                                ensureAudioPermission(onGranted)
                            },
                            onRequestArCorners = { cb ->
                                ensureCameraPermission {
                                    val installed = try {
                                        when (ArCoreApk.getInstance().requestInstall(this@MainActivity, !arInstallRequested)) {
                                            ArCoreApk.InstallStatus.INSTALL_REQUESTED -> {
                                                arInstallRequested = true
                                                Toast.makeText(
                                                    this@MainActivity,
                                                    "Zaktualizuj Usługi Google dla AR, a potem kliknij + ARCore ponownie.",
                                                    Toast.LENGTH_LONG,
                                                ).show()
                                                false
                                            }
                                            ArCoreApk.InstallStatus.INSTALLED -> true
                                        }
                                    } catch (t: Throwable) {
                                        Toast.makeText(
                                            this@MainActivity,
                                            "ARCore niedostępne (${t.javaClass.simpleName}) — użyj trybu Rysuj palcem lub Parkside.",
                                            Toast.LENGTH_LONG,
                                        ).show()
                                        false
                                    }
                                    if (installed) {
                                        arCallback = cb
                                        screen = ActiveScreen.AR_CORNERS
                                    }
                                }
                            },
                            onRequestFingerSketch = { defaultName, cb ->
                                fingerDefaultName = defaultName
                                fingerCallback = cb
                                screen = ActiveScreen.FINGER_SKETCH
                            },
                            onShareZip = { name, bytes -> shareZipFileAsync(name, bytes) },
                            onSaveZipToDevice = { name, bytes -> saveZipToDeviceAsync(name, bytes) },
                        )
                    }

                    if (screen != ActiveScreen.HOME) {
                        Box(
                            modifier = Modifier
                                .fillMaxSize()
                                .background(
                                    if (screen == ActiveScreen.FINGER_SKETCH) {
                                        MaterialTheme.colorScheme.background
                                    } else {
                                        Color.Black
                                    },
                                )
                                .pointerInput(screen) {
                                    awaitPointerEventScope {
                                        while (true) {
                                            awaitPointerEvent(PointerEventPass.Final).changes.forEach { it.consume() }
                                        }
                                    }
                                },
                        ) {
                            when (screen) {
                                ActiveScreen.CAMERA -> PhotoCaptureScreen(
                                    onCaptured = { storedPath, sizeBytes ->
                                        photoCallback?.invoke(storedPath, sizeBytes)
                                        photoCallback = null
                                        screen = ActiveScreen.HOME
                                    },
                                    onCancel = {
                                        photoCallback = null
                                        screen = ActiveScreen.HOME
                                    },
                                )

                                ActiveScreen.AR_CORNERS -> ArCornerPickerScreen(
                                    onSaveResult = { result ->
                                        arCallback?.invoke(result)
                                        arCallback = null
                                        screen = ActiveScreen.HOME
                                    },
                                    onCancel = {
                                        arCallback = null
                                        screen = ActiveScreen.HOME
                                    },
                                )

                                ActiveScreen.FINGER_SKETCH -> FingerSketchScreen(
                                    defaultRoomName = fingerDefaultName,
                                    onSaveRoom = { result ->
                                        fingerCallback?.invoke(result)
                                        fingerCallback = null
                                        screen = ActiveScreen.HOME
                                    },
                                    onCancel = {
                                        fingerCallback = null
                                        screen = ActiveScreen.HOME
                                    },
                                )

                                ActiveScreen.HOME -> Unit
                            }
                        }
                    }
                }
            }
        }
    }

    private fun cleanStaleCacheFiles(keepExportPath: String?) {
        val exportDir = File(cacheDir, "exports")
        if (exportDir.isDirectory) {
            exportDir.listFiles()?.forEach { f ->
                if (f.isFile && f.absolutePath != keepExportPath) {
                    f.delete()
                }
            }
        }
        // Remove any legacy orphan temp files from cacheDir/photos/.
        val photoDir = File(cacheDir, "photos")
        if (photoDir.isDirectory) {
            photoDir.listFiles()?.forEach { f ->
                if (f.isFile && f.name.startsWith("tmp_")) {
                    f.delete()
                }
            }
        }
    }

    private fun ensureCameraPermission(action: () -> Unit) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) ==
            PackageManager.PERMISSION_GRANTED
        ) {
            action()
        } else {
            pendingCameraAction = action
            cameraPermLauncher.launch(Manifest.permission.CAMERA)
        }
    }

    private fun ensureAudioPermission(action: () -> Unit) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        ) {
            action()
        } else {
            pendingAudioAction = action
            audioPermLauncher.launch(Manifest.permission.RECORD_AUDIO)
        }
    }

    private fun saveZipToDeviceAsync(fileName: String, zipBytes: ByteArray): Boolean {
        lifecycleScope.launch {
            val outFile = withContext(Dispatchers.IO) { writeExportCacheFile(fileName, zipBytes) }
            if (outFile == null) {
                Toast.makeText(
                    this@MainActivity,
                    "Nie udało się przygotować pliku eksportu.",
                    Toast.LENGTH_LONG,
                ).show()
                return@launch
            }
            try {
                pendingExportPath = outFile.absolutePath
                createZipDocLauncher.launch(outFile.name)
            } catch (e: Exception) {
                pendingExportPath = null
                outFile.delete()
                Toast.makeText(
                    this@MainActivity,
                    "Brak systemowego okna zapisu plików: ${e.message ?: e.javaClass.simpleName}",
                    Toast.LENGTH_LONG,
                ).show()
            }
        }
        return true
    }

    private fun shareZipFileAsync(fileName: String, zipBytes: ByteArray): Boolean {
        lifecycleScope.launch {
            val outFile = withContext(Dispatchers.IO) { writeExportCacheFile(fileName, zipBytes) }
            if (outFile == null) {
                Toast.makeText(
                    this@MainActivity,
                    "Nie udało się zapisać pliku eksportu.",
                    Toast.LENGTH_LONG,
                ).show()
                return@launch
            }
            try {
                val uri = FileProvider.getUriForFile(this@MainActivity, "$packageName.fileprovider", outFile)
                val intent = Intent(Intent.ACTION_SEND).apply {
                    type = "application/zip"
                    putExtra(Intent.EXTRA_STREAM, uri)
                    clipData = ClipData.newRawUri(outFile.name, uri)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                startActivity(Intent.createChooser(intent, "Udostępnij paczkę Scan2Plan"))
            } catch (e: Exception) {
                outFile.delete()
                Toast.makeText(
                    this@MainActivity,
                    "Nie udało się udostępnić pliku: ${e.message ?: e.javaClass.simpleName}",
                    Toast.LENGTH_LONG,
                ).show()
            }
        }
        return true
    }

    private fun writeExportCacheFile(fileName: String, zipBytes: ByteArray): File? {
        return try {
            val exportDir = File(cacheDir, "exports").apply { mkdirs() }
            exportDir.listFiles()?.forEach { f -> if (f.isFile) f.delete() }
            val stem = fileName.removeSuffix(".s2p-capture.zip")
            val safeName = "${CaptureInputParser.sanitizeFilenameStem(stem)}.s2p-capture.zip"
            val outFile = File(exportDir, safeName)
            outFile.writeBytes(zipBytes)
            outFile
        } catch (_: Exception) {
            null
        }
    }
}
