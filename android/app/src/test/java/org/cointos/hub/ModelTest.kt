package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class ModelTest {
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
}
