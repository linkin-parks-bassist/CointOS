package org.cointos.hub

import androidx.compose.ui.graphics.Color
import org.json.JSONArray

// Palette sampled from live OpenCode TUI renders (tmux capture-pane -e): page #080808,
// content panel #141414, user gutter #7699FE, Thought header #96672B, dim grey #808080,
// connected green #9EE77A, body text near-white #E6E6E6.
internal val TuiPage = Color(0xFF0A0A0A)
internal val TuiPanel = Color(0xFF141414)
internal val TuiInk = Color(0xFFE6E6E6)
internal val TuiThinking = Color(0xFFB8B8B8)
internal val TuiDim = Color(0xFF808080)
internal val TuiGrey = Color(0xFF9A9A9A)
internal val TuiGutter = Color(0xFF3A3A3A)
internal val TuiBlue = Color(0xFF7699FE)
internal val TuiAmber = Color(0xFFC98A45)
internal val TuiGreen = Color(0xFF9EE77A)
internal val TuiRed = Color(0xFFFF7B72)

enum class TuiKind { User, Assistant, System, Event, Thinking, Tool, Detail, Error, Text }

// Classify one transcript row label from cointos/chat.py for TUI-style rendering.
internal fun tuiKind(label: String): TuiKind = when {
    label == "user" -> TuiKind.User
    label == "assistant" -> TuiKind.Assistant
    label in setOf("system", "idle") -> TuiKind.System
    label == "Thinking" -> TuiKind.Thinking
    label == "error" -> TuiKind.Error
    label == "text" -> TuiKind.Text
    label in setOf("input", "output", "file") -> TuiKind.Detail
    else -> TuiKind.Tool // Tool headers arrive as "name · status".
}

internal data class TurnLine(val key: String, val kind: TuiKind, val text: String, val open: Boolean? = null)
internal data class TurnBlock(val key: String, val kind: TuiKind, val title: String, val body: List<TurnLine>)

// context.brief and the OpenCode inbox prefix incoming events with an occurrence clock.
private val eventHeader = Regex("""^\[(#\S+) (time-unknown|\d{4}-\d\d-\d\dT[^\s\]]+)(?: ([^\n\]]+?) (@[^\s\]]+)([^\]]*)\]|([^\]]*)\] User \(via voice transcription\):)[ \n]?""")

private fun eventLines(text: String, emit: (String, TuiKind) -> Unit): Boolean {
    val match = eventHeader.find(text) ?: return false
    val (ref, clock, heading, publisher, flags, voiceFlags) = match.destructured
    val title = when {
        heading.isEmpty() -> "Voice transcription"
        heading.startsWith("Job ") -> heading
        else -> heading.substringAfter(' ')
    }
    val stream = if (title == heading) "" else heading.substringBefore(' ', "")
    emit(title, TuiKind.Event)
    emit(listOf(publisher, stream, ref, (flags + voiceFlags).trim()).filter { it.isNotEmpty() }.joinToString(" · "), TuiKind.Detail)
    emit(clock.replace('T', ' '), TuiKind.Detail)
    val body = text.substring(match.range.last + 1)
    val fields = if (body.trimStart().startsWith('{')) try {
        val parser = org.json.JSONTokener(body)
        (parser.nextValue() as? org.json.JSONObject)?.takeIf { parser.nextClean() == 0.toChar() && it.length() > 0 }
    } catch (_: org.json.JSONException) { null } else null
    if (fields == null) emit(body, TuiKind.Text)
    else emit(fields.keys().asSequence().joinToString("\n") { key ->
        val value = when (val item = fields.get(key)) {
            is org.json.JSONObject -> item.toString(2)
            is JSONArray -> item.toString(2)
            else -> item.toString()
        }
        "${key.replace('_', ' ')}: $value"
    }, TuiKind.Text)
    return true
}

// Page boundaries are turn boundaries. A tool's status can change without changing
// its address, so disclosure state belongs to the turn and part, not their text.
internal fun transcriptBlocks(data: JSONArray, before: Int): List<TurnBlock> = buildList {
    var incoming = false
    var turn = before - 1
    var part = 0
    var i = 0
    while (i < data.length()) {
        val raw = data.getJSONObject(i++)
        val label = raw.getString("label")
        val text = raw.optString("text", "")
        val kind = tuiKind(label)
        if (kind in listOf(TuiKind.User, TuiKind.Assistant, TuiKind.System)) {
            incoming = kind == TuiKind.User
            turn++
            part = 0
        }
        val key = "$turn:${part++}"
        val body = mutableListOf<TurnLine>()
        fun chunks(value: String, style: TuiKind) {
            value.chunked(3000).forEach { body.add(TurnLine("$key:${body.size}", style, it)) }
        }
        if (incoming && kind == TuiKind.Text && eventLines(text, ::chunks)) {
            add(TurnBlock(key, TuiKind.Event, "", body))
            continue
        }
        val title = when (kind) {
            TuiKind.Tool -> {
                while (i < data.length()) {
                    val field = data.getJSONObject(i)
                    val name = field.getString("label")
                    if (name !in listOf("input", "output", "error")) break
                    i++
                    val style = if (name == "error") TuiKind.Error else TuiKind.Detail
                    chunks(name.uppercase(), style)
                    chunks(field.optString("text", ""), style)
                }
                listOf(label, text).filter { it.isNotBlank() }.joinToString("\n")
            }
            TuiKind.Thinking -> {
                if (text.isBlank()) continue
                chunks(text, TuiKind.Detail)
                "Thought"
            }
            else -> {
                chunks(when (kind) {
                    TuiKind.User, TuiKind.Assistant, TuiKind.System -> "$label  $text"
                    TuiKind.Detail -> "$label · $text"
                    else -> text
                }, kind)
                ""
            }
        }
        add(TurnBlock(key, kind, title, body))
    }
}

internal fun visibleLines(blocks: List<TurnBlock>, expanded: Map<String, Boolean>): List<TurnLine> = buildList {
    for (block in blocks) {
        if (block.title.isNotEmpty()) {
            val open = expanded[block.key] ?: (block.kind == TuiKind.Thinking)
            add(TurnLine(block.key, block.kind, block.title, open))
            if (!open) continue
        }
        addAll(block.body)
    }
}
