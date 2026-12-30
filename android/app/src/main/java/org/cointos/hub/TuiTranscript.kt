package org.cointos.hub

import androidx.compose.ui.graphics.Color
import org.json.JSONArray
import org.json.JSONObject

// Terminal keeps distinct syntax colours on the site's dark transcript surface.
internal val TuiPage = Site.Ink
internal val TuiPanel = Site.Dark
internal val TuiInk = Site.DarkText
internal val TuiThinking = Color(0xFFB5A8C5)
internal val TuiOutput = Color(0xFF92D7E7)
internal val TuiStatus = Color(0xFFB0BCFF)
internal val TuiDim = Site.TranscriptShadow
internal val TuiPrompt = Site.Prompt
internal val TuiAmber = Color(0xFFFFCC80)
internal val TuiGreen = Color(0xFF9EE77A)
internal val TuiRed = Color(0xFFFF8475)

enum class TuiKind { User, Assistant, System, Event, Thinking, Tool, Output, Detail, Error, Text }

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
    val (_, _, heading, publisher) = match.destructured
    val title = when {
        heading.isEmpty() -> "Voice transcription"
        heading.startsWith("Job ") -> heading.substringBefore(" @")
        else -> heading.substringAfter(' ')
    }
    val body = text.substring(match.range.last + 1)
    if (title == "message.sent" && body.isNotBlank()) {
        val sender = publisher.takeUnless { it.startsWith("@event_") || it == "@user" }
        emit(if (sender == null) body else "$sender  $body", if (publisher == "@user") TuiKind.User else TuiKind.Event)
        return true
    }
    emit(title, TuiKind.Event)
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
                "reasoning" -> row("Thinking", text)
                "tool-call" -> {
                    val name = part.getString("name")
                    val status = part.optString("status")
                    row(if (status.isBlank()) "$name · tool" else "$name · $status", part.optString("title"))
                    if (part.has("text")) row("input", text)
                }
                "tool-output" -> {
                    val display = part.optJSONArray("display")
                    if (display == null) row("output", text)
                    else for (k in 0 until display.length()) row("output", display.getString(k))
                }
                "text", "error", "file" -> row(kind, text)
                else -> row("text", part.toString(2))
            }
        }
    }
    return transcriptBlocks(rows, before)
}

// Preserve turn offsets even when a still-empty assistant has nothing to draw.
internal fun transcriptBlocks(data: JSONArray, before: Int): List<TurnBlock> = buildList {
    var role = TuiKind.Text
    var turn = before - 1
    var part = 0
    var i = 0
    while (i < data.length()) {
        val raw = data.getJSONObject(i++)
        val label = raw.getString("label")
        val text = raw.optString("text", "")
        val kind = tuiKind(label)
        if (kind in listOf(TuiKind.User, TuiKind.Assistant, TuiKind.System)) {
            role = kind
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
        if (role == TuiKind.User && kind == TuiKind.Text && eventLines(text, ::chunks)) {
            add(TurnBlock(key, TuiKind.Event, "", body))
            continue
        }
        val title = when (kind) {
            TuiKind.Tool -> {
                var hint = ""
                chunks(label, TuiKind.Detail)
                chunks(text, TuiKind.Detail)
                while (i < data.length()) {
                    val field = data.getJSONObject(i)
                    val name = field.getString("label")
                    if (name !in listOf("input", "output", "error")) break
                    i++
                    val style = when (name) {
                        "error" -> TuiKind.Error
                        "output" -> TuiKind.Output
                        else -> TuiKind.Detail
                    }
                    chunks(name.uppercase(), style)
                    val value = field.optString("text", "")
                    if (name == "input") hint = argumentHint(value)
                    chunks(value.ifEmpty { "(empty)" }, style)
                }
                val status = label.substringAfter(" · ", "")
                val detail = hint.ifBlank { text }.ifBlank { status }
                listOf(label.substringBefore(" · "), detail).filter { it.isNotBlank() }.joinToString("  ")
            }
            TuiKind.Thinking -> {
                if (text.isBlank()) continue
                chunks(text, TuiKind.Thinking)
                ""
            }
            else -> {
                chunks(when (kind) {
                    TuiKind.User, TuiKind.Assistant, TuiKind.System -> if (label == "idle") "idle" else "$label  $text"
                    TuiKind.Detail -> "$label · $text"
                    else -> text
                }, if (kind == TuiKind.Text) role else kind)
                ""
            }
        }
        if (title.isNotEmpty() || body.any { it.text.isNotBlank() }) add(TurnBlock(key, kind, title, body))
    }
}

private fun argumentHint(value: String): String {
    val candidate = if (value.trimStart().startsWith('{')) runCatching {
        val fields = JSONObject(value)
        val key = listOf("command", "path", "file_path", "query", "description", "code").firstOrNull(fields::has)
            ?: fields.keys().asSequence().firstOrNull()
        key?.let { fields.optString(it) }
    }.getOrNull() else null
    return (candidate ?: value).trim().lineSequence().first().take(80)
}

internal fun visibleLines(blocks: List<TurnBlock>, expanded: Set<String> = emptySet()): List<TurnLine> = buildList {
    for (block in blocks) {
        when (block.kind) {
            TuiKind.User, TuiKind.Assistant -> continue
            TuiKind.System -> if (block.body.firstOrNull()?.text != "idle") continue
            TuiKind.Tool -> {
                val open = block.key in expanded
                add(TurnLine(block.key, block.kind, block.title, open))
                if (!open) continue
            }
            else -> Unit
        }
        addAll(block.body)
    }
}

internal fun rawLines(pages: List<JSONObject>): List<TurnLine> = buildList {
    for (page in pages) {
        val data = page.optJSONArray("messages") ?: page.getJSONArray("rows")
        for (i in 0 until data.length()) {
            val text = data.getJSONObject(i).toString(2)
            var start = 0
            while (start < text.length) {
                var end = minOf(start + 3000, text.length)
                if (end < text.length && text[end - 1].isHighSurrogate()) end--
                add(TurnLine("raw:$size", TuiKind.Detail, text.substring(start, end)))
                start = end
            }
        }
    }
}
