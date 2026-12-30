package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test
import kotlinx.coroutines.*
import org.json.JSONObject

class CacheTest {
    private fun row(seq: Long) = Message("id$seq", "a", "user", "message $seq", 1234, false, seq = seq)

    @Test fun dictatedSurvivesQueuePayloadHistoryAndCache() {
        val voice = Submission("a", "Meet at noon", "v", "previous", dictated = true)
        assertEquals(voice, restoreVoiceBody(JSONObject(voice.payload().toString())))
        assertFalse(Submission("a", "Typed").payload().has("dictated"))
        val sent = voice.payload().put("publisher", "user").put("recipient", "a")
            .put("mine", true).put("at", 2).put("seq", 9)
        val decoded = org.json.JSONArray().put(sent).messages().single()
        assertTrue(decoded.dictated)
        cache().storeThread("a", listOf(decoded, row(10)))
        assertEquals(listOf(true, false), cache().thread("a").map { it.dictated })
    }

    @Test fun delayedSnapshotCannotRollBackNewerMessages() {
        val current = listOf(row(11), row(12))
        assertEquals(current, ChatFrame(true, listOf(row(11))).merge(current))
        assertEquals(current, ChatFrame(false, listOf(row(10), row(12))).merge(current))
    }

    private val disk = mutableMapOf<String, String?>()
    private fun cache() = ConversationCache(disk::get, disk::putAll)
    private val a = Agent("a", null, "Ann", "ready", false)

    @Test fun offlineColdRenderThenRefreshKeepsDraftAndUnread() = runBlocking {
        cache().storeRoster(listOf(a))
        cache().storeThread("a", listOf(row(11)))
        var online = false
        val hub = Hub(Server.restore(null, false), this, cache(), {
            if (!online) throw java.io.IOException("offline")
            listOf(a.copy(title = "Anne"))
        }, { throw java.io.IOException("offline") })
        try {
            // No suspension before first paint, even with the fake transport down.
            assertEquals(listOf(a), homeAgents(hub.agents, Filter.All, "", emptySet()))
            hub.select(hub.index.getValue("a"), chat = true)
            assertEquals(listOf(row(11)), hub.messages)
            hub.drafts["a"] = "unfinished"
            withTimeout(3000) { while (!hub.connection.offline || hub.loading) yield() }
            assertEquals(listOf(row(11)), hub.messages)
            online = true
            hub.loadRoster()
            withTimeout(3000) { while (hub.rosterTime == null) yield() }
            assertEquals("Anne", hub.selected?.title)
            hub.receive("a", ChatFrame(true, listOf(row(11), row(12))))
            hub.receive("a", ChatFrame(false, listOf(row(12), row(13))))
            hub.receive("other", ChatFrame(true, listOf(row(30))))
            assertEquals(listOf(11L, 12L, 13L), hub.messages.map { it.seq })
            assertEquals(hub.messages, cache().thread("a"))
            assertEquals("unfinished", hub.drafts["a"])
            val inbox = JSONObject("""{"cursor":13,"messages":[{"agent":"a","name":"Ann","seq":13,"at":1,"text":"new"}]}""")
            assertEquals(13L, parseInbox(inbox, 11) { 11 }.chats.getValue("a").single().seq)
            assertEquals(setOf("agents", "recent", "chat/a"), disk.keys)
        } finally { hub.close() }
    }

    @Test fun cacheBoundsAndValidatesStoredBodies() {
        val file = ChatFile("/dashboard/chat/attachments/" + "a".repeat(32), "photo", 999, "image/jpeg")
        val rows = (1L..100).map { row(it).copy(files = listOf(file), text = "🌙".repeat(500)) }
        repeat(12) { cache().storeThread("$it", rows) }
        assertTrue(cache().thread("3").isEmpty())
        assertEquals(8, disk.filter { it.key.startsWith("chat/") && it.value != null }.size)
        assertTrue(disk.getValue("chat/11")!!.toByteArray().size <= 65537)
        val saved = cache().thread("11")
        assertTrue(saved.size in 2..49)
        assertEquals(rows.takeLast(saved.size), saved)
        cache().storeRoster(listOf(a.copy(id = "11")))
        assertTrue(cache().thread("10").isEmpty())
        disk["chat/11"] = "[broken"
        disk["agents"] = "[{}]"
        assertTrue(cache().thread("11").isEmpty())
        assertTrue(cache().roster().isEmpty())
    }
}
