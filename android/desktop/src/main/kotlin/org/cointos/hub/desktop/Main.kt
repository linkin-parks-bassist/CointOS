package org.cointos.hub.desktop

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.application
import androidx.compose.ui.window.rememberWindowState
import java.awt.event.WindowAdapter
import java.awt.event.WindowEvent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.cointos.hub.*

fun resolveDesktopServer(args: Array<String>, prefs: HubPrefs = desktopPrefs()): Server {
    val fromArg = args.firstOrNull { !it.startsWith("-") }?.trim()?.let(Server::parse)
    if (fromArg != null) return fromArg
    val fromEnv = System.getenv("COINTOS_HUB_URL")?.trim()?.let(Server::parse)
    if (fromEnv != null) return fromEnv
    val saved = prefs.getString("server", null)
    val byIp = prefs.getBoolean("byIp", false)
    val parsedSaved = saved?.let(Server::parse)
    if (parsedSaved != null) return parsedSaved.withIp(byIp)
    return Server.parse(DEFAULT_LOCAL_SERVER) ?: Server.restore(null, false)
}

class DesktopHubSession(initial: Server, private val prefs: HubPrefs = desktopPrefs()) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private fun createHub(server: Server): Hub = Hub(
        initial = server,
        parent = scope,
        cache = desktopConversationCache(server.origin),
        voicePrefs = prefs,
        voiceUploader = { endpoint, part -> endpoint.uploadDesktop(part) },
    )

    var hub by mutableStateOf(createHub(initial))
        private set

    fun connect(server: Server) {
        prefs.putString("server", server.origin)
        prefs.putBoolean("byIp", server.byIp)
        if (server.origin == hub.server.origin) {
            hub.changeRoute(server)
            return
        }
        hub.close()
        hub = createHub(server)
    }

    fun close() {
        hub.close()
        scope.cancel()
    }
}

@Composable
fun DesktopSettingsPage(hub: Hub, openServer: () -> Unit) {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
        Column(
            Modifier.widthIn(max = 680.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text("Settings", style = type.headlineMedium)
            Column(
                Modifier.fillMaxWidth().paperCard().padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text("Hub server", style = type.titleMedium)
                Text(hub.server.origin, style = type.bodyMedium, color = colors.onSurfaceVariant)
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    FilledTonalButton(openServer) { Text("Change server") }
                    OutlinedButton({ hub.diagnose() }) { Text("Test connection") }
                    OutlinedButton({ openExternalTarget("${hub.server.origin}/dashboard") }) { Text("Open web dashboard") }
                }
            }
            Column(
                Modifier.fillMaxWidth().paperCard().padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text("CointOS Hub Desktop", style = type.titleMedium)
                Text(
                    "Compose Multiplatform desktop client sharing UI, live throughput charts, and chat state with CointOS Hub for Android.",
                    style = type.bodyMedium,
                    color = colors.onSurfaceVariant,
                )
            }
        }
    }
}

fun main(args: Array<String>) = application {
    val initialServer = remember { resolveDesktopServer(args) }
    val session = remember { DesktopHubSession(initialServer) }
    val windowState = rememberWindowState(size = DpSize(1240.dp, 820.dp))

    DisposableEffect(Unit) {
        onDispose { session.close() }
    }

    Window(
        onCloseRequest = ::exitApplication,
        title = "CointOS Hub",
        state = windowState,
    ) {
        HubTheme {
            val hub = session.hub
            val scope = rememberCoroutineScope()
            DisposableEffect(window, hub.server.origin) {
                fun claimStation() {
                    scope.launch { hub.server.claimStationBestEffort(DESKTOP_STATION, "focus") }
                }
                claimStation()
                val focusListener = object : WindowAdapter() {
                    override fun windowGainedFocus(e: WindowEvent?) = claimStation()
                }
                window.addWindowFocusListener(focusListener)
                onDispose { window.removeWindowFocusListener(focusListener) }
            }
            RateFeed(hub)
            DesktopAlertMonitor(hub, windowFocused = { window.isFocused })
            key(hub.server.origin) {
                Screen(
                    hub = hub,
                    connect = session::connect,
                    settingsContent = { h, openServer -> DesktopSettingsPage(h, openServer) },
                )
            }
        }
    }
}
