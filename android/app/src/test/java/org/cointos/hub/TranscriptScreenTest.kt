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
import org.json.JSONObject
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
class TranscriptScreenTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun growingAssistantTail() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val answers = listOf("The train", "The train leaves at noon from platform six.",
            "The train leaves at noon from platform six. We can walk there from the hotel.")
        var reads = 0
        lateinit var view: View
        try {
            compose.mainClock.autoAdvance = false
            compose.setContent {
                view = LocalView.current
                HubTheme {
                    Transcript(hub, "sample", 0) {
                        val answer = answers[reads++.coerceAtMost(2)]
                        JSONObject("""{"execution":"e","before":0,"total":2,"rows":[
                            {"label":"user","text":"11:19"},{"label":"text","text":"When does the train leave?"},
                            {"label":"assistant","text":"11:20"},{"label":"text","text":"$answer"}]}""")
                    }
                }
            }
            var elapsed = 0L
            val changes = mutableListOf<Pair<Long, String>>()
            val samples = (448L..1472L step 16).mapNotNull { time ->
                compose.mainClock.advanceTimeBy(time - elapsed)
                elapsed = time
                val text = compose.onNodeWithText(answers.first(), substring = true)
                    .fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsProperties.Text].single().text
                if (changes.lastOrNull()?.second != text) changes.add(time to text)
                if ((time - 448) % 128 != 0L) return@mapNotNull null
                System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "tail-$time.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                } }
                text
            }
            System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                File(dir, "tail.tsv").writeText(changes.joinToString("\n") { (time, text) -> "$time\t$text" } + "\n")
            }
            org.junit.Assert.assertEquals(3, reads)
            org.junit.Assert.assertEquals(samples.size, samples.distinct().size)
            org.junit.Assert.assertEquals(answers.first(), samples.first())
            org.junit.Assert.assertEquals(answers.last(), samples.last())
            org.junit.Assert.assertTrue(samples.zipWithNext().all { (a, b) -> b.startsWith(a) })
        } finally { scope.cancel() }
    }

    @Test fun liveTurnMovesPreviousTailAcrossFrames() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val rows = org.json.JSONArray()
        fun turn(text: String) {
            rows.put(JSONObject().put("label", "assistant").put("text", "09:10"))
            rows.put(JSONObject().put("label", "text").put("text", text))
        }
        repeat(40) { turn("Turn $it") }
        try {
            compose.mainClock.autoAdvance = false
            compose.setContent {
                HubTheme { Transcript(hub, "sample", 0) {
                    JSONObject().put("execution", "e").put("before", 0)
                        .put("total", rows.length() / 2).put("rows", rows)
                } }
            }
            compose.mainClock.advanceTimeBy(448)
            compose.runOnIdle { turn("New arrival at the tail") }
            val positions = List(32) {
                compose.mainClock.advanceTimeBy(32)
                compose.onNodeWithText("Turn 39").fetchSemanticsNode().positionInRoot.y
            }
            check(positions.distinct().size >= 5 && positions.first() > positions.last()) { positions }
            compose.onNodeWithText("New arrival at the tail").assertIsDisplayed()
            compose.onNodeWithContentDescription("Jump to latest").assertDoesNotExist()
        } finally { scope.cancel() }
    }

    @Test fun eventsAndReturnToTail() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val rows = org.json.JSONArray()
        fun row(label: String, text: String) { rows.put(JSONObject().put("label", label).put("text", text)) }
        repeat(40) { row("assistant", "09:10"); row("text", "Earlier turn $it") }
        row("user", "09:12")
        row("text", "[#101 2026-12-30T09:12:27+00:00 agent.messages message.sent @reviewer] Ready for review.")
        row("user", "09:13")
        row("text", """[#102 2026-12-30T09:13:02+00:00 builds build.finished @runner] {"subject":"Dashboard","branch":"main","passed":42,"failed":0}""")
        row("user", "09:14")
        row("text", "[#103 2026-12-30T09:14:41+00:00 Job result @runtime] Review\n\nAll checks passed.")
        val page = JSONObject().put("execution", "e").put("before", 0).put("total", 43).put("rows", rows)
        lateinit var view: View
        fun capture(name: String) {
            System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(image))
                File(dir, "$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
            } }
        }
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme { Transcript(hub, "sample", 0) { page } }
            }
            compose.waitForIdle()
            capture("events")
            val jump = compose.onNodeWithContentDescription("Jump to latest")
            jump.assertDoesNotExist()
            compose.onNodeWithText("retained turns", substring = true).assertDoesNotExist()
            compose.onNodeWithText("build.finished").assertIsDisplayed()
            compose.onNodeWithText("subject: Dashboard", substring = true).assertIsDisplayed()
            compose.onNode(hasScrollToIndexAction()).performScrollToIndex(14)
            compose.waitForIdle()
            capture("history")
            compose.onNodeWithText("paused", substring = true).assertDoesNotExist()
            jump.assertIsDisplayed().performClick()
            compose.waitForIdle()
            jump.assertDoesNotExist()
            compose.onNodeWithText("All checks passed.", substring = true).assertIsDisplayed()
        } finally { scope.cancel() }
    }

    @Test fun compactTranscriptOpensFullCallAndRawRecord() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val answer = AtomicReference("The file contains 128 bytes.")
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme {
                    Transcript(hub, "sample", 0) { route ->
                        check(route.contains("&full=1"))
                        JSONObject(if (route.contains("before=1")) """{"execution":"e","before":0,"total":2,"rows":[{"label":"user","text":"then"},{"label":"text","text":"earlier"}]}"""
                        else """{"format":"cointos.transcript.v1","execution":"e","cursor":1,"total":6,"messages":[
                            {"role":"system","timestamp":"11:18 UTC","parts":[{"kind":"text","text":"idle"}]},
                            {"role":"user","timestamp":"11:19 UTC","parts":[{"kind":"text","text":"How big is the file?"}]},
                            {"role":"user","timestamp":"11:19 UTC","parts":[{"kind":"text","text":"[#150236 2026-12-31T00:51:27+11:00 agent.messages message.sent @event_d5927b17f519] The report is ready."}]},
                            {"role":"assistant","timestamp":"11:19 UTC","parts":[{"kind":"reasoning","text":""}]},
                            {"role":"assistant","timestamp":"11:20 UTC","parts":[
                            {"kind":"reasoning","text":"Check the file size."},
                            {"kind":"tool-call","name":"read","status":"completed","text":"{\"file_name\": \"notes.txt\"}"},
                            {"kind":"tool-output","text":"**128 bytes**"},{"kind":"error","text":"retry failed"},
                            {"kind":"text","text":"${answer.get()}"}]}]}""")
                    }
                }
            }
            fun waitFor(text: String) = compose.waitUntil(5000) {
                compose.mainClock.advanceTimeBy(100)
                compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
            }
            compose.waitForIdle()
            waitFor(answer.get())
            compose.onNodeWithText("Check the file size.").assertIsDisplayed()
            fun frame(name: String) {
                compose.waitForIdle()
                System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                } }
            }
            for (noise in listOf("11:19 UTC", "@event_", "#150236", "agent.messages", "OUTPUT"))
                compose.onNodeWithText(noise, substring = true).assertDoesNotExist()
            compose.onNodeWithText("idle").assertIsDisplayed()
            compose.onNodeWithText("The report is ready.").assertIsDisplayed()
            frame("compact")
            compose.onNodeWithText("read  notes.txt").performClick()
            compose.onNodeWithText("""{"file_name": "notes.txt"}""").assertIsDisplayed()
            compose.onNodeWithText("128 bytes").assertIsDisplayed()
            compose.onNodeWithText("retry failed").assertIsDisplayed()
            answer.set("The file contains 128 bytes. Verified.")
            waitFor(answer.get())
            compose.onNodeWithText("128 bytes").assertIsDisplayed()
            frame("expanded")
            for (removed in listOf("● Live", "History", "Record", "{ } Raw", "‹ Log"))
                compose.onNodeWithText(removed, substring = true).assertDoesNotExist()
            compose.onNodeWithText("Load earlier turns").performClick()
            compose.mainClock.advanceTimeBy(250)
            waitFor("earlier")
        } finally { scope.cancel() }
    }

    @Test fun terminalMarkdown() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val sample = """# Build report
## Checks
**All passed** with *one warning* in `app`.
- Validate inputs
  - Compare the XML
1. Build the app
2. Run the tests
```kotlin
val total = tests.size
println(total)
```
| Suite | Passed |
| --- | ---: |
| Hub | 42 |
| Channels | 18 |"""
        val page = JSONObject("""{"execution":"e","cursor":0,"messages":[{"role":"assistant","parts":[{"kind":"text","text":${JSONObject.quote(sample)}}]}]}""")
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme { Transcript(hub, "sample", 0) { page } }
            }
            compose.waitForIdle()
            for (label in listOf("Build report", "Checks", "All passed with one warning in app.", "• Compare", "val total", "Channels"))
                compose.onNodeWithText(label, substring = true).assertIsDisplayed()
            System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
                val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(image))
                File(dir, "markdown.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
            } }
        } finally { scope.cancel() }
    }

    @Test fun transcriptFlapsAndSustainedFailureNeverCreateALocalBanner() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val offline = java.util.concurrent.atomic.AtomicBoolean(false)
        val failures = java.util.concurrent.atomic.AtomicInteger()
        val successes = java.util.concurrent.atomic.AtomicInteger()
        val hint = java.io.IOException().connectionHint()
        try {
            compose.mainClock.autoAdvance = false
            compose.setContent {
                Transcript(hub, "sample", 0) {
                    if (offline.get()) {
                        failures.incrementAndGet()
                        throw java.io.IOException()
                    }
                    successes.incrementAndGet()
                    JSONObject("""{"execution":"e","before":0,"total":1,"rows":[{"label":"text","text":"Retained answer"}]}""")
                }
            }
            fun advance(ms: Long) = compose.mainClock.advanceTimeBy(ms)
            advance(250)
            compose.onNodeWithText("Retained answer").assertIsDisplayed()
            repeat(2) {
                offline.set(true)
                repeat(20) {
                    advance(96)
                    compose.onNodeWithText(hint).assertDoesNotExist()
                }
                offline.set(false)
                advance(750)
                compose.onNodeWithText(hint).assertDoesNotExist()
            }
            org.junit.Assert.assertTrue(failures.get() >= 6)
            offline.set(true)
            advance(2800)
            compose.onNodeWithText(hint).assertDoesNotExist()
            advance(1100)
            compose.onNodeWithText(hint).assertDoesNotExist()
            org.junit.Assert.assertTrue(hub.connection.offline)
            compose.onNodeWithText("Retained answer").assertIsDisplayed()
            val beforeRecovery = successes.get()
            offline.set(false)
            repeat(12) { if (successes.get() == beforeRecovery) advance(48) }
            org.junit.Assert.assertTrue(successes.get() > beforeRecovery)
            org.junit.Assert.assertFalse(hub.connection.offline)
            advance(400)
            compose.onNodeWithText(hint).assertDoesNotExist()
        } finally { scope.cancel() }
    }
}
