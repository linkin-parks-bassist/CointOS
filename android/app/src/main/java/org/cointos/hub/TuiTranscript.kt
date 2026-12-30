package org.cointos.hub

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import org.json.JSONArray
import org.json.JSONObject

// Terminal keeps distinct syntax colours on the site's dark transcript surface.
internal val TuiPage = Site.Ink
internal val TuiPanel = Site.Dark
internal val TuiToolSurface = Color(0xFF211F25)
internal val TuiCodeSurface = Color(0xFF1D1C21)
internal val TuiErrorSurface = Color(0xFF3A2326)
internal val TuiInk = Site.DarkText
internal val TuiAssistant = Color(0xFF82D9C4)
internal val TuiTimestamp = Color(0xFF9B95A6)
internal val TuiThinking = Site.Supporting.copy(alpha = .74f).compositeOver(TuiPanel)
internal val TuiEvent = Site.Supporting.copy(alpha = .84f).compositeOver(TuiPanel)
internal val TuiOutput = Color(0xFF92D7E7)
internal val TuiAffordance = Color(0xFF7FD4E6)
internal val TuiStatus = Color(0xFFB0BCFF)
internal val TuiDim = Site.TranscriptShadow
internal val TuiDetail = Color(0xFFC7B8C4)
internal val TuiToolArg = Color(0xFFD0CAD8)
internal val TuiCode = Color(0xFFE6EDF3)
internal val TuiPrompt = Site.Prompt
internal val TuiAmber = Color(0xFFFFCC80)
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

internal data class TurnLine(
    val key: String,
    val kind: TuiKind,
    val text: String,
    val open: Boolean? = null,
    val header: String? = null,
    val status: String = "",
    val failed: Boolean = false,
    val code: Boolean = false,
    val section: Boolean = false,
)
internal data class TurnBlock(
    val key: String,
    val kind: TuiKind,
    val title: String,
    val body: List<TurnLine>,
    val status: String = "",
    val failed: Boolean = false,
)

// context.brief and the OpenCode inbox prefix incoming events with an occurrence clock.
private val eventHeader = Regex("""^\[(#\S+) (time-unknown|\d{4}-\d\d-\d\dT[^\s\]]+)(?: ([^\n\]]+?) (@[^\s\]]+)([^\]]*)\]|([^\]]*)\] User \(via voice transcription\):)[ \n]?""")

// Parse only a complete event body: a truncated brief or prose after JSON must stay literal.
private fun eventBody(body: String): String {
    if (body.trimStart().firstOrNull() !in listOf('{', '[')) return body
    val data = try {
        val parser = org.json.JSONTokener(body)
        parser.nextValue().also { if (parser.nextClean() != 0.toChar()) return body }
    } catch (_: org.json.JSONException) { return body }
    return buildString {
        fun field(path: String, value: Any?) {
            when {
                value is JSONObject && value.length() > 0 -> value.keys().forEach { key ->
                    val label = key.replace('_', ' ')
                    field(if (path.isEmpty()) label else "$path › $label", value.get(key))
                }
                value is JSONArray && value.length() > 0 -> for (i in 0 until value.length()) {
                    field("$path[${i + 1}]", value.get(i))
                }
                else -> {
                    if (isNotEmpty()) append('\n')
                    if (path.isNotEmpty()) append("$path: ")
                    append(if (value is JSONObject || value is JSONArray) "(empty)" else value.toString())
                }
            }
        }
        field("", data)
    }
}

