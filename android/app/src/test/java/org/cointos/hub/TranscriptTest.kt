package org.cointos.hub

import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class TranscriptTest {
    @Test fun transcriptSummariesUseReportedStatusAndKeepFullFields() {
        val blocks = transcriptBlocks(org.json.JSONObject("""{"messages":[{"role":"assistant","parts":[
            {"kind":"tool-call","name":"shell","status":"queued","text":"{\"command\":\"ls\\npwd\"}"},
            {"kind":"tool-output","display":["one","two"]},
            {"kind":"tool-call","name":"grep","text":"{\"pattern\":\"TODO\",\"path\":\"./src\"}"},
            {"kind":"tool-output","text":"partial"},{"kind":"error","text":"read failed"}
        ]}]}"""), 8)
        val (shell, grep) = visibleLines(blocks)
        assertEquals("$ ls pwd", shell.text)
        assertTrue(shell.shell)
        assertEquals("queued", shell.status)
        assertEquals("one\ntwo", shell.preview)
        assertEquals(TuiAffordance, shell.summary!!.spanStyles.single().item.color)
        assertEquals("grep  \"TODO\" ./src", grep.text)
        assertEquals(listOf(TuiAmber, TuiCode, TuiPath), grep.summary!!.spanStyles.map { it.item.color })
        assertEquals("", grep.status)
        assertTrue(grep.failed)
        assertEquals("read failed", grep.preview)
        val opened = visibleLines(blocks, setOf(shell.key, grep.key))
        assertTrue(opened.all { it.preview.isEmpty() })
        assertTrue(opened.map { it.text }.containsAll(listOf("ls\npwd", "one", "two", "partial", "read failed")))
    }

    @Test fun pathsExcludePunctuationWhileCodeStaysLiteral() {
        val spans = terminalSpans("**See ~/notes.** (/tmp/out) `./code` https://example.com")
        assertEquals("See ~/notes. (/tmp/out) ./code https://example.com", spans.text)
        assertEquals(listOf("~/notes", "/tmp/out"), spans.spanStyles.filter { it.item.color == TuiPath }
            .map { spans.text.substring(it.start, it.end) })
        assertEquals(TuiCodeSurface, spans.spanStyles.single { it.item.color == TuiCode }.item.background)
        val blocks = terminalBlocks("> A quote\n---\n```kt\n*raw*\n```")
        assertTrue(blocks[0].quote)
        assertTrue(blocks[1].rule)
        assertEquals("kt", blocks[2].language)
        assertEquals("*raw*", blocks[2].text)
    }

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
        assertEquals(listOf("@reviewer  $body"), event.map { it.text })
        val batch = """[{"task_id":7,"data":{"labels":["a","b"]}},{"ok":false}]"""
        val expected = setOf("[1] › task id: 7", "[1] › data › labels[1]: a", "[1] › data › labels[2]: b", "[2] › ok: false")
        assertEquals(expected, lines(header + batch).single().text.removePrefix("@reviewer  ").lines().toSet())
        val other = header.replace("message.sent", "job.updated")
        assertEquals(listOf(TuiKind.Event, TuiKind.Event), lines(other + batch).map { it.kind })
        val longBody = body.repeat(500)
        val chunks = lines(header + longBody)
        assertTrue(chunks.size > 1 && chunks.all { it.kind == TuiKind.Event })
        assertEquals("@reviewer  $longBody", chunks.joinToString("") { it.text })
        assertEquals(expected, lines(other + batch).last().text.lines().toSet())
        val user = lines(header.replace("@reviewer", "@user") + """{"message":{"body":"Ready"}}""").single()
        assertEquals(TuiKind.User, user.kind)
        assertEquals("message › body: Ready", user.text)
        assertEquals(header + body, lines(header + body, "assistant").single().text)
        assertEquals("Voice transcription", lines("[#7 time-unknown] User (via voice transcription): Hey").first().text)
        assertEquals("Job result", lines("[#8 time-unknown Job result @runtime] Done").first().text)
        for (partial in listOf("{truncated...", "{} trailing text")) assertEquals("@reviewer  $partial", lines(header + partial).last().text)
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
        assertEquals(7, first[2].body.size)
        assertEquals("31:2", first[2].key)
        val lines = visibleLines(page("completed"), setOf("31:2"))
        assertEquals("x".repeat(7500), lines.filter { it.kind == TuiKind.Thinking }.joinToString("") { it.text })
        assertEquals(listOf("read  a", "notes", "INPUT", "a", "OUTPUT", "b", "ERROR", "c", "done"), lines.filterNot { it.kind == TuiKind.Thinking }.map { it.text })
        assertEquals(lines.size, lines.map { it.key }.distinct().size)
    }

    @Test fun emptyAssistantsDoNotLeaveLabelsOrDamageTheNextTurn() {
        val output = "a".repeat(2999) + "🚂" + "z".repeat(6100)
        val rows = JSONArray("""[{"label":"assistant","text":"empty"},{"label":"Thinking","text":" "},
            {"label":"assistant","text":"now"},{"label":"run · completed"},{"label":"output","text":"$output"},
            {"label":"assistant","text":"pending"}]""")
        val lines = visibleLines(transcriptBlocks(rows, 4), setOf("5:1"))
        assertEquals(listOf("run", "OUTPUT"), lines.take(2).map { it.text })
        assertEquals("5:1", lines.first().key)
        assertEquals(output, lines.drop(2).joinToString("") { it.text })
        assertTrue(lines.none { it.text.last().isHighSurrogate() })
    }

    @Test fun missingReasoningIsQuietAndRunningInputIsLiteral() {
        val page = org.json.JSONObject("""{"messages":[{"role":"assistant","timestamp":"now","parts":[
            {"kind":"reasoning","text":""},{"kind":"tool-call","name":"shell","status":"running",
            "text":"{\"job_ID\": 12345678901234567891}"}]}]}""")
        val blocks = transcriptBlocks(page, 30)
        assertEquals(TuiKind.Tool, visibleLines(blocks).single().kind)
        assertEquals("""{"job_ID": 12345678901234567891}""", visibleLines(blocks, setOf("30:2")).last().text)
    }

    @Test fun markdownBlocksKeepCodeLiteralAndAlignTableCells() {
        val blocks = terminalBlocks("# Start\n## Next\n  1. first\n  - next\n```sh\n**literal**\n```\n| A | B |\n|---|---|\n| word | 2 |")
        assertEquals(listOf(1, 2), blocks.take(2).map { it.level })
        assertEquals(listOf(5, 4), blocks.subList(2, 4).map { it.indent })
        assertEquals("**literal**", blocks.single { it.code }.text)
        assertEquals("A    │ B\n─────┼──\nword │ 2", blocks.single { it.table }.text)
        val spans = terminalSpans("**bold** and *italic* or `code`")
        assertEquals("bold and italic or code", spans.text)
        assertEquals(3, spans.spanStyles.size)
    }
}
