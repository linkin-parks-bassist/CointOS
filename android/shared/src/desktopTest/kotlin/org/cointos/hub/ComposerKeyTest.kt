package org.cointos.hub

import androidx.compose.ui.input.key.Key
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import org.junit.Assert.*
import org.junit.Test

class ComposerKeyTest {
    @Test
    fun enterSendsAndShiftEnterRequestsNewline() {
        assertEquals(ComposerEnterAction.Send, composerEnterAction(Key.Enter, shift = false, keyDown = true))
        assertEquals(ComposerEnterAction.Send, composerEnterAction(Key.NumPadEnter, shift = false, keyDown = true))
        assertEquals(ComposerEnterAction.Newline, composerEnterAction(Key.Enter, shift = true, keyDown = true))
        assertEquals(ComposerEnterAction.Newline, composerEnterAction(Key.NumPadEnter, shift = true, keyDown = true))
        assertEquals(ComposerEnterAction.None, composerEnterAction(Key.Enter, shift = false, keyDown = false))
        assertEquals(ComposerEnterAction.None, composerEnterAction(Key.A, shift = true, keyDown = true))
    }

    @Test
    fun shiftEnterInsertsNewlineAtCursorOrReplacesSelection() {
        assertEquals(TextFieldValue("ab\ncd", TextRange(3)),
            insertNewline(TextFieldValue("abcd", TextRange(2))))
        assertEquals(TextFieldValue("\nhello", TextRange(1)),
            insertNewline(TextFieldValue("hello", TextRange(0))))
        assertEquals(TextFieldValue("hello\n", TextRange(6)),
            insertNewline(TextFieldValue("hello", TextRange(5))))
        assertEquals(TextFieldValue("a\n", TextRange(2)),
            insertNewline(TextFieldValue("abc", TextRange(1, 3))))
        assertEquals(TextFieldValue("a\nz", TextRange(2)),
            insertNewline(TextFieldValue("abz", TextRange(1, 2))))
    }

    @Test
    fun desktopDisablesSwipeReplyInFavourOfPointerContextMenu() {
        assertFalse(platformSwipeReply)
    }
}
