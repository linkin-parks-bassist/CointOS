package org.cointos.hub

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.*
import androidx.compose.ui.text.style.TextIndent
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val inline = Regex("""`([^`\n]+)`|\*\*([^*\n]+)\*\*|__([^_\n]+)__|\*([^*\n]+)\*|(?<!\w)_([^_\n]+)_(?!\w)|(?<![^\s(\["'])([.~]/[\w./~:-]*|/[a-zA-Z0-9][\w./~:-]*)(?<![.:])""")
private val heading = Regex("""^(#{1,6})\s+(.+)""")
private val listItem = Regex("""^(\s*)([-+*]|\d+[.)])\s+(.+)""")
private val separator = Regex("""\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?""")

internal fun terminalSpans(text: String): AnnotatedString = buildAnnotatedString {
    var offset = 0
    for (token in inline.findAll(text)) {
        append(text.substring(offset, token.range.first))
        val style = when {
            token.groups[1] != null -> SpanStyle(color = TuiCode, background = TuiCodeSurface,
                fontStyle = FontStyle.Normal, fontWeight = FontWeight.Normal)
            token.groups[6] != null -> SpanStyle(color = TuiPath)
            token.groups[2] != null || token.groups[3] != null -> SpanStyle(fontWeight = FontWeight.Bold)
            else -> SpanStyle(fontStyle = FontStyle.Italic)
        }
        val value = token.groupValues.drop(1).first { it.isNotEmpty() }
        withStyle(style) {
            if (style.fontWeight == FontWeight.Bold) append(terminalSpans(value)) else append(value)
        }
        offset = token.range.last + 1
    }
    append(text.substring(offset))
}

internal data class TerminalBlock(val text: String, val level: Int = 0, val indent: Int = 0,
                                  val code: Boolean = false, val table: Boolean = false,
                                  val quote: Boolean = false, val rule: Boolean = false,
                                  val language: String = "", val closed: Boolean = false)

internal fun terminalBlocks(text: String): List<TerminalBlock> = buildList {
    val lines = text.lines()
    val prose = mutableListOf<String>()
    fun flush() {
        if (prose.isNotEmpty()) add(TerminalBlock(prose.joinToString("\n").trimEnd('\n')))
        prose.clear()
    }
    var index = 0
    while (index < lines.size) {
        val line = lines[index++]
        val h = heading.matchEntire(line)
        val item = listItem.matchEntire(line)
        val fence = line.trimStart().take(3)
        when {
            fence == "```" || fence == "~~~" -> {
                flush()
                val start = index
                while (index < lines.size && !lines[index].trimStart().startsWith(fence)) index++
                add(TerminalBlock(lines.subList(start, index).joinToString("\n"), code = true,
                    language = line.trimStart().drop(3).ifBlank { "code" }, closed = index < lines.size))
                index++
            }
            '|' in line && index < lines.size && separator.matches(lines[index].trim()) -> {
                flush()
                fun cells(row: String) = row.trim().trim('|').split('|').map { it.trim() }
                val rows = mutableListOf(cells(line))
                index++
                while (index < lines.size && '|' in lines[index]) rows.add(cells(lines[index++]))
                val widths = (0 until rows.maxOf { it.size }).map { col -> rows.maxOf { terminalSpans(it.getOrNull(col).orEmpty()).length } }
                val table = rows.map { row -> widths.mapIndexed { col, width ->
                    val value = row.getOrNull(col).orEmpty()
                    value + " ".repeat(width - terminalSpans(value).length)
                }.joinToString(" │ ") }.toMutableList()
                table.add(1, widths.joinToString("─┼─") { "─".repeat(it) })
                add(TerminalBlock(table.joinToString("\n"), table = true))
            }
            line == ">" || line.startsWith("> ") -> { flush(); add(TerminalBlock(line.drop(2), quote = true)) }
            line.startsWith("---") && line.length <= 6 -> { flush(); add(TerminalBlock("─".repeat(32), rule = true)) }
            h != null -> { flush(); add(TerminalBlock(h.groupValues[2], level = h.groupValues[1].length)) }
            item != null -> {
                flush()
                val (_, spaces, marker, body) = item.groupValues
                val prefix = if (marker.length == 1) "• " else "$marker "
                add(TerminalBlock(spaces + prefix + body, indent = spaces.length + prefix.length))
            }
            else -> prose.add(line)
        }
    }
    flush()
}

@Composable
internal fun TerminalMarkdown(text: String, ink: Color, modifier: Modifier, compact: Boolean = false) {
    val blocks = remember(text) { terminalBlocks(text) }
    Column(modifier) {
        val size = if (compact) 13 else 15
        val style = TextStyle(fontFamily = FontFamily.Monospace, fontSize = size.sp, lineHeight = (size + 6).sp)
        for (block in blocks) {
            val surface = when {
                block.table -> Modifier.fillMaxWidth().background(TuiCodeSurface).horizontalScroll(rememberScrollState())
                block.quote || block.code -> Modifier.fillMaxWidth().terminalRail(TuiRule)
                else -> Modifier
            }
            val blockInk = when {
                block.level >= 3 -> TuiAffordance
                block.level > 0 -> TuiPrompt
                block.quote -> TuiTimestamp
                block.rule -> TuiRule
                block.code -> TuiCode
                else -> ink
            }
            val content = remember(block) {
                if (block.code) AnnotatedString(block.text) else buildAnnotatedString {
                    append(terminalSpans(block.text))
                    val bullet = block.indent - 2
                    if (bullet >= 0 && block.text.getOrNull(bullet) == '•')
                        addStyle(SpanStyle(TuiPrompt), bullet, bullet + 1)
                }
            }
            if (block.code) Text("┌─ ${block.language}", color = TuiAffordance, style = style)
            Text(content, if (block.code) surface.background(TuiCodeSurface) else surface, color = blockInk,
                fontWeight = if (block.level > 0) FontWeight.Bold else FontWeight.Normal,
                fontStyle = if (block.quote) FontStyle.Italic else FontStyle.Normal,
                maxLines = if (block.rule) 1 else Int.MAX_VALUE,
                style = style.copy(textIndent = TextIndent(restLine = (block.indent * 9).sp)))
            if (block.closed) Text("└────────", color = TuiRule, style = style)
        }
    }
}
