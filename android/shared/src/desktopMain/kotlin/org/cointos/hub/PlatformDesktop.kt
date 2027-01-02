package org.cointos.hub

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.painter.BitmapPainter
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.graphics.toComposeImageBitmap
import androidx.compose.ui.input.key.*
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerType
import androidx.compose.ui.input.pointer.isSecondaryPressed
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import java.awt.FileDialog
import java.awt.Frame
import java.awt.Toolkit
import java.awt.datatransfer.StringSelection
import java.io.File
import java.net.URLConnection
import java.util.Properties
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.jetbrains.skia.Image as SkiaImage

actual abstract class PlatformUri {
    actual abstract override fun toString(): String
}

private class DesktopPlatformUri(val value: String) : PlatformUri() {
    override fun toString(): String = value
    override fun equals(other: Any?): Boolean = other is DesktopPlatformUri && value == other.value
    override fun hashCode(): Int = value.hashCode()
}

actual fun emptyPlatformUri(): PlatformUri = DesktopPlatformUri("")
actual fun parsePlatformUri(raw: String): PlatformUri = DesktopPlatformUri(raw)

actual fun monotonicNanos(): Long = System.nanoTime()
actual fun monotonicMillis(): Long = System.nanoTime() / 1_000_000L

actual fun hubLog(tag: String, message: String, error: Throwable?) {
    System.err.println("[$tag] $message")
    error?.printStackTrace(System.err)
}

actual fun defaultServerOrigin(): String {
    val env = System.getenv("COINTOS_HUB_URL")?.trim()
    if (!env.isNullOrEmpty() && Server.parse(env) != null) return env
    return DEFAULT_LOCAL_SERVER
}

actual fun openExternalTarget(target: String): Boolean {
    val home = System.getProperty("user.home").orEmpty()
    val showUser = File(home, ".local/bin/show_user.py")
    val command = when {
        showUser.canExecute() -> listOf(showUser.absolutePath, target)
        else -> listOf("show_user.py", target)
    }
    return runCatching {
        ProcessBuilder(command).redirectErrorStream(true).start()
        true
    }.recoverCatching {
        ProcessBuilder(listOf("xdg-open", target)).redirectErrorStream(true).start()
        true
    }.getOrDefault(false)
}

actual fun formatByteSize(bytes: Long): String {
    if (bytes < 1024) return "$bytes B"
    val kb = bytes / 1024.0
    if (kb < 1024) return "%.1f KB".format(kb)
    val mb = kb / 1024.0
    if (mb < 1024) return "%.1f MB".format(mb)
    return "%.1f GB".format(mb / 1024.0)
}

fun desktopConfigDir(): File {
    val xdg = System.getenv("XDG_CONFIG_HOME")?.takeIf { it.isNotBlank() }
    val base = if (xdg != null) File(xdg) else File(System.getProperty("user.home"), ".config")
    return File(base, "cointos").apply { mkdirs() }
}

fun desktopCacheDir(): File {
    val xdg = System.getenv("XDG_CACHE_HOME")?.takeIf { it.isNotBlank() }
    val base = if (xdg != null) File(xdg) else File(System.getProperty("user.home"), ".cache")
    return File(base, "cointos-hub").apply { mkdirs() }
}

class PropertiesHubPrefs(private val file: File) : HubPrefs {
    private val props = Properties()

    init {
        if (file.isFile) {
            runCatching { file.inputStream().use { props.load(it) } }
        }
    }

    @Synchronized
    private fun flush() {
        runCatching {
            file.parentFile?.mkdirs()
            file.outputStream().use { props.store(it, "CointOS Hub Desktop") }
        }
    }

    @Synchronized
    override fun getBoolean(key: String, default: Boolean): Boolean =
        props.getProperty(key)?.toBooleanStrictOrNull() ?: default

    @Synchronized
    override fun putBoolean(key: String, value: Boolean) {
        props.setProperty(key, value.toString())
        flush()
    }

    @Synchronized
    override fun getString(key: String, default: String?): String? =
        props.getProperty(key) ?: default

    @Synchronized
    override fun putString(key: String, value: String?) {
        if (value == null) props.remove(key) else props.setProperty(key, value)
        flush()
    }
}

private val sharedDesktopPrefs by lazy {
    PropertiesHubPrefs(File(desktopConfigDir(), "hub-desktop.properties"))
}

fun desktopPrefs(): HubPrefs = sharedDesktopPrefs

fun desktopConversationCache(origin: String): ConversationCache {
    val file = File(desktopCacheDir(), "conversations-v1.properties")
    val prefs = PropertiesHubPrefs(file)
    if (prefs.getString("origin", null) != origin) {
        file.delete()
        val fresh = PropertiesHubPrefs(file)
        fresh.putString("origin", origin)
        return ConversationCache({ fresh.getString(it, null) }) { changes ->
            if (fresh.getString("origin", null) == origin) {
                changes.forEach { (k, v) -> fresh.putString(k, v) }
            }
        }
    }
    return ConversationCache({ prefs.getString(it, null) }) { changes ->
        if (prefs.getString("origin", null) == origin) {
            changes.forEach { (k, v) -> prefs.putString(k, v) }
        }
    }
}

