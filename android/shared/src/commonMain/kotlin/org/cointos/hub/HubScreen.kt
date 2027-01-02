package org.cointos.hub

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp

@Composable
fun Screen(
    hub: Hub,
    connect: (Server) -> Unit,
    settingsRequested: Boolean = false,
    reviews: @Composable () -> Unit = { ApprovalLine(hub) },
    settingsContent: @Composable (Hub, () -> Unit) -> Unit = { h, openServer -> DefaultSettingsPage(h, openServer) },
    clearRequest: () -> Unit = {},
) {
    var settings by rememberSaveable { mutableStateOf(false) }
    if (settingsRequested) {
        settings = true
        clearRequest()
    }
    if (settings) ServerDialog(hub.server, { hub.testConnection(it) }, { settings = false }) {
        settings = false
        if (it.origin == hub.server.origin && it.byIp == hub.server.byIp) hub.loadRoster()
        connect(it)
    }
    hub.diagnosis?.let { result ->
        AlertDialog(onDismissRequest = hub::dismissDiagnosis, title = { Text("Connection test") }, text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(result.server.origin)
                Check.entries.forEach { step ->
                    val status = result.status(step)
                    Row(Modifier.semantics(mergeDescendants = true) { stateDescription = status },
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        when (status) {
                            "Pass" -> Symbol(Glyph.Check, tint = Tone.Ready.ink())
                            "Fail" -> Symbol(Glyph.Alert, tint = colors.error)
                            "Waiting" -> Symbol(Glyph.Clock, tint = colors.onSurfaceVariant)
                            "Skipped" -> Symbol(Glyph.Skip, tint = colors.onSurfaceVariant)
                            else -> CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                        }
                        Text(result.label(step), color = if (status == "Fail") colors.error else colors.onSurface)
                    }
                }
                result.verdict?.let { Text(it, style = type.titleSmall) }
            }
        }, confirmButton = { Action(Glyph.Close, "Close", action = hub::dismissDiagnosis) }, dismissButton = {
            if (result.verdict != null) Action(Glyph.Sync, "Test again") { hub.testConnection(result.server) }
        })
    }
    val agent = hub.selected
    val outline = rememberLazyListState()
    var dashboard by rememberSaveable { mutableStateOf(false) }
    var preferences by rememberSaveable { mutableStateOf(false) }
    val dashboardState = rememberLazyListState()
    PlatformBackHandler(agent != null || dashboard || preferences) {
        if (agent != null) hub.select(null) else { dashboard = false; preferences = false }
    }
    BoxWithConstraints(Modifier.safeDrawingPadding().imePadding().fillMaxSize()) {
        val wide = maxWidth >= 840.dp
        Row(Modifier.fillMaxSize()) {
            if (wide && agent == null) {
                NavigationRail(
                    modifier = Modifier.fillMaxHeight(),
                    containerColor = colors.surfaceContainerLow,
                    windowInsets = WindowInsets(0),
                ) {
                    NavigationRailItem(!dashboard && !preferences, { dashboard = false; preferences = false }, icon = { Symbol(Glyph.Chat) }, label = { Text("Home") })
                    NavigationRailItem(dashboard, { dashboard = true; preferences = false }, icon = { Symbol(Glyph.Graph) }, label = { Text("Dashboard") })
                    NavigationRailItem(preferences, { preferences = true; dashboard = false }, icon = { Symbol(Glyph.Settings) }, label = { Text("Settings") })
                }
                VerticalDivider()
            }
            Column(Modifier.weight(1f).fillMaxHeight()) {
                OutageBanner(hub)
                reviews()
                val destination = agent?.let { "chat:${it.id}" } ?: when {
                    preferences -> "settings"
                    dashboard -> "dashboard"
                    else -> "home"
                }
                Box(Modifier.weight(1f).fillMaxWidth().screenEntry(destination)) {
                    if (preferences && agent == null) settingsContent(hub) { settings = true }
                    else if (dashboard && agent == null) Dashboard(hub, dashboardState) else Row(Modifier.fillMaxSize()) {
                        if (wide || agent == null) {
                            Column(if (wide) Modifier.width(370.dp) else Modifier.fillMaxWidth()) {
                                Directory(hub, outline) { settings = true }
                            }
                        }
                        if (wide) VerticalDivider()
                        if (agent != null) key(agent.id) { AgentPage(hub, agent) }
                        else if (wide) Placeholder(Glyph.Chat, "Choose an agent")
                    }
                }
                if (!wide && agent == null && !isImeVisibleNow()) NavigationBar(windowInsets = WindowInsets(0),
                    containerColor = colors.surfaceContainerLow, tonalElevation = 0.dp) {
                    NavigationBarItem(!dashboard && !preferences, { dashboard = false; preferences = false }, icon = { Symbol(Glyph.Chat) }, label = { Text("Home") })
                    NavigationBarItem(dashboard, { dashboard = true; preferences = false }, icon = { Symbol(Glyph.Graph) }, label = { Text("Dashboard") })
                    NavigationBarItem(preferences, { preferences = true; dashboard = false }, icon = { Symbol(Glyph.Settings) }, label = { Text("Settings") })
                }
            }
        }
    }
}

