package org.cointos.hub

// Dragging a message to the right quotes it into the composer, like Telegram's swipe-to-reply.

internal fun replyQuote(text: String, limit: Int = 200): String {
    val trimmed = text.trim()
    if (trimmed.isEmpty()) return ""
    val clipped = if (trimmed.length > limit) trimmed.take(limit).trimEnd() + "…" else trimmed
    return clipped.lines().joinToString("\n") { "> $it" }
}

internal fun replyInto(draft: String, quote: String): String = when {
    quote.isEmpty() -> draft
    draft.isBlank() -> "$quote\n"
    else -> "$quote\n$draft"
}
