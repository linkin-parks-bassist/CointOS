package org.cointos.hub

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import org.json.JSONArray
import org.json.JSONObject

// Shared with the Gofer timeline in cointos/transcript.html.
internal val TuiPage = Color(0xFF0D1117)
internal val TuiPanel = TuiPage
internal val TuiCodeSurface = Color(0xFF161B22)
internal val TuiInk = Color(0xFFE2E8F0)
internal val TuiTimestamp = Color(0xFF8B949E)
internal val TuiThinking = Color(0xFF7D8590)
internal val TuiEvent = Color(0xFFBC8CFF)
internal val TuiAffordance = Color(0xFF39C5CF)
internal val TuiCode = Color(0xFFA5D6FF)
internal val TuiPrompt = Color(0xFF58A6FF)
internal val TuiAmber = Color(0xFFD29922)
internal val TuiPath = Color(0xFFE8B86D)
internal val TuiRed = Color(0xFFF85149)
internal val TuiGreen = Color(0xFF3FB950)
internal val TuiRule = Color(0xFF30363D)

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
    val first: Boolean = false,
    val summary: AnnotatedString? = null,
    val preview: String = "",
    val shell: Boolean = false,
    val status: String = "",
    val failed: Boolean = false,
    val code: Boolean = false,
    val section: Boolean = false,
)
internal data class TurnBlock(
    val key: String,
    val kind: TuiKind,
    val title: AnnotatedString?,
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
                    row("$name · $status", part.optString("title"))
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
        fun chunks(
            value: String,
            style: TuiKind,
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
                        first = body.isEmpty() && kind != TuiKind.Tool,
                        code = code,
                        section = section,
                    )
                )
                start = end
            }
        }
        if (role == TuiKind.User && kind == TuiKind.Text && eventLines(text) { v, s -> chunks(v, s) }) {
            add(TurnBlock(key, TuiKind.Event, null, body))
            continue
        }
        var toolStatus = ""
        var toolFailed = false
        val title = when (kind) {
            TuiKind.Tool -> {
                var input = ""
                val toolName = label.substringBefore(" · ")
                toolStatus = label.substringAfter(" · ", "")
                toolFailed = toolStatus.lowercase() in setOf("error", "failed", "failure")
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
                        input = value
                        val (formatted, isCode) = formatToolInput(toolName, value)
                        chunks(formatted.ifEmpty { "(empty)" }, style, code = isCode)
                    } else {
                        chunks(value.ifEmpty { "(empty)" }, style)
                    }
                }
                toolSummary(toolName, input, text)
            }
            TuiKind.Thinking -> {
                if (text.isBlank()) continue
                chunks(text, TuiKind.Thinking)
                null
            }
            else -> {
                val rendered = when (kind) {
                    TuiKind.User, TuiKind.Assistant, TuiKind.System -> if (label == "idle") "idle" else "$label  $text"
                    TuiKind.Detail -> "$label · $text"
                    else -> text
                }
                chunks(rendered, if (kind == TuiKind.Text) role else kind)
                null
            }
        }
        if (title != null || body.any { it.text.isNotBlank() }) {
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

private val fileTools = setOf("read_file", "write_file", "edit_file", "list_dir", "read", "write", "edit", "grep", "glob")
private val newlines = Regex("[\\r\\n]+")

private fun toolSummary(name: String, raw: String, title: String) = buildAnnotatedString {
    val args = if (raw.trimStart().startsWith('{')) runCatching { JSONObject(raw) }.getOrNull() else null
    fun field(vararg keys: String) = keys.firstNotNullOfOrNull { args?.opt(it) as? String }
    fun flat(value: String, limit: Int) = value.replace(newlines, " ").take(limit)
    fun label(value: String, color: Color, background: Color = Color.Unspecified) {
        withStyle(SpanStyle(color, background = background, fontWeight = FontWeight.Bold)) { append(value) }
    }
    when {
        raw.isBlank() -> {
            label(name, TuiAmber)
            if (title.isNotBlank()) append("  " + flat(title, 72))
        }
        name == "shell" || name == "bash" -> label("$ " + flat(field("command") ?: raw, 139), TuiAffordance, TuiCodeSurface)
        name in fileTools -> {
            label(name, TuiAmber)
            append("  ")
            field("pattern")?.let { withStyle(SpanStyle(TuiCode)) { append("\"${flat(it, 48)}\" ") } }
            val path = field("path", "filePath", "file_path", "file_name") ?: if (args == null) raw else "."
            withStyle(SpanStyle(TuiPath)) { append(flat(path, 120)) }
        }
        name.startsWith("kt_") || name.startsWith("knowledgetrees.") || name.startsWith("knowledgetrees_") -> {
            label(name, TuiAffordance)
            val address = field("address")
            withStyle(SpanStyle(if (address != null) TuiAffordance else TuiTimestamp)) {
                append("  " + flat(address ?: field("terms", "question") ?: raw, 80))
            }
        }
        name == "send_message" || name == "cointos_send_message" -> {
            label("message → ${field("to") ?: "?"}", TuiEvent)
            append("  " + flat(field("text") ?: raw, 56))
        }
        else -> {
            label(name, TuiAmber)
            if (raw.isNotBlank()) append(" " + flat(field("code") ?: raw, 72))
        }
    }
}

private fun TurnBlock.preview(): String {
    val kind = if (body.any { it.kind == TuiKind.Error }) TuiKind.Error else TuiKind.Output
    return buildString {
        for (line in body) {
            if (line.kind != kind) continue
            if (line.section) {
                if (isNotEmpty()) append('\n')
            } else append(line.text)
            if (length >= 3000) break
        }
    }
}

internal fun visibleLines(blocks: List<TurnBlock>, expanded: Set<String> = emptySet()): List<TurnLine> = buildList {
    for (block in blocks) {
        when (block.kind) {
            TuiKind.User, TuiKind.Assistant -> continue
            TuiKind.System -> if (block.body.firstOrNull()?.text != "idle") continue
            TuiKind.Tool -> {
                val open = block.key in expanded
                val title = requireNotNull(block.title)
                add(TurnLine(block.key, block.kind, title.text, first = true, summary = title,
                    shell = title.text.startsWith("$ "), preview = if (open) "" else block.preview(),
                    status = block.status, failed = block.failed))
                if (!open) continue
            }
            TuiKind.Thinking -> if (block.key in expanded) {
                add(block.body.first().copy(text = "Thought"))
                continue
            }
            else -> Unit
        }
        addAll(block.body)
    }
}
