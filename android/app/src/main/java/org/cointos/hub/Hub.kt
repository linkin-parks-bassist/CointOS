package org.cointos.hub

import android.app.Application
import android.content.Context
import androidx.compose.runtime.*
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.Flow

class HubModel(app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("hub", Context.MODE_PRIVATE)
    private fun session(server: Server) = Hub(server, viewModelScope, getApplication<Application>().conversationCache(server.origin))
    var hub by mutableStateOf(session(Server.restore(prefs.getString("server", null),
        prefs.getBoolean("byIp", false))).also {
            it.previews = prefs.getBoolean(it.server.origin + "/previews", true)
        })
        private set

    fun connect(server: Server) {
        prefs.edit().putString("server", server.origin).putBoolean("byIp", server.byIp).apply()
        getApplication<Application>().syncAlerts()
        if (server.origin == hub.server.origin) {
            hub.changeRoute(server)
            return
        }
        hub.close()
        getApplication<Application>().clearAlerts()
        chatImageCache.clear()
        hub = session(server).also { it.previews = prefs.getBoolean(server.origin + "/previews", true) }
    }
}

// Requests, drafts and retry IDs belong to one server, even when agent names overlap.
class Hub internal constructor(initial: Server, parent: CoroutineScope,
    private val cache: ConversationCache? = null,
    private val rosterSource: (Server) -> List<Agent> = Server::roster,
    private val summarySource: (Server) -> Overview = Server::overview,
    private val liveSource: (Server, String) -> Flow<ChatFrame> = { endpoint, target -> endpoint.liveChat(target) }) {
    var previews by mutableStateOf(true)
    var server by mutableStateOf(initial)
        private set

    fun changeRoute(target: Server) {
        if (target.byIp == server.byIp) return
        server = target
        dismissDiagnosis()
        loadRoster()
    }
    private val scope = CoroutineScope(parent.coroutineContext + SupervisorJob(parent.coroutineContext.job))
    private val reconnect = ReconnectNotice(scope)
    fun close() = scope.cancel()
    var agents by mutableStateOf<List<Pair<Agent, Int>>>(emptyList())
    var index by mutableStateOf<Map<String, Agent>>(emptyMap())
    var summary by mutableStateOf<Overview?>(null)
    var selected by mutableStateOf<Agent?>(null)
    var messages by mutableStateOf<List<Message>>(emptyList())
    var rosterTime by mutableStateOf<Long?>(null)
    var threadTime by mutableStateOf<Long?>(null)
    private val rosterNotice = ReconnectNotice(scope)
    private val summaryNotice = ReconnectNotice(scope)
    val rosterError get() = rosterNotice.error
    val rosterBanner get() = rosterNotice.banner
    val summaryBanner get() = summaryNotice.banner
    val threadError: String? get() = reconnect.error
    val threadBanner: String? get() = reconnect.banner
    val summaryError get() = summaryNotice.error
    val sendErrors = mutableStateMapOf<String, String>()
    var loading by mutableStateOf(false)
    var rosterRequest by mutableIntStateOf(0)
        private set
    var reading by mutableStateOf(false)
    var query by mutableStateOf("")
    var filter by mutableStateOf(Filter.All)
    val rates = LiveRates()
    val rateFrame = mutableDoubleStateOf(0.0)
    var connectedRates by mutableStateOf(false)
    // Like drafts, settings live only for this server session.
    internal val agentSettings = mutableMapOf<String, org.json.JSONObject>()
    val drafts = mutableStateMapOf<String, String>()
    val receipts = mutableStateMapOf<String, String>()
    val sending = mutableStateMapOf<String, Boolean>()
    private val pending = mutableStateMapOf<String, Submission>()
    var chatSync by mutableIntStateOf(0)
        private set
    private var projection: Job? = null

    val picks = mutableStateMapOf<String, Pick>()
    private var test: Job? = null
    internal var diagnosis by mutableStateOf<Diagnosis?>(null)
        private set

    fun dismissDiagnosis() {
        test?.cancel()
        diagnosis = null
    }

    fun diagnose() = testConnection(server)

    fun testConnection(target: Server) {
        test?.cancel()
        test = scope.launch {
            diagnose(Diagnosis(target)) { diagnosis = it }
        }
    }

    internal suspend fun <T> request(block: () -> T) = withContext(Dispatchers.IO) { block() }

    init {
        agents = branches(cache?.roster().orEmpty())
        index = agents.associate { it.first.id to it.first }
        loadRoster()
    }

    internal var section by mutableStateOf<Section?>(null)

    internal fun openOverview() {
        section = Section.Overview
    }

    fun select(agent: Agent?, chat: Boolean = false) {
        if (chat || agent?.id != selected?.id) {
            section = if (chat) Section.Chat else null
        }
        if (agent?.id == selected?.id) return
        selected = agent
        messages = agent?.let { cache?.thread(it.id) }.orEmpty()
        threadTime = null
        reconnect.reset()
        if (agent == null) loadRoster()
    }

    fun participant(id: String) = when (id) {
        "mailbox:dashboard-chat", "user", "dashboard" -> "You"
        else -> index[id]?.displayName ?: "Another agent"
    }

    // Snapshot polls are 10–15 seconds apart. Probe once inside the grace
    // period so a single dropped response doesn't outlive a recovered link.
    private suspend fun <T> snapshot(notice: ReconnectNotice, fetch: () -> T): T {
        try {
            return request(fetch)
        } catch (e: java.io.IOException) {
            if (e is HttpFailure && e.status in 400..499) throw e
            notice.disconnect(e.connectionHint())
            delay(750)
            return request(fetch)
        }
    }

    fun loadSummary() {
        projection?.cancel()
        projection = scope.launch {
            val result = runCatching { snapshot(summaryNotice) { summarySource(server) } }
            ensureActive()
            summary = result.getOrNull()
            val error = result.exceptionOrNull()
            if (error == null || (error is HttpFailure && error.status == 404)) summaryNotice.reset()
            else summaryNotice.disconnect(error.connectionHint())
        }
    }

    fun loadRoster() {
        if (loading) return
        rosterRequest++
        loadSummary()
        scope.launch {
            loading = true
            try {
                val roster = snapshot(rosterNotice) { rosterSource(server) }
                rosterNotice.reset()
                val tree = branches(roster)
                if (tree != agents || rosterTime == null) cache?.storeRoster(roster)
                agents = tree
                index = agents.associate { it.first.id to it.first }
                selected?.let { selected = index[it.id] ?: it }
                rosterTime = System.currentTimeMillis()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                rosterNotice.disconnect(e.connectionHint())
            } finally {
                loading = false
            }
        }
    }

    fun readThread() { chatSync++ }

    internal fun receive(target: String, update: ChatFrame) {
        if (selected?.id != target) return
        val merged = update.merge(messages)
        if (merged != messages) cache?.storeThread(target, merged)
        messages = merged
        threadTime = System.currentTimeMillis()
        reconnect.reset()
        reading = false
    }

    suspend fun follow(target: String, endpoint: Server) {
        var retry = 500L
        while (currentCoroutineContext().isActive && selected?.id == target && server === endpoint) {
            reading = messages.isEmpty()
            try {
                liveSource(endpoint, target).collect { update ->
                    currentCoroutineContext().ensureActive()
                    if (selected?.id != target || server !== endpoint) return@collect
                    receive(target, update)
                    retry = 500L
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                currentCoroutineContext().ensureActive()
                if (selected?.id != target || server !== endpoint) return
                reading = false
                if (e is HttpFailure && e.status == 404) {
                    cache?.storeThread(target, emptyList())
                    messages = emptyList()
                    reconnect.unavailable("This conversation is no longer available.")
                    return
                }
                reconnect.disconnect("Reconnecting… ${e.connectionHint()}")
                delay(retry)
                retry = (retry * 2).coerceAtMost(5000L)
            }
        }
    }

    val replies = mutableStateMapOf<String, ReplyReference>()
    fun attachReply(to: String, message: Message) { replies[to] = message.reference() }
    fun cancelReply(to: String) { replies.remove(to) }

    internal data class FailedDraft(val text: String, val pick: Pick?, val reply: ReplyReference?)
    internal val failedDrafts = mutableStateMapOf<String, FailedDraft>()

    fun retrying(to: String) = to !in failedDrafts && pending[to]?.replyTo == replies[to]?.id &&
        pending[to]?.text == picks[to].encoded(drafts[to].orEmpty()) && picks[to].parts().all { it.uploaded != null }
    fun uncertain(to: String) = pending.containsKey(to) && sending[to] != true

    fun send(to: String, resolver: android.content.ContentResolver, folder: java.io.File,
             retryPrevious: Boolean = false) =
        send(to, { server.upload(resolver, it, folder) }, retryPrevious, server::publish)

    internal fun send(to: String, upload: (Pick) -> ChatFile, retryPrevious: Boolean = false, publish: (Submission) -> String) {
        val previous = if (retryPrevious) failedDrafts[to] ?: return else null
        val text = previous?.text ?: drafts[to].orEmpty()
        val reply = if (previous != null) previous.reply else replies[to]
        var pick = if (previous != null) previous.pick else picks[to]
        if ((text.isBlank() && pick == null) || sending[to] == true) return
        // Hand off the submitted snapshot now. A late receipt must never edit the IME's next draft.
        if (previous == null) {
            drafts.remove(to)
            picks.remove(to)
            replies.remove(to)
            if (failedDrafts.containsKey(to)) pending.remove(to)
        }
        failedDrafts.remove(to)
        sending[to] = true
        receipts.remove(to)
        sendErrors.remove(to)
        scope.launch {
            try {
                val parts = pick.parts().toMutableList()
                for ((index, part) in parts.withIndex()) {
                    if (part.uploaded != null) continue
                    parts[index] = part.copy(uploaded = request { upload(part) })
                    // Preserve staged URLs through a partial failure or an uncertain receipt.
                    pick = parts.bundle()
                }
                val body = submission(to, pick.encoded(text), pending[to], reply?.id)
                pending[to] = body
                val event = request { publish(body) }
                pending.remove(to)
                receipts[to] = event
                // The snapshot has served its purpose; the server copy is now authoritative.
                pick.discardSnapshots()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                sendErrors[to] = e.connectionHint()
                if (drafts[to].isNullOrEmpty() && to !in picks && to !in replies) {
                    reply?.let { replies[to] = it }
                    drafts[to] = text
                    pick?.let { picks[to] = it }
                } else {
                    // Offer a separate retry rather than replacing text under composition.
                    failedDrafts[to] = FailedDraft(text, pick, reply)
                }
            } finally {
                sending.remove(to)
            }
        }
    }
}
