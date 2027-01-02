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
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import javax.net.ssl.SSLException
import org.json.JSONArray
import org.json.JSONObject
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.callbackFlow
import java.util.concurrent.atomic.AtomicReference

const val DEFAULT_SERVER = "https://halomit.tail4e6fb2.ts.net"
const val TLS_HINT = "TLS connection failed. Use the HTTPS hostname on the server certificate, not its Tailscale IP."

open class HttpFailure(val status: Int) : IOException("HTTP $status")

fun Throwable.connectionHint(): String = when (this) {
    is HttpFailure -> if (status == 403 || status == 401)
        "Access denied. Check whether Tailscale is signed in with a different account and verify the server hostname."
        else if (status == 404) "Unavailable on this server."
        else if (status in 400..499) "The server rejected the request (HTTP $status)."
        else if (isOutage()) "The service is unavailable. Try again shortly."
        else "The server returned HTTP $status."
    is org.json.JSONException -> "Unexpected server response. Check the Hub and controller versions."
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
        val answers = resolver.lookup(hostname)
        // A phone can resolve both families before its IPv6 VPN route is usable.
        if ("https://$hostname".equals(DEFAULT_SERVER, true))
            answers.sortedByDescending { it.hostAddress == HALOMIT_IP }
        else answers
    } catch (e: UnknownHostException) {
        if (!"https://$hostname".equals(DEFAULT_SERVER, true)) throw e
        halomitDns.lookup(hostname)
    }
}

private class Clients {
    val automatic by lazy { client(AutomaticDns(Dns.SYSTEM)) }
    val normal by lazy { client(Dns.SYSTEM) }
    val ip by lazy { client(halomitDns) }
}

@Volatile private var clients = Clients()

// A background HTTP/2 socket may still look healthy after the VPN changed.
// Leave in-flight calls alone, but don't let any new call multiplex onto it.
internal fun beginForeground() { clients = Clients() }

class Server private constructor(val origin: String, val host: String, val byIp: Boolean = false) {
    val supportsIp get() = origin.equals(DEFAULT_SERVER, ignoreCase = true)
    fun withIp(enabled: Boolean) = Server(origin, host, enabled && supportsIp)

    fun edited(input: String, byIp: Boolean): Server? {
        val target = parse(input) ?: return null
        // The exact saved origin keys drafts and preferences, even for mixed-case DNS names.
        return (if (origin.equals(target.origin, ignoreCase = true)) this else target).withIp(byIp)
    }

    companion object {
        fun restore(saved: String?, byIp: Boolean): Server =
            (parse(saved.orEmpty()) ?: checkNotNull(parse(DEFAULT_SERVER))).withIp(byIp)

        fun parse(input: String): Server? {
            val uri = runCatching { URI(input.trim()) }.getOrNull() ?: return null
            val host = uri.host ?: return null
            if (!uri.scheme.equals("https", ignoreCase = true) || uri.rawUserInfo != null ||
                uri.rawPath !in listOf("", "/") || uri.rawQuery != null || uri.rawFragment != null ||
                uri.port !in -1..65535 || uri.port == 0 || uri.rawAuthority.endsWith(':')) return null
            val port = if (uri.port == -1 || uri.port == 443) "" else ":${uri.port}"
            // Existing installs may have saved the numeric Serve address while
            // troubleshooting DNS. It cannot authenticate the hostname certificate.
            if (port.isEmpty() && (host == HALOMIT_IP || "https://$host".equals(DEFAULT_SERVER, true)))
                return Server(DEFAULT_SERVER, DEFAULT_SERVER.removePrefix("https://"))
            return Server("https://$host$port", host)
        }
    }

    fun endpoint(route: String) = URL("$origin/dashboard/chat/$route")
}

internal val Server.http get() = when {
        byIp -> clients.ip
        supportsIp -> clients.automatic
        else -> clients.normal
    }

// Cancel either leg of the paired exchange immediately on opt-out or job stop.
internal suspend fun Server.inboxBatch(after: Long, enabled: Long) = coroutineScope {
    suspendCancellableCoroutine<JSONObject> { result ->
        val active = AtomicReference<okhttp3.Call>()
        result.invokeOnCancellation { active.get()?.cancel() }
        launch(Dispatchers.IO) {
            result.resumeWith(runCatching {
                fetchInbox(after, enabled) { route ->
                    pairedExchange(http, route, null, started = {
                        active.set(it)
                        ensureActive()
                    }) { it.string() }
                }
            })
        }
    }
}

internal fun <T> Server.exchange(route: String, body: okhttp3.RequestBody? = null,
                                read: (okhttp3.ResponseBody) -> T): T =
    pairedExchange(http, route, body, read = read)

internal fun Server.request(route: String, body: JSONObject? = null) =
    exchange(route, body?.toString()?.toRequestBody("application/json".toMediaType())) { it.string() }

private fun JSONArray.rows() = List(length()) { getJSONObject(it) }
private fun JSONObject.optional(key: String) = if (isNull(key)) null else getString(key)

fun Server.roster() = parseRoster(JSONArray(request("agents")))

internal fun parseRoster(rows: JSONArray) = rows.rows().map {
    Agent(it.getString("id"), it.optional("parent"), it.getString("name"),
        it.optional("state") ?: "unknown", it.getBoolean("archived"), it.optional("title"),
        it.optBoolean("temporary", !it.isNull("parent")))
}

fun Server.overview(): Overview {
    return parseOverview(JSONObject(request("overview")))
}

