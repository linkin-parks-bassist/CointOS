package org.cointos.hub

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

@Composable
fun fieldColors() = TextFieldDefaults.colors(
    focusedContainerColor = colors.surfaceContainer,
    unfocusedContainerColor = colors.surfaceContainer,
    focusedIndicatorColor = Color.Transparent,
    unfocusedIndicatorColor = Color.Transparent,
    disabledIndicatorColor = Color.Transparent
)

@Composable
fun Conversation(hub: Hub, agent: Agent) {
    var details by remember { mutableStateOf(false) }
    val phase = hub.summary?.phases?.get(agent.id)
    val state = phase?.actual ?: agent.state
    val timeline = rememberLazyListState()
    val scope = rememberCoroutineScope()
    if (details) AgentDetails(hub, agent, phase) { details = false }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Action(Glyph.Back, "Back") { hub.select(null) }
            Row(Modifier.weight(1f).clip(RoundedCornerShape(12.dp)).clickable(onClickLabel = "Conversation details") { details = true }
                .padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Avatar(agent, 40)
                Column(Modifier.weight(1f)) {
                    Text(agent.title, style = type.titleMedium, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        StatusDot(state)
                        val subtitle = listOfNotNull(phaseCaption(state), agent.id.takeUnless { it == agent.title })
                        if (subtitle.isNotEmpty()) Text(subtitle.joinToString(" · "), color = colors.onSurfaceVariant,
                            style = type.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
                Hint("Agent details") { Symbol(Glyph.Info, "Agent details", colors.onSurfaceVariant, 18) }
            }
            Refresh(hub.reading, "Refresh messages and status") { hub.readThread(); hub.refreshRoster() }
        }
        HorizontalDivider(color = colors.outlineVariant.copy(alpha = .6f))
        agent.warning(phase)?.let { Notice(it) }
        val error = hub.threadError
        if (error != null && hub.threadTime != null) Notice("Messages may be stale. $error", hub::readThread, hub::diagnose)
        Box(Modifier.weight(1f).fillMaxWidth()) {
            when {
                hub.messages.isNotEmpty() -> Timeline(hub, timeline)
                hub.reading -> CircularProgressIndicator(Modifier.align(Alignment.Center))
                error != null -> Placeholder(Glyph.Alert, "Couldn’t load messages", error, "Retry", hub::readThread, hub::diagnose)
                else -> Placeholder(Glyph.Chat, "No messages")
            }
        }
        Composer(hub, agent.id) {
            hub.send(agent.id)
            scope.launch { timeline.scrollToItem(0) }
        }
    }
}

@Composable
private fun Timeline(hub: Hub, state: LazyListState) {
    val messages = hub.messages.asReversed()
    val scope = rememberCoroutineScope()
    val away by remember { derivedStateOf { state.firstVisibleItemIndex > 0 || state.firstVisibleItemScrollOffset > 160 } }
    var newestSeen by remember { mutableStateOf(messages.first().id) }
    val unseen = if (away) messages.indexOfFirst { it.id == newestSeen } else 0
    LaunchedEffect(away, messages.first().id) {
        if (!away) newestSeen = messages.first().id
    }
    Box(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize(), state = state, reverseLayout = true, contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp)) {
            item("foot") {
                Box(Modifier.fillMaxWidth().padding(vertical = 8.dp), contentAlignment = Alignment.Center) {
                    hub.threadTime?.let { Snapshot(it) }
                }
            }
            itemsIndexed(messages, key = { _, message -> "event:${message.id}" }) { i, message ->
                val previous = messages.getOrNull(i + 1)
                val newDay = previous == null || local(previous.at).toLocalDate() != local(message.at).toLocalDate()
                val grouped = !newDay && previous.from == message.from && previous.to == message.to && message.at - previous.at in 0L..300000L
                Column {
                    if (newDay) Box(Modifier.fillMaxWidth().padding(vertical = 12.dp), contentAlignment = Alignment.Center) {
                        Text(day(message.at), Modifier.background(colors.surfaceContainer, CircleShape).padding(horizontal = 12.dp, vertical = 5.dp),
                            style = type.labelMedium, color = colors.onSurfaceVariant)
                    }
                    Bubble(hub, message, grouped)
                }
            }
            if (messages.size >= 100) item("limit") {
                Text("Latest 100 messages", Modifier.padding(12.dp), style = type.bodySmall, color = colors.onSurfaceVariant)
            }
        }
        if (away) {
            val jump = { scope.launch { state.animateScrollToItem(0) }; Unit }
            val position = Modifier.align(Alignment.BottomEnd).padding(12.dp)
            if (unseen != 0) ExtendedFloatingActionButton(
                text = { Text(if (unseen > 0) "$unseen" else "•") },
                icon = { Symbol(Glyph.Latest, "Jump to new messages") }, onClick = jump, modifier = position)
            else SmallFloatingActionButton(jump, position, shape = CircleShape) { Symbol(Glyph.Latest, "Jump to latest") }
        }
    }
}

