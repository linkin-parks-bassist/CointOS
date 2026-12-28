package org.cointos.hub

import java.io.File
import org.junit.Assert.*
import org.junit.Test

class ReplySwipeTest {
    @Test fun quotingPrefixesEveryLineAndClipsLongMessages() {
        assertEquals("> hello", replyQuote("  hello  "))
        assertEquals("> one\n> two", replyQuote("one\ntwo"))
        val long = replyQuote("x".repeat(300))
        assertTrue(long.startsWith("> xxx"))
        assertTrue(long.endsWith("…"))
        assertTrue(long.length <= 205)
    }

    @Test fun quotingAnEmptyMessageChangesNothing() {
        assertEquals("", replyQuote("   \n "))
        assertEquals("keep", replyInto("keep", ""))
    }

    @Test fun theQuoteGoesAboveWhateverIsAlreadyTyped() {
        assertEquals("> hi\n", replyInto("", "> hi"))
        assertEquals("> hi\n> there\n", replyInto("   ", "> hi\n> there"))
        assertEquals("> hi\nanswering now", replyInto("answering now", "> hi"))
    }

    @Test fun bubblesClaimRightwardDragsAndThePageYieldsThem() {
        val page = File("src/main/java/org/cointos/hub/AgentPage.kt").readText()
        assertTrue(page.contains("absorbVertical = true, yieldRight = true"))
        val bubble = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
            .substringAfter("private fun Bubble(").substringBefore("internal fun Composer(")
        assertTrue(bubble.contains("if (!claimed && dx > claim && dx > 2 * abs(dy)) claimed = true"))
        assertTrue(bubble.contains("replyHere()"))
        val swipe = File("src/main/java/org/cointos/hub/SectionSwipe.kt").readText()
        assertTrue(swipe.contains("if (yieldRight && delta.x > 0) return@awaitEachGesture"))
    }
}
