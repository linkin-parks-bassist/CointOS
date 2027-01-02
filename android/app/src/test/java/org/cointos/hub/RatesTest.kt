package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class RatesTest {
    @Test fun sameSecondReplacesAndWindowEvicts() {
        val series = Rates()
        for (s in 100L..220L) series.advance(s, Sample(s, 2.0, 0.0))
        series.advance(220, Sample(220, 5.0, 20.0))
        val samples = series.plot().runs.single()
        assertEquals(61, samples.size)
        assertEquals(101L, samples.first().at)
        assertEquals(3.696, samples.last().decode, .001)
        series.advance(340)
        assertTrue(series.plot().runs.isEmpty())
    }

    @Test fun smoothingMatchesOnePoleResponseAndResetsAfterGap() {
        val series = Rates()
        listOf(Sample(200, 0.0, 0.0), Sample(201, 10.0, 20.0), Sample(204, 80.0, 0.0)).forEach { series.advance(it.at, it) }
        assertEquals(2, series.plot().runs.size)
        val smoothed = series.plot().runs.flatten()
        assertEquals(5.654, smoothed[1].decode, .001)
        assertEquals(11.308, smoothed[1].prefill, .001)
        assertEquals(80.0, smoothed.last().decode, 0.0)
        assertEquals(3, smoothed.size)
    }

    @Test fun realEnvelopeSupportsSignedHeadroomAndLargeByteCounts() {
        val frame = parseMetrics("""{"window_seconds":120,"bucket_seconds":1,
            "samples":[{"at":1798368312,"decode_tps":58.729,"prefill_tps":0.0}],
            "gauges":{"gpu_busy_percent":1.0,"gpu_temp_c":55.0,"gpu_power_w":64.146,"gpu_clock_mhz":815.0,
            "ram_used_bytes":96311459840,"ram_resident_bytes":122658721792,"ram_total_bytes":132565577728,
            "admission_headroom_bytes":-12178317344}}""")
        assertEquals(Sample(1798368312, 58.729, 0.0), frame.sample)
        val g = frame.gauges!!
        assertEquals(-12178317344L, g.headroom)
        assertEquals(122658721792L, g.occupied)
        assertEquals(.925f, g.fraction!!, .001f)
        assertEquals(815.0, g.clockMHz!!, 0.0)
    }

    @Test fun missingSamplesAreNotZeroAndGaugesRemainIndependent() {
        val data = parseMetrics("""{"window_seconds":120,"bucket_seconds":1,"samples":[],
            "gauges":{"gpu_temp_c":null,"ram_used_bytes":15,"ram_total_bytes":30,"ram_resident_bytes":null}}""")
        assertNull(data.sample)
        val gauges = data.gauges!!
        assertNull(gauges.temperature)
        assertEquals(.5f, gauges.fraction!!, 0f)
        assertNull(gauges.headroom)
    }
}
