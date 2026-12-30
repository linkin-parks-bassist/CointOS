package org.cointos.hub

import androidx.compose.animation.core.LinearOutSlowInEasing
import androidx.compose.animation.core.animate
import androidx.compose.animation.core.tween
import androidx.compose.runtime.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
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
    if (width <= 0 || abs(dx) < 2 * verticalTravel) return null
    val fling = abs(velocityDp) >= 500f
    if (fling && velocityDp * dx <= 0) return null
    if (abs(dx) < width * (if (fling) .08f else .25f)) return null
    val step = if ((dx < 0) != rtl) 1 else -1
    return tabs.getOrNull(tabs.indexOf(current) + step)
}

// The selected section lives in Hub. This is only its interruptible visual position, in pages.
internal class SectionMotion(initial: Int, private val scope: CoroutineScope) {
    var position by mutableFloatStateOf(initial.toFloat())
        private set
    private var settling: Job? = null

    fun dragTo(page: Float) {
        settling?.cancel()
        settling = null
        position = page
    }

    fun settle(index: Int) {
        settling?.cancel()
        if (position == index.toFloat()) return
        settling = scope.launch {
            val duration = if (abs(position - index) < .5f) 150 else 210
            animate(position, index.toFloat(), animationSpec = tween(duration, easing = LinearOutSlowInEasing)) {
                value, _ -> position = value
            }
        }
    }
}

internal fun Modifier.sectionSwipe(current: Section, tabs: List<Section>, rtl: Boolean, motion: SectionMotion,
                                   content: Boolean = false, open: (Section) -> Unit) =
    pointerInput(current, tabs, rtl, motion, content) {
        // Children get first refusal in the body (reply, text selection, vertical lists).
        val pass = if (content) PointerEventPass.Main else PointerEventPass.Initial
        val index = tabs.indexOf(current)
        awaitEachGesture {
            val down = awaitFirstDown(requireUnconsumed = false, pass = pass)
            val tracker = VelocityTracker()
            tracker.addPointerInputChange(down)
            var vertical = 0f
            var start: Float? = null
            var target: Section? = null
            try {
                while (true) {
                    val change = awaitPointerEvent(pass).changes.singleOrNull() ?: break
                    if (change.id != down.id || change.isConsumed || size.width == 0) break
                    tracker.addPointerInputChange(change)
                    vertical += abs(change.position.y - change.previousPosition.y)
                    val delta = change.position - down.position
                    if (start == null && delta.getDistance() > viewConfiguration.touchSlop) {
                        if (abs(delta.x) < 2 * vertical) {
                            if (!content) change.consume()
                            break
                        }
                        start = motion.position
                    }
                    if (start != null) {
                        change.consume()
                        val distance = delta.x / size.width * (if (rtl) 1 else -1)
                        motion.dragTo((start + distance).coerceIn(maxOf(0, index - 1).toFloat(),
                            minOf(tabs.lastIndex, index + 1).toFloat()))
                        if (!change.pressed) target = swipeTarget(tabs, current, size.width, delta.x,
                            vertical, tracker.calculateVelocity().x / density, rtl)
                    }
                    if (!change.pressed) break
                }
            } finally {
                if (start != null && target == null) motion.settle(index)
            }
            target?.let(open)
        }
    }
