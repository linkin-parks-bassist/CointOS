package org.cointos.hub

import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            val dark = isSystemInDarkTheme()
            val colors = if (Build.VERSION.SDK_INT >= 31) {
                if (dark) dynamicDarkColorScheme(LocalContext.current) else dynamicLightColorScheme(LocalContext.current)
            } else if (dark) darkColorScheme(primary = Color(0xFF79E8D0), onPrimary = Color(0xFF00382F),
                primaryContainer = Color(0xFF125048), onPrimaryContainer = Color(0xFFAEF5E6),
                surface = Color(0xFF0E151A), surfaceContainer = Color(0xFF1C252B), surfaceContainerLow = Color(0xFF151E24))
            else lightColorScheme(primary = Color(0xFF006B60), onPrimary = Color.White,
                primaryContainer = Color(0xFFB7F4E8), onPrimaryContainer = Color(0xFF023A32),
                surface = Color(0xFFF5F9FA), surfaceContainer = Color(0xFFE7EFF1), surfaceContainerLow = Color(0xFFEEF4F6))
            MaterialTheme(colorScheme = colors) {
                Surface(Modifier.fillMaxSize()) {
                    val model: HubModel = viewModel()
                    key(model.hub.server.origin) { Screen(model.hub, model::connect) }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Screen(hub: Hub, connect: (Server) -> Unit) {
    var settings by rememberSaveable { mutableStateOf(false) }
    if (settings) ServerDialog(hub.server, { hub.testConnection(it) }, { settings = false }) {
        settings = false
        connect(it)
    }
    hub.diagnosis?.let { result ->
        AlertDialog(onDismissRequest = hub::dismissDiagnosis, title = { Text("Connection test") }, text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(result.server.origin)
                Check.entries.forEach { step ->
                    Text("${result.status(step)} · ${result.label(step)}",
                        color = if (step == result.step && result.failure != null) colors.error else colors.onSurface)
                }
                if (result.dnsFailed && result.step > Check.TCP) {
                    Text("DNS may be blocked by AdGuard or Android Private DNS. Tailscale can reach $HALOMIT_IP.", style = type.titleSmall)
                    if (result.offerIp) {
                        Text("This bypasses DNS but still verifies the certificate for ${result.server.host}.")
                        if (result.server.origin != hub.server.origin) Text("Changing servers clears drafts and pending retries.")
                        Button({
                            hub.dismissDiagnosis()
                            settings = false
                            connect(result.server.withIp(true))
                        }) { Text("Connect anyway by IP") }
                    }
                }
                result.verdict?.let { Text(it, style = type.titleSmall) }
            }
        }, confirmButton = { TextButton(hub::dismissDiagnosis) { Text("Close") } }, dismissButton = {
            if (result.verdict != null) TextButton({ hub.testConnection(result.server, result.afterFailure) }) { Text("Test again") }
        })
    }
    val agent = hub.selected
    val outline = rememberLazyListState()
    var dashboard by rememberSaveable { mutableStateOf(false) }
    val dashboardState = rememberLazyListState()
    BackHandler(agent != null || dashboard) {
        if (agent != null) hub.select(null) else dashboard = false
    }
    Column(Modifier.safeDrawingPadding().imePadding().fillMaxSize()) {
        BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
            val wide = maxWidth >= 840.dp
            if (dashboard && agent == null) Dashboard(hub, dashboardState) else Row(Modifier.fillMaxSize()) {
                if (wide || agent == null) {
                    Column(if (wide) Modifier.width(370.dp) else Modifier.fillMaxWidth()) {
                        Directory(hub, outline) { settings = true }
                    }
                }
                if (wide) VerticalDivider()
                if (agent != null) key(agent.id) { Conversation(hub, agent) }
                else if (wide) Placeholder(Glyph.Chat, "Your conversations", "Choose an agent or job to see its messages.")
            }
        }
        if (agent == null && !WindowInsets.isImeVisible) NavigationBar(windowInsets = WindowInsets(0)) {
            NavigationBarItem(!dashboard, { dashboard = false }, icon = { Symbol(Glyph.Chat) }, label = { Text("Agents") })
            NavigationBarItem(dashboard, { dashboard = true }, icon = { Symbol(Glyph.Graph) }, label = { Text("Dashboard") })
        }
    }
}

@Composable
private fun ServerDialog(server: Server, test: (Server) -> Unit, dismiss: () -> Unit, save: (Server) -> Unit) {
    var input by rememberSaveable { mutableStateOf(server.origin) }
    var byIp by rememberSaveable { mutableStateOf(server.byIp) }
    val parsed = Server.parse(input)?.withIp(byIp)
    AlertDialog(onDismissRequest = dismiss, title = { Text("Server") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState())) {
            OutlinedTextField(input, { input = it }, label = { Text("Base URL") },
                singleLine = true, isError = parsed == null,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                supportingText = { Text(when {
                    parsed == null -> "Enter https://hostname or https://hostname:port without a path."
                    parsed.host.all { it.isDigit() || it == '.' } || ':' in parsed.host ->
                        "Tailscale Serve requires the certificate hostname. Its IP will fail TLS."
                    else -> "Use the hostname on the HTTPS certificate."
                }) })
            if (parsed?.supportsIp == true && server.byIp) {
                Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                    Text("Connect anyway by IP ($HALOMIT_IP)", Modifier.weight(1f))
                    Switch(byIp, { byIp = it })
                }
            }
            TextButton({ parsed?.let(test) }, enabled = parsed != null) { Text("Test connection") }
            TextButton({ input = DEFAULT_SERVER; byIp = false }) { Text("Restore default") }
            if (parsed != null && parsed.origin != server.origin)
                Text("Changing servers clears drafts and pending retries.", style = type.bodySmall)
        }
    }, confirmButton = {
        TextButton({ parsed?.let(save) }, enabled = parsed != null) { Text("Save") }
    }, dismissButton = { TextButton(dismiss) { Text("Cancel") } })
}
