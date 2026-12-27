package org.cointos.hub

import java.io.IOException
import java.net.URI
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.net.URL
import java.net.URLEncoder
import java.net.InetAddress
import java.util.concurrent.TimeUnit
import okhttp3.Dns
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import javax.net.ssl.SSLException
import org.json.JSONArray
import org.json.JSONObject

const val DEFAULT_SERVER = "https://halomit.tail4e6fb2.ts.net"
const val TLS_HINT = "TLS connection failed. Use the HTTPS hostname on the server certificate, not its Tailscale IP."

class HttpFailure(val status: Int) : IOException("HTTP $status")

fun Throwable.connectionHint(): String = when (this) {
    is HttpFailure -> if (status == 403)
        "Access denied (403). Check whether Tailscale is signed in with a different account and verify the server hostname."
        else if (status == 404) "Unavailable on this server." else "Server returned HTTP $status."
    is SSLException -> TLS_HINT
    is UnknownHostException -> "DNS lookup failed. Check the server hostname and Tailscale MagicDNS."
    is SocketTimeoutException -> "Connection timed out. Check that Tailscale and the server are online."
    else -> "Check the server URL and Tailscale connection."
}

const val HALOMIT_IP = "100.93.247.50"

// Only override address selection. The URL, SNI, Host and certificate identity remain the DNS name.
internal val halomitDns = object : Dns {
    override fun lookup(hostname: String): List<InetAddress> {
        require("https://$hostname".equals(DEFAULT_SERVER, ignoreCase = true))
        return listOf(InetAddress.getByName(HALOMIT_IP))
    }
}

private fun client(dns: Dns) = OkHttpClient.Builder().dns(dns)
    .connectTimeout(8, TimeUnit.SECONDS).readTimeout(15, TimeUnit.SECONDS)
    .followRedirects(false).retryOnConnectionFailure(false).build()

internal class AutomaticDns(private val resolver: Dns) : Dns {
    override fun lookup(hostname: String): List<InetAddress> = try {
        resolver.lookup(hostname)
    } catch (e: UnknownHostException) {
        if (!"https://$hostname".equals(DEFAULT_SERVER, true)) throw e
        halomitDns.lookup(hostname)
    }
}

private val automaticClient by lazy { client(AutomaticDns(Dns.SYSTEM)) }
private val normalClient by lazy { client(Dns.SYSTEM) }
private val ipClient by lazy { client(halomitDns) }

class Server private constructor(val origin: String, val host: String, val byIp: Boolean = false) {
    val supportsIp get() = origin.equals(DEFAULT_SERVER, ignoreCase = true)
    fun withIp(enabled: Boolean) = Server(origin, host, enabled && supportsIp)

    companion object {
        fun parse(input: String): Server? {
            val uri = runCatching { URI(input.trim()) }.getOrNull() ?: return null
            val host = uri.host ?: return null
            if (!uri.scheme.equals("https", ignoreCase = true) || uri.rawUserInfo != null ||
                uri.rawPath !in listOf("", "/") || uri.rawQuery != null || uri.rawFragment != null ||
                uri.port !in -1..65535 || uri.port == 0 || uri.rawAuthority.endsWith(':')) return null
            val port = if (uri.port == -1 || uri.port == 443) "" else ":${uri.port}"
            return Server("https://$host$port", host)
        }
    }

    fun endpoint(route: String) = URL("$origin/dashboard/chat/$route")
}

internal fun <T> Server.exchange(route: String, body: okhttp3.RequestBody? = null,
                                read: (okhttp3.ResponseBody) -> T): T {
    val request = Request.Builder().url(endpoint(route)).header("Origin", origin)
    if (body != null) request.post(body)
    val client = when {
        byIp -> ipClient
        supportsIp -> automaticClient
        else -> normalClient
    }
    client.newCall(request.build()).execute().use { response ->
        if (response.code != 200) throw HttpFailure(response.code)
        return read(response.body!!)
    }
}

internal fun Server.request(route: String, body: JSONObject? = null) =
    exchange(route, body?.toString()?.toRequestBody("application/json".toMediaType())) { it.string() }

private fun JSONArray.rows() = List(length()) { getJSONObject(it) }
private fun JSONObject.optional(key: String) = if (isNull(key)) null else getString(key)

fun Server.roster() = JSONArray(request("agents")).rows().map {
    Agent(it.getString("id"), it.optional("parent"), it.optional("title").orEmpty().ifBlank { it.getString("name") },
        it.optional("state") ?: "unknown", it.getBoolean("archived"))
}

fun Server.overview(): Overview {
    val data = JSONObject(request("overview"))
    val phases = data.getJSONArray("identities").rows().associate {
        it.getString("id") to Phase(it.optional("actual_phase"), it.optional("desired_phase"))
    }
    val timers = data.getJSONArray("schedules").rows().map {
        Timer(it.getString("id"), it.getString("label"),
            if (it.isNull("next_due")) null else (it.getDouble("next_due") * 1000).toLong())
    }
    return Overview(phases, timers.sortedBy { it.due ?: Long.MAX_VALUE })
}

fun Server.history(to: String) = JSONArray(request("messages?to=" + URLEncoder.encode(to, "UTF-8"))).rows().map {
    val files = it.optJSONArray("attachments")?.rows()?.map(::decodeFile).orEmpty()
    Message(it.getString("id"), it.getString("publisher"), it.getString("recipient"),
        decodeText(it.getString("text"), files), (it.getDouble("at") * 1000).toLong(), it.getBoolean("mine"), files)
}

fun Server.publish(body: Submission): String {
    val result = JSONObject(request("messages", JSONObject().put("id", body.id).put("to", body.to).put("text", body.text)))
    check(result.getBoolean("accepted"))
    return result.getString("id")
}

fun Server.metrics(): Metrics = parseMetrics(request("metrics"))

fun parseMetrics(raw: String): Metrics {
    val data = JSONObject(raw)
    require(data.getInt("window_seconds") == 120 && data.getInt("bucket_seconds") == 1)
    val sample = data.getJSONArray("samples").rows().singleOrNull()?.let {
        Sample(it.getLong("at"), it.getDouble("decode_tps"), it.getDouble("prefill_tps"))
    }
    val gauges = data.optJSONObject("gauges")?.let { g ->
        fun number(key: String) = g.optDouble(key).takeIf { it.isFinite() }
        fun bytes(key: String) = if (g.isNull(key)) null else g.getLong(key)
        Gauges(number("gpu_busy_percent"), number("gpu_temp_c"), number("gpu_power_w"), number("gpu_clock_mhz"),
            bytes("ram_resident_bytes"), bytes("ram_used_bytes"), bytes("ram_total_bytes"), bytes("admission_headroom_bytes"))
    }
    return Metrics(sample, gauges)
}
