package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import org.junit.Assert.*
import org.junit.Rule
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
class RunningDotTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun runningBreathesAndSwitchingToIdleStopsIt() {
        val phase = mutableStateOf("running")
        val active = mutableStateOf(false)
        lateinit var view: View
        compose.mainClock.autoAdvance = false
        compose.setContent {
            view = LocalView.current
            Row(Modifier.background(Color.White).padding(8.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val live = OverviewStatus(phase.value, active.value)
                StatusDot(phase.value, "Agent", live.animate("hosted"))
                StatusDot(phase.value, "Local", live.animate("local"))
                StatusDot("executing", "Same ink")
                StatusDot("paused", "Paused")
            }
        }
        fun frame(name: String, elapsed: Long): IntArray {
            compose.mainClock.advanceTimeBy(elapsed)
            val centers = listOf("Agent", "Same ink", "Paused", "Local").map {
                compose.onNodeWithContentDescription(it).fetchSemanticsNode().boundsInRoot.center
            }
            return compose.runOnIdle {
                val image = Bitmap.createBitmap(centers.maxOf { it.x }.toInt() + 26, 52, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(image))
                System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                    File(dir, "dot-$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                }
                centers.map { image.getPixel(it.x.toInt(), it.y.toInt()) }.toIntArray()
            }
        }
        val bright = frame("bright", 32)
        val middle = frame("middle", 592)
        val dim = frame("dim", 608)
        val back = frame("return", 1200)
        assertEquals(0xff4d8152.toInt(), bright[1])
        fun red(frame: IntArray) = android.graphics.Color.red(frame[0])
        assertTrue(red(bright) in 77..80)
        assertTrue(red(middle) in 110..125)
        assertTrue(red(dim) in 154..160)
        assertTrue(red(back) in 77..80)
        frame("second-dim", 1200).also { assertTrue(red(it) in 154..160) }
        for (sample in listOf(middle, dim, back)) assertEquals(bright[3], sample[3])
        compose.runOnIdle { active.value = true }
        val localBright = frame("engine-start", 32)
        assertNotEquals(localBright[3], frame("engine-active", 1200)[3])
        compose.runOnIdle { active.value = false }
        assertEquals(bright[3], frame("engine-elsewhere", 32)[3])
        compose.runOnIdle { phase.value = "idle" }
        val idle = frame("idle", 32)
        assertNotEquals(dim[0], idle[0])
        assertArrayEquals(idle, frame("idle-later", 1200))
        for (sample in listOf(middle, dim, back, idle)) {
            assertArrayEquals(bright.copyOfRange(1, 3), sample.copyOfRange(1, 3))
        }
    }
}
