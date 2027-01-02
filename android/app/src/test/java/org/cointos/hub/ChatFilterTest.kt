package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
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
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ChatFilterTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }

    @get:Rule val compose = createComposeRule()

    private fun capture(view: View, name: String) {
        compose.waitForIdle()
        System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
            compose.runOnIdle {
                val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(bitmap))
                File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
            }
        }
    }

    @Test fun chatTabHidesAgentToAgentTrafficWhileKeepingUserConversation() {
        val scope = MainScope()
        val agent = Agent("coin", null, "Coin", "active", false)
        val worker = Agent("worker", "coin", "Worker", "active", false)
        val hub = Hub(
            Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { listOf(agent, worker) },
            summarySource = { Overview(emptyMap(), emptyList()) }
        )
        lateinit var view: View
        try {
            hub.select(agent, chat = true)
            hub.messages = listOf(
                Message("u1", "mailbox:dashboard-chat", agent.id, "Can you check the build status?", 1_000L, true, seq = 1),
                Message("a1", agent.id, worker.id, "INTER-AGENT: run the build audit now", 2_000L, false, seq = 2),
                Message("a2", worker.id, agent.id, "INTER-AGENT: audit finished cleanly", 3_000L, false, seq = 3),
                Message("u2", agent.id, "mailbox:dashboard-chat", "The build is green.", 4_000L, false, seq = 4),
                Message("a3", "peer", agent.id, "INTER-AGENT: unrelated peer ping", 5_000L, false, seq = 5),
                Message("u3", agent.id, "user", "Also posted to Telegram.", 6_000L, false, seq = 6),
                Message("u4", "event_successor", "mailbox:dashboard-chat", "Follow-up after rollover.", 7_000L, false, seq = 7),
            )
            compose.setContent {
                view = LocalView.current
                HubTheme { Conversation(hub, agent, timestamps = true) }
            }
            compose.waitForIdle()
            compose.onNodeWithText("Can you check the build status?").assertIsDisplayed()
            compose.onNodeWithText("The build is green.").assertIsDisplayed()
            compose.onNodeWithText("Also posted to Telegram.").assertIsDisplayed()
            compose.onNodeWithText("Follow-up after rollover.").assertIsDisplayed()
            compose.onNodeWithText("INTER-AGENT", substring = true).assertDoesNotExist()
            capture(view, "chat-mixed-user-only")
        } finally {
            scope.cancel()
        }
    }

    @Test fun chatTabWithOnlyInterAgentTrafficShowsEmptyState() {
        val scope = MainScope()
        val worker = Agent("worker", "coin", "Worker", "active", false)
        val hub = Hub(
            Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { listOf(worker) },
            summarySource = { Overview(emptyMap(), emptyList()) }
        )
        lateinit var view: View
        try {
            hub.select(worker, chat = true)
            hub.messages = listOf(
                Message("a1", "coin", worker.id, "INTER-AGENT: investigate the cache", 1_000L, false, seq = 1),
                Message("a2", worker.id, "coin", "INTER-AGENT: cache looks healthy", 2_000L, false, seq = 2),
                Message("a3", "peer", worker.id, "INTER-AGENT: handoff complete", 3_000L, false, seq = 3),
            )
            compose.setContent {
                view = LocalView.current
                HubTheme { Conversation(hub, worker, timestamps = true) }
            }
            compose.waitForIdle()
            compose.onNodeWithText("No messages").assertIsDisplayed()
            compose.onNodeWithText("INTER-AGENT", substring = true).assertDoesNotExist()
            capture(view, "chat-agent-only-empty")
        } finally {
            scope.cancel()
        }
    }

    @Test fun transcriptViewStillShowsInterAgentTraffic() {
        val scope = MainScope()
        val hub = Hub(
            Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) }
        )
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme {
                    Transcript(hub, "worker", 0) { route ->
                        check(route.contains("&full=1"))
                        JSONObject("""{"format":"cointos.transcript.v1","execution":"exec-w","cursor":0,"total":2,"messages":[
                            {"role":"user","timestamp":"01:46 UTC","parts":[
                                {"kind":"text","text":"[#201 2026-12-31T01:46:00+11:00 agent.messages message.sent @coin] INTER-AGENT: investigate the cache"}
                            ]},
                            {"role":"assistant","timestamp":"01:47 UTC","parts":[
                                {"kind":"tool-call","name":"send_message","status":"completed","text":"{\"to\":\"coin\",\"text\":\"INTER-AGENT: cache looks healthy\"}"},
                                {"kind":"text","text":"Reported back to Coin."}
                            ]}
                        ]}""")
                    }
                }
            }
            compose.waitForIdle()
            compose.waitUntil(5000) {
                compose.mainClock.advanceTimeBy(100)
                compose.onAllNodesWithText("Reported back to Coin.").fetchSemanticsNodes().isNotEmpty()
            }
            compose.waitForIdle()
            compose.onNodeWithText("@coin  INTER-AGENT: investigate the cache").assertIsDisplayed()
            compose.onNodeWithText("message → coin", substring = true).performClick()
            compose.waitForIdle()
            compose.onNodeWithText("""{"to":"coin","text":"INTER-AGENT: cache looks healthy"}""").assertIsDisplayed()
            compose.onNodeWithText("Reported back to Coin.").assertIsDisplayed()
            capture(view, "transcript-shows-all")
        } finally {
            scope.cancel()
        }
    }
}
