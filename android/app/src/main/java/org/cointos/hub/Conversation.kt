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
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import kotlinx.coroutines.*
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle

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
    val owner = LocalLifecycleOwner.current
    val server = hub.server
    LaunchedEffect(owner, server, agent.id, hub.chatSync) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) { hub.follow(agent.id, server) }
    }
    var full by remember { mutableStateOf(false) }
    var syncId by remember { mutableIntStateOf(0) }
    var details by remember { mutableStateOf(false) }
    val resolver = LocalContext.current.contentResolver
    val phase = hub.summary?.phases?.get(agent.id)
    val state = phase?.actual ?: agent.state
    val timeline = rememberLazyListState()
    val scope = rememberCoroutineScope()
    if (details) AgentDetails(hub, agent, phase) { details = false }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().background(colors.surfaceContainerLow).padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Action(Glyph.Back, "Back") { hub.select(null) }
            Row(Modifier.weight(1f).clip(RoundedCornerShape(12.dp)).clickable(onClickLabel = "Conversation details") { details = true }
                .padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Avatar(agent, 40)
                Column(Modifier.weight(1f)) {
                    Text(agent.displayName, style = type.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        StatusDot(state)
                        val subtitle = listOfNotNull(phaseCaption(state))
                        if (subtitle.isNotEmpty()) Text(subtitle.joinToString(" · "), color = colors.onSurfaceVariant,
                            style = type.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
            TextButton({ full = !full }) { Text(if (full) "Chat" else "Transcript") }
            Sync(hub.reading, "Sync messages and status") {
                if (full) syncId++ else hub.readThread()
                hub.loadRoster()
            }
        }
        if (full) {
            Transcript(hub, agent.id, syncId)
            return@Column
        }
        hub.sendErrors[agent.id]?.let { Notice(it, diagnose = hub::diagnose) }
        if (hub.uncertain(agent.id)) Notice(if (hub.retrying(agent.id)) "Acceptance unknown. Retry unchanged to avoid duplicates."
            else "Acceptance unknown. Edits start a new message.")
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
            hub.send(agent.id, resolver)
            scope.launch { timeline.scrollToItem(0) }
        }
    }
}

@Composable
private fun Transcript(hub: Hub, address: String, syncId: Int) {
    var rows by remember { mutableStateOf(emptyList<Pair<String, String>>()) }
    var before by remember { mutableIntStateOf(0) }
    var cursor by remember(syncId) { mutableStateOf<Int?>(null) }
    var execution by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var attempt by remember { mutableIntStateOf(0) }
    val list = rememberLazyListState()
    LaunchedEffect(syncId, cursor, attempt) {
        loading = true
        error = null
        try {
            val page = hub.request {
                val route = "transcript?to=" + java.net.URLEncoder.encode(address, "UTF-8") +
                    (cursor?.let { "&before=$it" } ?: "")
                org.json.JSONObject(hub.server.request(route))
            }
            if (cursor != null && page.getString("execution") != execution) {
                cursor = null
                return@LaunchedEffect
            }
            execution = page.getString("execution")
            before = page.getInt("before")
            val data = page.getJSONArray("rows")
            val batch = buildList {
                for (i in 0 until data.length()) {
                    val row = data.getJSONObject(i)
                    val text = row.getString("text")
                    val label = row.getString("label")
                    add(when (label) {
                        "assistant" -> hub.index[address]?.displayName ?: address.displayName()
                        "user", "system", "text", "input", "output", "error" -> label.displayName()
                        else -> hub.index[label]?.displayName ?: label
                    } to text.take(3000))
                    text.drop(3000).chunked(3000).forEach { add("" to it) }
                }
            }
            rows = batch + if (cursor == null) emptyList() else rows
            if (cursor == null) list.scrollToItem(0)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = e.connectionHint()
        } finally {
            if (isActive) loading = false
        }
    }
    error?.let { Notice(it, { attempt++ }) }
    if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (!loading && error == null && rows.isEmpty()) Text("No retained turns")
    LazyColumn(Modifier.fillMaxSize(), state = list, reverseLayout = true, contentPadding = PaddingValues(16.dp)) {
        items(rows.asReversed()) { (label, text) ->
            Column {
                if (label.isNotEmpty()) Text(label, Modifier.padding(top = 12.dp),
                    color = if (label == "Error") colors.error else colors.primary, style = type.labelLarge)
                if (text.isNotEmpty()) SelectionContainer {
                    Text(text, style = type.bodySmall, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace)
                }
            }
        }
        if (before > 0) item {
            TextButton({ cursor = before }, enabled = !loading) { Text("Load earlier turns") }
        }
    }
}

