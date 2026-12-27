package org.cointos.hub

import java.net.UnknownHostException
import java.net.SocketTimeoutException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.json.JSONException

class DiagnosticsTest {
    private val server = Server.parse(DEFAULT_SERVER)!!

    @Test fun checkLabelsUseTheOriginAboveAndPreserveTheActualRoute() {
        val test = Diagnosis(server, false)
        assertEquals("DNS", test.label(Check.DNS))
        assertEquals("TCP · 443", test.label(Check.TCP))
        assertEquals("TCP · $HALOMIT_IP:443", test.copy(dnsFailed = true).label(Check.TCP))
        assertEquals("GET /dashboard/chat/agents", test.label(Check.AGENTS))
        assertTrue(HttpFailure(404).connectionHint().contains("HTTP 404"))
    }

    private fun simulate(target: Server = server, blocked: Boolean = false, stop: Check? = null,
                         error: Exception = SocketTimeoutException()): Diagnosis = runBlocking {
        val seen = mutableListOf<Check>()
        var result = Diagnosis(target, true)
        runChecks(result, { result = it }) {
            seen.add(it.step)
            if (blocked && it.step == Check.DNS) throw UnknownHostException()
            if (it.step == stop) throw error
        }
        assertEquals(Check.entries.take(result.step.ordinal + 1), seen)
        result
    }

    @Test fun onlyOfferVerifiedFallback() {
        val result = simulate(blocked = true)
        assertTrue(result.offerIp)
        assertEquals("Fail", result.status(Check.DNS))
        assertEquals("Pass", result.status(Check.AGENTS))
        assertTrue(result.verdict!!.contains("Private DNS"))
        assertFalse(simulate().offerIp)
        assertFalse(simulate(server.withIp(true), blocked = true).offerIp)
        for (step in Check.entries.drop(1)) {
            val failed = simulate(blocked = true, stop = step)
            assertFalse(failed.offerIp)
            assertEquals("Fail", failed.status(step))
            if (step < Check.AGENTS) assertEquals("Skipped", failed.status(Check.AGENTS))
        }
    }

    @Test fun scopeIpToOriginalOriginAndKeepHost() {
        val ip = server.withIp(true)
        assertTrue(ip.byIp)
        assertEquals(DEFAULT_SERVER + "/dashboard/chat/agents", ip.endpoint("agents").toString())
        assertEquals(HALOMIT_IP, halomitDns.lookup(ip.host).single().hostAddress)
        assertTrue(runCatching { halomitDns.lookup("other.example") }.isFailure)
        for (url in listOf("https://other.example", "$DEFAULT_SERVER:8443")) {
            val custom = Server.parse(url)!!.withIp(true)
            assertFalse(custom.byIp)
            assertEquals(Check.DNS, simulate(custom, blocked = true).step)
        }
    }

    @Test fun classifyHttpOutcomes() {
        for ((error, text) in listOf(HttpFailure(403) to "account", HttpFailure(502) to "502",
            SocketTimeoutException() to "timed out", JSONException("bad") to "invalid")) {
            val result = simulate(blocked = true, stop = Check.AGENTS, error = error)
            assertTrue(result.verdict!!.contains(text))
            assertFalse(result.offerIp)
        }
    }

    @Test fun autoRunOnceUntilRecovery() {
        val tracker = FailureTracker()
        assertFalse(tracker.failed("overview"))
        assertTrue(tracker.failed("agents"))
        assertFalse(tracker.failed("agents"))
        tracker.success("agents")
        tracker.success("overview")
        assertFalse(tracker.failed("history"))
        tracker.success("metrics")
        assertTrue(tracker.failed("history"))
    }
}
