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
    val prefs = LocalContext.current.getSharedPreferences("hub", Context.MODE_PRIVATE)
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
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Show message previews on agent pages", Modifier.weight(1f), style = type.bodyLarge)
            Switch(hub.previews, { enabled ->
                hub.previews = enabled
                prefs.edit().putBoolean(hub.server.origin + "/previews", enabled).apply()
            })
        }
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

internal fun reading(data: JSONObject, key: String): String {
    val n = (data.opt(key) as? Number)?.toDouble()?.takeIf { it.isFinite() } ?: return "Unavailable"
    fun number(value: Double) = if (value % 1.0 == 0.0) value.toLong().toString() else "%.2f".format(value)
    return when {
        key.endsWith("_bytes") -> number(n / 1073741824.0) + " GiB"
        key.endsWith("_seconds") -> number(n) + " s"
        key.endsWith("prefill_ratio") || key == "threshold" -> "${(n * 100).roundToInt()}%"
        key.endsWith("preempt_ratio") -> number(n) + "×"
        else -> number(n)
    }
}

@Composable
private fun MetricRow(name: String, value: String) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(name, Modifier.weight(1f), style = type.bodyMedium, color = colors.onSurfaceVariant)
        Text(value, style = type.titleSmall)
    }
}

@Composable
private fun Connections(data: JSONObject) {
    val counts = data.optJSONObject("connections") ?: return
    Disclosure("Event sources and delivery") {
        listOf("subscriptions" to "Active subscriptions", "streams" to "Connected streams",
            "inboxes" to "Mailboxes", "outbound" to "Outgoing connections",
            "healthy" to "Healthy sources", "errors" to "Sources with errors",
            "unchecked" to "Awaiting a first check", "disabled" to "Disabled sources",
            "pending" to "Awaiting delivery", "uncertain" to "Delivery unconfirmed",
            "failed" to "Failed deliveries on record").forEach { (key, label) ->
            if (counts.has(key) || key in setOf("pending", "errors", "healthy"))
                MetricRow(label, counts.optInt(key).toString())
        }
        Disclosure("Source types · including disabled") {
            listOf("timer" to "Timers", "filesystem" to "File watchers", "telegram" to "Telegram",
                "startup" to "At startup", "unit_state" to "Service changes",
                "process_exit" to "Program exits", "other" to "Other sources").forEach { (key, label) ->
                if (counts.has(key)) MetricRow(label, reading(counts, key))
            }
        }
    }
}

@Composable
internal fun AgentInsights(data: JSONObject) {
    val context = data.optJSONObject("context")
    if (context != null) Disclosure("Conversation capacity") {
        val limit = context.optDouble("limit", data.optDouble("model_limit"))
        val used = context.optDouble("used")
        if (used.isFinite() && limit.isFinite() && limit > 0) {
            LinearProgressIndicator({ (used / limit).toFloat().coerceIn(0f, 1f) }, Modifier.fillMaxWidth())
            Text("${used.toLong()} of ${limit.toLong()} tokens used at last check", style = type.bodyMedium)
        } else Text("No recent usage reading", style = type.bodyMedium)
        if (context.optBoolean("held")) Text("New deliveries are held while the session changes.", color = colors.tertiary)
        MetricRow("Automatic handover threshold", if (context.optBoolean("enabled")) reading(context, "threshold") else "Off")
        Text("The controller can start a new session earlier to leave room for a reply.",
            style = type.bodySmall, color = colors.onSurfaceVariant)
        if (!context.isNull("discard")) MetricRow("Completed turns", if (context.optBoolean("discard")) "Discard" else "Keep")
        if (!context.isNull("diagnostics")) MetricRow("Diagnostic records", if (context.optBoolean("diagnostics")) "On" else "Off")
    }
    Connections(data)
    data.optJSONObject("access")?.let { access ->
        Disclosure("Workspace boundaries") {
            Text("Counts of explicit workspace rules. A zero means no rule of that type is listed.",
                style = type.bodyMedium, color = colors.onSurfaceVariant)
            listOf("filesystem_roots" to "Working folders", "read_paths" to "Read-only paths",
                "forbidden_roots" to "Excluded folders", "knowledge_read" to "Readable knowledge trees",
                "knowledge_write" to "Writable knowledge trees", "mcp" to "Tool servers").forEach { (key, label) ->
                MetricRow(label, reading(access, key))
            }
        }
    }
}

@Composable
internal fun SystemInsights(data: JSONObject) {
    data.optJSONObject("queue")?.let { queue ->
        MetricRow("Running requests", reading(queue, "running"))
        MetricRow("Waiting requests", reading(queue, "queued"))
    }
    data.optJSONObject("memory")?.let { memory ->
        Disclosure("Model memory") {
            MetricRow("In use", reading(memory, "server_used_bytes"))
            MetricRow("Limit", reading(memory, "server_limit_bytes"))
            MetricRow("Available for more work", reading(memory, "headroom_bytes"))
            Text("A negative value means the memory budget is already exceeded.", style = type.bodySmall)
        }
    }
    Connections(data)
}

@Composable
internal fun ExpertLimits(data: JSONObject) {
    Disclosure("Expert · scheduling policy") {
        Text("These limits are set on the host. Larger priority weights give work more chances to run.",
            style = type.bodyMedium, color = colors.onSurfaceVariant)
        data.optJSONObject("weights")?.let {
            MetricRow("Persistent agents", reading(it, "identities"))
            MetricRow("Interactive sessions", reading(it, "interactive"))
            MetricRow("Ephemera", reading(it, "ephemera"))
            MetricRow("Scheduled agents", reading(data, "scheduled_weight"))
        }
        data.optJSONObject("limits")?.let { limits ->
            Text("Capacity", style = type.titleMedium, color = colors.primary)
            listOf("initial_prefill_chunk_tokens" to "First read batch in tokens",
                "max_concurrent_local" to "Simultaneous requests",
                "max_local_agents" to "Shared agent slots", "max_local_exempt_agents" to "Reserved slots",
                "local_agent_min_headroom_bytes" to "Minimum free memory",
                "local_agent_preempt_ratio" to "Priority needed to interrupt",
                "local_agent_aging_seconds" to "Waiting priority interval",
                "local_agent_min_active_seconds" to "Minimum time before interruption"
            ).forEach { (key, label) -> MetricRow(label, reading(limits, key)) }
            Text("When reading dominates", style = type.titleMedium, color = colors.primary)
            listOf("local_agent_overload_window_seconds" to "Measurement window",
                "local_agent_overload_prefill_ratio" to "Reading share threshold",
                "local_agent_overload_cap" to "Reduced slot limit",
                "local_agent_overload_hold_seconds" to "Time to keep reduced limit"
            ).forEach { (key, label) -> MetricRow(label, reading(limits, key)) }
        }
    }
}
