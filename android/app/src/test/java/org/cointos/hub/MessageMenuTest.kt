package org.cointos.hub

import android.content.ClipboardManager
import android.content.ComponentName
import androidx.activity.ComponentActivity
import androidx.compose.material3.Surface
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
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
        compose.setContent { Surface { Conversation(hub, agent, true) } }
    }

    private fun choose(text: String, action: String) {
        compose.onNodeWithText(text).performTouchInput { longClick() }
        for (label in listOf("Copy", "Reply", "Forward", "Details"))
            compose.onNodeWithText(label).assertIsDisplayed().assertHasClickAction()
        compose.onNodeWithText(action).performClick()
        compose.waitForIdle()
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
