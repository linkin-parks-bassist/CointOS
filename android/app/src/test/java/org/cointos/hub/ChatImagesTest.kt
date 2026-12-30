package org.cointos.hub

import android.graphics.Bitmap
import android.graphics.Color
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.MessageDigest
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], manifest = Config.NONE)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ChatImagesTest {
    private fun fixturePng(): ByteArray {
        val bitmap = Bitmap.createBitmap(4, 2, Bitmap.Config.ARGB_8888)
        for (x in 0 until 4) for (y in 0 until 2)
            bitmap.setPixel(x, y, Color.rgb(20 * x + 10, 30 * y + 20, 64))
        val out = ByteArrayOutputStream()
        assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, out))
        return out.toByteArray()
    }

    private val png = fixturePng()
    private val digest = MessageDigest.getInstance("SHA-256").digest(png)
        .joinToString("") { "%02x".format(it.toInt() and 0xff) }

    @Test fun portraitJustOverViewerLimitDoesNotLoseHalfItsResolution() {
        val file = File(RuntimeEnvironment.getApplication().cacheDir, "portrait.png")
        file.outputStream().use {
            val bitmap = Bitmap.createBitmap(1080, 2400, Bitmap.Config.ARGB_8888)
            bitmap.eraseColor(Color.CYAN)
            assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it))
        }
        val result = checkNotNull(decodeSampled(file, FULL_MAX_DIMENSION, FULL_MAX_PIXELS, "image/png"))
        assertEquals(921, result.width)
        assertEquals(2048, result.height)
        assertEquals(Color.CYAN, result.getPixel(900, 2000))
    }

    @Test fun memoryCacheIsBoundedByBitmapBytes() {
        val cache = BitmapMemoryCache(capacityBytes = 600)
        val first = Bitmap.createBitmap(10, 10, Bitmap.Config.ARGB_8888)
        val second = Bitmap.createBitmap(10, 10, Bitmap.Config.ARGB_8888)
        cache.put("first", first)
        assertSame(first, cache.get("first"))
        cache.put("second", second)
        assertNull(cache.get("first"))
        assertSame(second, cache.get("second"))
        assertTrue(cache.sizeBytes() <= 600)
        cache.clear()
        assertNull(cache.get("second"))
        assertEquals(0, cache.sizeBytes())
    }

    @Test fun seededVerifiedCacheReusesWithoutNetwork() {
        val app = RuntimeEnvironment.getApplication()
        val server = Server.parse(DEFAULT_SERVER)!!
        val key = "c".repeat(32)
        val file = ChatFile("/dashboard/chat/attachments/$key", "dot.png", png.size.toLong(), "image/png", digest)
        val folder = File(server.attachmentCacheRoot(app), key).apply { mkdirs() }
        val target = File(folder, file.name).apply { writeBytes(png) }
        val now = System.currentTimeMillis()
        target.setLastModified(now - 60_000)
        val first = server.cachedAttachment(app, file, now)
        assertEquals(target.absolutePath, first.absolutePath)
        assertArrayEquals(png, first.readBytes())
        assertEquals(now, target.lastModified())
        assertEquals(target.absolutePath, server.cachedAttachment(app, file, now).absolutePath)
    }

    @Test fun loaderMemoizesOnlyDecodedBoundedBitmaps() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        val server = Server.parse(DEFAULT_SERVER)!!
        val key = "e".repeat(32)
        val file = ChatFile("/dashboard/chat/attachments/$key", "dot.png", png.size.toLong(), "image/png", digest)
        val folder = File(server.attachmentCacheRoot(app), key).apply { mkdirs() }
        File(folder, file.name).writeBytes(png)
        val cache = BitmapMemoryCache(capacityBytes = 4 * 1024 * 1024)
        val bitmap = checkNotNull(loadChatBitmap(app, server, "event-2", file, 720, 1_500_000, cache))
        assertEquals(4, bitmap.width)
        assertEquals(2, bitmap.height)
        assertEquals(Color.rgb(10, 20, 64), bitmap.getPixel(0, 0))
        assertEquals(Color.rgb(70, 50, 64), bitmap.getPixel(3, 1))
        assertTrue(bitmap.width <= 720 && bitmap.height <= 720)
        assertSame(bitmap, cache.get(imageCacheKey(server, "event-2", file, 720)))
        assertSame(bitmap, loadChatBitmap(app, server, "event-2", file, 720, 1_500_000, cache))
    }

    @Test fun mismatchedMimeAndUnsafeNamesAreRejectedBeforeDecode() {
        val app = RuntimeEnvironment.getApplication()
        val folder = File(app.cacheDir, "probe").apply { mkdirs() }
        val source = File(folder, "dot.png").apply { writeBytes(png) }
        assertNotNull(sniffRasterMime(source))
        assertNull(decodeSampled(source, 720, 1_500_000, "image/jpeg"))
        assertNull(decodeSampled(source, 720, 1_500_000, "image/gif"))
        val html = File(folder, "page.png").apply { writeText("<html><script/></html>") }
        assertNull(decodeSampled(html, 720, 1_500_000, "image/png"))
        val bad = ChatFile("/dashboard/chat/attachments/" + "d".repeat(32), "photo.png", 1, "image/png")
        val server = Server.parse(DEFAULT_SERVER)!!
        assertThrows(IllegalArgumentException::class.java) {
            server.cachedAttachment(app, bad.copy(name = "../escape.png"))
        }
    }
}
