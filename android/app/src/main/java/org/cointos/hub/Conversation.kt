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
import androidx.compose.ui.unit.sp
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import kotlinx.coroutines.*

@Composable
fun fieldColors() = TextFieldDefaults.colors(
    focusedContainerColor = colors.surfaceContainer,
    unfocusedContainerColor = colors.surfaceContainer,
    focusedIndicatorColor = Color.Transparent,
    unfocusedIndicatorColor = Color.Transparent,
    disabledIndicatorColor = Color.Transparent
)

@Composable
fun Conversation(hub: Hub, agent: Agent, full: Boolean, syncId: Int, timestamps: Boolean) {
    val resolver = LocalContext.current.contentResolver
    val phase = hub.summary?.phases?.get(agent.id)
    Column(Modifier.fillMaxSize()) {
        if (full) {
            Transcript(hub, agent.id, syncId)
            return@Column
        }
        hub.sendErrors[agent.id]?.let { Notice(it, diagnose = hub::diagnose) }
        val failed = hub.failedDrafts[agent.id]
        if (failed != null) {
            val preview = failed.text.take(80).ifBlank { "Attachment" }
            Notice("Previous send unconfirmed: $preview. Sending a new message replaces this retry.",
                retry = { hub.send(agent.id, resolver, retryPrevious = true) })
        } else if (hub.uncertain(agent.id)) Notice(if (hub.retrying(agent.id)) "Send unconfirmed. Retry without editing to avoid duplicates."
            else "Send unconfirmed. Editing sends a new message.")
        agent.warning(phase)?.let { Notice(it) }
        val error = hub.threadError
        if (error != null && (hub.threadTime != null || hub.messages.isNotEmpty())) Notice("Messages may be stale. $error", hub::readThread, hub::diagnose)
        Box(Modifier.weight(1f).fillMaxWidth()) {
            when {
                hub.messages.isNotEmpty() -> Timeline(hub, timestamps)
                hub.reading -> CircularProgressIndicator(Modifier.align(Alignment.Center))
                error != null -> Placeholder(Glyph.Alert, "Couldn’t load messages", error, "Retry", hub::readThread, hub::diagnose)
                else -> Placeholder(Glyph.Chat, "No messages")
            }
        }
        key(agent.id) {
            Composer(hub, agent.id) { hub.send(agent.id, resolver) }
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
private fun Timeline(hub: Hub, timestamps: Boolean) {
    val state = rememberLazyListState()
    // Chat is the user's own thread: agent-to-agent traffic stays out of the feed.
    // A thread with no user traffic at all (a worker's own page) keeps its full history.
    val all = hub.messages.asReversed()
    val messages = remember(all, hub.selected?.id) { all.chatWith(hub.selected?.id).ifEmpty { all } }
    val threshold = with(LocalDensity.current) { 56.dp.roundToPx() }
    var away by rememberSaveable { mutableStateOf(false) }
    var newestSeen by rememberSaveable { mutableStateOf(messages.first().id) }
    val first = messages.first().id
    // Sending always returns to the bottom, even while browsing history.
    var lastSent by rememberSaveable { mutableStateOf<String?>(null) }
    val outbound = messages.firstOrNull { it.mine }?.id
    LaunchedEffect(outbound) {
        if (outbound != null && outbound != lastSent) away = false
        lastSent = outbound
    }

    // Only scrolling can enter history. Key anchoring during layout isn't a scroll.
    LaunchedEffect(state, threshold) {
        snapshotFlow {
            val near = state.firstVisibleItemIndex == 0 && state.firstVisibleItemScrollOffset <= threshold
            when {
                near -> false
                state.isScrollInProgress -> true
                else -> null
            }
        }.collect { if (it != null) away = it }
    }
    // Override stable-key anchoring for the next measure, including asynchronous
    // send echoes. In history retain the visible key even when a burst arrives.
    SideEffect {
        if (!away && first != newestSeen) {
            state.requestScrollToItem(0)
            newestSeen = first
        }
    }
    val unseen = if (away) messages.indexOfFirst { it.id == newestSeen } else 0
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
                    Bubble(hub, message, grouped, timestamps)
                }
            }
        }
        if (away) {
            val jump = { state.requestScrollToItem(0) }
            val position = Modifier.align(Alignment.BottomEnd).padding(12.dp)
            if (unseen != 0) ExtendedFloatingActionButton(
                text = { Text(if (unseen > 0) "$unseen" else "•") },
                icon = { Symbol(Glyph.Latest, "Jump to new messages") }, onClick = jump, modifier = position)
            else SmallFloatingActionButton(jump, position, shape = CircleShape) { Symbol(Glyph.Latest, "Jump to latest") }
        }
    }
}

