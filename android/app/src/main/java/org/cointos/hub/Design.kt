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
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.text.TextStyle
import java.time.*
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle

val colors @Composable get() = MaterialTheme.colorScheme
val type @Composable get() = MaterialTheme.typography

val Night = darkColorScheme(
    primary = Color(0xFF69E4C7), onPrimary = Color(0xFF062D2A),
    primaryContainer = Color(0xFF15423F), onPrimaryContainer = Color(0xFFD3FFF4),
    secondary = Color(0xFF9BC8FF), onSecondary = Color(0xFF102B45),
    secondaryContainer = Color(0xFF1B393F), onSecondaryContainer = Color(0xFF96F1DD),
    tertiary = Color(0xFFF7C65A), onTertiary = Color(0xFF382500),
    surface = Color(0xFF0B1119), onSurface = Color(0xFFEAF1F8),
    surfaceContainerLowest = Color(0xFF080D14), surfaceContainerLow = Color(0xFF121C28),
    surfaceContainer = Color(0xFF192635), surfaceContainerHigh = Color(0xFF203040),
    surfaceContainerHighest = Color(0xFF29394A), onSurfaceVariant = Color(0xFFACBDCE),
    outline = Color(0xFF72859A), outlineVariant = Color(0xFF2B3C4C),
    error = Color(0xFFFFA6AC), errorContainer = Color(0xFF49242F), onErrorContainer = Color(0xFFFFDADB)
)

private fun face(size: Int, line: Int, weight: FontWeight = FontWeight.Normal, tracking: Float = 0f) =
    TextStyle(fontSize = size.sp, lineHeight = line.sp, fontWeight = weight,
        letterSpacing = tracking.sp, fontFeatureSettings = "tnum")

val HubType = Typography(
    headlineMedium = face(24, 30, FontWeight.SemiBold, -.45f),
    headlineSmall = face(19, 25, FontWeight.Medium),
    titleLarge = face(20, 26, FontWeight.SemiBold, -.35f),
    titleMedium = face(15, 20, FontWeight.SemiBold, -.1f),
    titleSmall = face(14, 20, FontWeight.SemiBold),
    bodyLarge = face(14, 20), bodyMedium = face(13, 19), bodySmall = face(12, 17),
    labelLarge = face(14, 20, FontWeight.Medium), labelMedium = face(12, 17, FontWeight.Medium, .15f),
    labelSmall = face(11, 16, FontWeight.Medium, .25f)
)

enum class Glyph(val path: String) {
    Settings("M3 7h4m5 0h9M3 17h9m5 0h4M7 7a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M12 17a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0"),
    More("M5 12h.7 M11.65 12h.7 M18.3 12h.7"),
    Server("M3 3H21V10H3Z M3 14H21V21H3Z M7 6.5h1M7 17.5h1"),
    DoubleDown("M6 6l6 6 6-6M6 13l6 6 6-6"),
    DoubleUp("M6 11l6-6 6 6M6 18l6-6 6 6"),
    Eye("M2 12Q12 -3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1 -6 0a3 3 0 1 1 6 0"),
    Target("M20 12a8 8 0 1 1 -16 0a8 8 0 1 1 16 0M15 12a3 3 0 1 1 -6 0a3 3 0 1 1 6 0"),
    Archive("M3 4H21V8H3ZM5 8V20H19V8M10 12H14"),
    Draft("M4 16L16 4L20 8L8 20H4ZM13 7L17 11"),
    Graph("M3 4v16h18 M6 14l5-6 4 4 6-8"),
    Sync("M20 4v6h-6 M20 10a8.3 8.3 0 1 0 -1 6"),
    Search("M17 10a7 7 0 1 1 -14 0a7 7 0 1 1 14 0 M15 15l6 6"),
    Close("M6 6l12 12M6 18L18 6"),
    Back("M20 12H4M11 5l-7 7 7 7"),
    Chevron("M9 6l6 6-6 6"),
    Down("M6 9l6 6 6-6"),
    Clock("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 7v5l3 2"),
    Branch("M5 4v10q0 3 3 3h12M16 13l4 4-4 4"),
    Chat("M7 4H17Q21 4 21 8V14Q21 18 17 18H10L4 21V8Q4 4 7 4M9 10H16M9 13H13"),
    Attach("M20 11L11 20A6 6 0 0 1 3 12L12 3A4 4 0 0 1 18 9L9 18A2 2 0 0 1 6 15L15 6"),
    Send("M12 20V4M5 11l7-7 7 7"),
    Latest("M12 4v16M5 13l7 7 7-7"),
    Skip("M5 12H19"),
    Check("M4 13l5 5L20 6"),
    Alert("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 7v6M12 16v.1"),
    Info("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 11v6M12 7v.1")
}

