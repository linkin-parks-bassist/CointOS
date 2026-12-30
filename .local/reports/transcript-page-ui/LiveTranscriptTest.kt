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
import java.util.concurrent.atomic.AtomicReference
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
class LiveTranscriptTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun liveTranscript() {
        val address = System.getenv("HUB_LIVE_JOB") ?: error("provide job")
        val scope = MainScope()
        val hub = Hub(Server.restore(null, false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val last = AtomicReference(0 to "")
        val report = File(requireNotNull(System.getenv("HUB_LIVE_LOG")))
        try {
            compose.setContent {
                Transcript(hub, address, 0) { route ->
                    val json = try { hub.request { hub.server.request(route) } } catch(e: Exception) {
                        report.appendText("failed: ${e.javaClass.simpleName} ${e.cause?.javaClass?.simpleName}\n")
                        throw e
                    }
                    val page = org.json.JSONObject(json)
                    val rows = page.getJSONArray("rows")
                    val row = rows.getJSONObject(rows.length()-1)
                    if (row.getString("label") == "text") last.set(page.getInt("total") to row.getString("text"))
                    if (!report.exists()) report.writeText("connected: ${page.getInt("total")} turns\n")
                    page
                }
            }
            var seen = 0 to ""
            var growth = 0
            compose.waitUntil(75000) {
                compose.mainClock.advanceTimeBy(100)
                val current = last.get()
                if (current != seen && current.second.isNotEmpty() && compose.onAllNodesWithText(current.second).fetchSemanticsNodes().isNotEmpty()) {
                    if (current.first == seen.first && current.second.startsWith(seen.second) && current.second.length > seen.second.length) growth++
                    report.appendText("${java.time.Instant.now()} paired turns ${current.first}, Compose matched ${current.second.length} chars, growth $growth\n")
                    seen = current
                }
                growth >= 2 || (report.exists() && report.readText().contains("failed:"))
            }
            assertTrue(growth >= 2)
        } finally { scope.cancel() }
    }
}
