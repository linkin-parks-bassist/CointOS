package org.cointos.hub

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.*
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private var chatLink by mutableStateOf<Intent?>(null)
    private var settingsLink by mutableStateOf(false)
    private val stationScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.action == OPEN_CHAT) chatLink = intent
        if (intent.action == OPEN_SETTINGS) settingsLink = true
    }

    override fun onStart() {
        beginForeground()
        super.onStart()
    }

    override fun onResume() {
        super.onResume()
        syncAlerts()
        checkUpdates()
        val server = Server.restore(preferences.getString("server", null), preferences.getBoolean("byIp", false))
        stationScope.launch { server.claimStationBestEffort(ANDROID_STATION, "open") }
    }

    override fun onDestroy() {
        stationScope.cancel()
        super.onDestroy()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AndroidPlatformHooks.coinAvatarResResolver = ::coinAvatarRes
        AndroidPlatformHooks.onChatMessageSeen = { context, server, agent, latest ->
            if (latest.alarm && System.currentTimeMillis() - latest.at <= 120_000L) {
                startEmergencyAlarm(
                    context, server.origin,
                    Alert(latest.seq, agent.id, agent.displayName, latest.text, latest.at,
                        alarm = true, alarmTitle = latest.alarmTitle),
                    server = server,
                )
            }
            context.markSeen(server.origin, agent.id, latest.seq)
        }
        if (savedInstanceState == null && intent.action == OPEN_CHAT) chatLink = intent
        if (savedInstanceState == null && intent.action == OPEN_SETTINGS) settingsLink = true
        setupUpdates()
        val bars = SystemBarStyle.light(android.graphics.Color.TRANSPARENT, android.graphics.Color.BLACK)
        enableEdgeToEdge(statusBarStyle = bars, navigationBarStyle = bars)
        setContent {
            HubTheme {
                val model: HubModel = viewModel()
                val hub = model.hub
                LaunchedEffect(chatLink, hub) {
                    val path = chatLink?.data?.pathSegments ?: return@LaunchedEffect
                    if (path.size == 2 && path[0] == hub.server.origin) hub.loadRoster()
                }
                LaunchedEffect(chatLink, hub.index) {
                    val path = chatLink?.data?.pathSegments ?: return@LaunchedEffect
                    if (path.size != 2 || path[0] != hub.server.origin) chatLink = null
                    else hub.index[path[1]]?.let {
                        hub.select(it, chat = true)
                        chatLink = null
                    }
                }
                RateFeed(hub)
                key(hub.server.origin) {
                    Screen(
                        hub = hub,
                        connect = model::connect,
                        settingsRequested = settingsLink,
                        settingsContent = { h, openServer -> SettingsPage(h, openServer) },
                        clearRequest = { settingsLink = false },
                    )
                }
            }
        }
    }
}
