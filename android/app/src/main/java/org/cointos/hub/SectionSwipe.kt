package org.cointos.hub

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.util.VelocityTracker
import androidx.compose.ui.input.pointer.util.addPointerInputChange
import kotlin.math.abs

internal fun swipeTarget(tabs: List<Section>, current: Section, width: Int, dx: Float,
                         verticalTravel: Float, velocityDp: Float, rtl: Boolean): Section? {
    if (abs(dx) < width * 0.25f || abs(dx) < 2 * verticalTravel) return null
    if (abs(velocityDp) < 500f || velocityDp * dx <= 0) return null
    val step = if ((dx < 0) != rtl) 1 else -1
    return tabs.getOrNull(tabs.indexOf(current) + step)
}

internal fun Modifier.sectionSwipe(current: Section, tabs: List<Section>, rtl: Boolean, absorbVertical: Boolean = false,
                                   yieldRight: Boolean = false, open: (Section) -> Unit) =
    pointerInput(current, tabs, rtl, absorbVertical, yieldRight) {
        awaitEachGesture {
            val down = awaitFirstDown(pass = PointerEventPass.Initial)
            val tracker = VelocityTracker()
            tracker.addPointerInputChange(down)
            var vertical = 0f
            var dragging = false
            while (true) {
                val change = awaitPointerEvent(PointerEventPass.Initial).changes.singleOrNull()
                    ?: return@awaitEachGesture
                if (change.id != down.id || change.isConsumed) return@awaitEachGesture
                tracker.addPointerInputChange(change)
                vertical += abs(change.position.y - change.previousPosition.y)
                val delta = change.position - down.position
                if (!dragging && delta.getDistance() > viewConfiguration.touchSlop) {
                    if (abs(delta.x) < 2 * vertical) {
                        // On the fixed strip a vertical drag must not tap the starting tab;
                        // on page content it belongs to the list, so leave it unconsumed.
                        if (!absorbVertical) change.consume()
                        return@awaitEachGesture
                    }
                    // On chat content a rightward drag belongs to swipe-to-reply on the message.
                    if (yieldRight && delta.x > 0) return@awaitEachGesture
                    dragging = true
                }
                if (dragging) change.consume()
                if (!change.pressed) {
                    if (dragging) swipeTarget(tabs, current, size.width, delta.x, vertical,
                        tracker.calculateVelocity().x / density, rtl)?.let(open)
                    break
                }
            }
        }
    }
