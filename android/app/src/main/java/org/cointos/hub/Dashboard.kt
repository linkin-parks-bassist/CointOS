package org.cointos.hub

import android.os.SystemClock
import androidx.compose.animation.animateContentSize
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.tween
import kotlinx.coroutines.flow.collectLatest
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*
import kotlin.math.roundToInt

private val mint = Color(0xFF70E7CE)
private val iris = Color(0xFFC1B1FF)
private val muted = Color(0xFFBDCED7)

@Composable
fun Dashboard(hub: Hub, state: LazyListState) {
    var attempt by remember { mutableIntStateOf(0) }
    LazyColumn(Modifier.fillMaxSize(), state, contentPadding = PaddingValues(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(hub.server.host, Modifier.weight(1f), style = type.titleSmall, fontWeight = FontWeight.Bold)
                Sync(hub.loading, "Sync dashboard") { hub.loadRoster(); attempt++ }
            }
        }
        item("telemetry") { key(attempt) { Telemetry(hub, state) } }
        hub.rosterError?.let { item { Notice("Agent status unavailable. $it", hub::loadRoster, hub::diagnose) } }
        hub.summary?.timers?.takeIf { it.isNotEmpty() }?.let { timers ->
            item { Schedules(timers, hub.schedulesOpen) { hub.schedulesOpen = !hub.schedulesOpen } }
        }
        hub.summaryError?.let { item { Notice(it, hub::loadRoster, hub::diagnose) } }
    }
}

@Composable
private fun Telemetry(hub: Hub, state: LazyListState) {
    val owner = LocalLifecycleOwner.current
    var attempt by remember { mutableIntStateOf(0) }
    var failure by remember { mutableStateOf<String?>(null) }
    var chart by remember { mutableStateOf<Pair<Plot, Boolean>?>(null) }
    var gauges by remember { mutableStateOf<Gauges?>(null) }
    LaunchedEffect(owner, attempt) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            snapshotFlow { state.layoutInfo.visibleItemsInfo.any { it.key == "telemetry" } }.collectLatest { visible ->
                if (!visible) return@collectLatest
                failure = null
                while (isActive) {
                    val start = SystemClock.elapsedRealtime()
                    val result = try {
                        hub.request { hub.server.metrics() }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        failure = if (e is HttpFailure && e.status == 404) "" else e.connectionHint()
                        break
                    }
                    val now = SystemClock.elapsedRealtime()
                    val sample = result.sample
                    if (sample != null) {
                        hub.rates.advance(sample.at, sample)
                        hub.lastSampleMs = now
                        hub.lastSampleAt = sample.at
                    } else if (hub.lastSampleMs != 0L) {
                        hub.rates.advance(hub.lastSampleAt + (now - hub.lastSampleMs) / 1000)
                    }
                    chart = hub.rates.plot() to (sample != null)
                    gauges = result.gauges
                    delay((1000 - (now - start)).coerceAtLeast(50))
                }
            }
        }
    }
    if (failure != null) {
        if (!failure.isNullOrEmpty()) Notice("Live metrics unavailable. $failure", { attempt++ }, hub::diagnose)
        return
    }
    // Read each stream in its own restart scope, outside the list and toolbar.
    ChartSlot { chart }
    GaugeSlot { gauges }
}

@Composable
private fun GaugeSlot(read: () -> Gauges?) { read()?.let { Hardware(it) } }

@Composable
private fun ChartSlot(read: () -> Pair<Plot, Boolean>?) {
    val (plot, available) = read() ?: return LinearProgressIndicator(Modifier.fillMaxWidth())
    val shift = remember { Animatable(0f) }
    var previous by remember { mutableLongStateOf(plot.end) }
    LaunchedEffect(plot.end) {
        val delta = plot.end - previous
        previous = plot.end
        shift.snapTo(if (delta in 1..2) delta.toFloat() else 0f)
        shift.animateTo(0f, tween(980, easing = LinearEasing))
    }
    Column(Modifier.fillMaxWidth().background(Brush.linearGradient(listOf(Color(0xFF112E35), Color(0xFF161B30))), RoundedCornerShape(26.dp))
        .padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        val latest = plot.runs.lastOrNull()?.lastOrNull()
        val idle = available && latest != null && latest.decode < .05 && latest.prefill < .05
        val status = when {
            !available -> "Waiting for data"
            idle -> "Idle"
            else -> null
        }
        RateChart("Generating speed", mint, plot, shift, plot.decodePeak, available, 30.0, status) { it.decode }
        RateChart("Reading speed", iris, plot, shift, plot.prefillPeak, available, 250.0) { it.prefill }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            listOf("−2 min", "−1 min", "Now").forEach { Text(it, color = muted, style = type.labelSmall) }
        }
    }
}

private fun rate(value: Double?) = when {
    value == null -> "—"
    value >= 100 -> "%,.0f".format(value)
    else -> "%.1f".format(value)
}

