package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.material3.*
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.flow
import org.json.JSONObject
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
@Config(sdk = [35], qualifiers = "en-rUS-w390dp-h900dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ContextOverviewTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun pairedUsageAndRolloverStayVisibleAcrossTheFill() {
        val scope = MainScope()
        val agent = Agent("planner", null, "Planner", "paused", false, "Plan a workshop")
        val child = Agent("helper", agent.id, "Helper", "running", false, "Check the venue")
        val roster = listOf(agent, child)
        fun sample(used: Int, threshold: Double) = parseOverview(JSONObject("""{"identities":[
            {"id":"planner","actual_phase":"paused","locality":"local",
             "local_model":"Qwen3.8-Flash-Next-Halogen",
             "context":{"used":$used,"limit":100000,"threshold":$threshold}},
            {"id":"helper","actual_phase":"running"}],"schedules":[]}"""))
        var summary = sample(48000, .8)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { roster },
            summarySource = { summary }, liveSource = { _, _ -> flow { awaitCancellation() } })
        try {
            hub.index = roster.associateBy { it.id }
            hub.selected = agent
            hub.section = Section.Overview
            hub.summary = summary
            val dark = mutableStateOf(false)
            lateinit var view: View
            compose.setContent {
                view = LocalView.current
                MaterialTheme(colorScheme = if (dark.value) darkColorScheme() else Matte, typography = HubType) {
                    Surface { AgentPage(hub, agent) }
                }
            }
            fun frame(used: Int, threshold: Int, night: Boolean) {
                compose.runOnIdle {
                    dark.value = night
                    summary = sample(used * 1000, threshold / 100.0)
                    hub.summary = summary
                }
                compose.onNodeWithText("Context $used%").assertIsDisplayed()
                compose.onNodeWithText("$used,000 / 100,000 tokens").assertIsDisplayed()
                compose.onNodeWithText("Ephemera").assertIsDisplayed()
                compose.onNodeWithText("Persistent agent").assertIsDisplayed()
                compose.onNodeWithText("Qwen3.8-Flash-Next · Halogen (local)").assertDoesNotExist()
                compose.onNodeWithText("Helper").assertIsDisplayed()
                compose.onNodeWithText("Configure").assertIsDisplayed()
                for (caption in listOf("Manage agent", "Related agents", "Working for this agent", "Runs on your computer", "Recent activity",
                    "Tasks, schedules, resources and access", "Sending won’t resume this agent.")) {
                    compose.onNodeWithText(caption, substring = true).assertDoesNotExist()
                }
                val bounds = compose.onNodeWithContentDescription("Rollover $threshold%")
                    .assertIsDisplayed().fetchSemanticsNode().boundsInRoot
                compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    fun pixel(fraction: Float, height: Float = .5f) = image.getPixel(
                        (bounds.left + bounds.width * fraction).toInt(), (bounds.top + bounds.height * height).toInt())
                    val tick = threshold / 100f
                    val ink = pixel(tick)
                    assertEquals(ink, pixel(tick, .1f))
                    val edge = pixel(tick + .006f)
                    assertTrue(kotlin.math.abs(android.graphics.Color.luminance(ink) -
                        android.graphics.Color.luminance(edge)) > .6f)
                    assertNotEquals(ink, pixel(tick - .02f))
                    assertNotEquals(ink, pixel(tick + .02f))
                    assertNotEquals(pixel(used / 100f - .01f), pixel(used / 100f + .01f))
                    System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                        val name = "context-${if (night) "dark" else "light"}-$used.png"
                        // The app uses Matte. Isolate the meter in the synthetic dark palette.
                        val frame = if (night) Bitmap.createBitmap(image, 0,
                            (bounds.top - 2 * bounds.height).toInt(), image.width, (3.5f * bounds.height).toInt())
                            else image
                        File(dir, name).outputStream().use { frame.compress(Bitmap.CompressFormat.PNG, 100, it) }
                    }
                }
            }
            for (night in listOf(false, true)) {
                frame(48, 80, night)
                frame(96, 80, night)
            }
            frame(64, 70, false)
            compose.onNodeWithContentDescription("Resume").performClick()
            compose.onNodeWithText("Allow this agent to continue working.").assertIsDisplayed()
            compose.onNodeWithText("Cancel").performClick()
            assertEquals("resume", agent.workChange().body.getString("action"))
            assertEquals("pause", child.workChange().body.getString("action"))
            compose.runOnIdle { hub.summary = sample(-1, .8) }
            compose.onNodeWithContentDescription("Rollover", substring = true).assertDoesNotExist()
        } finally { scope.cancel() }
    }
}
