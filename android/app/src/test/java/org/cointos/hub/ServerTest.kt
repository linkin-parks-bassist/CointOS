package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class ServerTest {
    @Test fun caseOnlyEditKeepsTheExistingServerKey() {
        val current = Server.restore("https://NODE.invalid:8443", false)
        val edited = current.edited("https://node.invalid:8443/", true)!!
        assertEquals("https://NODE.invalid:8443", edited.origin)
        assertFalse(edited.byIp)
        assertNotEquals(current.origin, current.edited("https://node.invalid", false)!!.origin)
        assertNotEquals(current.origin, current.edited("https://other.invalid:8443", false)!!.origin)
        assertNull(current.edited("http://node.invalid:8443", false))
        assertTrue(Server.restore(DEFAULT_SERVER, false).edited(DEFAULT_SERVER.uppercase(), true)!!.byIp)
    }

    @Test fun distinctConnectionErrors() {
        assertTrue(HttpFailure(403).connectionHint().contains("different account"))
        assertFalse(HttpFailure(404).connectionHint().contains("404"))
        assertTrue(java.net.UnknownHostException().connectionHint().contains("DNS"))
        assertTrue(java.net.SocketTimeoutException().connectionHint().contains("timed out"))
        assertTrue(javax.net.ssl.SSLHandshakeException("failed").connectionHint().contains("certificate"))
    }

    @Test fun defaultAndCustomRoutes() {
        assertEquals("https://halomit.tail4e6fb2.ts.net/dashboard/chat/agents",
            Server.parse(DEFAULT_SERVER)!!.endpoint("agents").toString())
        val server = Server.parse(" https://node.example:8443/ ")!!
        assertEquals("https://node.example:8443", server.origin)
        for (route in listOf("agents", "messages?to=a%2Fb", "messages", "overview", "metrics"))
            assertEquals("https://node.example:8443/dashboard/chat/$route", server.endpoint(route).toString())
        assertEquals("https://100.93.247.51", Server.parse("https://100.93.247.51:443")!!.origin)
    }

    @Test fun freshOrLegacyPreferencesUseCertificateHostOnlyForKnownServeOrigin() {
        for (saved in listOf(null, "", "invalid", DEFAULT_SERVER.uppercase(),
            "https://$HALOMIT_IP", "https://$HALOMIT_IP:443/")) {
            val server = Server.restore(saved, false)
            assertEquals(DEFAULT_SERVER, server.origin)
            assertEquals("halomit.tail4e6fb2.ts.net", server.endpoint("paired").host)
            assertFalse(server.byIp)
        }
        assertTrue(Server.restore(DEFAULT_SERVER, true).byIp)
        for (other in listOf("https://$HALOMIT_IP:8443", "https://other.example")) {
            val custom = Server.restore(other, true)
            assertEquals(other, custom.origin)
            assertFalse(custom.byIp)
        }
    }

    @Test fun rejectInvalidOrigins() {
        for (input in listOf("", "node", "http://node", "https://", "https://user@node",
            "https://node/dashboard/chat", "https://node?q", "https://node#part",
            "https://node:0", "https://node:65536", "https://node:"))
            assertNull(input, Server.parse(input))
    }
}
