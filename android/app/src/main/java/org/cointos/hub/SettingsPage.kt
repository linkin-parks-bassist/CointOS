package org.cointos.hub

import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.core.content.edit
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import kotlin.math.roundToInt

@Composable
internal fun SettingsPage(hub: Hub, server: () -> Unit) {
    var system by remember { mutableStateOf(false) }
    var agent by remember { mutableStateOf<Agent?>(null) }
    if (system) ControlSheet(hub, null) { system = false }
    agent?.let { ControlSheet(hub, hub.index[it.id] ?: it) { agent = null } }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        Text("Settings", style = type.headlineMedium)
        Column(Modifier.fillMaxWidth().paperCard()
            .padding(18.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            UpdateLine()
            HorizontalDivider(color = colors.outlineVariant)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(hub.server.host, Modifier.weight(1f), style = type.bodyMedium)
                TextButton(server) { Text("Server") }
            }
        }
        Text("On this phone", style = type.titleMedium, color = colors.primary)
        MessageSettings()
        Text("On your computer", style = type.titleMedium, color = colors.primary)
        FilledTonalButton({ system = true }, Modifier.fillMaxWidth()) {
            Symbol(Glyph.Settings, size = 18)
            Spacer(Modifier.width(10.dp))
            Text("Scheduling and service health")
        }
        Disclosure("Configure an agent") {
            val agents = homeAgents(hub.agents, Filter.All, "", emptySet())
            if (agents.isEmpty()) TextButton(hub::loadRoster) { Text("Load agents") }
            else LazyColumn(Modifier.heightIn(max = 360.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(agents, key = { it.id }) { item ->
                    Row(Modifier.fillMaxWidth().clickable { agent = item }.padding(vertical = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Avatar(item, 34)
                        Column(Modifier.weight(1f)) {
                            Text(item.displayName, style = type.titleMedium)
                            AgentModel(hub.summary?.phases?.get(item.id))
                        }
                        Symbol(Glyph.Chevron, size = 18)
                    }
                }
            }
        }
    }
}

@Composable
private fun MessageSettings() {
    val context = LocalContext.current
    val prefs = context.getSharedPreferences("hub", Context.MODE_PRIVATE)
    var enabled by remember { mutableStateOf(prefs.getLong(ENABLED_AT, 0) != 0L) }
    var allowed by remember { mutableStateOf(context.canNotify()) }
    LifecycleResumeEffect(context) {
        allowed = context.canNotify()
        onPauseOrDispose { }
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        allowed = context.canNotify()
        context.syncAlerts()
    }
    Column {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Message notifications", Modifier.weight(1f), style = type.bodyLarge)
            Switch(enabled, { checked ->
                enabled = checked
                prefs.edit { putLong(ENABLED_AT, if (checked) System.currentTimeMillis() else 0L) }
                if (checked && !allowed && Build.VERSION.SDK_INT >= 33)
                    permission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
                else context.syncAlerts()
            })
        }
        Text("Hub requests checks every 10–15 seconds while the screen is on and less often during sleep. Android may delay delivery to save battery.",
            style = type.bodyMedium, color = colors.onSurfaceVariant)
        if (enabled && !allowed) TextButton({
            context.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))
        }) { Text("Notifications blocked · Open Android settings") }
    }
}

