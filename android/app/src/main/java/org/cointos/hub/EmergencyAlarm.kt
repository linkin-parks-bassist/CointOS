package org.cointos.hub

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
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

internal const val ALARM_CHANNEL_ID = "emergency_alarm_v1"
internal const val ALARM_NOTIFICATION_ID = 9110
internal const val ACTION_START_ALARM = "org.cointos.hub.START_EMERGENCY_ALARM"
internal const val ACTION_DISMISS_ALARM = "org.cointos.hub.DISMISS_EMERGENCY_ALARM"
internal const val ACTION_ALARM_DISMISSED = "org.cointos.hub.EMERGENCY_ALARM_DISMISSED"
internal const val EXTRA_ALARM_ORIGIN = "alarm.origin"
internal const val EXTRA_ALARM_AGENT = "alarm.agent"
internal const val EXTRA_ALARM_NAME = "alarm.name"
internal const val EXTRA_ALARM_TITLE = "alarm.title"
internal const val EXTRA_ALARM_MESSAGE = "alarm.message"
internal const val EXTRA_ALARM_SEQ = "alarm.seq"
private const val PREF_LAST_ALARM_SEQ = "alarm.lastSeq"

internal fun startEmergencyAlarm(context: Context, origin: String, alert: Alert): Boolean {
    val prefs = context.preferences
    val lastSeq = prefs.getLong(PREF_LAST_ALARM_SEQ, 0L)
    if (alert.seq <= lastSeq) return false
    prefs.edit { putLong(PREF_LAST_ALARM_SEQ, alert.seq) }
    val intent = Intent(context, EmergencyAlarmService::class.java).apply {
        action = ACTION_START_ALARM
        putExtra(EXTRA_ALARM_ORIGIN, origin)
        putExtra(EXTRA_ALARM_AGENT, alert.agent)
        putExtra(EXTRA_ALARM_NAME, alert.name)
        putExtra(EXTRA_ALARM_TITLE, alert.alarmTitle ?: "Emergency Alarm")
        putExtra(EXTRA_ALARM_MESSAGE, alert.text)
        putExtra(EXTRA_ALARM_SEQ, alert.seq)
    }
    try {
        ContextCompat.startForegroundService(context, intent)
        return true
    } catch (e: Exception) {
        Log.e("HubAlarm", "Failed to start EmergencyAlarmService", e)
        return false
    }
}

internal fun dismissEmergencyAlarm(context: Context) {
    context.startService(Intent(context, EmergencyAlarmService::class.java).setAction(ACTION_DISMISS_ALARM))
    context.sendBroadcast(Intent(ACTION_ALARM_DISMISSED).setPackage(context.packageName))
}

class DismissAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        dismissEmergencyAlarm(context)
    }
}

