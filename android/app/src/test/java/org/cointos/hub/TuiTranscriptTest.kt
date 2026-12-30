package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class TuiTranscriptTest {
    @Test fun serverLabelsMapToTuiKinds() {
        assertEquals(TuiKind.User, tuiKind("user"))
        assertEquals(TuiKind.Assistant, tuiKind("assistant"))
        assertEquals(TuiKind.System, tuiKind("system"))
        assertEquals(TuiKind.System, tuiKind("idle"))
        assertEquals(TuiKind.Thinking, tuiKind("Thinking"))
        assertEquals(TuiKind.Error, tuiKind("error"))
        assertEquals(TuiKind.Text, tuiKind("text"))
        for (detail in listOf("input", "output", "file")) assertEquals(TuiKind.Detail, tuiKind(detail))
        assertEquals(TuiKind.Tool, tuiKind("bash · completed"))
        assertEquals(TuiKind.Tool, tuiKind("some_agent"))
    }
}
