package org.cointos.hub

import androidx.compose.runtime.*
import java.io.IOException
import kotlinx.coroutines.*

// Recent service restarts took ~15 seconds. Allow one more capped SSE retry.
internal const val RECONNECT_BANNER_DELAY_MS = 20_000L

internal fun Throwable.isOutage() = when (this) {
    is HttpFailure -> status in 502..504 || status == 408
    is AttachmentMismatch, is javax.net.ssl.SSLException, is java.io.FileNotFoundException, is java.net.ProtocolException -> false
    else -> this is IOException
}

internal fun Throwable.featureHint() = if (isOutage()) null else connectionHint()

// One per server session. All observations arrive on the UI dispatcher, after IO.
internal class ReconnectNotice(private val scope: CoroutineScope) {
    var offline by mutableStateOf(false)
        private set
    var banner by mutableStateOf<String?>(null)
        private set
    private var pending: Job? = null
    var generation = 0L
        private set

    fun failed(started: Long, error: Throwable) {
        if (started != generation) return // A late failure cannot reopen a recovered outage.
        if (!error.isOutage()) {
            if (error is HttpFailure || error is org.json.JSONException) connected()
            return
        }
        if (offline) return
        offline = true
        pending = scope.launch {
            delay(RECONNECT_BANNER_DELAY_MS)
            banner = "Connection down. Retrying…"
        }
    }

    fun connected() {
        if (!offline) return
        generation++
        pending?.cancel()
        pending = null
        offline = false
        banner = null
    }

    // A cache hit says nothing about reachability. Only observe failed downloads.
    suspend fun <T> cached(block: () -> T): T = observe(recovery = false) { withContext(Dispatchers.IO) { block() } }

    suspend fun <T> observe(recovery: Boolean = true, block: suspend () -> T): T {
        val started = generation
        try {
            return block().also { if (recovery) connected() }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            failed(started, e)
            throw e
        }
    }
}
