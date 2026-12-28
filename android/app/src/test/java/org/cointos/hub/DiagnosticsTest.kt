package org.cointos.hub

import java.net.UnknownHostException
import java.net.SocketTimeoutException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.json.JSONException

class DiagnosticsTest {
    private val server = Server.parse(DEFAULT_SERVER)!!

    @Test fun checkLabelsDescribeTheStepAndBackupRoute() {
        val test = Diagnosis(server)
        assertEquals("Find the server by name", test.label(Check.DNS))
        assertEquals("Connect to the server", test.label(Check.TCP))
        assertEquals("Connect using the backup address", test.copy(dnsFailed = true).label(Check.TCP))
        assertEquals("Load the agent list", test.label(Check.AGENTS))
        assertFalse(HttpFailure(404).connectionHint().contains("404"))
    }

    private fun simulate(target: Server = server, blocked: Boolean = false, stop: Check? = null,
                         error: Exception = SocketTimeoutException()): Diagnosis = runBlocking {
        val seen = mutableListOf<Check>()
        var result = Diagnosis(target)
        runChecks(result, { result = it }) {
            seen.add(it.step)
            if (blocked && it.step == Check.DNS) throw UnknownHostException()
            if (it.step == stop) throw error
        }
        assertEquals(Check.entries.take(result.step.ordinal + 1), seen)
        result
    }

    @Test fun verifiedFallback() {
        val result = simulate(blocked = true)
        assertTrue(result.useIp)
        assertEquals("Fail", result.status(Check.DNS))
        assertEquals("Pass", result.status(Check.AGENTS))
        assertTrue(result.verdict!!.contains(HALOMIT_IP))
        assertFalse(simulate().useIp)
        assertTrue(simulate(server.withIp(true), blocked = true).useIp)
        for (step in Check.entries.drop(1)) {
            val failed = simulate(blocked = true, stop = step)
            assertFalse(failed.passed)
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
        for ((error, text) in listOf(HttpFailure(403) to "account", HttpFailure(502) to "unavailable",
            SocketTimeoutException() to "timed out", JSONException("bad") to "invalid")) {
            val result = simulate(blocked = true, stop = Check.AGENTS, error = error)
            assertTrue(result.verdict!!.contains(text))
            assertFalse(result.passed)
        }
    }

    @Test fun dualStackPrefersKnownTailnetRouteWithoutDroppingOtherAnswers() {
        val answers = listOf("fd7a:115c:a1e0::1", HALOMIT_IP).map { java.net.InetAddress.getByName(it) }
        val dns = AutomaticDns(object : okhttp3.Dns {
            override fun lookup(hostname: String) = answers
        })
        assertEquals(answers.reversed(), dns.lookup(server.host))
        assertEquals(answers, dns.lookup("other.example"))
    }

    @Test fun automaticFallbackOnlyForDefaultHostWhenDnsFails() {
        val blocked = AutomaticDns(object : okhttp3.Dns {
            override fun lookup(hostname: String): List<java.net.InetAddress> = throw UnknownHostException()
        })
        assertEquals(HALOMIT_IP, blocked.lookup(server.host).single().hostAddress)
        assertTrue(runCatching { blocked.lookup("other.example") }.exceptionOrNull() is UnknownHostException)
        val ok = AutomaticDns(object : okhttp3.Dns {
            override fun lookup(hostname: String) = listOf(java.net.InetAddress.getLoopbackAddress())
        })
        assertTrue(ok.lookup(server.host).single().isLoopbackAddress)
    }
}
