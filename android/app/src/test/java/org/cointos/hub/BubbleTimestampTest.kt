package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import java.io.File
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.sp
import androidx.activity.ComponentActivity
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

    @Test fun singleLineStamp() = checkStamp("single", "Are you ready?", "On my way now.")

    @Test fun fourLineStamp() = checkStamp("multi",
        "Open the application\nfrom your app grid\nand check the\nconnection.", "I checked the link\non my phone.\nIt works again.\nThanks!")

    private fun checkStamp(name: String, incoming: String, outgoing: String) {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val received = Message("in", agent.id, "user", incoming, 0, false)
        val sent = Message("out", "user", agent.id, outgoing, 60000, true)
        val full = Message("full", agent.id, "user", "W".repeat(19), 120000, false)
        lateinit var view: View
        try {
            hub.selected = agent
            hub.index = mapOf(agent.id to agent)
            hub.messages = listOf(received, sent, full)
            hub.receipts[agent.id] = sent.id
            hub.drafts[agent.id] = "Draft"
            compose.setContent {
                view = LocalView.current
                HubTheme { Conversation(hub, agent, true) }
            }
            compose.waitForIdle()
            val frame = compose.runOnIdle {
                Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888).also { view.draw(Canvas(it)) }
            }
            System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                File(dir, "timestamps-$name.png").outputStream().use { frame.compress(Bitmap.CompressFormat.PNG, 100, it) }
            }
            if (name == "multi") System.getenv("HUB_BUBBLE_FRAME")?.let { path ->
                File(path).outputStream().use { frame.compress(Bitmap.CompressFormat.PNG, 100, it) }
            }
            val composer = compose.onNodeWithTag("Composer surface").fetchSemanticsNode().boundsInRoot
            assertEquals(Color(0xFFFFFDFB).toArgb(), frame.getPixel(composer.left.toInt() + 8, composer.top.toInt() + 8))
            val send = compose.onNodeWithContentDescription("Send message").fetchSemanticsNode().boundsInRoot
            assertEquals(Color(0xFF9F3B52).toArgb(), frame.getPixel(send.left.toInt() + 8, send.top.toInt() + 8))
            for (message in listOf(received, sent)) {
                val body = compose.onNodeWithText(message.text)
                val bounds = body.fetchSemanticsNode().boundsInRoot
                val layout = body.textLayout()
                assertEquals(if (name == "single") 1 else 4, layout.lineCount)
                val time = compose.onNodeWithText(clock(message.at))
                val stamp = time.fetchSemanticsNode().boundsInRoot
                val bubble = compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsActions.OnLongClick) and
                    hasAnyDescendant(hasText(message.text))).fetchSemanticsNode().boundsInRoot
                val last = bounds.top + layout.lastBaseline
                val baseline = stamp.top + time.textLayout().firstBaseline
                println("$name ${message.id} lines=${layout.lineCount} height=${bubble.height} body=$bounds stamp=$stamp baselines=$last/$baseline")
                assertEquals(last, baseline, 1f)
                assertTrue(bounds.right < stamp.left)
                assertEquals(bubble.right - 32f, stamp.right, 1f)
                assertEquals(bounds.bottom + 24f, bubble.bottom, 1f)
                assertEquals(1, time.textLayout().lineCount)
                val ink = time.textLayout().layoutInput.style.color
                assertEquals(if (message.mine) Color(0xFFE8B7B8) else Color(0xFF766D71), ink)
                assertEquals(12.sp, time.textLayout().layoutInput.style.fontSize)
                assertEquals(17.sp, time.textLayout().layoutInput.style.lineHeight)
                assertEquals(14.sp, layout.layoutInput.style.fontSize)
                assertEquals(20.sp, layout.layoutInput.style.lineHeight)
                assertEquals(if (message.mine) Color(0xFFFFF5EF) else Color(0xFF28262B), layout.layoutInput.style.color)
                val bg = if (message.mine) Color(0xFF29272C) else Color(0xFFFFFDFB)
                assertEquals(bg.toArgb(), frame.getPixel(bounds.left.toInt() - 8, bounds.top.toInt()))
                val light = maxOf(bg.luminance(), ink.luminance())
                val dark = minOf(bg.luminance(), ink.luminance())
                assertTrue((light + .05f) / (dark + .05f) >= 4.5f)
                if (message.mine) {
                    val check = compose.onNodeWithContentDescription("Accepted by CointOS, delivery unconfirmed")
                        .fetchSemanticsNode().boundsInRoot
                    assertTrue(check.left > stamp.right && check.bottom > bounds.bottom)
                }
            }
            val longBody = compose.onNodeWithText(full.text).fetchSemanticsNode().boundsInRoot
            val wrapped = compose.onNodeWithText(clock(full.at)).fetchSemanticsNode().boundsInRoot
            assertTrue(longBody.right < wrapped.left)
            assertEquals(longBody.top + compose.onNodeWithText(full.text).textLayout().lastBaseline,
                wrapped.top + compose.onNodeWithText(clock(full.at)).textLayout().firstBaseline, 1f)
            val draft = compose.onNodeWithText("Draft").textLayout().layoutInput.style
            assertEquals(14.sp, draft.fontSize)
            assertEquals(20.sp, draft.lineHeight)
            compose.runOnIdle { hub.drafts[agent.id] = "" }
            val hint = compose.onNodeWithText("Message", useUnmergedTree = true).textLayout().layoutInput.style
            assertEquals(draft.fontSize, hint.fontSize)
            assertEquals(draft.lineHeight, hint.lineHeight)
        } finally {
            scope.cancel()
        }
    }

    @Test fun acceptanceLeavesEveryOtherNodeInPlace() {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val sent = Message("out", "user", agent.id, "On my way", 60000, true)
        val tick = hasContentDescription("Accepted by CointOS, delivery unconfirmed")
        try {
            hub.selected = agent
            hub.index = mapOf(agent.id to agent)
            hub.messages = listOf(Message("in", agent.id, "user", "Still coming?", 0, false), sent)
            var timestamps by mutableStateOf(true)
            compose.setContent {
                HubTheme { Conversation(hub, agent, timestamps) }
            }
            compose.onNodeWithContentDescription("Dictated").assertDoesNotExist()
            compose.runOnIdle { hub.messages = hub.messages.dropLast(1) + sent.copy(dictated = true) }
            compose.onNodeWithContentDescription("Dictated", useUnmergedTree = true).assertIsDisplayed()
            compose.runOnIdle { hub.messages = hub.messages.dropLast(1) + sent }
            compose.waitForIdle()
            fun bounds() = compose.onAllNodes(!tick, useUnmergedTree = true).fetchSemanticsNodes()
                .associate { it.id to it.boundsInRoot }
            for (showTime in listOf(true, false)) {
                compose.runOnIdle {
                    timestamps = showTime
                    hub.receipts.clear()
                }
                compose.onNodeWithText(sent.text).assertIsDisplayed()
                compose.onNode(tick).assertDoesNotExist()
                val before = bounds()
                compose.runOnIdle { hub.receipts[agent.id] = sent.id }
                compose.onNode(tick).assertIsDisplayed()
                assertEquals(before, bounds())
            }
        } finally {
            scope.cancel()
        }
    }
}