@Composable
private fun Bubble(hub: Hub, m: Message, grouped: Boolean) {
    var show by remember { mutableStateOf(false) }
    fun name(id: String) = if (id in setOf("mailbox:dashboard-chat", "user", "dashboard")) "You" else hub.index[id]?.title ?: id
    val mine = m.mine
    val shape = RoundedCornerShape(20.dp, 20.dp, if (mine) 5.dp else 20.dp, if (mine) 20.dp else 5.dp)
    val fg = if (mine) colors.onPrimaryContainer else colors.onSurface
    val accepted = mine && hub.receipts.values.contains(m.id)
    if (show) AlertDialog(onDismissRequest = { show = false }, title = { Text("Message details") }, text = {
        SelectionContainer { Text("${m.from} → ${m.to}\n\nEvent ${m.id}\n\n${local(m.at)}" +
            if (accepted) "\n\nAccepted by CointOS. Delivery is unconfirmed." else "", Modifier.verticalScroll(rememberScrollState())) }
    }, confirmButton = { Action(Glyph.Close, "Close") { show = false } })
    Box(Modifier.fillMaxWidth().padding(top = if (grouped) 3.dp else 10.dp), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
        Column(Modifier.fillMaxWidth(.91f).wrapContentWidth(if (mine) Alignment.End else Alignment.Start)
            .clip(shape).background(if (mine) colors.primaryContainer else colors.surfaceContainer)
            .clickable(onClickLabel = "Message details") { show = true }.padding(horizontal = 14.dp, vertical = 9.dp)) {
            val route = "${name(m.from)} to ${name(m.to)}"
            if (!grouped && !m.directWith(hub.selected?.id)) Text("${name(m.from)} → ${name(m.to)}", Modifier.padding(bottom = 4.dp),
                style = type.labelMedium, fontWeight = FontWeight.Bold, color = if (mine) fg else colors.primary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            SelectionContainer { Text(m.text, style = type.bodyLarge, color = fg) }
            Row(Modifier.align(Alignment.End).padding(top = 3.dp).semantics { contentDescription = route },
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(clock(m.at), style = type.labelSmall, color = fg.copy(alpha = .78f))
                if (accepted) Symbol(Glyph.Check, "Accepted by CointOS, delivery unconfirmed", fg, 15)
            }
        }
    }
}

@Composable
private fun Composer(hub: Hub, id: String, send: () -> Unit) {
    val draft = hub.drafts[id].orEmpty()
    val sending = hub.sending[id] == true
    val retry = hub.retrying(id)
    var receipt by remember { mutableStateOf(false) }
    hub.sendErrors[id]?.let { Notice(it, diagnose = hub::diagnose) }
    if (hub.uncertain(id)) Notice(if (retry) "Acceptance unknown. Retry unchanged to avoid duplicates."
        else "Previous acceptance unknown. Sending edited text starts a new message.")
    hub.receipts[id]?.let { event ->
        if (receipt) AlertDialog({ receipt = false }, title = { Text("Accepted by CointOS") }, text = {
            SelectionContainer { Text("Event $event\n\nDelivery and a reply are still unconfirmed.") }
        }, confirmButton = { Action(Glyph.Close, "Close") { receipt = false } })
        Row(Modifier.fillMaxWidth().clickable { receipt = true }.padding(horizontal = 18.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            Symbol(Glyph.Check, "Accepted by CointOS", tint = Tone.Ready.ink(), size = 16)
            Text("Delivery unconfirmed", Modifier.weight(1f), style = type.labelMedium, color = colors.onSurfaceVariant)
            Symbol(Glyph.Info, "View event receipt", tint = colors.onSurfaceVariant, size = 16)
        }
    }
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.Bottom,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        TextField(draft, { hub.drafts[id] = it }, Modifier.weight(1f).semantics { contentDescription = "Message" }, readOnly = sending, maxLines = 4,
            shape = RoundedCornerShape(26.dp), colors = fieldColors())
        FilledIconButton(send, Modifier.size(52.dp), enabled = !sending && draft.isNotBlank()) {
            when {
                sending -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                retry -> Symbol(Glyph.Refresh, "Retry message")
                else -> Symbol(Glyph.Send, "Send message")
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AgentDetails(hub: Hub, agent: Agent, phase: Phase?, close: () -> Unit) {
    ModalBottomSheet(onDismissRequest = close) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(start = 24.dp, end = 24.dp, bottom = 32.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Avatar(agent, 56)
                Column(Modifier.weight(1f)) {
                    SelectionContainer { Text(agent.title, style = type.headlineSmall) }
                    if (agent.id != agent.title) SelectionContainer { Text(agent.id, style = type.bodyMedium, color = colors.primary) }
                }
                StatusDot(agent.state, "State")
                phaseCaption(agent.state)?.let { Text(it, Modifier.widthIn(max = 90.dp), style = type.labelLarge) }
            }
            if (phase != null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Hint("Observed") { Symbol(Glyph.Eye, "Observed", size = 18) }
                    StatusDot(phase.actual ?: "Unknown", "Observed")
                    phaseCaption(phase.actual ?: "Unknown")?.let { Text(it, Modifier.weight(1f, fill = false)) }
                    Hint("Desired") { Symbol(Glyph.Target, "Desired", size = 18) }
                    val desired = phase.desired ?: "Unknown"
                    if (phaseCaption(desired) == null) StatusDot(desired, "Desired")
                    else Text(phaseName(desired), Modifier.weight(1f, fill = false))
                }
            }
            agent.warning(phase)?.let { Notice(it) }
            val parents = agent.ancestors(hub.index)
            if (parents.isNotEmpty()) {
                HorizontalDivider()
                parents.forEach { id ->
                    val parent = hub.index[id]
                    Row(Modifier.fillMaxWidth().clickable(enabled = parent != null) { close(); hub.select(parent) }.padding(vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Symbol(Glyph.Branch, "Parent chain")
                        Column(Modifier.weight(1f)) {
                            Text(parent?.title ?: id, style = type.titleSmall)
                            if (parent != null && id != parent.title) Text(id, style = type.bodySmall)
                        }
                        if (parent != null) Symbol(Glyph.Chevron, "Open parent")
                    }
                }
            }
        }
    }
}
