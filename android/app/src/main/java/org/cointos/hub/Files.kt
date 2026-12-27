package org.cointos.hub

import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import androidx.core.content.FileProvider
import java.io.File
import java.net.URLEncoder
import java.util.UUID
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody
import okio.BufferedSink
import okio.source
import org.json.JSONObject

data class Pick(val uri: Uri, val uploaded: ChatFile? = null)
data class ChatFile(val url: String, val name: String, val size: Long, val mime: String)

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

internal fun Server.upload(resolver: ContentResolver, uri: Uri): ChatFile {
    val name = URLEncoder.encode(resolver.name(uri), "UTF-8")
    val body = object : RequestBody() {
        override fun contentType() = resolver.getType(uri)?.toMediaTypeOrNull()
        override fun writeTo(sink: BufferedSink) {
            checkNotNull(resolver.openInputStream(uri)).source().use { sink.writeAll(it) }
        }
    }
    return exchange("attachments?name=$name", body) { decodeFile(JSONObject(it.string())) }
}

internal fun Server.viewer(context: Context, file: ChatFile): Intent {
    val folder = File(context.cacheDir, "chat/${UUID.nameUUIDFromBytes(origin.toByteArray())}/${file.url.substringAfterLast('/')}")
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
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", target)
    val mime = if (file.mime == "application/octet-stream") context.contentResolver.getType(uri) ?: file.mime else file.mime
    return Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
}
