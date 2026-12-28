package org.cointos.hub

import androidx.activity.compose.BackHandler
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.focus.*
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*

@Composable
fun ColumnScope.Directory(hub: Hub, state: LazyListState, settings: () -> Unit) {
    var searching by rememberSaveable { mutableStateOf(hub.query.isNotEmpty()) }
    var options by remember { mutableStateOf(false) }
    val focus = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    val owner = LocalLifecycleOwner.current
    val drafts by remember { derivedStateOf { hub.drafts.filterValues { it.isNotBlank() }.keys + hub.picks.keys } }
    val rows = remember(hub.agents, hub.filter, hub.query, drafts) {
        homeAgents(hub.agents, hub.filter, hub.query, drafts)
    }
    fun top() { scope.launch { state.scrollToItem(0) } }
    fun closeSearch() { hub.query = ""; searching = false; focus.clearFocus(); top() }
    BackHandler(searching && hub.selected == null) { closeSearch() }
    LaunchedEffect(owner, hub) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                if (System.currentTimeMillis() - (hub.rosterTime ?: 0L) >= 14000) hub.loadRoster()
                delay(15000)
            }
        }
    }
    Row(Modifier.fillMaxWidth().background(Brush.horizontalGradient(listOf(
        colors.primaryContainer.copy(alpha = .34f), colors.surface, colors.surfaceContainerLow)))
        .padding(start = 20.dp, end = 8.dp, top = 10.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (searching) {
            val request = remember { FocusRequester() }
            TextField(hub.query, { hub.query = it; top() }, Modifier.weight(1f).focusRequester(request),
                singleLine = true, placeholder = { Text("Find an agent") }, shape = CircleShape,
                colors = fieldColors())
            Action(Glyph.Close, "Close search", action = ::closeSearch)
            LaunchedEffect(Unit) { request.requestFocus() }
        } else {
            Column(Modifier.weight(1f)) {
                Text("CointOS", style = type.labelMedium, color = colors.primary)
                Text(if (hub.filter == Filter.All) "Agents" else "Drafts",
                    style = type.headlineMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Action(Glyph.Search, "Search agents") { searching = true }
            Box {
                Action(Glyph.More, "More options") { options = true }
                DropdownMenu(options, { options = false }) {
                    if (drafts.any { hub.index[it]?.temporary == false } || hub.filter == Filter.Drafts) {
                        DropdownMenuItem({ Text(if (hub.filter == Filter.All) "Drafts" else "All agents") }, {
                            hub.filter = if (hub.filter == Filter.All) Filter.Drafts else Filter.All
                            options = false
                            top()
                        })
                    }
                    DropdownMenuItem({ Text("Sync") }, { options = false; hub.loadRoster() })
                    DropdownMenuItem({ Text("Server") }, { options = false; settings() })
                }
            }
        }
    }
    UpdateLine(hub)
    hub.rosterError?.let { Notice(it, hub::loadRoster, hub::diagnose) }
    LazyColumn(Modifier.fillMaxWidth().weight(1f), state, contentPadding = PaddingValues(bottom = 32.dp)) {
        if (!searching && hub.filter == Filter.All) item("telemetry") { HomeRates(hub) }
        if (hub.rosterTime == null && hub.loading) item { LinearProgressIndicator(Modifier.fillMaxWidth()) }
        if (rows.isEmpty() && hub.rosterTime != null) item {
            Box(Modifier.fillParentMaxHeight(.45f)) {
                if (hub.query.isNotBlank()) Placeholder(Glyph.Search, "No matches", action = "Clear search", onClick = ::closeSearch)
                else Placeholder(Glyph.Chat, if (hub.filter == Filter.Drafts) "No drafts" else "No agents yet")
            }
        }
        items(rows, key = { "agent:${it.id}" }) { row ->
            AgentRow(hub, row, row.id in drafts, Modifier.animateItem()) {
                focus.clearFocus()
                hub.select(row)
            }
        }
    }
}

@Composable
private fun AgentRow(hub: Hub, agent: Agent, draft: Boolean, modifier: Modifier, open: () -> Unit) {
    val phase = hub.summary?.phases?.get(agent.id)
    val actual = phase?.actual ?: agent.state
    var menu by remember { mutableStateOf(false) }
    var details by remember { mutableStateOf(false) }
    var manage by remember { mutableStateOf(false) }
    if (manage) ControlSheet(hub, agent) { manage = false }
    val background by animateColorAsState(if (hub.selected?.id == agent.id) colors.primaryContainer else colors.surface)
    if (details) AgentDetails(hub, agent, phase) { details = false }
    Box(modifier) {
        Row(Modifier.fillMaxWidth().background(background)
            .combinedClickable(onClickLabel = "Open agent", onLongClickLabel = "Agent options",
                onLongClick = { menu = true }, onClick = open)
            .padding(horizontal = 20.dp, vertical = 15.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            Avatar(agent, 40)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(agent.displayName, style = type.titleMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    StatusDot(actual)
                    val status = buildList {
                        add(phaseName(actual))
                        if (draft) add(when {
                            hub.uncertain(agent.id) -> "Send unconfirmed"
                            hub.sending[agent.id] == true -> "Sending"
                            else -> "Draft"
                        })
                    }
                    Text(status.joinToString(" · "), style = type.bodySmall, color = colors.onSurfaceVariant)
                }
            }
            phase?.lastActive?.let {
                val date = day(it)
                Text(if (date == "Today") clock(it) else date, style = type.labelSmall, color = colors.onSurfaceVariant)
            }
        }
        DropdownMenu(menu, { menu = false }) {
            DropdownMenuItem({ Text("Manage agent") }, { menu = false; manage = true })
            DropdownMenuItem({ Text("Agent details") }, { menu = false; details = true })
        }
    }
}
