package org.cointos.hub

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.io.File
import kotlinx.coroutines.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

fun Server.transcribe(pcm: File): String =
    exchange("dictate", pcm.asRequestBody("audio/pcm".toMediaType())) { JSONObject(it.string()).getString("text") }

data class SpeechUpdate(val partial: String, val finals: List<String>, val committed: Long,
                        val received: Long? = null)
typealias SpeechExchange = suspend (String, ByteArray) -> SpeechUpdate?

private val speechLog = java.util.logging.Logger.getLogger("HubSpeech")

fun Server.speechChunk(route: String, pcm: ByteArray, client: okhttp3.OkHttpClient = http): SpeechUpdate? {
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
suspend fun streamSpeech(file: File, done: () -> Boolean, exchange: SpeechExchange,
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

fun appendSpeech(draft: String, words: String): String {
    if (words.isBlank()) return draft
    val separator = if (draft.isEmpty() || draft.last().isWhitespace()) "" else " "
    return draft + separator + words.trim()
}

enum class HoldPhase { Idle, Recording, Locked, Discarded, Finishing }

class Dictation(
    private val scope: CoroutineScope,
    private val cache: File,
    private val record: suspend (File, () -> Boolean) -> Unit,
    private val transcribe: suspend (File) -> String,
    private val permitted: () -> Boolean,
    private val feedback: (String) -> Unit,
    private val send: (String) -> Unit
) {
    var exchange: SpeechExchange? = null
    var partial by mutableStateOf("")
        private set
    private var job: Job? = null
    private var released = CompletableDeferred<Unit>()
    var phase by mutableStateOf(HoldPhase.Idle)
        private set
    val listening get() = phase != HoldPhase.Idle
    val finishing get() = phase == HoldPhase.Finishing

    fun press() {
        if (listening) return
        if (!permitted()) return
        phase = HoldPhase.Recording
        val stop = CompletableDeferred<Unit>()
        released = stop
        job = scope.launch {
            var recording: File? = null
            try {
                val pcm = File.createTempFile("voice-", ".pcm", cache)
                recording = pcm
                val live = exchange
                if (live == null) {
                    record(pcm) { stop.isCompleted }
                } else {
                    val streamed = coroutineScope {
                        val capture = launch { record(pcm) { stop.isCompleted } }
                        streamSpeech(pcm, { capture.isCompleted && stop.isCompleted }, live) { result ->
                            partial = result.partial
                            result.finals.filter { it.isNotBlank() }.forEach(send)
                        }
                    }
                    if (streamed) return@launch
                    feedback("Older server: transcribing on release.")
                }
                stop.await()
                val words = transcribe(pcm)
                ensureActive()
                if (words.isNotBlank()) send(words)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                ensureActive()
                if (!finishing) feedback("Couldn’t record. Check microphone access.")
                else e.featureHint()?.let { feedback("Voice: $it") }
            } finally {
                recording?.delete()
                if (released === stop) {
                    partial = ""
                    if (phase != HoldPhase.Discarded) phase = HoldPhase.Idle
                }
            }
        }
    }

    fun drag(left: Float, up: Float, cancelPx: Float, lockPx: Float) {
        if (phase != HoldPhase.Recording) return
        when {
            left >= cancelPx -> {
                // Ignore further travel until lift so the gesture cannot restart capture.
                partial = ""
                phase = HoldPhase.Discarded
                job?.cancel()
            }
            up >= lockPx -> phase = HoldPhase.Locked
        }
    }

    fun release() {
        when (phase) {
            HoldPhase.Recording -> finish()
            HoldPhase.Discarded -> phase = HoldPhase.Idle
            else -> Unit
        }
    }

    fun finish() {
        if (phase != HoldPhase.Recording && phase != HoldPhase.Locked) return
        phase = HoldPhase.Finishing
        released.complete(Unit)
    }

    // Locked mode: tapping the mic stops capture and sends what was said.
    fun stopLocked() {
        if (phase == HoldPhase.Locked) finish()
    }

    fun cancel() {
        job?.cancel()
        partial = ""
        phase = HoldPhase.Idle
    }
}
