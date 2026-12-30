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
        val reply = Message("m", "a", "user", "", 0, false, listOf(file)).reference()
        assertEquals("notes.txt", reply.snippet)
        assertNull(reply.image)
    }

    @Test fun projectedReplyUsesFirstImageEvenAfterAnotherFileAndStripsAttachmentUrls() {
        val base = "/dashboard/chat/attachments/"
        val doc = base + "a".repeat(32)
        val photo = base + "b".repeat(32)
        val message = JSONArray("""[{"id":"m","publisher":"a","recipient":"user","at":1,"mine":false,
            "text":"Here it is\n$doc\n$photo","attachments":[
            {"name":"notes.txt","size":5,"mime":"text/plain","url":"$doc"},
            {"name":"photo.png","size":300,"mime":"image/png","url":"$photo"}]}]""").messages().single()
        val reply = message.reference()
        assertEquals("Here it is", reply.snippet)
        assertEquals(message.files.last(), reply.image)
        val generic = message.files.last().copy(mime = "application/octet-stream")
        val imageOnly = message.copy(text = "", files = listOf(generic)).reference()
        assertEquals(generic, imageOnly.image)
        assertEquals("photo.png", imageOnly.snippet)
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
