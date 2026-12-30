package org.cointos.hub

import androidx.activity.SystemBarStyle
import android.os.Bundle
import android.content.Intent
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.ui.graphics.graphicsLayer
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel

class MainActivity : ComponentActivity() {
    private var chatLink by mutableStateOf<Intent?>(null)
    private var settingsLink by mutableStateOf(false)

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
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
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
                key(hub.server.origin) { Screen(hub, model::connect, settingsLink) { settingsLink = false } }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun Screen(hub: Hub, connect: (Server) -> Unit, settingsRequested: Boolean,
                    reviews: @Composable () -> Unit = { ApprovalLine(hub) }, clearRequest: () -> Unit) {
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
    BackHandler(agent != null || dashboard || preferences) {
        if (agent != null) hub.select(null) else { dashboard = false; preferences = false }
    }
    Column(Modifier.safeDrawingPadding().imePadding().fillMaxSize()) {
        OutageBanner(hub)
        reviews()
        val destination = agent?.let { "chat:${it.id}" } ?: when {
            preferences -> "settings"
            dashboard -> "dashboard"
            else -> "home"
        }
        BoxWithConstraints(Modifier.weight(1f).fillMaxWidth().screenEntry(destination)) {
            val wide = maxWidth >= 840.dp
            if (preferences && agent == null) SettingsPage(hub) { settings = true }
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
        if (agent == null && !WindowInsets.isImeVisible) NavigationBar(windowInsets = WindowInsets(0),
            containerColor = colors.surfaceContainerLow, tonalElevation = 0.dp) {
            NavigationBarItem(!dashboard && !preferences, { dashboard = false; preferences = false }, icon = { Symbol(Glyph.Chat) }, label = { Text("Home") })
            NavigationBarItem(dashboard, { dashboard = true; preferences = false }, icon = { Symbol(Glyph.Graph) }, label = { Text("Dashboard") })
            NavigationBarItem(preferences, { preferences = true; dashboard = false }, icon = { Symbol(Glyph.Settings) }, label = { Text("Settings") })
        }
    }
}

// Don't keep an outgoing AgentPage alive: its effects follow the selected thread.
@Composable
internal fun Modifier.screenEntry(destination: String): Modifier {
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
                    parsed == null -> ({ Text("Enter https://hostname or https://hostname:port without a path.") })
                    parsed.supportsIp && input.contains(HALOMIT_IP) ->
                        ({ Text("Using $DEFAULT_SERVER to verify the server certificate.") })
                    parsed.host.all { it.isDigit() || it == '.' } || ':' in parsed.host ->
                        ({ Text("Tailscale Serve requires the certificate hostname. Its IP will fail TLS.") })
                    else -> null
                })
            if (parsed?.supportsIp == true) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Always use $HALOMIT_IP", Modifier.weight(1f))
                    Switch(byIp, { byIp = it }, Modifier.semantics { contentDescription = "Connect by IP ($HALOMIT_IP)" })
                }
            }
            Text("Connect through Tailscale with the server owner’s account.")
            TextButton({ parsed?.let(test) }, enabled = parsed != null) { Text("Diagnose") }
            TextButton({ input = DEFAULT_SERVER; byIp = false }) { Text("Restore default") }
            if (parsed != null && parsed.origin != server.origin)
                Text("Changing servers clears drafts and pending retries.", style = type.bodySmall)
        }
    }, confirmButton = {
        TextButton({ parsed?.let(save) }, enabled = parsed != null) { Text("Save") }
    }, dismissButton = { Action(Glyph.Close, "Cancel", action = dismiss) })
}

@Composable
internal fun OutageBanner(hub: Hub) {
    hub.connection.banner?.let {
        Surface(color = colors.surfaceContainer, contentColor = colors.onSurfaceVariant) {
            Text(it, Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), style = type.labelMedium)
        }
    }
}
