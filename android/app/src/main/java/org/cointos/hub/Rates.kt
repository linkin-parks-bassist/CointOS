package org.cointos.hub

import kotlin.math.exp

data class Sample(val at: Long, val decode: Double, val prefill: Double) {
    init {
        require(at >= 0 && decode.isFinite() && prefill.isFinite() && decode >= 0 && prefill >= 0)
    }
}

// Each timestamp owns a slot. Replacing a bucket recomputes only its contiguous tail.
class Rates {
    private val raw = arrayOfNulls<Sample>(120)
    private val filtered = arrayOfNulls<Sample>(120)
    private val decay = exp(-1.0 / 1.2)
    var end = 0L
        private set
    private fun slot(at: Long) = (at % 120).toInt()
    private fun point(at: Long): Sample? = if (at < 0 || at <= end - 120) null
        else filtered[slot(at)]?.takeIf { it.at == at }

    fun advance(at: Long, sample: Sample? = null) {
        end = maxOf(at, end)
        if (sample == null || sample.at <= end - 120) return
        raw[slot(sample.at)] = sample
        var prior = point(sample.at - 1)
        for (time in sample.at..end) {
            val index = slot(time)
            val s = raw[index]?.takeIf { it.at == time } ?: break
            prior = if (prior == null) s else Sample(time, s.decode + (prior.decode - s.decode) * decay,
                s.prefill + (prior.prefill - s.prefill) * decay)
            filtered[index] = prior
        }
    }

    // Keep each run's endpoints and every second interior point. A missing second
    // always breaks the line, even if it lands on a discarded interior slot.
    fun plot(): Plot {
        val runs = mutableListOf<MutableList<Sample>>()
        var decode = 0.0
        var prefill = 0.0
        for (time in maxOf(0L, end - 119)..end) {
            val s = point(time) ?: continue
            decode = maxOf(decode, s.decode)
            prefill = maxOf(prefill, s.prefill)
            val first = point(time - 1) == null
            if (first) runs.add(ArrayList())
            if (first || time % 2L == 0L || point(time + 1) == null) runs.last().add(s)
        }
        return Plot(end, runs, decode, prefill)
    }
}

data class Plot(val end: Long, val runs: List<List<Sample>>, val decodePeak: Double, val prefillPeak: Double)

data class Gauges(val busy: Double?, val temperature: Double?, val power: Double?, val clockMHz: Double?,
                  val resident: Long?, val used: Long?, val total: Long?, val headroom: Long?) {
    val occupied get() = resident ?: used
    val fraction get() = occupied?.let { bytes -> total?.takeIf { it > 0 }?.let { (bytes.toFloat() / it).coerceIn(0f, 1f) } }
}

data class Metrics(val sample: Sample?, val gauges: Gauges?)
