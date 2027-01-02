package org.cointos.hub

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.util.Log
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.core.content.edit
import org.json.JSONObject

internal const val ALARM_CHANNEL_ID = "emergency_alarm_v2"
internal const val ALARM_NOTIFICATION_ID = 9110
internal const val ACTION_ALARM_DISMISSED = "org.cointos.hub.EMERGENCY_ALARM_DISMISSED"
internal const val EXTRA_ALARM_ORIGIN = "alarm.origin"
internal const val EXTRA_ALARM_AGENT = "alarm.agent"
internal const val EXTRA_ALARM_NAME = "alarm.name"
internal const val EXTRA_ALARM_TITLE = "alarm.title"
internal const val EXTRA_ALARM_MESSAGE = "alarm.message"
internal const val EXTRA_ALARM_SEQ = "alarm.seq"
private const val PREF_LAST_ALARM_SEQ = "alarm.lastSeq"

private fun alarmSoundUri(): Uri? =
    RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
        ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
        ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)

internal fun ensureEmergencyAlarmChannel(nm: NotificationManager) {
    if (nm.getNotificationChannel(ALARM_CHANNEL_ID) != null) return
    val attrs = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_ALARM)
        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
        .build()
    val channel = NotificationChannel(ALARM_CHANNEL_ID, "Emergency alarms", NotificationManager.IMPORTANCE_HIGH).apply {
        description = "Full-screen looping alarms raised by CointOS agents for genuine emergencies."
        setSound(alarmSoundUri(), attrs)
        enableVibration(true)
        vibrationPattern = longArrayOf(0, 700, 300, 700, 300)
        lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        setBypassDnd(true)
    }
    nm.createNotificationChannel(channel)
}

internal data class AlarmStatusReport(val seq: Long, val status: String, val error: String? = null)

internal fun sendAlarmStatusBlocking(server: Server?, report: AlarmStatusReport) {
    if (server == null || report.seq <= 0L) return
    runCatching {
        val body = JSONObject().put("seq", report.seq).put("status", report.status)
        if (!report.error.isNullOrBlank()) body.put("error", report.error.take(300))
        server.request("alarm_status", body)
    }.onFailure { Log.w("HubAlarm", "Failed to report alarm_status=${report.status} for seq=${report.seq}", it) }
}

private fun reportAlarmStatus(
    server: Server?,
    report: AlarmStatusReport,
    collector: MutableList<AlarmStatusReport>?,
) {
    if (collector != null) {
        collector.add(report)
        return
    }
    if (server == null || report.seq <= 0L) return
    Thread { sendAlarmStatusBlocking(server, report) }.start()
}

