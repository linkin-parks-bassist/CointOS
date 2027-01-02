package org.cointos.hub

import java.io.File
import java.nio.file.Files
import org.jetbrains.skia.Image as SkiaImage
import org.junit.Assert.*
import org.junit.Test

class DesktopPlatformTest {
    @Test
    fun loopbackHttpOriginsAreAcceptedWhileRemoteHttpIsRejected() {
        val local = Server.parse("http://127.0.0.1:4222")
        assertNotNull(local)
        assertEquals("http://127.0.0.1:4222", local!!.origin)
        assertEquals("http://127.0.0.1:4222/dashboard/chat/agents", local.endpoint("agents").toString())

        val localhost = Server.parse("http://localhost:4222/")
        assertNotNull(localhost)
        assertEquals("http://localhost:4222", localhost!!.origin)

        assertNull(Server.parse("http://example.com:4222"))
        assertNull(Server.parse("http://100.93.247.50:4222"))
    }

    @Test
    fun propertiesPrefsRoundTripsBooleansAndStrings() {
        val dir = Files.createTempDirectory("cointos-prefs-test").toFile()
        try {
            val file = File(dir, "hub.properties")
            val first = PropertiesHubPrefs(file)
            first.putString("server", "http://127.0.0.1:4222")
            first.putBoolean("times", false)

            val reloaded = PropertiesHubPrefs(file)
            assertEquals("http://127.0.0.1:4222", reloaded.getString("server", null))
            assertFalse(reloaded.getBoolean("times", true))
            assertTrue(reloaded.getBoolean("missing", true))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun coinAvatarsAreBundledAndDecodableOnDesktopClasspath() {
        val cl = Thread.currentThread().contextClassLoader
        for (name in listOf("avatars/coin_amateur.png", "avatars/coin_professional.png", "avatars/coin_personal.png")) {
            val bytes = cl.getResourceAsStream(name)?.use { it.readBytes() }
            assertNotNull("Missing desktop avatar resource $name", bytes)
            val image = SkiaImage.makeFromEncoded(bytes!!)
            assertTrue("Decoded image $name must have positive dimensions", image.width > 0 && image.height > 0)
        }
    }

    @Test
    fun liveRatesAndAgentStatusWorkOnDesktopJvm() {
        val rates = LiveRates()
        rates.ingest(10.0, Sample(10_000L, decode = 42.5, prefill = 1200.0))
        rates.draw(10.5)
        assertTrue(rates.known)
        assertTrue(rates.decode.value > 0.0)
        assertTrue(rates.prefill.value > 0.0)

        val agent = Agent("planner", null, "Planner", "active", false)
        val phase = Phase("running", null, locality = "local", modelLabel = "Qwen4-35B-Halogen")
        assertEquals("Running", agent.status(phase, OverviewStatus("unknown", false)).label)
        assertEquals("Prefilling", agent.status(phase, OverviewStatus("prefilling", true, 50, 100)).label)
        assertEquals("Qwen4-35B · Halogen", phase.modelDescription())
    }
}
