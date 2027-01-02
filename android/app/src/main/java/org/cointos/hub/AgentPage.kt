package org.cointos.hub

import android.content.Context
import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.graphicsLayer
import kotlin.math.ceil
import kotlin.math.roundToInt
import java.text.NumberFormat
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.text.TextAutoSize
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*
import org.json.JSONObject

internal enum class Section { Chat, Transcript, Overview, Calendar }

@Composable
internal fun AgentPage(hub: Hub, agent: Agent) {
    val owner = LocalLifecycleOwner.current
    val server = hub.server
    val prefs = LocalContext.current.getSharedPreferences("hub", Context.MODE_PRIVATE)
    val key = "${server.origin}/${agent.id}/"
    var chatFirst by remember { mutableStateOf(prefs.getBoolean(key + "chat", false)) }
    var times by remember { mutableStateOf(prefs.getBoolean(key + "times", true)) }
    val initial = rememberSaveable { if (chatFirst) Section.Chat else Section.Overview }
    val section = hub.section ?: initial
    val context = LocalContext.current
    LaunchedEffect(owner, section, agent.id, hub.messages.lastOrNull()?.seq) {
        if (section == Section.Chat) owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            val latest = hub.messages.lastOrNull() ?: return@repeatOnLifecycle
            if (latest.alarm && System.currentTimeMillis() - latest.at <= 120_000L) {
                startEmergencyAlarm(
                    context, server.origin,
                    Alert(latest.seq, agent.id, agent.displayName, latest.text, latest.at,
                        alarm = true, alarmTitle = latest.alarmTitle),
                    server = server,
                )
            }
            context.markSeen(server.origin, agent.id, latest.seq)
        }
    }
    val tabs = Section.entries
    fun open(tab: Section) {
        hub.section = tab
    }
    // The fixed strip starts a swipe without stealing taps; the page content also accepts
    // horizontal swipes but leaves vertical drags and taps to lists and the composer.
    // Reply travels physically right, so Chat stays at the physical left edge in every locale.
    val scope = rememberCoroutineScope()
    val motion = remember(tabs, key) { SectionMotion(tabs.indexOf(section), scope) }
    LaunchedEffect(motion, section) { motion.settle(tabs.indexOf(section)) }
    // Taps choose one page. Only a drag should mount the pages along its path.
    fun selectTab(tab: Section) {
        motion.snapTo(tabs.indexOf(tab).toFloat())
        open(tab)
    }
    val swipe = Modifier.sectionSwipe(section, tabs, motion, open = ::open)
    val contentSwipe = Modifier.sectionSwipe(section, tabs, motion, content = true, open = ::open)
    var sync by remember { mutableIntStateOf(0) }
    var options by remember { mutableStateOf(false) }
    var controls by remember { mutableStateOf(false) }
    if (controls) ControlSheet(hub, agent) { controls = false }
    val phase = hub.summary?.phases?.get(agent.id)
    val live = if (section == Section.Overview) overviewStatus(hub, agent.id) else null
    LaunchedEffect(owner, server, agent.id, hub.chatSync) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) { hub.follow(agent.id, server) }
    }
    LaunchedEffect(owner, agent.id) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                hub.loadRoster()
                delay(10000)
            }
        }
    }
    fun back() {
        when {
            section == Section.Transcript -> open(Section.Chat)
            section == Section.Calendar -> hub.openOverview()
            else -> hub.select(hub.index[agent.parent])
        }
    }
    BackHandler { back() }
    Column(Modifier.fillMaxSize()) {
        val header = if (section == Section.Chat)
            swipe.clickable(onClickLabel = "Open agent overview", onClick = { selectTab(Section.Overview) })
        else swipe
        Row(header.testTag("agent-header").fillMaxWidth().paperBar().padding(vertical = 8.dp, horizontal = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Action(Glyph.Back, "Back", action = ::back)
            Avatar(agent, 38)
            HeaderIdentity(agent.displayName, agent.status(phase, live))
            Box {
                Action(Glyph.More, "Agent options") { options = true }
                DropdownMenu(options, { options = false }) {
                    if (section != Section.Overview) DropdownMenuItem({ Text("Configure") }, { options = false; controls = true })
                    DropdownMenuItem({ Text("Sync now") }, {
                        options = false
                        sync++
                        hub.readThread()
                        hub.loadRoster()
                    })
                    HorizontalDivider()
                    Text("On this phone", Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                        style = type.labelMedium, color = colors.primary)
                    DropdownMenuItem({ Text(if (times) "Hide message times" else "Show message times") }, {
                        times = !times
                        prefs.edit().putBoolean(key + "times", times).apply()
                        options = false
                    })
                    DropdownMenuItem({ Text(if (chatFirst) "Open overview first" else "Open chat first") }, {
                        chatFirst = !chatFirst
                        prefs.edit().putBoolean(key + "chat", chatFirst).apply()
                        options = false
                    })
                }
            }
        }
        // Move each strip with its own page so Chat can use the full height without a layout jump.
        val visible = motion.position.toInt()..ceil(motion.position).toInt()
        Box(contentSwipe.weight(1f).fillMaxWidth().clipToBounds()) {
            for (index in visible) key(tabs[index]) {
                val page = tabs[index]
                Column(Modifier.fillMaxSize().graphicsLayer {
                    translationX = (index - motion.position) * size.width
                }) {
                    if (page != Section.Chat) CompositionLocalProvider(LocalLayoutDirection provides LayoutDirection.Ltr) {
                        PrimaryTabRow(index, containerColor = colors.surface, divider = {}) {
                            tabs.forEach { tab ->
                                Tab(page == tab, { selectTab(tab) }, modifier = Modifier.heightIn(min = 48.dp),
                                    selectedContentColor = colors.primary, unselectedContentColor = colors.onSurfaceVariant) {
                                    Text(tab.name, style = type.labelMedium, maxLines = 1,
                                        autoSize = remember { TextAutoSize.StepBased(9.sp, 12.sp) })
                                }
                            }
                        }
                    }
                    when (page) {
                        Section.Chat -> Conversation(hub, agent, times)
                        Section.Transcript -> Transcript(hub, agent.id, sync)
                        Section.Calendar -> Calendar(hub, agent)
                        Section.Overview -> OverviewPage(hub, agent, phase, live) { controls = true }
                    }
                }
            }
        }
    }
}

