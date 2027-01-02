package org.cointos.hub

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

data class Review(val id: String, val text: String)

fun pollReviews(get: (String) -> String): List<Review> {
    return reviews(JSONArray(get("authenticate")))
}

fun Throwable.reviewHint(): String = when {
    this is JSONException -> "Unexpected sudo review response. Check the Hub and controller versions."
    this is HttpFailure && status == 404 -> "This controller doesn’t offer sudo reviews."
    else -> "Can’t check sudo reviews. ${connectionHint()}"
}

fun reviews(rows: JSONArray): List<Review> {
    return List(rows.length()) {
        val row = rows.getJSONObject(it)
        Review(row.getString("id"), row.getString("text"))
    }
}

@Composable
fun ApprovalLine(
    hub: Hub,
    pollRequest: (String) -> String = { hub.server.request(it) },
    decisionRequest: (String, JSONObject) -> String = { route, body -> hub.server.request(route, body) },
    pollIntervalMs: Long = 3000,
) {
    val scope = rememberCoroutineScope()
    val server = hub.server
    var pending by remember { mutableStateOf(emptyList<Review>()) }
    var selected by remember { mutableStateOf<Review?>(null) }
    var busy by remember { mutableStateOf(false) }
    var failure by remember(server) { mutableStateOf<String?>(null) }
    ActiveEffect(server, pollIntervalMs) {
        while (isActive) {
            val previous = pending
            val result = runCatching {
                hub.request { pollReviews(pollRequest) }
            }
            ensureActive()
            if (!busy && previous == pending) {
                failure = result.exceptionOrNull()?.takeUnless { it.isOutage() }?.reviewHint()
                pending = result.getOrNull().orEmpty()
                if (selected != null && selected !in pending) selected = null
            }
            delay(pollIntervalMs)
        }
    }
    failure?.let { Text(it, Modifier.padding(horizontal = 16.dp), style = type.labelMedium) }
    if (pending.isNotEmpty()) {
        FilledTonalButton({ selected = pending.first() }, Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
            Text("Review root access (${pending.size})")
        }
    }
    val item = selected ?: return
    fun answer(approve: Boolean) {
        if (busy) return
        busy = true
        scope.launch {
            runCatching {
                hub.request {
                    val body = JSONObject().put("id", item.id).put("approve", approve)
                    decisionRequest("authenticate", body)
                }
            }
            ensureActive()
            busy = false
            selected = null
            pending = pending - item
        }
    }
    AlertDialog(onDismissRequest = { if (!busy) selected = null },
        title = {
            Row {
                Text("Root access", Modifier.weight(1f))
                if (pending.size > 1) TextButton({
                    selected = pending[(pending.indexOf(item) + 1) % pending.size]
                }, enabled = !busy) { Text("Next (${pending.size})") }
            }
        },
        text = { key(item.id) {
            Text(item.text, Modifier.verticalScroll(rememberScrollState()), fontFamily = FontFamily.Monospace)
        } },
        confirmButton = { Button({ answer(true) }, enabled = !busy) { Text("Approve") } },
        dismissButton = { TextButton({ answer(false) }, enabled = !busy) { Text("Deny") } })
}
