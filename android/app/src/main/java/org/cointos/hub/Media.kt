package org.cointos.hub

import android.media.MediaMetadataRetriever
import android.widget.MediaController
import android.widget.VideoView
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.*
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import java.io.File
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first

@Composable
private fun MediaOptions(hub: Hub, file: ChatFile, message: Message, expanded: Boolean,
                         closeViewer: (() -> Unit)? = null, expand: (Boolean) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var saving by remember { mutableStateOf(false) }
    val saver = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(
        file.mime.takeIf { it.isNotBlank() } ?: "*/*")) { uri ->
        if (uri != null) {
            saving = true
            scope.launch(Dispatchers.Main.immediate) {
                try {
                    val saved = hub.connection.cached {
                        val source = hub.server.cachedAttachment(context.applicationContext, file)
                        // Destination errors are local, even if the link is down.
                        runCatching {
                            val output = checkNotNull(context.contentResolver.openOutputStream(uri))
                            output.use { out -> source.inputStream().use { it.copyTo(out) } }
                        }
                    }
                    if (saved.isFailure) {
                        android.widget.Toast.makeText(context, "Couldn’t save file.", android.widget.Toast.LENGTH_SHORT).show()
                        return@launch
                    }
                    android.widget.Toast.makeText(context, "Saved ${file.name}", android.widget.Toast.LENGTH_SHORT).show()
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (e.isOutage()) return@launch
                    android.widget.Toast.makeText(context, "Couldn’t save file.", android.widget.Toast.LENGTH_SHORT).show()
                } finally {
                    saving = false
                }
            }
        }
    }
    Box {
        if (closeViewer != null) IconButton({ expand(true) }, Modifier.rotate(90f).background(Site.Dark.copy(alpha = .55f), CircleShape)) {
            Symbol(Glyph.More, "Options for ${file.name}", Site.DarkText)
        }
        val save: @Composable () -> Unit = {
            DropdownMenuItem(text = { Text("Save to device") }, enabled = !saving, onClick = {
                expand(false)
                saver.launch(file.name)
            })
        }
        MessageMenu(hub, message, expanded, { expand(false) }, save) { closeViewer?.invoke() }
    }
}

internal fun ChatFile.inlineVideo(): Boolean {
    val type = mime.substringBefore(';').trim().lowercase()
    return type.startsWith("video/") || (type in setOf("", "application/octet-stream") &&
        name.substringAfterLast('.', "").lowercase() in setOf("mp4", "webm", "m4v", "mov", "ogv", "mkv", "3gp"))
}

private data class Preview(val ratio: Float, val bitmap: ImageBitmap?, val movie: File? = null)

private fun videoPreview(source: File): Preview {
    val reader = MediaMetadataRetriever()
    try {
        reader.setDataSource(source.path)
        fun number(key: Int) = reader.extractMetadata(key)?.toIntOrNull() ?: 0
        val width = number(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)
        val height = number(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)
        require(width > 0 && height > 0)
        val rotated = number(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION) % 180 != 0
        val ratio = if (rotated) height.toFloat() / width else width.toFloat() / height
        val poster = if (android.os.Build.VERSION.SDK_INT >= 27) runCatching {
            reader.getScaledFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC,
                THUMBNAIL_MAX_DIMENSION, THUMBNAIL_MAX_DIMENSION)?.asImageBitmap()
        }.getOrNull() else null
        return Preview(ratio, poster, source)
    } finally {
        reader.release()
    }
}

