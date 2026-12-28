package org.cointos.hub

import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test

class TranscriptTest {
    @Test fun oversizedRowsSplitIntoLabelledChunks() {
        val data = JSONArray("""[{"label":"user","text":"hi"},{"label":"thought","text":"${"x".repeat(7500)}"}]""")
        assertEquals(listOf("user" to "hi", "thought" to "x".repeat(3000),
            "thought" to "x".repeat(3000), "thought" to "x".repeat(1500)), parseTranscriptRows(data))
    }
}
