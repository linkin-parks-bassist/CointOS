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
    val rows = remember(hub.agents, hub.filter, hub.query, hub.folded, drafts) {
        visibleRows(hub.agents, hub.filter, hub.query, hub.folded, drafts)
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
    Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 8.dp, top = 6.dp, bottom = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (searching) {
            val request = remember { FocusRequester() }
            TextField(hub.query, { hub.query = it; top() }, Modifier.weight(1f).focusRequester(request),
                singleLine = true, placeholder = { Text("Name or address") }, shape = CircleShape,
                colors = fieldColors())
            Action(Glyph.Close, "Close search", action = ::closeSearch)
            LaunchedEffect(Unit) { request.requestFocus() }
        } else {
            Text(if (hub.filter == Filter.All) "Agents" else "Drafts", Modifier.weight(1f),
                style = type.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Action(Glyph.Search, "Search agents") { searching = true }
            Box {
                Action(Glyph.More, "More options") { options = true }
                DropdownMenu(options, { options = false }) {
                    if (drafts.isNotEmpty() || hub.filter == Filter.Drafts) {
                        DropdownMenuItem({ Text(if (hub.filter == Filter.All) "Drafts" else "All agents") }, {
                            hub.filter = if (hub.filter == Filter.All) Filter.Drafts else Filter.All
                            options = false
                            top()
                        })
                    }
                    if (hub.filter == Filter.All && hub.agents.any { it.first.parent != null && !it.first.archived }) {
                        DropdownMenuItem({ Text(if (hub.folded.isEmpty()) "Collapse all" else "Expand all") }, {
                            hub.folded = if (hub.folded.isEmpty()) hub.agents.mapNotNull { it.first.parent }.toSet() else emptySet()
                            options = false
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
        items(rows, key = { "agent:${it.agent.id}" }) { row ->
            AgentRow(hub, row, row.agent.id in drafts, Modifier.animateItem()) {
                focus.clearFocus()
                hub.select(row.agent)
            }
        }
    }
}

@Composable
private fun AgentRow(hub: Hub, row: RowData, draft: Boolean, modifier: Modifier, open: () -> Unit) {
    val agent = row.agent
    val phase = hub.summary?.phases?.get(agent.id)
    val actual = phase?.actual ?: agent.state
    val folded = agent.id in hub.folded
    var menu by remember { mutableStateOf(false) }
    var details by remember { mutableStateOf(false) }
    val background by animateColorAsState(if (hub.selected?.id == agent.id) colors.primaryContainer else colors.surface)
    if (details) AgentDetails(hub, agent, phase) { details = false }
    Box(modifier) {
        Row(Modifier.fillMaxWidth().background(background)
            .combinedClickable(onClickLabel = "Open agent", onLongClickLabel = "Agent options",
                onLongClick = { menu = true }, onClick = open)
            .padding(start = 20.dp + (row.depth.coerceAtMost(4) * 14).dp, end = 20.dp, top = 13.dp, bottom = 13.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            Avatar(agent, if (row.depth == 0) 40 else 32)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(agent.displayName, style = type.titleMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                agent.purpose?.takeUnless { it.equals(agent.title, true) }?.let {
                    Text(it, style = type.bodyMedium, color = colors.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    StatusDot(actual)
                    val status = buildList {
                        add(phaseName(actual))
                        phase?.desired?.takeIf { it != actual }?.let { add("Target: ${phaseName(it)}") }
                        if (folded && row.children > 0) add("+${row.children}")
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
            DropdownMenuItem({ Text("Agent details") }, { menu = false; details = true })
            if (row.children > 0) DropdownMenuItem({ Text(if (folded) "Expand" else "Collapse") }, {
                hub.folded = if (folded) hub.folded - agent.id else hub.folded + agent.id
                menu = false
            })
        }
    }
}
