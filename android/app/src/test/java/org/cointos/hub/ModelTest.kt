package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class ModelTest {
    @Test fun overviewOmitsEphemeraSectionUnlessDirectChildrenAreActive() {
        val child = Agent("worker", "owner", "Worker", "active", false)
        val inactive = listOf(child.copy(id = "stopped", state = "stopped"),
            child.copy(id = "paused", state = "paused"), child.copy(id = "finished", archived = true),
            child.copy(id = "other", parent = "elsewhere"), child.copy(id = "stale"))
        val phases = mapOf("stale" to Phase("stopped", "active"), "busy" to Phase("running", "active"))
        assertNull(ephemeraSection("owner", inactive, phases))
        assertNull(ephemeraSection("owner", emptyList(), phases))
        val busy = child.copy(id = "busy", state = "unknown")
        assertEquals(listOf(child, busy), ephemeraSection("owner", inactive + child + busy, phases))
    }

    @Test fun retryOnlyUnchangedMessage() {
        val original = submission("agent", "hello", null)
        assertSame(original, submission("agent", "hello", original))
        assertNotEquals(original.id, submission("agent", "edited", original).id)
        assertNotEquals(original.id, submission("job", "hello", original).id)
    }

    @Test fun nestedAndDetachedAddressesAppearOnce() {
        fun node(id: String, parent: String?) = Agent(id, parent, id, "active", false)
        val rows = listOf(node("child", "job"), node("job", "agent"), node("agent", null),
            node("orphan", "missing"), node("cycle", "cycle"))
        assertEquals(listOf("agent" to 0, "job" to 1, "child" to 2, "orphan" to 0, "cycle" to 0),
            branches(rows).map { it.first.id to it.second })
    }

    @Test fun chatFeedKeepsOnlyUserTrafficWithTheSelectedAgent() {
        fun row(id: String, from: String, to: String, mine: Boolean) = Message(id, from, to, id, 0L, mine)
        val rows = listOf(
            row("own", "dashboard", "cointelamateur", true),                       // user -> agent
            row("reply", "cointelamateur", "user", false),                         // agent -> user
            row("mailbox", "cointelamateur", "mailbox:dashboard-chat", false),     // agent -> mailbox
            row("forward", "cointelamateur", "worker", false),                     // agent -> agent
            row("order", "cointelamateur", "event_child", false),                  // agent -> ephemera
            row("inbound", "worker", "cointelamateur", false),                     // agent -> agent
        )
        assertEquals(listOf("own", "reply", "mailbox"), rows.chatWith("cointelamateur").map { it.id })
        emptyList<Message>().chatWith("cointelamateur")
        // A thread with no user traffic keeps every row so the page is never blank.
        val onlyAgents = listOf(row("a", "boss", "worker", false), row("b", "worker", "boss", false))
        assertEquals(listOf("a", "b"), onlyAgents.chatWith("worker").ifEmpty { onlyAgents }.map { it.id })
    }
}
