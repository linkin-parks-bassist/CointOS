package org.cointos.hub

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
    @Test fun overlappingFailuresShareOneDeadlineAndOldWorkCannotReopenIt() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        val first = notice.generation
        notice.failed(first, HttpFailure(502))
        advanceTimeBy(15_000)
        notice.failed(first, java.net.SocketTimeoutException())
        advanceTimeBy(4_999)
        runCurrent()
        assertNull(notice.banner)
        advanceTimeBy(1)
        runCurrent()
        assertEquals("Connection down. Retrying…", notice.banner)
        notice.failed(first, HttpFailure(503))
        assertEquals("Connection down. Retrying…", notice.banner)
        notice.connected()
        assertNull(notice.banner)
        notice.failed(first, IOException())
        advanceTimeBy(25_000)
        assertFalse(notice.offline)
        assertNull(notice.banner)
    }

    @Test fun deployInsideGraceCancelsTimerAndNextOutageGetsFullGrace() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.failed(notice.generation, IOException())
        advanceTimeBy(18_000)
        notice.connected()
        notice.failed(notice.generation, HttpFailure(504))
        advanceTimeBy(19_999)
        assertNull(notice.banner)
        notice.connected()
        advanceTimeBy(30_000)
        assertNull(notice.banner)
    }

    @Test fun applicationDenialIsReachableAndSpecific() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.failed(notice.generation, IOException())
        for (error in listOf(HttpFailure(403), HttpFailure(400), org.json.JSONException("private"))) {
            notice.failed(notice.generation, error)
            assertFalse(notice.offline)
            assertNotNull(error.featureHint())
        }
        advanceTimeBy(30_000)
        assertNull(notice.banner)
        assertTrue(HttpFailure(400).featureHint()!!.contains("400"))
    }

    @Test fun cachedReadsDoNotDismissAnOutageAndBadAttachmentsDoNotStartOne() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        notice.failed(notice.generation, AttachmentMismatch("size"))
        assertFalse(notice.offline)
        notice.failed(notice.generation, HttpFailure(503))
        notice.observe(recovery = false) { "cached bytes" }
        advanceTimeBy(20_001)
        assertNotNull(notice.banner)
        notice.observe { "live response" }
        assertNull(notice.banner)
    }

    @Test fun cancelledRequestDoesNotReportConnectionLoss() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        val request = launch { notice.observe { awaitCancellation() } }
        runCurrent()
        request.cancel()
        advanceTimeBy(30_000)
        assertFalse(notice.offline)
        assertNull(notice.banner)
    }

    @Test fun lateRequestFailureAfterStreamRecoveryStaysQuiet() = runTest {
        val notice = ReconnectNotice(backgroundScope)
        val late = launch {
            runCatching { notice.observe { kotlinx.coroutines.delay(25_000); throw IOException() } }
        }
        runCurrent()
        notice.failed(notice.generation, HttpFailure(502))
        advanceTimeBy(20_001)
        assertNotNull(notice.banner)
        notice.connected()
        advanceTimeBy(30_000)
        assertTrue(late.isCompleted)
        assertFalse(notice.offline)
        assertNull(notice.banner)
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
        val hub = Hub(server, backgroundScope, rosterSource = { if (online) emptyList() else throw IOException() },
            summarySource = { if (online) Overview(emptyMap(), emptyList()) else throw IOException() }, liveSource = live)
        hub.selected = Agent("a", null, "Ann", "ready", false)
        val job = backgroundScope.launch { hub.follow("a", server) }
        try {
            runCurrent()
            assertEquals(1, attempts)
            assertNull(hub.threadError)
            assertNull(hub.connection.banner)
            online = true
            advanceTimeBy(500)
            runCurrent()
            assertEquals(2, attempts)
            assertNull(hub.threadError)
            assertNull(hub.connection.banner)
            advanceTimeBy(RECONNECT_BANNER_DELAY_MS * 2)
            runCurrent()
            assertNull(hub.connection.banner)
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
        val hub = Hub(server, backgroundScope, rosterSource = { if (online) emptyList() else throw IOException() },
            summarySource = { if (online) Overview(emptyMap(), emptyList()) else throw IOException() }, liveSource = live)
        hub.selected = Agent("a", null, "Ann", "ready", false)
        val job = backgroundScope.launch { hub.follow("a", server) }
        try {
            runCurrent()
            assertNull(hub.threadError)
            assertNull(hub.connection.banner)
            advanceTimeBy(RECONNECT_BANNER_DELAY_MS - 1)
            runCurrent()
            assertTrue("retries should keep running during the outage", attempts > 1)
            assertNull(hub.connection.banner)
            advanceTimeBy(1)
            runCurrent()
            assertEquals("Connection down. Retrying…", hub.connection.banner)
            online = true
            advanceTimeBy(5000)
            runCurrent()
            assertNull(hub.threadError)
            assertNull(hub.connection.banner)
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
            assertNull(hub.connection.banner)
        } finally {
            job.cancel()
            hub.close()
        }
    }

}
