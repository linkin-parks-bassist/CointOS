package org.cointos.hub

import android.Manifest
import android.app.Notification
import android.app.NotificationManager
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Intent
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], manifest = Config.NONE)
class MessageJobTest {
    @Test fun scheduledChecksOnlyPostDismissibleMessages() = runBlocking {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        val scheduler = app.getSystemService(JobScheduler::class.java)!!
        val manager = app.getSystemService(NotificationManager::class.java)!!
        app.preferences.edit().putLong(ENABLED_AT, 1234).commit()
        app.syncAlerts()
        RestoreAlerts().onReceive(app, Intent(Intent.ACTION_MY_PACKAGE_REPLACED))
        val job = scheduler.allPendingJobs.single()
        assertEquals(1203, job.id)
        assertEquals(ComponentName(app, MessageJob::class.java), job.service)
        assertTrue(job.isPeriodic && job.isPersisted)
        assertEquals(900000L, job.intervalMillis)
        assertNull(shadowOf(app).nextStartedService)
        assertTrue(manager.activeNotifications.isEmpty())

        app.checkInbox { after, enabled ->
            assertEquals(0L, after)
            assertEquals(1234L, enabled)
            JSONObject("""{"cursor":7,"messages":[]}""")
        }
        assertTrue(manager.activeNotifications.isEmpty())
        app.checkInbox { after, _ ->
            assertEquals(7L, after)
            JSONObject("""{"cursor":8,"messages":[
                {"seq":8,"agent":"a","name":"Alice","text":"Ready","at":2}
            ]}""")
        }
        val alert = manager.activeNotifications.single().notification
        assertEquals(Notification.CATEGORY_MESSAGE, alert.category)
        assertEquals("Ready", alert.extras.getString(Notification.EXTRA_TEXT))
        assertEquals(OPEN_CHAT, shadowOf(alert.contentIntent).savedIntent.action)
        assertEquals(0, alert.flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE))
        assertTrue(alert.flags and Notification.FLAG_AUTO_CANCEL != 0)
        assertNull(shadowOf(app).nextStartedService)

        app.preferences.edit().remove(ENABLED_AT).commit()
        app.syncAlerts()
        assertNull(scheduler.getPendingJob(1203))
        assertTrue(manager.activeNotifications.isEmpty())
    }
}
