package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.unit.dp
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
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
class AgentMenuTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()
    private val agent = Agent("planner", null, "Planner", "active", false, "Plan a workshop")

    @Test fun upgradeClearsRetiredSwitchForEveryServerWithoutChangingAlerts() {
        val app = RuntimeEnvironment.getApplication()
        val prefs = app.getSharedPreferences("hub", 0)
        prefs.edit().putBoolean("https://one/previews", true).putBoolean("https://two/previews", false)
            .putLong(ENABLED_AT, 123L).apply()
        val model = HubModel(app)
        try {
            assertFalse(prefs.all.keys.any { it.endsWith("/previews") })
            assertEquals(123L, prefs.getLong(ENABLED_AT, 0L))
        } finally { model.hub.close() }
    }

    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun ephemeralHeaderShowsCurrentModelExceptInChat() {
        val scope = MainScope()
        val child = Agent("helper", agent.id, "Helper", "active", false)
        fun sample(fields: String) = parseOverview(JSONObject("""{"identities":[
            {"id":"replacement","address":"helper","actual_phase":"running"$fields},
            {"id":"helper","address":null,"backend":"retired"}],"schedules":[]}"""))
        val hosted = sample(""","locality":"hosted","backend":"openai/gpt-6.3-astra","local_model":null""")
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent, child) },
            summarySource = { hosted }, liveSource = { _, _ -> flow { awaitCancellation() } })
        try {
            hub.index = listOf(agent, child).associateBy { it.id }
            hub.selected = child
            hub.summary = hosted
            hub.section = Section.Chat
            lateinit var view: View
            compose.setContent { view = LocalView.current; Surface { AgentPage(hub, child) } }
            fun checkHeader(label: String, name: String) {
                compose.onNodeWithText("Running").assertIsDisplayed()
                compose.onNodeWithText(label).assertDoesNotExist()
                compose.onNodeWithText("retired").assertDoesNotExist()
                System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "model-$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                } }
            }
            checkHeader("Hosted model: openai/gpt-6.3-astra", "hosted")
            compose.runOnIdle { hub.openOverview() }
            compose.onNodeWithText("Hosted model: openai/gpt-6.3-astra").assertIsDisplayed()
            compose.runOnIdle { hub.section = Section.Calendar }
            compose.onNodeWithText("Hosted model: openai/gpt-6.3-astra").assertIsDisplayed()
            compose.runOnIdle { hub.section = Section.Chat }
            compose.onNodeWithText("Hosted model: openai/gpt-6.3-astra").assertDoesNotExist()
            compose.runOnIdle {
                hub.summary = sample(""","locality":"local","backend":"local-ollama","local_model":"Qwen4-35B"""")
            }
            checkHeader("Qwen4-35B (local)", "local")
            compose.runOnIdle { hub.openOverview() }
            compose.onNodeWithText("Qwen4-35B (local)").assertIsDisplayed()
            compose.onNodeWithText("local-ollama").assertDoesNotExist()
            compose.runOnIdle { hub.section = Section.Chat }
            compose.onNodeWithText("Qwen4-35B (local)").assertDoesNotExist()
        } finally { scope.cancel() }
    }

    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun rowAndOverviewShareStatusButOnlyOverviewShowsModel() {
        val scope = MainScope()
        fun sample(fields: String) = parseOverview(JSONObject("""{"identities":[{"id":"planner",$fields}],"schedules":[]}"""))
        val first = parseOverview(JSONObject("""{"identities":[
            {"id":"planner","actual_phase":"idle","active_children":3,"backend":"openai/gpt-6.3-astra"},
            {"id":"replacement","address":"helper","actual_phase":"running"},
            {"id":"helper","address":null,"actual_phase":"stopped"}],"schedules":[]}"""))
        assertEquals("running", first.phases["helper"]?.actual)
        assertFalse(first.phases.containsKey("replacement"))
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { first }, liveSource = { _, _ -> flow { awaitCancellation() } })
        try {
            hub.agents = branches(listOf(agent))
            hub.index = mapOf(agent.id to agent)
            hub.summary = first
            hub.selected = agent
            hub.section = Section.Overview
            lateinit var view: View
            compose.setContent { view = LocalView.current; Surface { Column {
                Column(Modifier.weight(1f).testTag("home")) { Directory(hub, androidx.compose.foundation.lazy.rememberLazyListState()) {} }
                Column(Modifier.weight(1f).testTag("overview")) { AgentPage(hub, agent) }
            } } }
            fun overviewOnly(label: String) {
                compose.onNode(hasText(label) and hasAnyAncestor(hasTestTag("home"))).assertDoesNotExist()
                compose.onNode(hasText(label) and hasAnyAncestor(hasTestTag("overview"))).assertIsDisplayed()
            }
            fun both(label: String) {
                val nodes = compose.onAllNodesWithText(label)
                nodes.assertCountEquals(2)
                for (i in 0..1) nodes[i].assertIsDisplayed()
                System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    val name = label.lowercase().replace(Regex("[^a-z0-9]+"), "-")
                    File(dir, "status-$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                } }
            }
            both("Running")
            overviewOnly("openai/gpt-6.3-astra")
            compose.runOnIdle {
                hub.summary = sample(""""actual_phase":"running","locality":"local","backend":"local-ollama","local_model":"Qwen4-35B"""")
            }
            overviewOnly("Qwen4-35B (local)")
            compose.onNodeWithText("local-ollama").assertDoesNotExist()
            compose.onNodeWithText("openai/gpt-6.3-astra").assertDoesNotExist()
            compose.onNodeWithText("Idle").assertDoesNotExist()
            for ((fields, label) in listOf(
                """"actual_phase":"waiting","active_children":1""" to "Running",
                """"actual_phase":"running","active_children":1,"refreshing_context":true""" to "Refreshing",
                """"actual_phase":"paused","active_children":1""" to "Paused",
                """"actual_phase":"running"""" to "Running",
                """"actual_phase":"queued"""" to "Queued",
                """"actual_phase":"idle"""" to "Idle"
            )) {
                compose.runOnIdle { hub.summary = sample(fields) }
                both(label)
                compose.onNodeWithText("Qwen4-35B").assertDoesNotExist()
            }
        } finally { scope.cancel() }
    }

    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun refreshingRowAndHeaderPulseBlueUntilIdle() {
        val scope = MainScope()
        val phase = Phase("idle", null, refreshingContext = true)
        fun overview(value: Phase) = Overview(mapOf(agent.id to value), emptyList())
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { listOf(agent) },
            summarySource = { overview(phase) }, liveSource = { _, _ -> flow { awaitCancellation() } })
        try {
            hub.agents = branches(listOf(agent))
            hub.index = mapOf(agent.id to agent)
            hub.summary = overview(phase)
            hub.selected = agent
            hub.section = Section.Overview
            lateinit var view: View
            compose.mainClock.autoAdvance = false
            compose.setContent { view = LocalView.current; HubTheme { Column {
                Column(Modifier.weight(1f)) { Directory(hub, androidx.compose.foundation.lazy.rememberLazyListState()) {} }
                Column(Modifier.weight(1f)) { AgentPage(hub, agent) }
            } } }
            fun frame(name: String, elapsed: Long, label: String = "Refreshing"): List<Int> {
                compose.mainClock.advanceTimeBy(elapsed)
                compose.onAllNodesWithText(label).assertCountEquals(2)
                val dots = compose.onAllNodes(hasContentDescription("Status") and hasStateDescription(label),
                    useUnmergedTree = true).assertCountEquals(2).fetchSemanticsNodes().map { it.boundsInRoot }
                return compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                        File(dir, "handoff-$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                    }
                    dots.map { bounds ->
                        (bounds.left.toInt() until bounds.right.toInt()).sumOf { x ->
                            (bounds.top.toInt() until bounds.bottom.toInt()).count { y ->
                                image.getPixel(x, y) == 0xff2777da.toInt()
                            }
                        }
                    }
                }
            }
            val full = frame("full", 32)
            val middle = frame("middle", 592)
            val small = frame("small", 608)
            val back = frame("return", 1200)
            for (i in 0..1) {
                assertTrue(full[i] > middle[i] && middle[i] > small[i] && small[i] > 0)
                assertEquals(full[i].toDouble(), back[i].toDouble(), 8.0)
            }
            compose.runOnIdle { hub.summary = overview(phase.copy(refreshingContext = false)) }
            assertEquals(listOf(0, 0), frame("idle", 32, "Idle"))
        } finally { scope.cancel() }
    }

    @Test fun overviewHasOneRoutePerDestinationAndKeepsChildrenBelowManagement() {
        val scope = MainScope()
        val child = Agent("helper", agent.id, "Helper", "active", false)
        val roster = listOf(agent, child)
        val overview = parseOverview(JSONObject("""{"identities":[
            {"id":"helper","actual_phase":"running","backend":"openai/gpt-6.3-astra"}],"schedules":[]}"""))
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { roster },
            summarySource = { overview }, liveSource = { _, _ -> flow { awaitCancellation() } })
        try {
            hub.summary = overview
            hub.index = roster.associateBy { it.id }
            hub.select(agent)
            hub.openOverview()
            compose.setContent { Surface { AgentPage(hub, agent) } }
            for (label in listOf("Chat", "Calendar", "Transcript", "Configure")) {
                compose.onNodeWithText(label).assertHasClickAction()
            }
            compose.onNodeWithContentDescription("Agent options").performClick()
            compose.onAllNodesWithText("Configure").assertCountEquals(1)
            compose.onNodeWithText("On this phone").assertExists()
            compose.onNodeWithText("Open chat first").performClick()
            compose.onNodeWithContentDescription("Agent options").performClick()
            compose.onNodeWithText("Open overview first").performClick()
            compose.onNodeWithText("Calendar").performClick()
            compose.waitForIdle()
            assertEquals(Section.Calendar, hub.section)
            compose.onNodeWithText("Overview").performClick()
            compose.waitForIdle()
            compose.onNodeWithText("Ephemera").performScrollTo().assertIsDisplayed()
            compose.onNodeWithText("openai/gpt-6.3-astra").performScrollTo().assertIsDisplayed()
            compose.onNodeWithText("Helper").performScrollTo().performClick()
            compose.runOnIdle { assertEquals(child.id, hub.selected?.id) }
        } finally { scope.cancel() }
    }

    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun controlsGroupScheduleEditsAndPutStopLast() {
        val data = JSONObject("""{"persistent":true,"schedules":[{"id":"daily","paused":false,
            "purpose":"Review","timing":"Daily"}],"station":"office","model":"local",
            "models":[{"id":"gufo_custom","local":true},{"id":"local","local":true}],"local_exempt":false}""")
        val changes = mutableListOf<JSONObject>()
        lateinit var view: View
        compose.setContent {
            view = LocalView.current
            HubTheme { Surface {
                Column(Modifier.verticalScroll(rememberScrollState()).padding(22.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp)) {
                    Text(agent.displayName, style = type.titleLarge)
                    AgentEditor(agent, data) { changes.add(it.body) }
                }
            } }
        }
        compose.onNodeWithText("Local scheduling").assertIsDisplayed()
        System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
            val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(image))
            File(dir, "configure-agent.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
        } }
        compose.onNodeWithText("Model").assertDoesNotExist()
        compose.onNodeWithText("Model and resources").assertDoesNotExist()
        compose.onNodeWithText("gufo_custom", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Gufo", substring = true).assertDoesNotExist()
        val order = listOf("Work", "Pause", "Delegate a task", "Schedule", "Manage schedules", "Automatic check-ins",
            "Resources", "Local scheduling", "Usage and access", "Workspace and permissions",
            "Pause or stop work", "Pause with supervised agents", "Stop agent")
        val positions = order.map { compose.onNodeWithText(it).fetchSemanticsNode().positionInRoot.y }
        assertTrue(positions.zipWithNext().all { (a, b) -> a < b })
        fun tap(label: String) { compose.onNodeWithText(label).performScrollTo().performClick() }
        tap("Manage schedules")
        tap("Pause schedule")
        tap("Pause with supervised agents")
        tap("Stop agent")
        compose.runOnIdle {
            assertEquals(listOf("pause_schedule", "pause", "stop"), changes.map { it.getString("action") })
            assertEquals("daily", changes.first().getString("schedule"))
            assertTrue(changes[1].getBoolean("children"))
        }
    }
}