private fun eventLines(text: String, emit: (String, TuiKind) -> Unit): Boolean {
    val match = eventHeader.find(text) ?: return false
    val (_, _, heading, publisher) = match.destructured
    val title = when {
        heading.isEmpty() -> "Voice transcription"
        heading.startsWith("Job ") -> heading.substringBefore(" @")
        else -> heading.substringAfter(' ')
    }
    val body = eventBody(text.substring(match.range.last + 1))
    if (title == "message.sent" && body.isNotBlank()) {
        val sender = publisher.takeUnless { it.startsWith("@event_") || it == "@user" }
        emit(if (sender == null) body else "$sender  $body", if (publisher == "@user") TuiKind.User else TuiKind.Event)
        return true
    }
    emit(title, TuiKind.Event)
    emit(body, TuiKind.Event)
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
    var turnTimestamp = ""
    var assistantHeaderEmitted = false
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
            turnTimestamp = text.trim()
            assistantHeaderEmitted = false
            turn++
            part = 0
        }
        val key = "$turn:${part++}"
        val body = mutableListOf<TurnLine>()
        fun chunks(
            value: String,
            style: TuiKind,
            header: String? = null,
            code: Boolean = false,
            section: Boolean = false,
        ) {
            var start = 0
            while (start < value.length) {
                var end = minOf(start + 3000, value.length)
                if (end < value.length && value[end - 1].isHighSurrogate()) end--
                body.add(
                    TurnLine(
                        key = "$key:${body.size}",
                        kind = style,
                        text = value.substring(start, end),
                        header = if (start == 0) header else null,
                        code = code,
                        section = section,
                    )
                )
                start = end
            }
        }
        if (role == TuiKind.User && kind == TuiKind.Text && eventLines(text) { v, s -> chunks(v, s) }) {
            add(TurnBlock(key, TuiKind.Event, "", body))
            continue
        }
        var toolStatus = ""
        var toolFailed = false
        val title = when (kind) {
            TuiKind.Tool -> {
                var hint = ""
                val toolName = label.substringBefore(" · ")
                toolStatus = label.substringAfter(" · ", "")
                toolFailed = toolStatus.lowercase() in setOf("error", "failed", "failure", "cancelled", "canceled")
                chunks(text, TuiKind.Detail)
                while (i < data.length()) {
                    val field = data.getJSONObject(i)
                    val name = field.getString("label")
                    if (name !in listOf("input", "output", "error")) break
                    i++
                    if (name == "error") toolFailed = true
                    val style = when (name) {
                        "error" -> TuiKind.Error
                        "output" -> TuiKind.Output
                        else -> TuiKind.Detail
                    }
                    chunks(name.uppercase(), style, section = true)
                    val value = field.optString("text", "")
                    if (name == "input") {
                        hint = argumentHint(value)
                        val (formatted, isCode) = formatToolInput(toolName, value)
                        chunks(formatted.ifEmpty { "(empty)" }, style, code = isCode)
                    } else {
                        chunks(value.ifEmpty { "(empty)" }, style)
                    }
                }
                val detail = hint.ifBlank { text }
                listOf(toolName, detail).filter { it.isNotBlank() }.joinToString("  ")
            }
            TuiKind.Thinking -> {
                if (text.isBlank()) continue
                chunks(text, TuiKind.Thinking)
                ""
            }
            else -> {
                val rendered = when (kind) {
                    TuiKind.User, TuiKind.Assistant, TuiKind.System -> if (label == "idle") "idle" else "$label  $text"
                    TuiKind.Detail -> "$label · $text"
                    else -> text
                }
                val header = if (kind == TuiKind.Text && role == TuiKind.Assistant && rendered.isNotBlank() && !assistantHeaderEmitted) {
                    assistantHeaderEmitted = true
                    turnTimestamp
                } else null
                chunks(rendered, if (kind == TuiKind.Text) role else kind, header = header)
                ""
            }
        }
        if (title.isNotEmpty() || body.any { it.text.isNotBlank() }) {
            add(TurnBlock(key, kind, title, body, status = toolStatus, failed = toolFailed))
        }
    }
}

private fun formatToolInput(toolName: String, raw: String): Pair<String, Boolean> {
    val trimmed = raw.trim()
    if (trimmed.isEmpty()) return "" to false
    if (trimmed.startsWith('{')) {
        runCatching {
            val fields = JSONObject(trimmed)
            val code = fields.opt("code") as? String
            if (!code.isNullOrBlank()) {
                val extra = fields.keys().asSequence().filter { it != "code" }.toList()
                if (extra.isEmpty()) return code.trimEnd() to true
                val rest = extra.joinToString("\n") { k -> "$k: ${fields.opt(k)}" }
                return "${code.trimEnd()}\n\n$rest" to true
            }
            if (toolName in setOf("shell", "bash")) {
                val command = fields.opt("command") as? String
                if (!command.isNullOrBlank()) {
                    val workdir = (fields.opt("workdir") as? String)?.takeIf { it.isNotBlank() }
                    val prefix = if (workdir != null) "# $workdir\n" else ""
                    return "$prefix${command.trimEnd()}" to true
                }
            }
            if (toolName == "patch") {
                val patch = fields.opt("patchText") as? String
                if (!patch.isNullOrBlank()) return patch.trimEnd() to true
            }
        }
    }
    if (toolName == "execute") {
        val unwrapped = if (trimmed.startsWith("Code: ")) trimmed.removePrefix("Code: ") else raw
        return unwrapped.trimEnd() to true
    }
    return raw to false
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
                add(TurnLine(block.key, block.kind, block.title, open, status = block.status, failed = block.failed))
                if (!open) continue
            }
            else -> Unit
        }
        addAll(block.body)
    }
}
