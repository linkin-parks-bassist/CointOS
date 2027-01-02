package org.cointos.hub

import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.UUID
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody
import okio.BufferedSink
import okio.source
import org.json.JSONObject

data class ChatFile(val url: String, val name: String, val size: Long, val mime: String,
                    val sha256: String? = null)

// Frozen copy of a picked attachment. A content:// Uri can be reindexed and resolve to
// different bytes on a later read, so every read and retry uses this snapshot instead.
class Snapshot(val file: File, val length: Long, val sha256: String)

data class Pick(val uri: PlatformUri, val uploaded: ChatFile? = null, val name: String? = null,
                val mime: String? = null, val snapshot: Snapshot? = null, val additional: List<Pick> = emptyList())

fun Pick?.parts(): List<Pick> = if (this == null) emptyList() else listOf(copy(additional = emptyList())) + additional
fun Pick?.discardSnapshots() = parts().forEach { it.snapshot?.file?.delete() }
fun List<Pick>.bundle(): Pick? = firstOrNull()?.copy(additional = drop(1))
fun Pick?.appendAttachment(addition: Pick?): Pick? =
    if (addition == null) this else (parts() + addition.parts()).bundle()
fun Pick?.removeAttachment(index: Int): Pick? {
    val all = parts()
    if (index !in all.indices) return this
    return all.filterIndexed { current, _ -> current != index }.bundle()
}
fun Pick?.encoded(text: String) = parts().fold(text) { body, part -> encodeText(body, part.uploaded) }

private val ATTACHMENT_URL = Regex("/dashboard/chat/attachments/[a-f0-9]{32}")
private val SHA256_HEX = Regex("[0-9a-fA-F]{64}")
const val ATTACHMENT_MAX_AGE_MS = 7L * 24 * 60 * 60 * 1000

fun validAttachmentName(name: String) =
    name !in listOf("", ".", "..") && name.none { it == '/' || it == '\\' || it.isISOControl() }

fun decodeFile(json: JSONObject): ChatFile {
    val url = json.getString("url")
    val name = json.getString("name")
    require(url.matches(ATTACHMENT_URL))
    require(validAttachmentName(name))
    val size = json.getLong("size")
    require(size >= 0)
    val digest = if (json.has("sha256") && !json.isNull("sha256")) {
        json.getString("sha256").also { require(it.matches(SHA256_HEX)) }.lowercase()
    } else null
    return ChatFile(url, name, size, json.getString("mime"), digest)
}

fun canonicalRasterMime(mime: String?): String? = when (mime?.substringBefore(';')?.trim()?.lowercase()) {
    "image/jpeg", "image/jpg" -> "image/jpeg"
    "image/png" -> "image/png"
    "image/webp" -> "image/webp"
    "image/gif" -> "image/gif"
    "image/bmp", "image/x-ms-bmp" -> "image/bmp"
    "image/heif", "image/heic" -> "image/heic"
    "image/avif" -> "image/avif"
    else -> null
}

fun ChatFile.rasterMime(): String? {
    val declared = mime.substringBefore(';').trim().lowercase()
    canonicalRasterMime(declared)?.let { return it }
    if (declared !in setOf("", "application/octet-stream")) return null
    return when (name.substringAfterLast('.', "").lowercase()) {
        "jpg", "jpeg" -> "image/jpeg"
        "png" -> "image/png"
        "webp", "bmp", "gif", "avif", "heic", "heif" -> canonicalRasterMime("image/${name.substringAfterLast('.')}")
        else -> null
    }
}

// Inline previews only use bounded raster formats. Unknown or active content stays a
// file row; a spoofed image type fails decoding and becomes a retryable placeholder.
fun ChatFile.inlineImage() = rasterMime() != null

fun ChatFile.inlineVideo(): Boolean {
    val type = mime.substringBefore(';').trim().lowercase()
    return type.startsWith("video/") || (type in setOf("", "application/octet-stream") &&
        name.substringAfterLast('.', "").lowercase() in setOf("mp4", "webm", "m4v", "mov", "ogv", "mkv", "3gp"))
}

fun ByteArray.hex() = joinToString("") { "%02x".format(it.toInt() and 0xff) }

fun encodeText(text: String, file: ChatFile?) = when {
    file == null -> text
    text.isEmpty() -> file.url
    else -> "$text\n${file.url}"
}

fun decodeText(text: String, files: List<ChatFile>) = if (files.isEmpty()) text else
    text.split('\n').filterNot { line -> files.any { it.url == line } }.joinToString("\n")

fun snapshot(input: InputStream, folder: File): Snapshot {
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
    return Snapshot(target, length, digest.digest().hex())
}

