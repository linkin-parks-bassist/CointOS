package org.cointos.hub

import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import org.junit.Assert.*
import org.junit.Test

class ChatMarkdownTest {
    private val incoming = chatMarkdownPalette(outgoing = false)
    private val outgoing = chatMarkdownPalette(outgoing = true)

    @Test
    fun plainProseStaysASingleParagraphWithoutSpans() {
        val text = "Open the application\nfrom your app grid\nand check the connection."
        val blocks = chatMarkdownBlocks(text)
        assertEquals(listOf(ChatMarkdownBlock.Paragraph(text)), blocks)
        val spans = chatMarkdownSpans(text, incoming)
        assertEquals(text, spans.text)
        assertTrue(spans.spanStyles.isEmpty())
    }

    @Test
    fun inlineFormattingStripsSyntaxAndAppliesStyles() {
        val input = "Run **bold**, *italic*, ***both***, and `git status` for snake_case_name."
        val spans = chatMarkdownSpans(input, incoming)
        assertEquals("Run bold, italic, both, and git status for snake_case_name.", spans.text)

        val boldStart = spans.text.indexOf("bold")
        assertTrue(spans.spanStyles.any {
            it.start == boldStart && it.end == boldStart + 4 && it.item.fontWeight == FontWeight.Bold
        })

        val italicStart = spans.text.indexOf("italic")
        assertTrue(spans.spanStyles.any {
            it.start == italicStart && it.end == italicStart + 6 && it.item.fontStyle == FontStyle.Italic
        })

        val bothStart = spans.text.indexOf("both")
        assertTrue(spans.spanStyles.any {
            it.start == bothStart && it.end == bothStart + 4 &&
                it.item.fontWeight == FontWeight.Bold && it.item.fontStyle == FontStyle.Italic
        })

        val codeStart = spans.text.indexOf("git status")
        assertTrue(spans.spanStyles.any {
            it.start == codeStart && it.end == codeStart + 10 &&
                it.item.fontFamily == FontFamily.Monospace &&
                it.item.background == incoming.inlineCodeBg &&
                it.item.color == incoming.inlineCodeFg
        })
    }

    @Test
    fun inlineCodeDoesNotParseInnerMarkdown() {
        val spans = chatMarkdownSpans("Use `**raw**` here", outgoing)
        assertEquals("Use **raw** here", spans.text)
        assertFalse(spans.spanStyles.any { it.item.fontWeight == FontWeight.Bold })
        assertTrue(spans.spanStyles.any { it.item.fontFamily == FontFamily.Monospace && it.item.background == outgoing.inlineCodeBg })
    }

    @Test
    fun markdownAndBareLinksAttachUrlAnnotationsAndTrimTrailingPunctuation() {
        val input = "See [CointOS](https://cointos.example/docs) or https://example.com/path?x=1."
        val spans = chatMarkdownSpans(input, incoming)
        assertEquals("See CointOS or https://example.com/path?x=1.", spans.text)
        val links = spans.getLinkAnnotations(0, spans.length)
        assertEquals(2, links.size)
        val first = links[0].item as LinkAnnotation.Url
        assertEquals("https://cointos.example/docs", first.url)
        assertEquals("CointOS", spans.text.substring(links[0].start, links[0].end))

        val second = links[1].item as LinkAnnotation.Url
        assertEquals("https://example.com/path?x=1", second.url)
        assertEquals("https://example.com/path?x=1", spans.text.substring(links[1].start, links[1].end))
    }

    @Test
    fun blocksParseHeadingsListsRulesAndFencedCodeBlocks() {
        val input = """
            # Release Notes

            Here is **summary** text.

            - First item
              - Nested item
            1. Numbered step

            ```kotlin
            val x = 42
            println(x)
            ```

            ---

            Done.
        """.trimIndent()
        val blocks = chatMarkdownBlocks(input)
        assertEquals(
            listOf(
                ChatMarkdownBlock.Heading(1, "Release Notes"),
                ChatMarkdownBlock.Paragraph("Here is **summary** text."),
                ChatMarkdownBlock.ListItem("•", "First item", indentLevel = 0),
                ChatMarkdownBlock.ListItem("•", "Nested item", indentLevel = 1),
                ChatMarkdownBlock.ListItem("1.", "Numbered step", indentLevel = 0),
                ChatMarkdownBlock.CodeBlock("val x = 42\nprintln(x)", language = "kotlin"),
                ChatMarkdownBlock.Rule,
                ChatMarkdownBlock.Paragraph("Done."),
            ),
            blocks,
        )
    }
}
