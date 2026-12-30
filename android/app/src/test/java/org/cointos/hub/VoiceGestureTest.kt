package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Box
import androidx.compose.material3.*
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.Alignment
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import org.junit.Assert.*
import org.junit.Rule
import org.junit.rules.TemporaryFolder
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
class VoiceGestureTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()
    private lateinit var view: View
    @get:Rule val cache = TemporaryFolder()

    private fun frame(name: String) {
        val dir = System.getenv("HUB_MOTION_FRAMES") ?: return
        compose.runOnIdle {
            val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(bitmap))
            File(dir, "voice-$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
    }

    @Test fun micTravelControlsTheRecordingAndLockedActions() {
        val scope = MainScope()
        val hub = Hub(Server.restore(null, false), scope)
        val sent = mutableListOf<String>()
        val voice = Dictation(scope, cache.root, { _, _ -> }, { "speech" }, { true }, { fail(it) }) { sent.add(it) }
        try {
            hub.drafts["a"] = "Draft"
            compose.setContent {
                view = LocalView.current
                HubTheme {
                    Surface { Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) {
                        Composer(hub, "a", dictation = voice) { fail("Manual send") }
                    } }
                }
            }
            val mic = compose.onNodeWithTag("Composer mic")
            mic.performTouchInput { down(center) }
            compose.onNodeWithText("Release to send", substring = true).assertDoesNotExist()
            compose.onNodeWithContentDescription("Recording").assertIsDisplayed()
            frame("hold")
            mic.performTouchInput { moveBy(Offset(-12f, -10f)) }
            compose.runOnIdle { assertEquals(HoldPhase.Recording, voice.phase) }
            frame("drag")
            mic.performTouchInput { moveBy(Offset(0f, -190f)); up() }
            compose.onNodeWithText("Tap the mic to stop").assertDoesNotExist()
            compose.onNodeWithContentDescription("Stop and send").assertIsDisplayed()
            frame("locked")
            compose.runOnIdle { assertTrue(sent.isEmpty()) }
            mic.performClick()
            compose.runOnIdle { assertEquals(listOf("speech"), sent) }
            mic.performTouchInput { down(center); moveBy(Offset(-150f, 0f)) }
            compose.runOnIdle { assertEquals(HoldPhase.Discarded, voice.phase) }
            compose.onNodeWithText("Recording discarded").assertDoesNotExist()
            compose.onNodeWithContentDescription("Voice message").assertIsDisplayed()
            frame("cancel")
            mic.performTouchInput { moveBy(Offset(150f, 0f)); up() }
            compose.runOnIdle { assertEquals(HoldPhase.Idle, voice.phase) }
            mic.performTouchInput { down(center); up() }
            compose.runOnIdle {
                assertEquals(listOf("speech", "speech"), sent)
                assertEquals(HoldPhase.Idle, voice.phase)
            }
        } finally {
            voice.cancel()
            hub.close()
            scope.cancel()
        }
    }
}
