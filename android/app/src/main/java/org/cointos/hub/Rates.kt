package org.cointos.hub

import kotlin.math.exp

data class Sample(val at: Long, val decode: Double, val prefill: Double) {
    init {
        require(at >= 0 && decode.isFinite() && prefill.isFinite() && decode >= 0 && prefill >= 0)
    }
}

const val WINDOW = 120.0
const val LIVE = .05
private const val STEP = 1.0 / 30
private const val SMOOTH = 1.2
private const val DISPLAY_SMOOTH = 0.35

fun rate(value: Double, compact: Boolean): String {
    val factor = if (compact && value >= 100) 1 else 10
    val units = kotlin.math.floor(value * factor + .5).toLong()
    return if (factor == 1) "$units" else "${units / 10}.${units % 10}"
}

// Display time is monotonic seconds. The phone projection already gates readings by
// phase; its integer server timestamp is neither a frame clock nor a lane timestamp.
class LiveRates {
    val decode = Channel(30.0)
    val prefill = Channel(250.0)
    var known = false
        private set

    fun ingest(now: Double, sample: Sample?) {
        decode.input(now, sample?.decode)
        prefill.input(now, sample?.prefill)
        known = sample != null
    }

    // The web stream's offline event stops both phases without erasing the
    // last known meter. An empty response is different: it marks missing data.
    fun offline(now: Double) {
        if (known) {
            decode.input(now, 0.0)
            prefill.input(now, 0.0)
        }
    }

    fun draw(now: Double): Boolean {
        val d = decode.draw(now)
        val p = prefill.draw(now)
        return d || p
    }
}

class Channel(private val floor: Double) {
    data class Point(val at: Double, val value: Double, val start: Boolean = false,
                     val transition: Boolean = false)
    private val points = ArrayDeque<Point>()
    val history: List<Point> get() = points
    private var reading: Double? = null
    private var cursor: Double? = null
    private var drawn: Double? = null
    private var lastLive = Double.NEGATIVE_INFINITY
    var value = 0.0
        private set
    var peak = 0.0
        private set
    var scale = floor
        private set
    val ceiling get() = maxOf(peak, scale)

    fun input(now: Double, next: Double?) {
        advance(now)
        if (next != reading && points.lastOrNull()?.at == now) {
            points.addLast(points.removeLast().copy(transition = true))
        }
        if (next != null && reading == null) {
            if (points.isEmpty()) {
                points.add(Point(now - WINDOW, 0.0, true))
                points.add(Point(now, 0.0))
            } else {
                points.add(Point(now, value, true))
            }
        }
        reading = next
    }

    // Light 60fps display follower over the scheduler's single authoritative EMA
    // so incoming 10Hz samples and Y-axis scaling glide smoothly without snapping.
    private fun advance(now: Double) {
        val start = cursor ?: now
        if (now < start) return
        cursor = now
        val left = now - WINDOW
        if (now > start) {
            val x = reading ?: 0.0
            val initial = value
            fun sample(t: Double) = x + (initial - x) * exp(-(t - start) / DISPLAY_SMOOTH)
            if (reading != null) {
                var t = maxOf(left, start + STEP)
                while (t < now - .000001) {
                    points.add(Point(t, sample(t)))
                    t += STEP
                }
            }
            value = sample(now)
            if (value >= LIVE) lastLive = now
            if (reading != null) points.add(Point(now, value))
        }
        while (points.size > 1 && points[1].at <= left) points.removeFirst()
    }

    fun draw(now: Double): Boolean {
        advance(now)
        peak = 0.0
        for (i in points.indices) {
            val p = points[i]
            if (p.at >= now - WINDOW) peak = maxOf(peak, p.value)
        }
        val dt = maxOf(0.0, now - (drawn ?: now))
        drawn = now
        scale += (maxOf(floor, peak * 1.15) - scale) * (1 - exp(-dt / .7))
        return (reading ?: 0.0) > 0 || value >= LIVE || now - lastLive <= WINDOW + 1
    }
}

// Keep every EMA point in history. For rendering, retain the first original
// vertex per absolute 100ms interval (0.9px at 1080px), every target transition and the exact
// live tip. Between transitions an exponential is monotone. Anchoring to
// monotonic time (never viewport pixels) locks older vertices as they scroll.
internal inline fun Channel.project(now: Double, width: Float, height: Float,
                                    vertex: (Float, Float, Boolean) -> Unit) {
    val points = history
    val gain = height * 70.0 / 76 / ceiling
    val pixels = width / WINDOW
    for (i in points.indices) {
        val p = points[i]
        if (i > 0 && i < points.lastIndex && !p.start && !p.transition && !points[i + 1].start &&
            (p.at * 10).toLong() == (points[i - 1].at * 10).toLong()) continue
        vertex(((p.at - (now - WINDOW)) * pixels).toFloat(), (height - gain * p.value).toFloat(), i == 0 || p.start)
    }
}

// Discrete bucket API for historical series only. Never feed its filtered
// samples into LiveRates: that would smooth the scheduler input twice.
class Rates {
    private val raw = arrayOfNulls<Sample>(120)
    private val filtered = arrayOfNulls<Sample>(120)
    private val decay = exp(-1.0 / SMOOTH)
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
