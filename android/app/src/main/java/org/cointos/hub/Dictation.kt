package org.cointos.hub

import android.Manifest
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.*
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
    val voice = remember(context, server) { Dictation(context, server, scope) { currentInsert(it) } }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (it) voice.start() else voice.cancel("Allow microphone access in Settings to dictate.")
    }
    voice.requestPermission = { permission.launch(Manifest.permission.RECORD_AUDIO) }
    if (voice.confirmProvider) {
        val system = SpeechRecognizer.isRecognitionAvailable(context)
        AlertDialog(onDismissRequest = voice::dismiss, title = { Text("Dictate message") },
            text = {
                Column {
                    Text("Parakeet sends this recording to ${server.host} for transcription. Hold to record: release to send, slide up to lock.")
                    TextButton({ voice.selectHost(true) }) { Text("Use Parakeet") }
                    if (!voice.local && system) {
                        Text("Android’s speech provider may send audio online even when asked to work offline.")
                        TextButton({ voice.selectHost(false) }) { Text("Use once") }
                    }
                }
            },
            confirmButton = {
                if (voice.local) TextButton({ voice.selectHost(false) }) { Text("Use on-device") }
            },
            dismissButton = { TextButton(voice::dismiss) { Text("Cancel") } })
    }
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
    LaunchedEffect(voice.session, voice.finishing) {
        if (voice.session != null) {
            delay(if (voice.finishing) 10000L else 60000L)
            if (voice.finishing) voice.cancel("No speech result. Try again.") else voice.toggle()
        }
    }
    return voice
}

internal class Dictation(private val context: Context, private val server: Server,
                         private val scope: CoroutineScope, private val insert: (String) -> Unit) {
    var session by mutableStateOf<SpeechRecognizer?>(null)
        private set
    private var hostJob by mutableStateOf<Job?>(null)
    private var host = false
    val listening get() = session != null || hostJob != null
    var finishing by mutableStateOf(false)
        private set
    var confirmProvider by mutableStateOf(false)
        private set
    var local = false
        private set
    var level by mutableStateOf(0f)
        private set
    lateinit var requestPermission: () -> Unit
    private var error by mutableStateOf<String?>(null)
    val notice get() = when {
        finishing -> "Transcribing…"
        hostJob != null -> "Parakeet listening… Release to send, slide up to lock."
        listening -> "Listening… Release to send, slide up to lock."
        else -> error
    }

    fun dismiss() { confirmProvider = false }

    fun selectHost(useHost: Boolean) {
        dismiss()
        host = useHost
        requestPermission()
    }

    fun choose() {
        local = Build.VERSION.SDK_INT >= 31 && SpeechRecognizer.isOnDeviceRecognitionAvailable(context)
        confirmProvider = true
    }

    fun cancel(reason: String? = null) {
        val old = session
        hostJob?.cancel()
        hostJob = null
        session = null
        finishing = false
        level = 0f
        error = reason
        old?.destroy()
    }

    fun toggle() {
        val active = session
        if (listening) {
            finishing = true
            active?.stopListening()
            return
        }
        choose()
        if (local) selectHost(false)
    }

    private fun complete(words: String?) {
        if (words.isNullOrBlank()) cancel("No speech detected. Try again.")
        else {
            cancel()
            insert(words)
        }
    }

    fun start() {
        if (host) {
            hostJob = scope.launch {
                try {
                    val pcm = recordSpeech { finishing }
                    finishing = true
                    complete(withContext(Dispatchers.IO) { server.transcribe(pcm) })
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    ensureActive()
                    this@Dictation.cancel(if (finishing) "Parakeet: ${e.connectionHint()}" else "Couldn’t record. Check microphone access.")
                }
            }
            return
        }
        try {
            val recognizer = if (local && Build.VERSION.SDK_INT >= 31)
                SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
            else SpeechRecognizer.createSpeechRecognizer(context)
            session = recognizer
            recognizer.setRecognitionListener(object : RecognitionListener {
                override fun onEndOfSpeech() {
                    if (session === recognizer) finishing = true
                }
                override fun onResults(results: Bundle?) {
                    if (session !== recognizer) return
                    val words = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                        ?.firstOrNull { it.isNotBlank() }
                    complete(words)
                }
                override fun onError(code: Int) {
                    if (session !== recognizer) return
                    when (code) {
                        SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT ->
                            cancel("No speech detected. Try again.")
                        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS ->
                            cancel("Allow microphone access in Settings to dictate.")
                        else -> unavailable()
                    }
                }
                override fun onReadyForSpeech(params: Bundle?) {}
                override fun onBeginningOfSpeech() {}
                override fun onRmsChanged(rmsdB: Float) {
                    if (session === recognizer) level = ((rmsdB + 2f) / 12f).coerceIn(0f, 1f)
                }
                override fun onBufferReceived(buffer: ByteArray?) {}
                override fun onPartialResults(partialResults: Bundle?) {}
                override fun onEvent(eventType: Int, params: Bundle?) {}
            })
            recognizer.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true))
        } catch (_: RuntimeException) {
            unavailable()
        }
    }

    private fun unavailable() {
        cancel("Speech recognition failed. Check your speech service and language pack.")
        if (local) {
            local = false
            confirmProvider = true
        }
    }
}