@Composable
fun DefaultSettingsPage(hub: Hub, openServer: () -> Unit) {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
        Column(
            Modifier.widthIn(max = 680.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp)
        ) {
            Text("Settings", style = type.headlineMedium)
            Column(
                Modifier.fillMaxWidth().paperCard().padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Text("Hub server", style = type.titleMedium)
                Text(hub.server.origin, style = type.bodyMedium, color = colors.onSurfaceVariant)
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    FilledTonalButton(openServer) { Text("Change server") }
                    OutlinedButton({ hub.diagnose() }) { Text("Test connection") }
                }
            }
        }
    }
}

// Don't keep an outgoing AgentPage alive: its effects follow the selected thread.
@Composable
fun Modifier.screenEntry(destination: String): Modifier {
    val previous = remember { mutableStateOf(destination) }
    val direction = remember(destination) {
        when {
            previous.value == destination -> 0
            destination == "home" || previous.value == "settings" -> -1
            else -> 1
        }
    }
    SideEffect { previous.value = destination }
    val entry = remember(destination) { Animatable(if (direction == 0) 1f else 0f) }
    LaunchedEffect(entry) { if (direction != 0) entry.animateTo(1f, tween(190)) }
    return graphicsLayer {
        alpha = .55f + .45f * entry.value
        translationX = direction * 22.dp.toPx() * (1f - entry.value)
    }
}

@Composable
private fun ServerDialog(server: Server, test: (Server) -> Unit, dismiss: () -> Unit, save: (Server) -> Unit) {
    var input by rememberSaveable { mutableStateOf(server.origin) }
    var byIp by rememberSaveable { mutableStateOf(server.byIp) }
    val parsed = server.edited(input, byIp)
    AlertDialog(onDismissRequest = dismiss, text = {
        Column(Modifier.verticalScroll(rememberScrollState())) {
            TextField(input, { input = it }, label = { Text("Server URL") }, colors = fieldColors(),
                singleLine = true, isError = parsed == null,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                supportingText = when {
                    parsed == null -> ({ Text("Enter https://hostname, https://hostname:port, or http://127.0.0.1:4222 without a path.") })
                    parsed.supportsIp && input.contains(HALOMIT_IP) ->
                        ({ Text("Using $DEFAULT_SERVER to verify the server certificate.") })
                    parsed.origin.startsWith("https://") && (parsed.host.all { it.isDigit() || it == '.' } || ':' in parsed.host) ->
                        ({ Text("Tailscale Serve requires the certificate hostname. Its IP will fail TLS.") })
                    else -> null
                })
            if (parsed?.supportsIp == true) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Always use $HALOMIT_IP", Modifier.weight(1f))
                    Switch(byIp, { byIp = it }, Modifier.semantics { contentDescription = "Connect by IP ($HALOMIT_IP)" })
                }
            }
            Text("Connect through Tailscale with the server owner’s account, or local loopback on Linux.")
            TextButton({ parsed?.let(test) }, enabled = parsed != null) { Text("Diagnose") }
            TextButton({ input = defaultServerOrigin(); byIp = false }) { Text("Restore default") }
            if (parsed != null && parsed.origin != server.origin)
                Text("Changing servers clears drafts and pending retries.", style = type.bodySmall)
        }
    }, confirmButton = {
        TextButton({ parsed?.let(save) }, enabled = parsed != null) { Text("Save") }
    }, dismissButton = { Action(Glyph.Close, "Cancel", action = dismiss) })
}

@Composable
fun OutageBanner(hub: Hub) {
    hub.connection.banner?.let {
        Surface(color = colors.surfaceContainer, contentColor = colors.onSurfaceVariant) {
            Text(it, Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), style = type.labelMedium)
        }
    }
}
