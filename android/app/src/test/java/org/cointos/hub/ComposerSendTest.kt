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

    private val original = Message("event-1", "a", "user", "First\nquestion", 0, false)

    @Test fun attachReplaceAndCancelLeaveDraftUntouched() = exercise {
        drafts["a"] = "  half\ntyped "
        attachReply("a", original)
        assertEquals(ReplyReference("event-1", "a", "First question"), replies["a"])
        assertEquals("  half\ntyped ", drafts["a"])
        assertNull(replies["b"])
        attachReply("a", original.copy(id = "other"))
        assertEquals("other", replies["a"]?.id)
        cancelReply("a")
        assertNull(replies["a"])
        assertEquals("  half\ntyped ", drafts["a"])
    }

    @Test fun sendSnapshotsReferenceSeparatelyFromText() = exercise {
        attachReply("a", original)
        drafts["a"] = "Yes"
        val sent = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }) { sent.complete(it); it.id }
        assertNull(replies["a"])
        attachReply("a", original.copy(id = "next"))
        settle()
        assertEquals("next", replies["a"]?.id)
        val payload = sent.await().payload()
        assertEquals("event-1", payload.getString("reply_to"))
        assertEquals("Yes", payload.getString("text"))
    }

    @Test fun retryPreviousPreservesBothReplyTargets() = exercise {
        attachReply("a", original)
        drafts["a"] = "First"
        val sent = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }) { sent.complete(it); throw IOException() }
        attachReply("a", original.copy(id = "next"))
        settle()
        assertEquals("next", replies["a"]?.id)
        assertEquals(original.reference(), failedDrafts["a"]?.reply)
        val retry = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }, retryPrevious = true) { retry.complete(it); it.id }
        settle()
        assertEquals(sent.await(), retry.await())
        assertEquals("next", replies["a"]?.id)
    }

    @Test fun cancelAfterFailureRequiresNewSendId() = exercise {
        attachReply("a", original)
        drafts["a"] = "Yes"
        val sent = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }) { sent.complete(it); throw IOException() }
        settle()
        assertEquals(original.reference(), replies["a"])
        assertTrue(retrying("a"))
        cancelReply("a")
        assertFalse(retrying("a"))
        val next = CompletableDeferred<Submission>()
        send("a", { error("unexpected file") }) { next.complete(it); it.id }
        settle()
        assertNotEquals(sent.await().id, next.await().id)
        assertFalse(next.await().payload().has("reply_to"))
    }
}
