package org.cointos.hub

import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.focus.*
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ColumnScope.Directory(hub: Hub, state: LazyListState, settings: () -> Unit) {
    var searching by rememberSaveable { mutableStateOf(hub.query.isNotEmpty()) }
    val focus = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    fun top() { scope.launch { state.scrollToItem(0) } }
    fun closeSearch() { hub.query = ""; searching = false; focus.clearFocus(); top() }
    BackHandler(searching && hub.selected == null) { closeSearch() }
    Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp, top = 8.dp, bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (searching) {
            val request = remember { FocusRequester() }
            TextField(hub.query, { hub.query = it; top() }, Modifier.weight(1f).focusRequester(request),
                singleLine = true, placeholder = { Text("Name or address") }, shape = CircleShape,
                colors = fieldColors())
            Action(Glyph.Close, "Close search", action = ::closeSearch)
            LaunchedEffect(Unit) { if (hub.query.isEmpty()) request.requestFocus() }
        } else {
            Text("Agents", Modifier.weight(1f), style = type.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (hub.query.isBlank() && hub.filter == Filter.All && hub.agents.any { it.first.parent != null }) {
                val expanded = hub.folded.isEmpty()
                Action(if (expanded) Glyph.DoubleUp else Glyph.DoubleDown,
                    if (expanded) "Collapse all" else "Expand all",
                    state = if (expanded) "Expanded" else "Jobs hidden") {
                    hub.folded = if (expanded) hub.agents.mapNotNull { it.first.parent }.toSet() else emptySet()
                }
            }
            Action(Glyph.Server, "Server", action = settings)
            Action(Glyph.Search, "Search agents and jobs") { searching = true }
            Sync(hub.loading, "Sync agents", hub::loadRoster)
        }
    }
    UpdateLine(hub)
    if (hub.rosterTime == null) {
        if (hub.loading) LoadingRows() else Placeholder(Glyph.Alert, "Can’t reach ${hub.server.host}",
            hub.rosterError.orEmpty(), "Retry", hub::loadRoster, hub::diagnose)
        return
    }
    hub.rosterError?.let { Notice("Showing the last snapshot. $it", hub::loadRoster, hub::diagnose) }
    val drafts by remember { derivedStateOf { hub.drafts.filterValues { it.isNotBlank() }.keys + hub.picks.keys } }
    val counts = remember(hub.agents, drafts) {
        val agents = hub.agents.map { it.first }
        mapOf(Filter.All to agents.count { !it.archived }, Filter.Jobs to agents.count { !it.archived && it.parent != null },
            Filter.Archived to agents.count { it.archived }, Filter.Drafts to agents.count { it.id in drafts })
    }
    val filter = hub.filter
    val rows = remember(hub.agents, filter, hub.query, hub.folded, drafts) {
        visibleRows(hub.agents, filter, hub.query, hub.folded, drafts)
    }
    Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Filter.entries.forEach { option ->
            val selected = filter == option
            FilterChip(selected, { hub.filter = option; top() }, {
                Text(option.label + if (option == Filter.All || counts[option] == 0) "" else "  ${counts[option]}")
            }, shape = CircleShape, border = null, colors = FilterChipDefaults.filterChipColors(
                containerColor = colors.surfaceContainerLow, labelColor = colors.onSurfaceVariant,
                selectedContainerColor = colors.primaryContainer, selectedLabelColor = colors.primary))
        }
    }
    val home = filter == Filter.All && hub.query.isBlank()
    Box(Modifier.weight(1f).fillMaxWidth()) {
        LazyColumn(Modifier.fillMaxSize(), state, contentPadding = PaddingValues(top = 8.dp, bottom = 32.dp)) {
            if (rows.isEmpty()) item {
                Box(Modifier.fillParentMaxHeight(.6f)) {
                    if (hub.query.isNotBlank()) Placeholder(Glyph.Search, "No matches", action = "Clear search", onClick = ::closeSearch)
                    else Placeholder(Glyph.Chat, when (filter) {
                        Filter.All -> "No agents yet"
                        Filter.Jobs -> "No current jobs"
                        Filter.Archived -> "No archived jobs"
                        Filter.Drafts -> "No drafts"
                    })
                }
            }
            items(rows, key = { "agent:${it.agent.id}" }) { row ->
                AgentRow(hub, row, home, row.agent.id in drafts) { focus.clearFocus(); hub.select(row.agent) }
            }
        }
    }
}

