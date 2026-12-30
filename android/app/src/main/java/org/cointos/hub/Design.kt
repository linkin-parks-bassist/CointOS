package org.cointos.hub

import androidx.compose.animation.*
import androidx.compose.animation.core.tween
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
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

val Matte = lightColorScheme(
    primary = Color(0xFF215B49), onPrimary = Color.White,
    primaryContainer = Color(0xFFD1EAE0), onPrimaryContainer = Color(0xFF153D30),
    secondary = Color(0xFF304F70), onSecondary = Color.White,
    secondaryContainer = Color(0xFFD9E6F4), onSecondaryContainer = Color(0xFF19344F),
    tertiary = Color(0xFF704B17), onTertiary = Color.White,
    background = Color(0xFFF7F8F6), onBackground = Color(0xFF192125),
    surface = Color(0xFFF7F8F6), onSurface = Color(0xFF192125),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color(0xFFF0F3F1),
    surfaceContainer = Color(0xFFE8EDEB), surfaceContainerHigh = Color(0xFFE1E7E5),
    surfaceContainerHighest = Color(0xFFD9E0DE), onSurfaceVariant = Color(0xFF424F53),
    surfaceVariant = Color(0xFFD9E0DE), surfaceTint = Color.Transparent,
    outline = Color(0xFF536064), outlineVariant = Color(0xFFBECAC6),
    error = Color(0xFF922F32), onError = Color.White,
    errorContainer = Color(0xFFFFE1DF), onErrorContainer = Color(0xFF661F23)
)

private fun face(size: Int, line: Int, weight: FontWeight = FontWeight.Normal, tracking: Float = 0f) =
    TextStyle(fontSize = size.sp, lineHeight = line.sp, fontWeight = weight,
        letterSpacing = tracking.sp, fontFeatureSettings = "tnum")

val HubType = Typography(
    headlineLarge = face(30, 36, FontWeight.Bold, -.5f),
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
    Mic("M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1 -6 0ZM5 10v1a7 7 0 0 0 14 0v-1M12 18v3M9 21h6"),
    Stop("M5 5H19V19H5Z"),
    Latest("M12 4v16M5 13l7 7 7-7"),
    Skip("M5 12H19"),
    Check("M4 13l5 5L20 6"),
    Alert("M21 12a9 9 0 1 1 -18 0a9 9 0 1 1 18 0M12 7v6M12 16v.1")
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

internal fun coinAvatarRes(agentId: String): Int? = when (agentId) {
    "cointelamateur" -> R.drawable.coin_amateur
    "cointelprofessional" -> R.drawable.coin_professional
    "cointelpersonal" -> R.drawable.coin_personal
    else -> null
}

@Composable
fun Avatar(agent: Agent, diameter: Int = 44) {
    val icon = coinAvatarRes(agent.id)
    if (icon != null) {
        Image(
            painter = painterResource(icon),
            contentDescription = "Avatar for ${agent.displayName}",
            modifier = Modifier.size(diameter.dp).clip(CircleShape),
            contentScale = ContentScale.Crop
        )
        return
    }
    val fg = if (agent.parent != null) colors.onSurfaceVariant else colors.secondary
    val bg = if (agent.parent == null) colors.secondaryContainer else colors.surfaceContainerHigh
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
            Box(Modifier.size(80.dp).background(colors.primaryContainer, CircleShape), contentAlignment = Alignment.Center) {
                Symbol(icon, tint = colors.primary, size = 32)
            }
            Text(title, style = type.titleLarge, textAlign = TextAlign.Center)
            if (hint.isNotBlank()) Text(hint, style = type.bodyMedium, color = colors.onSurfaceVariant, textAlign = TextAlign.Center)
            if (action != null) FilledTonalButton(onClick) { Text(action) }
            if (diagnose != null) TextButton(diagnose) { Text("Diagnose") }
        }
    }
}

// Keep the last explanation in composition until exit finishes, even on recovery.
@Composable
internal fun ConnectionBanner(message: String?, content: @Composable (String) -> Unit) {
    var last by remember { mutableStateOf(message) }
    if (message != null) SideEffect { last = message }
    AnimatedVisibility(message != null,
        enter = fadeIn(tween(220)) + expandVertically(tween(220)),
        exit = fadeOut(tween(250)) + shrinkVertically(tween(250))) {
        (message ?: last)?.let { content(it) }
    }
}

@Composable
fun Notice(text: String, retry: (() -> Unit)? = null, diagnose: (() -> Unit)? = null,
           terminal: Boolean = false, urgent: Boolean = false) {
    val background = when {
        terminal -> TuiPanel
        urgent -> colors.errorContainer
        else -> colors.surfaceContainer
    }
    val ink = when {
        terminal -> TuiThinking
        urgent -> colors.onErrorContainer
        else -> colors.onSurfaceVariant
    }
    Row(Modifier.fillMaxWidth().background(background)
        .padding(horizontal = 16.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Symbol(Glyph.Alert, tint = ink, size = 18)
        Text(text, Modifier.weight(1f), style = type.bodySmall, color = ink)
        Column {
            if (retry != null) TextButton(retry) { Text("Retry", color = ink) }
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