@Composable
private fun RateChart(label: String, ink: Color, plot: Plot, shift: Animatable<Float, *>, peakValue: Double,
                      available: Boolean, floor: Double, status: String? = null, value: (Sample) -> Double) {
    val peak = peakValue.takeIf { plot.runs.isNotEmpty() }
    val current = if (available) plot.runs.lastOrNull()?.last()?.let(value) else null
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, color = ink, style = type.labelLarge)
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(rate(current), color = Color.White, style = type.headlineMedium, fontWeight = FontWeight.SemiBold)
            Text("tokens/sec", Modifier.weight(1f), color = muted, style = type.labelMedium)
            if (status != null) Text(status, color = muted, style = type.labelMedium)
        }
        Spacer(Modifier.fillMaxWidth().height(76.dp).padding(horizontal = 4.dp, vertical = 5.dp).semantics {
            contentDescription = "$label over two minutes, peak ${rate(peak)} tokens per second"
        }.clipToBounds().drawBehind {
            val w = size.width
            val h = size.height
            for (i in 0..4) drawLine(Color.White.copy(.10f), Offset(w*i/4, 0f), Offset(w*i/4, h), 1.dp.toPx())
            drawLine(Color.White.copy(.24f), Offset(0f, h), Offset(w, h), 1.dp.toPx())
        }.graphicsLayer {
            // Only the layer transform changes between samples, never the paths or text.
            compositingStrategy = CompositingStrategy.Offscreen
            translationX = size.width * shift.value / 119f
        }.drawWithCache {
            val w = size.width
            val h = size.height
            val scale = maxOf(floor, peakValue * 1.15)
            val line = Path()
            val fill = Path()
            val dots = ArrayList<Offset>()
            val brush = Brush.verticalGradient(listOf(ink.copy(.4f), ink.copy(.02f)))
            val stroke = Stroke(2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
            fun x(s: Sample) = w * (119 - (plot.end - s.at)) / 119f
            for (run in plot.runs) {
                fill.moveTo(x(run.first()), h)
                for (s in run) {
                    val y = h * (1 - value(s) / scale).toFloat()
                    if (s === run.first()) line.moveTo(x(s), y) else line.lineTo(x(s), y)
                    fill.lineTo(x(s), y)
                    if (run.size == 1 || s === plot.runs.last().last()) dots.add(Offset(x(s), y))
                }
                fill.lineTo(x(run.last()), h)
                fill.close()
            }
            onDrawBehind {
                drawPath(fill, brush)
                drawPath(line, ink, style = stroke)
                dots.forEach { drawCircle(ink, 3.dp.toPx(), it) }
            }
        })
    }
}

private fun gb(bytes: Long) = "%.1f GB".format(bytes / 1e9)

@Composable
private fun Hardware(g: Gauges) {
    Column(Modifier.fillMaxWidth().padding(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        g.busy?.let { busy ->
            val temp = g.temperature?.let { " · ${it.roundToInt()} °C" }.orEmpty()
            Gauge("GPU usage", "${busy.roundToInt()}%$temp", busy.toFloat() / 100f,
                if ((g.temperature ?: 0.0) >= 90) Tone.Waiting.ink() else Tone.Ready.ink())
        }
        val used = g.used ?: g.resident
        if (used != null && g.total != null && g.total > 0) {
            val free = (g.total - used).coerceIn(0, g.total)
            Gauge("Free RAM", "${gb(free)} of ${gb(g.total)}", free.toFloat() / g.total, Tone.Working.ink())
        }
    }
}

@Composable
private fun Gauge(label: String, detail: String, fraction: Float?, ink: Color) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f), style = type.labelLarge)
        Text(detail, style = type.bodyMedium)
    }
    if (fraction != null) Box(Modifier.fillMaxWidth().height(9.dp).background(colors.outlineVariant, CircleShape)) {
        Spacer(Modifier.fillMaxHeight().fillMaxWidth(fraction.coerceIn(0f, 1f)).background(ink, CircleShape))
    }
}

@Composable
private fun Schedules(timers: List<Timer>, open: Boolean, toggle: () -> Unit) {
    val visible = timers.take(if (open) 8 else 1)
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 2.dp).clip(RoundedCornerShape(14.dp))
        .background(colors.surfaceContainerLow).clickable(enabled = timers.isNotEmpty(), onClick = toggle)
        .semantics { if (timers.isNotEmpty()) stateDescription = if (open) "Expanded" else "Collapsed" }
        .animateContentSize().padding(10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        CompositionLocalProvider(LocalContentColor provides colors.onSurface) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Symbol(Glyph.Clock, "Upcoming schedules in device time", size = 18)
                if (timers.isNotEmpty()) {
                    Text(if (open && timers.size > 8) "8 / ${timers.size}" else "${timers.size}", Modifier.weight(1f), style = type.labelLarge)
                    if (open) Text(java.time.ZoneId.systemDefault().id, style = type.labelSmall)
                    Box(Modifier.rotate(if (open) 180f else 0f)) { Symbol(Glyph.Down, if (open) "Hide schedules" else "Show schedules", size = 18) }
                }
            }
            visible.forEach { timer ->
                Column {
                    Text(timer.label.ifBlank { timer.id }, style = type.titleMedium, maxLines = if (open) Int.MAX_VALUE else 1, overflow = TextOverflow.Ellipsis)
                    Text(timer.due?.let { "${day(it)} · ${clock(it)}" } ?: "Time pending", style = type.bodyMedium)
                    if (open && timer.label.isNotBlank() && timer.id != timer.label) Text(timer.id, style = type.bodySmall)
                }
            }
        }
    }
}
