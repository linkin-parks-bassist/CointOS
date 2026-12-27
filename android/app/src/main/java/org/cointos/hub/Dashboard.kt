package org.cointos.hub

import android.os.SystemClock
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
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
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
    val owner = LocalLifecycleOwner.current
    var attempt by remember { mutableIntStateOf(0) }
    var failure by remember { mutableStateOf<String?>(null) }
    var frame by remember { mutableStateOf<Metrics?>(null) }
    LaunchedEffect(owner, attempt) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            failure = null
            frame = null
            while (isActive) {
                val start = SystemClock.elapsedRealtime()
                val result = try {
                    hub.request("metrics") { hub.server.metrics() }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    failure = e.connectionHint()
                    break
                }
                frame = result
                val now = SystemClock.elapsedRealtime()
                val s = result.sample
                if (s != null) {
                    hub.rates = hub.rates.advance(s.at, s)
                    hub.lastSampleMs = now
                } else if (hub.lastSampleMs != 0L) {
                    val last = hub.rates.samples.lastOrNull()
                    if (last != null) hub.rates = hub.rates.advance(last.at + (now - hub.lastSampleMs) / 1000)
                }
                delay((1000 - (now - start)).coerceAtLeast(50))
            }
        }
    }
    LazyColumn(Modifier.fillMaxSize(), state, contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("Dashboard", style = type.headlineMedium, fontWeight = FontWeight.Bold)
                    Text("${hub.server.host} · Local inference", style = type.bodyMedium, color = colors.onSurfaceVariant)
                }
                Refresh(hub.loading, "Refresh dashboard") { hub.refreshRoster(); attempt++ }
            }
        }
        if (failure != null) item {
            Notice("Live metrics unavailable. ${failure.orEmpty()}", { attempt++ }, hub::diagnose)
        }
        item {
            val data = frame
            when {
                failure != null -> Unit
                data == null -> LinearProgressIndicator(Modifier.fillMaxWidth())
                else -> RatePanel(hub.rates, data.sample != null)
            }
        }
        if (failure == null && frame != null) item { Hardware(frame?.gauges) }
        hub.rosterError?.let { item { Notice("Agent status unavailable. $it", hub::refreshRoster, hub::diagnose) } }
        item { Fleet(hub) }
    }
}

@Composable
private fun RatePanel(rates: Rates, available: Boolean) {
    val points = remember(rates) { rates.smooth() }
    Column(Modifier.fillMaxWidth().background(Brush.linearGradient(listOf(Color(0xFF112E35), Color(0xFF161B30))), RoundedCornerShape(26.dp))
        .padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("Throughput", Modifier.weight(1f), color = Color.White, style = type.titleMedium, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.size(7.dp).background(if (available) mint else muted, CircleShape))
            Text(if (available) "Live" else "No sample", color = if (available) mint else muted, style = type.labelMedium)
        }
        RateChart("Decode", mint, points, rates.end, available, 30.0) { it.decode }
        RateChart("Prefill", iris, points, rates.end, available, 250.0) { it.prefill }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            listOf("2 min ago", "1 min", "Now").forEach { Text(it, color = muted, style = type.labelSmall) }
        }
    }
}

private fun rate(value: Double?) = when {
    value == null -> "—"
    value >= 100 -> "%,.0f".format(value)
    else -> "%.1f".format(value)
}

@Composable
private fun RateChart(label: String, ink: Color, points: List<Sample>, end: Long, available: Boolean,
                      floor: Double, value: (Sample) -> Double) {
    val peak = points.maxOfOrNull(value)
    val current = if (available) points.lastOrNull()?.let(value) else null
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, color = ink, style = type.labelLarge)
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(rate(current), color = Color.White, style = type.headlineMedium, fontWeight = FontWeight.SemiBold)
            Text("tok/s", Modifier.weight(1f), color = muted, style = type.labelMedium)
            Text("Peak ${rate(peak)}", color = muted, style = type.labelMedium)
        }
        Canvas(Modifier.fillMaxWidth().height(76.dp).padding(horizontal = 4.dp, vertical = 5.dp).semantics {
            contentDescription = "$label over two minutes, peak ${rate(peak)} tokens per second"
        }) {
            val w = size.width
            val h = size.height
            val scale = maxOf(floor, (peak ?: 0.0) * 1.15)
            for (i in 0..4) drawLine(Color.White.copy(.10f), Offset(w*i/4, 0f), Offset(w*i/4, h), 1.dp.toPx())
            drawLine(Color.White.copy(.24f), Offset(0f, h), Offset(w, h), 1.dp.toPx())
            var i = 0
            while (i < points.size) {
                val path = Path()
                val first = i
                fun x(index: Int) = w * (119 - (end - points[index].at)) / 119f
                var tip: Offset
                do {
                    tip = Offset(x(i), h * (1 - value(points[i]) / scale).toFloat())
                    if (i == first) path.moveTo(tip.x, tip.y) else path.lineTo(tip.x, tip.y)
                    i++
                } while (i < points.size && points[i].at == points[i - 1].at + 1)
                drawPath(path, ink, style = Stroke(2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
                path.lineTo(tip.x, h); path.lineTo(x(first), h); path.close()
                drawPath(path, Brush.verticalGradient(listOf(ink.copy(.4f), ink.copy(.02f))))
                if (i == first + 1 || i == points.size) drawCircle(ink, 3.dp.toPx(), tip)
            }
        }
    }
}

