package org.cointos.hub

import java.io.File
import java.io.IOException
import java.security.MessageDigest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class ImageAttachmentTest {
    @get:Rule val folder = TemporaryFolder()

    private fun bytes(vararg values: Int) = ByteArray(values.size) { values[it].toByte() }
    private fun sha(data: ByteArray) = MessageDigest.getInstance("SHA-256").digest(data).hex()
    private val url = "/dashboard/chat/attachments/" + "b".repeat(32)

    @Test fun attachmentMetadataParsesOptionalDigestAndRejectsBadValues() {
        val digest = "ab".repeat(32)
        val withDigest = decodeFile(JSONObject().put("url", url).put("name", "shot.png")
            .put("size", 12).put("mime", "image/png").put("sha256", digest))
        assertEquals(ChatFile(url, "shot.png", 12, "image/png", digest), withDigest)

        val legacy = decodeFile(JSONObject().put("url", url).put("name", "shot.png")
            .put("size", 12).put("mime", "image/png"))
        assertNull(legacy.sha256)

        assertTrue(runCatching {
            decodeFile(JSONObject().put("url", url).put("name", "shot.png")
                .put("size", 12).put("mime", "image/png").put("sha256", "xyz"))
        }.isFailure)
        assertTrue(runCatching {
            decodeFile(JSONObject().put("url", url).put("name", "shot.png")
                .put("size", -1).put("mime", "image/png"))
        }.isFailure)
    }

    @Test fun onlyBoundedRasterTypesAreInlineCandidates() {
        assertTrue(ChatFile(url, "a.jpg", 1, "image/jpeg").inlineImage())
        assertTrue(ChatFile(url, "a.png", 1, "image/png; charset=binary").inlineImage())
        assertTrue(ChatFile(url, "a.webp", 1, "image/webp").inlineImage())
        assertTrue(ChatFile(url, "a.png", 1, "application/octet-stream").inlineImage())
        assertTrue(ChatFile(url, "a.JPEG", 1, "").inlineImage())
        assertFalse(ChatFile(url, "a.svg", 1, "image/svg+xml").inlineImage())
        assertFalse(ChatFile(url, "a.gif", 1, "image/gif").inlineImage())
        assertFalse(ChatFile(url, "a.html", 1, "text/html").inlineImage())
        assertFalse(ChatFile(url, "a.png", 1, "text/html").inlineImage())
        assertFalse(ChatFile(url, "a.bin", 1, "application/octet-stream").inlineImage())
    }

    @Test fun magicBytesMustMatchTheDeclaredRasterMime() {
        val jpeg = folder.newFile("a.bin").apply { writeBytes(bytes(0xff, 0xd8, 0xff, 0xe0)) }
        val png = folder.newFile("b.bin").apply {
            writeBytes(bytes(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a))
        }
        val webp = folder.newFile("c.bin").apply {
            writeBytes(bytes(0x52, 0x49, 0x46, 0x46, 0, 0, 0, 0, 0x57, 0x45, 0x42, 0x50))
        }
        val html = folder.newFile("d.bin").apply { writeText("<html></html>") }
        assertEquals("image/jpeg", sniffRasterMime(jpeg))
        assertEquals("image/png", sniffRasterMime(png))
        assertEquals("image/webp", sniffRasterMime(webp))
        assertNull(sniffRasterMime(html))

        // A mismatch is rejected before the platform decoder sees the file.
        assertNull(decodeSampled(png, 720, 1_500_000, "image/jpeg"))
        assertNull(decodeSampled(html, 720, 1_500_000, "image/png"))
    }

    @Test fun sampleSizeBoundsEdgesAndPixelsWithPowerOfTwo() {
        val sample = sampleSize(4000, 3000, THUMBNAIL_MAX_DIMENSION, THUMBNAIL_MAX_PIXELS)
        assertTrue(sample > 1 && sample and (sample - 1) == 0)
        assertTrue((4000 + sample - 1) / sample <= THUMBNAIL_MAX_DIMENSION)
        assertTrue((3000 + sample - 1) / sample <= THUMBNAIL_MAX_DIMENSION)
        assertTrue(((4000 + sample - 1) / sample).toLong() *
            ((3000 + sample - 1) / sample).toLong() <= THUMBNAIL_MAX_PIXELS)

        val panorama = sampleSize(12000, 1000, THUMBNAIL_MAX_DIMENSION, THUMBNAIL_MAX_PIXELS)
        assertTrue((12000 + panorama - 1) / panorama <= THUMBNAIL_MAX_DIMENSION)

        assertFalse(validSourceSize(0, 100))
        assertFalse(validSourceSize(100_000, 100_000))
        assertFalse(validSourceSize(MAX_SOURCE_SIDE + 1, 10))
        assertTrue(validSourceSize(4000, 3000))
    }

    @Test fun downloadedBytesMustMatchSizeAndDigest() {
        val data = ByteArray(70_000) { ((it * 31 + it % 251) % 256).toByte() }
        val file = folder.newFile("download.bin").apply { writeBytes(data) }
        assertEquals(sha(data), verifyAttachment(file, data.size.toLong(), sha(data)))
        assertEquals(sha(data), verifyAttachment(file, data.size.toLong(), null))
        assertThrows(IOException::class.java) { verifyAttachment(file, data.size - 1L, sha(data)) }
        assertThrows(IOException::class.java) { verifyAttachment(file, data.size.toLong(), "0".repeat(64)) }
    }

    @Test fun cachedCopyReuseVerifiesDigestAgainstMetadataOrSidecar() {
        val data = bytes(1, 2, 3, 4, 5)
        val target = folder.newFile("photo.png").apply { writeBytes(data) }
        val sidecar = File(folder.root, "photo.png.sha256").apply { writeText(sha(data)) }
        val file = ChatFile(url, "photo.png", data.size.toLong(), "image/png", sha(data))
        assertTrue(validCachedAttachment(target, sidecar, file))

        // Same length corruption is caught rather than reused.
        target.writeBytes(bytes(1, 2, 3, 4, 6))
        assertFalse(validCachedAttachment(target, sidecar, file))

        // Legacy metadata without a digest uses the sidecar recorded at download time.
        target.writeBytes(data)
        val legacy = ChatFile(url, "photo.png", data.size.toLong(), "image/png")
        assertTrue(validCachedAttachment(target, sidecar, legacy))
        sidecar.writeText("f".repeat(64))
        assertFalse(validCachedAttachment(target, sidecar, legacy))
    }

    @Test fun expiredCacheCopiesAndEmptyFoldersAreRemoved() {
        val root = folder.newFolder("chat")
        val oldFolder = File(root, "old/key").apply { mkdirs() }
        val oldFile = File(oldFolder, "old.png").apply { writeBytes(byteArrayOf(1)) }
        val freshFolder = File(root, "new/key").apply { mkdirs() }
        val freshFile = File(freshFolder, "new.png").apply { writeBytes(byteArrayOf(2)) }
        val now = 10 * 24 * 60 * 60 * 1000L
        oldFile.setLastModified(now - 8 * 24 * 60 * 60 * 1000L)
        freshFile.setLastModified(now - 60_000L)
        pruneExpired(root, now)
        assertFalse(oldFile.exists())
        assertFalse(oldFolder.exists())
        assertTrue(freshFile.exists())
        assertTrue(freshFolder.exists())
    }

    @Test fun mailboxProjectsAttachmentDigest() {
        val digest = "ef".repeat(32)
        val rows = JSONArray("""[{"id":"m","publisher":"a","recipient":"user","text":"","at":1,
            "mine":false,"attachments":[{"url":"$url","name":"shot.png","size":12,
            "mime":"image/png","sha256":"$digest"}]}]""")
        val message = rows.messages().single()
        assertEquals(ChatFile(url, "shot.png", 12, "image/png", digest), message.files.single())
    }

    @Test fun replyPreviewAttachmentProvidesThumbnailAndSurvivesCache() {
        val digest = "ab".repeat(32)
        val rows = JSONArray("""[{"id":"new","publisher":"a","recipient":"user","text":"Yes","at":1,
            "mine":false,"reply_to":"old","reply_preview":{"publisher":"user","snippet":"See photo",
            "attachments":[{"url":"$url","name":"photo.png","size":12,"mime":"image/png",
            "sha256":"$digest"}]}}]""")
        val message = rows.messages().single()
        val preview = ChatFile(url, "photo.png", 12, "image/png", digest)
        assertEquals(preview, message.reply?.image)

        val data = mutableMapOf<String, String?>()
        val cache = ConversationCache(data::get, data::putAll)
        cache.storeThread("a", listOf(message))
        assertEquals(listOf(message), cache.thread("a"))
        val stored = data.getValue("chat/a")!!
        assertFalse(stored.contains("bitmap", ignoreCase = true))
    }

    @Test fun conversationCachePreservesAttachmentDigestWithoutBitmaps() {
        val data = mutableMapOf<String, String?>()
        val cache = ConversationCache(data::get, data::putAll)
        val file = ChatFile(url, "photo.png", 123, "image/png", "cd".repeat(32))
        val message = Message("m1", "a", "user", "caption", 5000, false,
            listOf(file), seq = 1)
        cache.storeThread("a", listOf(message))
        assertEquals(listOf(message), cache.thread("a"))
        val stored = data.getValue("chat/a")!!
        assertTrue(stored.contains("\"sha256\""))
        assertFalse(stored.contains("bitmap", ignoreCase = true))
        assertFalse(stored.contains("preview", ignoreCase = true))
        val attachments = JSONArray(stored).getJSONObject(0).getJSONArray("attachments")
        assertEquals("cd".repeat(32), attachments.getJSONObject(0).getString("sha256"))
    }

    @Test fun conversationRetainsFileLinkAndAddsInlineTapAndRetry() {
        val source = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
        val bubble = source.substringAfter("private fun Bubble(").substringBefore("internal val composerKeyboardOptions")
        assertTrue(bubble.contains("if (file.inlineImage()) InlineImage(hub, m.id, file)"))
        assertTrue(bubble.contains("FileLink(hub.server, file)"))
        assertTrue(source.contains("Image unavailable · Retry"))
        assertTrue(source.contains("Retry image \${file.name}"))
        assertTrue(source.contains("full screen"))
        assertTrue(source.contains("Close image"))
        assertTrue(source.contains("\"Save\""))
        assertTrue(source.contains("loadChatBitmap("))
        // Previews are fetched through the paired channel, never an unauthenticated loader.
        assertFalse(source.contains("AsyncImage"))
        assertFalse(source.contains("/preview"))
    }
}