// The body streams the frozen snapshot, so okhttp may call writeTo() any number of times
// (retries included) and still send exactly the captured length and digest.
fun uploadAttachment(post: (route: String, body: RequestBody) -> String,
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

fun sha256(file: File): String = file.inputStream().use { input ->
    val digest = MessageDigest.getInstance("SHA-256")
    val buffer = ByteArray(64 * 1024)
    while (true) {
        val n = input.read(buffer)
        if (n < 0) break
        digest.update(buffer, 0, n)
    }
    digest.digest().hex()
}

// A completed transfer is only installed after its actual size and digest agree with
// the message metadata. A partial or altered body is discarded.
class AttachmentMismatch(message: String) : IOException(message)

fun verifyAttachment(file: File, expectedSize: Long, expectedSha256: String?): String {
    val actualSize = file.length()
    if (actualSize != expectedSize) throw AttachmentMismatch("Attachment size mismatch")
    val actual = sha256(file)
    if (expectedSha256 != null && !actual.equals(expectedSha256, ignoreCase = true))
        throw AttachmentMismatch("Attachment digest mismatch")
    return actual
}

fun validCachedAttachment(target: File, sidecar: File, file: ChatFile): Boolean {
    if (!target.isFile || target.length() != file.size) return false
    val expected = file.sha256 ?: runCatching { sidecar.readText().trim() }.getOrNull()
        ?.takeIf { it.matches(SHA256_HEX) } ?: return false
    return runCatching { verifyAttachment(target, file.size, expected) }.isSuccess
}

// Remove copies older than the retention window so cached originals do not grow
// without bound. Empty attachment folders go with them.
fun pruneExpired(root: File, now: Long, maxAgeMs: Long = ATTACHMENT_MAX_AGE_MS) {
    val children = root.listFiles() ?: return
    for (child in children) {
        if (child.isDirectory) {
            pruneExpired(child, now, maxAgeMs)
            if (child.list()?.isEmpty() == true) child.delete()
        } else if (child.isFile && now - child.lastModified() > maxAgeMs) {
            child.delete()
        }
    }
}

private fun attachmentKey(url: String): String {
    require(url.matches(ATTACHMENT_URL)) { "Invalid attachment URL" }
    return url.substringAfterLast('/')
}

fun Server.attachmentCacheRoot(cacheDir: File) =
    File(cacheDir, "chat/${UUID.nameUUIDFromBytes(origin.toByteArray())}")

private val attachmentLocks = Array(32) { Any() }
private var lastCacheSweep = 0L

// Cached under the server origin and attachment id. The server names attachments
// randomly, so reuse verifies size and SHA-256 instead of trusting the name.
fun Server.cachedAttachment(cacheDir: File, file: ChatFile,
                            now: Long = System.currentTimeMillis()): File {
    require(validAttachmentName(file.name)) { "Invalid attachment name" }
    val folder = File(attachmentCacheRoot(cacheDir), attachmentKey(file.url))
    val target = File(folder, file.name)
    val sidecar = File(folder, if (file.name == ".digest") ".digest2" else ".digest")
    val lock = attachmentLocks[Math.floorMod(target.absolutePath.hashCode(), attachmentLocks.size)]
    synchronized(lock) {
        synchronized(attachmentLocks) {
            if (now - lastCacheSweep >= 3600000L) {
                pruneExpired(File(cacheDir, "chat"), now, ATTACHMENT_MAX_AGE_MS)
                lastCacheSweep = now
            }
        }
        if (validCachedAttachment(target, sidecar, file)) {
            target.setLastModified(now)
            sidecar.setLastModified(now)
            return target
        }
        target.delete()
        sidecar.delete()
        val temp = synchronized(attachmentLocks) {
            folder.mkdirs()
            File.createTempFile("download", null, folder)
        }
        try {
            val digest = downloadAttachment(file, temp)
            check(temp.renameTo(target)) { "Could not install attachment" }
            try {
                if (file.sha256 == null) sidecar.writeText(digest)
            } catch (e: IOException) {
                target.delete()
                throw e
            }
            target.setLastModified(now)
            sidecar.setLastModified(now)
            return target
        } finally {
            temp.delete()
        }
    }
}

private fun Server.downloadAttachment(file: ChatFile, temp: File): String {
    var digest: String? = null
    exchange(file.url.removePrefix("/dashboard/chat/")) { response ->
        val md = MessageDigest.getInstance("SHA-256")
        var total = 0L
        temp.outputStream().use { out ->
            response.byteStream().use { input ->
                val buffer = ByteArray(64 * 1024)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    total += n
                    if (total > file.size) throw AttachmentMismatch("Attachment size mismatch")
                    md.update(buffer, 0, n)
                    out.write(buffer, 0, n)
                }
            }
        }
        if (total != file.size) throw AttachmentMismatch("Attachment size mismatch")
        val actual = md.digest().hex()
        if (file.sha256 != null && !actual.equals(file.sha256, ignoreCase = true))
            throw AttachmentMismatch("Attachment digest mismatch")
        digest = actual
    }
    return checkNotNull(digest)
}
