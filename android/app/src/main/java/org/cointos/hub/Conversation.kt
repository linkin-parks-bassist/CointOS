package org.cointos.hub

import androidx.compose.animation.core.spring
import androidx.compose.animation.core.animate
import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.ui.layout.HorizontalAlignmentLine
import androidx.compose.ui.layout.LastBaseline
import androidx.compose.ui.layout.layout
import androidx.compose.ui.draw.clipToBounds
import kotlin.math.roundToInt
import kotlin.math.tanh
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.*
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import kotlin.math.abs
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.input.TransformedText
import androidx.compose.ui.text.input.OffsetMapping
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.platform.InterceptPlatformTextInput
import androidx.compose.ui.platform.PlatformTextInputInterceptor
import android.text.InputType
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnectionWrapper
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import android.os.SystemClock
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import java.net.URLEncoder
import org.json.JSONArray
import org.json.JSONObject

@Composable
fun fieldColors() = TextFieldDefaults.colors(
    focusedContainerColor = colors.surface,
    unfocusedContainerColor = colors.surface,
    focusedIndicatorColor = colors.primary,
    unfocusedIndicatorColor = Color.Transparent,
    disabledIndicatorColor = Color.Transparent
)

// Terminal-style tail shared by the chat timeline and the TUI transcript: follow the
// inflow while the reader sits at the edge, pause as soon as they scroll up.
internal fun atTail(index: Int, offset: Int, edge: Int) = index == 0 && offset <= edge

@Composable
private fun LazyListState.observeEdge(edge: Int, away: (Boolean) -> Unit) {
    LaunchedEffect(this, edge) {
        snapshotFlow {
            val near = atTail(firstVisibleItemIndex, firstVisibleItemScrollOffset, edge)
            when {
                near -> false
                isScrollInProgress -> true
                else -> null
            }
        }.collect { if (it != null) away(it) }
    }
}

@Composable
fun Conversation(hub: Hub, agent: Agent, timestamps: Boolean) {
    val context = LocalContext.current
    val resolver = context.contentResolver
    val phase = hub.summary?.phases?.get(agent.id)
    val replyDrag = remember(agent.id) { ReplyDrag() }
    val visible = remember(hub.messages, agent.id) { hub.messages.chatWith(agent.id) }
    Column(Modifier.fillMaxSize()) {
        val failed = hub.failedDrafts[agent.id]
        val problem = hub.sendErrors[agent.id]
        if (failed != null && !hub.connection.offline) {
            val preview = failed.text.take(80).ifBlank { "Attachment" }
            Notice("${problem ?: "Previous draft"} · $preview",
                retry = { hub.send(agent.id, resolver, context.cacheDir, retryPrevious = true) }, urgent = problem != null)
        } else if (problem != null) Notice(problem)
        agent.warning(phase)?.let { Notice(it) }
        val error = hub.threadError
        if (visible.isNotEmpty() && error != null) Notice(error, hub::readThread)
        // A first sync is history. An event after an empty sync is a live arrival.
        val synced = remember(agent.id) { mutableStateOf(false) }
        val loaded = hub.threadTime != null || visible.isNotEmpty()
        SideEffect { synced.value = loaded }
        Box(Modifier.weight(1f).fillMaxWidth()) {
            when {
                visible.isNotEmpty() -> Timeline(hub, visible, timestamps, replyDrag, synced.value)
                hub.reading || (hub.connection.offline && hub.threadTime == null) -> CircularProgressIndicator(Modifier.align(Alignment.Center))
                error != null -> Placeholder(Glyph.Alert, "Couldn’t load messages", error, "Retry", hub::readThread, hub::diagnose)
                else -> Placeholder(Glyph.Chat, "No messages")
            }
        }
        key(agent.id) {
            Composer(hub, agent.id, replyDrag) { hub.send(agent.id, resolver, context.cacheDir) }
        }
    }
}

// Chat SSE wakes us for addressed messages. Tool output and edits to the last
// turn don't change the chat sequence, so also sync after a quiet interval.
internal suspend fun followTranscript(
    sequence: () -> Long?,
    interval: Long = 500,
    sync: suspend () -> Unit
) {
    while (currentCoroutineContext().isActive) {
        val seen = sequence()
        sync()
        // Start the timer only after the request finishes, even on slow links.
        withTimeoutOrNull(interval) { snapshotFlow(sequence).first { it != seen } }
    }
}

