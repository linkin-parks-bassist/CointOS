package org.cointos.hub

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf

@RunWith(RobolectricTestRunner::class)
class EmergencyAlarmTest {
    @Test
    fun parseInboxExtractsAlarmFlagAndTitle() {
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
        val inbox = parseInbox(page, after = 40L, seen = { 0L })
        val items = inbox.chats.getValue("cointelamateur")
        assertEquals(2, items.size)
        assertFalse(items[0].alarm)
        assertTrue(items[1].alarm)
        assertEquals("Power Outage", items[1].alarmTitle)
    }

    @Test
    fun startEmergencyAlarmDeduplicatesBySeqAndStartsService() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val alert = Alert(
            seq = 100L, agent = "cointelamateur", name = "Cointelamateur",
            text = "Wake up immediately", time = 1700000000000L,
            alarm = true, alarmTitle = "Urgent Alert",
        )
        assertTrue(startEmergencyAlarm(context, "https://halomit.example", alert))
        val started = shadowOf(context as android.app.Application).nextStartedService
        assertEquals(ACTION_START_ALARM, started.action)
        assertEquals("Urgent Alert", started.getStringExtra(EXTRA_ALARM_TITLE))
        assertEquals("Wake up immediately", started.getStringExtra(EXTRA_ALARM_MESSAGE))
        assertEquals(100L, started.getLongExtra(EXTRA_ALARM_SEQ, 0L))

        // Same seq must not re-trigger the alarm after dismissal.
        assertFalse(startEmergencyAlarm(context, "https://halomit.example", alert))

        // Dismiss sends ACTION_DISMISS_ALARM to EmergencyAlarmService.
        dismissEmergencyAlarm(context)
        val dismissed = shadowOf(context).nextStartedService
        assertEquals(ACTION_DISMISS_ALARM, dismissed.action)
    }
}
