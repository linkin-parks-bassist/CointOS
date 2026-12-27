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
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import kotlinx.coroutines.flow.collectLatest
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*
import kotlin.math.roundToInt

private fun displayNow() = SystemClock.elapsedRealtimeNanos() / 1e9

@Composable
fun Dashboard(hub: Hub, state: LazyListState) {
    var attempt by remember { mutableIntStateOf(0) }
    LazyColumn(Modifier.fillMaxSize(), state, contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("Dashboard", style = type.titleLarge)
                    Text(hub.server.host, style = type.bodySmall, color = colors.onSurfaceVariant)
                }
                Sync(hub.loading, "Sync dashboard") { hub.loadRoster(); attempt++ }
            }
        }
        item("telemetry") { key(attempt) { Telemetry(hub, state) } }
        hub.rosterError?.let { item { Notice("Agent status unavailable. $it", hub::loadRoster, hub::diagnose) } }
        hub.summary?.timers?.let { timers ->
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
    var gauges by remember { mutableStateOf<Gauges?>(null) }
    LaunchedEffect(owner, attempt) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            snapshotFlow { state.layoutInfo.visibleItemsInfo.any { it.key == "telemetry" } }.collectLatest { visible ->
                if (!visible) return@collectLatest
                failure = null
                while (currentCoroutineContext().isActive) {
                    val start = SystemClock.elapsedRealtime()
                    val result = try {
                        hub.request { hub.server.gauges() }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        failure = if (e is HttpFailure && e.status == 404) "" else e.connectionHint()
                        gauges = null
                        delay(3000)
                        continue
                    }
                    val now = SystemClock.elapsedRealtime()
                    failure = null
                    gauges = result
                    delay((1000 - (now - start)).coerceAtLeast(50))
                }
            }
        }
    }
    if (failure != null) {
        if (!failure.isNullOrEmpty()) Notice("Live metrics unavailable. $failure", { attempt++ }, hub::diagnose)
    }
    // Read each stream in its own restart scope, outside the list and toolbar.
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        ChartSlot(hub.rates, hub.rateFrame)
        GaugeSlot { gauges }
    }
}

@Composable
private fun GaugeSlot(read: () -> Gauges?) { read()?.let { Hardware(it) } }

@Composable
internal fun RateFeed(hub: Hub) {
    val owner = LocalLifecycleOwner.current
    val server = hub.server
    val rates = hub.rates
    val frame = hub.rateFrame
    LaunchedEffect(owner, server) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            // Only the graphics layer observes this clock. Use vsync time (not
            // callback arrival time) in the same elapsed clock as rate input.
            val offset = SystemClock.elapsedRealtimeNanos() - System.nanoTime()
            val animation = launch {
                while (isActive) withFrameNanos { stamp ->
                    val now = maxOf(frame.doubleValue, (stamp + offset) / 1e9)
                    rates.draw(now)
                    frame.doubleValue = now
                }
            }
            try {
                var backoff = 500L
                while (isActive) {
                    try {
                        server.liveRates().collect {
                            rates.ingest(displayNow(), it)
                            hub.connectedRates = true
                            backoff = 500L
                        }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (_: Exception) {
                        rates.offline(displayNow())
                        hub.connectedRates = false
                        delay(backoff)
                        backoff = (backoff * 2).coerceAtMost(5000)
                    }
                }
            } finally {
                animation.cancel()
                rates.offline(displayNow())
                hub.connectedRates = false
            }
        }
    }
}

@Composable
internal fun HomeRates(hub: Hub) {
    val connected = hub.connectedRates
    val rates = hub.rates
    Column(Modifier.padding(horizontal = 16.dp, vertical = 6.dp).fillMaxWidth()
        .background(colors.surfaceContainerLow, RoundedCornerShape(22.dp))
        .padding(horizontal = 16.dp, vertical = 14.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            HomeMeter("Generating", colors.primary, rates.decode, connected)
            HomeMeter("Reading", colors.secondary, rates.prefill, connected)
        }
        Spacer(Modifier.height(10.dp))
        Plot(rates, hub.rateFrame, colors.primary, colors.secondary, Modifier.height(88.dp))
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("2 min ago", style = type.labelSmall, color = colors.onSurfaceVariant)
            Text(if (connected) "Now" else "Connecting…", style = type.labelSmall, color = colors.onSurfaceVariant)
        }
    }
}

