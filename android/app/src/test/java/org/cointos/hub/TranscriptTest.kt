package org.cointos.hub

import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class TranscriptTest {
    @OptIn(ExperimentalCoroutinesApi::class)
    @Test fun boundedTailAndEarlyWake() = kotlinx.coroutines.test.runTest {
        fun page(text: String, kind: String = "Thinking", role: String = "assistant") =
            transcriptBlocks(JSONArray("""[{"label":"$role"},{"label":"$kind","text":"$text"}]"""), 2)
        val start = page("Plan")
        val target = "Plan" + "🚂".repeat(900)
        val first = tailAppend(start, page(target))!!
        val active = launch { first.play() }
        testScheduler.advanceTimeBy(72)
        assertEquals("Plan" + "🚂".repeat(200), first.shown)
        active.cancelAndJoin()
        val next = tailAppend(page(target), page(target + "abcdefghi"))!!
        assertEquals(target, next.shown)
        val began = testScheduler.currentTime
        next.play()
        assertEquals(384L, testScheduler.currentTime - began)
        assertEquals(target + "abcdefghi", next.shown)
        assertNull(tailAppend(emptyList(), start))
        assertNull(tailAppend(start, page("Revised")))
        assertNull(tailAppend(start, page("Plan updated", "text", "user")))
        assertNull(tailAppend(start, page("Output", "read · completed")))
    }

    @Test fun briefsAreStructuredOnlyInIncomingText() {
        fun lines(text: String, role: String = "user") = transcriptBlocks(JSONArray()
            .put(org.json.JSONObject().put("label", role))
            .put(org.json.JSONObject().put("label", "text").put("text", text)), 8).last().body
        val header = "[#41 2026-12-30T09:12:27+11:00 agent.messages message.sent @reviewer unread=true] "
        val body = "First line\nSecond line"
        val event = lines(header + body)
        assertEquals(TuiKind.Event, event.first().kind)
        assertEquals(listOf("message.sent", "@reviewer · agent.messages · #41 · unread=true",
            "2026-12-30 09:12:27+11:00", body), event.map { it.text })
        assertEquals(header + body, lines(header + body, "assistant").single().text)
        assertEquals("Voice transcription", lines("[#7 time-unknown] User (via voice transcription): Hey").first().text)
        assertEquals("Job result", lines("[#8 time-unknown Job result @runtime] Done").first().text)
        for (partial in listOf("{truncated...", "{} trailing text")) assertEquals(partial, lines(header + partial).last().text)
        assertEquals("[#12 ordinary text]", lines("[#12 ordinary text]").single().text)
    }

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

    @Test fun fullPayloadsSurvivePagingAndStatusChanges() {
        fun page(status: String) = transcriptBlocks(JSONArray("""[
            {"label":"assistant","text":"now"}, {"label":"Thinking","text":"${"x".repeat(7500)}"},
            {"label":"read · $status","text":"notes"}, {"label":"input","text":"a"},
            {"label":"output","text":"b"}, {"label":"error","text":"c"}, {"label":"text","text":"done"}]"""), 31)
        val first = page("running")
        assertEquals(listOf(3000,3000,1500), first[1].body.map { it.text.length })
        assertEquals(6, first[2].body.size)
        assertEquals("31:2", first[2].key)
        val lines = visibleLines(page("completed"))
        assertEquals("x".repeat(7500), lines.filter { !it.header && it.kind == TuiKind.Thinking }.joinToString("") { it.text })
        assertEquals(listOf("assistant  now", "Thought", "read · completed\nnotes", "INPUT", "a", "OUTPUT", "b", "ERROR", "c", "done"), lines.filterNot { !it.header && it.kind == TuiKind.Thinking }.map { it.text })
        assertEquals(lines.size, lines.map { it.key }.distinct().size)
    }

    @Test fun emptyAssistantsDoNotLeaveLabelsOrDamageTheNextTurn() {
        val output = "a".repeat(2999) + "🚂" + "z".repeat(6100)
        val rows = JSONArray("""[{"label":"assistant","text":"empty"},{"label":"Thinking","text":" "},
            {"label":"assistant","text":"now"},{"label":"run · completed"},{"label":"output","text":"$output"},
            {"label":"assistant","text":"pending"}]""")
        val lines = visibleLines(transcriptBlocks(rows, 4))
        assertEquals(listOf("assistant  now", "run · completed", "OUTPUT"), lines.take(3).map { it.text })
        assertEquals("5:0:0", lines.first().key)
        assertEquals(output, lines.drop(3).joinToString("") { it.text })
        assertTrue(lines.none { it.text.last().isHighSurrogate() })
    }

    @Test fun missingReasoningIsExplicitAndRunningInputIsLiteral() {
        val page = org.json.JSONObject("""{"messages":[{"role":"assistant","timestamp":"now","parts":[
            {"kind":"reasoning","text":""},{"kind":"tool-call","name":"shell","status":"running",
            "text":"{\"job_ID\": 12345678901234567891}"}]}]}""")
        val lines = visibleLines(transcriptBlocks(page, 30))
        assertEquals(listOf("assistant  now", "Thought", "No reasoning text supplied.",
            "shell · running", "INPUT", """{"job_ID": 12345678901234567891}"""), lines.map { it.text })
        assertEquals(TuiKind.Thinking, lines[2].kind)
    }
}
