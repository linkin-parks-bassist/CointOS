package org.cointos.hub

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.net.Uri
import android.os.SystemClock
import android.text.InputType
import android.text.format.Formatter
import android.util.Log
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnectionWrapper
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.InterceptPlatformTextInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.PlatformTextInputInterceptor
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp
import androidx.core.content.edit
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

actual typealias PlatformUri = Uri

actual fun emptyPlatformUri(): PlatformUri = Uri.EMPTY
actual fun parsePlatformUri(raw: String): PlatformUri = Uri.parse(raw)

actual fun monotonicNanos(): Long = SystemClock.elapsedRealtimeNanos()
actual fun monotonicMillis(): Long = SystemClock.elapsedRealtime()

actual fun hubLog(tag: String, message: String, error: Throwable?) {
    if (error != null) Log.w(tag, message, error) else Log.i(tag, message)
}

actual fun defaultServerOrigin(): String = DEFAULT_SERVER

actual fun openExternalTarget(target: String): Boolean = false

actual fun formatByteSize(bytes: Long): String {
    if (bytes < 1024) return "$bytes B"
    val kb = bytes / 1024.0
    if (kb < 1024) return "%.1f KB".format(kb)
    val mb = kb / 1024.0
    if (mb < 1024) return "%.1f MB".format(mb)
    return "%.1f GB".format(mb / 1024.0)
}

object AndroidPlatformHooks {
    @Volatile
    var onChatMessageSeen: ((Context, Server, Agent, Message) -> Unit)? = null

    @Volatile
    var coinAvatarResResolver: ((String) -> Int?)? = null
}

class SharedPrefsHubPrefs(private val prefs: SharedPreferences) : HubPrefs {
    override fun getBoolean(key: String, default: Boolean): Boolean = prefs.getBoolean(key, default)
    override fun putBoolean(key: String, value: Boolean) { prefs.edit().putBoolean(key, value).apply() }
    override fun getString(key: String, default: String?): String? = prefs.getString(key, default)
    override fun putString(key: String, value: String?) { prefs.edit().putString(key, value).apply() }
}

fun Context.hubPrefs(name: String = "hub"): HubPrefs =
    SharedPrefsHubPrefs(getSharedPreferences(name, Context.MODE_PRIVATE))

// Keep chat bodies out of the frequently updated cursor/preferences file. Only
// the current origin is retained. A bad entry is a miss, never a failed launch.
fun Context.conversationCache(origin: String): ConversationCache {
    val prefs = getSharedPreferences("conversations-v1", Context.MODE_PRIVATE)
    if (prefs.getString("origin", null) != origin) prefs.edit { clear(); putString("origin", origin) }
    return ConversationCache({ prefs.getString(it, null) }) { changes ->
        if (prefs.getString("origin", null) == origin) prefs.edit {
            changes.forEach { (key, value) -> putString(key, value) }
        }
    }
}

fun Hub.send(to: String, resolver: ContentResolver, folder: File, retryPrevious: Boolean = false) =
    send(to, { server.upload(resolver, it, folder) }, retryPrevious, server::publish)

fun VoiceDrafts(
    scope: CoroutineScope,
    origin: String,
    context: Context?,
    publish: suspend (Submission) -> String,
    upload: suspend (Pick) -> ChatFile,
    receipt: (String, String) -> Unit,
): VoiceDrafts = VoiceDrafts(scope, origin, context?.hubPrefs("voice-drafts"), publish, upload, receipt)

@Composable
actual fun rememberHubPrefs(): HubPrefs {
    val context = LocalContext.current
    return remember(context) { context.hubPrefs("hub") }
}

@Composable
actual fun ActiveEffect(vararg keys: Any?, block: suspend CoroutineScope.() -> Unit) {
    val owner = LocalLifecycleOwner.current
    LaunchedEffect(owner, *keys) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            block()
        }
    }
}

@Composable
actual fun PlatformBackHandler(enabled: Boolean, onBack: () -> Unit) {
    BackHandler(enabled = enabled, onBack = onBack)
}

