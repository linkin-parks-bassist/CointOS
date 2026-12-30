package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.material3.*
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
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
class ChatMotionTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()
    private lateinit var view: View
    private fun frame(name: String, millis: Long = 64) {
        compose.waitForIdle()
        compose.mainClock.advanceTimeByFrame()
        compose.waitForIdle()
        compose.mainClock.advanceTimeBy(millis - 16)
        compose.runOnIdle {
            val dir = System.getenv("HUB_MOTION_FRAMES") ?: return@runOnIdle
            val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(bitmap))
            File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
    }

    // Deep history can be several viewports away. Measure the list itself
    // while the destination bubble is still outside the composition.
    private fun assertAnimatedReturn() {
        val timeline = compose.onNode(hasScrollToIndexAction())
        val offsets = List(40) {
            compose.mainClock.advanceTimeBy(32)
            timeline.fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange].value()
        }
        assertTrue(offsets.toString(), offsets.first() > 0 && offsets.distinct().size >= 5)
        assertEquals(0f, offsets.last(), 0f)
    }

    @Test fun liveTailAndNavigation() {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope)
        val destination = mutableStateOf("home")
        val sent = Message("out", "user", agent.id, "How about Thursday?", 60000, true)
        val reply = Message("in", agent.id, "user", "Thursday works for me.", 120000, false)
        fun position(text: String) = compose.onNodeWithText(text).fetchSemanticsNode().positionInRoot
        try {
            hub.selected = agent
            hub.messages = List(30) { reply.copy(id = "$it", text = "Workshop notes $it", at = 0) }
            compose.setContent {
                view = LocalView.current
                HubTheme { Box(Modifier.screenEntry(destination.value)) { Conversation(hub, agent, true) } }
            }
            compose.waitForIdle()
            compose.mainClock.autoAdvance = false
            val original = position("Workshop notes 29")
            compose.runOnIdle { destination.value = "chat:atlas" }
            frame("screen-enter")
            assertTrue("$original to ${position("Workshop notes 29")}", position("Workshop notes 29").x > original.x)
            frame("screen-rest", 224)
            assertEquals(original, position("Workshop notes 29"))
            compose.runOnIdle { hub.sending[agent.id] = true }
            frame("sending")
            compose.onNodeWithContentDescription("Send message").assertExists()
            frame("busy", 160)
            compose.onNodeWithContentDescription("Send message").assertDoesNotExist()
            compose.runOnIdle {
                hub.sending.clear()
                hub.receive(agent.id, ChatFrame(false, listOf(sent)))
            }
            frame("send-start")
            val outgoing = position(sent.text)
            frame("send-mid")
            val middle = position(sent.text)
            frame("send-rest", 224)
            assertTrue(outgoing.x > middle.x && middle.x > position(sent.text).x)
            assertTrue(outgoing.y > middle.y && middle.y > position(sent.text).y)
            compose.runOnIdle { hub.receive(agent.id, ChatFrame(false, listOf(reply))) }
            frame("receive-start")
            val incoming = position(reply.text)
            frame("receive-mid")
            val moving = position(reply.text)
            frame("receive-rest", 224)
            val rest = position(reply.text)
            assertTrue(incoming.x < moving.x && moving.x < rest.x)
            assertTrue(incoming.y > moving.y && moving.y > rest.y)
            compose.runOnIdle { hub.receive(agent.id, ChatFrame(true, hub.messages)) }
            frame("refresh")
            assertEquals(rest, position(reply.text))
            compose.mainClock.autoAdvance = true
            compose.onRoot().performTouchInput { swipeDown() }
            compose.waitForIdle()
            compose.runOnIdle { hub.receive(agent.id, ChatFrame(false, listOf(reply.copy(id = "new", text = "At noon?")))) }
            compose.onNodeWithText("At noon?").assertIsNotDisplayed()
            compose.mainClock.autoAdvance = false
            compose.onNodeWithContentDescription("Jump to new messages").performClick()
            assertAnimatedReturn()
            compose.onNodeWithText("At noon?").assertIsDisplayed()
            compose.onNodeWithContentDescription("Jump to latest").assertDoesNotExist()
            compose.runOnIdle { destination.value = "home" }
            frame("screen-back")
            assertTrue(position(reply.text).x < rest.x)
        } finally {
            scope.cancel()
        }
    }

    @Test fun sendingAlwaysReturnsTheTimelineToTheBottom() {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope)
        val sent = Message("out", "user", agent.id, "See you there.", 60000, true)
        try {
            hub.selected = agent
            hub.messages = List(50) { sent.copy(id = "$it", text = "Older message $it") }
            compose.setContent {
                view = LocalView.current
                HubTheme { Conversation(hub, agent, true) }
            }
            compose.onRoot().performTouchInput { swipeDown() }
            compose.waitForIdle()
            compose.onNodeWithContentDescription("Jump to latest").assertIsDisplayed()
            compose.onNodeWithText("Older message 49").assertIsNotDisplayed()
            compose.mainClock.autoAdvance = false
            compose.runOnIdle { hub.receive(agent.id, ChatFrame(false, listOf(sent))) }
            assertAnimatedReturn()
            compose.onNodeWithText("Older message 49").assertIsDisplayed()
            compose.onNodeWithText(sent.text).assertIsDisplayed()
            compose.onNodeWithContentDescription("Jump to latest").assertDoesNotExist()
            compose.onNodeWithContentDescription("Jump to new messages").assertDoesNotExist()
        } finally {
            scope.cancel()
        }
    }

    @Test fun popupLiftsAndDismisses() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope)
        val expanded = mutableStateOf(false)
        val message = Message("m", "atlas", "user", "Are you free?", 0, false)
        try {
            compose.setContent {
                HubTheme {
                    MessageMenu(hub, message, expanded.value, { expanded.value = false },
                        extra = { view = LocalView.current })
                }
            }
            compose.waitForIdle()
            compose.mainClock.autoAdvance = false
            compose.runOnIdle { expanded.value = true }
            frame("menu-open")
            val copy = compose.onNodeWithText("Copy")
            val opening = copy.fetchSemanticsNode().positionInRoot.y
            frame("menu-rest", 240)
            assertTrue(opening > copy.fetchSemanticsNode().positionInRoot.y)
            compose.runOnIdle { expanded.value = false }
            frame("menu-close", 80)
            copy.assertExists()
            compose.mainClock.advanceTimeBy(240)
            copy.assertDoesNotExist()
        } finally {
            scope.cancel()
        }
    }
}
