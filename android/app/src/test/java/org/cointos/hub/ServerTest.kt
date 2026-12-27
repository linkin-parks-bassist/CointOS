package org.cointos.hub

import org.junit.Assert.*
import org.junit.Test

class ServerTest {
    @Test fun distinctConnectionErrors() {
        assertTrue(HttpFailure(403).connectionHint().contains("different account"))
        assertTrue(HttpFailure(404).connectionHint().contains("HTTP 404"))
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
        assertEquals("https://100.93.247.50", Server.parse("https://100.93.247.50:443")!!.origin)
    }

    @Test fun rejectInvalidOrigins() {
        for (input in listOf("", "node", "http://node", "https://", "https://user@node",
            "https://node/dashboard/chat", "https://node?q", "https://node#part",
            "https://node:0", "https://node:65536", "https://node:"))
            assertNull(input, Server.parse(input))
    }
}
