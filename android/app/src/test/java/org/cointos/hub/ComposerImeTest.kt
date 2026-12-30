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
                    // Match Telegram's EditText: multiline text without AUTO_CORRECT,
                    // leaving corrections and completions to the keyboard.
                    assertEquals(0, type and InputType.TYPE_TEXT_FLAG_AUTO_CORRECT)
                    assertTrue(type and InputType.TYPE_TEXT_FLAG_CAP_SENTENCES != 0)
                    assertEquals(0, type and InputType.TYPE_TEXT_FLAG_AUTO_COMPLETE)
                    assertTrue(type and InputType.TYPE_TEXT_FLAG_MULTI_LINE != 0)
                    assertEquals(0x24001, type)
                    assertEquals(0x50000006, info.imeOptions)
                    assertEquals(EditorInfo.IME_ACTION_DONE, info.imeOptions and EditorInfo.IME_MASK_ACTION)
                    assertTrue(info.imeOptions and EditorInfo.IME_FLAG_NO_ENTER_ACTION != 0)
                    assertTrue(info.imeOptions and EditorInfo.IME_FLAG_NO_EXTRACT_UI != 0)
                    assertEquals(0, info.imeOptions and EditorInfo.IME_FLAG_NO_FULLSCREEN)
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

    @Test fun composerUsesTelegramsExactInputAndImeFlags() {
        assertEquals(0x24001, COMPOSER_INPUT_TYPE)
        assertEquals(0x50000006, COMPOSER_IME_OPTIONS)
    }

    @Test fun doubleSpacePeriodIsRemovedWhileTypedPeriodsStay() {
        val scope = MainScope()
        val hub = Hub(Server.restore(null, false), scope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val id = "test"
        lateinit var view: View
        try {
            compose.setContent {
                view = LocalView.current
                Composer(hub, id) {}
            }
            compose.onNodeWithContentDescription("Message").performClick()
            val connection = compose.runOnIdle {
                checkNotNull(view.onCreateInputConnection(EditorInfo()))
            }
            try {
                // HeliBoard/Gboard double-space period: delete the space then commit ". ".
                compose.runOnIdle { assertTrue(connection.commitText("hello", 1)) }
                compose.runOnIdle { assertTrue(connection.commitText(" ", 1)) }
                compose.runOnIdle {
                    assertEquals("hello ", hub.drafts[id])
                    assertTrue(connection.deleteSurroundingText(1, 0))
                    assertTrue(connection.commitText(". ", 1))
                }
                compose.runOnIdle {
                    assertEquals("hello ", hub.drafts[id])
                }
                // A real period is preserved: "hello." must not grow a second dot.
                compose.runOnIdle {
                    assertTrue(connection.deleteSurroundingText(6, 0))
                    assertTrue(connection.commitText("hello.", 1))
                }
                compose.runOnIdle {
                    assertEquals("hello.", hub.drafts[id])
                    assertTrue(connection.commitText(".", 1))
                }
                compose.runOnIdle {
                    assertEquals("hello..", hub.drafts[id])
                }
                // Undo one period: a correction suggestion never appends a stray dot.
                compose.runOnIdle {
                    assertTrue(connection.deleteSurroundingText(1, 0))
                    assertTrue(connection.deleteSurroundingText(6, 0))
                    assertTrue(connection.setComposingText("teh", 1))
                    assertTrue(connection.commitText("The ", 1))
                }
                compose.runOnIdle {
                    assertEquals("The ", hub.drafts[id])
                }
            } finally {
                compose.runOnIdle { connection.closeConnection() }
            }
        } finally {
            scope.cancel()
        }
    }
}
