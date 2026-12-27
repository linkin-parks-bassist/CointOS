package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate

class DirectoryTest {
    private fun agent(id: String, owner: String? = null, archived: Boolean = false) =
        Agent(id, owner, "Name $id", "active", archived)
    private val root = agent("main")
    private val child = agent("job", "main")
    private val leaf = agent("nested", "job")
    private val old = agent("archive", "main", true)
    private val detached = agent("live", "archive")
    private val tree = branches(listOf(leaf, old, child, root, detached))
    private fun rows(filter: Filter = Filter.All, q: String = "", folded: Set<String> = emptySet()) =
        visibleRows(tree, filter, q, folded, setOf("archive", "job"))

    @Test fun activeHasASpokenNameButNoCaption() {
        assertEquals("Active", phaseName("active"))
        assertNull(phaseCaption("active"))
        assertNull(phaseCaption("Active"))
        assertEquals("Completed", phaseCaption("completed"))
        assertEquals("On hold", phaseCaption("on_hold"))
    }

    @Test fun bubbleDirectionOnlyReplacesTheRouteForDirectMessages() {
        val sent = Message("1", "mailbox:dashboard-chat", root.id, "Hello", 1, true)
        val reply = Message("2", root.id, "user", "Hi", 2, false)
        assertTrue(sent.directWith(root.id))
        assertTrue(reply.directWith(root.id))
        assertFalse(sent.directWith(child.id))
        assertFalse(reply.copy(to = child.id).directWith(root.id))
        assertFalse(reply.copy(from = child.id).directWith(root.id))
    }

    @Test fun archivedParentDoesNotSwallowActiveChild() {
        assertEquals(listOf("main" to 0, "live" to 0, "job" to 1, "nested" to 2), rows().map { it.agent.id to it.depth })
        assertEquals(1, rows().first().children)
        assertEquals(listOf(root, detached), rows(folded = setOf("main")).map { it.agent })
        assertEquals(listOf(root, detached, child), rows(folded = setOf("job")).map { it.agent })
    }

    @Test fun filtersAndSearchReachHiddenDescendants() {
        assertEquals(listOf(old, child), rows(Filter.Drafts).map { it.agent })
        assertEquals(leaf, rows(q = " NAME Nes ", folded = setOf("main")).single().agent)
        assertEquals(old, rows(q = "ARCHIVE").single().agent)
    }

    @Test fun presentationPreservesIdentityAndFontScale() {
        val a = root.copy(id = "krausfe", title = "krausfe")
        assertEquals("Krausfe", a.displayName)
        assertEquals("krausfe", a.id)
        assertEquals("Cointelamateur", "cointelamateur".displayName())
        assertEquals("OpenAI", "OpenAI".displayName())
        assertTrue(HubType.bodyLarge.fontSize.isSp)
        assertEquals(14f, HubType.bodyLarge.fontSize.value)
        assertEquals(20f, HubType.titleLarge.fontSize.value)
    }

    @Test fun calendarOnlyShowsSelectedOwnersNextRuns() {
        val later = Timer("two", "Daily", 2L, "Check updates", "main")
        val first = later.copy(id = "one", due = 1L)
        val overview = Overview(emptyMap(), listOf(later, later.copy(ownerId = "elsewhere"), first))
        assertEquals(listOf(first, later), overview.calendar("main"))
        assertTrue(overview.calendar("missing").isEmpty())
    }

    @Test fun breadcrumbsAreRootFirstAndCycleSafe() {
        val index = tree.associate { it.first.id to it.first }
        assertEquals(listOf("main", "job"), leaf.ancestors(index))
        assertEquals(listOf("job"), leaf.ancestors(emptyMap()))
        assertEquals(listOf("job"), leaf.ancestors(mapOf("job" to child.copy(parent = leaf.id))))
    }

    @Test fun actualAndDesiredHoldBothWarnWithoutTreatingIdleAsAHold() {
        assertNull(root.warning(Phase("idle", "running")))
        assertNotNull(root.warning(Phase("paused", "running")))
        assertNotNull(root.warning(Phase("running", "paused")))
        assertTrue(old.warning(null)!!.contains("new agent"))
        assertEquals(Tone.Trouble, tone("offline"))
        assertEquals(Tone.Quiet, tone(null))
    }

    @Test fun dayLabelsCrossYearInDeviceTime() {
        val today = LocalDate.of(2027, 1, 1)
        val midnight = today.atStartOfDay(java.time.ZoneId.systemDefault()).toInstant().toEpochMilli()
        assertEquals("Yesterday", day(midnight - 1, today))
        assertEquals("Today", day(midnight, today))
    }
}
