package org.cointos.hub

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.File
import org.json.JSONObject

private const val RATE = 16000

// Called only after the shared dictation permission launcher grants RECORD_AUDIO.
@SuppressLint("MissingPermission")
internal suspend fun recordSpeech(file: File, stopped: () -> Boolean): Unit = withContext(Dispatchers.IO) {
    val mono = AudioFormat.CHANNEL_IN_MONO
    val format = AudioFormat.ENCODING_PCM_16BIT
    val minimum = AudioRecord.getMinBufferSize(RATE, mono, format)
    check(minimum > 0)
    val pcm = ByteArray(4096)
    val mic = AudioRecord(MediaRecorder.AudioSource.MIC, RATE, mono, format, maxOf(minimum, 8192))
    try {
        mic.startRecording()
        check(mic.recordingState == AudioRecord.RECORDSTATE_RECORDING)
        file.outputStream().use { output ->
            while (true) {
                val n = mic.read(pcm, 0, pcm.size, AudioRecord.READ_NON_BLOCKING)
                check(n >= 0)
                output.write(pcm, 0, n)
                if (stopped()) break
                delay(20)
            }
        }
        check(file.length() > 0)
    } finally {
        mic.release()
    }
}

internal fun Server.transcribe(pcm: File): String =
    exchange("dictate", pcm.asRequestBody("audio/pcm".toMediaType())) { JSONObject(it.string()).getString("text") }

internal data class SpeechUpdate(val partial: String, val finals: List<String>, val committed: Long)
internal typealias SpeechExchange = suspend (String, ByteArray) -> SpeechUpdate?

internal fun Server.speechChunk(route: String, pcm: ByteArray, client: okhttp3.OkHttpClient = http): SpeechUpdate? =
    pairedExchange(client, route, pcm.toRequestBody("audio/pcm".toMediaType())) {
        val json = JSONObject(it.string())
        if (!json.has("finals") && json.has("text")) return@pairedExchange null // file-only controller
        val finals = json.getJSONArray("finals")
        SpeechUpdate(json.getString("partial"), List(finals.length()) { finals.getString(it) }, json.getLong("committed"))
    }

// Read behind the recorder, never on its thread. An uncertain response invalidates the
// server cursor, not the recording: replay only audio beyond the last accepted pause.
internal suspend fun streamSpeech(file: File, done: () -> Boolean, exchange: SpeechExchange,
                                  update: (SpeechUpdate) -> Unit): Boolean {
    var checkpoint = 0L
    var offset = 0L
    var key = java.util.UUID.randomUUID()
    var start = true
    var retry = 500L
    java.io.RandomAccessFile(file, "r").use { reader ->
        while (true) {
            currentCoroutineContext().ensureActive()
            val closed = done()
            val available = reader.length() - offset
            if (!closed && available < 9600) {
                delay(20)
                continue
            }
            val finish = closed && available <= 32000
            val bytes = ByteArray(minOf(32000L, available).toInt())
            val route = "dictate?live=$key&offset=$offset&start=${if (start) 1 else 0}&finish=${if (finish) 1 else 0}"
            val result = try {
                withContext(Dispatchers.IO) {
                    reader.seek(offset)
                    reader.readFully(bytes)
                }
                exchange(route, bytes) ?: if (offset == 0L) return false
                    else throw java.io.IOException("Live controller changed during capture")
            } catch (e: java.io.IOException) {
                delay(retry)
                retry = minOf(5000L, retry * 2)
                offset = checkpoint
                key = java.util.UUID.randomUUID()
                start = true
                continue
            }
            currentCoroutineContext().ensureActive()
            check(result.committed in checkpoint..offset + bytes.size)
            update(result)
            checkpoint = result.committed
            offset += bytes.size
            start = false
            retry = 500L
            if (finish) return true
        }
    }
}
