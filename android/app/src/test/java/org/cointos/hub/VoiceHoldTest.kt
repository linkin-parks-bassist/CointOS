package org.cointos.hub

import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder

class VoiceHoldTest {
    @get:Rule val cache = TemporaryFolder()
    private val cancel = 140f
    private val lock = 180f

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
            voice.release()
            voice.drag(cancel, 0f, cancel, lock)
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

    @Test fun slideLeftDiscardsImmediatelyEvenIfFingerReturnsBeforeRelease() = runBlocking {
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
            voice.drag(distance, 0f, cancel, lock)
            yield()
            assertEquals(HoldPhase.Discarded, voice.phase)
            assertTrue(cache.root.listFiles()!!.isEmpty())
            voice.drag(0f, lock, cancel, lock)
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

    @Test fun onlyUpLocksAndCaptureContinuesUntilExplicitFinish() = runBlocking {
        val sent = mutableListOf<String>()
        var recording = false
        val voice = Dictation(this, cache.root, { _, stopped ->
            recording = true
            while (!stopped()) yield()
            recording = false
        }, { "hello" }, { true }, { fail(it) }) { sent.add(it) }
        try {
            for (distance in listOf(lock, lock + 100f)) {
                voice.press()
                yield()
                voice.drag(-200f, -200f, cancel, lock)
                voice.drag(cancel - 1, lock - 1, cancel, lock)
                assertEquals(HoldPhase.Recording, voice.phase)
                voice.drag(0f, distance, cancel, lock)
                voice.drag(cancel, 0f, cancel, lock)
                voice.release()
                yield()
                assertEquals(HoldPhase.Locked, voice.phase)
                assertTrue(recording)
                if (distance == lock) voice.finish() else voice.cancel()
                yield()
                assertEquals(HoldPhase.Idle, voice.phase)
                assertEquals(listOf("hello"), sent)
                assertTrue(cache.root.listFiles()!!.isEmpty())
            }
        } finally { voice.cancel() }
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
