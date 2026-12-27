package org.cointos.hub

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import java.time.*
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle

val colors @Composable get() = MaterialTheme.colorScheme
val type @Composable get() = MaterialTheme.typography

enum class Glyph(val path: String) {
    Graph("M3 4v16h18 M6 14l5-6 4 4 6-8"),
    Refresh("M20 4v6h-6 M20 10a8.3 8.3 0 1 0 -1 6"),
    Search("M17 10a7 7 0 1 1 -14 0a7 7 0 1 1 14 0 M15 15l6 6"),
    Close("M6 6l12 12M6 18L18 6"),
    Back("M20 12H4M11 5l-7 7 7 7"),
    Chevron("M9 6l6 6-6 6"),
    Down("M6 9l6 6 6-6"),
    Clock("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 7v5l3 2"),
    Branch("M5 4v10q0 3 3 3h12M16 13l4 4-4 4"),
    Chat("M7 4H17Q21 4 21 8V14Q21 18 17 18H10L4 21V8Q4 4 7 4M9 10H16M9 13H13"),
    Send("M12 20V4M5 11l7-7 7 7"),
    Latest("M12 4v16M5 13l7 7 7-7"),
    Check("M4 13l5 5L20 6"),
    Alert("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 7v6M12 16v.1"),
    Info("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 11v6M12 7v.1")
}

@Composable
fun Symbol(glyph: Glyph, label: String? = null, tint: Color = LocalContentColor.current, size: Int = 22) {
    val path = remember(glyph) { PathParser().parsePathString(glyph.path).toPath() }
    Canvas(Modifier.size(size.dp).semantics { if (label != null) contentDescription = label }) {
        scale(this.size.width / 24, pivot = androidx.compose.ui.geometry.Offset.Zero) {
            drawPath(path, tint, style = Stroke(2f, cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
    }
}

@Composable
fun Refresh(busy: Boolean, label: String, action: () -> Unit) {
    IconButton(action, enabled = !busy) {
        if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
        else Symbol(Glyph.Refresh, label)
    }
}

@Composable
fun Tone.ink(): Color {
    val dark = isSystemInDarkTheme()
    return when (this) {
        Tone.Working -> if (dark) Color(0xFF97CDFF) else Color(0xFF125B9E)
        Tone.Ready -> if (dark) Color(0xFF74E1BD) else Color(0xFF006953)
        Tone.Waiting -> if (dark) Color(0xFFFFCB82) else Color(0xFF854B00)
        Tone.Trouble -> colors.error
        Tone.Quiet -> colors.onSurfaceVariant
    }
}

@Composable
fun Avatar(agent: Agent, diameter: Int = 44) {
    val hue = Math.floorMod(agent.id.hashCode(), 360).toFloat()
    val dark = isSystemInDarkTheme()
    val bg = Color.hsl(hue, .48f, if (dark) .23f else .90f)
    val fg = Color.hsl(hue, .60f, if (dark) .83f else .25f)
    Box(Modifier.size(diameter.dp).background(bg, if (agent.parent == null) CircleShape else RoundedCornerShape(14.dp)),
        contentAlignment = Alignment.Center) {
        if (agent.parent != null) Symbol(Glyph.Branch, tint = fg, size = 19)
        else Text(agent.title.trim().take(1).uppercase(), color = fg, style = type.titleMedium, fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

@Composable
fun Placeholder(icon: Glyph, title: String, hint: String, action: String? = null, onClick: () -> Unit = {}, diagnose: (() -> Unit)? = null) {
    Box(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(Modifier.size(64.dp).background(colors.primaryContainer, CircleShape), contentAlignment = Alignment.Center) {
                Symbol(icon, tint = colors.onPrimaryContainer, size = 30)
            }
            Text(title, style = type.titleLarge, textAlign = TextAlign.Center)
            Text(hint, style = type.bodyMedium, color = colors.onSurfaceVariant, textAlign = TextAlign.Center)
            if (action != null) FilledTonalButton(onClick) { Text(action) }
            if (diagnose != null) TextButton(diagnose) { Text("Diagnose") }
        }
    }
}

@Composable
fun Notice(text: String, retry: (() -> Unit)? = null, diagnose: (() -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().background(if (retry != null) colors.errorContainer else colors.surfaceContainer)
        .padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Symbol(Glyph.Alert, tint = if (retry != null) colors.onErrorContainer else Tone.Waiting.ink(), size = 18)
        Text(text, Modifier.weight(1f), style = type.bodySmall, color = if (retry != null) colors.onErrorContainer else colors.onSurface)
        Column {
            if (retry != null) TextButton(retry) { Text("Retry", color = colors.onErrorContainer) }
            if (diagnose != null) TextButton(diagnose) { Text("Diagnose") }
        }
    }
}

fun local(ms: Long): ZonedDateTime = Instant.ofEpochMilli(ms).atZone(ZoneId.systemDefault())
fun clock(ms: Long): String = local(ms).format(DateTimeFormatter.ofLocalizedTime(FormatStyle.SHORT))
fun day(ms: Long, today: LocalDate = LocalDate.now()): String = when (val date = local(ms).toLocalDate()) {
    today -> "Today"
    today.minusDays(1) -> "Yesterday"
    today.plusDays(1) -> "Tomorrow"
    else -> date.format(DateTimeFormatter.ofLocalizedDate(FormatStyle.MEDIUM))
}
