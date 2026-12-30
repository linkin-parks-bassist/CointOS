package org.cointos.hub

import androidx.activity.compose.BackHandler
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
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
    val drafts by remember { derivedStateOf { hub.drafts.filterValues { it.isNotBlank() }.keys + hub.picks.keys + hub.replies.keys } }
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
    Row(Modifier.fillMaxWidth().paperBar()
        .padding(start = 20.dp, end = 8.dp, top = 10.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (searching) {
            val request = remember { FocusRequester() }
            TextField(hub.query, { hub.query = it; top() }, Modifier.weight(1f).focusRequester(request),
                singleLine = true, placeholder = { Text("Find an agent") }, shape = androidx.compose.ui.graphics.RectangleShape,
                colors = fieldColors())
            Action(Glyph.Close, "Close search", action = ::closeSearch)
            LaunchedEffect(Unit) { request.requestFocus() }
        } else {
            Text(if (hub.filter == Filter.All) "CointOS" else "Drafts", Modifier.weight(1f),
                style = type.headlineLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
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
    ConnectionBanner(hub.rosterBanner) { Notice(it, hub::loadRoster, hub::diagnose) }
    val gesture = remember(state) { ListMenuGesture(state) }
    LazyColumn(gesture.observer.fillMaxWidth().weight(1f), state, contentPadding = PaddingValues(bottom = 32.dp)) {
        if (!searching && hub.filter == Filter.All) item("telemetry") { HomeRates(hub) }
        if (hub.agents.isEmpty() && hub.rosterTime == null && hub.loading) item { LinearProgressIndicator(Modifier.fillMaxWidth()) }
        if (rows.isEmpty() && hub.rosterTime != null) item {
            Box(Modifier.fillParentMaxHeight(.45f)) {
                if (hub.query.isNotBlank()) Placeholder(Glyph.Search, "No matches", action = "Clear search", onClick = ::closeSearch)
                else Placeholder(Glyph.Chat, if (hub.filter == Filter.Drafts) "No drafts" else "No agents yet")
            }
        }
        items(rows, key = { "agent:${it.id}" }) { row ->
            AgentRow(hub, row, row.id in drafts, gesture, Modifier.animateItem()) { chat ->
                focus.clearFocus()
                hub.select(row, chat)
            }
        }
    }
}

@Composable
private fun AgentRow(hub: Hub, agent: Agent, draft: Boolean, gesture: ListMenuGesture, modifier: Modifier, open: (Boolean) -> Unit) {
    val phase = hub.summary?.phases?.get(agent.id)
    val indicator = agent.status(phase)
    var menu by remember { mutableStateOf(false) }
    var details by remember { mutableStateOf(false) }
    var manage by remember { mutableStateOf(false) }
    if (manage) ControlSheet(hub, agent) { manage = false }
    val selected = hub.selected?.id == agent.id
    val background by animateColorAsState(if (selected) colors.primaryContainer else colors.surface)
    if (details) AgentDetails(hub, agent, phase) { details = false }
    Box(modifier) {
        Row(Modifier.fillMaxWidth().background(background)
            .drawBehind { if (selected) drawRect(Site.Bright, size = size.copy(width = 5.dp.toPx())) }
            .combinedClickable(onClickLabel = "Open agent", onLongClickLabel = "Agent options",
                onLongClick = { if (gesture.allowsHold) menu = true }, onClick = { open(false) })
            .padding(horizontal = 20.dp, vertical = 15.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            Avatar(agent, 40, selected)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(agent.displayName, style = type.titleMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    StatusDot(indicator.state)
                    val status = buildList {
                        add(indicator.label)
                        if (draft) add(when {
                            hub.uncertain(agent.id) -> "Send unconfirmed"
                            hub.sending[agent.id] == true -> "Sending"
                            else -> "Draft"
                        })
                    }
                    Text(status.joinToString(" · "), style = type.bodySmall, color = colors.onSurfaceVariant)
                }
                AgentModel(phase)
            }
            Action(Glyph.Chat, "Message ${agent.displayName}") { open(true) }
        }
        DropdownMenu(menu, { menu = false }) {
            DropdownMenuItem({ Text("Manage agent") }, { menu = false; manage = true })
            DropdownMenuItem({ Text("Agent details") }, { menu = false; details = true })
        }
    }
}