private fun gib(bytes: Long?) = bytes?.let { "%.1f GiB".format(it / 1073741824.0) } ?: "—"

@Composable
private fun Hardware(g: Gauges?) {
    Column(Modifier.fillMaxWidth().background(colors.surfaceContainer, RoundedCornerShape(24.dp)).padding(18.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Hardware", style = type.titleMedium, fontWeight = FontWeight.Bold)
        Gauge("GPU", g?.busy?.let { "${it.roundToInt()}% busy" } ?: "Unavailable", g?.busy?.toFloat()?.div(100f),
            if ((g?.temperature ?: 0.0) >= 90) Tone.Waiting.ink() else Tone.Ready.ink())
        val sensors = listOfNotNull(g?.temperature?.let { "${it.roundToInt()} °C" }, g?.power?.let { "${it.roundToInt()} W" },
            g?.clockMHz?.let { "${it.roundToInt()} MHz" })
        if (sensors.isNotEmpty()) Text(sensors.joinToString("   ·   "), style = type.bodySmall, color = colors.onSurfaceVariant)
        HorizontalDivider()
        Gauge("Memory", if (g?.occupied == null) "Unavailable" else "${gib(g.occupied)} / ${gib(g.total)}", g?.fraction,
            when {
                (g?.fraction ?: 0f) > .95f -> colors.error
                (g?.fraction ?: 0f) > .85f -> Tone.Waiting.ink()
                else -> Tone.Working.ink()
            })
        if (g?.resident != null) Text(if (g.used != null) "Includes cache · ${gib(g.used)} in use" else "Includes cache", style = type.bodySmall, color = colors.onSurfaceVariant)
        HorizontalDivider()
        val room = g?.headroom
        Text("GPU admission headroom", style = type.labelLarge, color = colors.onSurfaceVariant)
        Text(gib(room), style = type.titleLarge, color = when {
            room == null -> colors.onSurfaceVariant
            room < 0 -> colors.error
            room < 4294967296L -> Tone.Waiting.ink()
            else -> colors.onSurface
        })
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
private fun Fleet(hub: Hub) {
    val groups = remember(hub.agents, hub.summary) {
        hub.agents.map { it.first }.filterNot { it.archived }
            .groupBy { hub.summary?.phases?.get(it.id)?.actual ?: it.state }
            .toSortedMap(compareBy<String> { tone(it).ordinal }.thenBy { it })
    }
    if (groups.isEmpty()) return
    Column(Modifier.fillMaxWidth().background(colors.surfaceContainerLow, RoundedCornerShape(24.dp)).padding(18.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("Agents & jobs", style = type.titleMedium, fontWeight = FontWeight.Bold)
        Text("Snapshot ${hub.rosterTime?.let(::clock).orEmpty()} · Tap a name to chat", style = type.labelMedium, color = colors.onSurfaceVariant)
        Row(Modifier.fillMaxWidth().height(12.dp), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
            groups.forEach { (phase, people) ->
                Spacer(Modifier.weight(people.size.toFloat()).fillMaxHeight().background(tone(phase).ink(), CircleShape))
            }
        }
        groups.forEach { (phase, people) ->
            Text("${phase.replaceFirstChar { it.uppercase() }} · ${people.size}", color = tone(phase).ink(), style = type.labelLarge)
            LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                items(people, key = { it.id }) { person -> AssistChip({ hub.select(person) }, { Text(person.title, Modifier.widthIn(max = 210.dp), maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis) }, leadingIcon = { Avatar(person, 24) }) }
            }
        }
    }
}
