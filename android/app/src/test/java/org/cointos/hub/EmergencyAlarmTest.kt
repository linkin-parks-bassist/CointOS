package org.cointos.hub

import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf

@RunWith(RobolectricTestRunner::class)
class EmergencyAlarmTest {
    @Test
    fun parseInboxExtractsAlarmFlagAndBypassesSeenFilterForAlarms() {
        val page = JSONObject().put("cursor", 42L).put(
            "messages",
            JSONArray()
                .put(
                    JSONObject()
                        .put("seq", 41L)
                        .put("agent", "cointelamateur")
                        .put("name", "Cointelamateur")
                        .put("text", "Ordinary update")
                        .put("at", 1700000000.0)
                        .put("alarm", 0),
                )
                .put(
                    JSONObject()
                        .put("seq", 42L)
                        .put("agent", "cointelamateur")
                        .put("name", "Cointelamateur")
                        .put("text", "🚨 Power Outage: UPS at 5%")
                        .put("at", 1700000010.0)
                        .put("alarm", 1)
                        .put("alarm_title", "Power Outage"),
                ),
        )
        // Even if chat screen already marked seq=42 seen, alarm=true must survive parseInbox.
        val inbox = parseInbox(page, after = 40L, seen = { 42L })
        val items = inbox.chats.getValue("cointelamateur")
        assertEquals(1, items.size)
        assertTrue(items[0].alarm)
        assertEquals("Power Outage", items[0].alarmTitle)
    }

    @Test
    fun startEmergencyAlarmPostsInsistentFullScreenAlarmNotificationAndDeduplicates() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val nm = context.getSystemService(NotificationManager::class.java)!!
        val alert = Alert(
            seq = 100L, agent = "cointelamateur", name = "Cointelamateur",
            text = "Wake up immediately", time = 1700000000000L,
            alarm = true, alarmTitle = "Urgent Alert",
        )
        assertTrue(startEmergencyAlarm(context, "https://halomit.example", alert))
        val posted = shadowOf(nm).getNotification(ALARM_NOTIFICATION_ID)
        assertNotNull(posted)
        assertNotNull(posted.fullScreenIntent)
        assertTrue((posted.flags and Notification.FLAG_INSISTENT) != 0)
        assertEquals(Notification.CATEGORY_ALARM, posted.category)

        // Same seq must not re-trigger the alarm after dismissal.
        assertFalse(startEmergencyAlarm(context, "https://halomit.example", alert))

        // Dismiss cancels the insistent notification.
        dismissEmergencyAlarm(context)
        assertNull(shadowOf(nm).getNotification(ALARM_NOTIFICATION_ID))
    }
}
