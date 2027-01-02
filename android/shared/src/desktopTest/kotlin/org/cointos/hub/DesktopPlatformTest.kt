package org.cointos.hub

import java.io.File
import java.io.IOException
import java.nio.file.Files
import javax.sound.sampled.AudioFormat
import javax.sound.sampled.Control
import javax.sound.sampled.DataLine
import javax.sound.sampled.Line
import javax.sound.sampled.LineListener
import javax.sound.sampled.TargetDataLine
import kotlinx.coroutines.runBlocking
import org.jetbrains.skia.Image as SkiaImage
import org.json.JSONArray
import org.json.JSONObject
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

    @Test
    fun desktopMicrophoneCheckHandlesMissingOrFailingAudioGracefully() {
        assertFalse(desktopMicrophoneAvailable { false })
        assertFalse(desktopMicrophoneAvailable { throw IllegalStateException("No audio device") })
        assertTrue(desktopMicrophoneAvailable { info ->
            info.lineClass == TargetDataLine::class.java && info.formats.any {
                it.sampleRate == 16_000f && it.sampleSizeInBits == 16 && it.channels == 1
            }
        })
    }

    @Test
    fun recordDesktopSpeechWritesPcm16AndClosesLineOnStop() = runBlocking {
        val sampleBytes = ByteArray(1600) { (it % 127).toByte() }
        var closed = false
        var stoppedLine = false
        var offset = 0
        val fakeLine = object : TargetDataLine {
            private var open = false
            override fun open(format: AudioFormat?, bufferSize: Int) { open = true }
            override fun open(format: AudioFormat?) { open = true }
            override fun open() { open = true }
            override fun start() {}
            override fun stop() { stoppedLine = true }
            override fun drain() {}
            override fun flush() {}
            override fun isRunning(): Boolean = open && !stoppedLine
            override fun isActive(): Boolean = isRunning
            override fun getFormat(): AudioFormat = DESKTOP_AUDIO_FORMAT
            override fun getBufferSize(): Int = 8192
            override fun available(): Int = sampleBytes.size - offset
            override fun getFramePosition(): Int = offset / 2
            override fun getLongFramePosition(): Long = (offset / 2).toLong()
            override fun getMicrosecondPosition(): Long = 0L
            override fun getLevel(): Float = 0f
            override fun getLineInfo(): Line.Info = DataLine.Info(TargetDataLine::class.java, DESKTOP_AUDIO_FORMAT)
            override fun isOpen(): Boolean = open
            override fun close() { closed = true; open = false }
            override fun getControls(): Array<Control> = emptyArray()
            override fun isControlSupported(control: Control.Type?): Boolean = false
            override fun getControl(control: Control.Type?): Control = throw IllegalArgumentException()
            override fun addLineListener(listener: LineListener?) {}
            override fun removeLineListener(listener: LineListener?) {}
            override fun read(b: ByteArray, off: Int, len: Int): Int {
                val n = minOf(len, sampleBytes.size - offset)
                if (n <= 0) return 0
                System.arraycopy(sampleBytes, offset, b, off, n)
                offset += n
                return n
            }
        }
        val dir = Files.createTempDirectory("cointos-speech-test").toFile()
        try {
            val pcm = File(dir, "capture.pcm")
            recordDesktopSpeech(pcm, stopped = { offset >= sampleBytes.size }, openLine = { fakeLine })
            assertArrayEquals(sampleBytes, pcm.readBytes())
            assertTrue(stoppedLine)
            assertTrue(closed)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun desktopNotificationsBuildSafeNotifySendCommandAndHandleMissingBinary() {
        val cmd = buildNotifySendCommand("-Urgent Title", "Body text", urgency = "critical")
        assertEquals(
            listOf(
                "notify-send",
                "--app-name=CointOS Hub",
                "--icon=org.cointos.Hub",
                "--urgency=critical",
                "--",
                "-Urgent Title",
                "Body text",
            ),
            cmd,
        )
        assertEquals("normal", buildNotifySendCommand("Hi", "Body", urgency = "invalid")[3].substringAfter('='))
        assertFalse(sendDesktopNotification("Hi", "Body", launcher = { throw IOException("notify-send not found") }))
        assertTrue(sendDesktopNotification("Hi", "Body", launcher = { true }))
    }

    @Test
    fun alertTrackerDispatchesBackgroundAndAlarmNotificationsWithoutDuplicates() {
        val tracker = DesktopAlertTracker(startedAtMs = 1_000L)
        tracker.markSeen(10L)
        val sent = mutableListOf<Triple<String, String, String>>()
        val page = JSONObject().put("cursor", 13L).put("messages", JSONArray()
            .put(JSONObject().put("id", "m10").put("seq", 10).put("publisher", "planner").put("recipient", "mailbox:dashboard-chat").put("text", "Already seen").put("at", 100.0).put("mine", false))
            .put(JSONObject().put("id", "m11").put("seq", 11).put("publisher", "planner").put("recipient", "mailbox:dashboard-chat").put("text", "Active focused chat").put("at", 101.0).put("mine", false))
            .put(JSONObject().put("id", "m12").put("seq", 12).put("publisher", "librarian").put("recipient", "mailbox:dashboard-chat").put("text", "Background reply").put("at", 102.0).put("mine", false))
            .put(JSONObject().put("id", "m13").put("seq", 13).put("publisher", "planner").put("recipient", "mailbox:dashboard-chat").put("text", "Disk full").put("at", 103.0).put("mine", false).put("alarm", true).put("alarm_title", "Disk Alert"))
        )
        val count = tracker.processInbox(
            page = page,
            activeAgentId = "planner",
            windowFocused = true,
            agentNames = mapOf("planner" to "Planner", "librarian" to "Librarian"),
        ) { title, body, urgency ->
            sent += Triple(title, body, urgency)
            true
        }
        assertEquals(2, count)
        assertEquals(13L, tracker.cursor)
        assertEquals(
            listOf(
                Triple("CointOS — Librarian", "Background reply", "normal"),
                Triple("Disk Alert", "Disk full", "critical"),
            ),
            sent,
        )
        // Reprocessing the same page dispatches nothing new.
        assertEquals(0, tracker.processInbox(page, null, false) { _, _, _ -> true })
    }
}
