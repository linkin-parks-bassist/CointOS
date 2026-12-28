package org.cointos.hub

import java.net.SocketTimeoutException
import java.net.UnknownHostException
import org.json.JSONException
import org.junit.Assert.*
import org.junit.Test

class ReviewTest {
    @Test fun foregroundPollRequestsPendingAndReceiptsTogether() {
        val (pending, receipts) = pollReviews { route ->
            assertEquals("authenticate?receipts=1", route)
            """{"pending":[{"id":"b","text":"Check uid"}],"receipts":{"a":"Denied by owner"}}"""
        }
        assertEquals(listOf(Review("b", "Check uid")), pending)
        assertEquals("Denied by owner", receipts.getString("a"))
        assertTrue(pollReviews { """{"pending":[],"receipts":{}}""" }.first.isEmpty())
    }

    @Test fun failuresAreActionableWithoutShowingRawResponse() {
        for ((error, hint) in listOf(HttpFailure(403) to "account", HttpFailure(404) to "controller",
            UnknownHostException() to "DNS", SocketTimeoutException() to "timed out")) {
            val failure = runCatching { pollReviews { throw error } }.exceptionOrNull()!!
            assertTrue(failure.reviewHint().contains(hint))
        }
        val malformed = assertThrows(JSONException::class.java) {
            pollReviews { """{"pending":[{"text":"private"}],"receipts":{}}""" }
        }
        assertTrue(malformed.reviewHint().contains("versions"))
        assertFalse(malformed.reviewHint().contains("private"))
    }
}
