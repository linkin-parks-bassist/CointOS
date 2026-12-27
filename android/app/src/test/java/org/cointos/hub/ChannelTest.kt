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
}
