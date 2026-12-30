package org.cointos.hub

import java.io.File
import android.Manifest
import android.widget.Toast
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.*

internal fun appendSpeech(draft: String, words: String): String {
    if (words.isBlank()) return draft
    val separator = if (draft.isEmpty() || draft.last().isWhitespace()) "" else " "
    return draft + separator + words.trim()
}

@Composable
internal fun rememberDictation(hub: Hub, id: String): Dictation {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = hub.voiceScope
    fun feedback(message: String) = Toast.makeText(context, message, Toast.LENGTH_SHORT).show()
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        // The permission dialog interrupts the gesture. Never start the mic from a late grant.
        if (!granted) feedback("Allow microphone access in Settings to record.")
    }
    val voice = remember(context, hub, id) {
        Dictation(scope, context.cacheDir, ::recordSpeech, { pcm -> hub.request { hub.server.transcribe(pcm) } },
            permitted = {
                if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) true
                else {
                    permission.launch(Manifest.permission.RECORD_AUDIO)
                    false
                }
            }, feedback = ::feedback) { hub.queueVoice(id, it) }.apply {
            exchange = { route, bytes -> hub.request { hub.server.speechChunk(route, bytes) } }
        }
    }
    DisposableEffect(lifecycle, voice) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP && !voice.finishing) voice.cancel()
        }
        lifecycle.addObserver(observer)
        onDispose {
            lifecycle.removeObserver(observer)
            if (!voice.finishing) voice.cancel()
        }
    }
    return voice
}

internal enum class HoldPhase { Idle, Recording, Locked, Discarded, Finishing }

internal class Dictation(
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
