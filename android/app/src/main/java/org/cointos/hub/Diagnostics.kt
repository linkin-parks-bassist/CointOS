package org.cointos.hub

import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLSocket
import kotlinx.coroutines.*
import org.json.JSONException

internal enum class Check { DNS, TCP, TLS, AGENTS }

internal data class Diagnosis(val server: Server, val step: Check = Check.DNS,
                              val failure: String? = null, val passed: Boolean = false, val dnsFailed: Boolean = false) {
    val port = server.endpoint("agents").let { if (it.port == -1) it.defaultPort else it.port }
    val useIp get() = server.byIp || (dnsFailed && server.supportsIp)
    val verdict get() = failure ?: when {
        !passed -> null
        dnsFailed -> "Connected via $HALOMIT_IP."
        else -> "Connected."
    }

    fun label(check: Check) = when (check) {
        Check.DNS -> "Find the server by name"
        Check.TCP -> if (useIp) "Connect using the backup address" else "Connect to the server"
        Check.TLS -> "Verify the server certificate"
        Check.AGENTS -> "Load the agent list"
    }

    fun status(check: Check) = when {
        check == Check.DNS && dnsFailed -> "Fail"
        check < step || passed -> "Pass"
        check > step -> if (failure == null) "Waiting" else "Skipped"
        failure != null -> "Fail"
        else -> "Checking…"
    }

    fun explain(e: Exception): String = when (step) {
        Check.DNS -> "DNS cannot resolve ${server.host}. Check the spelling, connect Tailscale and enable MagicDNS."
        Check.TCP -> if (dnsFailed) "DNS failed and $HALOMIT_IP:$port is unreachable. Check that Tailscale is connected on both devices and HTTPS is enabled."
            else "Cannot reach port $port. Check that both devices are online in Tailscale and HTTPS is listening on this port."
        Check.TLS -> "TLS failed. Check the phone clock and use the hostname on the server’s valid HTTPS certificate."
        Check.AGENTS -> when (e) {
            is HttpFailure -> if (e.status == 403)
                "Tailscale account not allowed (403). Verify the account and server URL. If both are correct, check that Tailscale Serve forwards the hostname and login."
                else e.connectionHint()
            is JSONException -> "The server replied with an invalid agent list. Check the URL and app/server versions."
            is SocketTimeoutException -> "The agent list timed out. Check the CointOS service and retry."
            else -> "Couldn’t load the agent list after TLS passed. Check the network and CointOS service, then retry."
        }
    }
}

// Keep the connected socket for the handshake. The final request exercises the real app client and parser.
internal suspend fun diagnose(start: Diagnosis, update: (Diagnosis) -> Unit) {
    val host = start.server.host.removeSurrounding("[", "]")
    var addresses = emptyArray<InetAddress>()
    var connected: Socket? = null
    try {
        runChecks(start, update) { current ->
            when (current.step) {
                Check.DNS -> addresses = InetAddress.getAllByName(host)
                Check.TCP -> {
                    if (current.useIp) addresses = halomitDns.lookup(host).toTypedArray()
                    for ((i, address) in addresses.withIndex()) {
                        currentCoroutineContext().ensureActive()
                        val socket = Socket()
                        try {
                            socket.connect(InetSocketAddress(address, start.port), (8000 / addresses.size).coerceAtLeast(1))
                            connected = socket
                            break
                        } catch (e: Exception) {
                            socket.close()
                            if (i == addresses.lastIndex) throw e
                        }
                    }
                }
                Check.TLS -> {
                    val factory = HttpsURLConnection.getDefaultSSLSocketFactory()
                    (factory.createSocket(connected, host, start.port, true) as SSLSocket).use { tls ->
                        tls.soTimeout = 8000
                        tls.sslParameters = tls.sslParameters.apply { endpointIdentificationAlgorithm = "HTTPS" }
                        tls.startHandshake()
                    }
                }
                Check.AGENTS -> start.server.withIp(current.useIp).roster()
            }
        }
    } finally {
        withContext(NonCancellable + Dispatchers.IO) { runCatching { connected?.close() } }
    }
}

internal suspend fun runChecks(start: Diagnosis, update: (Diagnosis) -> Unit, probe: suspend (Diagnosis) -> Unit) {
    var current = start
    for (step in Check.entries) {
        current = current.copy(step = step)
        update(current)
        try {
            withContext(Dispatchers.IO) { probe(current) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (step == Check.DNS && e is UnknownHostException && start.server.supportsIp) {
                current = current.copy(dnsFailed = true)
                continue
            }
            update(current.copy(failure = current.explain(e)))
            return
        }
    }
    update(current.copy(passed = true))
}