@Composable
actual fun coinAvatarPainter(agentId: String): Painter? {
    val context = LocalContext.current
    val resId = remember(agentId, context) {
        AndroidPlatformHooks.coinAvatarResResolver?.invoke(agentId)
            ?: when (agentId) {
                "cointelamateur" -> context.resources.getIdentifier("coin_amateur", "drawable", context.packageName)
                "cointelprofessional" -> context.resources.getIdentifier("coin_professional", "drawable", context.packageName)
                "cointelpersonal" -> context.resources.getIdentifier("coin_personal", "drawable", context.packageName)
                else -> 0
            }.takeIf { it != 0 }
    }
    return resId?.let { painterResource(it) }
}

@Composable
actual fun rememberPlatformCopyText(): (String) -> Unit {
    val context = LocalContext.current
    return remember(context) {
        { text ->
            context.getSystemService(ClipboardManager::class.java)
                .setPrimaryClip(ClipData.newPlainText("Message", text))
        }
    }
}

@Composable
actual fun rememberPlatformSend(hub: Hub, agentId: String): (retryPrevious: Boolean) -> Unit {
    val context = LocalContext.current
    return remember(hub, agentId, context) {
        { retryPrevious ->
            hub.send(agentId, context.contentResolver, context.cacheDir, retryPrevious)
        }
    }
}

@Composable
actual fun rememberPlatformFilePicker(onPick: (Pick) -> Unit): () -> Unit {
    val context = LocalContext.current
    val resolver = context.contentResolver
    val scope = rememberCoroutineScope()
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) scope.launch {
            val replacement = withContext(Dispatchers.IO) { runCatching { capturePick(resolver, uri, context.cacheDir) } }
                .getOrDefault(Pick(uri))
            onPick(replacement)
        }
    }
    return remember(picker) { { picker.launch(arrayOf("*/*")) } }
}

// Match Telegram's Android composer: multiline text with sentence caps, no
// app-supplied AUTO_CORRECT bit, and the IME_NO_EXTRACT_UI/DONE options its
// EditText reports. Compose's defaults (AUTO_CORRECT + NO_FULLSCREEN +
// UNSPECIFIED action) are not what HeliBoard treats as a normal chat field.
const val COMPOSER_INPUT_TYPE = InputType.TYPE_CLASS_TEXT or
    InputType.TYPE_TEXT_FLAG_CAP_SENTENCES or InputType.TYPE_TEXT_FLAG_MULTI_LINE
const val COMPOSER_IME_OPTIONS = EditorInfo.IME_FLAG_NO_ENTER_ACTION or
    EditorInfo.IME_FLAG_NO_EXTRACT_UI or EditorInfo.IME_ACTION_DONE

// Compose buffers commitText until the outer batch ends, but dispatches editor
// actions immediately. Let the correction reach the draft before Hub snapshots it.
// Also remove the double-space period that HeliBoard/Gboard insert by deleting
// the preceding space and committing ". ": restore the single space instead.
@OptIn(ExperimentalComposeUiApi::class)
private val composerInput = PlatformTextInputInterceptor { request, session ->
    session.startInputMethod { info ->
        val target = request.createInputConnection(info)
        info.inputType = COMPOSER_INPUT_TYPE
        info.imeOptions = COMPOSER_IME_OPTIONS
        object : InputConnectionWrapper(target, false) {
            private var depth = 0
            private var pendingSend = false
            private var deletedSpace = false

            override fun beginBatchEdit(): Boolean =
                super.beginBatchEdit().also { if (it) depth++ }

            override fun performEditorAction(actionCode: Int): Boolean {
                if (depth == 0 || actionCode != EditorInfo.IME_ACTION_SEND)
                    return super.performEditorAction(actionCode)
                pendingSend = true
                return true
            }

            override fun endBatchEdit(): Boolean {
                val result = super.endBatchEdit()
                if (depth > 0 && --depth == 0 && pendingSend) {
                    pendingSend = false
                    super.performEditorAction(EditorInfo.IME_ACTION_SEND)
                }
                return result
            }

            private fun deletedOneSpace(beforeLength: Int, afterLength: Int): Boolean =
                beforeLength == 1 && afterLength == 0 &&
                    target.getTextBeforeCursor(1, 0)?.toString() == " "

            override fun deleteSurroundingText(beforeLength: Int, afterLength: Int): Boolean {
                val spaces = deletedOneSpace(beforeLength, afterLength)
                val result = super.deleteSurroundingText(beforeLength, afterLength)
                deletedSpace = result && spaces
                return result
            }

            override fun deleteSurroundingTextInCodePoints(beforeLength: Int, afterLength: Int): Boolean {
                val spaces = deletedOneSpace(beforeLength, afterLength)
                val result = super.deleteSurroundingTextInCodePoints(beforeLength, afterLength)
                deletedSpace = result && spaces
                return result
            }

            override fun setComposingText(text: CharSequence?, newCursorPosition: Int): Boolean {
                deletedSpace = false
                return super.setComposingText(text, newCursorPosition)
            }

            override fun finishComposingText(): Boolean {
                deletedSpace = false
                return super.finishComposingText()
            }

            override fun commitText(text: CharSequence?, newCursorPosition: Int): Boolean {
                val restoreSpace = deletedSpace
                deletedSpace = false
                val value = text?.toString()
                if (restoreSpace && (value == ". " || value == ".\u00A0"))
                    return super.commitText(" ", newCursorPosition)
                return super.commitText(text, newCursorPosition)
            }
        }
    }
}

