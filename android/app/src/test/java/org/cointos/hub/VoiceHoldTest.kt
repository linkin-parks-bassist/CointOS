package org.cointos.hub

import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder

class VoiceHoldTest {
    @get:Rule val cache = TemporaryFolder()
    private val lock = 180f
    private val cancel = 140f

    @Test fun neutralHoldRecordsAndSendsOnRelease() {
        assertEquals(HoldPhase.Recording, holdPhase(HoldPhase.Recording, 0f, lock, cancel))
        assertEquals(HoldPhase.Recording, holdPhase(HoldPhase.Recording, 40f, lock, cancel))
    }

    @Test fun draggingUpLocksHandsFree() {
        // dyUp is positive when the finger moves up the screen.
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Recording, lock, lock, cancel))
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Recording, 400f, lock, cancel))
        // Once locked, drifting back toward centre keeps the lock.
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Locked, -30f, lock, cancel))
    }

    @Test fun draggingDownEntersTheCancelZoneAndBackOutReturns() {
        assertEquals(HoldPhase.Cancelling, holdPhase(HoldPhase.Recording, -cancel, lock, cancel))
        assertEquals(HoldPhase.Cancelling, holdPhase(HoldPhase.Locked, -(cancel + 1f), lock, cancel))
        assertEquals(HoldPhase.Recording, holdPhase(HoldPhase.Cancelling, 0f, lock, cancel))
        assertEquals(HoldPhase.Locked, holdPhase(HoldPhase.Cancelling, lock, lock, cancel))
    }

    @Test fun idleIgnoresEverythingUntilRecordingStarts() {
        assertEquals(HoldPhase.Idle, holdPhase(HoldPhase.Idle, -500f, lock, cancel))
        assertEquals(HoldPhase.Idle, holdPhase(HoldPhase.Idle, 500f, lock, cancel))
    }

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
        }, { true }) { words ->
            hub.drafts["a"] = appendSpeech(hub.drafts["a"].orEmpty(), words)
            hub.send("a", { error("unexpected upload") }) { events.add(it.text); "receipt" }
        }
        try {
            voice.press()
            yield()
            assertEquals(HoldPhase.Recording, voice.phase)
            assertEquals(listOf("record"), events)
            assertNull(voice.notice)
            voice.release()
            voice.release()
            withTimeout(3000) { while (voice.listening || hub.sending["a"] == true) yield() }
            assertEquals(listOf("record", "transcribe", "bring milk"), events)
            assertEquals("receipt", hub.receipts["a"])
            assertNull(hub.drafts["a"])
            assertTrue(cache.root.listFiles()!!.isEmpty())
            assertNull(voice.notice)
        } finally {
            voice.cancel()
            hub.close()
        }
    }

    @Test fun lockedRecordingWaitsForFinishAndCancelDiscardsAudio() = runBlocking {
        val sent = mutableListOf<String>()
        val voice = Dictation(this, cache.root, { file, _ -> file.writeBytes(ByteArray(3_840_000)) }, { file ->
            assertEquals(3_840_000L, file.length())
            "hello"
        }, { true }) { sent.add(it) }
        voice.press()
        yield()
        assertTrue(sent.isEmpty())
        voice.drag(-cancel, lock, cancel)
        voice.release()
        voice.press()
        voice.drag(lock, lock, cancel)
        voice.release()
        yield()
        assertEquals(HoldPhase.Locked, voice.phase)
        assertTrue(sent.isEmpty())
        voice.finish()
        yield()
        assertEquals(listOf("hello"), sent)
        assertTrue(cache.root.listFiles()!!.isEmpty())
    }
}