@Composable
private fun Bubble(hub: Hub, m: Message, grouped: Boolean, timestamps: Boolean) {
    var show by remember { mutableStateOf(false) }
    fun name(id: String) = hub.participant(id)
    val mine = m.mine || (!m.directWith(hub.selected?.id) && m.from == hub.selected?.id)
    val shape = RoundedCornerShape(20.dp, 20.dp, if (mine) 5.dp else 20.dp, if (mine) 20.dp else 5.dp)
    val fg = if (mine) colors.onPrimaryContainer else colors.onSurface
    val accepted = m.mine && hub.receipts.values.contains(m.id)
    if (show) AlertDialog(onDismissRequest = { show = false }, title = { Text("Message details") }, text = {
        SelectionContainer { Text("${name(m.from)} → ${name(m.to)}\n\n${day(m.at)} at ${clock(m.at)}" +
            if (accepted) "\n\nCointOS received this message. Delivery is unconfirmed." else "", Modifier.verticalScroll(rememberScrollState())) }
    }, confirmButton = { Action(Glyph.Close, "Close") { show = false } })
    Box(Modifier.fillMaxWidth().padding(top = if (grouped) 4.dp else 12.dp), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
        Column(Modifier.fillMaxWidth(.91f).wrapContentWidth(if (mine) Alignment.End else Alignment.Start)
            .clip(shape).background(if (mine) colors.primaryContainer else colors.surfaceContainer)
            .clickable(onClickLabel = "Message details") { show = true }.padding(horizontal = 16.dp, vertical = 12.dp)) {
            val route = "${name(m.from)} to ${name(m.to)}"
            if (!grouped && !m.directWith(hub.selected?.id)) Text("${name(m.from)} → ${name(m.to)}", Modifier.padding(bottom = 4.dp),
                style = type.labelMedium, fontWeight = FontWeight.Bold, color = if (mine) fg else colors.primary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (m.text.isNotEmpty()) SelectionContainer { Text(m.text, style = type.bodyLarge.copy(fontSize = 15.sp), color = fg) }
            m.files.forEach { FileLink(hub.server, it) }
            Row(Modifier.align(Alignment.End).padding(top = 3.dp).semantics { contentDescription = route },
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                if (timestamps) Text(clock(m.at), style = type.labelSmall, color = fg.copy(alpha = .78f))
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
    val voice = rememberDictation(hub.server) { hub.drafts[id] = appendSpeech(hub.drafts[id].orEmpty(), it) }
    voice.notice?.let { Notice(it) }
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
            // Keep the IME session active and echo every edit, even during a send.
            TextField(draft, { hub.drafts[id] = it },
                Modifier.fillMaxWidth().semantics { contentDescription = "Message" }, maxLines = 4,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text, autoCorrectEnabled = false,
                    capitalization = KeyboardCapitalization.Sentences), singleLine = false,
                placeholder = { Text("Message", color = colors.onSurfaceVariant) },
                shape = RoundedCornerShape(24.dp), colors = fieldColors())
        }
        Box(Modifier.size(48.dp).clip(CircleShape).combinedClickable(
            enabled = !sending && !voice.finishing, role = Role.Button,
            onLongClickLabel = "Choose dictation service",
            onLongClick = if (voice.listening) null else voice::choose,
            onClick = voice::toggle), contentAlignment = Alignment.Center) {
            when {
                voice.finishing -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                voice.listening -> Symbol(Glyph.Stop, "Stop dictation", colors.error)
                else -> Symbol(Glyph.Mic, "Dictate message")
            }
        }
        FilledIconButton(send, Modifier.size(52.dp), enabled = !sending && !voice.listening && (draft.isNotBlank() || pick != null)) {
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
                }
                StatusDot(agent.state, "State")
                phaseCaption(agent.state)?.let { Text(it, Modifier.widthIn(max = 90.dp), style = type.labelLarge) }
            }
            if (phase != null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Now: ${phaseName(phase.actual ?: "unknown")}", style = type.bodyMedium)
                    phase.desired?.takeIf { it != phase.actual }?.let {
                        Text("Requested: ${phaseName(it)}", style = type.bodyMedium)
                    }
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
                            Text(parent?.displayName ?: "Previous supervisor", style = type.titleSmall)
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
