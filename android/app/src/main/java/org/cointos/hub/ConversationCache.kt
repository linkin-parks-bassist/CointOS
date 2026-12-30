package org.cointos.hub

import android.content.Context
import androidx.core.content.edit
import org.json.JSONArray
import org.json.JSONObject

// Keep chat bodies out of the frequently updated cursor/preferences file. Only
// the current origin is retained. A bad entry is a miss, never a failed launch.
internal fun Context.conversationCache(origin: String): ConversationCache {
    val prefs = getSharedPreferences("conversations-v1", Context.MODE_PRIVATE)
    if (prefs.getString("origin", null) != origin) prefs.edit { clear(); putString("origin", origin) }
    return ConversationCache({ prefs.getString(it, null) }) { changes ->
        if (prefs.getString("origin", null) == origin) prefs.edit {
            changes.forEach { (key, value) -> putString(key, value) }
        }
    }
}

internal class ConversationCache(private val read: (String) -> String?,
                                private val save: (Map<String, String?>) -> Unit) {
    private fun array(key: String) = JSONArray(read(key) ?: "[]")
    private fun recent() = runCatching {
        val ids = array("recent")
        List(ids.length()) { ids.getString(it) }
    }.getOrDefault(emptyList())

    fun roster() = runCatching { parseRoster(array("agents")) }.getOrDefault(emptyList())
    fun thread(id: String) = runCatching { array("chat/$id").messages() }.getOrDefault(emptyList())

    fun storeRoster(agents: List<Agent>) {
        // Reserve space for home rows before temporary descendants.
        val rows = JSONArray()
        var budget = 256 * 1024
        for (a in agents.sortedBy { it.temporary || it.archived }) {
            val item = JSONObject().put("id", a.id).put("parent", a.parent).put("name", a.title)
                .put("state", a.state).put("archived", a.archived).put("temporary", a.temporary)
                .put("title", a.purpose?.take(512))
            val size = item.toString().toByteArray().size + 1
            if (size > budget) continue
            rows.put(item)
            budget -= size
        }
        val ids = agents.mapTo(hashSetOf()) { it.id }
        val prior = recent()
        val changes = mutableMapOf<String, String?>("agents" to rows.toString())
        changes["recent"] = JSONArray(prior.filter { it in ids }).toString()
        for (id in prior) if (id !in ids) changes["chat/$id"] = null
        save(changes)
    }

    private fun fileJson(it: ChatFile) = JSONObject().put("url", it.url).put("name", it.name)
        .put("size", it.size).put("mime", it.mime)
        .apply { it.sha256?.let { digest -> put("sha256", digest) } }

    fun storeThread(id: String, messages: List<Message>) {
        var budget = 64 * 1024
        val rows = mutableListOf<JSONObject>()
        for (m in messages.asReversed().take(50)) {
            val files = JSONArray(m.files.map(::fileJson))
            val item = JSONObject().put("id", m.id).put("publisher", m.from).put("recipient", m.to)
                .put("text", m.text).put("at", m.at / 1000.0).put("mine", m.mine)
                .put("seq", m.seq).put("attachments", files)
            if (m.dictated) item.put("dictated", true)
            m.reply?.let { reply ->
                val preview = JSONObject().put("publisher", reply.publisher).put("snippet", reply.snippet)
                reply.image?.let { preview.put("attachments", JSONArray(listOf(fileJson(it)))) }
                item.put("reply_to", reply.id).put("reply_preview", preview)
            }
            budget -= item.toString().toByteArray().size + 1
            if (budget < 0) break // Never mark a truncated message as read.
            rows.add(item)
        }
        val prior = recent() - id
        val next = if (rows.isEmpty()) prior else (listOf(id) + prior).take(8)
        val changes = mutableMapOf("recent" to JSONArray(next).toString(),
            "chat/$id" to if (rows.isEmpty()) null else JSONArray(rows.asReversed()).toString())
        for (old in prior - next.toSet()) changes["chat/$old"] = null
        save(changes)
    }
}
