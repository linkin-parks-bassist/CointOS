package org.cointos.hub

import android.Manifest
import android.app.*
import android.app.job.*
import android.content.*
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.net.ConnectivityManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import androidx.core.app.NotificationCompat.MessagingStyle
import androidx.core.app.NotificationCompat
import androidx.core.app.Person
import androidx.core.content.edit
import androidx.core.graphics.drawable.IconCompat
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException

private const val JOB = 1203
private const val RAPID_A = 1204
private const val RAPID_B = 1205
private const val IDLE_CHECK = 1206
private const val LEGACY_CHANNEL = "direct_messages"
private const val CHANNEL = "direct_messages_v2"
private const val GROUP = "hub.messages"
private const val MESSAGE = 31
private const val SUMMARY = 32
internal const val OPEN_CHAT = "org.cointos.hub.OPEN_CHAT"
internal const val ENABLED_AT = "alerts.enabledAt"
internal val Context.preferences get() = getSharedPreferences("hub", Context.MODE_PRIVATE)
private val Context.manager get() = getSystemService(NotificationManager::class.java)!!

// Android cannot raise an existing channel's importance. Migrate the old
// app default, but continue using channels whose importance the user chose.
private fun NotificationManager.messageChannel(): String {
    if (getNotificationChannel(CHANNEL) != null) return CHANNEL
    val old = getNotificationChannel(LEGACY_CHANNEL)
    if (old != null && (old.importance != NotificationManager.IMPORTANCE_DEFAULT ||
            (Build.VERSION.SDK_INT >= 29 && old.hasUserSetImportance()))) return LEGACY_CHANNEL
    createNotificationChannel(NotificationChannel(CHANNEL, "Direct messages", NotificationManager.IMPORTANCE_HIGH))
    if (old != null) deleteNotificationChannel(LEGACY_CHANNEL)
    return CHANNEL
}

internal fun Context.canNotify() =
    (Build.VERSION.SDK_INT < 33 || checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
        PackageManager.PERMISSION_GRANTED) && manager.areNotificationsEnabled() &&
        manager.getNotificationChannel(manager.messageChannel())?.importance != NotificationManager.IMPORTANCE_NONE