class EmergencyAlarmService : Service() {
    private var player: MediaPlayer? = null
    private var vibrator: Vibrator? = null
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_DISMISS_ALARM) {
            stopAlarm()
            stopSelf()
            return START_NOT_STICKY
        }
        val origin = intent?.getStringExtra(EXTRA_ALARM_ORIGIN) ?: ""
        val agent = intent?.getStringExtra(EXTRA_ALARM_AGENT) ?: ""
        val name = intent?.getStringExtra(EXTRA_ALARM_NAME) ?: agent.ifBlank { "CointOS" }
        val title = intent?.getStringExtra(EXTRA_ALARM_TITLE) ?: "Emergency Alarm"
        val message = intent?.getStringExtra(EXTRA_ALARM_MESSAGE) ?: "Emergency alert from CointOS"
        val seq = intent?.getLongExtra(EXTRA_ALARM_SEQ, 0L) ?: 0L

        ensureAlarmChannel()
        val fullScreenIntent = Intent(this, EmergencyAlarmActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            putExtra(EXTRA_ALARM_ORIGIN, origin)
            putExtra(EXTRA_ALARM_AGENT, agent)
            putExtra(EXTRA_ALARM_NAME, name)
            putExtra(EXTRA_ALARM_TITLE, title)
            putExtra(EXTRA_ALARM_MESSAGE, message)
            putExtra(EXTRA_ALARM_SEQ, seq)
        }
        val fullScreenPi = PendingIntent.getActivity(
            this, ALARM_NOTIFICATION_ID, fullScreenIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val dismissPi = PendingIntent.getBroadcast(
            this, ALARM_NOTIFICATION_ID + 1,
            Intent(this, DismissAlarmReceiver::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = NotificationCompat.Builder(this, ALARM_CHANNEL_ID)
            .setSmallIcon(R.drawable.mark)
            .setContentTitle("$title — $name")
            .setContentText(message)
            .setStyle(NotificationCompat.BigTextStyle().bigText(message))
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOngoing(true)
            .setAutoCancel(false)
            .setFullScreenIntent(fullScreenPi, true)
            .setContentIntent(fullScreenPi)
            .addAction(0, "Dismiss Alarm", dismissPi)
            .build()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(ALARM_NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
        } else {
            startForeground(ALARM_NOTIFICATION_ID, notification)
        }

        acquireWakeLock()
        startSiren()
        startVibration()
        runCatching { startActivity(fullScreenIntent) }
        return START_REDELIVER_INTENT
    }

    override fun onDestroy() {
        stopAlarm()
        super.onDestroy()
    }

    private fun ensureAlarmChannel() {
        val nm = getSystemService(NotificationManager::class.java) ?: return
        if (nm.getNotificationChannel(ALARM_CHANNEL_ID) != null) return
        val channel = NotificationChannel(ALARM_CHANNEL_ID, "Emergency alarms", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "Full-screen looping alarms raised by CointOS agents for genuine emergencies."
            setSound(null, null) // Siren plays directly on USAGE_ALARM MediaPlayer.
            enableVibration(false)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            setBypassDnd(true)
        }
        nm.createNotificationChannel(channel)
    }

    private fun acquireWakeLock() {
        if (wakeLock?.isHeld == true) return
        val pm = getSystemService(PowerManager::class.java) ?: return
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "CointOS:EmergencyAlarm").apply {
            acquire(10 * 60 * 1000L)
        }
    }

    private fun startSiren() {
        if (player?.isPlaying == true) return
        stopPlayer()
        val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
            ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
            ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
            ?: return
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()
        try {
            player = MediaPlayer().apply {
                setAudioAttributes(attrs)
                setDataSource(this@EmergencyAlarmService, uri)
                isLooping = true
                prepare()
                start()
            }
        } catch (e: Exception) {
            Log.e("HubAlarm", "Failed to start alarm MediaPlayer", e)
            stopPlayer()
        }
    }

    private fun startVibration() {
        val vib = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            getSystemService(VibratorManager::class.java)?.defaultVibrator
        } else {
            @Suppress("DEPRECATION")
            getSystemService(Vibrator::class.java)
        } ?: return
        vibrator = vib
        val pattern = longArrayOf(0, 700, 300, 700, 300)
        runCatching {
            vib.vibrate(VibrationEffect.createWaveform(pattern, 0))
        }
    }

    private fun stopPlayer() {
        player?.let { p ->
            runCatching { if (p.isPlaying) p.stop() }
            runCatching { p.release() }
        }
        player = null
    }

    private fun stopAlarm() {
        stopPlayer()
        vibrator?.let { v -> runCatching { v.cancel() } }
        vibrator = null
        wakeLock?.let { wl -> if (wl.isHeld) runCatching { wl.release() } }
        wakeLock = null
        getSystemService(NotificationManager::class.java)?.cancel(ALARM_NOTIFICATION_ID)
        sendBroadcast(Intent(ACTION_ALARM_DISMISSED).setPackage(packageName))
    }
}

class EmergencyAlarmActivity : ComponentActivity() {
    private val dismissedReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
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
        renderAlarm(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        renderAlarm(intent)
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(dismissedReceiver) }
        super.onDestroy()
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
                    dismissEmergencyAlarm(this)
                    finish()
                },
                onOpenChat = {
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
