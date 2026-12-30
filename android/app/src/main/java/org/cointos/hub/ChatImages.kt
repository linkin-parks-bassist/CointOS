package org.cointos.hub

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.media.ExifInterface
import android.util.LruCache
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext

internal const val MAX_SOURCE_SIDE = 30_000
internal const val MAX_SOURCE_PIXELS = 100_000_000L
internal const val THUMBNAIL_MAX_DIMENSION = 720
internal const val THUMBNAIL_MAX_PIXELS = 1_500_000L
internal const val FULL_MAX_DIMENSION = 2048
internal const val FULL_MAX_PIXELS = 4_000_000L
private const val MEMORY_CACHE_BYTES = 24 * 1024 * 1024

internal fun validSourceSize(width: Int, height: Int): Boolean =
    width > 0 && height > 0 && width <= MAX_SOURCE_SIDE && height <= MAX_SOURCE_SIDE &&
        width.toLong() * height.toLong() <= MAX_SOURCE_PIXELS

internal fun canonicalRasterMime(mime: String?): String? = when (mime?.substringBefore(';')?.trim()?.lowercase()) {
    "image/jpeg", "image/jpg" -> "image/jpeg"
    "image/png" -> "image/png"
    "image/webp" -> "image/webp"
    "image/gif" -> "image/gif"
    "image/bmp", "image/x-ms-bmp" -> "image/bmp"
    "image/heif", "image/heic" -> "image/heic"
    "image/avif" -> "image/avif"
    else -> null
}

internal fun ChatFile.rasterMime(): String? {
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

// Only supported raster formats get an inline decoder. Check the bytes
// before handing anything to the platform decoder, so HTML, SVG or a spoofed MIME
// cannot become an image preview.
internal fun sniffRasterMime(source: File): String? {
    val header = ByteArray(12)
    val read = runCatching {
        source.inputStream().use { input ->
            var total = 0
            while (total < header.size) {
                val n = input.read(header, total, header.size - total)
                if (n < 0) break
                total += n
            }
            total
        }
    }.getOrDefault(0)
    val signature = header.decodeToString()
    if (signature.startsWith("GIF87a") || signature.startsWith("GIF89a")) return "image/gif"
    if (signature.startsWith("BM")) return "image/bmp"
    if (read == 12 && header.decodeToString(4, 8) == "ftyp") {
        when (header.decodeToString(8, 12)) {
            "heic", "heix", "mif1", "hevc" -> return "image/heic"
            "avif", "avis" -> return "image/avif"
        }
    }
    if (read >= 3 && header[0] == 0xff.toByte() && header[1] == 0xd8.toByte() && header[2] == 0xff.toByte())
        return "image/jpeg"
    if (read >= 8 && header.copyOfRange(0, 8).contentEquals(
            byteArrayOf(0x89.toByte(), 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a)))
        return "image/png"
    if (read >= 12 && header.copyOfRange(0, 4).decodeToString() == "RIFF" &&
        header.copyOfRange(8, 12).decodeToString() == "WEBP")
        return "image/webp"
    return null
}

// A power-of-two sample that keeps both edges and total decoded pixels within bounds.
internal fun sampleSize(width: Int, height: Int, maxDimension: Int, maxPixels: Long): Int {
    require(width > 0 && height > 0 && maxDimension > 0 && maxPixels > 0)
    var sample = 1
    while (sample < (1 shl 30)) {
        val w = (width + sample - 1) / sample
        val h = (height + sample - 1) / sample
        if (w <= maxDimension && h <= maxDimension && w.toLong() * h.toLong() <= maxPixels) return sample
        sample *= 2
    }
    return sample
}

// Decode from an already verified original. Unsupported formats, malformed bytes,
// mismatched MIME and implausibly large headers stay downloads instead of inline previews.
internal fun decodeSampled(source: File, maxDimension: Int, maxPixels: Long,
                           expectedMime: String? = null): Bitmap? {
    val actualMime = sniffRasterMime(source) ?: return null
    if (expectedMime != null && actualMime != canonicalRasterMime(expectedMime)) return null
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    runCatching { BitmapFactory.decodeFile(source.path, bounds) }
    if (!validSourceSize(bounds.outWidth, bounds.outHeight)) return null
    val decodedMime = bounds.outMimeType?.let(::canonicalRasterMime)
    if (bounds.outMimeType != null && decodedMime != actualMime) return null
    val sample = sampleSize(bounds.outWidth, bounds.outHeight, maxDimension, maxPixels)
    val bitmap = try {
        // A power-of-two step can halve both edges for a photo just over the limit.
        // ImageDecoder applies EXIF itself and can target the exact bounded size.
        if (sample > 1 && android.os.Build.VERSION.SDK_INT >= 28) {
            val bytes = source.inputStream().channel.use {
                it.map(java.nio.channels.FileChannel.MapMode.READ_ONLY, 0, it.size())
            }
            ImageDecoder.decodeBitmap(ImageDecoder.createSource(bytes)) { decoder, info, _ ->
                val (w, h) = info.size.let { it.width to it.height }
                require(validSourceSize(w, h))
                val scale = minOf(1.0, maxDimension.toDouble() / maxOf(w, h),
                    kotlin.math.sqrt(maxPixels.toDouble() / w / h))
                decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                decoder.setTargetSize(maxOf(1, (w * scale).toInt()), maxOf(1, (h * scale).toInt()))
            }
        } else decodeWithBitmapFactory(source, sample)
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        null
    } ?: return null
    if (bitmap.width <= 0 || bitmap.height <= 0 || maxOf(bitmap.width, bitmap.height) > maxDimension ||
        bitmap.width.toLong() * bitmap.height.toLong() > maxPixels) {
        bitmap.recycle()
        return null
    }
    return bitmap
}

private fun decodeWithBitmapFactory(source: File, sample: Int): Bitmap? {
    val options = BitmapFactory.Options().apply {
        inSampleSize = sample
        inPreferredConfig = Bitmap.Config.ARGB_8888
        inScaled = false
    }
    val bitmap = BitmapFactory.decodeFile(source.path, options) ?: return null
    val orientation = runCatching {
        ExifInterface(source.path).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
    }.getOrDefault(ExifInterface.ORIENTATION_NORMAL)
    return orient(bitmap, orientation)
}

private fun orient(bitmap: Bitmap, orientation: Int): Bitmap? {
    if (orientation == ExifInterface.ORIENTATION_NORMAL || orientation == ExifInterface.ORIENTATION_UNDEFINED)
        return bitmap
    val matrix = Matrix()
    when (orientation) {
        ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> matrix.setScale(-1f, 1f)
        ExifInterface.ORIENTATION_ROTATE_180 -> matrix.setRotate(180f)
        ExifInterface.ORIENTATION_FLIP_VERTICAL -> matrix.setScale(1f, -1f)
        ExifInterface.ORIENTATION_TRANSPOSE -> { matrix.setRotate(90f); matrix.postScale(-1f, 1f) }
        ExifInterface.ORIENTATION_ROTATE_90 -> matrix.setRotate(90f)
        ExifInterface.ORIENTATION_TRANSVERSE -> { matrix.setRotate(-90f); matrix.postScale(-1f, 1f) }
        ExifInterface.ORIENTATION_ROTATE_270 -> matrix.setRotate(-90f)
        else -> return bitmap
    }
    val turned = runCatching {
        Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, matrix, true)
    }.getOrNull() ?: return bitmap
    if (turned !== bitmap) bitmap.recycle()
    return turned
}

