package org.cointos.hub

import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test

class ForegroundTest {
    private val server = Server.parse(DEFAULT_SERVER)!!

    @Test fun stalledFeedTimesOutThenRecoveredFeedOutlivesOpeningBudget() = runBlocking {
        var sessions = 0
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            val wire = Buffer()
            if (request.method == "GET") {
                sessions++
                wire.write(ByteArray(64))
            } else {
                if (sessions == 1) {
                    // No response headers until the opener cancels the stalled POST.
                    val limit = System.nanoTime() + TimeUnit.SECONDS.toNanos(3)
                    while (!chain.call().isCanceled() && System.nanoTime() < limit) Thread.sleep(10)
                    check(chain.call().isCanceled())
                    throw java.io.IOException("cancelled")
                }
                val body = Buffer()
                request.body!!.writeTo(body)
                val aad = "reply".toByteArray() + body.readByteArray(32) + body.apply { skip(4) }.readByteArray(12)
                val key = SecretKeySpec(ByteArray(32), "AES")
                wire.seal(key, aad, 0, byteArrayOf(0, 0, 0, 200.toByte()))
                for (i in 1..2) wire.seal(key, aad, i,
                    """data: {"at":$i,"decode_tps":2,"prefill_tps":3}

""".toByteArray())
                wire.seal(key, aad, 3, byteArrayOf())
            }
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body(wire.readByteArray().toResponseBody()).build()
        }.build()
        val feed = server.liveFeed<Sample>("rates", { source, emit ->
            readRateEvents(source) {
                emit(it)
                if (it.at == 1L) Thread.sleep(700)
            }
        }, client, openMs = 350)
        val samples = feed.retry(1) { it is java.net.SocketTimeoutException }.take(2).toList()
        assertEquals(listOf(1L, 2L), samples.map { it.at })
        assertEquals(2, sessions)
    }

    // Answer one request, leave its keep-alive socket open but stop servicing
    // it. Only a new TCP connection can receive the foreground response.
    @Test fun foregroundEscapesSilentSocketAndReusesNewConnection() {
        ServerSocket(0, 2, java.net.InetAddress.getByName("127.0.0.1")).use { listener ->
            val request = Request.Builder().url("http://127.0.0.1:${listener.localPort}/paired").build()
            fun get(): String = server.http.newBuilder().readTimeout(2, TimeUnit.SECONDS).build()
                .newCall(request).execute().use { it.body!!.string() }
            fun Socket.reply(value: String) {
                val input = getInputStream().bufferedReader()
                while (!input.readLine().isNullOrEmpty()) Unit
                getOutputStream().write("HTTP/1.1 200 OK\r\nContent-Length: ${value.length}\r\n\r\n$value".toByteArray())
            }
            val peer = thread(isDaemon = true) {
                try {
                    listener.accept().use { old ->
                        old.reply("background")
                        listener.accept().use { fresh ->
                            fresh.reply("live")
                            fresh.reply("again")
                        }
                    }
                } catch (e: java.net.SocketException) { if (!listener.isClosed) throw e }
            }
            assertEquals("background", get())
            beginForeground()
            assertEquals("live", get())
            assertEquals("again", get())
            peer.join(1000)
            assertFalse(peer.isAlive)
        }
    }
}
