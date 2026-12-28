package org.cointos.hub

import android.app.*
import android.content.*
import android.util.Log
import kotlinx.coroutines.*

private const val CONNECTION = "message_connection"
private const val ONGOING = 33

// Inbox is a snapshot, not a blocking route. Reuse the shared OkHttp pool
// between checks, drain bursts immediately and back off separately on failure.
internal class InboxCadence {
    private var idle = 1000L
    private var retry = 1000L
    fun next(rows: Int?, foreground: Boolean = false): Long {
        if (rows == null) {
            idle = 1000L
            return retry.also { retry = (retry * 2).coerceAtMost(30_000L) }
        }
        retry = 1000L
        if (rows > 0 || foreground) {
            idle = 1000L
            return if (rows >= 100) 0L else 1000L
        }
        return idle.also { idle = (idle * 2).coerceAtMost(30_000L) }
    }
}

class RestoreAlerts : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        if (context.preferences.getLong(ENABLED_AT, 0) != 0L) context.syncAlerts()
    }
}

class MessageService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var worker: Job? = null
    override fun onBind(intent: Intent?) = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val manager = getSystemService(NotificationManager::class.java)!!
        manager.createNotificationChannel(NotificationChannel(CONNECTION, "Message connection", NotificationManager.IMPORTANCE_MIN)
            .apply { setShowBadge(false) })
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP), PendingIntent.FLAG_IMMUTABLE)
        startForeground(ONGOING, Notification.Builder(this, CONNECTION).setSmallIcon(R.drawable.mark)
            .setContentTitle("CointOS").setContentText("Checking for direct messages")
            .setOngoing(true).setOnlyAlertOnce(true).setContentIntent(open).build())
        // David wants no persistent "checking" notification: detach it from the shade right
        // after startForeground. The service keeps its foreground priority; real DM alerts
        // arrive on their own channel (MessageJob.CHANNEL) and are untouched.
        manager.cancel(ONGOING)
        worker?.cancel()
        if (!alertsEnabled()) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        worker = scope.launch {
            val cadence = InboxCadence()
            while (isActive && alertsEnabled()) {
                val rows = try {
                    checkInbox()
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Log.w("HubInbox", "Retrying live alerts: ${e.connectionHint()}")
                    null
                }
                val process = ActivityManager.RunningAppProcessInfo()
                ActivityManager.getMyMemoryState(process)
                delay(cadence.next(rows, process.importance == ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND))
            }
            if (isActive) stopSelf(startId)
        }
        return START_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }
}
