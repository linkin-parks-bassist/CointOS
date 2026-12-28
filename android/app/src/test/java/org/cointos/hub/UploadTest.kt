package org.cointos.hub

import java.io.IOException
import java.security.MessageDigest
import okhttp3.RequestBody
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class UploadTest {
    @get:Rule val folder = TemporaryFolder()

    private fun sha(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes).toHexString()

    private fun served(body: RequestBody): ByteArray {
        val buffer = Buffer()
        body.writeTo(buffer)
        return buffer.readByteArray()
    }

    // Regression: a dropped upload must retry the exact captured bytes, not a re-read
    // of a content:// Uri that MediaStore may have reindexed to different content.
    @Test fun failedUploadRetriesTheExactlyCapturedBytes() {
        val original = ByteArray(70_000) { ((it * 31 + it % 251) % 256).toByte() }
        val snap = snapshot(original.inputStream(), folder.root)
        assertEquals(original.size.toLong(), snap.length)
        assertEquals(sha(original), snap.sha256)

        val deliveries = mutableListOf<ByteArray>()
        var attempts = 0
        fun post(route: String, body: RequestBody): String {
            attempts++
            assertTrue(route, route.startsWith("attachments?name=shot.png"))
            deliveries += served(body)
            if (attempts == 1) throw IOException("connection dropped mid-upload")
            return JSONObject().put("url", "/dashboard/chat/attachments/" + "a".repeat(32))
                .put("name", "shot.png").put("size", snap.length).put("mime", "image/png").toString()
        }
        assertThrows(IOException::class.java) { uploadAttachment(::post, "shot.png", "image/png", snap) }
        val file = uploadAttachment(::post, "shot.png", "image/png", snap)
        assertEquals(2, attempts)
        assertEquals(sha(original), sha(deliveries[0]))
        assertEquals(sha(original), sha(deliveries[1]))
        assertEquals(snap.length, file.size)
    }

    @Test fun snapshotIgnoresLaterChangesToTheSourceFile() {
        val source = folder.newFile("pick.png")
        source.writeBytes(byteArrayOf(1, 2, 3, 4))
        val snap = snapshot(source.inputStream(), folder.root)
        source.writeBytes(byteArrayOf(9))
        assertEquals(4L, snap.length)
        assertEquals(listOf<Byte>(1, 2, 3, 4), snap.file.readBytes().toList())
    }
}
