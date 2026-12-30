package org.cointos.hub

import java.net.SocketTimeoutException
import java.net.UnknownHostException
import org.json.JSONException
import org.junit.Assert.*
import org.junit.Test

class ReviewTest {
    @Test fun foregroundPollRequestsPendingReviews() {
        val pending = pollReviews { route ->
            assertEquals("authenticate", route)
            """[{"id":"b","text":"Check uid"}]"""
        }
        assertEquals(listOf(Review("b", "Check uid")), pending)
        assertTrue(pollReviews { "[]" }.isEmpty())
    }

    @Test fun failuresAreActionableWithoutShowingRawResponse() {
        for ((error, hint) in listOf(HttpFailure(403) to "account", HttpFailure(404) to "controller",
            UnknownHostException() to "DNS", SocketTimeoutException() to "timed out")) {
            val failure = runCatching { pollReviews { throw error } }.exceptionOrNull()!!
            assertTrue(failure.reviewHint().contains(hint))
        }
        val malformed = assertThrows(JSONException::class.java) {
            pollReviews { """[{"text":"private"}]""" }
        }
        assertTrue(malformed.reviewHint().contains("versions"))
        assertFalse(malformed.reviewHint().contains("private"))
    }
}
