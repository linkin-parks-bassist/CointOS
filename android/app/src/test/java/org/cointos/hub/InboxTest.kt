package org.cointos.hub

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

class InboxTest {
    private val raw = JSONObject("""{"cursor":25,"messages":[
        {"seq":10,"agent":"a","name":"al","text":"previous","at":1},
        {"seq":11,"agent":"b","name":"bea","text":"read in chat","at":2},
        {"seq":19,"agent":"a","name":"al","text":"second","at":4},
        {"seq":12,"agent":"a","name":"al","text":"first","at":3.5},
        {"seq":12,"agent":"a","name":"al","text":"duplicate","at":3.5},
        {"seq":21,"agent":"b","name":"bea","text":"new","at":5}
    ]}""")

    private fun burst(route: String, total: Int): String {
        val start = route.substringAfter("after=").substringBefore("&").toInt()
        val end = minOf(start + 100, total)
        val rows = (start + 1..end).joinToString { seq ->
            val agent = if (seq == total) "b" else "a"
            """{"seq":$seq,"agent":"$agent","name":"$agent","text":"msg $seq","at":$seq}"""
        }
        return """{"cursor":${if (end == total) total + 47 else end},"messages":[$rows]}"""
    }

    @Test fun burstReachesNewestSenderInOnePollEvenWhenFirstPageWasRead() {
        val routes = mutableListOf<String>()
        val batch = fetchInbox(0, 1234) { route ->
            routes += route
            burst(route, 203)
        }
        val page = parseInbox(batch, 0) { if (it == "a") 100 else 0 }
        assertEquals("msg 203", page.chats["b"]?.single()?.text)
        assertEquals((101L..202L).toList(), page.chats.getValue("a").map { it.seq })
        assertEquals(250L, page.cursor)
        assertEquals(listOf("inbox?after=0&since=1234", "inbox?after=100&since=0",
            "inbox?after=200&since=0"), routes)
    }

    @Test fun interruptedAndBoundedPollsResumeWithoutGapsOrDuplicates() {
        fun poll(after: Long, failAt: Int = -1): Inbox {
            var calls = 0
            val batch = fetchInbox(after, 1234) {
                if (++calls == failAt) throw IOException("offline")
                burst(it, 650)
            }
            return parseInbox(batch, after) { 0 }
        }
        val interrupted = poll(0, failAt = 2)
        assertEquals(100L, interrupted.cursor)
        val bounded = poll(interrupted.cursor)
        assertEquals(600L, bounded.cursor)
        val last = poll(bounded.cursor)
        assertEquals(697L, last.cursor)
        assertEquals((1L..650L).toList(), listOf(interrupted, bounded, last)
            .flatMap { it.chats.values.flatten() }.map { it.seq })
    }

    @Test fun groupsInSequenceWithoutReplayingReadOrDeliveredMessages() {
        val page = parseInbox(raw, 10) { if (it == "b") 11 else 0 }
        assertEquals(listOf("first", "second"), page.chats.getValue("a").map { it.text })
        assertEquals(3500L, page.chats.getValue("a").first().time)
        assertEquals("new", page.chats.getValue("b").single().text)
        assertEquals(25L, page.cursor)
        assertTrue(parseInbox(raw, page.cursor) { 0 }.chats.isEmpty())
    }

    @Test fun quietPageAdvancesPastUnrelatedEvents() {
        val page = parseInbox(JSONObject("""{"cursor":5555555555,"messages":[]}"""), 123) { 0 }
        assertEquals(5555555555L, page.cursor)
        assertTrue(page.chats.isEmpty())
    }

    @Test fun lateJobCannotRewindServiceCursorOrReplayAlerts() {
        val first = parseInbox(raw, 10) { 11 }
        val late = parseInbox(raw, 37) { 11 }
        assertEquals(25L, first.cursor)
        assertTrue(late.chats.isEmpty())
        assertEquals(37L, late.cursor)
    }

    @Test fun overlappingJobAndServiceRecheckReadStateAtDelivery() {
        for (newestFirst in listOf(true, false)) {
            var cursor = 0L
            val notices = mutableListOf<Long>()
            val commits = mutableListOf<Long>()
            val old = fetchInbox(0, 1) { burst(it, 200) }
            val recent = fetchInbox(0, 1) { burst(it, 325) }
            // An independent event head must not cover future synthetic messages.
            old.put("cursor", 200)
            fun deliver(page: JSONObject) = deliverInbox(page, cursor, { 99 }, {
                notices.addAll(it.chats.values.flatten().map { item -> item.seq })
            }, { cursor = it; commits += it })
            if (newestFirst) deliver(recent) else deliver(old)
            deliver(recent)
            deliver(old)
            assertEquals((100L..325L).toList(), notices)
            assertEquals(if (newestFirst) listOf(372L) else listOf(200L, 372L), commits)
        }
    }

    @Test fun failedNotificationDoesNotConsumePage() {
        var cursor = 10L
        assertThrows(IOException::class.java) {
            deliverInbox(raw, cursor, { 11 }, { throw IOException() }, { cursor = it })
        }
        assertEquals(10L, cursor)
        val notices = mutableListOf<Long>()
        deliverInbox(raw, cursor, { 19 }, { notices += it.chats.values.flatten().map { row -> row.seq } }, { cursor = it })
        assertEquals(listOf(21L), notices)
        assertEquals(25L, cursor)
    }

    @Test fun wakeCadenceDrainsBacklogAndRecoversFromOutage() {
        val schedule = InboxCadence()
        assertEquals(0L, schedule.next(500))
        assertEquals(1000L, schedule.next(1))
        val backoff = listOf(1000L, 2000L, 4000L, 8000L, 16000L, 30000L, 30000L)
        assertEquals(backoff, List(7) { schedule.next(0) })
        repeat(10) { assertEquals(1000L, schedule.next(0, foreground = true)) }
        assertEquals(backoff, List(7) { schedule.next(0) })
        assertEquals(1000L, schedule.next(1))
        assertEquals(listOf(1000L, 2000L, 4000L, 8000L, 16000L, 30000L, 30000L), List(7) { schedule.next(null) })
        assertEquals(1000L, schedule.next(0))
        assertEquals(1000L, schedule.next(null))
    }
}
