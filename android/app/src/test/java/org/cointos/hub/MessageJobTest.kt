package org.cointos.hub

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import androidx.core.app.NotificationCompat.MessagingStyle
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Intent
import android.graphics.drawable.Icon
import android.net.ConnectivityManager
import android.os.PowerManager
import android.os.SystemClock
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.IOException

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], manifest = Config.NONE)
class MessageJobTest {
    @Test fun screenOffJobsRearmOneIdleWakeupUntilOptOut() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        shadowOf(app.getSystemService(PowerManager::class.java)!!).turnScreenOn(false)
        val scheduler = app.getSystemService(JobScheduler::class.java)!!
        val alarms = shadowOf(app.getSystemService(AlarmManager::class.java)!!)
        app.preferences.edit().putLong(ENABLED_AT, 1234).commit()
        app.syncAlerts()
        val next = scheduler.getPendingJob(1204)!!
        assertEquals(30_000L, next.minLatencyMillis)
        assertEquals(45_000L, next.maxExecutionDelayMillis)
        val first = alarms.scheduledAlarms.single()
        assertEquals(AlarmManager.ELAPSED_REALTIME_WAKEUP, first.getType())
        assertTrue(first.isAllowWhileIdle)
        assertEquals(SystemClock.elapsedRealtime() + 60_000L, first.triggerAtMs)
        SystemClock.sleep(1000L)
        app.runInboxJob(1204) { _, _ -> throw IOException("network changed") }
        assertEquals(first.triggerAtMs + 1000L, alarms.scheduledAlarms.single().triggerAtMs)
        shadowOf(app.getSystemService(PowerManager::class.java)!!).setIsDeviceIdleMode(true)
        val receiver = InboxAlarm()
        shadowOf(scheduler).failExpeditedJob(true)
        receiver.onReceive(app, Intent())
        assertNull(scheduler.getPendingJob(1206))
        assertNotNull(scheduler.getPendingJob(1205))
        assertEquals(SystemClock.elapsedRealtime() + 540_000L, alarms.scheduledAlarms.single().triggerAtMs)
        shadowOf(scheduler).failExpeditedJob(false)
        receiver.onReceive(app, Intent())
        val idle = scheduler.getPendingJob(1206)!!
        assertTrue(idle.isExpedited)
        assertNotNull(idle.requiredNetwork)
        receiver.onReceive(app, Intent())
        assertSame(idle, scheduler.getPendingJob(1206))
        app.preferences.edit().remove(ENABLED_AT).commit()
        app.syncAlerts()
        InboxAlarm().onReceive(app, Intent())
        assertTrue(alarms.scheduledAlarms.isEmpty())
        assertTrue(scheduler.allPendingJobs.isEmpty())
    }

    @Test @Config(sdk = [30]) fun olderAndroidUsesRegularChecksOnly() {
        val app = RuntimeEnvironment.getApplication()
        app.preferences.edit().putLong(ENABLED_AT, 1234).commit()
        app.syncAlerts()
        InboxAlarm().onReceive(app, Intent())
        val jobs = app.getSystemService(JobScheduler::class.java)!!.allPendingJobs
        assertEquals(setOf(1203, 1204), jobs.map { it.id }.toSet())
        assertTrue(shadowOf(app.getSystemService(AlarmManager::class.java)!!).scheduledAlarms.isEmpty())
    }

    @Test fun upgradesDefaultChannelAndAlertsPerConversationAcrossPolls() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        val manager = app.getSystemService(NotificationManager::class.java)!!
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        app.preferences.edit().putLong(ENABLED_AT, 1234).putString("server", "https://fixture.invalid").commit()
        manager.createNotificationChannel(NotificationChannel("direct_messages", "Old", NotificationManager.IMPORTANCE_DEFAULT))
        app.syncAlerts()
        app.checkInbox { _, _ -> JSONObject("""{"cursor":1,"messages":[
            {"seq":1,"agent":"a","name":"alice","text":"First","at":1}]}""") }
        app.checkInbox { _, _ -> JSONObject("""{"cursor":3,"messages":[
            {"seq":2,"agent":"a","name":"alice","text":"Next","at":2},
            {"seq":3,"agent":"b","name":"Bob","text":"Ready","at":3}]}""") }
        val notices = manager.activeNotifications.associate { it.tag to it.notification }
        assertEquals(3, notices.size)
        assertTrue(notices.getValue(null).flags and Notification.FLAG_GROUP_SUMMARY != 0)
        for ((tag, notice) in notices) {
            assertEquals(NotificationManager.IMPORTANCE_HIGH, manager.getNotificationChannel(notice.channelId).importance)
            assertEquals(Notification.GROUP_ALERT_CHILDREN, notice.groupAlertBehavior)
            if (tag == null) continue
            val messages = MessagingStyle.extractMessagingStyleFromNotification(notice)!!.messages
            assertEquals(if (tag == "a") listOf("First", "Next") else listOf("Ready"), messages.map { it.text.toString() })
            assertEquals(if (tag == "a") "Alice" else "Bob", messages.last().person!!.name.toString())
            assertEquals(listOf("https://fixture.invalid", tag), shadowOf(notice.contentIntent).savedIntent.data!!.pathSegments)
        }
    }

    @Test fun senderIconsFollowStableIdsNotDisplayNames() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        app.preferences.edit().putLong(ENABLED_AT, 1234).putString("server", "https://fixture.invalid").commit()
        app.checkInbox { _, _ -> JSONObject("""{"cursor":4,"messages":[
            {"seq":1,"agent":"cointelamateur","name":"Same","text":"One","at":1},
            {"seq":2,"agent":"cointelpersonal","name":"Same","text":"Two","at":2},
            {"seq":3,"agent":"cointelprofessional","name":"Same","text":"Three","at":3},
            {"seq":4,"agent":"other","name":"cointelamateur","text":"Four","at":4}]}""") }
        val notices = app.getSystemService(NotificationManager::class.java)!!.activeNotifications
            .associate { it.tag to it.notification }
        assertNull(notices.getValue(null).getLargeIcon())
        for ((agent, resource) in mapOf("cointelamateur" to R.drawable.coin_amateur,
            "cointelpersonal" to R.drawable.coin_personal, "cointelprofessional" to R.drawable.coin_professional,
            "other" to null)) {
            val notice = notices.getValue(agent)
            val person = MessagingStyle.extractMessagingStyleFromNotification(notice)!!.messages.single().person!!
            assertEquals(agent, person.key)
            val large = notice.getLargeIcon()!!
            if (resource == null) {
                assertEquals(Icon.TYPE_BITMAP, large.type)
                assertEquals(Icon.TYPE_BITMAP, person.icon!!.type)
            } else {
                assertEquals(resource, large.resId)
                assertEquals(resource, person.icon!!.resId)
            }
        }
    }

    @Test fun blockedLegacyChannelStaysBlocked() {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        val manager = app.getSystemService(NotificationManager::class.java)!!
        manager.createNotificationChannel(NotificationChannel("direct_messages", "Old", NotificationManager.IMPORTANCE_NONE))
        app.preferences.edit().putLong(ENABLED_AT, 1234).commit()
        app.syncAlerts()
        assertFalse(app.canNotify())
        assertEquals(1, manager.notificationChannels.size)
    }

    @Test fun offlineDeadlineDefersReadButPermissionLossStopsChecks() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        val scheduler = app.getSystemService(JobScheduler::class.java)!!
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        app.preferences.edit().putLong(ENABLED_AT, 1234).commit()
        app.syncAlerts()
        shadowOf(app.getSystemService(ConnectivityManager::class.java)!!).setActiveNetworkInfo(null)
        app.runInboxJob(1204) { _, _ -> throw AssertionError("Unexpected offline read") }
        scheduler.cancel(1204)
        assertNotNull(scheduler.getPendingJob(1205))
        shadowOf(app).denyPermissions(Manifest.permission.POST_NOTIFICATIONS)
        app.syncAlerts()
        assertTrue(scheduler.allPendingJobs.isEmpty())
        assertTrue(app.getSystemService(NotificationManager::class.java)!!.activeNotifications.isEmpty())
    }

    @Test fun scheduledChecksOnlyPostDismissibleMessages() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        val scheduler = app.getSystemService(JobScheduler::class.java)!!
        val manager = app.getSystemService(NotificationManager::class.java)!!
        app.preferences.edit().putLong(ENABLED_AT, 1234).commit()
        app.syncAlerts()
        RestoreAlerts().onReceive(app, Intent(Intent.ACTION_MY_PACKAGE_REPLACED))
        val job = scheduler.getPendingJob(1203)!!
        assertEquals(1203, job.id)
        assertEquals(ComponentName(app, MessageJob::class.java), job.service)
        assertTrue(job.isPeriodic && job.isPersisted)
        assertEquals(900000L, job.intervalMillis)
        assertNull(shadowOf(app).nextStartedService)
        assertTrue(manager.activeNotifications.isEmpty())

        fun rapid(id: Int) {
            val next = scheduler.allPendingJobs.single { !it.isPeriodic }
            assertEquals(id, next.id)
            assertEquals(job.service, next.service)
            assertNotNull(next.requiredNetwork)
            assertEquals(10_000L, next.minLatencyMillis)
            assertEquals(15_000L, next.maxExecutionDelayMillis)
        }
        rapid(1204)
        app.runInboxJob(1204) { after, enabled ->
            assertEquals(0L, after)
            assertEquals(1234L, enabled)
            JSONObject("""{"cursor":7,"messages":[]}""")
        }
        scheduler.cancel(1204) // Android retires the completed one-shot.
        rapid(1205)
        assertTrue(manager.activeNotifications.isEmpty())
        app.runInboxJob(1205) { after, _ ->
            assertEquals(7L, after)
            throw IOException("offline")
        }
        scheduler.cancel(1205)
        rapid(1204)
        assertTrue(manager.activeNotifications.isEmpty())
        app.runInboxJob(1204) { after, _ ->
            assertEquals(7L, after)
            JSONObject("""{"cursor":8,"messages":[
                {"seq":8,"agent":"a","name":"Alice","text":"Ready","at":2}
            ]}""")
        }
        scheduler.cancel(1204)
        rapid(1205)
        val alert = manager.activeNotifications.single().notification
        assertEquals(NotificationManager.IMPORTANCE_HIGH, manager.getNotificationChannel(alert.channelId).importance)
        assertEquals(Notification.CATEGORY_MESSAGE, alert.category)
        assertEquals("Ready", alert.extras.getString(Notification.EXTRA_TEXT))
        assertEquals(OPEN_CHAT, shadowOf(alert.contentIntent).savedIntent.action)
        assertEquals(0, alert.flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE or Notification.FLAG_NO_CLEAR))
        assertTrue(alert.flags and Notification.FLAG_AUTO_CANCEL != 0)
        assertNull(shadowOf(app).nextStartedService)

        scheduler.cancel(1205)
        app.runInboxJob(1203) { after, _ ->
            assertEquals(8L, after)
            app.markSeen(origin, "a", 9)
            JSONObject("""{"cursor":9,"messages":[
                {"seq":9,"agent":"a","name":"Alice","text":"Seen","at":3}
            ]}""")
        }
        rapid(1204)
        assertTrue(manager.activeNotifications.isEmpty())
        scheduler.cancelAll()
        RestoreAlerts().onReceive(app, Intent(Intent.ACTION_BOOT_COMPLETED))
        rapid(1204)
        assertNotNull(scheduler.getPendingJob(1203))
        app.runInboxJob(1204) { _, _ ->
            app.preferences.edit().remove(ENABLED_AT).commit()
            app.syncAlerts()
            JSONObject("""{"cursor":10,"messages":[]}""")
        }
        assertTrue(scheduler.allPendingJobs.isEmpty())
        assertTrue(manager.activeNotifications.isEmpty())
    }
}
