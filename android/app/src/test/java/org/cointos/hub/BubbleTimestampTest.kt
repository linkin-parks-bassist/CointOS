package org.cointos.hub

import android.content.ComponentName
import androidx.activity.ComponentActivity
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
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
@Config(sdk = [35], qualifiers = "w360dp-h740dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class BubbleTimestampTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    private fun SemanticsNodeInteraction.textLayout(): TextLayoutResult {
        val results = mutableListOf<TextLayoutResult>()
        performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(results) }
        return results.single()
    }

    @Test fun timeSharesTheFinalLineWhenItFitsIncludingTheReceipt() {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val received = Message("in", agent.id, "user", "Open the application from your app grid and poke at it.", 0, false)
        val sent = Message("out", "user", agent.id, "Please check the connection\nbanners", 60000, true)
        val full = Message("full", agent.id, "user", "W".repeat(19), 120000, false)
        try {
            hub.selected = agent
            hub.index = mapOf(agent.id to agent)
            hub.messages = listOf(received, sent, full)
            hub.receipts[agent.id] = sent.id
            compose.setContent {
                MaterialTheme(colorScheme = Matte, typography = HubType) {
                    Surface { Conversation(hub, agent, true) }
                }
            }
            for (message in listOf(received, sent)) {
                val body = compose.onNodeWithText(message.text)
                val bounds = body.fetchSemanticsNode().boundsInRoot
                val layout = body.textLayout()
                val last = layout.lineCount - 1
                assertTrue(last > 0)
                val time = compose.onNodeWithText(clock(message.at))
                val stamp = time.fetchSemanticsNode().boundsInRoot
                assertTrue(stamp.left > bounds.left + layout.getLineRight(last))
                assertTrue(stamp.top >= bounds.top + layout.getLineTop(last))
                val row = time.onParent().fetchSemanticsNode().boundsInRoot
                assertEquals(bounds.bottom, row.bottom, 0f)
                assertTrue(stamp.bottom <= row.bottom && stamp.top >= row.top)
                val ink = time.textLayout().layoutInput.style.color
                assertEquals(Color(0xFF626565), ink)
                val bg = if (message.mine) Matte.primaryContainer else Matte.surfaceContainer
                assertTrue((bg.luminance() + .05f) / (ink.luminance() + .05f) >= 4.5f)
                if (message.mine) {
                    val check = compose.onNodeWithContentDescription("Accepted by CointOS, delivery unconfirmed")
                        .fetchSemanticsNode().boundsInRoot
                    assertTrue(check.left > stamp.right && check.bottom <= bounds.bottom)
                }
            }
            val longBody = compose.onNodeWithText(full.text).fetchSemanticsNode().boundsInRoot
            val wrapped = compose.onNodeWithText(clock(full.at)).fetchSemanticsNode().boundsInRoot
            assertEquals(longBody.bottom, wrapped.top, 1f)
        } finally {
            scope.cancel()
        }
    }
}
