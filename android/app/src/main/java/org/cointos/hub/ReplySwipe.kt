package org.cointos.hub

// Keep a preview even if the original leaves the live chat window while composing.
data class ReplyReference(val id: String, val publisher: String, val snippet: String)

internal fun Message.reference(): ReplyReference {
    val line = text.trim().replace(Regex("\\s+"), " ").ifEmpty { files.firstOrNull()?.name ?: "Message" }
    val snippet = if (line.codePointCount(0, line.length) <= 160) line
        else line.substring(0, line.offsetByCodePoints(0, 160)) + "…"
    return ReplyReference(id, from, snippet)
}
