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
}
