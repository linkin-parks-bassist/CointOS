package org.cointos.hub

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import org.json.JSONObject

fun buildNotifySendCommand(
    title: String,
    body: String,
    urgency: String = "normal",
    appName: String = "CointOS Hub",
    icon: String = "org.cointos.Hub",
): List<String> {
    val safeUrgency = when (urgency) {
        "low", "normal", "critical" -> urgency
        else -> "normal"
    }
    return listOf(
        "notify-send",
        "--app-name=$appName",
        "--icon=$icon",
        "--urgency=$safeUrgency",
        "--",
        title.ifBlank { appName },
        body,
    )
}

internal fun launchNotifySend(command: List<String>): Boolean = runCatching {
    ProcessBuilder(command).redirectErrorStream(true).start()
    true
}.getOrDefault(false)

fun sendDesktopNotification(
    title: String,
    body: String,
    urgency: String = "normal",
    launcher: (List<String>) -> Boolean = ::launchNotifySend,
): Boolean = runCatching {
    launcher(buildNotifySendCommand(title, body, urgency))
}.getOrDefault(false)

class DesktopAlertTracker(val startedAtMs: Long = System.currentTimeMillis()) {
    @Volatile
    var cursor: Long = 0L
        private set

    private val seenSeqs = mutableSetOf<Long>()

    @Synchronized
    fun markSeen(seq: Long) {
        if (seq > 0L) seenSeqs.add(seq)
    }

    @Synchronized
    fun processMessages(
        rows: List<Message>,
        activeAgentId: String?,
        windowFocused: Boolean,
        agentNames: Map<String, String> = emptyMap(),
        notify: (title: String, body: String, urgency: String) -> Boolean = { t, b, u ->
            sendDesktopNotification(t, b, u)
        },
    ): Int {
        var dispatched = 0
        for (msg in rows) {
            if (msg.mine) continue
            if (msg.at > 0L && msg.at < startedAtMs && !msg.alarm) {
                if (msg.seq > 0L) seenSeqs.add(msg.seq)
                continue
            }
            if (msg.seq > 0L && !seenSeqs.add(msg.seq)) continue
            if (!msg.alarm && windowFocused && activeAgentId == msg.from) continue
            val sender = agentNames[msg.from] ?: msg.from.displayName()
            val title = if (msg.alarm) {
                msg.alarmTitle?.takeIf { it.isNotBlank() } ?: "CointOS Alarm · $sender"
            } else {
                sender
            }
            val body = msg.text.ifBlank {
                if (msg.files.isNotEmpty()) "Sent ${msg.files.size} attachment(s)" else "New message"
            }
            val urgency = if (msg.alarm) "critical" else "normal"
            if (notify(title, body, urgency)) dispatched++
        }
        return dispatched
    }

    @Synchronized
    fun processInbox(
        page: JSONObject,
        activeAgentId: String?,
        windowFocused: Boolean,
        agentNames: Map<String, String> = emptyMap(),
        notify: (title: String, body: String, urgency: String) -> Boolean = { t, b, u ->
            sendDesktopNotification(t, b, u)
        },
    ): Int {
        val nextCursor = page.optLong("cursor", cursor)
        if (nextCursor > cursor) cursor = nextCursor
        val rows = page.optJSONArray("messages")?.messages().orEmpty()
        return processMessages(rows, activeAgentId, windowFocused, agentNames, notify)
    }
}

internal object DesktopNotificationRegistry {
    val tracker = DesktopAlertTracker()
}

@Composable
fun DesktopAlertMonitor(
    hub: Hub,
    windowFocused: () -> Boolean = { false },
    pollIntervalMs: Long = 5_000L,
) {
    val tracker = remember { DesktopNotificationRegistry.tracker }
    LaunchedEffect(hub.selected?.id, hub.messages.lastOrNull()?.seq) {
        val latest = hub.messages.lastOrNull() ?: return@LaunchedEffect
        val names = hub.index.mapValues { it.value.displayName }
        tracker.processMessages(
            rows = listOf(latest),
            activeAgentId = hub.selected?.id,
            windowFocused = windowFocused(),
            agentNames = names,
        )
    }
    LaunchedEffect(hub.server.origin) {
        if (!hub.server.origin.startsWith("https://")) return@LaunchedEffect
        while (isActive) {
            try {
                val page = withContext(Dispatchers.IO) {
                    hub.server.inboxBatch(tracker.cursor, tracker.startedAtMs)
                }
                val names = hub.index.mapValues { it.value.displayName }
                tracker.processInbox(
                    page = page,
                    activeAgentId = hub.selected?.id,
                    windowFocused = windowFocused(),
                    agentNames = names,
                )
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // Best-effort background polling; do not disrupt active UI.
            }
            delay(pollIntervalMs)
        }
    }
}
