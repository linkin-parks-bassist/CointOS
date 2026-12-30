package org.cointos.hub

import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import androidx.core.content.FileProvider
import java.io.File
import java.io.InputStream
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.UUID
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody
import okio.BufferedSink
import okio.source
import org.json.JSONObject

data class ChatFile(val url: String, val name: String, val size: Long, val mime: String)

// Frozen copy of a picked attachment. A content:// Uri can be reindexed and resolve to
// different bytes on a later read, so every read and retry uses this snapshot instead.
class Snapshot(val file: File, val length: Long, val sha256: String)

data class Pick(val uri: Uri, val uploaded: ChatFile? = null, val name: String? = null,
                val mime: String? = null, val snapshot: Snapshot? = null)

internal fun decodeFile(json: JSONObject): ChatFile {
    val url = json.getString("url")
    val name = json.getString("name")
    require(url.matches(Regex("/dashboard/chat/attachments/[a-f0-9]{32}")))
    require(name !in listOf("", ".", "..") && name.none { it == '/' || it == '\\' || it.isISOControl() })
    return ChatFile(url, name, json.getLong("size"), json.getString("mime"))
}

internal fun encodeText(text: String, file: ChatFile?) = when {
    file == null -> text
    text.isEmpty() -> file.url
    else -> "$text\n${file.url}"
}

internal fun decodeText(text: String, files: List<ChatFile>) = if (files.isEmpty()) text else
    text.split('\n').filterNot { line -> files.any { it.url == line } }.joinToString("\n")

internal fun ContentResolver.name(uri: Uri) = query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
    ?.use { if (it.moveToFirst()) it.getString(0) else null } ?: "file"

internal fun snapshot(input: InputStream, folder: File): Snapshot {
    folder.mkdirs()
    val target = File.createTempFile("pick", ".bin", folder)
    val digest = MessageDigest.getInstance("SHA-256")
    var length = 0L
    input.use { source ->
        target.outputStream().use { sink ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val n = source.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
                sink.write(buffer, 0, n)
                length += n
            }
        }
    }
    return Snapshot(target, length, digest.digest().toHexString())
}

// Read name, type and bytes together at pick time so metadata and pixels cannot disagree.
internal fun capturePick(resolver: ContentResolver, uri: Uri, folder: File): Pick =
    Pick(uri, name = resolver.name(uri), mime = resolver.getType(uri),
        snapshot = snapshot(checkNotNull(resolver.openInputStream(uri)), folder))

// The body streams the frozen snapshot, so okhttp may call writeTo() any number of times
// (retries included) and still send exactly the captured length and digest.
internal fun uploadAttachment(post: (route: String, body: RequestBody) -> String,
                              name: String, mime: String?, snap: Snapshot): ChatFile {
    val body = object : RequestBody() {
        override fun contentType() = mime?.toMediaTypeOrNull()
        override fun contentLength() = snap.length
        override fun writeTo(sink: BufferedSink) {
            var written = 0L
            snap.file.source().use { input ->
                var read = input.read(sink.buffer, 8192)
                while (read != -1L) {
                    written += read
                    sink.emitCompleteSegments()
                    read = input.read(sink.buffer, 8192)
                }
            }
            check(written == snap.length) { "Snapshot changed during upload" }
            sink.emit()
        }
    }
    return decodeFile(JSONObject(post("attachments?name=" + URLEncoder.encode(name, "UTF-8"), body)))
}

internal fun Server.upload(resolver: ContentResolver, pick: Pick, folder: File): ChatFile {
    val snap = pick.snapshot ?: snapshot(checkNotNull(resolver.openInputStream(pick.uri)), folder)
    return uploadAttachment({ route, body -> exchange(route, body) { it.string() } },
        pick.name ?: resolver.name(pick.uri), pick.mime ?: resolver.getType(pick.uri), snap)
}

// Cached under the attachment id: the server names attachments by content, so a stored
// file with the same id is the same content and a corrupt download cannot hide behind a name.
private fun Server.cachedAttachment(context: Context, file: ChatFile): File {
    val folder = File(context.cacheDir,
        "chat/${UUID.nameUUIDFromBytes(origin.toByteArray())}/${file.url.substringAfterLast('/')}")
    folder.mkdirs()
    val target = File(folder, file.name)
    if (!target.exists() || target.length() != file.size) {
        val temp = File.createTempFile("download", null, folder)
        try {
            exchange(file.url.removePrefix("/dashboard/chat/")) { response ->
                temp.outputStream().use { check(response.byteStream().copyTo(it) == file.size) }
            }
            check(temp.renameTo(target))
        } finally {
            temp.delete()
        }
    }
    return target
}

internal fun Server.thumbnail(context: Context, file: ChatFile, pixels: Int): Bitmap? {
    val target = cachedAttachment(context, file)
    // Decode near display size, including for panoramic originals.
    fun sample(w: Int, h: Int) = maxOf(1, minOf(w, h) / pixels, maxOf(w, h) / (pixels * 2))
    if (Build.VERSION.SDK_INT >= 28) {
        return ImageDecoder.decodeBitmap(ImageDecoder.createSource(target)) { decoder, info, _ ->
            decoder.setTargetSampleSize(sample(info.size.width, info.size.height))
        }
    }
    val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(target.path, options)
    options.inSampleSize = sample(options.outWidth, options.outHeight)
    options.inJustDecodeBounds = false
    return BitmapFactory.decodeFile(target.path, options)
}

internal fun Server.viewer(context: Context, file: ChatFile): Intent {
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", cachedAttachment(context, file))
    val mime = if (file.mime == "application/octet-stream") context.contentResolver.getType(uri) ?: file.mime else file.mime
    return Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
}
