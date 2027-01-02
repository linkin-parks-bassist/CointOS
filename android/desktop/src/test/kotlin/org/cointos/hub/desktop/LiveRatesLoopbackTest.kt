package org.cointos.hub.desktop

import androidx.compose.ui.ImageComposeScene
import com.sun.net.httpserver.HttpServer
import java.net.InetSocketAddress
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.runBlocking
import org.cointos.hub.*
import org.junit.Assert.*
import org.junit.Test

class LiveRatesLoopbackTest {
    @Test
    fun loopbackSamplesPopulateLiveRatesWithDesktopRelativeFrameClock() = runBlocking {
        val stopped = AtomicBoolean(false)
        val http = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        http.createContext("/dashboard/chat/rates") { exchange ->
            exchange.responseHeaders.add("Content-Type", "text/event-stream")
            exchange.sendResponseHeaders(200, 0)
            exchange.responseBody.use { out ->
                runCatching {
                    while (!stopped.get()) {
                        out.write("data: {\"at\":1,\"decode_tps\":42.5,\"prefill_tps\":1200.0}\n\n".toByteArray())
                        out.flush()
                        Thread.sleep(100)
                    }
                }
            }
        }
        http.start()
        val server = Server.parse("http://127.0.0.1:${http.address.port}")!!
        val hub = Hub(server, this, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val scene = ImageComposeScene(360, 220) { HubTheme { RateFeed(hub) } }
        try {
            // Compose Desktop's frame clock starts relative to the window, unlike
            // Android's System.nanoTime epoch. Render with that same relative stamp.
            val base = System.nanoTime()
            val deadline = System.currentTimeMillis() + 5000
            while (System.currentTimeMillis() < deadline &&
                !(hub.connectedRates && hub.rates.known &&
                    hub.rates.decode.value > 0.0 && hub.rates.prefill.value > 0.0)) {
                scene.render(System.nanoTime() - base)
                Thread.sleep(20)
            }
            assertTrue("rate stream stayed disconnected", hub.connectedRates)
            assertTrue("rate samples were not ingested", hub.rates.known)
            assertTrue("decode=${hub.rates.decode.value}", hub.rates.decode.value > 0.0)
            assertTrue("prefill=${hub.rates.prefill.value}", hub.rates.prefill.value > 0.0)
        } finally {
            stopped.set(true)
            scene.close()
            hub.close()
            http.stop(0)
        }
    }
}
