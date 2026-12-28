package org.cointos.hub

import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class ReplySwipeTest {
    @Test fun snippetIsOneLineAndClipsAtCodePointBoundary() {
        val text = "a".repeat(157) + "\n b🌙more"
        assertEquals("a".repeat(157) + " b🌙…", Message("m", "a", "user", text, 0, false).reference().snippet)
    }

    @Test fun attachmentOnlyReplyUsesFilename() {
        val file = ChatFile("/url", "notes.txt", 1, "text/plain")
        assertEquals("notes.txt", Message("m", "a", "user", "", 0, false, listOf(file)).reference().snippet)
    }

    @Test fun incrementalReplySurvivesCacheWithoutParentInWindow() {
        val message = JSONArray("""[{"id":"new","publisher":"a","recipient":"user","text":"Yes","at":1,
            "mine":false,"reply_to":"old","reply_preview":{"publisher":"user","snippet":"Ready?"}}]""").messages().single()
        assertEquals(ReplyReference("old", "user", "Ready?"), message.reply)
        assertEquals("Yes", message.text)
        val data = mutableMapOf<String, String?>()
        val cache = ConversationCache(data::get, data::putAll)
        cache.storeThread("a", listOf(message))
        assertEquals(message, cache.thread("a").single())
    }
}
