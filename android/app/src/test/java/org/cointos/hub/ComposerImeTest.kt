package org.cointos.hub

import android.content.ComponentName
import android.text.InputType
import android.view.View
import android.view.inputmethod.EditorInfo
import androidx.activity.ComponentActivity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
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

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class ComposerImeTest {
    init {
        // Register the Compose test host only in Robolectric, not in the shipped debug APK.
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }

    @get:Rule val compose = createComposeRule()

    @Test fun messageEditorRequestsAutocorrectAndSentenceCaps() {
        val scope = MainScope()
        val hub = Hub(Server.restore(null, false), scope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val agent = Agent("test", null, "Test", "active", false)
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                Conversation(hub, agent, full = false, syncId = 0, timestamps = false)
            }
            compose.onNodeWithContentDescription("Message").performClick()
            val connection = compose.runOnIdle {
                val info = EditorInfo()
                checkNotNull(view.onCreateInputConnection(info)).also {
                    val type = info.inputType
                    assertEquals(InputType.TYPE_CLASS_TEXT, type and InputType.TYPE_MASK_CLASS)
                    assertEquals(InputType.TYPE_TEXT_VARIATION_NORMAL, type and InputType.TYPE_MASK_VARIATION)
                    assertTrue(type and InputType.TYPE_TEXT_FLAG_AUTO_CORRECT != 0)
                    assertTrue(type and InputType.TYPE_TEXT_FLAG_CAP_SENTENCES != 0)
                    assertTrue(type and InputType.TYPE_TEXT_FLAG_MULTI_LINE != 0)
                    assertEquals(0, type and InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS)
                }
            }
            try {
                compose.runOnIdle { assertTrue(connection.setComposingText("Teh", 1)) }
                compose.runOnIdle {
                    assertEquals("Teh", hub.drafts[agent.id])
                    hub.sending[agent.id] = true
                }
                // A keyboard correction must replace the composing span even after recomposition.
                compose.runOnIdle { assertTrue(connection.commitText("The ", 1)) }
                compose.runOnIdle { assertEquals("The ", hub.drafts[agent.id]) }
            } finally {
                compose.runOnIdle { connection.closeConnection() }
            }
        } finally {
            scope.cancel()
        }
    }
}
