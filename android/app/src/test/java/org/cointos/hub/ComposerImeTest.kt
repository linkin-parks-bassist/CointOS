package org.cointos.hub

import android.content.ComponentName
import android.text.InputType
import android.view.View
import android.view.KeyEvent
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

    @Test fun correctingEditorSendsOnlyOnExplicitSend() {
        val scope = MainScope()
        val hub = Hub(Server.restore(null, false), scope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val id = "test"
        val sent = mutableListOf<String>()
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                Composer(hub, id) { sent += hub.drafts.remove(id).orEmpty() }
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
                    // Leave completions to the IME; AUTO_COMPLETE signals an app-supplied list.
                    assertEquals(0, type and InputType.TYPE_TEXT_FLAG_AUTO_COMPLETE)
                    assertTrue(type and InputType.TYPE_TEXT_FLAG_MULTI_LINE != 0)
                    assertEquals(EditorInfo.IME_ACTION_UNSPECIFIED, info.imeOptions and EditorInfo.IME_MASK_ACTION)
                    assertTrue(info.imeOptions and EditorInfo.IME_FLAG_NO_ENTER_ACTION != 0)
                    assertEquals(0, type and InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS)
                }
            }
            try {
                compose.runOnIdle { assertTrue(connection.setComposingText("Teh", 1)) }
                compose.runOnIdle {
                    assertEquals("Teh", hub.drafts[id])
                    hub.sending[id] = true
                }
                // A keyboard correction must replace the composing span even after recomposition.
                compose.runOnIdle { assertTrue(connection.commitText("The ", 1)) }
                compose.runOnIdle {
                    assertEquals("The ", hub.drafts[id])
                    assertTrue(connection.performEditorAction(EditorInfo.IME_ACTION_SEND))
                    view.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_ENTER))
                    view.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_ENTER))
                }
                compose.runOnIdle {
                    assertTrue(sent.isEmpty())
                    assertEquals("The \n", hub.drafts[id])
                    hub.sending[id] = false
                }
                compose.runOnIdle { assertTrue(connection.performEditorAction(EditorInfo.IME_ACTION_SEND)) }
                compose.runOnIdle {
                    assertEquals(listOf("The \n"), sent)
                    assertTrue(hub.drafts[id].isNullOrEmpty())
                    connection.commitText("Second message", 1)
                }
                compose.runOnIdle {
                    view.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_ENTER))
                    view.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_ENTER))
                }
                compose.runOnIdle {
                    assertEquals(listOf("The \n"), sent)
                    assertEquals("Second message\n", hub.drafts[id])
                    connection.performEditorAction(EditorInfo.IME_ACTION_SEND)
                }
                compose.runOnIdle {
                    assertEquals(listOf("The \n", "Second message\n"), sent)
                    assertTrue(hub.drafts[id].isNullOrEmpty())
                }
                compose.runOnIdle { assertTrue(connection.setComposingText("Teh", 1)) }
                compose.runOnIdle {
                    assertEquals("Teh", hub.drafts[id])
                    connection.beginBatchEdit()
                    assertTrue(connection.commitText("The", 1))
                    assertTrue(connection.performEditorAction(EditorInfo.IME_ACTION_SEND))
                    connection.endBatchEdit()
                }
                compose.runOnIdle {
                    assertEquals(listOf("The \n", "Second message\n", "The"), sent)
                    assertTrue(hub.drafts[id].isNullOrEmpty())
                    // A first edit and Send can also arrive before any recomposition.
                    connection.beginBatchEdit()
                    connection.beginBatchEdit()
                    connection.commitText("Hello", 1)
                    connection.performEditorAction(EditorInfo.IME_ACTION_SEND)
                    connection.endBatchEdit()
                    assertEquals(3, sent.size)
                    connection.endBatchEdit()
                }
                compose.runOnIdle {
                    assertEquals(listOf("The \n", "Second message\n", "The", "Hello"), sent)
                    assertTrue(hub.drafts[id].isNullOrEmpty())
                }
            } finally {
                compose.runOnIdle { connection.closeConnection() }
            }
        } finally {
            scope.cancel()
        }
    }
}