// Keep the shared panel independent of the page and its model metadata.
@Composable
private fun RowScope.HeaderIdentity(name: String, indicator: AgentStatus) {
    Column(Modifier.weight(1f).padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Text(name, style = type.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            StatusDot(indicator.state, animateRunning = indicator.animateRunning)
            Text(indicator.label, style = type.labelMedium, color = colors.onSurfaceVariant)
        }
    }
}

@Composable
private fun ContextMeter(usage: ContextUsage, live: OverviewStatus? = null) {
    val prefillPos = live?.takeIf { it.phase == "prefilling" }?.prefillPosition
    val prefillTot = live?.takeIf { it.phase == "prefilling" }?.prefillTotal?.takeIf { it > 0 }
    val prefilling = prefillPos != null && prefillTot != null
    val effectiveUsed = if (prefilling) maxOf(usage.used, prefillTot!!.toLong()) else usage.used
    val ratio = (effectiveUsed.toFloat() / usage.limit).coerceIn(0f, 1f)
    val prefillBarTarget = if (prefilling) (prefillPos!!.toFloat() / usage.limit).coerceIn(0f, ratio) else 0f
    val prefillBarRatio by animateFloatAsState(prefillBarTarget, tween(250), label = "Prefill sweep")
    val numbers = NumberFormat.getIntegerInstance()
    val scheme = colors
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            val heading = if (prefilling) {
                val pct = ((prefillPos!!.toFloat() / prefillTot!!) * 100f).coerceIn(0f, 100f).roundToInt()
                "Context ${(ratio * 100).roundToInt()}% · Prefilling $pct%"
            } else {
                "Context ${(ratio * 100).roundToInt()}%"
            }
            Text(heading, Modifier.weight(1f),
                style = type.titleMedium, color = if (prefilling) Site.Prefill else scheme.primary)
            Text(
                if (prefilling) "${numbers.format(prefillPos)} / ${numbers.format(prefillTot)}"
                else "${numbers.format(usage.used)} / ${numbers.format(usage.limit)} tokens",
                style = type.bodyMedium, color = scheme.onSurfaceVariant)
        }
        Canvas(Modifier.fillMaxWidth().height(20.dp).semantics {
            usage.threshold?.let { contentDescription = "Rollover ${(it * 100).roundToInt()}%" }
        }) {
            val top = Offset(0f, 5.dp.toPx())
            val track = Size(size.width, 10.dp.toPx())
            drawRect(scheme.onSurface.copy(alpha = .18f), top, track)
            if (prefilling) {
                // Pending prompt extent in muted primary; completed prefill sweeps across in steel-blue.
                drawRect(scheme.primary.copy(alpha = .35f), top, track.copy(width = size.width * ratio))
                val sweepWidth = size.width * prefillBarRatio
                drawRect(Site.Prefill, top, track.copy(width = sweepWidth))
                drawLine(scheme.surface, Offset(sweepWidth, top.y), Offset(sweepWidth, top.y + track.height), 2.dp.toPx())
            } else {
                drawRect(scheme.primary, top, track.copy(width = size.width * ratio))
            }
            usage.threshold?.let {
                val x = size.width * it
                // The contrasting keyline separates the tick from either side of the fill.
                drawLine(scheme.surface, Offset(x, 0f), Offset(x, size.height), 6.dp.toPx())
                drawLine(scheme.onSurface, Offset(x, 0f), Offset(x, size.height), 3.dp.toPx())
            }
        }
    }
}

