package org.cointos.hub

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SettingsTest {
    private val data = JSONObject().put("chunk_tokens", 32).put("read_chunk_tokens", 256).put("slice_seconds", 2)

    @Test fun orientationSendsUnexpandedSourceAndOriginalRevision() {
        val source = "# Agent\n\n![[how/to/handle/events.md]]\n"
        val body = orientationChange(source, "a".repeat(64)).body
        assertEquals(setOf("action", "revision", "source"), body.keys().asSequence().toSet())
        assertEquals("orientation", body.getString("action"))
        assertEquals(source, body.getString("source"))
        assertEquals("a".repeat(64), body.getString("revision"))
    }

    @Test fun reviewOnlyChangesTheEditedSetting() {
        val (patch, summary) = schedulerEdits(data, "32", "256", "1,5")!!
        assertEquals(setOf("slice_seconds"), patch.keys().asSequence().toSet())
        assertEquals("Seconds per turn: 2 → 1.5", summary)
        assertEquals(0, schedulerEdits(data, "32", "256", "2")!!.first.length())
        assertTrue(schedulerEdits(data, "8", "256", "2")!!.first["chunk_tokens"] is Int)
        for (bad in listOf("NaN", "Infinity", "0", "-1", "")) assertNull(schedulerEdits(data, "1", "1", bad))
        assertNull(schedulerEdits(data, "3.5", "1", "1"))
    }

    @Test fun missingReadingsAreNotZeros() {
        assertEquals("Unavailable", reading(data, "held"))
        assertEquals("80%", reading(data.put("threshold", .8), "threshold"))
        assertEquals("-1 GiB", reading(data.put("headroom_bytes", -1073741824), "headroom_bytes"))
        assertEquals("2 s", reading(data, "slice_seconds"))
    }

    @Test fun versionTenIsOfferedOnceToVersionNine() {
        val manifest = JSONObject().put("versionCode", 10).put("versionName", "0.10")
            .put("size", 11757160).put("sha256", "a".repeat(64)).toString()
        assertNotNull(AppUpdate.newer(manifest, 9))
        assertNull(AppUpdate.newer(manifest, 10))
    }
}
