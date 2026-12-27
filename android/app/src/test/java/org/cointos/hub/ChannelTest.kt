package org.cointos.hub

import javax.crypto.spec.SecretKeySpec
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test

class ChannelTest {
    @Test fun controllerVectorAndFrameOrder() {
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        val aad = "header".toByteArray() + ByteArray(32)
        val wire = Buffer().writeInt(40).write(
            "000102030405060708090a0b3367a56fe595a362e12ef6efff353a252ed3bd92d51314b62134623f".hexToByteArray())
        assertEquals("test payload", String(wire.openFrame(key, aad, 0)))
        wire.seal(key, aad, 1, byteArrayOf())
        assertTrue(runCatching { wire.clone().openFrame(key, aad, 2) }.isFailure)
        assertTrue(wire.openFrame(key, aad, 1).isEmpty())
    }

    @Test fun approvalShowsServerReview() {
        assertEquals(Review("abc", "why"), reviews(org.json.JSONArray("""[{"id":"abc","text":"why"}]""")).single())
    }

    @Test fun encryptedSseCrossesRecordsAndResumeReplacesWindow() {
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        val binding = ByteArray(44)
        val aad = "reply".toByteArray() + binding
        val wire = Buffer()
        wire.seal(key, aad, 0, byteArrayOf(0, 0, 0, 200.toByte()))
        fun event(id: String, reset: Boolean) =
            """data: {"reset":$reset,"messages":[{"id":"$id","publisher":"reader","recipient":"user","text":"Hi 🌙","at":1,"mine":false}]}""" + "\n\n"
        val frames = event("old", true) + ": keepalive\n\n" + event("live", false) + event("live", false) + event("away", true)
        var i = 1
        frames.toByteArray().asList().chunked(31).forEach { wire.seal(key, aad, i++, it.toByteArray()) }
        wire.seal(key, aad, i, byteArrayOf())
        var window = emptyList<Message>()
        val seen = mutableListOf<List<String>>()
        assertThrows(java.io.EOFException::class.java) {
            decryptResponse(wire, key, binding) {
                readChatEvents(it.source()) { frame ->
                    window = frame.merge(window)
                    seen.add(window.map { row -> row.id })
                }
            }
        }
        assertEquals(listOf(listOf("old"), listOf("old", "live"), listOf("old", "live"), listOf("away")), seen)
        assertEquals("Hi 🌙", window.single().text)
    }
}