fun Server.uploadDesktop(pick: Pick, cacheDir: File = desktopCacheDir()): ChatFile {
    val rawPath = pick.uri.toString()
    val snap = pick.snapshot ?: run {
        val file = File(rawPath)
        snapshot(file.inputStream(), cacheDir)
    }
    val name = pick.name ?: File(rawPath).name.ifEmpty { "file" }
    val mime = pick.mime ?: URLConnection.guessContentTypeFromName(name) ?: "application/octet-stream"
    return uploadAttachment({ route, body -> exchange(route, body) { it.string() } }, name, mime, snap)
}

@Composable
actual fun rememberHubPrefs(): HubPrefs = sharedDesktopPrefs

@Composable
actual fun ActiveEffect(vararg keys: Any?, block: suspend CoroutineScope.() -> Unit) {
    LaunchedEffect(*keys) {
        block()
    }
}

@Composable
actual fun PlatformBackHandler(enabled: Boolean, onBack: () -> Unit) {
    // Desktop navigation uses toolbar Back button and split-pane layout.
}

private val avatarCache = mutableMapOf<String, ImageBitmap?>()

@Composable
actual fun coinAvatarPainter(agentId: String): Painter? {
    val resourceName = when (agentId) {
        "cointelamateur" -> "avatars/coin_amateur.png"
        "cointelprofessional" -> "avatars/coin_professional.png"
        "cointelpersonal" -> "avatars/coin_personal.png"
        else -> return null
    }
    val bitmap = remember(resourceName) {
        avatarCache.getOrPut(resourceName) {
            runCatching {
                val stream = Thread.currentThread().contextClassLoader?.getResourceAsStream(resourceName)
                    ?: PlatformUri::class.java.classLoader?.getResourceAsStream(resourceName)
                stream?.use { SkiaImage.makeFromEncoded(it.readBytes()).toComposeImageBitmap() }
            }.getOrNull()
        }
    }
    return bitmap?.let { BitmapPainter(it) }
}

@Composable
actual fun rememberPlatformCopyText(): (String) -> Unit = remember {
    { text ->
        runCatching {
            Toolkit.getDefaultToolkit().systemClipboard.setContents(StringSelection(text), null)
        }
    }
}

@Composable
actual fun rememberPlatformSend(hub: Hub, agentId: String): (retryPrevious: Boolean) -> Unit {
    val cacheDir = rememberPlatformCacheDir()
    return remember(hub, agentId, cacheDir) {
        { retryPrevious ->
            hub.send(agentId, { hub.server.uploadDesktop(it, cacheDir) }, retryPrevious, hub.server::publish)
        }
    }
}

@Composable
actual fun rememberPlatformFilePicker(onPick: (Pick) -> Unit): () -> Unit {
    val scope = rememberCoroutineScope()
    val cacheDir = rememberPlatformCacheDir()
    return remember(scope, cacheDir, onPick) {
        {
            scope.launch(Dispatchers.IO) {
                val dialog = FileDialog(null as Frame?, "Attach file", FileDialog.LOAD)
                dialog.isVisible = true
                val dir = dialog.directory
                val fileName = dialog.file
                dialog.dispose()
                if (dir != null && fileName != null) {
                    val chosen = File(dir, fileName)
                    val mime = URLConnection.guessContentTypeFromName(chosen.name) ?: "application/octet-stream"
                    val snap = runCatching { snapshot(chosen.inputStream(), cacheDir) }.getOrNull()
                    val pick = Pick(parsePlatformUri(chosen.absolutePath), name = chosen.name, mime = mime, snapshot = snap)
                    withContext(Dispatchers.Main) { onPick(pick) }
                }
            }
        }
    }
}

enum class ComposerEnterAction { Send, Newline, None }

fun composerEnterAction(key: Key, shift: Boolean, keyDown: Boolean): ComposerEnterAction = when {
    !keyDown || (key != Key.Enter && key != Key.NumPadEnter) -> ComposerEnterAction.None
    shift -> ComposerEnterAction.Newline
    else -> ComposerEnterAction.Send
}

@Composable
actual fun PlatformComposerHost(onSend: () -> Unit, onAttach: (Pick) -> Unit, onNewline: () -> Unit, content: @Composable () -> Unit) {
    val cacheDir = rememberPlatformCacheDir()
    Box(Modifier.onPreviewKeyEvent { event ->
        when (composerEnterAction(event.key, event.isShiftPressed, event.type == KeyEventType.KeyDown)) {
            ComposerEnterAction.Send -> {
                onSend()
                true
            }
            ComposerEnterAction.Newline -> {
                onNewline()
                true
            }
            ComposerEnterAction.None -> {
                if (event.type == KeyEventType.KeyDown &&
                    event.key == Key.V && event.isCtrlPressed && !event.isAltPressed
                ) {
                    val pick = readClipboardImage(cacheDir)
                    if (pick != null) {
                        onAttach(pick)
                        true
                    } else {
                        false
                    }
                } else {
                    false
                }
            }
        }
    }) {
        content()
    }
}

