package org.cointos.hub

import androidx.compose.runtime.*
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import java.net.URLEncoder
import kotlinx.coroutines.*
import org.json.JSONObject

internal data class OverviewStatus(
    val phase: String,
    val onEngine: Boolean,
    val prefillPosition: Int? = null,
    val prefillTotal: Int? = null,
) {
    fun animate(locality: String?) = phase in setOf("running", "prefilling", "decoding") && (locality == "hosted" || onEngine)
}

@Composable
internal fun overviewStatus(hub: Hub, id: String): OverviewStatus {
    val owner = LocalLifecycleOwner.current
    val server = hub.server
    val unknown = OverviewStatus("unknown", false)
    var status by remember(server, id) { mutableStateOf(unknown) }
    LaunchedEffect(owner, server, id) {
        val route = "status?to=" + URLEncoder.encode(id, "UTF-8")
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            try {
                while (isActive) {
                    // Never keep showing a previous GPU slice through a stalled request.
                    val expire = launch { delay(500); status = unknown }
                    status = try {
                        val data = withContext(Dispatchers.IO) { JSONObject(hub.paired(server, route, null)) }
                        val pos = data.optInt("prefill_position", -1).takeIf { it >= 0 }
                        val tot = data.optInt("prefill_total", -1).takeIf { it > 0 }
                        OverviewStatus(data.getString("phase"), data.optBoolean("on_engine"), pos, tot)
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        unknown
                    } finally {
                        expire.cancel()
                    }
                    delay(300)
                }
            } finally {
                status = unknown
            }
        }
    }
    return status
}
