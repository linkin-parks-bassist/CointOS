package org.cointos.hub

import android.content.ComponentName
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import java.util.Collections
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CoroutineScope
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

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
class ApprovalTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }

    @get:Rule val compose = createComposeRule()

    private fun hub(scope: CoroutineScope) = Hub(Server.restore(null, false), scope,
        rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })

    private fun assertNoExpiryBanner() {
        for (text in listOf("Expired", "Dismiss", "already answered", "Request expired",
            "Decision unconfirmed", "Approved by", "Denied by")) {
            val nodes = compose.onAllNodesWithText(text, substring = true, ignoreCase = true)
                .fetchSemanticsNodes()
            assertTrue("Unexpected banner text '$text': $nodes", nodes.isEmpty())
        }
    }

    @Test fun expiredRequestDisappearsWithoutBanner() {
        val scope = MainScope()
        val hub = hub(scope)
        val routes = Collections.synchronizedList(mutableListOf<String>())
        val calls = AtomicInteger()
        try {
            compose.setContent {
                ApprovalLine(hub, pollRequest = { route ->
                    routes += route
                    if (calls.getAndIncrement() == 0) """[{"id":"a","text":"Check uid"}]""" else "[]"
                }, pollIntervalMs = 100)
            }
            compose.waitUntil(5_000) {
                compose.onAllNodesWithText("Review root access (1)").fetchSemanticsNodes().isNotEmpty()
            }
            compose.waitUntil(5_000) {
                compose.onAllNodesWithText("Review root access", substring = true)
                    .fetchSemanticsNodes().isEmpty()
            }
            compose.waitForIdle()
            assertNoExpiryBanner()
            assertTrue(routes.isNotEmpty())
            assertTrue(routes.all { it == "authenticate" })
        } finally {
            hub.close()
            scope.cancel()
        }
    }

    @Test fun answeredRequestDisappearsWithoutBanner() {
        val scope = MainScope()
        val hub = hub(scope)
        val decided = AtomicBoolean()
        val decisions = Collections.synchronizedList(mutableListOf<Pair<String, JSONObject>>())
        try {
            compose.setContent {
                ApprovalLine(hub, pollRequest = { route ->
                    assertEquals("authenticate", route)
                    if (decided.get()) "[]" else """[{"id":"a","text":"Check uid"}]"""
                }, decisionRequest = { route, body ->
                    decisions += route to body
                    decided.set(true)
                    """{"result":"Expired or already answered"}"""
                }, pollIntervalMs = 25)
            }
            compose.waitUntil(5_000) {
                compose.onAllNodesWithText("Review root access (1)").fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText("Review root access (1)").performClick()
            compose.waitForIdle()
            compose.onNodeWithText("Approve").performClick()
            compose.waitUntil(5_000) {
                compose.onAllNodesWithText("Approve").fetchSemanticsNodes().isEmpty() &&
                    compose.onAllNodesWithText("Review root access", substring = true)
                        .fetchSemanticsNodes().isEmpty()
            }
            compose.waitForIdle()
            assertNoExpiryBanner()
            assertEquals(1, decisions.size)
            assertEquals("authenticate", decisions.single().first)
            assertEquals("a", decisions.single().second.getString("id"))
            assertTrue(decisions.single().second.getBoolean("approve"))
        } finally {
            hub.close()
            scope.cancel()
        }
    }

    @Test fun unsupported404HidesNoticeAndStopsPolling() {
        val scope = MainScope()
        val hub = hub(scope)
        val calls = AtomicInteger()
        try {
            compose.setContent {
                ApprovalLine(hub, pollRequest = {
                    calls.incrementAndGet()
                    throw HttpFailure(404)
                }, pollIntervalMs = 25)
            }
            compose.waitUntil(5_000) { calls.get() >= 1 }
            compose.mainClock.advanceTimeBy(150)
            compose.waitForIdle()
            assertEquals(1, calls.get())
            assertTrue(
                compose.onAllNodesWithText("sudo reviews", substring = true, ignoreCase = true)
                    .fetchSemanticsNodes().isEmpty()
            )
        } finally {
            hub.close()
            scope.cancel()
        }
    }

    @Test fun non404ErrorNoticeCanBeDismissed() {
        val scope = MainScope()
        val hub = hub(scope)
        try {
            compose.setContent {
                ApprovalLine(hub, pollRequest = {
                    throw HttpFailure(403)
                }, pollIntervalMs = 500)
            }
            compose.waitUntil(5_000) {
                compose.onAllNodesWithText("sudo reviews", substring = true, ignoreCase = true)
                    .fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithContentDescription("Dismiss notice").performClick()
            compose.waitForIdle()
            assertTrue(
                compose.onAllNodesWithText("sudo reviews", substring = true, ignoreCase = true)
                    .fetchSemanticsNodes().isEmpty()
            )
        } finally {
            hub.close()
            scope.cancel()
        }
    }
}
