package org.cointos.hub

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput

// Watch the list, not a row: a scrolling row can stay stationary relative to the finger.
// Never consume motion or restart a recognizer when the menu or scroll state changes.
internal class ListMenuGesture(private val list: LazyListState) : NestedScrollConnection {
    private var dragged = false

    val observer = Modifier.nestedScroll(this).pointerInput(this) {
        awaitEachGesture {
            awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
            dragged = false
        }
    }

    override fun onPreScroll(available: Offset, source: NestedScrollSource): Offset {
        // Latch even at the list edge, where none of the drag may be consumed.
        if (source == NestedScrollSource.UserInput && available.y != 0f) dragged = true
        return Offset.Zero
    }

    val allowsHold get() = !dragged && !list.isScrollInProgress
}