@Composable
internal fun Transcript(hub: Hub, address: String, syncId: Int,
                        fetch: suspend (String) -> JSONObject = { route -> withContext(Dispatchers.IO) { JSONObject(hub.server.request(route)) } }) {
    val owner = LocalLifecycleOwner.current
    var rows by remember { mutableStateOf(emptyList<TurnBlock>()) }
    var append by remember { mutableStateOf<TailAppend?>(null) }
    var raw by remember { mutableStateOf(false) }
    var pages by remember { mutableStateOf(emptyList<JSONObject>()) }
    var expanded by remember { mutableStateOf(emptySet<String>()) }
    val lines by remember { derivedStateOf { if (raw) rawLines(pages) else visibleLines(rows, expanded) } }
    var before by remember { mutableIntStateOf(0) }
    var cursor by remember { mutableStateOf<Int?>(null) }
    var execution by remember { mutableStateOf("") }
    var error by remember(address) { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var attempt by remember { mutableIntStateOf(0) }
    // The transcript pages are memory-only, so don't restore a history offset
    // without the corresponding rows after activity recreation.
    val list = remember { LazyListState() }
    val edge = with(LocalDensity.current) { 56.dp.roundToPx() }
    val away by remember(list, edge) {
        derivedStateOf { !atTail(list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset, edge) }
    }
    var history by remember { mutableStateOf(false) }
    LaunchedEffect(list.isScrollInProgress) { if (list.isScrollInProgress) history = false }
    val following = !raw && !away && !history && !list.isScrollInProgress
    LaunchedEffect(append, following) {
        if (following) append?.play() else append = null
    }
    suspend fun load(older: Int?) {
        val startedAtTail = !away
        loading = rows.isEmpty() || older != null
        try {
            val route = "transcript?to=" + URLEncoder.encode(address, "UTF-8") + "&full=1" +
                (older?.let { "&before=$it" } ?: "")
            val page = hub.connection.observe { fetch(route) }
            if (older == null && (away || list.isScrollInProgress)) return
            if (older != null && page.getString("execution") != execution) {
                cursor = null
                error = "Execution changed. Jump to latest to see the current transcript."
                return
            }
            val offset = if (page.has("cursor")) page.getInt("cursor") else page.getInt("before")
            val batch = transcriptBlocks(page, offset)
            val sameExecution = execution == page.getString("execution")
            if (!sameExecution) expanded = emptySet()
            pages = if (older != null) listOf(page) + pages else listOf(page)
            execution = page.getString("execution")
            before = offset
            error = null
            if (older != null) {
                // A short page may expose the history button even at the tail.
                if (startedAtTail && !away && !list.isScrollInProgress && batch.isNotEmpty())
                    list.requestScrollToItem(lines.size)
                history = true
                append = null
                rows = batch + rows
                cursor = null
            } else if (batch != rows) {
                // Compare against the last complete snapshot, not the animated prefix.
                // An early SSE wake therefore catches up instead of queuing more work.
                append = if (sameExecution) tailAppend(rows, batch) else null
                expanded = expanded.intersect(batch.map { it.key }.toSet())
                rows = batch
                list.requestScrollToItem(0)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = e.featureHint()
            cursor = null
        } finally {
            if (currentCoroutineContext().isActive) loading = false
        }
    }
    val older = cursor
    LaunchedEffect(owner, syncId, attempt, older, following && older == null) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            if (older != null) load(older)
            else if (following) followTranscript({ hub.messages.lastOrNull()?.seq }) { load(null) }
        }
    }
    Column(Modifier.fillMaxSize().background(TuiPage)) {
        ConnectionBanner(error) { Notice(it, if (away) null else ({ attempt++ }), terminal = true) }
        if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (pages.isNotEmpty()) Row(Modifier.fillMaxWidth().background(TuiPage).padding(horizontal = 12.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            val modeColor = when {
                raw -> TuiStatus
                following -> TuiGreen
                else -> TuiAmber
            }
            Text(if (raw) "Record" else if (following) "● Live" else "History", Modifier.weight(1f),
                color = modeColor, fontFamily = FontFamily.Monospace, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
            Text(if (raw) "‹ Log" else "{ } Raw", Modifier
                .background(TuiToolSurface)
                .clickable {
                    raw = !raw
                    list.requestScrollToItem(0)
                }.padding(vertical = 6.dp, horizontal = 10.dp),
                color = TuiAffordance, fontFamily = FontFamily.Monospace, fontSize = 13.sp, fontWeight = FontWeight.Medium)
        }
        if (!loading && error == null && lines.isEmpty() && !hub.connection.offline)
            Text("No transcript yet", Modifier.padding(16.dp),
                style = type.bodySmall, fontFamily = FontFamily.Monospace, color = TuiTimestamp)
        Box(Modifier.fillMaxSize()) {
            LazyColumn(Modifier.fillMaxSize().background(TuiPanel), state = list, reverseLayout = true,
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp)) {
                items(lines.asReversed(), key = { it.key }) { line ->
                    TuiLine(line, append?.takeIf { it.line == line }) {
                        expanded = if (line.open == true) expanded - line.key else expanded + line.key
                    }
                }
                if (before > 0) item {
                    TextButton({ cursor = before }, enabled = !loading) {
                        Text("Load earlier turns", color = TuiAffordance, fontFamily = FontFamily.Monospace)
                    }
                }
            }
            if (away || history) JumpToLatest {
                history = false
                cursor = null
                list.requestScrollToItem(0)
            }
        }
    }
}

@Composable
private fun BoxScope.JumpToLatest(onClick: () -> Unit) {
    SmallFloatingActionButton(onClick, Modifier.align(Alignment.BottomEnd).padding(12.dp), shape = CircleShape) {
        Symbol(Glyph.Latest, "Jump to latest")
    }
}

private fun toolStatusColor(status: String, failed: Boolean): Color = when {
    failed -> TuiRed
    status.lowercase() in setOf("completed", "ok", "success", "done") -> TuiGreen
    status.lowercase() in setOf("running", "pending", "in_progress") -> TuiStatus
    status.lowercase() in setOf("error", "failed", "failure", "cancelled", "canceled") -> TuiRed
    else -> TuiTimestamp
}

@Composable
private fun TuiLine(line: TurnLine, append: TailAppend?, toggle: () -> Unit) {
    val tool = line.open != null
    val (glyph, glyphInk, ink) = when (line.kind) {
        TuiKind.Event -> Triple("◇", TuiGreen, TuiGreen)
        TuiKind.User -> Triple("›", TuiPrompt, TuiPrompt)
        TuiKind.Thinking -> Triple("┊", TuiThinking, TuiThinking)
        TuiKind.Tool -> Triple(
            if (line.open == true) "▾" else "▸",
            if (line.failed) TuiRed else TuiAffordance,
            if (line.failed) TuiRed else TuiAmber,
        )
        TuiKind.Output -> Triple("│", TuiOutput, TuiOutput)
        TuiKind.Error -> Triple("!", TuiRed, TuiRed)
        TuiKind.System -> Triple("·", TuiStatus, TuiStatus)
        TuiKind.Detail -> Triple("│", if (line.section || line.code) TuiAmber else TuiTimestamp, if (line.section) TuiAmber else TuiDetail)
        else -> Triple("╷", TuiAssistant.copy(alpha = 0.65f), TuiInk)
    }
    val rowSurface = when {
        tool && line.failed -> Modifier.background(TuiErrorSurface).clickable(onClick = toggle).padding(horizontal = 6.dp)
        tool -> Modifier.background(TuiToolSurface).clickable(onClick = toggle).padding(horizontal = 6.dp)
        line.kind == TuiKind.Error -> Modifier.background(TuiErrorSurface).padding(horizontal = 6.dp)
        else -> Modifier
    }
    Column(Modifier.fillMaxWidth()) {
        if (line.header != null) {
            Row(
                Modifier.fillMaxWidth().padding(top = 8.dp, bottom = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("◆", Modifier.width(18.dp), color = TuiAssistant, fontFamily = FontFamily.Monospace, fontSize = 14.sp)
                Text("assistant", color = TuiAssistant, fontFamily = FontFamily.Monospace, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                if (line.header.isNotBlank()) {
                    Text("  ${line.header}", color = TuiTimestamp, fontFamily = FontFamily.Monospace, fontSize = 12.sp)
                }
            }
        }
        Row(
            Modifier.fillMaxWidth().then(rowSurface).padding(vertical = if (tool) 6.dp else 2.dp),
            verticalAlignment = if (tool) Alignment.CenterVertically else Alignment.Top,
        ) {
            Text(
                glyph,
                Modifier.width(18.dp),
                color = glyphInk,
                fontFamily = FontFamily.Monospace,
                fontSize = 16.sp,
                fontWeight = if (line.kind in listOf(TuiKind.User, TuiKind.Error) || tool) FontWeight.Bold else FontWeight.Normal,
            )
            val text = append?.shown ?: line.text
            when {
                tool -> {
                    val styled = remember(text, line.status, line.failed) {
                        val split = text.indexOf("  ")
                        buildAnnotatedString {
                            if (split < 0) {
                                withStyle(SpanStyle(color = ink, fontWeight = FontWeight.Bold)) { append(text) }
                            } else {
                                val name = text.substring(0, split)
                                val tail = text.substring(split + 2)
                                withStyle(SpanStyle(color = ink, fontWeight = FontWeight.Bold)) { append(name) }
                                append("  ")
                                val tailColor = if (tail == line.status && line.status.isNotBlank()) {
                                    toolStatusColor(line.status, line.failed)
                                } else {
                                    TuiToolArg
                                }
                                withStyle(SpanStyle(color = tailColor)) { append(tail) }
                            }
                        }
                    }
                    Text(
                        styled,
                        Modifier.weight(1f),
                        fontFamily = FontFamily.Monospace,
                        fontSize = 15.sp,
                        lineHeight = 19.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (line.status.isNotBlank() && !text.endsWith("  ${line.status}")) {
                        Text(
                            line.status,
                            Modifier.padding(start = 8.dp),
                            color = toolStatusColor(line.status, line.failed),
                            fontFamily = FontFamily.Monospace,
                            fontSize = 12.sp,
                            fontWeight = if (line.failed) FontWeight.Bold else FontWeight.Medium,
                            maxLines = 1,
                        )
                    }
                }
                line.code -> {
                    Text(
                        text,
                        Modifier.weight(1f).background(TuiCodeSurface).padding(8.dp),
                        color = TuiCode,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 13.sp,
                        lineHeight = 18.sp,
                    )
                }
                line.section -> {
                    Text(
                        text,
                        Modifier.weight(1f).padding(top = 4.dp),
                        color = ink,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        lineHeight = 16.sp,
                    )
                }
                line.kind in listOf(TuiKind.Assistant, TuiKind.Text, TuiKind.Output, TuiKind.Event) -> {
                    TerminalMarkdown(text, ink, Modifier.weight(1f))
                }
                else -> {
                    Text(
                        text,
                        Modifier.weight(1f),
                        color = ink,
                        fontFamily = FontFamily.Monospace,
                        fontSize = if (line.kind in listOf(TuiKind.System, TuiKind.Thinking, TuiKind.Detail)) 13.sp else 15.sp,
                        lineHeight = 19.sp,
                    )
                }
            }
        }
    }
}

@Composable
private fun Timeline(hub: Hub, visible: List<Message>, timestamps: Boolean, replyDrag: ReplyDrag, synced: Boolean) {
    val state = rememberLazyListState()
    val gesture = remember(state) { ListMenuGesture(state) }
    val messages = remember(visible) { visible.asReversed() }
    val threshold = with(LocalDensity.current) { 56.dp.roundToPx() }
    var away by rememberSaveable { mutableStateOf(false) }
    var newestSeen by rememberSaveable { mutableStateOf(messages.first().id) }
    val first = messages.first().id
    // Keep the clock outside lazy items so recycling a row can't replay its entrance.
    val previousHead = remember { mutableStateOf(if (synced) null else first) }
    val arrivals = remember(first) {
        messages.takeWhile { it.id != previousHead.value }.map { it.id }.toSet()
    }
    SideEffect { previousHead.value = first }
    val entry = remember(first) { Animatable(if (arrivals.isEmpty()) 1f else 0f) }
    LaunchedEffect(entry) { if (entry.value < 1f) entry.animateTo(1f, tween(180)) }
    val scope = rememberCoroutineScope()
    val travel = with(LocalDensity.current) { 120.dp.roundToPx() }
    fun settleTail() {
        newestSeen = first
        scope.launch {
            // Bound the visible travel even when returning from deep history.
            if (state.firstVisibleItemIndex > 0 || state.firstVisibleItemScrollOffset > travel)
                state.scrollToItem(0, travel)
            state.animateScrollBy(-travel.toFloat(), tween(190))
        }
    }
    // Sending always returns to the bottom, even while browsing history.
    var lastSent by rememberSaveable { mutableStateOf<String?>(null) }
    val outbound = messages.firstOrNull { it.mine }?.id
    LaunchedEffect(outbound) {
        if (away && outbound != null && outbound != lastSent) settleTail()
        lastSent = outbound
    }

    // Only scrolling can enter history. Key anchoring during layout isn't a scroll.
    state.observeEdge(threshold) { away = it }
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
        LazyColumn(gesture.observer.fillMaxSize(), state = state, reverseLayout = true, contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
            itemsIndexed(messages, key = { _, message -> "event:${message.id}" }) { i, message ->
                val previous = messages.getOrNull(i + 1)
                val newDay = previous == null || local(previous.at).toLocalDate() != local(message.at).toLocalDate()
                val grouped = !newDay && previous.from == message.from && previous.to == message.to && message.at - previous.at in 0L..300000L
                val motion = Modifier.animateItem(fadeInSpec = null, placementSpec = tween(180), fadeOutSpec = null)
                Column(if (message.id !in arrivals) motion else motion.graphicsLayer {
                    val remaining = 1f - entry.value
                    alpha = entry.value
                    translationX = remaining * (if (message.mine) 10.dp else (-10).dp).toPx()
                    // Follow the previous row up, but don't fly in a whole photo.
                    translationY = remaining * minOf(size.height, 72.dp.toPx())
                }) {
                    if (newDay) Box(Modifier.fillMaxWidth().padding(vertical = 12.dp), contentAlignment = Alignment.Center) {
                        Text(day(message.at), Modifier.background(colors.primaryContainer)
                            .padding(horizontal = 12.dp, vertical = 4.dp),
                            style = type.labelMedium, color = colors.onSurfaceVariant)
                    }
                    Bubble(hub, message, grouped, timestamps, replyDrag, gesture)
                }
            }
        }
        if (away) {
            val position = Modifier.align(Alignment.BottomEnd).padding(12.dp)
            if (unseen != 0) ExtendedFloatingActionButton(
                text = { Text(if (unseen > 0) "$unseen" else "•") },
                icon = { Symbol(Glyph.Latest, "Jump to new messages") }, onClick = ::settleTail, modifier = position)
            else JumpToLatest(::settleTail)
        }
    }
}

@Composable
private fun Bubble(hub: Hub, m: Message, grouped: Boolean, timestamps: Boolean, replyDrag: ReplyDrag, gesture: ListMenuGesture) {
    var menu by remember(m.id) { mutableStateOf(false) }
    var shift by remember { mutableFloatStateOf(0f) }
    val scope = rememberCoroutineScope()
    fun name(id: String) = hub.participant(id)
    fun replyHere() {
        val thread = hub.selected?.id ?: return
        hub.attachReply(thread, m)
    }
    val mine = m.mine || (!m.directWith(hub.selected?.id) && m.from == hub.selected?.id)
    val fg = if (mine) colors.inverseOnSurface else colors.onSurface
    val accepted = m.mine && hub.receipts.values.contains(m.id)
    Box(Modifier.fillMaxWidth().padding(top = if (grouped) 10.dp else 18.dp), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
        Column(Modifier.fillMaxWidth(.91f).wrapContentWidth(if (mine) Alignment.End else Alignment.Start)
            .pointerInput(m.id) {
                // Measure in stationary coordinates; only the bubble below this modifier moves.
                val claim = 64.dp.toPx()
                val limit = 96.dp.toPx()
                var returnJob: Job? = null
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                    var dragging = false
                    var delta = Offset.Zero
                    var start = 0f
                    try {
                        while (true) {
                            val change = awaitPointerEvent(PointerEventPass.Initial).changes.singleOrNull() ?: break
                            if (change.id != down.id || change.isConsumed) break
                            delta += change.position - change.previousPosition
                            if (!dragging && delta.getDistance() > viewConfiguration.touchSlop) {
                                if (delta.x <= 2 * abs(delta.y)) break
                                returnJob?.cancel()
                                start = shift
                                replyDrag.preview = m.reference()
                                dragging = true
                            }
                            if (dragging) {
                                // Take up touch slop continuously, then ease into resistance instead of a hard stop.
                                val travel = (delta.x - viewConfiguration.touchSlop).coerceAtLeast(0f)
                                shift = start + (limit - start) * tanh(travel / limit)
                                if (hub.replies[hub.selected?.id] == null) replyDrag.progress = shift / limit
                                change.consume()
                                if (!change.pressed && delta.x >= claim) replyHere()
                            }
                            if (!change.pressed) break
                        }
                    } finally {
                        if (dragging) {
                            replyDrag.preview = null
                            returnJob = scope.launch {
                                animate(shift, 0f, animationSpec = replySpring) { value, _ -> shift = value }
                            }
                        }
                    }
                }
            }
            .graphicsLayer { translationX = shift },
            horizontalAlignment = if (mine) Alignment.End else Alignment.Start) {
            val (media, documents) = m.files.partition { it.inlineImage() || it.inlineVideo() }
            media.forEach { file ->
                key(hub.server.origin, m.id, file) { InlineMedia(hub, m, file, gesture) }
                Spacer(Modifier.height(4.dp))
            }
            BubbleContent(accepted, fg, Modifier
                .paperCard(outgoing = mine)
                .semantics { onLongClick("Message actions") { menu = true; true } }
                .pointerInput(m.id, gesture) {
                    // Observe before child file links. Media tiles own their own Save + message menu.
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                        val releasedOrMoved = withTimeoutOrNull(viewConfiguration.longPressTimeoutMillis) {
                            do {
                                val change = awaitPointerEvent(PointerEventPass.Initial).changes.singleOrNull() ?: break
                            } while (change.id == down.id && change.pressed && !change.isConsumed &&
                                (change.position - down.position).getDistance() <= viewConfiguration.touchSlop)
                            true
                        }
                        if (releasedOrMoved == null && gesture.allowsHold) {
                            menu = true
                            do {
                                val held = awaitPointerEvent(PointerEventPass.Initial)
                                held.changes.forEach { it.consume() }
                            } while (held.changes.any { it.pressed })
                        }
                    }
                }
                .padding(start = 16.dp, end = 16.dp, top = if (mine && m.reply != null) 6.dp else 12.dp, bottom = 12.dp)) {
                MessageMenu(hub, m, menu, { menu = false })
                val route = "${name(m.from)} to ${name(m.to)}"
                // Measure the clock first so wrapping cannot push it below the last line.
                Row {
                    Column(Modifier.weight(1f, fill = false).alignBy(LastBaseline)) {
                        if (!grouped && !m.directWith(hub.selected?.id)) Text("${name(m.from)} → ${name(m.to)}", Modifier.padding(bottom = 4.dp),
                            style = type.labelMedium, fontWeight = FontWeight.Bold, color = if (mine) fg else colors.primary, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        m.reply?.let { ReplyPreview(hub, it, if (mine) Site.Supporting else fg, mine) }
                        if (m.text.isNotEmpty()) Text(m.text, style = type.bodyMedium, color = fg)
                        CompositionLocalProvider(LocalContentColor provides if (mine) Site.Prompt else colors.primary) {
                            documents.forEach { file -> FileLink(hub, file) }
                        }
                    }
                    Box(Modifier.alignBy(LastBaseline).semantics { contentDescription = route }) {
                        if (timestamps) Text(clock(m.at), Modifier.padding(start = 8.dp), style = type.bodySmall.copy(fontSize = 12.sp, lineHeight = 17.sp),
                            color = if (mine) Site.TranscriptShadow else Site.Faint)
                    }
                }
            }
        }
    }
}

@Composable
private fun BubbleContent(accepted: Boolean, tint: Color, modifier: Modifier, content: @Composable ColumnScope.() -> Unit) {
    Box {
        Column(modifier, content = content)
        // Only the padded bubble sets the size. The check occupies its trailing inset.
        if (accepted) Box(Modifier.matchParentSize().padding(end = 2.dp, bottom = 2.dp),
            contentAlignment = Alignment.BottomEnd) {
            Symbol(Glyph.Check, "Accepted by CointOS, delivery unconfirmed", tint, 13)
        }
    }
}

internal val composerKeyboardOptions = KeyboardOptions(
    keyboardType = KeyboardType.Text,
    capitalization = KeyboardCapitalization.Sentences,
    autoCorrectEnabled = true,
    imeAction = ImeAction.Default,
)

@Composable
private fun ReplyImage(hub: Hub, reply: ReplyReference) {
    reply.image?.let { file ->
        val server = hub.server
        val context = LocalContext.current
        val pixels = with(LocalDensity.current) { 40.dp.roundToPx() }
        key(server.origin, reply.id, file, pixels) {
            val thumbnail by produceState<ImageBitmap?>(null, server.origin, reply.id, file, pixels) {
                value = try {
                    // The sender and snippet still identify an unavailable image.
                    loadChatBitmap(context.applicationContext, server, reply.id, file,
                        maxOf(pixels * 2, 96), maxOf(pixels.toLong() * pixels * 4, 4096))?.asImageBitmap()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    null
                }
            }
            thumbnail?.let {
                Image(it, file.name, Modifier.size(40.dp),
                    contentScale = ContentScale.Crop)
            }
        }
    }
}

@Composable
private fun ReplyPreview(hub: Hub, reply: ReplyReference, tint: Color, compact: Boolean) {
    Row(Modifier.padding(bottom = if (compact) 2.dp else 4.dp).background(tint.copy(alpha = .08f))
        .padding(start = if (compact) 6.dp else 10.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        ReplyImage(hub, reply)
        Column(Modifier.weight(1f, fill = false).padding(vertical = if (compact) 2.dp else 6.dp)) {
            Text(if (reply.publisher.isEmpty()) "Reply" else hub.participant(reply.publisher), color = tint, style = type.labelMedium,
                fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(reply.snippet, color = tint, style = type.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

// A preview never changes the draft. Only release past the claim distance attaches the reply.
internal class ReplyDrag {
    var preview by mutableStateOf<ReplyReference?>(null)
    var progress by mutableFloatStateOf(0f)
}

private val replySpring = spring<Float>(dampingRatio = .9f, stiffness = 1050f)

@Composable
private fun InlineReply(hub: Hub, id: String, drag: ReplyDrag) {
    val attached = hub.replies[id]
    val preview = drag.preview
    var last by remember(id) { mutableStateOf(attached) }
    val shown = attached ?: preview
    // Keep the row measured through dismissal; reveal it from the composer edge.
    if (shown != null) SideEffect { last = shown }
    LaunchedEffect(attached, preview) {
        if (preview == null) {
            val target = if (attached == null) 0f else 1f
            if (drag.progress != target) animate(drag.progress, target, animationSpec = replySpring) { value, _ ->
                if (drag.preview == null) drag.progress = value
            }
            if (attached == null) last = null
        }
    }
    val reply = shown ?: last ?: return
    Box(Modifier.clipToBounds().layout { measurable, constraints ->
        val row = measurable.measure(constraints)
        val fraction = drag.progress.coerceIn(0f, 1f)
        layout(row.width, (row.height * fraction).roundToInt()) {
            row.placeWithLayer(0, 0) { alpha = fraction }
        }
    }) {
        ComposerReply(hub, reply) { hub.cancelReply(id) }
    }
}

@Composable
private fun ComposerReply(hub: Hub, reply: ReplyReference, cancel: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(start = 10.dp, end = 8.dp, top = 8.dp)
        .testTag("Inline reply")
        .background(colors.primaryContainer),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Spacer(Modifier.size(5.dp, 48.dp).background(Site.Bright))
        ReplyImage(hub, reply)
        Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
            Text(if (reply.publisher.isEmpty()) "Reply" else hub.participant(reply.publisher),
                color = colors.primary, style = type.labelLarge, fontWeight = FontWeight.Bold,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(reply.snippet, color = colors.onSurface, style = type.bodyMedium,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        IconButton(cancel) { Symbol(Glyph.Close, "Cancel reply", colors.onSurfaceVariant, 19) }
    }
}

// Match Telegram's Android composer: multiline text with sentence caps, no
// app-supplied AUTO_CORRECT bit, and the IME_NO_EXTRACT_UI/DONE options its
// EditText reports. Compose's defaults (AUTO_CORRECT + NO_FULLSCREEN +
// UNSPECIFIED action) are not what HeliBoard treats as a normal chat field.
internal const val COMPOSER_INPUT_TYPE = InputType.TYPE_CLASS_TEXT or
    InputType.TYPE_TEXT_FLAG_CAP_SENTENCES or InputType.TYPE_TEXT_FLAG_MULTI_LINE
internal const val COMPOSER_IME_OPTIONS = EditorInfo.IME_FLAG_NO_ENTER_ACTION or
    EditorInfo.IME_FLAG_NO_EXTRACT_UI or EditorInfo.IME_ACTION_DONE

// Compose buffers commitText until the outer batch ends, but dispatches editor
// actions immediately. Let the correction reach the draft before Hub snapshots it.
// Also remove the double-space period that HeliBoard/Gboard insert by deleting
// the preceding space and committing ". ": restore the single space instead.
@OptIn(ExperimentalComposeUiApi::class)
private val composerInput = PlatformTextInputInterceptor { request, session ->
    session.startInputMethod { info ->
        val target = request.createInputConnection(info)
        info.inputType = COMPOSER_INPUT_TYPE
        info.imeOptions = COMPOSER_IME_OPTIONS
        object : InputConnectionWrapper(target, false) {
            private var depth = 0
            private var pendingSend = false
            private var deletedSpace = false

            override fun beginBatchEdit(): Boolean =
                super.beginBatchEdit().also { if (it) depth++ }

            override fun performEditorAction(actionCode: Int): Boolean {
                if (depth == 0 || actionCode != EditorInfo.IME_ACTION_SEND)
                    return super.performEditorAction(actionCode)
                pendingSend = true
                return true
            }

            override fun endBatchEdit(): Boolean {
                val result = super.endBatchEdit()
                if (depth > 0 && --depth == 0 && pendingSend) {
                    pendingSend = false
                    super.performEditorAction(EditorInfo.IME_ACTION_SEND)
                }
                return result
            }

            private fun deletedOneSpace(beforeLength: Int, afterLength: Int): Boolean =
                beforeLength == 1 && afterLength == 0 &&
                    target.getTextBeforeCursor(1, 0)?.toString() == " "

            override fun deleteSurroundingText(beforeLength: Int, afterLength: Int): Boolean {
                val spaces = deletedOneSpace(beforeLength, afterLength)
                val result = super.deleteSurroundingText(beforeLength, afterLength)
                deletedSpace = result && spaces
                return result
            }

            override fun deleteSurroundingTextInCodePoints(beforeLength: Int, afterLength: Int): Boolean {
                val spaces = deletedOneSpace(beforeLength, afterLength)
                val result = super.deleteSurroundingTextInCodePoints(beforeLength, afterLength)
                deletedSpace = result && spaces
                return result
            }

            override fun setComposingText(text: CharSequence?, newCursorPosition: Int): Boolean {
                deletedSpace = false
                return super.setComposingText(text, newCursorPosition)
            }

            override fun finishComposingText(): Boolean {
                deletedSpace = false
                return super.finishComposingText()
            }

            override fun commitText(text: CharSequence?, newCursorPosition: Int): Boolean {
                val restoreSpace = deletedSpace
                deletedSpace = false
                val value = text?.toString()
                if (restoreSpace && (value == ". " || value == ".\u00A0"))
                    return super.commitText(" ", newCursorPosition)
                return super.commitText(text, newCursorPosition)
            }
        }
    }
}

private val TypingRowCentre = HorizontalAlignmentLine { a, b -> minOf(a, b) }

@OptIn(ExperimentalComposeUiApi::class, ExperimentalMaterial3Api::class)
@Composable
internal fun Composer(hub: Hub, id: String, replyDrag: ReplyDrag = remember { ReplyDrag() },
                      dictation: Dictation? = null, send: () -> Unit) {
    val sending = hub.sending[id] == true
    val retry = !hub.connection.offline && hub.retrying(id)
    val voice = dictation ?: rememberDictation(hub, id)
    val draft = hub.drafts[id].orEmpty()
    // Keep the IME editing only the real draft. Selection in provisional words
    // maps to its end, so corrections cannot commit a stale ASR hypothesis.
    val preview = remember(voice.partial) {
        val words = voice.partial
        if (words.isBlank()) VisualTransformation.None else VisualTransformation { original ->
            val shown = appendSpeech(original.text, words)
            TransformedText(AnnotatedString(shown), object : OffsetMapping {
                override fun originalToTransformed(offset: Int) = if (offset == original.length) shown.length else offset
                override fun transformedToOriginal(offset: Int) = offset.coerceAtMost(original.length)
            })
        }
    }
    val pick = hub.picks[id]
    // The last IME edit can precede recomposition, so check the live draft on Send.
    fun canSend() = hub.sending[id] != true && !voice.listening &&
        (!hub.drafts[id].isNullOrBlank() || hub.picks[id] != null)
    val context = LocalContext.current
    val resolver = context.contentResolver
    val scope = rememberCoroutineScope()
    // Freeze the pick immediately: metadata and bytes are read together at pick time,
    // so a later retry cannot upload content the user never chose.
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) scope.launch {
            val replacement = withContext(Dispatchers.IO) { runCatching { capturePick(resolver, uri, context.cacheDir) } }
                .getOrDefault(Pick(uri))
            hub.picks.put(id, replacement).discardSnapshots()
        }
    }
    Column {
        hub.voiceDrafts[id]?.let { Notice("Voice draft: ${it.take(100)}") }
        if (voice.listening && !voice.finishing) VoiceHoldHint(voice)
        Row(Modifier.fillMaxWidth().paperBar(topRule = true).padding(start = 8.dp, end = 12.dp, top = 8.dp, bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            // Align Send with the growing input, excluding the animated quote above it.
            Column(Modifier.weight(1f).alignBy(TypingRowCentre).testTag("Composer surface")
                .background(colors.surface).border(1.dp, colors.outlineVariant)) {
                InlineReply(hub, id, replyDrag)
                Row(Modifier.fillMaxWidth().layout { measurable, constraints ->
                    val row = measurable.measure(constraints)
                    layout(row.width, row.height, mapOf(TypingRowCentre to row.height / 2)) {
                        row.placeRelative(0, 0)
                    }
                }, verticalAlignment = Alignment.CenterVertically) {
                    IconButton({ picker.launch(arrayOf("*/*")) }, enabled = !sending) { Symbol(Glyph.Attach, "Attach file") }
                    Column(Modifier.weight(1f)) {
                        if (pick != null) {
                            val name = pick.parts().joinToString { it.name ?: "File" }
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(name, Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                                IconButton({ hub.picks.remove(id).discardSnapshots() }, enabled = !sending) { Symbol(Glyph.Close, "Remove file") }
                            }
                        }
                        // Keep the IME session active and echo every edit, even during a send.
                        InterceptPlatformTextInput(composerInput) {
                            val interactions = remember { MutableInteractionSource() }
                            BasicTextField(draft, { hub.drafts[id] = it },
                                Modifier.fillMaxWidth().semantics { contentDescription = "Message" },
                                textStyle = type.bodyMedium.copy(color = colors.onSurface),
                                visualTransformation = preview,
                                cursorBrush = SolidColor(colors.primary),
                                interactionSource = interactions,
                                maxLines = 4,
                                keyboardOptions = composerKeyboardOptions, singleLine = false,
                                keyboardActions = KeyboardActions(onSend = { if (canSend()) send() })
                            ) { editor ->
                                TextFieldDefaults.DecorationBox(
                                    value = draft, innerTextField = editor, enabled = true, singleLine = false,
                                    visualTransformation = preview, interactionSource = interactions,
                                    contentPadding = PaddingValues(horizontal = 4.dp, vertical = 12.dp),
                                    placeholder = { Text("Message", style = type.bodyMedium, color = colors.onSurfaceVariant) },
                                    shape = RectangleShape, colors = fieldColors().copy(
                                        focusedIndicatorColor = Color.Transparent,
                                        errorIndicatorColor = Color.Transparent))
                            }
                        }
                    }
                    Box(Modifier.size(48.dp).testTag("Composer mic").clip(CircleShape)
                        .then(if (voice.phase == HoldPhase.Locked) Modifier.clickable { voice.stopLocked() } else Modifier)
                        .pointerInput(sending, voice) {
                        awaitEachGesture {
                            val down = awaitFirstDown()
                            if (sending || voice.listening) return@awaitEachGesture
                            down.consume()
                            voice.press()
                            if (!voice.listening) return@awaitEachGesture
                            val cancel = 70.dp.toPx()
                            val lock = 90.dp.toPx()
                            try {
                                while (true) {
                                    val change = awaitPointerEvent().changes.firstOrNull { it.id == down.id }
                                    if (change == null || change.isConsumed) {
                                        voice.cancel()
                                        break
                                    }
                                    change.consume()
                                    val travel = down.position - change.position
                                    voice.drag(travel.x, travel.y, cancel, lock)
                                    if (voice.phase == HoldPhase.Locked) break
                                    if (!voice.listening) break
                                    if (!change.pressed) {
                                        voice.release()
                                        break
                                    }
                                }
                            } catch (e: CancellationException) {
                                voice.cancel()
                                throw e
                            }
                        }
                    }, contentAlignment = Alignment.Center) {
                        when {
                            voice.finishing -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                            voice.phase == HoldPhase.Discarded -> Symbol(Glyph.Close, "Discarded", colors.error)
                            voice.phase == HoldPhase.Locked -> Symbol(Glyph.Lock, "Stop and send", colors.error)
                            voice.listening -> Symbol(Glyph.Stop, "Recording", colors.error)
                            else -> Symbol(Glyph.Mic, "Voice message")
                        }
                    }
                }
            }
            FilledIconButton(send, Modifier.alignBy { it.measuredHeight / 2 }.size(52.dp), shape = RectangleShape, enabled = canSend()) {
                Crossfade(sending, animationSpec = tween(120)) { busy ->
                    when {
                        busy -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                        retry -> Symbol(Glyph.Sync, "Retry message")
                        else -> Symbol(Glyph.Send, "Send message")
                    }
                }
            }
        }
    }
}

@Composable
private fun VoiceHoldHint(voice: Dictation) {
    val start = remember { SystemClock.elapsedRealtime() }
    var seconds by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) {
        while (true) {
            seconds = ((SystemClock.elapsedRealtime() - start) / 1000).toInt()
            delay(250)
        }
    }
    val discarded = voice.phase == HoldPhase.Discarded
    Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 4.dp)
        .background(if (discarded) colors.errorContainer else colors.surfaceContainer)
        .padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (discarded) {
            Symbol(Glyph.Close, tint = colors.error)
            Text("Recording discarded", style = type.labelLarge, color = colors.onErrorContainer)
        } else {
            Symbol(Glyph.Mic, "Recording", colors.error)
            Text("${seconds}s", style = type.labelLarge, color = colors.onSurfaceVariant)
            if (voice.phase == HoldPhase.Locked) {
                Symbol(Glyph.Lock, "Locked", colors.error)
                Text("Tap the mic to stop", Modifier.weight(1f), style = type.labelLarge)
            } else {
                Text("Release to send · ↑ Lock · ← Cancel", Modifier.weight(1f), style = type.labelLarge)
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
                            AgentModel(hub.summary?.phases?.get(id))
                        }
                        if (parent != null) Symbol(Glyph.Chevron, "Open parent")
                    }
                }
            }
        }
    }
}

@Composable
private fun FileLink(hub: Hub, file: ChatFile) {
    val server = hub.server
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    Row(Modifier.clickable(enabled = !busy, onClickLabel = "Open file") {
        busy = true
        scope.launch {
            try {
                val intent = hub.connection.cached { server.viewer(context, file) }
                context.startActivity(intent)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (e.isOutage()) return@launch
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