// Post directly via NotificationManager with FLAG_INSISTENT + USAGE_ALARM channel +
// setFullScreenIntent so alarms fire reliably from background JobService on Android 12–16
// (targetSdk 36) without hitting ForegroundServiceStartNotAllowedException.
internal fun startEmergencyAlarm(
    context: Context,
    origin: String,
    alert: Alert,
    server: Server? = null,
    statusCollector: MutableList<AlarmStatusReport>? = null,
): Boolean {
    val prefs = context.preferences
    val lastSeq = prefs.getLong(PREF_LAST_ALARM_SEQ, 0L)
    if (alert.seq <= lastSeq) return false
    prefs.edit { putLong(PREF_LAST_ALARM_SEQ, alert.seq) }

    val nm = context.getSystemService(NotificationManager::class.java)
    if (nm == null || !nm.areNotificationsEnabled()) {
        reportAlarmStatus(server, AlarmStatusReport(alert.seq, "failed", "Notifications disabled on device"), statusCollector)
        return false
    }
    return try {
        ensureEmergencyAlarmChannel(nm)
        val title = alert.alarmTitle ?: "Emergency Alarm"
        val name = alert.name.ifBlank { alert.agent.ifBlank { "CointOS" } }
        val fullScreenIntent = Intent(context, EmergencyAlarmActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            putExtra(EXTRA_ALARM_ORIGIN, origin)
            putExtra(EXTRA_ALARM_AGENT, alert.agent)
            putExtra(EXTRA_ALARM_NAME, name)
            putExtra(EXTRA_ALARM_TITLE, title)
            putExtra(EXTRA_ALARM_MESSAGE, alert.text)
            putExtra(EXTRA_ALARM_SEQ, alert.seq)
        }
        val fullScreenPi = PendingIntent.getActivity(
            context, ALARM_NOTIFICATION_ID, fullScreenIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val dismissPi = PendingIntent.getBroadcast(
            context, ALARM_NOTIFICATION_ID + 1,
            Intent(context, DismissAlarmReceiver::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = NotificationCompat.Builder(context, ALARM_CHANNEL_ID)
            .setSmallIcon(R.drawable.mark)
            .setContentTitle("$title — $name")
            .setContentText(alert.text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(alert.text))
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOngoing(true)
            .setAutoCancel(false)
            .setFullScreenIntent(fullScreenPi, true)
            .setContentIntent(fullScreenPi)
            .addAction(0, "Dismiss Alarm", dismissPi)
            .build()
        notification.flags = notification.flags or Notification.FLAG_INSISTENT or Notification.FLAG_NO_CLEAR
        nm.notify(ALARM_NOTIFICATION_ID, notification)

        // Briefly wake the CPU if the screen is off so the full-screen intent displays immediately.
        runCatching {
            val pm = context.getSystemService(PowerManager::class.java)
            if (pm != null && !pm.isInteractive) {
                @Suppress("DEPRECATION")
                pm.newWakeLock(
                    PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                    "CointOS:EmergencyAlarmWake",
                ).acquire(5000L)
            }
        }
        // If the app is already in the foreground, launch the full-screen alert immediately too.
        runCatching { context.startActivity(fullScreenIntent) }
        reportAlarmStatus(server, AlarmStatusReport(alert.seq, "fired"), statusCollector)
        true
    } catch (e: Exception) {
        Log.e("HubAlarm", "Failed to fire emergency alarm seq=${alert.seq}", e)
        reportAlarmStatus(server, AlarmStatusReport(alert.seq, "failed", "${e.javaClass.simpleName}: ${e.message}"), statusCollector)
        false
    }
}

internal fun dismissEmergencyAlarm(context: Context) {
    context.getSystemService(NotificationManager::class.java)?.cancel(ALARM_NOTIFICATION_ID)
    context.sendBroadcast(Intent(ACTION_ALARM_DISMISSED).setPackage(context.packageName))
}

class DismissAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        dismissEmergencyAlarm(context)
    }
}

class EmergencyAlarmActivity : ComponentActivity() {
    private var player: MediaPlayer? = null
    private val dismissedReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            stopPlayer()
            finish()
        }
    }

    override fun onCreate(savedInstanceState: android.os.Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
            getSystemService(KeyguardManager::class.java)?.requestDismissKeyguard(this, null)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON or
                    WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD,
            )
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        ContextCompat.registerReceiver(
            this, dismissedReceiver, IntentFilter(ACTION_ALARM_DISMISSED), ContextCompat.RECEIVER_NOT_EXPORTED,
        )
        startForegroundSiren()
        renderAlarm(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        startForegroundSiren()
        renderAlarm(intent)
    }

    override fun onDestroy() {
        stopPlayer()
        runCatching { unregisterReceiver(dismissedReceiver) }
        super.onDestroy()
    }

    private fun startForegroundSiren() {
        if (player?.isPlaying == true) return
        val uri = alarmSoundUri() ?: return
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()
        runCatching {
            player = MediaPlayer().apply {
                setAudioAttributes(attrs)
                setDataSource(this@EmergencyAlarmActivity, uri)
                isLooping = true
                prepare()
                start()
            }
        }
    }

    private fun stopPlayer() {
        player?.let { p ->
            runCatching { if (p.isPlaying) p.stop() }
            runCatching { p.release() }
        }
        player = null
    }

    private fun renderAlarm(intent: Intent?) {
        val origin = intent?.getStringExtra(EXTRA_ALARM_ORIGIN) ?: ""
        val agent = intent?.getStringExtra(EXTRA_ALARM_AGENT) ?: ""
        val name = intent?.getStringExtra(EXTRA_ALARM_NAME) ?: agent.ifBlank { "CointOS" }
        val title = intent?.getStringExtra(EXTRA_ALARM_TITLE) ?: "Emergency Alarm"
        val message = intent?.getStringExtra(EXTRA_ALARM_MESSAGE) ?: "Emergency alert from CointOS"
        setContent {
            EmergencyAlarmScreen(
                title = title,
                sender = name,
                message = message,
                onDismiss = {
                    stopPlayer()
                    dismissEmergencyAlarm(this)
                    finish()
                },
                onOpenChat = {
                    stopPlayer()
                    dismissEmergencyAlarm(this)
                    if (origin.isNotBlank() && agent.isNotBlank()) {
                        val link = Uri.Builder().scheme("hub").authority("chat")
                            .appendPath(origin).appendPath(agent).build()
                        startActivity(Intent(this, MainActivity::class.java).setAction(OPEN_CHAT).setData(link)
                            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP))
                    }
                    finish()
                },
            )
        }
    }
}

@Composable
private fun EmergencyAlarmScreen(
    title: String,
    sender: String,
    message: String,
    onDismiss: () -> Unit,
    onOpenChat: () -> Unit,
) {
    val crimson = Color(0xFFB71C1C)
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(crimson)
            .padding(horizontal = 28.dp, vertical = 48.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.SpaceBetween,
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(
                text = "COINTOS EMERGENCY",
                color = Color(0xFFFFCDD2),
                fontSize = 14.sp,
                fontWeight = FontWeight.Bold,
                letterSpacing = 2.sp,
            )
            Spacer(Modifier.height(12.dp))
            Text(
                text = title,
                color = Color.White,
                fontSize = 32.sp,
                fontWeight = FontWeight.ExtraBold,
                textAlign = TextAlign.Center,
            )
            Spacer(Modifier.height(8.dp))
            Text(
                text = "From $sender",
                color = Color(0xFFFFEBEE),
                fontSize = 18.sp,
                fontWeight = FontWeight.Medium,
            )
        }

        Column(
            modifier = Modifier
                .weight(1f)
                .padding(vertical = 24.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Text(
                text = message,
                color = Color.White,
                fontSize = 22.sp,
                lineHeight = 30.sp,
                textAlign = TextAlign.Center,
            )
        }

        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Button(
                onClick = onDismiss,
                modifier = Modifier.fillMaxWidth().height(64.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Color.White, contentColor = crimson),
            ) {
                Text("DISMISS ALARM", fontSize = 20.sp, fontWeight = FontWeight.ExtraBold)
            }
            OutlinedButton(
                onClick = onOpenChat,
                modifier = Modifier.fillMaxWidth().height(52.dp),
                colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White),
            ) {
                Text("Dismiss & Open Chat", fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
            }
        }
    }
}
