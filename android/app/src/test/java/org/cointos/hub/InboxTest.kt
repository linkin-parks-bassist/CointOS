package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class InboxTest {
    private val raw = """{"cursor":25,"messages":[
        {"seq":10,"agent":"a","name":"al","text":"previous","at":1},
        {"seq":11,"agent":"b","name":"bea","text":"read in chat","at":2},
        {"seq":19,"agent":"a","name":"al","text":"second","at":4},
        {"seq":12,"agent":"a","name":"al","text":"first","at":3.5},
        {"seq":12,"agent":"a","name":"al","text":"duplicate","at":3.5},
        {"seq":21,"agent":"b","name":"bea","text":"new","at":5}
    ]}"""

    @Test fun groupsInSequenceWithoutReplayingReadOrDeliveredMessages() {
        val page = parseInbox(raw, 10) { if (it == "b") 11 else 0 }
        assertEquals(listOf("first", "second"), page.chats.getValue("a").map { it.text })
        assertEquals(3500L, page.chats.getValue("a").first().time)
        assertEquals("new", page.chats.getValue("b").single().text)
        assertEquals(25L, page.cursor)
        assertTrue(parseInbox(raw, page.cursor) { 0 }.chats.isEmpty())
    }

    @Test fun quietPageAdvancesPastUnrelatedEvents() {
        val page = parseInbox("""{"cursor":5555555555,"messages":[]}""", 123) { 0 }
        assertEquals(5555555555L, page.cursor)
        assertTrue(page.chats.isEmpty())
    }
}
