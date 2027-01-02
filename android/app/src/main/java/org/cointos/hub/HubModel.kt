package org.cointos.hub

import android.app.Application
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope

internal fun coinAvatarRes(agentId: String): Int? = when (agentId) {
    "cointelamateur" -> R.drawable.coin_amateur
    "cointelprofessional" -> R.drawable.coin_professional
    "cointelpersonal" -> R.drawable.coin_personal
    else -> null
}

class HubModel(app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("hub", Context.MODE_PRIVATE)
    init {
        val obsolete = prefs.all.keys.filter { it.endsWith("/previews") }
        if (obsolete.isNotEmpty()) prefs.edit().apply { obsolete.forEach { remove(it) } }.apply()
    }
    private fun session(server: Server): Hub {
        val app = getApplication<Application>()
        return Hub(
            initial = server,
            parent = viewModelScope,
            cache = app.conversationCache(server.origin),
            voicePrefs = app.hubPrefs("voice-drafts"),
            voiceUploader = { endpoint, part -> endpoint.upload(app.contentResolver, part, app.cacheDir) },
        )
    }
    var hub by mutableStateOf(session(Server.restore(prefs.getString("server", null),
        prefs.getBoolean("byIp", false))))
        private set

    fun connect(server: Server) {
        prefs.edit().putString("server", server.origin).putBoolean("byIp", server.byIp).apply()
        getApplication<Application>().syncAlerts()
        if (server.origin == hub.server.origin) {
            hub.changeRoute(server)
            return
        }
        hub.close()
        getApplication<Application>().clearAlerts()
        chatImageCache.clear()
        hub = session(server)
    }
}
