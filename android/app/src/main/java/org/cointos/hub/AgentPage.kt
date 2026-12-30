package org.cointos.hub

import android.content.Context
import androidx.activity.compose.BackHandler
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.graphicsLayer
import kotlin.math.ceil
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
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.text.TextAutoSize
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*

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
            val seq = hub.messages.lastOrNull()?.seq ?: return@repeatOnLifecycle
            context.markSeen(server.origin, agent.id, seq)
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
    val indicator = agent.status(phase)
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
        Row(header.fillMaxWidth().paperBar().padding(vertical = 8.dp, horizontal = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Action(Glyph.Back, "Back", action = ::back)
            Avatar(agent, 38)
            Column(Modifier.weight(1f).padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text(agent.displayName, style = type.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    StatusDot(indicator.state)
                    Text(indicator.label, style = type.labelMedium, color = colors.onSurfaceVariant)
                }
                AgentModel(phase)
            }
            Box {
                Action(Glyph.More, "Agent options") { options = true }
                DropdownMenu(options, { options = false }) {
                    if (section != Section.Overview) DropdownMenuItem({ Text("Manage agent") }, { options = false; controls = true })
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
                        Section.Overview -> OverviewPage(hub, agent, phase, { controls = true }, ::open)
                    }
                }
            }
        }
    }
}

@Composable
private fun OverviewPage(hub: Hub, agent: Agent, phase: Phase?, manage: () -> Unit, open: (Section) -> Unit) {
    val parent = hub.index[agent.parent]
    val phases = hub.summary?.phases.orEmpty()
    val ephemera = remember(hub.index, agent.id, phases) {
        ephemeraSection(agent.id, hub.index.values, phases)
    }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        item {
            Column(Modifier.fillMaxWidth().paperCard()
                .padding(20.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(when {
                    agent.archived -> "Finished agent"
                    parent != null -> "Working with ${parent.displayName}"
                    agent.parent != null -> "Ephemeral agent"
                    else -> "Ongoing agent"
                }, style = type.labelMedium, color = colors.primary)
                Text(agent.purpose ?: agent.displayName, style = type.titleLarge)
                phase?.lastActive?.let {
                    Text("Last active ${day(it).lowercase()} at ${clock(it)}", style = type.bodyMedium,
                        color = colors.onSurfaceVariant)
                }
                phase?.desired?.takeIf { it in setOf("paused", "stopped") && it != phase.actual }?.let {
                    Text("Requested: ${phaseName(it)}", style = type.bodyMedium)
                }
                val model = phase?.modelLabel
                val description = when (phase?.locality) {
                    "local" -> model?.let { "Local model: $it" } ?: "Runs on your computer"
                    "hosted" -> model?.let { "Hosted model: $it" } ?: "Hosted model name unavailable"
                    else -> model?.let { "Model: $it" }
                }
                description?.let { Text(it, style = type.bodyMedium) }
            }
        }
        agent.warning(phase)?.let { item { Notice(it) } }
        item { ConnectionBanner(hub.summaryBanner) { Notice(it, hub::loadSummary) } }
        item {
            val last = hub.messages.lastOrNull()
            val draft = hub.drafts[agent.id]
            val preview = when {
                !hub.previews -> if (draft.isNullOrBlank()) "Message previews off" else "Unsent draft"
                !draft.isNullOrBlank() -> "Draft · $draft"
                last == null -> if (hub.reading) "Loading messages…" else "No messages yet"
                else -> "${hub.participant(last.from)} → ${hub.participant(last.to)}\n" +
                    last.text.ifBlank { "Attachment" }
            }
            val count = hub.summary?.calendar(agent.id)?.size
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Recent activity", style = type.titleMedium, color = colors.primary)
                Text(preview, style = type.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(when (count) {
                    null -> "Schedule unavailable"
                    0 -> "Nothing scheduled"
                    1 -> "One scheduled task"
                    else -> "$count scheduled tasks"
                }, style = type.bodyMedium, color = colors.onSurfaceVariant)
            }
        }
        item {
            Destination(Glyph.Settings, "Manage agent",
                if (agent.temporary) "Run controls and access" else "Tasks, schedules, resources and access", action = manage)
        }
        if (parent != null || !ephemera.isNullOrEmpty()) item {
            Text("Related agents", style = type.titleMedium, color = colors.primary)
        }
        if (parent != null) item {
            Destination(Glyph.Branch, parent.displayName, "Supervising agent", phase = phases[parent.id]) { hub.select(parent) }
        }
        ephemera?.let { children ->
            item { Text("Working for this agent", style = type.labelLarge) }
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

@Composable
internal fun AgentModel(phase: Phase?) {
    phase?.modelLabel?.let {
        Text(it, style = type.bodySmall, color = colors.onSurfaceVariant,
            maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun Destination(icon: Glyph, heading: String, detail: String, modifier: Modifier = Modifier,
                        phase: Phase? = null, action: () -> Unit) {
    Row(modifier.fillMaxWidth().paperCard()
        .clickable(onClick = action).padding(16.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(14.dp)) {
        Symbol(icon, tint = colors.secondary)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(heading, style = type.titleMedium)
            Text(detail, style = type.bodyMedium, color = colors.onSurfaceVariant,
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
