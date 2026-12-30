package org.cointos.hub

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

// A reconnect retry can recover in half a second. Keep the stale-messages banner
// hidden during that window so the chat does not flash an outage that already healed.
internal const val RECONNECT_BANNER_DELAY_MS = 3_000L

@androidx.compose.runtime.Composable
internal fun rememberReconnectNotice(key: Any): ReconnectNotice {
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    return androidx.compose.runtime.remember(key) { ReconnectNotice(scope) }
}

internal class ReconnectNotice(
    private val scope: CoroutineScope,
    private val delayMs: Long = RECONNECT_BANNER_DELAY_MS,
) {
    var error by mutableStateOf<String?>(null)
        private set
    var banner by mutableStateOf<String?>(null)
        private set
    private var pending: Job? = null
    private var generation = 0

    fun disconnect(message: String) {
        error = message
        if (banner != null) {
            banner = message
            return
        }
        if (pending?.isActive == true) return
        val current = generation
        pending = scope.launch {
            delay(delayMs)
            if (generation == current && error != null) banner = error
        }
    }

    fun unavailable(message: String) {
        generation++
        pending?.cancel()
        pending = null
        error = message
        banner = message
    }

    fun reset() {
        generation++
        pending?.cancel()
        pending = null
        error = null
        banner = null
    }
}
