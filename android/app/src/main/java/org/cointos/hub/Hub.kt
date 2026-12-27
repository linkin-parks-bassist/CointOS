package org.cointos.hub

import androidx.compose.runtime.*
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.*

class Hub : ViewModel() {
    var agents by mutableStateOf<List<Pair<Agent, Int>>>(emptyList())
    var index by mutableStateOf<Map<String, Agent>>(emptyMap())
    var summary by mutableStateOf<Overview?>(null)
    var selected by mutableStateOf<Agent?>(null)
    var messages by mutableStateOf<List<Message>>(emptyList())
    var rosterTime by mutableStateOf<Long?>(null)
    var threadTime by mutableStateOf<Long?>(null)
    var rosterFailed by mutableStateOf(false)
    var threadFailed by mutableStateOf(false)
    var loading by mutableStateOf(false)
    var loadingSummary by mutableStateOf(false)
    var reading by mutableStateOf(false)
    var query by mutableStateOf("")
    var filter by mutableStateOf(Filter.All)
    var folded by mutableStateOf(emptySet<String>())
    var schedulesOpen by mutableStateOf(false)
    var rates by mutableStateOf(Rates())
    var lastSampleMs = 0L
    val drafts = mutableStateMapOf<String, String>()
    val receipts = mutableStateMapOf<String, String>()
    val sending = mutableStateMapOf<String, Boolean>()
    private val pending = mutableStateMapOf<String, Submission>()
    private var reader: Job? = null
    private var projection: Job? = null

    init { refreshRoster() }

    fun select(agent: Agent?) {
        if (agent?.id == selected?.id) return
        reader?.cancel()
        selected = agent
        messages = emptyList()
        threadTime = null
        threadFailed = false
        if (agent != null) readThread() else refreshRoster()
    }

    fun refreshRoster() {
        if (loading) return
        projection?.cancel()
        projection = viewModelScope.launch {
            loadingSummary = true
            summary = withContext(Dispatchers.IO) { runCatching { overview() }.getOrNull() }
            loadingSummary = false
        }
        viewModelScope.launch {
            loading = true
            rosterFailed = false
            try {
                agents = withContext(Dispatchers.IO) { branches(roster()) }
                index = agents.associate { it.first.id to it.first }
                selected?.let { selected = index[it.id] ?: it }
                rosterTime = System.currentTimeMillis()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                rosterFailed = true
            } finally {
                loading = false
            }
        }
    }

    fun readThread() {
        val target = selected ?: return
        reader?.cancel()
        reader = viewModelScope.launch {
            reading = true
            threadFailed = false
            try {
                messages = withContext(Dispatchers.IO) { history(target.id) }
                threadTime = System.currentTimeMillis()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                threadFailed = true
            } finally {
                if (isActive) reading = false
            }
        }
    }

    fun retrying(to: String) = pending[to]?.text == drafts[to] && pending.containsKey(to)
    fun uncertain(to: String) = pending.containsKey(to) && sending[to] != true

    fun send(to: String) {
        val text = drafts[to].orEmpty()
        if (text.isBlank() || sending[to] == true) return
        val body = submission(to, text, pending[to])
        pending[to] = body
        sending[to] = true
        receipts.remove(to)
        viewModelScope.launch {
            try {
                val event = withContext(Dispatchers.IO) { publish(body) }
                pending.remove(to)
                drafts.remove(to)
                receipts[to] = event
                if (selected?.id == to) readThread()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                // Keep the operation and draft together until an acknowledgement arrives.
            } finally {
                sending.remove(to)
            }
        }
    }
}
