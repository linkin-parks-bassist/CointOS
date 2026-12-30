package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.test.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class OutageScreenTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()
    private val banner = "Connection down. Retrying…"
    private lateinit var view: View

    private fun checkFrame(name: String, count: Int) {
        compose.waitForIdle()
        compose.onAllNodesWithText(banner).assertCountEquals(count)
        for (text in listOf("sudo reviews", "unavailable", "unconfirmed", "stale", "Diagnose", "Retry")) {
            compose.onAllNodesWithText(text, substring = text != "Retry").assertCountEquals(0)
        }
        compose.onNodeWithText("See you at noon.").assertIsDisplayed()
        System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
            val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(bitmap))
            File(dir, "connection-$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        } }
    }

    @Test fun reviewsSendStreamAndSnapshotsShareTheScreenNotice() {
        val clock = TestCoroutineScheduler()
        val scope = CoroutineScope(SupervisorJob() + StandardTestDispatcher(clock))
        val offline = AtomicBoolean(true)
        val polls = AtomicInteger()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { if (offline.get()) throw HttpFailure(502) else listOf(agent) },
            summarySource = { if (offline.get()) throw HttpFailure(503) else Overview(emptyMap(), emptyList()) },
            liveSource = { _, _ -> flow {
                if (offline.get()) throw java.net.ConnectException()
                awaitCancellation()
            } })
        try {
            hub.select(agent, chat = true)
            hub.messages = listOf(Message("1", "atlas", "user", "See you at noon.", 60000, false))
            hub.drafts[agent.id] = "Sounds good."
            hub.send(agent.id, { error("unexpected upload") }) { throw HttpFailure(502) }
            clock.runCurrent()
            compose.setContent {
                view = LocalView.current
                HubTheme {
                    Screen(hub, {}, false, reviews = {
                        ApprovalLine(hub, pollRequest = {
                            polls.incrementAndGet()
                            if (offline.get()) throw HttpFailure(502) else "[]"
                        }, pollIntervalMs = 100)
                    }) {}
                }
            }
            compose.waitUntil(5000) {
                clock.runCurrent()
                polls.get() > 0 && hub.retrying(agent.id) && hub.connection.offline
            }
            clock.advanceTimeBy(19_999)
            checkFrame("quiet", 0)
            clock.advanceTimeBy(1)
            clock.runCurrent()
            checkFrame("down", 1)
            offline.set(false)
            compose.waitUntil(5000) { !hub.connection.offline }
            clock.advanceTimeBy(25_000)
            checkFrame("recovered", 0)
            assertTrue(hub.retrying(agent.id))
            assertTrue(hub.sendErrors.isEmpty())
        } finally { scope.cancel() }
    }

    @Test fun badPayloadIsReportedOnceWithoutConnectivityActions() {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(Server.restore(null, false), scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        try {
            hub.drafts[agent.id] = "hello"
            hub.send(agent.id, { error("unexpected upload") }) { throw HttpFailure(400) }
            compose.setContent { HubTheme { Column { OutageBanner(hub); Conversation(hub, agent, true) } } }
            compose.waitUntil(5000) { hub.sendErrors.isNotEmpty() }
            compose.onAllNodesWithText("The server rejected the request (HTTP 400).").assertCountEquals(1)
            for (text in listOf(banner, "unconfirmed", "Diagnose", "Retry"))
                compose.onAllNodesWithText(text, substring = true).assertCountEquals(0)
            assertFalse(hub.connection.offline)
        } finally { scope.cancel() }
    }
}