internal class BitmapMemoryCache(private val capacityBytes: Int = MEMORY_CACHE_BYTES) {
    private val entries = object : LruCache<String, Bitmap>(capacityBytes) {
        override fun sizeOf(key: String, value: Bitmap): Int = value.byteCount
    }

    fun get(key: String): Bitmap? = entries.get(key)
    fun put(key: String, value: Bitmap) { entries.put(key, value) }
    fun clear() = entries.evictAll()
    internal fun sizeBytes() = entries.size()
}

internal val chatImageCache: BitmapMemoryCache by lazy {
    val adaptive = (Runtime.getRuntime().maxMemory() / 16).coerceAtMost(MEMORY_CACHE_BYTES.toLong()).toInt()
    BitmapMemoryCache(maxOf(adaptive, 4 * 1024 * 1024))
}

internal fun imageCacheKey(server: Server, eventId: String, file: ChatFile, maxDimension: Int) =
    "${server.origin}\n$eventId\n${file.url}\n${file.sha256}\n$maxDimension"

// Originals are fetched over the paired channel and verified by digest before use.
// The decoded bitmap is bounded in memory keyed by server, event and file.
internal suspend fun loadChatBitmap(
    context: Context,
    server: Server,
    eventId: String,
    file: ChatFile,
    maxDimension: Int = FULL_MAX_DIMENSION,
    maxPixels: Long = FULL_MAX_PIXELS,
    cache: BitmapMemoryCache = chatImageCache,
): Bitmap? {
    val key = imageCacheKey(server, eventId, file, maxDimension)
    cache.get(key)?.let { return it }
    val expected = file.rasterMime() ?: return null
    val original = withContext(Dispatchers.IO) { server.cachedAttachment(context, file) }
    currentCoroutineContext().ensureActive()
    val bitmap = withContext(Dispatchers.IO) { decodeSampled(original, maxDimension, maxPixels, expected) }
    currentCoroutineContext().ensureActive()
    if (bitmap != null) cache.put(key, bitmap)
    return bitmap
}
