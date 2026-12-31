package pl.scan2plan.capture.audio

import android.content.Context
import android.media.MediaRecorder
import android.os.Build
import java.io.File

/**
 * Offline local MPEG-4 AAC voice note recorder saving `.m4a` files into `filesDir/recordings/`.
 * Desktop `capture_io.py` imports `.m4a` into `workspace/recordings/` for Scan2Plan AI v0.5 notes.
 */
class VoiceNoteRecorder(private val context: Context) {
    private val lock = Any()
    private var recorder: MediaRecorder? = null
    private var activeFile: File? = null

    val isRecording: Boolean
        get() = synchronized(lock) { recorder != null }

    fun start(onMaxSizeReached: (() -> Unit)? = null): Result<File> = synchronized(lock) {
        if (recorder != null) {
            return Result.failure(IllegalStateException("Nagrywanie już trwa."))
        }
        return try {
            val dir = File(context.filesDir, "recordings").apply { mkdirs() }
            val outFile = File(dir, "rec_${System.currentTimeMillis()}.m4a")
            val mr = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                MediaRecorder(context)
            } else {
                @Suppress("DEPRECATION")
                MediaRecorder()
            }
            mr.setAudioSource(MediaRecorder.AudioSource.MIC)
            mr.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            mr.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            mr.setAudioEncodingBitRate(64_000)
            mr.setAudioSamplingRate(22_050)
            mr.setMaxFileSize(20L * 1024L * 1024L) // 20 MB cap
            mr.setOnInfoListener { _, what, _ ->
                if (what == MediaRecorder.MEDIA_RECORDER_INFO_MAX_FILESIZE_REACHED) {
                    onMaxSizeReached?.invoke()
                }
            }
            mr.setOutputFile(outFile.absolutePath)
            mr.prepare()
            mr.start()
            recorder = mr
            activeFile = outFile
            Result.success(outFile)
        } catch (t: Throwable) {
            abortLocked()
            Result.failure(t)
        }
    }

    fun stop(): Result<Pair<File, Long>> = synchronized(lock) {
        val mr = recorder ?: return Result.failure(IllegalStateException("Brak aktywnego nagrania."))
        val file = activeFile
        recorder = null
        activeFile = null
        return try {
            mr.setOnInfoListener(null)
            mr.stop()
            mr.release()
            if (file == null || !file.isFile || file.length() <= 0L) {
                file?.delete()
                Result.failure(IllegalStateException("Nagranie jest puste."))
            } else {
                Result.success(file to file.length())
            }
        } catch (t: Throwable) {
            try {
                mr.release()
            } catch (_: Throwable) {
            }
            file?.delete()
            Result.failure(t)
        }
    }

    fun abort() = synchronized(lock) {
        abortLocked()
    }

    private fun abortLocked() {
        val mr = recorder
        val file = activeFile
        recorder = null
        activeFile = null
        try {
            mr?.setOnInfoListener(null)
            mr?.stop()
        } catch (_: Throwable) {
        }
        try {
            mr?.release()
        } catch (_: Throwable) {
        }
        file?.delete()
    }
}
