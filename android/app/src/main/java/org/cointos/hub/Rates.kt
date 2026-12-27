package org.cointos.hub

import kotlin.math.exp

data class Sample(val at: Long, val decode: Double, val prefill: Double) {
    init {
        require(at >= 0 && decode.isFinite() && prefill.isFinite() && decode >= 0 && prefill >= 0)
    }
}

// Retain raw buckets: replacing a bucket must not apply the smoothing twice.
data class Rates(val end: Long = 0, val samples: List<Sample> = emptyList()) {
    fun advance(at: Long, sample: Sample? = null): Rates {
        val until = maxOf(at, end)
        val kept = samples.filter { it.at > until - 120 && it.at != sample?.at }
        return Rates(until, if (sample == null || sample.at <= until - 120) kept else (kept + sample).sortedBy { it.at })
    }

    fun smooth(): List<Sample> = buildList {
        val decay = exp(-1.0 / 1.2)
        for (s in samples) {
            val prior = lastOrNull()
            // A gap terminates the curve. No interpolation through missing telemetry.
            if (prior == null || s.at != prior.at + 1) add(s)
            else add(Sample(s.at, s.decode + (prior.decode - s.decode) * decay,
                s.prefill + (prior.prefill - s.prefill) * decay))
        }
    }
}

data class Gauges(val busy: Double?, val temperature: Double?, val power: Double?, val clockMHz: Double?,
                  val resident: Long?, val used: Long?, val total: Long?, val headroom: Long?) {
    val occupied get() = resident ?: used
    val fraction get() = occupied?.let { bytes -> total?.takeIf { it > 0 }?.let { (bytes.toFloat() / it).coerceIn(0f, 1f) } }
}

data class Metrics(val sample: Sample?, val gauges: Gauges?)
