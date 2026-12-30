package org.cointos.hub

import android.content.ClipboardManager
import android.content.ComponentName
import androidx.activity.ComponentActivity
import androidx.compose.foundation.MutatePriority
import androidx.compose.foundation.gestures.stopScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.junit.After
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MessageMenuTest {
    private val app = RuntimeEnvironment.getApplication()
    init {
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()
    private val scope = MainScope()
    private val agent = Agent("atlas", null, "Atlas", "active", false)
    private val other = Agent("nova", null, "Nova", "active", false)
    private val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
        rosterSource = { listOf(agent, other) }, summarySource = { Overview(emptyMap(), emptyList()) })
    private val sent = Message("out", "mailbox:dashboard-chat", agent.id, "Check Monday", 1234, true)
    private val received = Message("in", agent.id, "user", "Monday works", 2345, false)

    @After fun stop() = scope.cancel()

    private fun show(vararg messages: Message) {
        hub.selected = agent
        hub.index = listOf(agent, other).associateBy { it.id }
        hub.messages = messages.toList()
        hub.drafts[agent.id] = "Existing draft"
        compose.setContent { HubTheme { Conversation(hub, agent, true) } }
    }

    private fun choose(text: String, action: String) {
        compose.onNodeWithText(text).performTouchInput { longClick() }
        for (label in listOf("Copy", "Reply", "Forward", "Details"))
            compose.onNodeWithText(label).assertIsDisplayed().assertHasClickAction()
        compose.onNodeWithText(action).performClick()
        compose.waitForIdle()
    }

    private fun history() = show(*Array(40) { received.copy(id = "event$it", text = "Note $it") })

    @Test fun cancellingListMotionDoesNotRearmTheCurrentTouch() {
        val list = LazyListState()
        val gesture = ListMenuGesture(list)
        compose.setContent {
            LazyColumn(gesture.observer, state = list) {
                items(40) { Text("Record $it", Modifier.height(64.dp)) }
            }
        }
        val row = compose.onNodeWithText("Record 3")
        row.performTouchInput { down(center); moveBy(Offset(0f, -80f)) }
        compose.runOnIdle {
            assertTrue(list.firstVisibleItemScrollOffset > 0)
            // Interrupt the list without lifting the pointer.
            scope.launch { list.stopScroll(MutatePriority.PreventUserInput) }
        }
        compose.mainClock.advanceTimeBy(1200)
        compose.runOnIdle {
            assertFalse(list.isScrollInProgress)
            assertFalse(gesture.allowsHold)
        }
        row.performTouchInput { up(); down(center) }
        compose.runOnIdle { assertTrue(gesture.allowsHold) }
        row.performTouchInput { up() }
    }

    @Test fun directoryDragDoesNotOpenAgentOptionsButNextHoldDoes() {
        val list = LazyListState()
        hub.rosterTime = System.currentTimeMillis()
        hub.agents = List(40) { Agent("row$it", null, "Agent $it", "active", false) to 0 }
        compose.setContent { Surface { Column { Directory(hub, list) {} } } }
        val row = compose.onNodeWithText("Agent 2")
        val before = row.fetchSemanticsNode().boundsInRoot.top
        row.performTouchInput { down(center) }
        repeat(16) { row.performTouchInput { moveBy(Offset(0f, -4f), 20) } }
        assertTrue(row.fetchSemanticsNode().boundsInRoot.top < before - 24)
        compose.mainClock.advanceTimeBy(1200)
        compose.onNode(isPopup()).assertDoesNotExist()
        row.performTouchInput { up() }
        compose.waitForIdle()
        assertNull(hub.selected)
        row.performTouchInput { longClick() }
        compose.onNodeWithText("Manage agent").assertIsDisplayed()
    }

    @Test fun pausedDragCannotOpenMenuUntilANewPress() {
        history()
        val note = compose.onNodeWithText("Note 34")
        fun top() = note.fetchSemanticsNode().boundsInRoot.top
        val before = top()
        note.performTouchInput { down(center) }
        repeat(16) { note.performTouchInput { moveBy(Offset(0f, 4f), 20) } }
        val paused = top()
        assertTrue("List did not scroll: $before -> $paused", paused > before + 24)
        compose.mainClock.advanceTimeBy(1200)
        compose.onNode(isPopup()).assertDoesNotExist()
        note.performTouchInput { moveBy(Offset(0f, 32f), 1250) }
        compose.onNode(isPopup()).assertDoesNotExist()
        assertTrue("Scroll did not resume", top() > paused)
        note.performTouchInput { up() }
        choose("Note 34", "Copy")
    }

    @Test fun stationaryHoldOpensMenuBeforeRelease() {
        history()
        val note = compose.onNodeWithText("Note 34")
        note.performTouchInput { down(center) }
        compose.mainClock.advanceTimeBy(1200)
        compose.onNodeWithText("Reply").assertIsDisplayed()
        note.performTouchInput { up() }
        compose.onNodeWithText("Reply").performClick()
        compose.onNodeWithTag("Inline reply").assertIsDisplayed()
        assertEquals("event34", hub.replies[agent.id]?.id)
    }

    @Test fun bothDirectionsOfferAllActionsAndReplyToOwnEvent() {
        show(sent, received)
        for (message in listOf(received, sent)) {
            choose(message.text, "Copy")
            assertEquals(message.text, app.getSystemService(ClipboardManager::class.java).primaryClip!!.getItemAt(0).text.toString())
            choose(message.text, "Details")
            compose.onNodeWithText("Event: ${message.id}").assertIsDisplayed()
            compose.onNodeWithText("Close").performClick()
            choose(message.text, "Reply")
            compose.onNodeWithTag("Inline reply").assertIsDisplayed()
            assertEquals(message.reference(), hub.replies[agent.id])
            assertEquals("Existing draft", hub.drafts[agent.id])
            if (!message.mine) compose.onNodeWithContentDescription("Cancel reply").performClick()
        }
        val posted = AtomicReference<Submission>()
        compose.runOnIdle { hub.send(agent.id, { error("No upload expected") }) { posted.set(it); "receipt" } }
        compose.waitUntil(5000) {
            shadowOf(android.os.Looper.getMainLooper()).idle()
            hub.sending.isEmpty()
        }
        assertTrue(hub.sendErrors.toString(), hub.sendErrors.isEmpty())
        assertEquals(sent.id, posted.get().replyTo)
        assertEquals("Existing draft", posted.get().text)
        assertEquals(agent.id, posted.get().to)
    }

    @Test fun sentQuoteUsesLessSpaceBeforeBody() {
        show(sent.copy(reply = ReplyReference("one", "user", "Sent snippet")),
            received.copy(reply = ReplyReference("two", agent.id, "Received snippet")))
        fun gap(snippet: String, body: String) = compose.onNodeWithText(body).fetchSemanticsNode().boundsInRoot.top -
            compose.onNodeWithText(snippet).fetchSemanticsNode().boundsInRoot.bottom
        val compact = gap("Sent snippet", sent.text)
        val regular = gap("Received snippet", received.text)
        assertTrue("Sent gap $compact vs received $regular", compact > 0 && compact < regular)
    }

    @Test fun holdOnFileForwardsFreshCopiesIntoDestinationDraft() {
        val files = listOf('4', '5').map { digit ->
            val key = digit.toString().repeat(32)
            val folder = File(hub.server.attachmentCacheRoot(app), key).apply { mkdirs() }
            val source = File(folder, "note-$digit.txt").apply { writeText("fixture $digit") }
            ChatFile("/dashboard/chat/attachments/$key", source.name, source.length(), "text/plain", sha256(source))
        }
        show(received.copy(files = files))
        hub.drafts[other.id] = "Intro"
        choose(files.first().name, "Forward")
        compose.onNodeWithText("Nova").performClick()
        compose.waitUntil(5000) { hub.selected == other }
        assertEquals("Existing draft", hub.drafts[agent.id])
        assertEquals("Intro\nMonday works", hub.drafts[other.id])
        assertEquals(Section.Chat, hub.section)
        assertEquals(listOf("fixture 4", "fixture 5"), hub.picks[other.id].parts().map { it.snapshot!!.file.readText() })
        val posted = AtomicReference<Submission>()
        compose.runOnIdle {
            hub.send(other.id, { part ->
                if (part.name == files.last().name) throw java.io.IOException("Interrupted upload")
                files.first().copy(url = "/fresh/${part.name}")
            }) { error("Do not publish an incomplete forward") }
        }
        compose.waitUntil(5000) {
            shadowOf(android.os.Looper.getMainLooper()).idle()
            hub.sending.isEmpty()
        }
        assertEquals(listOf("/fresh/note-4.txt", null), hub.picks[other.id].parts().map { it.uploaded?.url })
        compose.runOnIdle {
            hub.send(other.id, { part -> files.single { it.name == part.name && it == files.last() }.copy(url = "/fresh/${part.name}") }) {
                posted.set(it); "receipt"
            }
        }
        compose.waitUntil(5000) {
            shadowOf(android.os.Looper.getMainLooper()).idle()
            hub.sending.isEmpty()
        }
        assertTrue(hub.sendErrors.toString(), hub.sendErrors.isEmpty())
        assertEquals("Intro\nMonday works\n/fresh/note-4.txt\n/fresh/note-5.txt", posted.get().text)
        assertNull(posted.get().replyTo)
    }
}