@Composable
private fun RowScope.HomeMeter(label: String, ink: Color, channel: Channel, connected: Boolean) {
    var value by remember { mutableStateOf("—") }
    // Pace text independently so the list does not remeasure at display rate.
    LaunchedEffect(channel, connected) {
        if (!connected) value = "—"
        else while (isActive) {
            value = rate(channel.value, true)
            delay(250)
        }
    }
    Column(Modifier.weight(1f).semantics(mergeDescendants = true) {}) {
        Text(label, color = ink, style = type.labelMedium, maxLines = 1)
        Text("$value tokens/s", style = type.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.fillMaxWidth())
    }
}

@Composable
private fun ChartSlot(rates: LiveRates, frame: DoubleState) {
    val mint = colors.primary
    val gold = colors.tertiary
    val muted = colors.onSurfaceVariant
    Column(Modifier.fillMaxWidth().background(colors.surfaceContainerLow, RoundedCornerShape(20.dp))
        .padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row {
            Meter("Generating", mint, rates, rates.decode, false, frame)
            Meter("Reading", gold, rates, rates.prefill, true, frame)
        }
        Plot(rates, frame, mint, gold, Modifier.height(140.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            listOf("−2 min", "−1 min", "Now").forEach { Text(it, color = muted, style = type.labelSmall) }
        }
    }
}

@Composable
private fun Plot(rates: LiveRates, frame: DoubleState, mint: Color, gold: Color, modifier: Modifier) {
    val grid = colors.outlineVariant
    Spacer(modifier.fillMaxWidth().graphicsLayer().semantics {
            contentDescription = "Generating and reading speeds over two minutes, independently scaled"
        }.clipToBounds().drawWithCache {
            val decode = Trace(mint)
            val prefill = Trace(gold)
            val stroke = Stroke(1.8.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
            onDrawBehind {
                val now = frame.doubleValue
                val w = size.width
                val h = size.height
                for (i in 1..3) drawLine(grid.copy(.45f), Offset(w*i/4, 0f), Offset(w*i/4, h), 1.dp.toPx())
                drawLine(grid, Offset(0f, h - .5.dp.toPx()), Offset(w, h - .5.dp.toPx()), 1.dp.toPx())
                decode.project(rates.decode, now, w, h)
                prefill.project(rates.prefill, now, w, h)
                drawPath(decode.fill, decode.brush)
                drawPath(prefill.fill, prefill.brush)
                drawPath(decode.line, mint, style = stroke)
                drawPath(prefill.line, gold, style = stroke)
            }
        })
}

private class Trace(ink: Color) {
    val line = Path()
    val fill = Path()
    val brush = Brush.verticalGradient(listOf(ink.copy(.24f), ink.copy(.02f)))

    fun project(channel: Channel, now: Double, w: Float, h: Float) {
        line.reset()
        fill.reset()
        var last = 0f
        var started = false
        channel.project(now, w, h) { x, y, start ->
            if (start) {
                if (started) { fill.lineTo(last, h); fill.close() }
                started = true
                line.moveTo(x, y)
                fill.moveTo(x, h)
            } else line.lineTo(x, y)
            fill.lineTo(x, y)
            last = x
        }
        if (started) { fill.lineTo(last, h); fill.close() }
    }
}

@Composable
private fun RowScope.Meter(label: String, ink: Color, rates: LiveRates, channel: Channel,
                           compact: Boolean, frame: DoubleState) {
    // Keep the unit and legend anchored when the number gains a digit.
    val text by remember(channel) { derivedStateOf(structuralEqualityPolicy()) {
        frame.doubleValue
        if (!rates.known) "—" else rate(channel.value, compact)
    } }
    val caption by remember(channel) { derivedStateOf(structuralEqualityPolicy()) {
        frame.doubleValue
        when {
            channel.peak >= LIVE -> "Peak ${rate(channel.peak, true)}"
            !rates.known -> "Waiting for data"
            else -> "Idle"
        }
    } }
    val live by remember(channel) { derivedStateOf(structuralEqualityPolicy()) { frame.doubleValue; channel.value >= LIVE } }
    Column(Modifier.weight(1f).semantics(mergeDescendants = true) {}, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Spacer(Modifier.size(8.dp).background(ink, CircleShape))
            Text(label, style = type.labelLarge)
        }
        Text(text, style = type.headlineMedium, color = if (live) ink else colors.onSurfaceVariant,
            maxLines = 1, modifier = Modifier.heightIn(min = with(androidx.compose.ui.platform.LocalDensity.current) { 30.sp.toDp() }),
            autoSize = remember { androidx.compose.foundation.text.TextAutoSize.StepBased(
                minFontSize = 14.sp, maxFontSize = 24.sp, stepSize = 2.sp) })
        Text("tokens/sec", style = type.labelMedium, color = colors.onSurfaceVariant)
        Text(caption, style = type.labelMedium, color = colors.onSurfaceVariant)
    }
}

private fun gb(bytes: Long) = "%.1f GB".format(bytes / 1e9)

@Composable
private fun Hardware(g: Gauges) {
    val used = g.used ?: g.resident
    if (g.busy == null && (used == null || g.total == null || g.total <= 0)) return
    Column(Modifier.fillMaxWidth().background(colors.surfaceContainerLow, RoundedCornerShape(20.dp))
        .padding(16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        g.busy?.let { busy ->
            val temp = g.temperature?.let { " · ${it.roundToInt()} °C" }.orEmpty()
            Gauge("GPU usage", "${busy.roundToInt()}%$temp", busy.toFloat() / 100f,
                if ((g.temperature ?: 0.0) >= 90) Tone.Waiting.ink() else Tone.Ready.ink())
        }
        if (used != null && g.total != null && g.total > 0) {
            val free = (g.total - used).coerceIn(0, g.total)
            Gauge("Free RAM", "${gb(free)} of ${gb(g.total)}", free.toFloat() / g.total, Tone.Working.ink())
        }
    }
}

@Composable
private fun Gauge(label: String, detail: String, fraction: Float, ink: Color) {
    Column(Modifier.semantics(mergeDescendants = true) {}, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(label, Modifier.weight(1f), style = type.labelLarge)
            Text(detail, style = type.titleSmall, color = ink)
        }
        val fill = animateFloatAsState(fraction.coerceIn(0f, 1f), tween(550))
        val track = colors.outlineVariant
        val gradient = Brush.horizontalGradient(listOf(ink.copy(.56f), ink))
        Canvas(Modifier.fillMaxWidth().height(12.dp)) {
            val r = size.height / 2
            val start = Offset(r, r)
            val end = Offset(r + (size.width - 2*r) * fill.value, r)
            drawLine(track, start, Offset(size.width - r, r), r, StrokeCap.Round)
            drawLine(gradient, start, end, r, StrokeCap.Round)
            drawCircle(ink, r, end)
            drawCircle(track, r * .45f, end)
        }
    }
}

@Composable
private fun Schedules(timers: List<Timer>, open: Boolean, toggle: () -> Unit) {
    val visible = timers.take(if (open) 8 else 1)
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(20.dp))
        .background(colors.surfaceContainerLow).clickable(enabled = timers.isNotEmpty(), onClick = toggle)
        .semantics { if (timers.isNotEmpty()) stateDescription = if (open) "Expanded" else "Collapsed" }
        .animateContentSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        CompositionLocalProvider(LocalContentColor provides colors.onSurface) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Symbol(Glyph.Clock, "Upcoming schedules in device time", colors.primary, 18)
                Text("Schedules", style = type.titleSmall)
                if (timers.isNotEmpty()) {
                    Text(if (open && timers.size > 8) "8 / ${timers.size}" else "${timers.size}", Modifier.weight(1f), style = type.labelLarge)
                    Box(Modifier.rotate(if (open) 180f else 0f)) { Symbol(Glyph.Down, if (open) "Hide schedules" else "Show schedules", size = 18) }
                }
            }
            if (open && timers.isNotEmpty()) Text(java.time.ZoneId.systemDefault().id, style = type.labelSmall, color = colors.onSurfaceVariant)
            if (timers.isEmpty()) Text("Nothing scheduled", color = colors.onSurfaceVariant, style = type.bodyMedium)
            visible.forEach { timer ->
                HorizontalDivider(color = colors.outlineVariant)
                Column {
                    Text(timer.label.ifBlank { timer.id }, style = type.titleMedium, maxLines = if (open) Int.MAX_VALUE else 1, overflow = TextOverflow.Ellipsis)
                    Text(timer.due?.let { "${day(it)} · ${clock(it)}" } ?: "Time pending", style = type.bodyMedium, color = colors.primary)
                    if (open && timer.label.isNotBlank() && timer.id != timer.label) Text(timer.id, style = type.bodySmall)
                }
            }
        }
    }
}
