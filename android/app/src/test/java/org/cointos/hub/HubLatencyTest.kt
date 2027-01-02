package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.flow
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.json.*
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class HubLatencyTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()
    private val agent = Agent("planner", null, "Planner", "active", false, "Plan a workshop")
    private val scope = MainScope()
    private val server = Server.restore("https://fixture.invalid", false)
    private val hub = Hub(server, scope, rosterSource = { listOf(agent) },
        summarySource = { Overview(emptyMap(), emptyList()) },
        // Only count navigation traffic; the visible Overview also polls scheduler state.
        paired = { endpoint, route, body ->
            if (route == "status?to=planner" && body == null) """{"phase":"idle","on_engine":false}"""
            else endpoint.request(route, body)
        }, liveSource = { _, _ -> flow { awaitCancellation() } })
    private val calls = AtomicInteger()
    private lateinit var view: View
    private val canvas by lazy { Canvas(Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)) }
    private val baseline = System.getenv("HUB_LATENCY_BASELINE") == "1"
    private val data = JSONObject("""{"persistent":true,"station":"office","models":[]}""")
        .put("delegation", JSONArray(List(96) { "test/model-$it" }))

    // Substitute the fixture client's transport only. Both paired HTTP legs still run on IO.
    private fun respond(response: (Int) -> String) {
        beginForeground()
        val field = OkHttpClient::class.java.getDeclaredField("interceptors").apply { isAccessible = true }
        field.set(server.http, listOf(Interceptor { chain ->
            val n = calls.incrementAndGet()
            val request = chain.request()
            val wire = Buffer()
            if (request.method == "GET") wire.write(ByteArray(64)) else {
                val body = Buffer()
                request.body!!.writeTo(body)
                val aad = "reply".toByteArray() + body.readByteArray(32) + body.apply { skip(4) }.readByteArray(12)
                val key = SecretKeySpec(ByteArray(32), "AES")
                wire.seal(key, aad, 0, Buffer().writeInt(200).readByteArray())
                wire.seal(key, aad, 1, response(n / 2).toByteArray())
                wire.seal(key, aad, 2, byteArrayOf())
            }
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body(wire.readByteArray().toResponseBody()).build()
        }))
    }

    @After fun close() { scope.cancel(); beginForeground() }

    private fun mount(content: @Composable () -> Unit) {
        compose.setContent { view = LocalView.current; HubTheme { content() } }
        compose.runOnIdle { view.draw(canvas) }
    }

    private fun measure(name: String, cycle: Int, action: () -> Unit) {
        compose.waitForIdle()
        val start = System.nanoTime()
        action()
        compose.runOnIdle { view.draw(canvas) }
        println("TIMING $name $cycle ${System.nanoTime() - start}")
    }

    @Test fun overviewToChat() {
        respond { """{"execution":"test","rows":[],"before":0}""" }
        hub.select(agent)
        hub.openOverview()
        hub.messages = List(50) { Message("m$it", agent.id, "user", "Agenda $it" + " detail".repeat(it % 2 * 30), 0, false) }
        mount { AgentPage(hub, agent) }
        // The page warms the transcript as soon as it mounts, before any tab switch.
        compose.waitUntil(5000) { calls.get() >= 2 }
        val warm = calls.get()
        repeat(18) { i ->
            val before = calls.get()
            measure("chat", i) { compose.onNodeWithText("Chat").performClick() }
            compose.onNodeWithContentDescription("Message").assertIsDisplayed()
            assertEquals(Section.Chat, hub.section)
            assertEquals(if (baseline) 2 else 0, calls.get() - before)
            compose.onNode(hasText("Planner") and hasClickAction()).performClick()
            compose.waitForIdle()
            if (!baseline) assertEquals(warm, calls.get())
        }
    }

    @Test fun repeatManage() {
        respond { n ->
            Thread.sleep(200)
            data.put("models_unavailable", n % 2 == 0).toString()
        }
        var open by mutableStateOf(false)
        mount {
            Button({ open = true }) { Text("Configure") }
            if (open) ControlSheet(hub, agent) { open = false }
        }
        val delegate = compose.onAllNodesWithText("Delegate a task")
        val unavailable = compose.onAllNodesWithText("Task delegation choices are temporarily unavailable.")
        repeat(9) { i ->
            measure("manage", i) {
                compose.onNodeWithText("Configure").performClick()
                compose.waitUntil(5000) { delegate.fetchSemanticsNodes().isNotEmpty() }
            }
            compose.onNodeWithText("Delegate a task").assertIsDisplayed()
            if (!baseline && i > 0) println("REFRESH $i " +
                compose.onAllNodesWithText("Syncing settings…").fetchSemanticsNodes().size)
            compose.waitUntil(5000) { unavailable.fetchSemanticsNodes().size == i % 2 }
            assertEquals(2 * (i + 1), calls.get())
            compose.runOnIdle { open = false }
            compose.waitForIdle()
        }
    }

    @Test fun refreshKeepsEditsWhileTheResponseIsInFlight() {
        val release = java.util.concurrent.CountDownLatch(1)
        respond { n ->
            if (n == 2) check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
            data.put("models_unavailable", n == 2).toString()
        }
        var selected by mutableStateOf<Agent?>(agent)
        val delegate = compose.onNodeWithText("Delegate a task")
        mount { selected?.let { ControlSheet(hub, it) { selected = null } } }
        compose.waitUntil(5000) { compose.onAllNodesWithText("Delegate a task").fetchSemanticsNodes().isNotEmpty() }
        compose.runOnIdle { selected = null }
        compose.waitForIdle()
        compose.runOnIdle { selected = agent }
        try {
            compose.onNodeWithText("Syncing settings…").assertExists()
            delegate.performClick()
            compose.onNodeWithText("What should the new agent do?").performTextInput("Unsaved agenda")
        } finally { release.countDown() }
        compose.waitUntil(5000) {
            compose.onAllNodesWithText("Task delegation choices are temporarily unavailable.").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Unsaved agenda").assertExists()
        compose.onNodeWithText("Syncing settings…").assertDoesNotExist()
        assertEquals(4, calls.get())
    }

    @Test fun modelChoices() {
        var chosen: Change? = null
        mount { Column(Modifier.verticalScroll(rememberScrollState())) { AgentEditor(agent, data) { chosen = it } } }
        compose.onNodeWithText("Delegate a task").performClick()
        compose.onNodeWithText("What should the new agent do?").performTextInput("Review agenda")
        val model = compose.onNodeWithText("Choose a model for this task")
        val last = compose.onNodeWithText("Model 95 · Test")
        repeat(18) { i ->
            model.performScrollTo()
            measure("models", i) { model.performClick() }
            val count = compose.onAllNodesWithText(" · Test", substring = true).fetchSemanticsNodes().size
            println("ROWS $i $count")
            if (baseline) assertEquals(96, count) else {
                assertTrue(count in 1..10)
                last.assertDoesNotExist()
            }
            if (i < 17) model.performClick()
            compose.waitForIdle()
        }
        if (!baseline) compose.onNode(hasScrollToIndexAction()).performScrollToIndex(95)
        last.performScrollTo().performClick()
        compose.onNodeWithText("Model: Model 95").assertExists()
        compose.onNodeWithText("Find a model or provider").performTextInput("Model 71")
        compose.onNodeWithText("Model 71 · Test").performScrollTo().performClick()
        compose.onNodeWithText("Start an ephemeral agent").performScrollTo().performClick()
        assertEquals("test/model-71", chosen!!.body.getString("model"))
        assertEquals("Review agenda", chosen.body.getString("task"))
    }
}