@OptIn(ExperimentalComposeUiApi::class)
@Composable
actual fun PlatformComposerHost(onSend: () -> Unit, onAttach: (Pick) -> Unit, onNewline: () -> Unit, content: @Composable () -> Unit) {
    InterceptPlatformTextInput(composerInput, content)
}

actual val platformSwipeReply: Boolean = true
actual val platformComposerUsesTextFieldValue: Boolean = false

actual fun Modifier.platformContextMenu(onOpen: () -> Unit): Modifier = this

@Composable
actual fun PlatformInlineMedia(hub: Hub, message: Message, file: ChatFile, gesture: ListMenuGesture) {
    InlineMedia(hub, message, file, gesture)
}

@Composable
actual fun PlatformReplyImage(hub: Hub, reply: ReplyReference) {
    reply.image?.let { file ->
        val server = hub.server
        val context = LocalContext.current
        val pixels = with(LocalDensity.current) { 40.dp.roundToPx() }
        key(server.origin, reply.id, file, pixels) {
            val thumbnail by produceState<ImageBitmap?>(null, server.origin, reply.id, file, pixels) {
                value = try {
                    // The sender and snippet still identify an unavailable image.
                    loadChatBitmap(context.applicationContext, server, reply.id, file,
                        maxOf(pixels * 2, 96), maxOf(pixels.toLong() * pixels * 4, 4096))?.asImageBitmap()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    null
                }
            }
            thumbnail?.let {
                Image(it, file.name, Modifier.size(40.dp),
                    contentScale = ContentScale.Crop)
            }
        }
    }
}

@Composable
actual fun FileLink(hub: Hub, file: ChatFile) {
    val server = hub.server
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    Row(Modifier.clickable(enabled = !busy, onClickLabel = "Open file") {
        busy = true
        scope.launch {
            try {
                val intent = hub.connection.cached { server.viewer(context, file) }
                context.startActivity(intent)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (e.isOutage()) return@launch
                val text = if (e is ActivityNotFoundException) "No viewer installed for this file." else "Couldn’t open file."
                Toast.makeText(context, text, Toast.LENGTH_SHORT).show()
            } finally {
                busy = false
            }
        }
    }.heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (busy) CircularProgressIndicator(Modifier.size(20.dp)) else Symbol(Glyph.Attach, "File")
        Column {
            Text(file.name, style = type.titleSmall)
            Text(Formatter.formatFileSize(context, file.size), style = type.labelSmall)
        }
    }
}

@Composable
actual fun rememberPlatformCacheDir(): File {
    val context = LocalContext.current.applicationContext
    return remember(context) { context.cacheDir }
}

@Composable
actual fun rememberDictation(hub: Hub, id: String): Dictation {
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

@Composable
actual fun rememberOnChatMessageSeen(): (Server, Agent, Message) -> Unit {
    val context = LocalContext.current
    return remember(context) {
        { server, agent, message ->
            AndroidPlatformHooks.onChatMessageSeen?.invoke(context, server, agent, message)
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
actual fun isImeVisibleNow(): Boolean = WindowInsets.isImeVisible

@Composable
actual fun PlatformSelectableText(content: @Composable () -> Unit) {
    // Android chat bubbles keep touch long-press free for MessageMenu.
    content()
}

actual fun platformDeviceLabel(): String = "On this phone"
