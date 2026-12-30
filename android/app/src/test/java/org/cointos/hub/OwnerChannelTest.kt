package org.cointos.hub

import javax.crypto.spec.SecretKeySpec
import okhttp3.*
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class OwnerChannelTest {
    private val server = Server.parse(DEFAULT_SERVER)!!

    @Test fun onlyRejectedMessageEnvelopeGetsOneFreshSession() {
        val body = Submission("test", "hello", replyTo = "parent")
        for (mode in listOf("transient", "persistent", "greeting", "inner")) {
            val calls = mutableListOf<String>()
            val client = OkHttpClient.Builder().addInterceptor { chain ->
                val request = chain.request()
                calls.add(request.method)
                val wire = Buffer()
                val challenge = ByteArray(32) { ((calls.size + 1) / 2).toByte() }
                val key = SecretKeySpec(challenge, "AES")
                var status = 200
                if (request.method == "GET") {
                    if (mode == "greeting") status = 403
                    wire.write(challenge).write(key.encoded)
                } else {
                    request.body!!.writeTo(wire)
                    assertArrayEquals(challenge, wire.readByteArray(32))
                    val binding = challenge + wire.clone().apply { skip(4) }.readByteArray(12)
                    wire.openFrame(key, "header".toByteArray() + challenge, 0)
                    val data = JSONObject(String(wire.openFrame(key, "body".toByteArray() + binding, 1)))
                    assertEquals(body.payload().toString(), data.toString())
                    assertTrue(wire.openFrame(key, "body".toByteArray() + binding, 2).isEmpty())
                    if (mode == "persistent" || (mode == "transient" && calls.size == 2)) status = 403
                    val aad = "reply".toByteArray() + binding
                    wire.seal(key, aad, 0, Buffer().writeInt(if (mode == "inner") 403 else 200).readByteArray())
                    wire.seal(key, aad, 1, """{"accepted":true,"id":"event"}""".toByteArray())
                    wire.seal(key, aad, 2, byteArrayOf())
                }
                Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(status).message(mode)
                    .body(wire.readByteArray().toResponseBody()).build()
            }.build()
            fun publish() = publishMessage(body) {
                server.pairedExchange(client, "messages", it.toString().toRequestBody()) { it.string() }
            }
            if (mode == "transient") assertEquals("event", publish())
            else assertEquals(403, assertThrows(HttpFailure::class.java) { publish() }.status)
            val expected = when (mode) { "greeting" -> 1; "inner" -> 2; else -> 4 }
            assertEquals(listOf("GET", "POST", "GET", "POST").take(expected), calls)
        }
    }

    @Test fun freshInstallUsesOwnerSessionForEachRequest() {
        var sessions = 0
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            assertEquals(DEFAULT_SERVER, request.header("Origin"))
            assertEquals("/dashboard/chat/paired", request.url.encodedPath)
            val wire = Buffer()
            if (request.method == "GET") {
                assertEquals("session", request.header("X-Hub-Channel"))
                sessions++
                wire.write(ByteArray(32)).write(ByteArray(32) { sessions.toByte() })
            } else {
                val key = SecretKeySpec(ByteArray(32) { sessions.toByte() }, "AES")
                request.body!!.writeTo(wire)
                val challenge = wire.readByteArray(32)
                val binding = challenge + wire.clone().apply { skip(4) }.readByteArray(12)
                val header = JSONObject(String(wire.openFrame(key, "header".toByteArray() + challenge, 0)))
                assertEquals("app/version", header.getString("route"))
                assertTrue(wire.openFrame(key, "body".toByteArray() + binding, 1).isEmpty())
                val aad = "reply".toByteArray() + binding
                wire.seal(key, aad, 0, byteArrayOf(0, 0, 0, 200.toByte()))
                wire.seal(key, aad, 1, "ok".toByteArray())
                wire.seal(key, aad, 2, byteArrayOf())
            }
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body(wire.readByteArray().toResponseBody()).build()
        }.build()
        repeat(2) { assertEquals("ok", server.pairedExchange(client, "app/version", null) { it.string() }) }
        assertEquals(2, sessions)
    }

    @Test fun deniedOwnerDoesNotFallBack() {
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            assertEquals("session", chain.request().header("X-Hub-Channel"))
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(403)
                .message("Forbidden").body("".toResponseBody()).build()
        }.build()
        val failure = assertThrows(HttpFailure::class.java) {
            server.pairedExchange(client, "agents", null) { it.string() }
        }
        assertEquals(403, failure.status)
        assertTrue(failure.connectionHint().contains("Tailscale"))
    }
}
