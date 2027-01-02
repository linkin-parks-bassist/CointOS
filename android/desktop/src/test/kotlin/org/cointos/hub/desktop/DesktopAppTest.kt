package org.cointos.hub.desktop

import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetSocketAddress
import java.nio.file.Files
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.delay
import org.cointos.hub.*
import org.junit.Assert.*
import org.junit.Test

class DesktopAppTest {
    @Test
    fun resolvesServerFromCliArgThenSavedPrefsThenLocalDefault() {
        val dir = Files.createTempDirectory("cointos-desktop-test").toFile()
        try {
            val prefs = PropertiesHubPrefs(File(dir, "hub.properties"))
            val defaultServer = resolveDesktopServer(emptyArray(), prefs)
            assertEquals(DEFAULT_LOCAL_SERVER, defaultServer.origin)

            prefs.putString("server", "https://custom.example:8443")
            val fromPrefs = resolveDesktopServer(emptyArray(), prefs)
            assertEquals("https://custom.example:8443", fromPrefs.origin)

            val fromArg = resolveDesktopServer(arrayOf("http://127.0.0.1:4333"), prefs)
            assertEquals("http://127.0.0.1:4333", fromArg.origin)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun desktopSessionLoadsRosterAndOverviewFromLoopbackServer() = runBlocking {
        val http = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        http.createContext("/dashboard/chat/agents") { exchange ->
            val body = """[{"id":"cointelpersonal","parent":null,"name":"Personal","state":"active","archived":false,"temporary":false}]""".toByteArray()
            exchange.responseHeaders.add("Content-Type", "application/json")
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        http.createContext("/dashboard/chat/overview") { exchange ->
            val body = """{"identities":[{"id":"cointelpersonal","actual_phase":"idle","locality":"local","local_model":"Qwen4-35B"}],"schedules":[]}""".toByteArray()
            exchange.responseHeaders.add("Content-Type", "application/json")
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        http.start()
        val dir = Files.createTempDirectory("cointos-desktop-session").toFile()
        val server = Server.parse("http://127.0.0.1:${http.address.port}")!!
        val prefs = PropertiesHubPrefs(File(dir, "hub.properties"))
        val hub = Hub(server, this, voicePrefs = prefs)
        try {
            withTimeout(5000) {
                while (hub.rosterTime == null || hub.summary == null) {
                    delay(25)
                }
            }
            assertEquals(1, hub.agents.size)
            assertEquals("cointelpersonal", hub.agents.first().first.id)
            assertEquals("idle", hub.summary?.phases?.get("cointelpersonal")?.actual)
        } finally {
            hub.close()
            http.stop(0)
            dir.deleteRecursively()
        }
    }

    @Test
    fun loopbackGaugesAndDictationEndpointsWorkOverPlainHttp() {
        val http = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        http.createContext("/dashboard/chat/gauges") { exchange ->
            val body = """{"window_seconds":120,"bucket_seconds":1,"samples":[],"gauges":{"gpu_busy_percent":48.0,"ram_used_bytes":2048,"ram_total_bytes":4096}}""".toByteArray()
            exchange.responseHeaders.add("Content-Type", "application/json")
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        http.createContext("/dashboard/chat/dictate") { exchange ->
            val received = exchange.requestBody.readBytes()
            val query = exchange.requestURI.query.orEmpty()
            val body = if (query.contains("live=")) {
                """{"partial":"hel","finals":["hello desktop"],"committed":${received.size},"received":${received.size}}""".toByteArray()
            } else {
                """{"text":"hello loopback"}""".toByteArray()
            }
            exchange.responseHeaders.add("Content-Type", "application/json")
            exchange.sendResponseHeaders(200, body.size.toLong())
            exchange.responseBody.use { it.write(body) }
        }
        http.start()
        val dir = Files.createTempDirectory("cointos-desktop-dictate").toFile()
        try {
            val server = Server.parse("http://127.0.0.1:${http.address.port}")!!
            val gauges = server.gauges()
            assertNotNull(gauges)
            assertEquals(48.0, gauges!!.busy!!, 0.01)
            assertEquals(2048L, gauges.used)

            val pcm = File(dir, "clip.pcm").apply { writeBytes(ByteArray(320) { 1 }) }
            assertEquals("hello loopback", server.transcribe(pcm))

            val chunk = server.speechChunk("dictate?live=test&offset=0&start=1&finish=1", ByteArray(320) { 2 })
            assertNotNull(chunk)
            assertEquals(listOf("hello desktop"), chunk!!.finals)
            assertEquals(320L, chunk.committed)
        } finally {
            http.stop(0)
            dir.deleteRecursively()
        }
    }
}
