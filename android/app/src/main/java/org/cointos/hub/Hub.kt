package org.cointos.hub

import androidx.compose.runtime.*
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.*

class Hub : ViewModel() {
    var agents by mutableStateOf<List<Pair<Agent, Int>>>(emptyList())
    var summary by mutableStateOf<Overview?>(null)
    var selected by mutableStateOf<Agent?>(null)
    var messages by mutableStateOf<List<Message>>(emptyList())
    var status by mutableStateOf("")
    var loading by mutableStateOf(false)
    val drafts = mutableStateMapOf<String, String>()
    val receipts = mutableStateMapOf<String, String>()
    val sending = mutableStateMapOf<String, Boolean>()
    private val pending = mutableMapOf<String, Submission>()
    private var reader: Job? = null

    init { refresh() }

    fun select(agent: Agent?) {
        selected = agent
        messages = emptyList()
        refresh()
    }

    fun refresh() {
        reader?.cancel()
        val target = selected
        reader = viewModelScope.launch {
            loading = true
            status = "Connecting…"
            try {
                if (target == null) {
                    agents = withContext(Dispatchers.IO) { branches(roster()) }
                    summary = withContext(Dispatchers.IO) { runCatching { overview() }.getOrNull() }
                    status = "Snapshot · tap an agent or job to chat"
                } else {
                    messages = withContext(Dispatchers.IO) { history(target.id) }
                    status = "Latest 100 · refresh for replies"
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                status = "Refresh failed. Check Tailscale and account access. Previous data may be stale."
            } finally {
                if (isActive) loading = false
            }
        }
    }

    fun send(to: String) {
        val text = drafts[to].orEmpty()
        if (text.isBlank() || sending[to] == true) return
        val body = submission(to, text, pending[to])
        pending[to] = body
        sending[to] = true
        receipts[to] = "Sending…"
        viewModelScope.launch {
            try {
                val event = withContext(Dispatchers.IO) { publish(body) }
                pending.remove(to)
                drafts.remove(to)
                receipts[to] = "Accepted $event · delivery unconfirmed"
                if (selected?.id == to) refresh()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                receipts[to] = "Acceptance unknown. Send unchanged to retry. Edits start a new message."
            } finally {
                sending.remove(to)
            }
        }
    }
}
