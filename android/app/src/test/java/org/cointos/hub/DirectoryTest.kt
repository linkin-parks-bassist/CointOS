package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job

class DirectoryTest {
    private fun agent(id: String, owner: String? = null, archived: Boolean = false) =
        Agent(id, owner, "Name $id", "active", archived)
    private val root = agent("main")
    private val child = agent("job", "main")
    private val leaf = agent("nested", "job")
    private val old = agent("archive", "main", true)
    private val detached = agent("live", "archive")
    private val tree = branches(listOf(leaf, old, child, root, detached))

    @Test fun rowReservesTrailingChatActionInsteadOfActivityTime() {
        val row = File("../shared/src/commonMain/kotlin/org/cointos/hub/Directory.kt").readText()
            .substringAfter("private fun AgentRow(").substringBefore("DropdownMenu(menu")
        for (timer in listOf("lastActive", "clock(", "day(")) assertFalse(timer, row.contains(timer))
        assertTrue(row.contains("onClick = { open(false) }"))
        assertTrue(row.substringAfter("Column(Modifier.weight(1f)", "").contains(
            """Action(Glyph.Chat, "Message ${'$'}{agent.displayName}") { open(true) }"""))
    }

    @Test fun chatActionTargetsMessagesEvenForTheAlreadyOpenTabletPane() {
        // A cancelled parent keeps roster requests offline.
        val hub = Hub(Server.parse(DEFAULT_SERVER)!!, CoroutineScope(Job().apply { cancel() }))
        hub.select(root)
        assertNull(hub.section) // normal selection uses the saved preference
        hub.section = Section.Calendar
        hub.select(root, chat = true)
        assertEquals(Section.Chat, hub.section)
        hub.section = Section.Transcript
        hub.messages = listOf(Message("1", root.id, "user", "Hello", 1, false))
        hub.select(root, chat = true)
        assertEquals(Section.Chat, hub.section)
        assertEquals(1, hub.messages.size)
        val other = agent("other")
        hub.select(other, chat = true)
        assertEquals(other, hub.selected)
        assertEquals(Section.Chat, hub.section)
        assertTrue(hub.messages.isEmpty())
        hub.select(root)
        assertNull(hub.section)
    }

    @Test fun chatHeaderOpensTheCurrentAgentsOverviewFromMessagesOrTranscript() {
        val hub = Hub(Server.parse(DEFAULT_SERVER)!!, CoroutineScope(Job().apply { cancel() }))
        for (agent in listOf(root, child)) {
            for (full in listOf(false, true)) {
                hub.select(agent, chat = true)
                hub.section = if (full) Section.Transcript else Section.Chat
                hub.drafts[agent.id] = "Unsent"
                hub.openOverview()
                assertEquals(agent, hub.selected)
                assertEquals(Section.Overview, hub.section)
                assertEquals("Unsent", hub.drafts[agent.id])
            }
        }
    }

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

    @Test fun onlyPersistentAgentsAppearAtHomeEvenInSearchAndDrafts() {
        val rows = tree + (agent("orphan").copy(temporary = true) to 0)
        assertEquals(listOf(root), homeAgents(rows, Filter.All, "", emptySet()))
        assertEquals(listOf(root), homeAgents(rows, Filter.Drafts, "", setOf("main", "job")))
        assertTrue(homeAgents(rows, Filter.All, "nested", emptySet()).isEmpty())
        assertEquals(listOf(root), homeAgents(rows, Filter.All, " MAIN ", emptySet()))
    }

    @Test fun presentationPreservesIdentityAndFontScale() {
        val a = root.copy(id = "krausfe", title = "krausfe")
        assertEquals("Krausfe", a.displayName)
        assertEquals("krausfe", a.id)
        assertEquals("Cointelamateur", "cointelamateur".displayName())
        assertEquals("OpenAI", "OpenAI".displayName())
        assertTrue(HubType.bodyLarge.fontSize.isSp)
        assertEquals(16f, HubType.bodyLarge.fontSize.value)
        assertEquals(22f, HubType.titleLarge.fontSize.value)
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
