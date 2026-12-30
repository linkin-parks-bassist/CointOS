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
import androidx.compose.ui.draw.clip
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

@Composable
private fun MediaOptions(hub: Hub, file: ChatFile, message: Message?, expanded: Boolean, expand: (Boolean) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var saving by remember { mutableStateOf(false) }
    val saver = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(
        file.mime.takeIf { it.isNotBlank() } ?: "*/*")) { uri ->
        if (uri != null) {
            saving = true
            scope.launch {
                try {
                    withContext(Dispatchers.IO) {
                        val source = hub.server.cachedAttachment(context.applicationContext, file)
                        val output = context.contentResolver.openOutputStream(uri)
                            ?: throw java.io.IOException("No output stream")
                        output.use { out -> source.inputStream().use { it.copyTo(out) } }
                    }
                    android.widget.Toast.makeText(context, "Saved ${file.name}", android.widget.Toast.LENGTH_SHORT).show()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    android.widget.Toast.makeText(context, "Couldn’t save file.", android.widget.Toast.LENGTH_SHORT).show()
                } finally {
                    saving = false
                }
            }
        }
    }
    Box {
        IconButton({ expand(true) }, Modifier.background(Color.Black.copy(alpha = .55f), CircleShape)) {
            Symbol(Glyph.More, "Options for ${file.name}", Color.White)
        }
        val save: @Composable () -> Unit = {
            DropdownMenuItem(text = { Text("Save to device") }, enabled = !saving, onClick = {
                expand(false)
                saver.launch(file.name)
            })
        }
        if (message != null) MessageMenu(hub, message, expanded, { expand(false) }, save)
        else DropdownMenu(expanded, { expand(false) }) { save() }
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
internal fun InlineMedia(hub: Hub, message: Message, file: ChatFile) {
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
            if (video) withContext(Dispatchers.IO) {
                videoPreview(hub.server.cachedAttachment(context, file))
            } else loadChatBitmap(context, hub.server, messageId, file)?.let {
                Preview(it.width.toFloat() / it.height, it.asImageBitmap())
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
        failed = value == null
    }
    val item = preview
    val showOptions = { options = true }
    Box(Modifier.widthIn(max = 420.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp))
        .background(Color.Black), contentAlignment = Alignment.Center) {
        if (failed || item == null) {
            Box(Modifier.fillMaxWidth().height(96.dp).combinedClickable(
                onLongClick = showOptions, onClick = { if (failed) attempt++ }), Alignment.Center) {
                if (failed) Text("$kind unavailable · Retry", color = Color.White)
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
                    item.bitmap?.let { Image(it, null, Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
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
        Box(Modifier.fillMaxSize().background(Color.Black).safeDrawingPadding(), Alignment.Center) {
            if (item.movie != null) Movie(item.movie, Modifier.matchParentSize().combinedClickable(
                onLongClick = { menu = true }, onClick = {})) { full = false; failed = true }
            else {
                val large by produceState(item.bitmap) {
                    try {
                        loadChatBitmap(context, hub.server, messageId, file, FULL_MAX_DIMENSION, FULL_MAX_PIXELS)
                            ?.let { value = it.asImageBitmap() }
                    } catch (e: CancellationException) { throw e }
                    catch (_: Exception) { /* Keep the preview if the original is no longer available. */ }
                }
                large?.let { Image(it, "Full image ${file.name}", Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
                Box(Modifier.matchParentSize().combinedClickable(onLongClick = { menu = true }, onClick = {}))
            }
            IconButton({ full = false }, Modifier.align(Alignment.TopStart)) {
                Symbol(Glyph.Close, "Close ${kind.lowercase()}", Color.White)
            }
            Box(Modifier.align(Alignment.TopEnd)) { MediaOptions(hub, file, null, menu) { menu = it } }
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
        TextButton({ controls.show() }) { Text("Controls", color = Color.White) }
    }
}
