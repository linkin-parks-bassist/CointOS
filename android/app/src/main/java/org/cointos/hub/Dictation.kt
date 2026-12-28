package org.cointos.hub

import java.io.File
import android.Manifest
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
internal fun rememberDictation(server: Server, insert: (String) -> Unit): Dictation {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val currentInsert by rememberUpdatedState(insert)
    val scope = rememberCoroutineScope()
    var permissionNotice by remember { mutableStateOf<String?>(null) }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        // The permission dialog interrupts the gesture. Never start the mic from a late grant.
        permissionNotice = if (granted) null else "Allow microphone access in Settings to record."
    }
    val voice = remember(context, server) {
        Dictation(scope, context.cacheDir, ::recordSpeech, { pcm -> withContext(Dispatchers.IO) { server.transcribe(pcm) } },
            permitted = {
                permissionNotice = null
                if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) true
                else {
                    permission.launch(Manifest.permission.RECORD_AUDIO)
                    false
                }
            }) { currentInsert(it) }
    }
    permissionNotice?.let { Notice(it) }
    DisposableEffect(lifecycle, voice) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) voice.cancel()
        }
        lifecycle.addObserver(observer)
        onDispose {
            lifecycle.removeObserver(observer)
            voice.cancel()
        }
    }
    return voice
}

internal class Dictation(
    private val scope: CoroutineScope,
    private val cache: File,
    private val record: suspend (File, () -> Boolean) -> Unit,
    private val transcribe: suspend (File) -> String,
    private val permitted: () -> Boolean,
    private val send: (String) -> Unit
) {
    private var job: Job? = null
    private var released = CompletableDeferred<Unit>()
    var phase by mutableStateOf(HoldPhase.Idle)
        private set
    var notice by mutableStateOf<String?>(null)
        private set
    val listening get() = phase != HoldPhase.Idle
    val finishing get() = phase == HoldPhase.Finishing

    fun press() {
        if (listening) return
        notice = null
        if (!permitted()) return
        phase = HoldPhase.Recording
        val stop = CompletableDeferred<Unit>()
        released = stop
        job = scope.launch {
            var recording: File? = null
            try {
                val pcm = File.createTempFile("voice-", ".pcm", cache)
                recording = pcm
                record(pcm) { stop.isCompleted }
                stop.await()
                notice = null
                val words = transcribe(pcm)
                ensureActive()
                if (words.isBlank()) notice = "No speech detected. Try again."
                else send(words)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                ensureActive()
                notice = if (finishing) "Voice: ${e.connectionHint()}" else "Couldn’t record. Check microphone access."
            } finally {
                recording?.delete()
                if (released === stop) phase = HoldPhase.Idle
            }
        }
    }

    fun drag(dyUp: Float, lock: Float, cancel: Float) {
        phase = holdPhase(phase, dyUp, lock, cancel)
    }

    fun release() {
        when (phase) {
            HoldPhase.Cancelling -> cancel()
            HoldPhase.Recording -> finish()
            else -> Unit
        }
    }

    fun finish() {
        if (!listening || finishing) return
        phase = HoldPhase.Finishing
        released.complete(Unit)
    }

    fun cancel() {
        job?.cancel()
        phase = HoldPhase.Idle
        notice = null
    }
}
