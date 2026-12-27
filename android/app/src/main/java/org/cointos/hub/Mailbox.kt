package org.cointos.hub

import java.io.IOException
import java.net.URL
import java.net.URLEncoder
import javax.net.ssl.HttpsURLConnection
import org.json.JSONArray
import org.json.JSONObject

private const val ORIGIN = "https://halomit.tail4e6fb2.ts.net"
private fun request(route: String, body: JSONObject? = null): String {
    val connection = URL("$ORIGIN/dashboard/chat/$route").openConnection() as HttpsURLConnection
    try {
        with(connection) {
            connectTimeout = 8000
            readTimeout = 15000
            instanceFollowRedirects = false
            useCaches = false
            setRequestProperty("Origin", ORIGIN)
            if (body != null) {
                requestMethod = "POST"
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
                val bytes = body.toString().toByteArray()
                setFixedLengthStreamingMode(bytes.size)
                outputStream.use { it.write(bytes) }
            }
            if (responseCode != 200) throw IOException("HTTP $responseCode")
            return inputStream.bufferedReader().use { it.readText() }
        }
    } finally {
        connection.disconnect()
    }
}

private fun JSONArray.rows() = List(length()) { getJSONObject(it) }
private fun JSONObject.optional(key: String) = if (isNull(key)) null else getString(key)

fun roster() = JSONArray(request("agents")).rows().map {
    Agent(it.getString("id"), it.optional("parent"), it.optional("title").orEmpty().ifBlank { it.getString("name") },
        it.optional("state") ?: "unknown", it.getBoolean("archived"))
}

fun overview(): Overview {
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

fun history(to: String) = JSONArray(request("messages?to=" + URLEncoder.encode(to, "UTF-8"))).rows().map {
    Message(it.getString("id"), it.getString("publisher"), it.getString("recipient"),
        it.getString("text"), (it.getDouble("at") * 1000).toLong(), it.getBoolean("mine"))
}

fun publish(body: Submission): String {
    val result = JSONObject(request("messages", JSONObject().put("id", body.id).put("to", body.to).put("text", body.text)))
    check(result.getBoolean("accepted"))
    return result.getString("id")
}

fun metrics(): Metrics = parseMetrics(request("metrics"))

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
