package org.cointos.hub

import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class TranscriptTest {
    @Test fun followOnlyWithinBottomThreshold() {
        assertTrue(atTail(0, 56, 56))
        assertFalse(atTail(0, 57, 56))
        assertFalse(atTail(1, 0, 56))
    }

    @Test fun sseWakesIdleTailAndCoalescesMessagesDuringRequest() = runBlocking {
        val seq = mutableStateOf<Long?>(null)
        val starts = Channel<Long?>(Channel.UNLIMITED)
        val release = Channel<Unit>()
        val job = launch {
            followTranscript({ seq.value }, interval = 60_000) {
                starts.send(seq.value)
                release.receive()
            }
        }
        withTimeout(3000) {
            assertNull(starts.receive())
            seq.value = 1
            seq.value = 2
            release.send(Unit)
            assertEquals(2L, starts.receive())
            release.send(Unit)
            yield()
            seq.value = 3
            Snapshot.sendApplyNotifications()
            assertEquals(3L, starts.receive())
        }
        job.cancelAndJoin()
        assertTrue(starts.tryReceive().isFailure)
    }

    @Test fun slowSnapshotsFinishAndRefreshWithoutChatTraffic() = runBlocking {
        val completed = Channel<Int>(Channel.UNLIMITED)
        var requests = 0
        val job = launch {
            followTranscript({ 7L }, interval = 10) {
                val request = ++requests
                delay(50)
                completed.send(request)
            }
        }
        withTimeout(3000) {
            assertEquals(1, completed.receive())
            assertEquals(2, completed.receive())
        }
        job.cancelAndJoin()
        assertEquals(2, requests)
    }

    @Test fun oversizedRowsSplitIntoLabelledChunks() {
        val data = JSONArray("""[{"label":"user","text":"hi"},{"label":"thought","text":"${"x".repeat(7500)}"}]""")
        assertEquals(listOf("user" to "hi", "thought" to "x".repeat(3000),
            "thought" to "x".repeat(3000), "thought" to "x".repeat(1500)), parseTranscriptRows(data))
    }
}
