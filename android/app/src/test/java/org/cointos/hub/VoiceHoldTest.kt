package org.cointos.hub

import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder

class VoiceHoldTest {
    @get:Rule val cache = TemporaryFolder()
    private val cancel = 140f

    @Test fun pressAndReleaseAlonePublishExactlyOnce() = runBlocking {
        val hub = Hub(Server.restore(null, false), this, rosterSource = { emptyList() },
            summarySource = { throw java.io.IOException() })
        val events = mutableListOf<String>()
        val voice = Dictation(this, cache.root, { file, stopped ->
            events.add("record")
            while (!stopped()) yield()
            file.writeBytes(byteArrayOf(1, 2))
        }, { pcm ->
            assertArrayEquals(byteArrayOf(1, 2), pcm.readBytes())
            events.add("transcribe")
            "bring milk"
        }, { true }, { fail(it) }) { words ->
            hub.drafts["a"] = appendSpeech(hub.drafts["a"].orEmpty(), words)
            hub.send("a", { error("unexpected upload") }) { events.add(it.text); "receipt" }
        }
        try {
            voice.press()
            yield()
            assertEquals(HoldPhase.Recording, voice.phase)
            assertEquals(listOf("record"), events)
            voice.drag(-200f, cancel)
            voice.drag(cancel - 1f, cancel)
            voice.release()
            voice.drag(cancel, cancel)
            voice.release()
            withTimeout(3000) { while (voice.listening || hub.sending["a"] == true) yield() }
            assertEquals(listOf("record", "transcribe", "bring milk"), events)
            assertEquals("receipt", hub.receipts["a"])
            assertNull(hub.drafts["a"])
            assertTrue(cache.root.listFiles()!!.isEmpty())
        } finally {
            voice.cancel()
            hub.close()
        }
    }

    @Test fun slideUpDiscardsImmediatelyEvenIfFingerReturnsBeforeRelease() = runBlocking {
        val sent = mutableListOf<String>()
        var uploads = 0
        val voice = Dictation(this, cache.root, { file, _ -> file.writeBytes(ByteArray(3_840_000)) }, { file ->
            uploads++
            assertEquals(3_840_000L, file.length())
            "hello"
        }, { true }, { fail(it) }) { sent.add(it) }
        for (distance in listOf(cancel, cancel + 100f)) {
            voice.press()
            yield()
            assertEquals(1, cache.root.listFiles()!!.size)
            voice.drag(distance, cancel)
            assertEquals(HoldPhase.Idle, voice.phase)
            voice.drag(0f, cancel)
            voice.release()
            yield()
            assertTrue(cache.root.listFiles()!!.isEmpty())
            assertEquals(0, uploads)
            assertTrue(sent.isEmpty())
        }
        voice.press()
        voice.release()
        yield()
        assertEquals(listOf("hello"), sent)
        assertEquals(1, uploads)
        assertTrue(cache.root.listFiles()!!.isEmpty())
    }

    @Test fun blankSpeechIsSilentAndNextHoldCanSend() = runBlocking {
        val responses = ArrayDeque(listOf("", "  \n", "hello"))
        val sent = mutableListOf<String>()
        val voice = Dictation(this, cache.root, { _, _ -> }, { responses.removeFirst() },
            { true }, { fail(it) }) { sent.add(it) }
        repeat(3) {
            voice.press()
            voice.release()
            yield()
            assertEquals(HoldPhase.Idle, voice.phase)
            assertTrue(cache.root.listFiles()!!.isEmpty())
        }
        assertEquals(listOf("hello"), sent)
    }
}