@Composable
internal fun InlineMedia(hub: Hub, message: Message, file: ChatFile, gesture: ListMenuGesture) {
    val messageId = message.id
    val context = LocalContext.current.applicationContext
    val video = file.inlineVideo()
    val kind = if (video) "Video" else "Image"
    var attempt by remember { mutableIntStateOf(0) }
    var full by remember { mutableStateOf(false) }
    var options by remember { mutableStateOf(false) }
    var playing by remember { mutableStateOf(false) }
    var failed by remember(attempt) { mutableStateOf(false) }
    val preview by produceState<Preview?>(null, attempt) {
        value = try {
            hub.connection.observe(recovery = false) {
                if (video) withContext(Dispatchers.IO) {
                    videoPreview(hub.server.cachedAttachment(context, file))
                } else loadChatBitmap(context, hub.server, messageId, file)?.let {
                    Preview(it.width.toFloat() / it.height, it.asImageBitmap())
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (e.isOutage()) {
                snapshotFlow { hub.connection.offline }.first { !it }
                attempt++
                return@produceState
            }
            null
        }
        failed = value == null
    }
    val item = preview
    val showOptions = { if (gesture.allowsHold) options = true }
    Box(Modifier.widthIn(max = 420.dp).fillMaxWidth()
        .background(Site.Dark), contentAlignment = Alignment.Center) {
        if (failed || item == null) {
            Box(Modifier.fillMaxWidth().height(96.dp).combinedClickable(
                onLongClick = showOptions, onClick = { if (failed) attempt++ }), Alignment.Center) {
                if (failed && !hub.connection.offline) Text("$kind unavailable · Retry", color = Site.DarkText)
                else CircularProgressIndicator(Modifier.size(24.dp))
            }
        } else {
            Box(Modifier.fillMaxWidth().aspectRatio(item.ratio)) {
                val gestures = Modifier.matchParentSize().combinedClickable(onLongClick = showOptions, onClick = {
                    playing = false
                    full = true
                }).semantics { contentDescription = "$kind ${file.name}" }
                if (playing && item.movie != null) Movie(item.movie, gestures) {
                    playing = false
                    failed = true
                } else {
                    item.bitmap?.let { Image(it, null, Modifier.fillMaxSize(),
                        contentScale = ContentScale.Fit, filterQuality = FilterQuality.High) }
                    Box(gestures)
                }
                if (video && !playing) Button({ playing = true }, Modifier.align(Alignment.BottomStart).padding(6.dp)) {
                    Text("Play")
                }
            }
        }
        Box(Modifier.align(Alignment.TopEnd).padding(4.dp)) { MediaOptions(hub, file, message, options) { options = it } }
    }
    if (full && item != null) Dialog({ full = false }, DialogProperties(usePlatformDefaultWidth = false)) {
        var menu by remember { mutableStateOf(false) }
        Box(Modifier.fillMaxSize().background(Site.Dark).safeDrawingPadding(), Alignment.Center) {
            if (item.movie != null) Movie(item.movie, Modifier.matchParentSize().combinedClickable(
                onLongClick = { menu = true }, onClick = {})) { full = false; failed = true }
            else {
                // Inline and full-screen views share one viewer-resolution decode.
                item.bitmap?.let { Image(it, "Full image ${file.name}", Modifier.fillMaxSize(),
                    contentScale = ContentScale.Fit, filterQuality = FilterQuality.High) }
                Box(Modifier.matchParentSize().combinedClickable(onLongClick = { menu = true }, onClick = {}))
            }
            IconButton({ full = false }, Modifier.align(Alignment.TopStart)) {
                Symbol(Glyph.Close, "Close ${kind.lowercase()}", Site.DarkText)
            }
            Box(Modifier.align(Alignment.TopEnd)) {
                MediaOptions(hub, file, message, menu, closeViewer = { full = false }) { menu = it }
            }
        }
    }
}

// Mount a decoder only on Play, never for every video in the scrolling list.
@Composable
private fun Movie(source: File, gestures: Modifier, error: () -> Unit) {
    val context = LocalContext.current
    val controls = remember { MediaController(context) }
    val player = remember { VideoView(context) }
    AndroidView(factory = {
        player.apply {
            setMediaController(controls)
            setOnPreparedListener { start(); post { if (isAttachedToWindow) controls.show() } }
            setOnErrorListener { _, _, _ -> error(); true }
            setVideoPath(source.path)
        }
    }, modifier = Modifier.fillMaxSize(), onRelease = { controls.hide(); it.stopPlayback() })
    androidx.lifecycle.compose.LifecycleResumeEffect(player) {
        onPauseOrDispose { controls.hide(); player.pause() }
    }
    Box(gestures)
    Box(Modifier.fillMaxSize(), Alignment.BottomStart) {
        TextButton({ controls.show() }) { Text("Controls", color = Site.DarkText) }
    }
}
