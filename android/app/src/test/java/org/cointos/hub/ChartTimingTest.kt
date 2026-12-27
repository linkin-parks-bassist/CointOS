package org.cointos.hub

import java.awt.BasicStroke
import java.awt.Color
import java.awt.GradientPaint
import java.awt.RenderingHints
import java.awt.geom.Path2D
import java.awt.image.BufferedImage
import org.junit.Assert.*
import org.junit.Test

class ChartTimingTest {
    // Host-side raster workload with the production display model and vertex projection.
    // This measures frame cost, not handset compositor presentation or GPU scheduling.
    @Test fun fullWindowAndTwoAntialiasedTraces() {
        val rates = LiveRates()
        val canvas = BufferedImage(1080, 264, BufferedImage.TYPE_INT_ARGB).createGraphics()
        canvas.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        canvas.stroke = BasicStroke(5f, BasicStroke.CAP_ROUND, BasicStroke.JOIN_ROUND)
        val path = Path2D.Float()
        val samples = LongArray(300)
        val channels = listOf(rates.decode to Color.CYAN, rates.prefill to Color.BLUE)
        fun frame(i: Int) {
            val now = i / 60.0
            if (i % 6 == 0) rates.ingest(now, Sample(i.toLong(), (i % 84).toDouble(), (i % 786).toDouble()))
            rates.draw(now)
            if (i < 7200) return
            canvas.clearRect(0, 0, 1080, 264)
            for ((channel, ink) in channels) {
                path.reset()
                var last = Float.NEGATIVE_INFINITY
                var segments = 0
                channel.project(now, 1080f, 264f) { x, y, start ->
                    if (start) { path.moveTo(x, y); segments++ } else path.lineTo(x, y)
                    check(x >= last && y in 0f..264f)
                    last = x
                }
                assertEquals(1, segments)
                assertEquals(1080f, last, .01f)
                canvas.color = ink
                canvas.draw(path)
                path.lineTo(last, 264f)
                path.lineTo(0f, 264f)
                path.closePath()
                canvas.paint = GradientPaint(0f, 0f, ink, 0f, 264f, Color(0, true))
                canvas.fill(path)
            }
        }
        try {
            for (i in 0 until 7260) frame(i)
            for (i in samples.indices) {
                val start = System.nanoTime()
                frame(7260 + i)
                samples[i] = System.nanoTime() - start
            }
            samples.sort()
            println("1080x264 host raster, 300 frames (ms): median=${samples[149]/1e6} " +
                "p95=${samples[284]/1e6} p99=${samples[296]/1e6} max=${samples.last()/1e6} " +
                "over 16.67ms=${samples.count { it > 16_666_667 }}")
        } finally {
            canvas.dispose()
        }
    }
}
