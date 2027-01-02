package org.cointos.hub

import java.io.File
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class PolishTest {
    @Test fun noSyncRefreshWordingOrTimelineStrip() {
        val sources = (File("src/main").walk() + File("../shared/src").walk())
            .filter { it.extension in listOf("kt", "xml") }.toList()
        assertTrue(sources.any { it.name == "Conversation.kt" })
        sources.forEach {
            val text = it.readText()
            // Context handoff is an agent state, not a manual Sync action.
            val withoutHandoff = text.replace("refreshing_context", "").replace("refreshingContext", "")
                .replace("\"Refreshing\"", "")
            assertFalse(it.path, withoutHandoff.contains("refresh", ignoreCase = true))
            assertFalse(it.path, text.contains("Latest 100 messages"))
        }
    }

    @Test fun attachmentRoundTrip() {
        val url = "/dashboard/chat/attachments/" + "a".repeat(32)
        val json = JSONObject().put("name", "🌙 + %.blob").put("size", 4000000000L)
            .put("mime", "application/x-custom").put("url", url)
        val file = decodeFile(json)
        assertEquals(ChatFile(url, "🌙 + %.blob", 4000000000L, "application/x-custom"), file)
        for (text in listOf("", "hello", "first\nsecond\n")) {
            assertEquals(text, decodeText(encodeText(text, file), listOf(file)))
            assertEquals(text, encodeText(text, null))
        }
        assertTrue(runCatching { decodeFile(json.put("name", "../file")) }.isFailure)
        assertTrue(runCatching { decodeFile(json.put("name", "ok").put("url", "https://other.example/file")) }.isFailure)
    }
}