@Composable
fun LoadingRows() {
    LinearProgressIndicator(Modifier.fillMaxWidth())
    Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(24.dp)) {
        repeat(6) { i ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                Spacer(Modifier.size(44.dp).background(colors.surfaceContainer, CircleShape))
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Spacer(Modifier.fillMaxWidth(if (i % 2 == 0) .65f else .49f).height(14.dp).background(colors.surfaceContainer, CircleShape))
                    Spacer(Modifier.width(70.dp).height(10.dp).background(colors.surfaceContainer, CircleShape))
                }
            }
        }
    }
}

@Composable
private fun AgentRow(hub: Hub, row: RowData, tree: Boolean, draft: Boolean, open: () -> Unit) {
    val a = row.agent
    val phase = hub.summary?.phases?.get(a.id)
    val actual = phase?.actual ?: a.state
    val tint = tone(actual).ink()
    val folded = a.id in hub.folded
    val indent = (row.depth.coerceAtMost(4) * 16).dp
    val job = a.parent != null
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = if (job) 0.dp else 4.dp)) {
        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(18.dp))
            .background(when {
                hub.selected?.id == a.id -> colors.primaryContainer
                job -> colors.surface
                else -> colors.surfaceContainerLow
            })
            .clickable(onClickLabel = "Open conversation", onClick = open)
            .padding(start = 12.dp + indent, end = 4.dp, top = 8.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Box {
                Avatar(a, if (job) 32 else 44)
                Box(Modifier.align(Alignment.BottomEnd).background(colors.surface, CircleShape).padding(2.dp)) {
                    StatusDot(actual)
                }
            }
            Column(Modifier.weight(1f).padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (a.archived) Symbol(Glyph.Archive, "Archived", size = 16)
                    if (draft && !hub.uncertain(a.id) && hub.sending[a.id] != true)
                        Symbol(Glyph.Draft, "Draft", Tone.Waiting.ink(), 16)
                    Text(a.title, style = if (job) type.bodyMedium else type.titleMedium,
                        fontWeight = if (job) FontWeight.Medium else FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
                if (job && (!tree || row.depth == 0 || row.depth > 4)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                        Symbol(Glyph.Branch, "Parent", size = 14)
                        Text(hub.index[a.parent]?.title ?: a.parent.orEmpty(), style = type.bodySmall,
                            color = colors.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
                val caption = phaseCaption(actual)
                val target = phase?.desired?.takeIf { it != actual }
                if (caption != null || target != null) Row(verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (caption != null) Text(caption, color = tint, style = type.labelMedium)
                    if (target != null) {
                        Symbol(Glyph.Target, "Target", size = 15)
                        if (phaseCaption(target) == null) StatusDot(target, "Target")
                        else Text(phaseName(target), style = type.labelMedium)
                    }
                }
                if (draft && hub.uncertain(a.id)) Text("Acceptance unknown", color = Tone.Waiting.ink(), style = type.labelMedium)
                if (draft && hub.sending[a.id] == true) LinearProgressIndicator(Modifier.fillMaxWidth().semantics { contentDescription = "Sending" })
            }
            if (row.children > 0) {
                val rotation by animateFloatAsState(if (folded) 0f else 90f)
                TextButton({ hub.folded = if (folded) hub.folded - a.id else hub.folded + a.id }, Modifier.semantics { stateDescription = if (folded) "Collapsed" else "Expanded" }, contentPadding = PaddingValues(8.dp)) {
                    Text("${row.children}")
                    Box(Modifier.rotate(rotation)) { Symbol(Glyph.Chevron, if (folded) "Expand jobs" else "Collapse jobs", size = 18) }
                }
            }
        }
    }
}
