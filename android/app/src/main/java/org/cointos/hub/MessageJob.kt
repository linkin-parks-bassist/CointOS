package org.cointos.hub

import android.Manifest
import android.app.*
import android.app.job.*
import android.content.*
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.util.Log
import androidx.core.content.edit
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException

private const val JOB = 1203
private const val CHANNEL = "direct_messages"
private const val GROUP = "hub.messages"
private const val MESSAGE = 31
private const val SUMMARY = 32
internal const val OPEN_CHAT = "org.cointos.hub.OPEN_CHAT"
internal const val ENABLED_AT = "alerts.enabledAt"
internal val Context.preferences get() = getSharedPreferences("hub", Context.MODE_PRIVATE)
private val Context.manager get() = getSystemService(NotificationManager::class.java)!!

internal fun Context.canNotify() =
    (Build.VERSION.SDK_INT < 33 || checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
        PackageManager.PERMISSION_GRANTED) && manager.areNotificationsEnabled() &&
        manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE

internal fun Context.syncAlerts() {
    val scheduler = getSystemService(JobScheduler::class.java)!!
    manager.createNotificationChannel(NotificationChannel(CHANNEL, "Direct messages", NotificationManager.IMPORTANCE_DEFAULT))
    if (preferences.getLong(ENABLED_AT, 0) == 0L || !canNotify()) {
        stopService(Intent(this, MessageService::class.java))
        scheduler.cancel(JOB)
        clearAlerts()
        return
    }
    if (scheduler.getPendingJob(JOB) == null) {
        scheduler.schedule(JobInfo.Builder(JOB, ComponentName(this, MessageJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
            .setPeriodic(15 * 60_000L).build())
    }
    try {
        startForegroundService(Intent(this, MessageService::class.java))
    } catch (e: IllegalStateException) {
        Log.w("HubInbox", "Android deferred live alerts; scheduled checks remain enabled")
    }
}

internal fun Context.clearAlerts() {
    manager.activeNotifications.filter { it.notification.group == GROUP }.forEach { manager.cancel(it.tag, it.id) }
}

internal fun Context.markSeen(origin: String, agent: String, seq: Long) {
    val key = "$origin/seen/$agent"
    if (seq > preferences.getLong(key, 0)) {
        preferences.edit { putLong(key, seq) }
        val active = manager.activeNotifications.firstOrNull { it.id == MESSAGE && it.tag == agent }
        if (active != null && active.notification.extras.getLong("inbox.seq") > seq) return
        manager.cancel(agent, MESSAGE)
        if (manager.activeNotifications.none { it.id == MESSAGE && it.tag != agent }) manager.cancel(SUMMARY)
    }
}

internal data class Alert(val seq: Long, val agent: String, val name: String, val text: String, val time: Long)
internal data class Inbox(val cursor: Long, val chats: Map<String, List<Alert>>)

// chat.inbox returns at most 100 rows with no hasMore flag. Bound each job even
// if messages arrive faster than we can fetch them.
private const val PAGE_SIZE = 100
private const val MAX_PAGES = 5

internal fun fetchInbox(after: Long, enabled: Long, request: (String) -> String): JSONObject {
    var cursor = after
    val messages = JSONArray()
    for (index in 0 until MAX_PAGES) {
        val raw = try {
            request("inbox?after=$cursor&since=${if (cursor == 0L) enabled else 0}")
        } catch (e: IOException) {
            if (index == 0) throw e
            break // Deliver complete pages; resume at the failed page next poll.
        }
        val page = JSONObject(raw)
        val next = page.getLong("cursor")
        if (index > 0 && next <= cursor) break
        val rows = page.getJSONArray("messages")
        for (i in 0 until rows.length()) messages.put(rows.getJSONObject(i))
        val more = rows.length() == PAGE_SIZE && next > cursor
        cursor = next
        if (!more) break
    }
    return JSONObject().put("cursor", cursor).put("messages", messages)
}

internal fun parseInbox(page: JSONObject, after: Long, seen: (String) -> Long): Inbox {
    val cursor = page.getLong("cursor")
    val rows = page.getJSONArray("messages")
    val items = List(rows.length()) {
        val row = rows.getJSONObject(it)
        Alert(row.getLong("seq"), row.getString("agent"), row.getString("name").displayName(),
            row.getString("text").take(400), (row.getDouble("at") * 1000).toLong())
    }
    return Inbox(maxOf(cursor, after), items.filter { it.seq > maxOf(after, seen(it.agent)) && it.seq <= cursor }
        .distinctBy { it.seq }.sortedBy { it.seq }.groupBy { it.agent })
}

private fun Context.postAlerts(origin: String, inbox: Inbox) {
    if (inbox.chats.isEmpty()) return
    val active = manager.activeNotifications.filter { it.id == MESSAGE }.map { it.tag }.toSet()
    val count = (active + inbox.chats.keys).size
    val grouped = count > 1
    fun notification(item: Alert): Notification.Builder {
        val link = Uri.Builder().scheme("hub").authority("chat").appendPath(origin).appendPath(item.agent).build()
        val intent = Intent(this, MainActivity::class.java).setAction(OPEN_CHAT).setData(link)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        return Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.mark)
            .setContentIntent(PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_IMMUTABLE))
            .addExtras(android.os.Bundle().apply { putLong("inbox.seq", item.seq) })
            .setCategory(Notification.CATEGORY_MESSAGE).setVisibility(Notification.VISIBILITY_PRIVATE)
            .setGroup(GROUP).setGroupAlertBehavior(if (grouped) Notification.GROUP_ALERT_SUMMARY else Notification.GROUP_ALERT_ALL)
            .setAutoCancel(true).setWhen(item.time)
    }
    val latest = inbox.chats.values.maxBy { it.last().seq }.last()
    if (grouped) manager.notify(SUMMARY, notification(latest).setGroupSummary(true)
        .setContentTitle("$count conversations").setContentText("${latest.name}: ${latest.text}").build())
    for ((agent, rows) in inbox.chats) {
        val item = rows.last()
        val title = if (rows.size == 1) item.name else "${item.name} (${rows.size})"
        manager.notify(agent, MESSAGE, notification(item).setContentTitle(title).setContentText(item.text)
            .setStyle(Notification.BigTextStyle().bigText(rows.takeLast(5).joinToString("\n") { it.text })).build())
    }
}