internal fun Context.syncAlerts() {
    val scheduler = getSystemService(JobScheduler::class.java)!!
    if (preferences.getLong(ENABLED_AT, 0) == 0L || !canNotify()) {
        scheduler.cancel(JOB)
        scheduler.cancel(RAPID_A)
        scheduler.cancel(RAPID_B)
        scheduler.cancel(IDLE_CHECK)
        getSystemService(AlarmManager::class.java)!!.cancel(inboxAlarm())
        clearAlerts()
        return
    }
    if (scheduler.getPendingJob(JOB) == null) {
        scheduler.schedule(JobInfo.Builder(JOB, ComponentName(this, MessageJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
            .setPeriodic(15 * 60_000L).build())
    }
    ensureNextCheck(scheduler)
    armIdleCheck()
}

private fun Context.inboxAlarm() = PendingIntent.getBroadcast(this, 0,
    Intent(this, InboxAlarm::class.java), PendingIntent.FLAG_IMMUTABLE)

// Keep one inexact wakeup behind the normal jobs. Each completed job pushes
// it back, so it only needs to fire when Android delays the chain.
private fun Context.armIdleCheck() {
    if (Build.VERSION.SDK_INT < 31) return
    val power = getSystemService(PowerManager::class.java)!!
    val delay = when {
        // Spread the idle allowance across the hour instead of spending it
        // all at the start of a long sleep.
        power.isDeviceIdleMode -> 9 * 60_000L
        power.isInteractive -> 30_000L
        else -> 60_000L
    }
    getSystemService(AlarmManager::class.java)!!.setAndAllowWhileIdle(
        AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + delay, inboxAlarm())
}

class InboxAlarm : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (Build.VERSION.SDK_INT < 31 || !context.alertsEnabled()) return
        context.armIdleCheck()
        // The alarm wakes the process but does not lift the Doze network
        // firewall. Only spend expedited quota when normal jobs have stalled.
        val scheduler = context.getSystemService(JobScheduler::class.java)!!
        if (scheduler.getPendingJob(IDLE_CHECK) != null) return
        val job = JobInfo.Builder(IDLE_CHECK, ComponentName(context, MessageJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setExpedited(true).build()
        if (scheduler.schedule(job) != JobScheduler.RESULT_SUCCESS)
            Log.w("HubInbox", "Expedited check unavailable; keeping scheduled checks")
    }
}

// A running job is still pending. Alternate IDs so scheduling its successor
// cannot cancel the run that is about to call jobFinished.
private fun Context.ensureNextCheck(scheduler: JobScheduler, completing: Int = JOB) {
    if (completing != RAPID_A && scheduler.getPendingJob(RAPID_A) != null) return
    if (completing != RAPID_B && scheduler.getPendingJob(RAPID_B) != null) return
    val next = if (completing == RAPID_A) RAPID_B else RAPID_A
    val interactive = getSystemService(PowerManager::class.java)!!.isInteractive
    val result = scheduler.schedule(JobInfo.Builder(next, ComponentName(this, MessageJob::class.java))
        .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
        .setMinimumLatency(if (interactive) 10_000L else 30_000L)
        .setOverrideDeadline(if (interactive) 15_000L else 45_000L).build())
    if (result != JobScheduler.RESULT_SUCCESS) Log.w("HubInbox", "Periodic check will restore inbox polling")
}

class RestoreAlerts : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            context.syncAlerts()
        }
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

internal data class Alert(val seq: Long, val agent: String, val name: String, val text: String, val time: Long,
                          val alarm: Boolean = false, val alarmTitle: String? = null)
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
        val isAlarm = row.optInt("alarm", 0) != 0 || row.optBoolean("alarm", false)
        val title = if (row.isNull("alarm_title")) null else row.optString("alarm_title").ifBlank { null }
        Alert(row.getLong("seq"), row.getString("agent"), row.getString("name").displayName(),
            row.getString("text").take(400), (row.getDouble("at") * 1000).toLong(),
            alarm = isAlarm, alarmTitle = title)
    }
    return Inbox(maxOf(cursor, after), items.filter {
        it.seq <= cursor && (if (it.alarm) it.seq > after else it.seq > maxOf(after, seen(it.agent)))
    }.distinctBy { it.seq }.sortedBy { it.seq }.groupBy { it.agent })
}

private fun Context.senderIcon(agent: String, name: String): IconCompat {
    coinAvatarRes(agent)?.let { return IconCompat.createWithResource(this, it) }
    // The inbox has no photo field. Use a stable sender color and display initial.
    val bitmap = Bitmap.createBitmap(96, 96, Bitmap.Config.ARGB_8888)
    val canvas = Canvas(bitmap)
    val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    paint.color = Color.HSVToColor(floatArrayOf(Math.floorMod(agent.hashCode(), 360).toFloat(), .65f, .56f))
    canvas.drawCircle(48f, 48f, 48f, paint)
    paint.color = Color.WHITE
    paint.textSize = 52f
    paint.textAlign = Paint.Align.CENTER
    val initial = String(Character.toChars(Character.toUpperCase(name.trim().codePointAt(0))))
    canvas.drawText(initial, 48f, 48f - (paint.ascent() + paint.descent()) / 2, paint)
    return IconCompat.createWithBitmap(bitmap)
}

