package org.cointos.hub

import androidx.compose.ui.graphics.Color
import org.json.JSONArray
import org.json.JSONObject

// Terminal keeps distinct syntax colours on the site's dark transcript surface.
internal val TuiPage = Site.Ink
internal val TuiPanel = Site.Dark
internal val TuiInk = Site.DarkText
internal val TuiThinking = Site.Supporting
internal val TuiDim = Site.TranscriptShadow
internal val TuiPrompt = Site.Prompt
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

internal data class TurnLine(val key: String, val kind: TuiKind, val text: String, val header: Boolean = false)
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

// Older controllers return label rows. New controllers send CointOS display parts,
// whose JSON payloads are already formatted without rounding large numbers.
internal fun transcriptBlocks(page: JSONObject, before: Int): List<TurnBlock> {
    val messages = page.optJSONArray("messages") ?: return transcriptBlocks(page.getJSONArray("rows"), before)
    val rows = JSONArray()
    fun row(label: String, text: String) { rows.put(JSONObject().put("label", label).put("text", text)) }
    for (i in 0 until messages.length()) {
        val message = messages.getJSONObject(i)
        row(message.getString("role"), message.optString("timestamp"))
        val parts = message.getJSONArray("parts")
        for (j in 0 until parts.length()) {
            val part = parts.getJSONObject(j)
            val text = part.optString("text")
            when (val kind = part.getString("kind")) {
                "reasoning" -> row("Thinking", text.ifBlank { "No reasoning text supplied." })
                "tool-call" -> {
                    val name = part.getString("name")
                    val status = part.optString("status")
                    row(if (status.isBlank()) "$name · tool" else "$name · $status", part.optString("title"))
                    if (part.has("text")) row("input", text)
                }
                "tool-output" -> row("output", text)
                "text", "error", "file" -> row(kind, text)
                else -> row("text", part.toString(2))
            }
        }
    }
    return transcriptBlocks(rows, before)
}

// Preserve turn offsets even when a still-empty assistant has nothing to draw.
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
            var start = 0
            while (start < value.length) {
                var end = minOf(start + 3000, value.length)
                if (end < value.length && value[end - 1].isHighSurrogate()) end--
                body.add(TurnLine("$key:${body.size}", style, value.substring(start, end)))
                start = end
            }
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
                    chunks(field.optString("text", "").ifEmpty { "(empty)" }, style)
                }
                listOf(label, text).filter { it.isNotBlank() }.joinToString("\n")
            }
            TuiKind.Thinking -> {
                if (text.isBlank()) continue
                chunks(text, TuiKind.Thinking)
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
        if (title.isNotEmpty() || body.any { it.text.isNotBlank() }) add(TurnBlock(key, kind, title, body))
    }
}

internal fun visibleLines(blocks: List<TurnBlock>): List<TurnLine> = buildList {
    for ((index, block) in blocks.withIndex()) {
        if (block.kind == TuiKind.Assistant && blocks.getOrNull(index + 1)?.kind in
            listOf(null, TuiKind.User, TuiKind.Assistant, TuiKind.System)) continue
        if (block.title.isNotEmpty()) add(TurnLine(block.key, block.kind, block.title, header = true))
        addAll(block.body)
    }
}
