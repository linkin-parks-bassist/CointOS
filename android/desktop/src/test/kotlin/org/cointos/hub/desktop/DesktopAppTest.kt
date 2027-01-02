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
}
