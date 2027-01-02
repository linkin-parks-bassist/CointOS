package org.cointos.hub

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

const val ANDROID_STATION = "android"
const val DESKTOP_STATION = "desktop"

fun Server.claimStation(station: String, reason: String = "manual"): JSONObject =
    JSONObject(request("station", JSONObject().put("station", station).put("reason", reason)))

// Best-effort station handoff; a transient network failure must not disturb the UI.
suspend fun Server.claimStationBestEffort(station: String, reason: String = "manual"): JSONObject? =
    try {
        withContext(Dispatchers.IO) { claimStation(station, reason) }
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        null
    }
