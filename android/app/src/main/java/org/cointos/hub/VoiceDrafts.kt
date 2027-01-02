package org.cointos.hub

import android.content.Context
import android.net.Uri
import androidx.compose.runtime.mutableStateMapOf
import java.io.File
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject

// A pause creates an immutable message even when the previous receipt is missing.
// Keep the head until accepted; never splice it back into the next partial or IME edit.
internal class VoiceDrafts(private val scope: CoroutineScope, private val origin: String,
                          context: Context?, private val publish: suspend (Submission) -> String,
                          private val upload: suspend (Pick) -> ChatFile, private val receipt: (String, String) -> Unit) {
    private val prefs = context?.getSharedPreferences("voice-drafts", Context.MODE_PRIVATE)
    private val queues = mutableMapOf<String, ArrayDeque<VoiceDraft>>()
    val waiting = mutableStateMapOf<String, String>()

    private val drains = mutableMapOf<String, Job>()

    init {
        val saved = JSONArray(prefs?.getString(origin, null) ?: "[]")
        repeat(saved.length()) {
            val draft = restore(saved.getJSONObject(it))
            queues.getOrPut(draft.body.to) { ArrayDeque() }.addLast(draft)
        }
        queues.keys.toList().forEach(::drain)
    }

    private fun save() {
        prefs ?: return
        val data = JSONArray()
        queues.values.forEach { queue -> queue.forEach { data.put(it.json()) } }
        prefs.edit().putString(origin, data.toString()).apply()
    }

    fun enqueue(body: Submission, pick: Pick?) {
        val queue = queues.getOrPut(body.to) { ArrayDeque() }
        queue.addLast(VoiceDraft(body, pick.parts().toMutableList()))
        save()
        if (queue.size == 1) drain(body.to)
    }

    fun forget(to: String) {
        drains.remove(to)?.cancel()
        waiting.remove(to)
        queues.remove(to)?.let { queue ->
            queue.forEach { it.parts.bundle().discardSnapshots() }
            save()
        }
    }

    private fun drain(to: String) {
        drains[to] = scope.launch { drainQueue(to) }
    }

    private suspend fun drainQueue(to: String) {
        val queue = queues.getValue(to)
        while (queue.isNotEmpty()) {
            val draft = queue.first()
            var retry = 500L
            while (true) {
                try {
                    for ((i, part) in draft.parts.withIndex()) {
                        if (part.uploaded != null) continue
                        val file = upload(part)
                        draft.parts[i] = part.copy(uploaded = file)
                        save()
                    }
                    val body = draft.body.copy(text = draft.parts.bundle().encoded(draft.body.text))
                    val event = publish(body)
                    receipt(to, event)
                    break
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    waiting[to] = draft.body.text
                    delay(retry)
                    retry = minOf(5000L, retry * 2)
                }
            }
            waiting.remove(to)
            queue.removeFirst()
            save()
            draft.parts.bundle().discardSnapshots()
        }
        queues.remove(to)
    }
}

private data class VoiceDraft(val body: Submission, val parts: MutableList<Pick>) {
    fun json(): JSONObject {
        val files = JSONArray()
        for (part in parts) {
            val item = JSONObject().put("uri", part.uri.toString()).put("name", part.name).put("mime", part.mime)
            part.snapshot?.let { item.put("path", it.file.path).put("length", it.length).put("hash", it.sha256) }
            part.uploaded?.let { item.put("url", it.url) }
            files.put(item)
        }
        return body.payload().put("files", files)
    }
}

internal fun restoreVoiceBody(row: JSONObject) = Submission(row.getString("to"), row.getString("text"), row.getString("id"),
        if (row.has("reply_to")) row.getString("reply_to") else null, row.optBoolean("dictated"))

private fun restore(row: JSONObject): VoiceDraft {
    val body = restoreVoiceBody(row)
    val files = row.getJSONArray("files")
    return VoiceDraft(body, MutableList(files.length()) { i ->
        val item = files.getJSONObject(i)
        val snapshot = if (item.has("path")) Snapshot(File(item.getString("path")), item.getLong("length"), item.getString("hash")) else null
        val name = item.optString("name").ifEmpty { null }
        val mime = item.optString("mime").ifEmpty { null }
        val uploaded = if (item.has("url")) ChatFile(item.getString("url"), name.orEmpty(), snapshot?.length ?: 0, mime.orEmpty()) else null
        Pick(Uri.parse(item.getString("uri")), uploaded, name, mime, snapshot)
    })
}