// Both callers resume on Main. Re-read the committed cursor and seen marks
// AFTER I/O, then post and advance without suspension so a late reply is harmless.
internal fun deliverInbox(batch: JSONObject, committed: Long, seen: (String) -> Long,
                          post: (Inbox) -> Unit, advance: (Long) -> Unit) {
    val inbox = parseInbox(batch, committed, seen)
    if (inbox.chats.isNotEmpty()) post(inbox)
    if (inbox.cursor > committed) advance(inbox.cursor)
}

internal fun Context.alertsEnabled() = preferences.getLong(ENABLED_AT, 0) != 0L && canNotify()

private fun SharedPreferences.endpoint() = Server.restore(getString("server", null), getBoolean("byIp", false))

internal suspend fun Context.checkInbox(): Int {
    val prefs = preferences
    val enabled = prefs.getLong(ENABLED_AT, 0)
    if (enabled == 0L || !canNotify()) return 0
    val server = prefs.endpoint()
    val key = "${server.origin}/inbox/$enabled"
    val batch = server.inboxBatch(prefs.getLong(key, 0), enabled)
    if (!canNotify() || prefs.getLong(ENABLED_AT, 0) != enabled || prefs.endpoint().origin != server.origin) return 0
    deliverInbox(batch, prefs.getLong(key, 0), { prefs.getLong("${server.origin}/seen/$it", 0) },
        { postAlerts(server.origin, it) }, { prefs.edit { putLong(key, it) } })
    return batch.getJSONArray("messages").length()
}

class MessageJob : JobService() {
    private var worker: Job? = null

    override fun onStartJob(params: JobParameters): Boolean {
        if (!alertsEnabled()) return false
        worker = CoroutineScope(Dispatchers.Main).launch {
            try {
                checkInbox()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w("HubInbox", "Will retry next scheduled check: ${e.connectionHint()}")
            } finally {
                if (isActive) jobFinished(params, false)
            }
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        worker?.cancel()
        return true
    }
}
