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

private val sampleExecuteCode =
    "const status = await tools.shell({command: \"git status -s\"});\nreturn { ok: true, status };"

private val sampleFailedCode =
    "return await tools.cointos.send_message({to: badVar, text: \"ping\"});"

private fun colourPassTranscriptPage(): JSONObject = JSONObject(
    """{"format":"cointos.transcript.v1","execution":"exec-colour","cursor":0,"total":5,"messages":[
        {"role":"user","timestamp":"2026-12-30 14:50:40Z","parts":[
            {"kind":"text","text":"Check the repository status and report back."}]},
        {"role":"assistant","timestamp":"2026-12-30 14:50:47Z","parts":[
            {"kind":"tool-call","name":"execute","status":"completed","text":${JSONObject.quote(JSONObject().put("code", sampleExecuteCode).toString(2))}},
            {"kind":"tool-output","display":["{\"ok\": true, \"status\": \"clean\"}"]}]},
        {"role":"assistant","timestamp":"2026-12-30 14:50:53Z","parts":[
            {"kind":"tool-call","name":"execute","status":"error","text":${JSONObject.quote(JSONObject().put("code", sampleFailedCode).toString(2))}},
            {"kind":"error","text":"ReferenceError: badVar is not defined"}]},
        {"role":"assistant","timestamp":"2026-12-30 14:51:00Z","parts":[
            {"kind":"reasoning","text":"Summarize findings for David."},
            {"kind":"tool-call","name":"read","status":"completed","text":"{\"path\": \"README.md\"}"},
            {"kind":"tool-output","display":["All checks green."]},
            {"kind":"text","text":"Asked and recorded: the maintainer is healthy and `git status` is clean."}]}]}"""
)

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TranscriptColourAndExpandTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun runningMarkIsReplacedByAStaticOutcome() {
        val status = androidx.compose.runtime.mutableStateOf("running")
        compose.setContent { ToolMark(status.value, status.value == "failed") }
        compose.onNodeWithContentDescription("Running").assertIsDisplayed()
        compose.onNodeWithText("⟳").assertIsDisplayed()
        compose.onNodeWithText("running").assertDoesNotExist()
        compose.runOnIdle { status.value = "completed" }
        compose.onNodeWithContentDescription("Running").assertDoesNotExist()
        compose.onNodeWithContentDescription("Completed").assertIsDisplayed()
        compose.onNodeWithText("✓").assertIsDisplayed()
        compose.runOnIdle { status.value = "failed" }
        compose.onNodeWithContentDescription("Failed").assertIsDisplayed()
        compose.onNodeWithText("✗").assertIsDisplayed()
        compose.runOnIdle { status.value = "cancelled" }
        compose.onNodeWithText("· stopped").assertIsDisplayed()
        compose.runOnIdle { status.value = "" }
        compose.onNodeWithText("·").assertIsDisplayed()
    }

    @Test fun toolOnlyTurnsOmitAssistantHeaderAndExecuteUnpacksCode() {
        val blocks = transcriptBlocks(colourPassTranscriptPage(), 0)
        val collapsed = visibleLines(blocks)
        assertEquals(listOf("Summarize findings for David."), collapsed.filter { it.kind == TuiKind.Thinking }.map { it.text })
        assertEquals(listOf("{\"ok\": true, \"status\": \"clean\"}", "ReferenceError: badVar is not defined", "All checks green."),
            collapsed.filter { it.kind == TuiKind.Tool }.map { it.preview })

        val execCompleted = collapsed.first { it.kind == TuiKind.Tool && it.text.startsWith("execute") && !it.failed }
        val execFailed = collapsed.first { it.kind == TuiKind.Tool && it.text.startsWith("execute") && it.failed }
        assertEquals("completed", execCompleted.status)
        assertEquals("error", execFailed.status)

        val expanded = visibleLines(blocks, setOf(execCompleted.key))
        val codeLine = expanded.single { it.code }
        assertEquals(sampleExecuteCode, codeLine.text)
        assertFalse(codeLine.text.contains("\\n"))
    }

    @Test fun toolOnlyTurnsAndExpandedExecuteRenderInLightMode() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val page = colourPassTranscriptPage()
        lateinit var view: View
        fun capture(name: String) {
            compose.waitForIdle()
            System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                compose.runOnIdle {
                    File(dir).mkdirs()
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                }
            }
        }
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme { Transcript(hub, "sample", 0) { page } }
            }
            compose.waitForIdle()
            // Tool-only turns must NOT render their empty assistant headers.
            compose.onNodeWithText("14:50:47Z", substring = true).assertDoesNotExist()
            compose.onNodeWithText("14:50:53Z", substring = true).assertDoesNotExist()
            compose.onNodeWithText("you").assertIsDisplayed()
            compose.onNodeWithText("14:51:00Z", substring = true).assertDoesNotExist()
            compose.onNodeWithText("assistant").assertDoesNotExist()
            compose.onNodeWithText("Asked and recorded", substring = true).assertIsDisplayed()
            capture("transcript-tool-only-collapsed-light")
            compose.onNodeWithText("Summarize findings for David.").performClick()
            compose.onNodeWithText("Summarize findings for David.").assertDoesNotExist()
            compose.onNodeWithText("Thought").performClick()
            compose.onNodeWithText("Summarize findings for David.").assertIsDisplayed()

            // Expanding the execute row reveals the actual unescaped JavaScript program & embedded shell command.
            compose.onNodeWithText("git status -s", substring = true).performClick()
            compose.waitForIdle()
            compose.onNodeWithText(sampleExecuteCode).assertIsDisplayed()
            compose.onNodeWithText("\"status\": \"clean\"", substring = true).assertIsDisplayed()

            // Expanding the failed execute row reveals the error result.
            compose.onNodeWithText("badVar", substring = true).performClick()
            compose.waitForIdle()
            compose.onNodeWithText("ReferenceError: badVar is not defined").assertIsDisplayed()
            capture("transcript-execute-expanded-light")
        } finally { scope.cancel() }
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-night-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TranscriptColourDarkModeTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun colourPassAndExpandedExecuteRenderInDarkMode() {
        val scope = MainScope()
        val hub = Hub(Server.restore("https://fixture.invalid", false), scope,
            rosterSource = { emptyList() }, summarySource = { Overview(emptyMap(), emptyList()) })
        val page = colourPassTranscriptPage()
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme { Transcript(hub, "sample", 0) { page } }
            }
            compose.waitForIdle()
            compose.onNodeWithText("14:50:47Z", substring = true).assertDoesNotExist()
            compose.onNodeWithText("14:51:00Z", substring = true).assertDoesNotExist()
            compose.onNodeWithText("git status -s", substring = true).performClick()
            compose.waitForIdle()
            compose.onNodeWithText(sampleExecuteCode).assertIsDisplayed()
            compose.onNodeWithText("badVar", substring = true).performClick()
            compose.waitForIdle()
            compose.onNodeWithText("ReferenceError: badVar is not defined").assertIsDisplayed()
            System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                compose.runOnIdle {
                    File(dir).mkdirs()
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "transcript-colour-dark.png").outputStream().use {
                        image.compress(Bitmap.CompressFormat.PNG, 100, it)
                    }
                }
            }
        } finally { scope.cancel() }
    }
}
