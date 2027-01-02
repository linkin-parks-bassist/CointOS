package org.cointos.hub

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextIndent
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

data class ChatMarkdownPalette(
    val inlineCodeBg: Color,
    val inlineCodeFg: Color,
    val codeBlockBg: Color,
    val codeBlockBorder: Color,
    val codeBlockFg: Color,
    val codeLabelFg: Color,
    val link: Color,
    val rule: Color,
)

fun chatMarkdownPalette(outgoing: Boolean): ChatMarkdownPalette = if (outgoing) {
    ChatMarkdownPalette(
        inlineCodeBg = Color(0xFF3D3A42),
        inlineCodeFg = Site.Prompt,
        codeBlockBg = Color(0xFF1F1D22),
        codeBlockBorder = Color(0xFF4A464F),
        codeBlockFg = Site.DarkText,
        codeLabelFg = Site.TranscriptShadow,
        link = Site.Prompt,
        rule = Color(0xFF534E58),
    )
} else {
    ChatMarkdownPalette(
        inlineCodeBg = Site.Wash,
        inlineCodeFg = Site.Accent,
        codeBlockBg = Site.Wash,
        codeBlockBorder = Site.Line,
        codeBlockFg = Site.Ink,
        codeLabelFg = Site.Soft,
        link = Site.Accent,
        rule = Site.Line,
    )
}

sealed interface ChatMarkdownBlock {
    data class Paragraph(val text: String) : ChatMarkdownBlock
    data class Heading(val level: Int, val text: String) : ChatMarkdownBlock
    data class CodeBlock(val code: String, val language: String = "") : ChatMarkdownBlock
    data class ListItem(val marker: String, val text: String, val indentLevel: Int = 0) : ChatMarkdownBlock
    data object Rule : ChatMarkdownBlock
}

private val chatHeadingRegex = Regex("""^(#{1,6})\s+(.+?)\s*#*$""")
private val chatListItemRegex = Regex("""^(\s*)([-+*]|\d+[.)])\s+(.+)""")
private val chatRuleRegex = Regex("""^\s*(?:-{3,}|\*{3,}|_{3,})\s*$""")
private val chatInlineRegex = Regex(
    """`([^`\n]+)`""" +
        """|\[([^\]\n]+)\]\((https?://[^\s)]+)\)""" +
        """|\*\*\*([^*\n]+)\*\*\*|___([^_\n]+)___""" +
        """|\*\*([^*\n]+)\*\*|__([^_\n]+)__""" +
        """|\*([^*\n]+)\*|(?<!\w)_([^_\n]+)_(?!\w)""" +
        """|(?<![(\w])(https?://[^\s<>]+)"""
)

private fun trimUrlPunctuation(raw: String): Pair<String, String> {
    var end = raw.length
    while (end > 0) {
        val ch = raw[end - 1]
        val trim = when (ch) {
            '.', ',', ';', ':', '!', '?' -> true
            ')' -> raw.substring(0, end).count { it == ')' } > raw.substring(0, end).count { it == '(' }
            ']' -> raw.substring(0, end).count { it == ']' } > raw.substring(0, end).count { it == '[' }
            else -> false
        }
        if (trim) end-- else break
    }
    return raw.substring(0, end) to raw.substring(end)
}

fun chatMarkdownBlocks(text: String): List<ChatMarkdownBlock> = buildList {
    val lines = text.lines()
    val prose = mutableListOf<String>()
    fun flushProse() {
        if (prose.isNotEmpty()) {
            add(ChatMarkdownBlock.Paragraph(prose.joinToString("\n")))
            prose.clear()
        }
    }
    var i = 0
    while (i < lines.size) {
        val line = lines[i++]
        val trimmedStart = line.trimStart()
        val fence = trimmedStart.take(3)
        val heading = chatHeadingRegex.matchEntire(line)
        val item = chatListItemRegex.matchEntire(line)
        when {
            fence == "```" || fence == "~~~" -> {
                flushProse()
                val lang = trimmedStart.drop(3).trim()
                val start = i
                while (i < lines.size && !lines[i].trimStart().startsWith(fence)) i++
                val code = lines.subList(start, i).joinToString("\n")
                if (i < lines.size) i++
                add(ChatMarkdownBlock.CodeBlock(code, lang))
            }
            line.isBlank() -> {
                flushProse()
            }
            chatRuleRegex.matches(line) -> {
                flushProse()
                add(ChatMarkdownBlock.Rule)
            }
            heading != null -> {
                flushProse()
                add(ChatMarkdownBlock.Heading(heading.groupValues[1].length, heading.groupValues[2].trim()))
            }
            item != null -> {
                flushProse()
                val indent = item.groupValues[1].length / 2
                val rawMarker = item.groupValues[2]
                val marker = if (rawMarker.length == 1) "•" else rawMarker
                add(ChatMarkdownBlock.ListItem(marker, item.groupValues[3], indent))
            }
            else -> prose.add(line)
        }
    }
    flushProse()
}

fun chatMarkdownSpans(
    text: String,
    palette: ChatMarkdownPalette,
    onOpenUrl: ((String) -> Unit)? = null,
): AnnotatedString = buildAnnotatedString {
    appendChatInline(text, palette, onOpenUrl)
}