actual val platformSwipeReply: Boolean = false
actual val platformComposerUsesTextFieldValue: Boolean = true

actual fun Modifier.platformContextMenu(onOpen: () -> Unit): Modifier =
    pointerInput(onOpen) {
        awaitEachGesture {
            val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
            if (down.type == PointerType.Mouse && currentEvent.buttons.isSecondaryPressed) {
                down.consume()
                onOpen()
                // Swallow the rest of the right-click so the nested text
                // SelectionContainer does not also open its Copy-only menu.
                while (true) {
                    val event = awaitPointerEvent(PointerEventPass.Initial)
                    event.changes.forEach { it.consume() }
                    if (event.changes.none { it.pressed }) break
                }
            }
        }
    }

@Composable
actual fun PlatformInlineMedia(hub: Hub, message: Message, file: ChatFile, gesture: ListMenuGesture) {
    val cacheDir = rememberPlatformCacheDir()
    val server = hub.server
    val scope = rememberCoroutineScope()
    var menu by remember { mutableStateOf(false) }
    val bitmap by produceState<ImageBitmap?>(null, server.origin, file) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                val cached = hub.connection.cached { server.cachedAttachment(cacheDir, file) }
                SkiaImage.makeFromEncoded(cached.readBytes()).toComposeImageBitmap()
            }.getOrNull()
        }
    }
    Box {
        if (bitmap != null) {
            Image(
                bitmap = bitmap!!,
                contentDescription = file.name,
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 280.dp)
                    .clickable {
                        scope.launch(Dispatchers.IO) {
                            runCatching { server.cachedAttachment(cacheDir, file) }.getOrNull()
                                ?.let { openExternalTarget(it.absolutePath) }
                        }
                    },
                contentScale = ContentScale.Fit,
            )
        } else {
            FileLink(hub, file)
        }
        MessageMenu(hub, message, menu, { menu = false })
    }
}

@Composable
actual fun PlatformReplyImage(hub: Hub, reply: ReplyReference) {
    val file = reply.image ?: return
    val cacheDir = rememberPlatformCacheDir()
    val server = hub.server
    val bitmap by produceState<ImageBitmap?>(null, server.origin, reply.id, file) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                val cached = server.cachedAttachment(cacheDir, file)
                SkiaImage.makeFromEncoded(cached.readBytes()).toComposeImageBitmap()
            }.getOrNull()
        }
    }
    bitmap?.let {
        Image(it, file.name, Modifier.size(40.dp), contentScale = ContentScale.Crop)
    }
}

@Composable
actual fun FileLink(hub: Hub, file: ChatFile) {
    val server = hub.server
    val cacheDir = rememberPlatformCacheDir()
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    Row(
        Modifier
            .clickable(enabled = !busy, onClickLabel = "Open file") {
                busy = true
                scope.launch {
                    try {
                        val cached = hub.connection.cached { server.cachedAttachment(cacheDir, file) }
                        withContext(Dispatchers.IO) { openExternalTarget(cached.absolutePath) }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        hubLog("FileLink", "Could not open ${file.name}", e)
                    } finally {
                        busy = false
                    }
                }
            }
            .heightIn(min = 48.dp)
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (busy) CircularProgressIndicator(Modifier.size(20.dp)) else Symbol(Glyph.Attach, "File")
        Column {
            Text(file.name, style = type.titleSmall)
            Text(formatByteSize(file.size), style = type.labelSmall)
        }
    }
}

@Composable
actual fun rememberPlatformCacheDir(): File = remember { desktopCacheDir() }

@Composable
actual fun rememberDictation(hub: Hub, id: String): Dictation {
    val cacheDir = rememberPlatformCacheDir()
    val voice = remember(hub, id, cacheDir) {
        fun feedback(message: String) {
            hubLog("Dictation", message)
            sendDesktopNotification("CointOS Hub · Dictation", message)
        }
        Dictation(
            scope = hub.voiceScope,
            cache = cacheDir,
            record = { file, stopped -> recordDesktopSpeech(file, stopped) },
            transcribe = { pcm -> hub.request { hub.server.transcribe(pcm) } },
            permitted = {
                if (desktopMicrophoneAvailable()) true
                else {
                    feedback("No microphone available.")
                    false
                }
            },
            feedback = ::feedback,
            send = { hub.queueVoice(id, it) },
        ).apply {
            exchange = { route, bytes -> hub.request { hub.server.speechChunk(route, bytes) } }
        }
    }
    DisposableEffect(voice) {
        onDispose {
            if (!voice.finishing) voice.cancel()
        }
    }
    return voice
}

@Composable
actual fun rememberOnChatMessageSeen(): (Server, Agent, Message) -> Unit = remember {
    { _, _, message ->
        DesktopNotificationRegistry.tracker.markSeen(message.seq)
    }
}

@Composable
actual fun isImeVisibleNow(): Boolean = false

@Composable
actual fun PlatformSelectableText(content: @Composable () -> Unit) {
    SelectionContainer(content = content)
}

actual fun platformDeviceLabel(): String = "On this computer"