private fun Context.postAlerts(
    origin: String,
    inbox: Inbox,
    alarmReports: MutableList<AlarmStatusReport>? = null,
) {
    if (inbox.chats.isEmpty()) return
    val channel = manager.messageChannel()
    val active = manager.activeNotifications.filter { it.id == MESSAGE }.associateBy { it.tag }
    val count = (active.keys + inbox.chats.keys).size
    val grouped = count > 1
    fun notification(item: Alert): NotificationCompat.Builder {
        val link = Uri.Builder().scheme("hub").authority("chat").appendPath(origin).appendPath(item.agent).build()
        val intent = Intent(this, MainActivity::class.java).setAction(OPEN_CHAT).setData(link)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        return NotificationCompat.Builder(this, channel).setSmallIcon(R.drawable.mark)
            .setContentIntent(PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_IMMUTABLE))
            .addExtras(android.os.Bundle().apply { putLong("inbox.seq", item.seq) })
            .setCategory(Notification.CATEGORY_MESSAGE).setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setGroup(GROUP).setGroupAlertBehavior(NotificationCompat.GROUP_ALERT_CHILDREN)
            .setAutoCancel(true).setWhen(item.time)
    }
    val latest = inbox.chats.values.maxBy { it.last().seq }.last()
    if (grouped) manager.notify(SUMMARY, notification(latest).setGroupSummary(true)
        .setContentTitle("$count conversations").setContentText("${latest.name}: ${latest.text}").build())
    for ((agent, rows) in inbox.chats) {
        val item = rows.last()
        val name = item.name.ifBlank { agent.displayName() }.ifBlank { "?" }
        val icon = senderIcon(agent, name)
        val sender = Person.Builder().setKey(agent).setName(name).setIcon(icon).build()
        val style = MessagingStyle(Person.Builder().setName("You").build()).setGroupConversation(false)
        val previous = active[agent]?.notification?.let { MessagingStyle.extractMessagingStyleFromNotification(it) }
        previous?.messages?.takeLast((5 - rows.size).coerceAtLeast(0))?.forEach { style.addMessage(it) }
        rows.takeLast(5).forEach { style.addMessage(it.text, it.time, sender) }
        manager.notify(agent, MESSAGE, notification(item).setContentTitle(sender.name).setContentText(item.text)
            .setLargeIcon(icon.toIcon(this)).setStyle(style).build())
        rows.lastOrNull { it.alarm }?.let { alarmItem ->
            startEmergencyAlarm(this, origin, alarmItem, server = preferences.endpoint(), statusCollector = alarmReports)
        }
    }
}

// On Main, re-read the committed cursor and seen marks
// AFTER I/O, then post and advance without suspension so a late reply is harmless.
internal fun deliverInbox(batch: JSONObject, committed: Long, seen: (String) -> Long,
                          post: (Inbox) -> Unit, advance: (Long) -> Unit) {
    val inbox = parseInbox(batch, committed, seen)
    if (inbox.chats.isNotEmpty()) post(inbox)
    if (inbox.cursor > committed) advance(inbox.cursor)
}

internal fun Context.alertsEnabled() = preferences.getLong(ENABLED_AT, 0) != 0L && canNotify()

private fun SharedPreferences.endpoint() = Server.restore(getString("server", null), getBoolean("byIp", false))

internal suspend fun Context.checkInbox(fetch: suspend Server.(Long, Long) -> JSONObject = Server::inboxBatch) {
    val prefs = preferences
    val enabled = prefs.getLong(ENABLED_AT, 0)
    if (enabled == 0L || !canNotify()) return
    val server = prefs.endpoint()
    val key = "${server.origin}/inbox/$enabled"
    val batch = server.fetch(prefs.getLong(key, 0), enabled)
    if (!canNotify() || prefs.getLong(ENABLED_AT, 0) != enabled || prefs.endpoint().origin != server.origin) return
    val alarmReports = mutableListOf<AlarmStatusReport>()
    deliverInbox(batch, prefs.getLong(key, 0), { prefs.getLong("${server.origin}/seen/$it", 0) },
        { postAlerts(server.origin, it, alarmReports) }, { prefs.edit { putLong(key, it) } })
    if (alarmReports.isNotEmpty()) {
        withContext(Dispatchers.IO) {
            for (report in alarmReports) sendAlarmStatusBlocking(server, report)
        }
    }
}

internal suspend fun Context.runInboxJob(id: Int, fetch: suspend Server.(Long, Long) -> JSONObject = Server::inboxBatch) {
    try {
        // A deadline can override the network constraint.
        if (getSystemService(ConnectivityManager::class.java)!!.activeNetwork != null) checkInbox(fetch)
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        Log.w("HubInbox", "Will retry next scheduled check: ${e.connectionHint()}")
    }
    currentCoroutineContext().ensureActive()
    if (alertsEnabled()) {
        ensureNextCheck(getSystemService(JobScheduler::class.java)!!, id)
        armIdleCheck()
    }
}

class MessageJob : JobService() {
    private val workers = mutableMapOf<Int, Job>()

    override fun onStartJob(params: JobParameters): Boolean {
        if (!alertsEnabled()) return false
        workers[params.jobId] = CoroutineScope(Dispatchers.Main).launch {
            try {
                runInboxJob(params.jobId)
            } finally {
                if (isActive) {
                    workers.remove(params.jobId)
                    jobFinished(params, false)
                }
            }
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        workers.remove(params.jobId)?.cancel()
        return alertsEnabled()
    }
}
