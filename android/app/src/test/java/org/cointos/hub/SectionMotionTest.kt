package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.material3.Surface
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.LocalView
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
class SectionMotionTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun sectionDrag() {
        val scope = MainScope()
        val agent = Agent("sample", null, "Sample", "active", false, "Plan the next workshop")
        val hub = Hub(Server.restore(null, false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        lateinit var view: View
        try {
            hub.messages = listOf(Message("m", agent.id, "user", "The agenda is ready.", 0, false))
            compose.setContent {
                view = LocalView.current
                Surface { AgentPage(hub, agent) }
            }
            compose.waitForIdle()
            compose.mainClock.autoAdvance = false
            fun frame(name: String) {
                compose.mainClock.advanceTimeBy(32)
                val dir = System.getenv("HUB_MOTION_FRAMES") ?: return
                compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                }
            }
            val root = compose.onRoot()
            root.performTouchInput {
                down(Offset(width * .85f, centerY))
                repeat(6) { moveBy(Offset(-width * .08f, 0f), 16) }
            }
            frame("drag")
            assertNull(hub.section)
            fun composerX() = compose.onNodeWithContentDescription("Message").fetchSemanticsNode().positionInRoot.x
            val dragged = composerX()
            assertTrue("Composer at $dragged", dragged in view.width * .5f..view.width * .8f)
            root.performTouchInput { up() }
            compose.mainClock.advanceTimeBy(64)
            frame("release")
            assertTrue(composerX() < dragged)
            compose.mainClock.advanceTimeBy(208)
            assertEquals(Section.Chat, hub.section)
            compose.onNodeWithContentDescription("Message").assertIsDisplayed()
            compose.onNodeWithText("Overview").assertDoesNotExist()
            compose.mainClock.autoAdvance = true
            // follow() has already returned without an active selection, so this stays offline.
            compose.runOnIdle { hub.selected = agent }
            compose.waitForIdle()
            val bubble = compose.onNodeWithContentDescription("Sample to You")
            fun position() = bubble.fetchSemanticsNode().positionInRoot
            val rest = position()
            bubble.performTouchInput { down(center) }
            var previous = rest
            repeat(5) {
                root.performTouchInput { moveBy(Offset(34f, 0f), 16) }
                compose.waitForIdle()
                val next = position()
                assertTrue("Bubble should follow: $previous to $next", next.x > previous.x)
                assertTrue("Strip should expand: $previous to $next", next.y < previous.y)
                assertNull(hub.replies[agent.id])
                previous = next
            }
            // Reverse from above the claim distance: no stale preview may enter the draft.
            root.performTouchInput { moveBy(Offset(-100f, 0f), 16); up() }
            compose.waitForIdle()
            assertNull(hub.replies[agent.id])
            assertEquals(rest, position())
            bubble.performTouchInput {
                down(center)
                repeat(5) { moveBy(Offset(34f, 0f), 16) }
                up()
            }
            compose.waitForIdle()
            assertEquals("m", hub.replies[agent.id]?.id)
            assertEquals(Section.Chat, hub.section)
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
            assertEquals(Section.Calendar, hub.section)
            compose.onNodeWithText("Nothing scheduled").assertIsDisplayed()
            root.performTouchInput { swipeRight() }
            compose.waitForIdle()
            assertEquals(Section.Chat, hub.section)
            compose.onNode(hasText("Sample") and hasClickAction()).performClick()
            compose.waitForIdle()
            compose.onNodeWithText("Overview").assertIsDisplayed()
        } finally {
            scope.cancel()
        }
    }
}