@Composable
private fun OverviewPage(hub: Hub, agent: Agent, phase: Phase?, live: OverviewStatus?, manage: () -> Unit) {
    val state = remember(hub, agent.id) { ChangeState() }
    val parent = hub.index[agent.parent]
    val phases = hub.summary?.phases.orEmpty()
    val ephemera = remember(hub.index, agent.id, phases) {
        ephemeraSection(agent.id, hub.index.values, phases)
    }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        phase?.context?.let { item { ContextMeter(it, live) } }
        item {
            Column(Modifier.fillMaxWidth().paperCard()
                .padding(20.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                val observed = live ?: OverviewStatus("unknown", false)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    StatusDot(observed.phase, "Live status", observed.animate(phase?.locality))
                    Text("State: ${phaseName(observed.phase)}", style = type.titleMedium)
                }
                AgentModel(phase)
                Text(when {
                    agent.archived -> "Finished agent"
                    parent != null -> "Parent: ${parent.displayName}"
                    agent.parent != null -> "Ephemeral agent"
                    else -> "Persistent agent"
                }, style = type.labelMedium, color = colors.primary)
                Text(agent.purpose ?: agent.displayName, style = type.titleLarge)
                phase?.lastActive?.let {
                    Text("Last active ${day(it).lowercase()} at ${clock(it)}", style = type.bodyMedium,
                        color = colors.onSurfaceVariant)
                }
                phase?.desired?.takeIf { it in setOf("paused", "stopped") && it != phase.actual }?.let {
                    Text("Requested: ${phaseName(it)}", style = type.bodyMedium)
                }
            }
        }
        item { ConnectionBanner(hub.summaryError) { Notice(it, hub::loadSummary) } }
        item {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterHorizontally)) {
                @Composable fun transport(icon: Glyph, label: String, action: String) {
                    FilledTonalIconButton({
                        state.submit(hub, agent, Change(label, "", JSONObject().put("action", action)))
                    }, Modifier.size(48.dp), enabled = !state.busy) { Symbol(icon, label) }
                }
                transport(Glyph.Play, "Resume", "resume")
                transport(Glyph.Pause, "Pause", "pause")
                transport(Glyph.Stop, "Stop", "stop")
            }
            state.notice?.let { Text(it, style = type.bodyMedium) }
        }
        item { Destination(Glyph.Settings, "Configure", action = manage) }
        if (parent != null || !ephemera.isNullOrEmpty()) item {
            Text("Ephemera", style = type.titleMedium, color = colors.primary)
        }
        if (parent != null) item {
            Destination(Glyph.Branch, parent.displayName, phase = phases[parent.id]) { hub.select(parent) }
        }
        ephemera?.let { children ->
            items(children, key = { it.id }) { related ->
                val status = related.status(phases[related.id]).label
                val latest = hub.messages.lastOrNull { it.from == related.id || it.to == related.id }
                val direction = latest?.let { "${hub.participant(it.from)} → ${hub.participant(it.to)}" }
                Destination(Glyph.Branch, related.displayName,
                    listOfNotNull(related.purpose, listOfNotNull(status, direction).joinToString(" · ")).joinToString("\n"),
                    Modifier.animateItem(), phases[related.id]) {
                    hub.select(related)
                }
            }
        }
    }
}

internal fun Phase.modelDescription(): String? = modelLabel?.let {
    if (it.endsWith("-Halogen")) "${it.removeSuffix("-Halogen")} · Halogen" else it
}

@Composable
internal fun AgentModel(phase: Phase?) {
    phase?.modelDescription()?.let {
        Text(it, style = type.bodySmall, color = colors.onSurfaceVariant,
            maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun Destination(icon: Glyph, heading: String, detail: String? = null, modifier: Modifier = Modifier,
                        phase: Phase? = null, action: () -> Unit) {
    Row(modifier.fillMaxWidth().paperCard()
        .clickable(onClick = action).padding(16.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        Symbol(icon, tint = colors.secondary)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(heading, style = type.titleMedium)
            if (detail != null) Text(detail, style = type.bodyMedium, color = colors.onSurfaceVariant,
                maxLines = 2, overflow = TextOverflow.Ellipsis)
            AgentModel(phase)
        }
        Symbol(Glyph.Chevron, tint = colors.outline, size = 18)
    }
}

@Composable
private fun Calendar(hub: Hub, agent: Agent) {
    val timers = hub.summary?.calendar(agent.id)
    when {
        timers == null && hub.connection.offline -> LinearProgressIndicator(Modifier.fillMaxWidth())
        timers == null -> Placeholder(Glyph.Clock, "Calendar unavailable",
            hub.summaryError ?: "Waiting for your computer", "Try again", hub::loadSummary)
        timers.isEmpty() -> Placeholder(Glyph.Clock, "Nothing scheduled", "No upcoming tasks for ${agent.displayName}.")
        else -> LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            timers.groupBy { it.due?.let(::local)?.toLocalDate() }.forEach { (_, group) ->
                item {
                    Text(group.first().due?.let { day(it) } ?: "Time not set",
                        Modifier.padding(top = 8.dp), style = type.titleSmall, color = colors.primary)
                }
                items(group, key = { it.id }) { timer ->
                    Column(Modifier.fillMaxWidth().paperCard()
                        .padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(timer.purpose, style = type.titleMedium)
                        timer.due?.let { Text(clock(it), style = type.titleSmall, color = colors.secondary) }
                        Text(timer.label, style = type.bodyMedium, color = colors.onSurfaceVariant)
                    }
                }
            }
        }
    }
}
