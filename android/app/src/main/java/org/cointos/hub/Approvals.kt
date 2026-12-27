package org.cointos.hub

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject

internal data class Review(val id: String, val text: String)

internal fun reviews(json: String): List<Review> {
    val rows = JSONArray(json)
    return List(rows.length()) {
        val row = rows.getJSONObject(it)
        Review(row.getString("id"), row.getString("text"))
    }
}

@Composable
internal fun ApprovalLine(hub: Hub) {
    val owner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val server = hub.server
    var pending by remember { mutableStateOf(emptyList<Review>()) }
    var selected by remember { mutableStateOf<Review?>(null) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<String?>(null) }
    var offline by remember { mutableStateOf(false) }
    LaunchedEffect(owner, server) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                val result = runCatching { hub.request { reviews(server.request("authenticate")) } }
                ensureActive()
                if (!busy) {
                    offline = result.isFailure
                    pending = result.getOrDefault(emptyList())
                    if (selected != null && selected !in pending) {
                        selected = null
                        notice = if (offline) "Couldn’t check status" else "Request answered or expired"
                    }
                }
                delay(3000)
            }
        }
    }
    notice?.let { TextButton({ notice = null }) { Text("$it  ·  Dismiss") } }
    if (offline) Text("Sudo reviews unavailable", Modifier.padding(horizontal = 16.dp), style = type.labelMedium)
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
            val result = runCatching {
                hub.request {
                    val body = JSONObject().put("id", item.id).put("approve", approve)
                    JSONObject(server.request("authenticate", body)).getString("result")
                }
            }
            ensureActive()
            busy = false
            selected = null
            pending = pending - item
            notice = result.getOrElse { "Decision unconfirmed. Check Telegram." }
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
