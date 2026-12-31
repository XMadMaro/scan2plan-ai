package pl.scan2plan.capture.camera

import android.content.Context
import android.util.Size
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import java.io.File
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

private const val MAX_PHOTO_BYTES = 15L * 1024L * 1024L

/**
 * Offline CameraX photo capture screen saving bounded JPEG files directly into `filesDir/photos/`
 * (never keeping raw photo heaps in Compose state). Stale `cacheDir/photos/tmp_*.jpg` files are cleaned up.
 * Desktop `capture_io.py` additionally transposes orientation and strips all EXIF/GPS metadata.
 */
@Composable
fun PhotoCaptureScreen(
    onCaptured: (storedPath: String, sizeBytes: Long) -> Unit,
    onCancel: () -> Unit,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var errorMsg by remember { mutableStateOf<String?>(null) }
    var capturing by remember { mutableStateOf(false) }
    val ioExecutor = remember { Executors.newSingleThreadExecutor() }

    val imageCapture = remember {
        val resolutionSelector = ResolutionSelector.Builder()
            .setResolutionStrategy(
                ResolutionStrategy(
                    Size(1600, 1200),
                    ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER,
                ),
            )
            .build()
        ImageCapture.Builder()
            .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY)
            .setResolutionSelector(resolutionSelector)
            .setJpegQuality(85)
            .build()
    }

    val previewView = remember {
        PreviewView(context).apply {
            scaleType = PreviewView.ScaleType.FILL_CENTER
        }
    }

    DisposableEffect(lifecycleOwner) {
        val disposed = AtomicBoolean(false)
        val executor = ContextCompat.getMainExecutor(context)
        val future = ProcessCameraProvider.getInstance(context)
        var providerRef: ProcessCameraProvider? = null
        future.addListener(
            {
                if (disposed.get()) return@addListener
                try {
                    val provider = future.get()
                    if (disposed.get()) return@addListener
                    providerRef = provider
                    val preview = Preview.Builder().build().also {
                        it.surfaceProvider = previewView.surfaceProvider
                    }
                    provider.unbindAll()
                    provider.bindToLifecycle(
                        lifecycleOwner,
                        CameraSelector.DEFAULT_BACK_CAMERA,
                        preview,
                        imageCapture,
                    )
                } catch (e: Exception) {
                    if (!disposed.get()) {
                        errorMsg = "Nie udało się uruchomić aparatu: ${e.message ?: e.javaClass.simpleName}"
                    }
                }
            },
            executor,
        )
        onDispose {
            disposed.set(true)
            try {
                providerRef?.unbindAll()
            } catch (_: Exception) {
            }
            ioExecutor.shutdown()
        }
    }

    Surface(modifier = Modifier.fillMaxSize()) {
        Box(modifier = Modifier.fillMaxSize()) {
            AndroidView(factory = { previewView }, modifier = Modifier.fillMaxSize())

            Column(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .fillMaxWidth()
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                errorMsg?.let { msg ->
                    Surface(
                        color = MaterialTheme.colorScheme.errorContainer,
                        shape = MaterialTheme.shapes.small,
                    ) {
                        Text(
                            text = msg,
                            color = MaterialTheme.colorScheme.onErrorContainer,
                            modifier = Modifier.padding(10.dp),
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
                Surface(
                    color = MaterialTheme.colorScheme.surface.copy(alpha = 0.92f),
                    shape = MaterialTheme.shapes.medium,
                ) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            text = "Zdjęcie zapisywane lokalnie (importer PC usuwa EXIF i GPS).",
                            style = MaterialTheme.typography.bodySmall,
                        )
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            OutlinedButton(
                                onClick = onCancel,
                                enabled = !capturing,
                                modifier = Modifier.weight(1f),
                            ) {
                                Text("Anuluj")
                            }
                            Button(
                                onClick = {
                                    capturing = true
                                    errorMsg = null
                                    captureJpeg(
                                        context = context,
                                        imageCapture = imageCapture,
                                        ioExecutor = ioExecutor,
                                        onCaptured = { path, size ->
                                            capturing = false
                                            onCaptured(path, size)
                                        },
                                        onError = { msg ->
                                            capturing = false
                                            errorMsg = msg
                                        },
                                    )
                                },
                                enabled = !capturing,
                                modifier = Modifier.weight(1f),
                            ) {
                                Text(if (capturing) "Zapisywanie..." else "Zrób zdjęcie")
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun captureJpeg(
    context: Context,
    imageCapture: ImageCapture,
    ioExecutor: ExecutorService,
    onCaptured: (String, Long) -> Unit,
    onError: (String) -> Unit,
) {
    val mainExecutor = ContextCompat.getMainExecutor(context)
    val photoDir = File(context.filesDir, "photos").apply { mkdirs() }
    val outFile = File(photoDir, "cap_${System.currentTimeMillis()}.jpg")
    val outputOptions = ImageCapture.OutputFileOptions.Builder(outFile).build()
    imageCapture.takePicture(
        outputOptions,
        ioExecutor,
        object : ImageCapture.OnImageSavedCallback {
            override fun onImageSaved(outputFileResults: ImageCapture.OutputFileResults) {
                try {
                    val size = outFile.length()
                    if (!outFile.isFile || size <= 0L) {
                        outFile.delete()
                        mainExecutor.execute { onError("Zapisane zdjęcie jest puste.") }
                        return
                    }
                    if (size > MAX_PHOTO_BYTES) {
                        outFile.delete()
                        mainExecutor.execute { onError("Zdjęcie przekracza limit 15 MB.") }
                        return
                    }
                    val path = outFile.absolutePath
                    mainExecutor.execute { onCaptured(path, size) }
                } catch (e: Exception) {
                    outFile.delete()
                    mainExecutor.execute { onError("Błąd zapisu zdjęcia: ${e.message}") }
                }
            }

            override fun onError(exception: ImageCaptureException) {
                outFile.delete()
                mainExecutor.execute {
                    onError("Błąd aparatu: ${exception.message ?: exception.imageCaptureError}")
                }
            }
        },
    )
}
