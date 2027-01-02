package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.unit.dp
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
class SectionMotionTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Config(sdk = [35], qualifiers = "w320dp-h720dp-xhdpi")
    @Test fun narrowTab() {
        val scope = MainScope()
        val agent = Agent("sample", null, "Sample", "active", false, "Workshop")
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        lateinit var view: View
        try {
            hub.section = Section.Transcript
            compose.setContent {
                view = LocalView.current
                HubTheme { AgentPage(hub, agent) }
            }
            compose.waitForIdle()
            System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(image))
                File(dir, "tabs.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
            } }
            val results = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
            compose.onNodeWithText("Transcript", useUnmergedTree = true).assertIsDisplayed()
                .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult) { it(results) }
            assertFalse(results.single().hasVisualOverflow)
        } finally { scope.cancel() }
    }

    @Test fun composerHasNoIndicatorWithOrWithoutFocus() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope)
        lateinit var view: View
        try {
            hub.drafts["sample"] = "One line"
            compose.setContent {
                view = LocalView.current
                HubTheme { Composer(hub, "sample") {} }
            }
            val input = compose.onNodeWithContentDescription("Message")
            fun checkFrame(state: String) {
                compose.mainClock.advanceTimeBy(320)
                val bounds = input.fetchSemanticsNode().boundsInRoot
                compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                        File(dir, "composer-$state.png").outputStream().use {
                            image.compress(Bitmap.CompressFormat.PNG, 100, it)
                        }
                    }
                    // At xhdpi the outer 1 dp border covers half the 2 dp focus indicator.
                    val x = bounds.center.x.toInt()
                    val bottom = bounds.bottom.toInt()
                    val surface = image.getPixel(x, bottom - 8)
                    for (y in bottom - 4..bottom - 3) {
                        assertEquals("$state at y=$y", surface, image.getPixel(x, y))
                    }
                }
            }
            input.assertIsNotFocused()
            checkFrame("unfocused")
            input.performClick().assertIsFocused()
            checkFrame("focused")
        } finally { scope.cancel() }
    }

    @Test fun sendCentresOnGrowingComposer() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope)
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme { Composer(hub, "sample") {} }
            }
            val input = compose.onNodeWithContentDescription("Message")
            input.performClick()
            fun frame(name: String, text: String): Rect {
                input.performTextReplacement(text)
                compose.waitForIdle()
                val surface = compose.onNodeWithTag("Composer surface").fetchSemanticsNode().boundsInRoot
                val send = compose.onNodeWithContentDescription("Send message").fetchSemanticsNode().boundsInRoot
                for (control in listOf(compose.onNodeWithContentDescription("Attach file"),
                    compose.onNodeWithTag("Composer mic"), compose.onNodeWithContentDescription("Send message"))) {
                    val target = control.fetchSemanticsNode().touchBoundsInRoot
                    val minimum = with(compose.density) { 48.dp.toPx() }
                    assertTrue("Touch target: $target", target.width >= minimum && target.height >= minimum)
                }
                System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "composer-$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                } }
                println("$name surface=$surface send=$send")
                assertEquals(name, surface.center.y, send.center.y, 1f)
                return surface
            }
            val single = frame("single", "One line")
            compose.onNodeWithTag("Composer surface").assertHeightIsEqualTo(48.dp)
            val draft = "First line\nSecond line\nThird line\nFourth line"
            val multi = frame("multi", draft)
            assertTrue("Compact four-line field", multi.height <= with(compose.density) { 108.dp.toPx() })
            assertTrue(multi.height > single.height)
            compose.runOnIdle { hub.picks["sample"] = Pick(android.net.Uri.EMPTY, name = "photo.jpg") }
            assertTrue(frame("attachment", draft).height > multi.height)
        } finally { scope.cancel() }
    }

    @Test fun sectionDrag() {
        val scope = MainScope()
        val agent = Agent("sample", null, "Sample", "active", false, "Plan the next workshop")
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        lateinit var view: View
        try {
            hub.section = Section.Transcript
            hub.messages = listOf(Message("m", agent.id, "user", "The agenda is ready.", 0, false))
            compose.setContent {
                view = LocalView.current
                HubTheme { AgentPage(hub, agent) }
            }
            compose.waitForIdle()
            compose.mainClock.autoAdvance = false
            fun frame(name: String) {
                compose.mainClock.advanceTimeBy(32)
                // Flush Android layout even when frame capture is disabled.
                compose.waitForIdle()
                val dir = System.getenv("HUB_MOTION_FRAMES") ?: return
                compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                }
            }
            val root = compose.onRoot()
            root.performTouchInput {
                down(Offset(width * .15f, 72f))
                repeat(6) { moveBy(Offset(width * .08f, 0f), 16) }
            }
            frame("drag")
            compose.mainClock.advanceTimeBy(64)
            assertEquals(Section.Transcript, hub.section)
            fun composerX() = compose.onNodeWithContentDescription("Message").fetchSemanticsNode().positionInRoot.x
            val dragged = -composerX()
            assertTrue("Composer at $dragged", dragged in view.width * .28f..view.width * .55f)
            root.performTouchInput { up() }
            compose.mainClock.advanceTimeBy(64)
            frame("release")
            compose.mainClock.advanceTimeBy(96)
            assertTrue("release ${-composerX()} vs $dragged section ${hub.section}", -composerX() < dragged)
            compose.mainClock.advanceTimeBy(208)
            assertEquals(Section.Chat, hub.section)
            compose.onNodeWithContentDescription("Message").assertIsDisplayed()
            compose.onNodeWithText("Overview").assertIsDisplayed()
            compose.onNodeWithText("Transcript").assertIsDisplayed()
            compose.mainClock.autoAdvance = true
            // follow() has already returned without an active selection, so this stays offline.
            compose.runOnIdle { hub.selected = agent; hub.index = mapOf(agent.id to agent) }
            compose.waitForIdle()
            val bubble = compose.onNodeWithContentDescription("Sample to You")
            fun position() = bubble.fetchSemanticsNode().positionInRoot
            val rest = position()
            bubble.performTouchInput { down(center) }
            fun composerHeight() = compose.onNodeWithTag("Composer surface").fetchSemanticsNode().boundsInRoot.height
            var previousHeight = composerHeight()
            var previous = rest
            repeat(5) {
                root.performTouchInput { moveBy(Offset(34f, 0f), 16) }
                compose.waitForIdle()
                val next = position()
                assertTrue("Bubble should follow: $previous to $next", next.x > previous.x)
                // The first 2 dp of quote growth fit above the field beside the taller Send button.
                val height = composerHeight()
                assertTrue("Quote should expand: $previousHeight to $height", height > previousHeight)
                previousHeight = height
                assertTrue(next.y <= previous.y)
                assertNull(hub.replies[agent.id])
                previous = next
            }
            assertTrue(position().y < rest.y)
            // Reverse from above the claim distance: no stale preview may enter the draft.
            root.performTouchInput { moveBy(Offset(-100f, 0f), 16); up() }
            compose.waitForIdle()
            assertNull(hub.replies[agent.id])
            assertEquals(rest, position())
            compose.onNodeWithTag("Inline reply").assertDoesNotExist()
            bubble.performTouchInput {
                down(center)
                repeat(5) { moveBy(Offset(34f, 0f), 16) }
                up()
            }
            compose.waitForIdle()
            assertEquals("m", hub.replies[agent.id]?.id)
            assertEquals(Section.Chat, hub.section)
            val surface = compose.onNodeWithTag("Composer surface").fetchSemanticsNode().boundsInRoot
            val quote = compose.onNodeWithTag("Inline reply").fetchSemanticsNode().boundsInRoot
            val input = compose.onNodeWithContentDescription("Message").fetchSemanticsNode().boundsInRoot
            fun insideSurface(child: Rect) =
                child.left >= surface.left && child.top >= surface.top &&
                    child.right <= surface.right && child.bottom <= surface.bottom
            assertTrue("Input should be inside the composer surface: $input vs $surface", insideSurface(input))
            assertTrue("Quote should be inside the composer surface: $quote vs $surface", insideSurface(quote))
            assertTrue("Quote should be above the input: $quote vs $input", quote.bottom <= input.top)
            val send = compose.onNodeWithContentDescription("Send message").fetchSemanticsNode().boundsInRoot
            assertEquals("Quote must not shift Send", input.center.y, send.center.y, 1f)
            compose.mainClock.autoAdvance = false
            frame("inline-quote")
            compose.mainClock.autoAdvance = true
            compose.runOnIdle { hub.drafts[agent.id] = "Keep this draft" }
            compose.waitForIdle()
            compose.onNodeWithContentDescription("Cancel reply").performClick()
            compose.waitForIdle()
            assertNull(hub.replies[agent.id])
            assertEquals("Keep this draft", hub.drafts[agent.id])
            compose.onNodeWithTag("Inline reply").assertDoesNotExist()
            compose.mainClock.autoAdvance = false
            frame("dismissed")
            compose.mainClock.autoAdvance = true
            root.performTouchInput {
                down(Offset(width * .8f, centerY))
                moveBy(Offset(-width * .4f, 0f), 200)
                cancel()
            }
            compose.waitForIdle()
            assertEquals(Section.Chat, hub.section)
            compose.onNodeWithText("Nothing scheduled").assertDoesNotExist()
            root.performTouchInput { swipeLeft() }
            compose.waitForIdle()
            assertEquals(Section.Transcript, hub.section)
            root.performTouchInput { swipeLeft() }
            compose.waitForIdle()
            assertEquals(Section.Overview, hub.section)
            root.performTouchInput { swipeLeft() }
            compose.waitForIdle()
            assertEquals(Section.Calendar, hub.section)
            compose.onNodeWithText("Nothing scheduled").assertIsDisplayed()
            for (target in listOf(Section.Overview, Section.Transcript, Section.Chat, Section.Chat)) {
                root.performTouchInput { swipeRight() }
                compose.waitForIdle()
                assertEquals(target, hub.section)
            }
            assertEquals(Section.Chat, hub.section)
            compose.onNode(hasText("Sample") and hasClickAction()).performClick()
            compose.waitForIdle()
            assertEquals(Section.Overview, hub.section)
            compose.onNodeWithText("Overview").assertIsDisplayed()
        } finally {
            scope.cancel()
        }
    }

    @Test fun clickableTabsSwitchSectionsFromChatAndBack() {
        val scope = MainScope()
        val agent = Agent("sample", null, "Sample", "active", false, "Plan the next workshop")
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        try {
            hub.section = Section.Chat
            compose.setContent { HubTheme { AgentPage(hub, agent) } }
            compose.waitForIdle()
            for (target in listOf(Section.Overview, Section.Transcript, Section.Calendar, Section.Chat)) {
                compose.onNodeWithText(target.name).assertIsDisplayed().performClick()
                compose.waitForIdle()
                assertEquals(target, hub.section)
            }
        } finally {
            scope.cancel()
        }
    }

    @Config(sdk = [35], qualifiers = "w1000dp-h800dp-xhdpi")
    @Test fun wideSplitPaneHeadersAlignExactlyAcrossVerticalDivider() {
        val scope = MainScope()
        val agent = Agent("sample", null, "Sample", "active", false, "Plan the next workshop")
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        try {
            hub.agents = branches(listOf(agent))
            hub.index = mapOf(agent.id to agent)
            hub.selected = agent
            hub.section = Section.Chat
            compose.setContent {
                HubTheme {
                    Screen(hub, {}, reviews = { ApprovalLine(hub, pollRequest = { throw HttpFailure(404) }, pollIntervalMs = 500) })
                }
            }
            compose.waitForIdle()
            val left = compose.onNodeWithTag("directory-header", useUnmergedTree = true).assertIsDisplayed()
                .fetchSemanticsNode().boundsInRoot
            val right = compose.onNodeWithTag("agent-header", useUnmergedTree = true).assertIsDisplayed()
                .fetchSemanticsNode().boundsInRoot
            val expectedHeight = with(compose.density) { HubHeaderHeight.toPx() }
            assertEquals(expectedHeight, left.height, 1f)
            assertEquals(expectedHeight, right.height, 1f)
            assertEquals(left.top, right.top, 1f)
            assertEquals(left.bottom, right.bottom, 1f)
        } finally {
            scope.cancel()
        }
    }
}
