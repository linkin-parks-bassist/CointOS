package org.cointos.hub

import java.io.IOException
import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Test

class ComposerSendTest {
    private fun exercise(block: suspend Hub.() -> Unit) = runBlocking {
        val hub = Hub(Server.restore(null, false), this, rosterSource = { emptyList() },
            summarySource = { throw IOException() })
        try { withTimeout(3000) { hub.block() } } finally { hub.close() }
    }

    private suspend fun Hub.settle() { while (sending["a"] == true) yield() }

    @Test fun sendImmediatelyStartsANewDraft() = exercise {
        drafts["a"] = "Hello"
        send("a", { error("unexpected file") }) { it.id }
        assertTrue(sending["a"] == true)
        assertEquals("", drafts["a"].orEmpty())
    }

    @Test fun acknowledgementCannotEraseEvenAnIdenticalFollowup() = exercise {
        drafts["a"] = "Hello"
        send("a", { error("unexpected file") }) { it.text }
        drafts["a"] = "Hel"
        drafts["a"] = "Hello"
        settle()
        assertEquals("Hello", receipts["a"])
        assertEquals("Hello", drafts["a"])
    }

    @Test fun failedSendRestoresDraftAndRetryId() = exercise {
        drafts["a"] = "Hello"
        val first = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }) { first.complete(it); throw IOException() }
        settle()
        assertEquals("Hello", drafts["a"])
        assertTrue(retrying("a"))
        send("a", { error("unexpected file") }) { it.id }
        settle()
        assertEquals(first.await().id, receipts["a"])
    }

    @Test fun retryOfFailedPreviousSendLeavesNewTypingAlone() = exercise {
        drafts["a"] = "Go"
        val first = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }) { first.complete(it); throw IOException() }
        drafts["a"] = "Hel"
        settle()
        assertEquals("Hel", drafts["a"])
        assertEquals("Go", failedDrafts["a"]?.text)
        send("a", { error("unexpected file") }, retryPrevious = true) { it.id }
        drafts["a"] = "Hello"
        settle()
        assertEquals(first.await().id, receipts["a"])
        assertEquals("Hello", drafts["a"])
        assertNull(failedDrafts["a"])
    }
}
