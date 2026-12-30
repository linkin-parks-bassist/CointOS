package org.cointos.hub

import androidx.compose.animation.core.spring
import androidx.compose.animation.core.animate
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import kotlin.math.abs
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.KeyboardOptions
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
    focusedContainerColor = colors.surfaceContainer,
    unfocusedContainerColor = colors.surfaceContainer,
    focusedIndicatorColor = Color.Transparent,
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
fun Conversation(hub: Hub, agent: Agent, full: Boolean, syncId: Int, timestamps: Boolean) {
    val context = LocalContext.current
    val resolver = context.contentResolver
    val phase = hub.summary?.phases?.get(agent.id)
    val replyDrag = remember(agent.id) { ReplyDrag() }
    Column(Modifier.fillMaxSize()) {
        if (full) {
            key(hub.server, agent.id) { Transcript(hub, agent.id, syncId) }
            return@Column
        }
        hub.sendErrors[agent.id]?.let { Notice(it, diagnose = hub::diagnose) }
        val failed = hub.failedDrafts[agent.id]
        if (failed != null) {
            val preview = failed.text.take(80).ifBlank { "Attachment" }
            Notice("Previous send unconfirmed: $preview. Sending a new message replaces this retry.",
                retry = { hub.send(agent.id, resolver, context.cacheDir, retryPrevious = true) })
        } else if (hub.uncertain(agent.id)) Notice(if (hub.retrying(agent.id)) "Send unconfirmed. Retry without editing to avoid duplicates."
            else "Send unconfirmed. Editing sends a new message.")
        agent.warning(phase)?.let { Notice(it) }
        val banner = hub.threadBanner
        if (banner != null && (hub.threadTime != null || hub.messages.isNotEmpty())) Notice("Messages may be stale. $banner", hub::readThread, hub::diagnose)
        val error = hub.threadError
        Box(Modifier.weight(1f).fillMaxWidth()) {
            when {
                hub.messages.isNotEmpty() -> Timeline(hub, timestamps, replyDrag)
                hub.reading -> CircularProgressIndicator(Modifier.align(Alignment.Center))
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
    interval: Long = 2000,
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
private fun Transcript(hub: Hub, address: String, syncId: Int) {
    val owner = LocalLifecycleOwner.current
    val server = hub.server
    var rows by remember { mutableStateOf(emptyList<Pair<String, String>>()) }
    var before by remember { mutableIntStateOf(0) }
    var cursor by remember { mutableStateOf<Int?>(null) }
    var execution by remember { mutableStateOf("") }
    var total by remember { mutableIntStateOf(0) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var attempt by remember { mutableIntStateOf(0) }
    // The transcript pages are memory-only, so don't restore a history offset
    // without the corresponding rows after activity recreation.
    val list = remember { LazyListState() }
    val edge = with(LocalDensity.current) { 56.dp.roundToPx() }
    val away by remember(list, edge) {
        derivedStateOf { !atTail(list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset, edge) }
    }
    val following = !away && !list.isScrollInProgress
    suspend fun load(older: Int?) {
        val startedAtTail = !away
        loading = rows.isEmpty() || older != null
        try {
            val page = hub.request {
                val route = "transcript?to=" + URLEncoder.encode(address, "UTF-8") +
                    (older?.let { "&before=$it" } ?: "")
                JSONObject(server.request(route))
            }
            if (older == null && (away || list.isScrollInProgress)) return
            if (older != null && page.getString("execution") != execution) {
                cursor = null
                error = "Execution changed. Tap Live to see the current transcript."
                return
            }
            val batch = parseTranscriptRows(page.getJSONArray("rows"))
            execution = page.getString("execution")
            before = page.getInt("before")
            total = page.optInt("total", 0)
            error = null
            if (older != null) {
                // A short page may expose the history button even at the tail.
                if (startedAtTail && !away && !list.isScrollInProgress && batch.isNotEmpty())
                    list.requestScrollToItem(rows.size)
                rows = batch + rows
                cursor = null
            } else if (batch != rows) {
                rows = batch
                list.requestScrollToItem(0)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = e.connectionHint()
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
        error?.let { Notice(it, if (away) null else ({ attempt++ })) }
        if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(horizontal = 16.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            if (!away && error == null) Text("●", color = TuiGreen, style = type.labelSmall)
            Text(when {
                away -> "paused · scroll down to follow"
                error != null -> "sync failed"
                else -> "live · $total retained turns"
            }, style = type.labelSmall, fontFamily = FontFamily.Monospace, color = TuiDim)
            Spacer(Modifier.weight(1f))
            if (away) TextButton({
                cursor = null
                list.requestScrollToItem(0)
            }) { Text("Live") }
        }
        if (!loading && error == null && rows.isEmpty())
            Text("No retained turns", Modifier.padding(16.dp),
                style = type.bodySmall, fontFamily = FontFamily.Monospace, color = TuiDim)
        LazyColumn(Modifier.fillMaxSize().background(TuiPanel), state = list, reverseLayout = true,
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp)) {
            items(rows.asReversed()) { (label, text) ->
                TuiLine(label, text)
            }
            if (before > 0) item {
                TextButton({ cursor = before }, enabled = !loading) {
                    Text("Load earlier turns", color = TuiDim, fontFamily = FontFamily.Monospace)
                }
            }
        }
    }
}

// Split one transcript page into render rows, capping each row so a huge thinking
// block cannot dominate the list; overflow continues as extra rows with the same label.
internal fun parseTranscriptRows(data: JSONArray): List<Pair<String, String>> = buildList {
    for (i in 0 until data.length()) {
        val row = data.getJSONObject(i)
        val text = row.getString("text")
        val label = row.getString("label")
        add(label to text.take(3000))
        text.drop(3000).chunked(3000).forEach { add(label to it) }
    }
}

// Styling mirrors the OpenCode TUI captures: blue ┃ gutters for user input, a brown
// Thought header with dimmed reasoning behind a faint gutter, grey ◈ tool headers,
// white assistant prose on near-black panels.
@Composable
private fun TuiLine(label: String, text: String) {
    when (tuiKind(label)) {
        TuiKind.User -> Row(Modifier.padding(vertical = 2.dp)) {
            Text("┃", color = TuiBlue, fontFamily = FontFamily.Monospace)
            Text(" " + if (text.isEmpty()) "you" else text, color = TuiDim,
                style = type.labelSmall, fontFamily = FontFamily.Monospace)
        }
        TuiKind.Assistant -> Text(if (text.isEmpty()) "◆ assistant" else "◆ $text",
            Modifier.padding(top = 10.dp), color = TuiInk, style = type.labelMedium,
            fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
        TuiKind.Thinking -> Column {
            Text("Thought", Modifier.padding(top = 8.dp), color = TuiAmber,
                style = type.labelSmall, fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
            if (text.isNotEmpty()) Row {
                Text("┃", color = TuiGutter, fontFamily = FontFamily.Monospace)
                Text(" " + text.trim(), color = TuiThinking,
                    style = type.bodySmall, fontFamily = FontFamily.Monospace)
            }
        }
        TuiKind.Tool -> Text("◈ $label" + if (text.isEmpty()) "" else "  $text",
            Modifier.padding(top = 8.dp), color = TuiGrey, style = type.labelSmall,
            fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
        TuiKind.Error -> Text("⚠ " + text.ifBlank { label },
            color = TuiRed, style = type.bodySmall, fontFamily = FontFamily.Monospace)
        TuiKind.Detail -> if (text.isNotEmpty()) Column {
            Text(label, color = TuiGrey, style = type.labelSmall, fontFamily = FontFamily.Monospace)
            Text(text.trim(), color = TuiThinking,
                style = type.bodySmall, fontFamily = FontFamily.Monospace)
        }
        TuiKind.System -> Text("▪ ${if (text.isEmpty()) label else text}", Modifier.padding(top = 8.dp),
            color = TuiDim, style = type.labelSmall, fontFamily = FontFamily.Monospace)
        TuiKind.Text -> if (text.isNotEmpty()) Text(text.trim(), color = TuiInk,
            style = type.bodySmall, fontFamily = FontFamily.Monospace)
    }
}

@Composable
private fun Timeline(hub: Hub, timestamps: Boolean, replyDrag: ReplyDrag) {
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
                    Bubble(hub, message, grouped, timestamps, replyDrag)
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
private fun Bubble(hub: Hub, m: Message, grouped: Boolean, timestamps: Boolean, replyDrag: ReplyDrag) {
    var shift by remember { mutableFloatStateOf(0f) }
    val scope = rememberCoroutineScope()
    fun name(id: String) = hub.participant(id)
    fun replyHere() {
        val thread = hub.selected?.id ?: return
        hub.attachReply(thread, m)
    }
    val mine = m.mine || (!m.directWith(hub.selected?.id) && m.from == hub.selected?.id)
    val shape = RoundedCornerShape(20.dp, 20.dp, if (mine) 5.dp else 20.dp, if (mine) 20.dp else 5.dp)
    val fg = if (mine) colors.onPrimaryContainer else colors.onSurface
    val accepted = m.mine && hub.receipts.values.contains(m.id)
    Box(Modifier.fillMaxWidth().padding(top = if (grouped) 4.dp else 12.dp), contentAlignment = if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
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
            .graphicsLayer { translationX = shift }
            .clip(shape).background(if (mine) colors.primaryContainer else colors.surfaceContainer)
            .padding(horizontal = 16.dp, vertical = 12.dp)) {
            val route = "${name(m.from)} to ${name(m.to)}"
            if (!grouped && !m.directWith(hub.selected?.id)) Text("${name(m.from)} → ${name(m.to)}", Modifier.padding(bottom = 4.dp),
                style = type.labelMedium, fontWeight = FontWeight.Bold, color = if (mine) fg else colors.primary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            m.reply?.let { ReplyPreview(hub, it, fg) }
            if (m.text.isNotEmpty()) Text(m.text, style = type.bodyLarge.copy(fontSize = 14.sp), color = fg)
            m.files.forEach { file ->
                if (file.inlineImage()) InlineImage(hub, m.id, file)
                FileLink(hub.server, file)
            }
            Row(Modifier.align(Alignment.End).padding(top = 3.dp).semantics { contentDescription = route },
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                if (timestamps) Text(clock(m.at), style = type.labelSmall, color = fg.copy(alpha = .78f))
                if (accepted) Symbol(Glyph.Check, "Accepted by CointOS, delivery unconfirmed", fg, 15)
            }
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
                Image(it, file.name, Modifier.size(40.dp).clip(RoundedCornerShape(6.dp)),
                    contentScale = ContentScale.Crop)
            }
        }
    }
}

@Composable
private fun ReplyPreview(hub: Hub, reply: ReplyReference, tint: Color) {
    Row(Modifier.padding(bottom = 4.dp).clip(RoundedCornerShape(10.dp)).background(tint.copy(alpha = .08f))
        .padding(start = 10.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        ReplyImage(hub, reply)
        Column(Modifier.weight(1f, fill = false).padding(vertical = 6.dp)) {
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
        .testTag("Inline reply").clip(RoundedCornerShape(12.dp))
        .background(colors.primary.copy(alpha = .08f)),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Spacer(Modifier.size(3.dp, 48.dp).background(colors.primary))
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

@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun Composer(hub: Hub, id: String, replyDrag: ReplyDrag = remember { ReplyDrag() }, send: () -> Unit) {
    val draft = hub.drafts[id].orEmpty()
    val sending = hub.sending[id] == true
    val retry = hub.retrying(id)
    val voice = rememberDictation(hub.server) {
        hub.drafts[id] = appendSpeech(hub.drafts[id].orEmpty(), it)
        send()
    }
    voice.notice?.let { Notice(it) }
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
            hub.picks[id] = withContext(Dispatchers.IO) { runCatching { capturePick(resolver, uri, context.cacheDir) } }
                .getOrDefault(Pick(uri))
        }
    }
    Column {
        if (voice.listening && !voice.finishing) VoiceBanner(voice.phase, voice::finish, voice::cancel)
        Row(Modifier.fillMaxWidth().padding(start = 8.dp, end = 12.dp, top = 4.dp, bottom = 8.dp),
            verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            // Keep the input mounted while the quote unfolds inside its surface. The send
            // button stays at the typing edge rather than travelling with the quote.
            Column(Modifier.weight(1f).testTag("Composer surface").clip(RoundedCornerShape(26.dp))
                .background(colors.surfaceContainer)) {
                InlineReply(hub, id, replyDrag)
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    IconButton({ picker.launch(arrayOf("*/*")) }, enabled = !sending) { Symbol(Glyph.Attach, "Attach file") }
                    Column(Modifier.weight(1f)) {
                        if (pick != null) {
                            val name = pick.name ?: "File"
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(name, Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                                IconButton({ hub.picks.remove(id) }, enabled = !sending) { Symbol(Glyph.Close, "Remove file") }
                            }
                        }
                        // Keep the IME session active and echo every edit, even during a send.
                        InterceptPlatformTextInput(composerInput) {
                            TextField(draft, { hub.drafts[id] = it },
                                Modifier.fillMaxWidth().semantics { contentDescription = "Message" },
                                maxLines = 4,
                                keyboardOptions = composerKeyboardOptions, singleLine = false,
                                keyboardActions = KeyboardActions(onSend = { if (canSend()) send() }),
                                placeholder = { Text("Message", color = colors.onSurfaceVariant) },
                                shape = RoundedCornerShape(24.dp), colors = fieldColors())
                        }
                    }
                    Box(Modifier.size(48.dp).clip(CircleShape).pointerInput(sending, voice) {
                        awaitEachGesture {
                            val down = awaitFirstDown()
                            if (sending || voice.listening) return@awaitEachGesture
                            down.consume()
                            voice.press()
                            if (!voice.listening) return@awaitEachGesture
                            val lock = 90.dp.toPx()
                            val cancel = 70.dp.toPx()
                            try {
                                while (true) {
                                    val change = awaitPointerEvent().changes.firstOrNull { it.id == down.id }
                                    if (change == null || change.isConsumed) {
                                        voice.cancel()
                                        break
                                    }
                                    change.consume()
                                    voice.drag(down.position.y - change.position.y, lock, cancel)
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
                            voice.listening -> Symbol(Glyph.Stop, "Recording", colors.error)
                            else -> Symbol(Glyph.Mic, "Voice message")
                        }
                    }
                }
            }
            FilledIconButton(send, Modifier.padding(bottom = 2.dp).size(52.dp), enabled = canSend()) {
                when {
                    sending -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                    retry -> Symbol(Glyph.Sync, "Retry message")
                    else -> Symbol(Glyph.Send, "Send message")
                }
            }
        }
    }
}

@Composable
private fun VoiceBanner(phase: HoldPhase, finish: () -> Unit, discard: () -> Unit) {
    val start = remember { SystemClock.elapsedRealtime() }
    var seconds by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) {
        while (true) {
            seconds = ((SystemClock.elapsedRealtime() - start) / 1000).toInt()
            delay(250)
        }
    }
    val cancelling = phase == HoldPhase.Cancelling
    Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 4.dp)
        .clip(RoundedCornerShape(16.dp))
        .background(if (cancelling) colors.errorContainer else colors.surfaceContainer)
        .padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Symbol(if (cancelling) Glyph.Close else Glyph.Mic, if (cancelling) "Cancelling" else "Recording", colors.error)
        Spacer(Modifier.weight(1f))
        Text("${seconds}s", style = type.labelLarge, color = colors.onSurfaceVariant)
        Action(Glyph.Check, "Finish and send", action = finish)
        Action(Glyph.Close, "Discard recording", action = discard)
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

private sealed interface ImageState {
    data object Loading : ImageState
    data class Ready(val bitmap: ImageBitmap) : ImageState
    data object Failed : ImageState
}

@Composable
private fun InlineImage(hub: Hub, messageId: String, file: ChatFile) {
    val context = LocalContext.current
    var attempt by remember(messageId, file.url) { mutableIntStateOf(0) }
    var full by remember(messageId, file.url) { mutableStateOf(false) }
    val state by produceState<ImageState>(ImageState.Loading,
        hub.server.origin, messageId, file.url, file.size, file.sha256, attempt) {
        value = ImageState.Loading
        value = try {
            val bitmap = loadChatBitmap(context.applicationContext, hub.server, messageId, file)
            if (bitmap == null) ImageState.Failed else ImageState.Ready(bitmap.asImageBitmap())
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            ImageState.Failed
        }
    }
    when (val current = state) {
        ImageState.Loading -> Row(Modifier.padding(top = 6.dp).heightIn(min = 40.dp)
            .semantics(mergeDescendants = true) { contentDescription = "Loading image ${file.name}" },
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
            Text("Loading image…", style = type.labelSmall)
        }
        ImageState.Failed -> Row(Modifier.padding(top = 6.dp).clip(RoundedCornerShape(10.dp))
            .clickable(onClickLabel = "Retry image ${file.name}") { attempt++ }
            .padding(horizontal = 8.dp, vertical = 6.dp)
            .semantics(mergeDescendants = true) { contentDescription = "Image unavailable: ${file.name}. Retry" },
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Symbol(Glyph.Alert, null, colors.error, 18)
            Text("Image unavailable · Retry", style = type.labelSmall, color = colors.onSurfaceVariant)
        }
        is ImageState.Ready -> {
            if (full) FullScreenImage(hub, messageId, file, current.bitmap) { full = false }
            val density = LocalDensity.current
            val maxWidthPx = with(density) { 240.dp.toPx() }
            val maxHeightPx = with(density) { 280.dp.toPx() }
            val bitmap = current.bitmap
            val scale = minOf(1f, maxWidthPx / bitmap.width, maxHeightPx / bitmap.height)
            val width = with(density) { (bitmap.width * scale).coerceAtLeast(1f).toDp() }
            val height = with(density) { (bitmap.height * scale).coerceAtLeast(1f).toDp() }
            Box(Modifier.padding(top = 6.dp).size(width, height).clip(RoundedCornerShape(12.dp))
                .clickable(onClickLabel = "Open image ${file.name} full screen") { full = true }
                .semantics { contentDescription = "Image ${file.name}" }) {
                Image(bitmap, contentDescription = null, modifier = Modifier.fillMaxSize(),
                    contentScale = ContentScale.Crop)
            }
        }
    }
}

@Composable
private fun FullScreenImage(hub: Hub, messageId: String, file: ChatFile,
                            preview: ImageBitmap, onClose: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var large by remember(messageId, file.url) { mutableStateOf<ImageBitmap?>(null) }
    var saving by remember(file.url) { mutableStateOf(false) }
    LaunchedEffect(hub.server.origin, messageId, file.url) {
        large = try {
            loadChatBitmap(context.applicationContext, hub.server, messageId, file,
                FULL_MAX_DIMENSION, FULL_MAX_PIXELS)?.asImageBitmap()
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }
    val saver = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(
        file.mime.takeIf { it.isNotBlank() } ?: "*/*")) { uri ->
        if (uri != null) {
            saving = true
            scope.launch {
                try {
                    withContext(Dispatchers.IO) {
                        val source = hub.server.cachedAttachment(context.applicationContext, file)
                        val output = context.contentResolver.openOutputStream(uri)
                            ?: throw java.io.IOException("No output stream")
                        output.use { out -> source.inputStream().use { it.copyTo(out) } }
                    }
                    android.widget.Toast.makeText(context, "Saved ${file.name}", android.widget.Toast.LENGTH_SHORT).show()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    android.widget.Toast.makeText(context, "Couldn’t save file.", android.widget.Toast.LENGTH_SHORT).show()
                } finally {
                    saving = false
                }
            }
        }
    }
    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Box(Modifier.fillMaxSize().background(Color.Black).safeDrawingPadding()) {
            Image(large ?: preview, contentDescription = "Image ${file.name}",
                modifier = Modifier.fillMaxSize().padding(top = 56.dp, bottom = 64.dp),
                contentScale = ContentScale.Fit)
            Row(Modifier.align(Alignment.TopStart).fillMaxWidth().padding(8.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                IconButton(onClose) { Symbol(Glyph.Close, "Close image", Color.White) }
                Column(Modifier.weight(1f)) {
                    Text(file.name, color = Color.White, style = type.titleSmall,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(android.text.format.Formatter.formatFileSize(context, file.size),
                        color = Color.White.copy(alpha = .75f), style = type.labelSmall)
                }
            }
            Row(Modifier.align(Alignment.BottomCenter).fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically) {
                TextButton({
                    scope.launch {
                        try {
                            val intent = withContext(Dispatchers.IO) {
                                hub.server.viewer(context.applicationContext, file)
                            }
                            context.startActivity(intent)
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            val text = if (e is android.content.ActivityNotFoundException)
                                "No viewer installed for this file." else "Couldn’t open file."
                            android.widget.Toast.makeText(context, text, android.widget.Toast.LENGTH_SHORT).show()
                        }
                    }
                }, enabled = !saving) {
                    Symbol(Glyph.Attach, null, Color.White, 18)
                    Spacer(Modifier.width(6.dp))
                    Text("Open", color = Color.White)
                }
                TextButton({ saver.launch(file.name) }, enabled = !saving) {
                    Text(if (saving) "Saving…" else "Save", color = Color.White)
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