@Composable
private fun Timeline(hub: Hub, state: LazyListState) {
    val messages = hub.messages.asReversed()
    val scope = rememberCoroutineScope()
    val away by remember { derivedStateOf { state.firstVisibleItemIndex > 0 || state.firstVisibleItemScrollOffset > 160 } }
    var newestSeen by remember { mutableStateOf(messages.first().id) }
    val first = messages.first().id
    // LazyColumn anchors stable keys when rows arrive. Keep the live edge pinned
    // only if we were already there before the new layout pass.
    LaunchedEffect(first) {
        if (!away) state.scrollToItem(0)
    }
    val unseen = if (away) messages.indexOfFirst { it.id == newestSeen } else 0
    LaunchedEffect(away, messages.first().id) {
        if (!away) newestSeen = messages.first().id
    }
    Box(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize(), state = state, reverseLayout = true, contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
            itemsIndexed(messages, key = { _, message -> "event:${message.id}" }) { i, message ->
                val previous = messages.getOrNull(i + 1)
                val newDay = previous == null || local(previous.at).toLocalDate() != local(message.at).toLocalDate()
                val grouped = !newDay && previous.from == message.from && previous.to == message.to && message.at - previous.at in 0L..300000L
                Column {
                    if (newDay) Box(Modifier.fillMaxWidth().padding(vertical = 12.dp), contentAlignment = Alignment.Center) {
                        Text(day(message.at), Modifier.background(colors.surfaceContainerLow, CircleShape)
                            .padding(horizontal = 12.dp, vertical = 4.dp),
                            style = type.labelMedium, color = colors.onSurfaceVariant)
                    }
                    Bubble(hub, message, grouped)
                }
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
    fun name(id: String) = if (id in setOf("mailbox:dashboard-chat", "user", "dashboard")) "You" else hub.index[id]?.displayName ?: id.displayName()
    val mine = m.mine
    val shape = RoundedCornerShape(20.dp, 20.dp, if (mine) 5.dp else 20.dp, if (mine) 20.dp else 5.dp)
    val fg = if (mine) colors.onPrimaryContainer else colors.onSurface
    val accepted = mine && hub.receipts.values.contains(m.id)
    if (show) AlertDialog(onDismissRequest = { show = false }, title = { Text("Message details") }, text = {
        SelectionContainer { Text("${name(m.from)} → ${name(m.to)}\n\nEvent ${m.id}\n\n${local(m.at)}" +
            if (accepted) "\n\nAccepted by CointOS. Delivery is unconfirmed." else "", Modifier.verticalScroll(rememberScrollState())) }
    }, confirmButton = { Action(Glyph.Close, "Close") { show = false } })
    Box(Modifier.fillMaxWidth().padding(top = if (grouped) 4.dp else 12.dp), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
        Column(Modifier.fillMaxWidth(.91f).wrapContentWidth(if (mine) Alignment.End else Alignment.Start)
            .clip(shape).background(if (mine) colors.primaryContainer else colors.surfaceContainer)
            .clickable(onClickLabel = "Message details") { show = true }.padding(horizontal = 16.dp, vertical = 12.dp)) {
            val route = "${name(m.from)} to ${name(m.to)}"
            if (!grouped && !m.directWith(hub.selected?.id)) Text("${name(m.from)} → ${name(m.to)}", Modifier.padding(bottom = 4.dp),
                style = type.labelMedium, fontWeight = FontWeight.Bold, color = if (mine) fg else colors.primary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (m.text.isNotEmpty()) SelectionContainer { Text(m.text, style = type.bodyLarge, color = fg) }
            m.files.forEach { FileLink(hub.server, it) }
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
    val pick = hub.picks[id]
    val resolver = LocalContext.current.contentResolver
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) hub.picks[id] = Pick(uri)
    }
    Row(Modifier.fillMaxWidth().padding(end = 12.dp, top = 4.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        IconButton({ picker.launch(arrayOf("*/*")) }, enabled = !sending) { Symbol(Glyph.Attach, "Attach file") }
        Column(Modifier.weight(1f)) {
            if (pick != null) {
                val name by produceState("File", pick.uri) {
                    value = withContext(Dispatchers.IO) { runCatching { resolver.name(pick.uri) }.getOrDefault("File") }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(name, Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                    IconButton({ hub.picks.remove(id) }, enabled = !sending) { Symbol(Glyph.Close, "Remove file") }
                }
            }
            TextField(draft, { hub.drafts[id] = it }, Modifier.fillMaxWidth().semantics { contentDescription = "Message" }, readOnly = sending, maxLines = 4,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text, autoCorrectEnabled = true,
                    capitalization = KeyboardCapitalization.Sentences), singleLine = false,
                placeholder = { Text("Message", color = colors.onSurfaceVariant) },
                shape = RoundedCornerShape(24.dp), colors = fieldColors())
        }
        FilledIconButton(send, Modifier.size(52.dp), enabled = !sending && (draft.isNotBlank() || pick != null)) {
            when {
                sending -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                retry -> Symbol(Glyph.Sync, "Retry message")
                else -> Symbol(Glyph.Send, "Send message")
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun AgentDetails(hub: Hub, agent: Agent, phase: Phase?, close: () -> Unit) {
    ModalBottomSheet(onDismissRequest = close) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(start = 16.dp, end = 16.dp, bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Avatar(agent, 40)
                Column(Modifier.weight(1f)) {
                    SelectionContainer { Text(agent.displayName, style = type.titleMedium) }
                    SelectionContainer { Text("ID: ${agent.id}", style = type.bodyMedium, color = colors.primary) }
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
                parents.forEach { id ->
                    val parent = hub.index[id]
                    Row(Modifier.fillMaxWidth().clickable(enabled = parent != null) { close(); hub.select(parent) }.padding(vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Symbol(Glyph.Branch, "Parent chain")
                        Column(Modifier.weight(1f)) {
                            Text(parent?.displayName ?: id.displayName(), style = type.titleSmall)
                        }
                        if (parent != null) Symbol(Glyph.Chevron, "Open parent")
                    }
                }
            }
        }
    }
}

@Composable
private fun FileLink(server: Server, file: ChatFile) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    Row(Modifier.clickable(enabled = !busy, onClickLabel = "Open file") {
        busy = true
        scope.launch {
            try {
                val intent = withContext(Dispatchers.IO) { server.viewer(context, file) }
                context.startActivity(intent)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val text = if (e is android.content.ActivityNotFoundException) "No viewer installed for this file." else "Couldn’t open file."
                android.widget.Toast.makeText(context, text, android.widget.Toast.LENGTH_SHORT).show()
            } finally {
                busy = false
            }
        }
    }.heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (busy) CircularProgressIndicator(Modifier.size(20.dp)) else Symbol(Glyph.Attach, "File")
        Column {
            Text(file.name, style = type.titleSmall)
            Text(android.text.format.Formatter.formatFileSize(context, file.size), style = type.labelSmall)
        }
    }
}
