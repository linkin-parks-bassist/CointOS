package org.cointos.hub

import java.io.File
import java.io.IOException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.*
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ReconnectNoticeTest {
    @Test fun briefDisconnectNeverShowsBanner() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.disconnect("Reconnecting…")
        assertEquals("Reconnecting…", notice.error)
        advanceTimeBy(RECONNECT_BANNER_DELAY_MS - 1)
        runCurrent()
        assertNull(notice.banner)
        notice.reset()
        advanceTimeBy(RECONNECT_BANNER_DELAY_MS)
        runCurrent()
        assertNull(notice.error)
        assertNull(notice.banner)
    }

    @Test fun persistentOutageShowsBannerAfterDelay() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.disconnect("Reconnecting…")
        advanceTimeBy(RECONNECT_BANNER_DELAY_MS - 1)
        runCurrent()
        assertNull(notice.banner)
        advanceTimeBy(1)
        runCurrent()
        assertEquals("Reconnecting…", notice.banner)
    }

    @Test fun repeatedFailuresUpdateTheBannerWithoutRestartingTheTimer() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.disconnect("DNS lookup failed.")
        advanceTimeBy(2000)
        runCurrent()
        notice.disconnect("Connection timed out.")
        advanceTimeBy(999)
        runCurrent()
        assertNull(notice.banner)
        advanceTimeBy(1)
        runCurrent()
        assertEquals("Connection timed out.", notice.banner)
        notice.disconnect("Check the server URL.")
        assertEquals("Check the server URL.", notice.banner)
    }

    @Test fun goneConversationShowsImmediatelyAndRecoveryClears() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.unavailable("This conversation is no longer available.")
        assertEquals("This conversation is no longer available.", notice.error)
        assertEquals("This conversation is no longer available.", notice.banner)
        notice.reset()
        assertNull(notice.error)
        assertNull(notice.banner)
    }

    @Test fun resetCancelsAPendingBanner() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.disconnect("Reconnecting…")
        advanceTimeBy(2000)
        runCurrent()
        notice.reset()
        advanceTimeBy(RECONNECT_BANNER_DELAY_MS)
        runCurrent()
        assertNull(notice.error)
        assertNull(notice.banner)
        notice.disconnect("Reconnecting…")
        advanceTimeBy(RECONNECT_BANNER_DELAY_MS)
        runCurrent()
        assertEquals("Reconnecting…", notice.banner)
    }

    @Test fun momentaryStreamFailureReconnectsWithoutFlashingBanner() = runTest {
        val server = Server.restore(null, false)
        var attempts = 0
        var online = false
        val live: (Server, String) -> Flow<ChatFrame> = { _, _ ->
            flow {
                attempts++
                if (!online) throw IOException("drop")
                emit(ChatFrame(true, emptyList()))
                awaitCancellation()
            }
        }
        val hub = Hub(server, backgroundScope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) }, liveSource = live)
        hub.selected = Agent("a", null, "Ann", "ready", false)
        val job = backgroundScope.launch { hub.follow("a", server) }
        try {
            runCurrent()
            assertEquals(1, attempts)
            assertEquals("Reconnecting… Check the server URL and Tailscale connection.", hub.threadError)
            assertNull(hub.threadBanner)
            online = true
            advanceTimeBy(500)
            runCurrent()
            assertEquals(2, attempts)
            assertNull(hub.threadError)
            assertNull(hub.threadBanner)
            advanceTimeBy(RECONNECT_BANNER_DELAY_MS * 2)
            runCurrent()
            assertNull(hub.threadBanner)
        } finally {
            job.cancel()
            hub.close()
        }
    }

    @Test fun ongoingOutageShowsBannerAndRecoveryClearsIt() = runTest {
        val server = Server.restore(null, false)
        var attempts = 0
        var online = false
        val live: (Server, String) -> Flow<ChatFrame> = { _, _ ->
            flow {
                attempts++
                if (!online) throw IOException("drop")
                emit(ChatFrame(true, listOf(Message("m1", "a", "user", "hello", 1, false))))
                awaitCancellation()
            }
        }
        val hub = Hub(server, backgroundScope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) }, liveSource = live)
        hub.selected = Agent("a", null, "Ann", "ready", false)
        val job = backgroundScope.launch { hub.follow("a", server) }
        try {
            runCurrent()
            assertNotNull(hub.threadError)
            assertNull(hub.threadBanner)
            advanceTimeBy(RECONNECT_BANNER_DELAY_MS - 1)
            runCurrent()
            assertTrue("retries should keep running during the outage", attempts > 1)
            assertNull(hub.threadBanner)
            advanceTimeBy(1)
            runCurrent()
            assertEquals("Reconnecting… Check the server URL and Tailscale connection.", hub.threadBanner)
            online = true
            advanceTimeBy(5000)
            runCurrent()
            assertNull(hub.threadError)
            assertNull(hub.threadBanner)
            assertEquals(listOf("m1"), hub.messages.map { it.id })
        } finally {
            job.cancel()
            hub.close()
        }
    }

    @Test fun missingConversationStillWarnsImmediately() = runTest {
        val server = Server.restore(null, false)
        val live: (Server, String) -> Flow<ChatFrame> = { _, _ ->
            flow { throw HttpFailure(404) }
        }
        val hub = Hub(server, backgroundScope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) }, liveSource = live)
        hub.selected = Agent("a", null, "Ann", "ready", false)
        val job = backgroundScope.launch { hub.follow("a", server) }
        try {
            runCurrent()
            assertEquals("This conversation is no longer available.", hub.threadError)
            assertEquals("This conversation is no longer available.", hub.threadBanner)
        } finally {
            job.cancel()
            hub.close()
        }
    }

    @Test fun chatBannerUsesTheDebouncedNotice() {
        val source = File("src/main/java/org/cointos/hub/Conversation.kt").readText()
        val chat = source.substringAfter("fun Conversation(").substringBefore("// Chat SSE")
        assertTrue(chat.contains("val banner = hub.threadBanner"))
        assertTrue(chat.contains("Notice(\"Messages may be stale. \$banner\""))
        assertTrue(chat.contains("val error = hub.threadError"))
        assertTrue(chat.contains("\"Couldn’t load messages\", error"))
    }
}
