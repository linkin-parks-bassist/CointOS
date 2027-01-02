package org.cointos.hub

import android.content.ComponentName
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.*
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

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
class OverviewControlsTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun localAndHostedModelsUseOneLabelFormat() {
        for (locality in listOf("hosted", "local")) {
            val phase = Phase("running", null, locality = locality, modelLabel = "Example-Halogen")
            assertEquals("Example · Halogen", phase.modelDescription())
            assertEquals("Example", phase.copy(modelLabel = "Example").modelDescription())
        }
    }

    @Test fun controlsUsePairedRequestsAndOnlyConfirmedDeletionExits() {
        val scope = MainScope()
        val agent = Agent("test+agent", null, "Planner", "active", false)
        val child = Agent("child", agent.id, "Helper", "active", false)
        val other = agent.copy(id = "other", title = "Other")
        val roster = AtomicReference(listOf(agent, child, other))
        val phase = AtomicReference("benched")
        val calls = CopyOnWriteArrayList<JSONObject>()
        val summary = Overview(mapOf(agent.id to Phase("running", null, locality = "local", modelLabel = "Sample-Halogen")), emptyList())
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope, rosterSource = { roster.get() },
            summarySource = { summary }, paired = { _, route, body ->
                when (route) {
                    "status?to=test%2Bagent" -> """{"phase":"${phase.get()}","on_engine":false}"""
                    "settings?to=test%2Bagent" -> if (body == null) """{"persistent":true,"station":"office"}""" else {
                        calls.add(JSONObject(body.toString()))
                        if (calls.size == 1) throw HttpFailure(503)
                        if (body.getString("action") == "wipe") {
                            roster.set(listOf(other))
                            if (calls.size < 7) throw HttpFailure(503)
                        }
                        """{"accepted":true}"""
                    }
                    else -> error(route)
                }
            }, liveSource = { _, _ -> flow { awaitCancellation() } })
        try {
            hub.select(agent)
            hub.openOverview()
            hub.drafts[child.id] = "old draft"
            hub.drafts[other.id] = "keep"
            compose.setContent { HubTheme { hub.selected?.let { AgentPage(hub, it) } ?: androidx.compose.material3.Text("Home") } }
            fun awaitText(text: String) = compose.waitUntil(5000) {
                compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
            }
            awaitText("State: Benched")
            phase.set("running")
            awaitText("State: Running")
            compose.onNodeWithText("Sample · Halogen").assertIsDisplayed()
            compose.onNodeWithText("Delete").assertDoesNotExist()
            for (label in listOf("Resume", "Pause", "Stop")) {
                compose.onNodeWithContentDescription(label).performClick()
                awaitText("$label request accepted.")
            }
            compose.onNodeWithText("Configure").performScrollTo().performClick()
            awaitText("Delete")
            compose.onNodeWithText("Delete").performScrollTo().performClick()
            compose.onNodeWithText("dependent jobs", substring = true).assertIsDisplayed()
            compose.onNodeWithText("Cancel").performClick()
            assertEquals(4, calls.size)
            compose.onNodeWithText("Delete").performClick()
            compose.onNodeWithText("Delete permanently").performClick()
            awaitText("Retry deletion")
            assertNotNull(hub.selected)
            compose.onNodeWithText("Retry deletion").performScrollTo().performClick()
            awaitText("Home")
            assertNull(hub.selected)
            assertEquals(listOf("resume", "resume", "pause", "stop", "wipe", "wipe", "wipe"), calls.map { it.getString("action") })
            assertEquals(calls[0].getString("id"), calls[1].getString("id"))
            assertEquals(1, calls.takeLast(3).map { it.getString("id") }.toSet().size)
            assertEquals(4, calls.map { it.getString("id") }.toSet().size)
            assertEquals(setOf(other.id), hub.index.keys)
            assertEquals(mapOf(other.id to "keep"), hub.drafts.toMap())
        } finally { scope.cancel() }
    }
}
