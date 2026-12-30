package org.cointos.hub

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import java.io.File
import kotlin.math.pow
import org.junit.Assert.*
import org.junit.Test

class ChatAppearanceTest {
    @Test fun sendingDoesNotSwitchTheComposerOutOfEditMode() {
        // A JVM test can guard the field configuration; actual IME visibility needs a device.
        val composer = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
            .substringAfter("internal fun Composer(")
        val field = composer.substringAfter("TextField(draft,").substringBefore("Box(Modifier")
        assertTrue(field.contains("hub.drafts[id]"))
        assertTrue(field.contains("keyboardOptions = composerKeyboardOptions"))
        assertFalse(Regex("""\b(readOnly|enabled)\s*=""").containsMatchIn(field))
    }

    @Test fun dictationPreservesCurrentDraftAndOnlyAddsNeededSpace() {
        assertEquals("Good morning", appendSpeech("", "  Good morning "))
        assertEquals("Plan 📝 for Monday", appendSpeech("Plan 📝", "for Monday"))
        assertEquals("Notes:\n  first item", appendSpeech("Notes:\n  ", "first item"))
        assertEquals("Keep this ", appendSpeech("Keep this ", "\t"))
    }

    @Test fun composerRequestsCorrectingSentenceText() {
        assertEquals(KeyboardType.Text, composerKeyboardOptions.keyboardType)
        assertEquals(KeyboardCapitalization.Sentences, composerKeyboardOptions.capitalization)
        assertEquals(true, composerKeyboardOptions.autoCorrectEnabled)
        // Telegram Android's EditText reports these exact values for its composer.
        assertEquals(0x24001, COMPOSER_INPUT_TYPE)
        assertEquals(0x50000006, COMPOSER_IME_OPTIONS)
    }

    @Test fun messageBubblesUseTheSmallestAgreedFontSize() {
        val source = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
        assertTrue(source.contains("fontSize = 14.sp"))
        assertFalse(source.contains("fontSize = 15.sp"))
    }

    @Test fun tappingMessageDoesNotOpenDialogOrSelectText() {
        val bubble = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
            .substringAfter("private fun Bubble(").substringBefore("internal val composerKeyboardOptions")
        assertFalse(bubble.contains("AlertDialog"))
        assertFalse(bubble.contains("Message details"))
        assertFalse(bubble.contains("SelectionContainer"))
        assertFalse(bubble.contains(".clickable"))
        // Reply swipe, images and file links remain on the bubble.
        assertTrue(bubble.contains("pointerInput(m.id)"))
        assertTrue(bubble.contains("replyHere()"))
        assertTrue(bubble.contains("InlineImage(hub, m.id, file)"))
        assertTrue(bubble.contains("FileLink(hub.server, file)"))
        assertTrue(bubble.contains("Text(m.text"))
        val transcript = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
            .substringAfter("private fun TuiLine(").substringBefore("@Composable\nprivate fun Timeline")
        assertFalse(transcript.contains("SelectionContainer"))
    }

    @Test fun sendingAlwaysReturnsTheTimelineToTheBottom() {
        val timeline = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
            .substringAfter("private fun Timeline(").substringBefore("val unseen")
        assertTrue(timeline.contains("it.mine }?.id"))
        assertTrue(timeline.contains("outbound != lastSent) away = false"))
    }

    private fun luminance(c: Color): Double {
        fun linear(x: Float) = if (x <= .04045) x / 12.92 else ((x + .055) / 1.055).pow(2.4)
        return .2126 * linear(c.red) + .7152 * linear(c.green) + .0722 * linear(c.blue)
    }

    private fun checkPair(fg: Color, bg: Color) {
        val a = luminance(fg.compositeOver(bg))
        val b = luminance(bg)
        val ratio = (maxOf(a, b) + .05) / (minOf(a, b) + .05)
        assertTrue("$fg on $bg: $ratio", ratio >= 4.5)
    }

    @Test fun lightSurfacesRetainAAForLabelsControlsAndTimestamps() = with(Matte) {
        for (bg in listOf(surface, surfaceContainerLowest, surfaceContainerLow, surfaceContainer,
            surfaceContainerHigh, surfaceContainerHighest)) {
            assertTrue(luminance(bg) > .7)
            for (ink in listOf(onSurface, onSurfaceVariant, primary, secondary, tertiary, error, outline))
                checkPair(ink, bg)
        }
        checkPair(onBackground, background)
        checkPair(onPrimary, primary)
        checkPair(onSecondary, secondary)
        checkPair(onTertiary, tertiary)
        checkPair(onError, error)
        checkPair(onPrimaryContainer, primaryContainer)
        checkPair(onSecondaryContainer, secondaryContainer)
        for (bg in listOf(primaryContainer, secondaryContainer, errorContainer)) {
            for (ink in listOf(onSurface, onSurfaceVariant, primary, secondary, tertiary, error))
                checkPair(ink, bg)
        }
        checkPair(onErrorContainer, errorContainer)
        checkPair(onPrimaryContainer.copy(alpha = .78f), primaryContainer)
        checkPair(onSurface.copy(alpha = .78f), surfaceContainer)
    }
}
