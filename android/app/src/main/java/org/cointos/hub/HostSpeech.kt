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

internal data class SpeechUpdate(val partial: String, val finals: List<String>, val committed: Long,
                                 val received: Long? = null)
internal typealias SpeechExchange = suspend (String, ByteArray) -> SpeechUpdate?

private val speechLog = java.util.logging.Logger.getLogger("HubSpeech")

internal fun Server.speechChunk(route: String, pcm: ByteArray, client: okhttp3.OkHttpClient = http): SpeechUpdate? {
    val begin = System.nanoTime()
    var post = 0L
    try {
        return pairedExchange(client, route, pcm.toRequestBody("audio/pcm".toMediaType()), started = {
            if (it.request().method == "POST") post = System.nanoTime()
        }) {
            val json = JSONObject(it.string())
            if (!json.has("finals") && json.has("text")) return@pairedExchange null // file-only controller
            val finals = json.getJSONArray("finals")
            SpeechUpdate(json.getString("partial"), List(finals.length()) { finals.getString(it) },
                json.getLong("committed"), if (json.has("received")) json.getLong("received") else null)
        }
    } finally {
        val end = System.nanoTime()
        val helloEnd = if (post == 0L) end else post
        speechLog.info("$route bytes=${pcm.size} hello_ms=${(helloEnd - begin) / 1000000} post_ms=${(end - helloEnd) / 1000000}")
    }
}

// Freeze each outstanding request even if capture grows or stops during a retry.
// Only a missing stream (410) invalidates the received cursor.
internal suspend fun streamSpeech(file: File, done: () -> Boolean, exchange: SpeechExchange,
                                  update: (SpeechUpdate) -> Unit): Boolean {
    var checkpoint = 0L
    var offset = 0L
    var key = java.util.UUID.randomUUID()
    var start = true
    var replayUntil = 0L
    java.io.RandomAccessFile(file, "r").use { reader ->
        chunks@ while (true) {
            currentCoroutineContext().ensureActive()
            val closed = done()
            val available = reader.length() - offset
            if (!closed && available < 9600 && offset >= replayUntil) {
                delay(20)
                continue
            }
            val finish = closed && available <= 32000
            val bytes = ByteArray(minOf(32000L, available).toInt())
            val replay = (replayUntil - offset).coerceIn(0L, bytes.size.toLong())
            val route = "dictate?live=$key&offset=$offset&replay=$replay&start=${if (start) 1 else 0}&finish=${if (finish) 1 else 0}"
            withContext(Dispatchers.IO) {
                reader.seek(offset)
                reader.readFully(bytes)
            }
            var retry = 100L
            var result: SpeechUpdate
            while (true) {
                try {
                    result = exchange(route, bytes) ?: if (offset == 0L) return false
                        else throw java.io.IOException("Live controller changed during capture")
                    break
                } catch (e: java.io.IOException) {
                    val status = (e as? HttpFailure)?.status
                    speechLog.info("$route retry=${status ?: e.javaClass.simpleName}")
                    if (status == 410 && !start) {
                        replayUntil = maxOf(replayUntil, offset + bytes.size)
                        offset = checkpoint
                        key = java.util.UUID.randomUUID()
                        start = true
                        continue@chunks
                    }
                    delay(retry)
                    retry = minOf(5000L, retry * 2)
                }
            }
            currentCoroutineContext().ensureActive()
            check(result.received == null || result.received == offset + bytes.size)
            check(result.committed in checkpoint..offset + bytes.size)
            update(result)
            checkpoint = result.committed
            offset += bytes.size
            start = false
            if (finish) return true
        }
    }
}
