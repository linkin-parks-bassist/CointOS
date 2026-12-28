package org.cointos.hub

import kotlin.math.exp
import org.junit.Assert.*
import org.junit.Test

class LiveRatesTest {
    @Test fun sameSecondPrefillBetweenDecodeFramesSurvivesSseAndProjection() {
        val wire = okio.Buffer().writeUtf8(
            """
               data: {"at":1798427565,"decode_tps":71.57,"prefill_tps":0}

               : keepalive

               data: {"at":1798427565,"decode_tps":0,"prefill_tps":1451.193}

               data: {"at":1798427565,"decode_tps":0,"prefill_tps":1433.476}

               data: {"at":1798427565,"decode_tps":70,"prefill_tps":0}

            """.trimIndent() + "\n")
        val rates = LiveRates()
        val arrivals = listOf(0.0, .1, .235, .7).iterator()
        assertThrows(java.io.EOFException::class.java) {
            readRateEvents(wire) { rates.ingest(arrivals.next(), it) }
        }
        assertFalse(arrivals.hasNext())
        rates.draw(1.9)
        val first = 1451.193 * (1 - exp(-.135 / 1.2))
        val peak = 1433.476 + (first - 1433.476) * exp(-.465 / 1.2)
        assertEquals(peak, rates.prefill.peak, 1e-8)
        assertEquals(peak * exp(-1.0), rates.prefill.value, 1e-8)
        val ys = mutableListOf<Float>()
        rates.prefill.project(1.9, 1080f, 264f) { _, y, _ -> ys.add(y) }
        assertTrue(ys.min() < 40f)
        assertTrue(ys.last() > ys.min())
    }

    @Test fun disconnectFinishesInputAndDrawsContinuousDecay() {
        val rates = LiveRates()
        rates.ingest(0.0, Sample(0, 50.0, 500.0))
        rates.offline(1.2)
        rates.draw(2.4)
        assertTrue(rates.known)
        val expected = 50 * (1 - exp(-1.0)) * exp(-1.0)
        assertEquals(expected, rates.decode.history.last().value, 1e-10)
        assertEquals(expected * 10, rates.prefill.value, 1e-10)
        assertEquals(1, rates.prefill.history.count { it.start })
    }

    @Test fun oneSecondFeedMovesEveryFrameAndSwitchesOnlyAfterReceipt() {
        val rates = LiveRates()
        rates.ingest(5.0, Sample(10, 60.0, 600.0))
        assertTrue(rates.draw(5.0))
        assertEquals(0.0, rates.decode.value, 0.0)
        for (i in 1..120) {
            val dt = i / 120.0
            rates.draw(5 + dt)
            assertEquals(60 * (1 - exp(-dt / 1.2)), rates.decode.value, 1e-10)
            assertEquals(rates.decode.value, rates.decode.history.last().value, 0.0)
        }
        val prefix = rates.decode.history.toList()
        rates.ingest(6.1, Sample(11, 0.0, 300.0))
        val prior = 60 * (1 - exp(-1.1 / 1.2))
        assertEquals(prior, rates.decode.value, 1e-10)
        rates.draw(6.7)
        assertEquals(prior * exp(-.5), rates.decode.value, 1e-10)
        assertEquals(300 + (prior * 10 - 300) * exp(-.5), rates.prefill.value, 1e-10)
        assertEquals(prefix, rates.decode.history.take(prefix.size))
    }

    @Test fun scaleHasItsOwnClockAndCannotClipASpike() {
        val rates = LiveRates()
        rates.ingest(0.0, Sample(1, 900.0, 20.0))
        rates.draw(0.0)
        rates.draw(.1)
        val ch = rates.decode
        assertEquals(30 + (ch.peak * 1.15 - 30) * (1 - exp(-.1 / .7)), ch.scale, 1e-10)
        assertTrue(ch.scale < ch.peak)
        assertEquals(ch.peak, ch.ceiling, 0.0)
        assertEquals(250.0, rates.prefill.ceiling, 0.0)
    }

    @Test fun suspensionRebuildsOnlyVisibleCurveAndRetainsEdgeSegment() {
        val ch = Channel(30.0)
        ch.input(0.0, 20.0)
        ch.draw(1.0)
        assertEquals(31, ch.history.size)
        ch.history.drop(1).forEach { assertEquals(20 * (1 - exp(-it.at / 1.2)), it.value, 1e-10) }
        ch.draw(120.075)
        assertTrue(ch.history.first().at < .075 && ch.history[1].at > .075)
        ch.draw(100000.0)
        assertEquals(99880.0, ch.history.first().at, 0.0)
        assertEquals(3601, ch.history.size)
        assertTrue(ch.history.zipWithNext().all { (a, b) -> b.at - a.at <= 1.0 / 30 + .000001 })
    }

    @Test fun missingTelemetryIsAGapAndIdleIsARealDecay() {
        val rates = LiveRates()
        rates.ingest(0.0, Sample(50, 20.0, 0.0))
        rates.ingest(1.0, null)
        val end = rates.decode.value
        rates.draw(2.0)
        assertFalse(rates.known)
        assertEquals(end * exp(-1 / 1.2), rates.decode.value, 1e-10)
        assertEquals(1.0, rates.decode.history.last().at, 0.0)
        rates.ingest(3.0, Sample(53, 0.0, 0.0))
        assertTrue(rates.decode.history.last().start)
        assertTrue(rates.draw(3.0))
        assertTrue(rates.draw(7.0))
        assertTrue(rates.draw(128.0))
        assertTrue(rates.decode.peak < LIVE)
        assertFalse(rates.draw(128.1))
        rates.ingest(129.0, Sample(179, 0.0, 400.0))
        assertTrue(rates.draw(129.0))
    }

    @Test fun decodeKeepsTenthsWhilePrefillAndPeaksCompact() {
        assertEquals("123.5", rate(123.49, false))
        assertEquals("123", rate(123.49, true))
        assertEquals("124", rate(123.5, true))
        assertEquals("0.0", rate(.049, false))
        assertEquals("0.1", rate(.05, true))
    }
}