@Composable
fun Symbol(glyph: Glyph, label: String? = null, tint: Color = LocalContentColor.current, size: Int = 22) {
    val path = remember(glyph) { PathParser().parsePathString(glyph.path).toPath() }
    Canvas(Modifier.size(size.dp).semantics { if (label != null) contentDescription = label }) {
        scale(this.size.width / 24, pivot = androidx.compose.ui.geometry.Offset.Zero) {
            drawPath(path, tint, style = Stroke(1.8f, cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Hint(label: String, content: @Composable () -> Unit) {
    TooltipBox(positionProvider = TooltipDefaults.rememberTooltipPositionProvider(TooltipAnchorPosition.Above),
        tooltip = { PlainTooltip { Text(label) } }, state = rememberTooltipState(), content = content)
}

@Composable
fun Action(icon: Glyph, label: String, busy: Boolean = false, state: String? = null, action: () -> Unit) {
    Hint(label) {
        IconButton(action, Modifier.semantics {
            contentDescription = label
            if (busy) stateDescription = "Loading" else if (state != null) stateDescription = state
        }, enabled = !busy) {
            if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
            else Symbol(icon)
        }
    }
}

@Composable
fun Sync(busy: Boolean, label: String, action: () -> Unit) = Action(Glyph.Sync, label, busy, action = action)

@Composable
fun StatusDot(state: String, role: String = "Status") {
    val description = phaseName(state)
    Hint("$role: $description") {
        Spacer(Modifier.size(10.dp).background(tone(state).ink(), CircleShape).semantics {
            contentDescription = role
            stateDescription = description
        })
    }
}

@Composable
fun Tone.ink(): Color {
    return when (this) {
        Tone.Working -> colors.secondary
        Tone.Ready -> colors.primary
        Tone.Waiting -> colors.tertiary
        Tone.Trouble -> colors.error
        Tone.Quiet -> colors.onSurfaceVariant
    }
}

@Composable
fun Avatar(agent: Agent, diameter: Int = 44) {
    val fg = if (agent.parent != null) colors.onSurfaceVariant else colors.secondary
    val bg = Brush.linearGradient(listOf(fg.copy(.22f), fg.copy(.06f)))
    Box(Modifier.size(diameter.dp).background(bg, if (agent.parent == null) CircleShape else RoundedCornerShape(12.dp)),
        contentAlignment = Alignment.Center) {
        if (agent.parent != null) Symbol(Glyph.Branch, tint = fg, size = 19)
        else Text(agent.title.trim().take(1).uppercase(), color = fg, style = type.titleMedium, fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

@Composable
fun Placeholder(icon: Glyph, title: String, hint: String = "", action: String? = null, onClick: () -> Unit = {}, diagnose: (() -> Unit)? = null) {
    Box(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(Modifier.size(80.dp).background(Brush.radialGradient(listOf(colors.primary.copy(.19f),
                colors.primary.copy(.03f))), CircleShape).border(1.dp, colors.primary.copy(.17f), CircleShape), contentAlignment = Alignment.Center) {
                Symbol(icon, tint = colors.primary, size = 32)
            }
            Text(title, style = type.titleLarge, textAlign = TextAlign.Center)
            if (hint.isNotBlank()) Text(hint, style = type.bodyMedium, color = colors.onSurfaceVariant, textAlign = TextAlign.Center)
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