internal fun parseOverview(data: JSONObject): Overview {
    // Explicit null marks a replaced execution. Older servers omit the key entirely.
    val phases = data.getJSONArray("identities").rows().filterNot {
        it.has("address") && it.isNull("address")
    }.associate {
        (it.optional("address") ?: it.getString("id")) to Phase(it.optional("actual_phase"), it.optional("desired_phase"),
            if (it.isNull("last_active")) null else (it.getDouble("last_active") * 1000).toLong(), it.optional("locality"),
            it.optInt("active_children", 0), it.optBoolean("refreshing_context", false),
            it.optional("local_model")?.takeIf(String::isNotBlank) ?: it.optional("backend")?.takeIf(String::isNotBlank),
            it.optJSONObject("context")?.let { usage ->
                val used = usage.optLong("used", -1)
                val limit = usage.optLong("limit", -1)
                val threshold = usage.optDouble("threshold").toFloat().takeIf { ratio -> ratio > 0 && ratio <= 1 }
                if (used >= 0 && limit > 0) ContextUsage(used, limit, threshold) else null
            })
    }
    val timers = data.getJSONArray("schedules").rows().map {
        Timer(it.getString("id"), it.getString("label"),
            if (it.isNull("next_due")) null else (it.getDouble("next_due") * 1000).toLong(),
            it.optional("purpose") ?: "Scheduled reminder", it.optional("owner_id"))
    }
    return Overview(phases, timers.sortedBy { it.due ?: Long.MAX_VALUE })
}

internal data class ChatFrame(val reset: Boolean, val messages: List<Message>)

internal fun ChatFrame.merge(current: List<Message>): List<Message> {
    val head = current.lastOrNull()?.seq ?: 0
    if (reset) {
        if (messages.isNotEmpty() && messages.last().seq < head) return current
        return messages.takeLast(100)
    }
    return (current + messages.filter { it.seq == 0L || it.seq > head }).distinctBy { it.id }.takeLast(100)
}

internal fun JSONArray.messages() = rows().map {
    val files = it.optJSONArray("attachments")?.rows()?.map(::decodeFile).orEmpty()
    Message(it.getString("id"), it.getString("publisher"), it.getString("recipient"),
        decodeText(it.getString("text"), files), (it.getDouble("at") * 1000).toLong(), it.getBoolean("mine"), files,
        it.optLong("seq"), it.optional("reply_to")?.let { id ->
            val preview = it.optJSONObject("reply_preview")
            val previewImage = preview?.optJSONArray("attachments")?.rows()
                ?.map(::decodeFile)?.firstInlineImage()
            ReplyReference(id, preview?.optString("publisher").orEmpty(),
                preview?.optString("snippet") ?: "Original message unavailable", previewImage)
        }, dictated = it.optBoolean("dictated"),
        alarm = it.optBoolean("alarm") || it.optInt("alarm", 0) != 0,
        alarmTitle = it.optional("alarm_title"))
}

// Shared SSE pump: hand each `data:` payload to the parser, react to removals.
private fun readEvents(source: okio.BufferedSource, onRemoved: () -> Unit = {}, data: (JSONObject) -> Unit) {
    while (true) {
        val line = source.readUtf8LineStrict()
        when {
            line == "event: removed" -> onRemoved()
            line.startsWith("data: ") -> data(JSONObject(line.substring(6)))
        }
    }
}

internal fun readChatEvents(source: okio.BufferedSource, emit: (ChatFrame) -> Unit) =
    readEvents(source, { throw HttpFailure(404) }) {
        emit(ChatFrame(it.getBoolean("reset"), it.getJSONArray("messages").messages()))
    }

internal fun Server.liveChat(to: String) =
    liveFeed("stream?to=" + URLEncoder.encode(to, "UTF-8"), ::readChatEvents)

internal fun Server.liveRates() = liveFeed("rates", ::readRateEvents)

internal fun readRateEvents(source: okio.BufferedSource, emit: (Sample) -> Unit) =
    readEvents(source) { emit(Sample(it.getLong("at"), it.getDouble("decode_tps"), it.getDouble("prefill_tps"))) }

internal fun <T> Server.liveFeed(route: String, parse: (okio.BufferedSource, (T) -> Unit) -> Unit,
                                client: OkHttpClient = http, openMs: Long = OPEN_MS) = callbackFlow<T> {
    val call = AtomicReference<okhttp3.Call>()
    // Call.timeout() would also terminate a healthy SSE response. Stop the
    // opening clock only when the parser has delivered a usable first event.
    val opening = launch {
        delay(openMs)
        close(SocketTimeoutException("No initial event"))
    }
    val worker = launch(Dispatchers.IO) {
        try {
            pairedExchange(client, route, null, started = {
                call.set(it)
                ensureActive()
            }) { response ->
                parse(response.source()) { update ->
                    opening.cancel()
                    if (trySend(update).isFailure) throw IOException("Chat stream interrupted")
                }
            }
        } catch (e: Exception) {
            close(e)
        }
    }
    awaitClose {
        opening.cancel()
        worker.cancel()
        call.get()?.cancel()
    }
}

internal fun Submission.payload() = JSONObject().put("id", id).put("to", to).put("text", text)
    .put("reply_to", replyTo).apply { if (dictated) put("dictated", true) }

fun Server.publish(body: Submission): String = publishMessage(body) { request("messages", it) }

internal fun publishMessage(body: Submission, send: (JSONObject) -> String): String {
    // A controller restart or suspension between legs can invalidate the
    // challenge. Start one fresh exchange with the same operation ID.
    val payload = body.payload()
    val result = JSONObject(try {
        send(payload)
    } catch (_: MessageHandshakeRejected) {
        send(payload)
    })
    check(result.getBoolean("accepted"))
    return result.getString("id")
}

fun Server.gauges(): Gauges? = parseMetrics(request("gauges")).gauges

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