private fun AnnotatedString.Builder.appendChatInline(
    text: String,
    palette: ChatMarkdownPalette,
    onOpenUrl: ((String) -> Unit)?,
) {
    var offset = 0
    for (match in chatInlineRegex.findAll(text)) {
        if (match.range.first > offset) {
            append(text.substring(offset, match.range.first))
        }
        val codeGroup = match.groups[1]?.value
        val linkLabel = match.groups[2]?.value
        val linkUrl = match.groups[3]?.value
        val boldItalic = match.groups[4]?.value ?: match.groups[5]?.value
        val bold = match.groups[6]?.value ?: match.groups[7]?.value
        val italic = match.groups[8]?.value ?: match.groups[9]?.value
        val bareUrl = match.groups[10]?.value
        when {
            codeGroup != null -> {
                withStyle(
                    SpanStyle(
                        fontFamily = FontFamily.Monospace,
                        background = palette.inlineCodeBg,
                        color = palette.inlineCodeFg,
                        fontStyle = FontStyle.Normal,
                        fontWeight = FontWeight.Normal,
                    )
                ) {
                    append(codeGroup)
                }
            }
            linkLabel != null && linkUrl != null -> {
                val linkStyle = TextLinkStyles(
                    style = SpanStyle(color = palette.link, textDecoration = TextDecoration.Underline)
                )
                val listener = onOpenUrl?.let { open -> LinkInteractionListener { open(linkUrl) } }
                withLink(LinkAnnotation.Url(linkUrl, linkStyle, listener)) {
                    appendChatInline(linkLabel, palette, onOpenUrl)
                }
            }
            boldItalic != null -> {
                withStyle(SpanStyle(fontWeight = FontWeight.Bold, fontStyle = FontStyle.Italic)) {
                    appendChatInline(boldItalic, palette, onOpenUrl)
                }
            }
            bold != null -> {
                withStyle(SpanStyle(fontWeight = FontWeight.Bold)) {
                    appendChatInline(bold, palette, onOpenUrl)
                }
            }
            italic != null -> {
                withStyle(SpanStyle(fontStyle = FontStyle.Italic)) {
                    appendChatInline(italic, palette, onOpenUrl)
                }
            }
            bareUrl != null -> {
                val (url, trailing) = trimUrlPunctuation(bareUrl)
                val linkStyle = TextLinkStyles(
                    style = SpanStyle(color = palette.link, textDecoration = TextDecoration.Underline)
                )
                val listener = onOpenUrl?.let { open -> LinkInteractionListener { open(url) } }
                withLink(LinkAnnotation.Url(url, linkStyle, listener)) {
                    append(url)
                }
                if (trailing.isNotEmpty()) append(trailing)
            }
        }
        offset = match.range.last + 1
    }
    if (offset < text.length) {
        append(text.substring(offset))
    }
}

@Composable
fun ChatMarkdown(text: String, fg: Color, outgoing: Boolean) {
    val palette = remember(outgoing) { chatMarkdownPalette(outgoing) }
    val uriHandler = LocalUriHandler.current
    val openUrl: (String) -> Unit = remember(uriHandler) {
        { url ->
            if (!openExternalTarget(url)) {
                runCatching { uriHandler.openUri(url) }
            }
        }
    }
    val blocks = remember(text) { chatMarkdownBlocks(text) }
    if (blocks.size == 1 && blocks[0] is ChatMarkdownBlock.Paragraph) {
        val annotated = remember(text, palette, openUrl) {
            chatMarkdownSpans((blocks[0] as ChatMarkdownBlock.Paragraph).text, palette, openUrl)
        }
        PlatformSelectableText {
            Text(annotated, style = type.bodyMedium, color = fg)
        }
        return
    }
    PlatformSelectableText {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            for (block in blocks) {
                when (block) {
                    is ChatMarkdownBlock.Paragraph -> {
                        val annotated = remember(block.text, palette, openUrl) {
                            chatMarkdownSpans(block.text, palette, openUrl)
                        }
                        Text(annotated, style = type.bodyMedium, color = fg)
                    }
                    is ChatMarkdownBlock.Heading -> {
                        val annotated = remember(block.text, palette, openUrl) {
                            chatMarkdownSpans(block.text, palette, openUrl)
                        }
                        val headingStyle = when (block.level) {
                            1 -> type.titleMedium
                            2 -> type.titleSmall
                            else -> type.bodyMedium.copy(fontWeight = FontWeight.Bold)
                        }
                        Text(annotated, style = headingStyle, color = fg)
                    }
                    is ChatMarkdownBlock.ListItem -> {
                        val annotated = remember(block, palette, openUrl) {
                            buildAnnotatedString {
                                append(block.marker)
                                append(' ')
                                append(chatMarkdownSpans(block.text, palette, openUrl))
                            }
                        }
                        val startPad = (block.indentLevel * 12).dp
                        Text(
                            annotated,
                            Modifier.padding(start = startPad),
                            style = type.bodyMedium.copy(textIndent = TextIndent(restLine = 14.sp)),
                            color = fg,
                        )
                    }
                    is ChatMarkdownBlock.CodeBlock -> {
                        Column(
                            Modifier
                                .fillMaxWidth()
                                .background(palette.codeBlockBg)
                                .border(1.dp, palette.codeBlockBorder)
                                .padding(horizontal = 10.dp, vertical = 8.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            if (block.language.isNotEmpty()) {
                                Text(
                                    block.language,
                                    style = type.labelSmall,
                                    color = palette.codeLabelFg,
                                )
                            }
                            Text(
                                block.code,
                                Modifier.horizontalScroll(rememberScrollState()),
                                fontFamily = FontFamily.Monospace,
                                fontSize = 13.sp,
                                lineHeight = 18.sp,
                                color = palette.codeBlockFg,
                            )
                        }
                    }
                    ChatMarkdownBlock.Rule -> {
                        HorizontalDivider(thickness = 1.dp, color = palette.rule)
                    }
                }
            }
        }
    }
}
