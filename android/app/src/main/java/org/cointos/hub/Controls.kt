package org.cointos.hub

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import org.json.JSONObject
import java.net.URLEncoder
import java.util.UUID

internal data class Change(val label: String, val explanation: String, val body: JSONObject)

private fun JSONObject.labels(key: String): String? {
    val names = optJSONArray(key) ?: return null
    return List(names.length()) {
        val value = names.getString(it)
        if (value == "*") "All" else value.replace('_', ' ').displayName()
    }
        .joinToString(", ").ifBlank { null }
}

internal fun modelLabel(key: String) = key.substringAfter('/').replace('-', ' ').replace('_', ' ').displayName()

@Composable
internal fun ControlSheet(hub: Hub, agent: Agent?, dismiss: () -> Unit) {
    key(hub, agent?.id) { SettingsSheet(hub, agent, dismiss) }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SettingsSheet(hub: Hub, agent: Agent?, dismiss: () -> Unit) {
    val server = hub.server
    val route = settingsRoute(agent)
    var config by remember { mutableStateOf(agent?.let { hub.agentSettings[it.id] }) }
    var syncing by remember { mutableStateOf(config != null) }
    val state = remember { ChangeState() }
    val orientation = remember { mutableStateOf<Pair<String, String>?>(null) }
    val busy = state.busy
    val retryWipe = agent != null && agent.id in hub.pendingWipes
    var revision by remember { mutableIntStateOf(0) }
    LaunchedEffect(server, revision, busy, retryWipe) {
        if (busy || retryWipe) return@LaunchedEffect
        syncing = agent != null && config != null
        try {
            val fresh = hub.request { JSONObject(hub.paired(server, route, null)) }
            if (agent != null) hub.agentSettings[agent.id] = fresh
            config = fresh
            syncing = false
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            syncing = false
            if (e.isOutage()) {
                snapshotFlow { hub.connection.offline }.first { !it }
                revision++
                return@LaunchedEffect
            }
            state.notice = if (agent != null && config != null) "Showing saved settings. Couldn’t sync. ${e.connectionHint()}"
                else "Couldn’t load controls. ${e.connectionHint()}"
        }
    }
    val title = agent?.displayName ?: "System settings"
    ModalBottomSheet(onDismissRequest = dismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).imePadding()
            .padding(start = 22.dp, end = 22.dp, bottom = 28.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Column {
                Text(title, style = type.titleLarge)
                if (agent != null) AgentModel(hub.summary?.phases?.get(agent.id))
            }
            state.notice?.let { Text(it, style = type.bodyMedium, color = colors.secondary) }
            if (syncing && !busy) Text("Syncing settings…", style = type.bodyMedium)
            val data = config
            if (!busy && retryWipe) {
                Text("Deletion has not been confirmed. Retry the same request to finish cleanup.")
                Button({ state.submit(hub, agent, deleteChange(checkNotNull(agent))) { if (it) dismiss() } }) {
                    Text("Retry deletion")
                }
            } else if (busy || (data == null && state.notice == null)) LinearProgressIndicator(Modifier.fillMaxWidth())
            else if (data == null) TextButton({ state.notice = null; revision++ }) { Text("Try again") }
            else if (agent == null) key(data) { SchedulerEditor(data) { state.pending = it } }
            // Keep open sections and drafts mounted when the background sync completes.
            else AgentEditor(agent, data, orientation) { state.pending = it }
        }
    }
    ConfirmChange(hub, agent, state) { wiped ->
        if (wiped) dismiss() else {
            config = null
            revision++
        }
    }
}

internal class ChangeState {
    var notice by mutableStateOf<String?>(null)
    var busy by mutableStateOf(false)
    var pending by mutableStateOf<Change?>(null)

    fun submit(hub: Hub, agent: Agent?, change: Change, settled: (Boolean) -> Unit = {}) {
        if (busy) return
        pending = null
        busy = true
        notice = null
        val server = hub.server
        val route = settingsRoute(agent)
        val body = change.body
        if (agent != null) {
            hub.agentSettings.remove(agent.id)
            val id = if (body.optString("action") == "wipe") {
                hub.pendingWipes.getOrPut(agent.id) { UUID.randomUUID().toString() }
            } else UUID.randomUUID().toString()
            body.put("id", id)
        }
        hub.controlScope.launch {
            var wiped = false
            try {
                val response = try {
                    hub.request { hub.paired(server, route, body) }
                } catch (e: HttpFailure) {
                    if (e.status != 503 || agent == null) throw e
                    delay(500)
                    hub.request { hub.paired(server, route, body) }
                }
                if (agent != null) check(JSONObject(response).getBoolean("accepted"))
                wiped = agent != null && body.optString("action") == "wipe"
                if (wiped) hub.wiped(checkNotNull(agent)) else {
                    notice = if (agent == null) "Scheduler updated." else "${change.label} request accepted."
                    hub.loadRoster()
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (e is HttpFailure && e.status == 400 && body.optString("action") == "wipe")
                    agent?.let { hub.pendingWipes.remove(it.id) }
                notice = if (e is HttpFailure && e.status == 400)
                    "The controller declined this change. Check the current settings and agent status."
                else "The result is unknown. Check the current state before retrying."
            } finally {
                busy = false
                settled(wiped)
            }
        }
    }
}

private fun settingsRoute(agent: Agent?) =
    if (agent == null) "scheduler" else "settings?to=" + URLEncoder.encode(agent.id, "UTF-8")

@Composable
internal fun ConfirmChange(hub: Hub, agent: Agent?, state: ChangeState, onSettled: (Boolean) -> Unit = {}) {
    val title = agent?.displayName ?: "System settings"
    state.pending?.let { change ->
        AlertDialog(onDismissRequest = { state.pending = null },
            title = { Text("${change.label} · $title") },
            text = { Text(change.explanation, Modifier.verticalScroll(rememberScrollState())) },
            dismissButton = { TextButton({ state.pending = null }) { Text("Cancel") } },
            confirmButton = { Button({
                state.submit(hub, agent, change, onSettled)
            }) { Text(change.label) } })
    }
}

@Composable
internal fun Disclosure(title: String, content: @Composable ColumnScope.() -> Unit) {
    var open by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        HorizontalDivider(color = colors.outlineVariant.copy(alpha = .5f))
        Row(Modifier.fillMaxWidth().clickable { open = !open }.heightIn(min = 48.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text(title, Modifier.weight(1f), style = type.titleMedium)
            Symbol(if (open) Glyph.Down else Glyph.Chevron, if (open) "Collapse" else "Expand")
        }
        androidx.compose.animation.AnimatedVisibility(open) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp), content = content)
        }
    }
}

internal fun Agent.workChange() = if (state in setOf("paused", "stopped"))
    Change("Resume", "Allow this agent to continue working.", JSONObject().put("action", "resume"))
else Change("Pause", "Pause only this agent. Its ephemeral agents can keep working.", JSONObject().put("action", "pause"))

private fun deleteChange(agent: Agent) = Change("Delete permanently",
    "Permanently delete ${agent.displayName} and all dependent jobs? " +
        "Their managed sessions, transcripts and records will be erased. This cannot be undone.",
    JSONObject().put("action", "wipe"))

internal fun orientationChange(source: String, revision: String) = Change(
    "Save orientation", "Replace where/am/i.md for the next startup?\n\n$source",
    JSONObject().put("action", "orientation").put("source", source).put("revision", revision))

@Composable
internal fun AgentEditor(agent: Agent, data: JSONObject,
                         orientation: MutableState<Pair<String, String>?> = remember { mutableStateOf(null) },
                         change: (Change) -> Unit) {
    val persistent = data.optBoolean("persistent")
    fun request(action: String) = JSONObject().put("action", action)
    @Composable fun heading(title: String) {
        Text(title, style = type.titleMedium, color = colors.primary)
    }
    data.optJSONObject("orientation")?.let { leaf ->
        val source = leaf.getString("source")
        var draft by orientation
        val revision = leaf.getString("revision")
        LaunchedEffect(revision) { if (draft?.first == source) draft = null }
        Disclosure("Orientation") {
            OutlinedTextField(draft?.first ?: source, {
                draft = it to (draft?.second ?: revision)
            }, Modifier.fillMaxWidth(), label = { Text("where/am/i.md") }, minLines = 5, maxLines = 14)
            if (draft != null && draft?.second != revision) {
                Text("Orientation changed on the server. Copy your edits before reloading.")
                TextButton({ draft = null }) { Text("Reload orientation") }
            }
            Button({ draft?.let { change(orientationChange(it.first, it.second)) } },
                enabled = draft?.second == revision && draft?.first != source) { Text("Save orientation") }
        }
    }
    heading("Work")
    val work = agent.workChange()
    FilledTonalButton({ change(work) }) { Text(work.label) }
    if (persistent) {
        if (data.optBoolean("models_unavailable")) Text("Task delegation choices are temporarily unavailable.")
        Disclosure("Delegate a task") {
            var task by remember { mutableStateOf("") }
            var model by remember { mutableStateOf("") }
            OutlinedTextField(task, { task = it }, Modifier.fillMaxWidth(), label = { Text("What should the new agent do?") },
                minLines = 3, maxLines = 8)
            val choices = data.optJSONArray("delegation")
            if (choices != null && choices.length() > 0) {
                Text("Model: " + model.takeIf { it.isNotEmpty() }?.let(::modelLabel).orEmpty().ifBlank { "Automatic" })
                Disclosure("Choose a model for this task") {
                    var query by remember { mutableStateOf("") }
                    OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth(), singleLine = true,
                        label = { Text("Find a model or provider") })
                    TextButton({ model = "" }) { Text("Automatic") }
                    val matches = remember(choices, query) {
                        if (query.isEmpty()) null else (0 until choices.length()).filter { i ->
                            val id = choices.getString(i)
                            id.contains(query, true) || modelLabel(id).contains(query, true)
                        }
                    }
                    fun choice(i: Int) = choices.getString(matches?.get(i) ?: i)
                    LazyColumn(Modifier.heightIn(max = 224.dp)) {
                        items(matches?.size ?: choices.length(), key = ::choice) { i ->
                            val id = choice(i)
                            TextButton({ model = id }, enabled = model != id) {
                                Text(modelLabel(id) + if ('/' in id) " · " + id.substringBefore('/').displayName() else "")
                            }
                        }
                    }
                }
            }
            Button({ change(Change("Start agent", (if (model.isEmpty()) "Automatic" else modelLabel(model)) + "\n\n" + task,
                request("delegate").put("task", task).apply { if (model.isNotEmpty()) put("model", model) })) },
                enabled = task.isNotBlank()) { Text("Start an ephemeral agent") }
        }
        heading("Schedule")
        val schedules = data.optJSONArray("schedules")
        if (schedules != null && schedules.length() > 0) Disclosure("Manage schedules") {
            LazyColumn(Modifier.heightIn(max = 360.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(schedules.length(), key = { schedules.getJSONObject(it).getString("id") }) { i ->
                    val item = schedules.getJSONObject(i)
                    val pausedSchedule = item.getBoolean("paused")
                    val label = if (pausedSchedule) "Resume schedule" else "Pause schedule"
                    val purpose = item.getString("purpose")
                    Text(purpose, style = type.titleMedium)
                    Text((if (pausedSchedule) "Paused · " else "") + item.getString("timing"),
                        style = type.bodyMedium, color = colors.onSurfaceVariant)
                    OutlinedButton({
                        change(Change(label, purpose + if (pausedSchedule) "\nMissed runs may start now."
                            else "\nThis also cancels pending deliveries.",
                            request(if (pausedSchedule) "resume_schedule" else "pause_schedule")
                                .put("schedule", item.getString("id"))))
                    }) { Text(label) }
                }
            }
        }
        Disclosure("Automatic check-ins") {
            var editedWake by remember { mutableStateOf<Boolean?>(null) }
            var editedBudget by remember { mutableStateOf<String?>(null) }
            val wake = editedWake ?: data.getBoolean("wake")
            val budget = editedBudget ?: data.getInt("budget").toString()
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Check for work without a message", Modifier.weight(1f))
                Switch(wake, { editedWake = it })
            }
            NumberField("Maximum per day", budget) { editedBudget = it }
            Text("${data.optInt("used")} check-ins in the past 24 hours", style = type.bodySmall)
            Button({
                change(Change("Save check-ins", if (wake) "Allow up to $budget checks per day." else "Turn off automatic checks.",
                    request("wake").put("enabled", wake).put("budget", budget.toInt())))
            }, enabled = budget.toIntOrNull() in 0..1440) { Text("Save") }
        }
        heading("Resources")
        Disclosure("Local scheduling") {
            if (!data.isNull("priority")) Text("Configured priority weight: ${reading(data, "priority")}")
            val exempt = data.getBoolean("local_exempt")
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Use a reserved local slot", Modifier.weight(1f))
                Switch(exempt, { value ->
                    change(Change("Change slot", if (value) "Use the reserved pool for local inference." else "Return to the shared local pool.",
                        request("local_exempt").put("enabled", value)))
                })
            }
        }
    }
    heading("Usage and access")
    AgentInsights(data)
    Disclosure("Workspace and permissions") {
        Text("Workspace: ${data.getString("station")}")
        if (!data.isNull("network")) Text(if (data.getBoolean("network")) "Internet access allowed" else "No internet access")
        Text("Model providers: " + if (data.isNull("providers")) "Any" else data.labels("providers") ?: "None")
        Text(if (data.optBoolean("compaction")) "Long conversations can be summarised" else "Conversation summaries off")
        data.labels("stations")?.let { Text("Delegation workspaces: $it") }
        data.labels("servers")?.let { Text("Tool connections: $it") }
        data.labels("tools")?.let { Text("Workspace tools: $it", style = type.bodyMedium) }
        data.labels("agent_tools")?.let { Text("Agent actions: $it", style = type.bodyMedium) }
        data.optJSONObject("history")?.let {
            if (it.has("max_events")) Text("Recent events kept in context: ${it.getInt("max_events")}")
            if (it.has("trim_events")) Text("Events retained after trimming: ${it.getInt("trim_events")}")
        }
    }
    heading("Pause or stop work")
    OutlinedButton({
        change(Change("Pause together", "Pause this agent and the agents it supervises.",
            request("pause").put("children", true)))
    }) { Text("Pause with supervised agents") }
    if (agent.state != "stopped") OutlinedButton({
        change(Change("Stop", "Stop this agent until you resume it. It won’t wake for messages.", request("stop")))
    }) { Text("Stop agent", color = colors.error) }
    Button({ change(deleteChange(agent)) }, modifier = Modifier.fillMaxWidth(), colors = ButtonDefaults.buttonColors(
        containerColor = colors.error, contentColor = colors.onError)) { Text("Delete") }
}

@Composable
private fun NumberField(label: String, value: String, set: (String) -> Unit) {
    OutlinedTextField(value, set, Modifier.fillMaxWidth(), label = { Text(label) }, singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal))
}

@Composable
private fun SchedulerEditor(data: JSONObject, change: (Change) -> Unit) {
    SystemInsights(data)
    if (!data.optBoolean("available")) Text("The scheduler is unavailable.")
    else Disclosure("Adjust batch size and turn length") {
        var write by remember { mutableStateOf(data.optInt("chunk_tokens").toString()) }
        var read by remember { mutableStateOf(data.optInt("read_chunk_tokens").toString()) }
        var slice by remember { mutableStateOf(data.optString("slice_seconds")) }
        Text("Smaller batches let agents take turns more often. A longer turn gives each agent more time before switching.",
            style = type.bodyMedium, color = colors.onSurfaceVariant)
        NumberField("Tokens generated per step", write) { write = it }
        NumberField("Tokens read per step", read) { read = it }
        NumberField("Seconds per turn", slice) { slice = it }
        val edits = schedulerEdits(data, write, read, slice)
        if (edits == null) Text("Use positive whole numbers for tokens and a positive duration.", color = colors.error)
        else if (!data.optBoolean("can_control")) Text("The active model doesn’t support scheduler changes.")
        Row(verticalAlignment = Alignment.CenterVertically) {
            Button({
                edits?.let { change(Change("Apply", "Changes for all local agents:\n\n${it.second}", it.first)) }
            }, enabled = data.optBoolean("can_control") && edits != null && edits.first.length() > 0) {
                Text("Review changes")
            }
            TextButton({
                write = data.optInt("chunk_tokens").toString()
                read = data.optInt("read_chunk_tokens").toString()
                slice = data.optString("slice_seconds")
            }) { Text("Reset") }
        }
    }
    Disclosure("Advanced · host settings") {
        if (!data.isNull("retention")) Text("Ephemeral agent records kept for ${data.optLong("retention") / 3600.0} hours")
        if (!data.isNull("source_interval")) Text("Check event sources every ${data.optDouble("source_interval")} seconds")
        Text(if (data.optBoolean("local_controls")) "Local dashboard controls enabled" else "Dashboard controls require sign-in")
        if (!data.isNull("default_model")) Text("Default local model: ${modelLabel(data.getString("default_model"))}")
        data.labels("reserved")?.let { Text("Reserved models: $it") }
        data.labels("excluded")?.let { Text("Providers excluded from delegation: $it") }
        ExpertLimits(data)
    }
}

// Only transmit changed fields so another operator's unrelated edits survive.
internal fun schedulerEdits(data: JSONObject, write: String, read: String, slice: String): Pair<JSONObject, String>? {
    val generated = write.toIntOrNull()?.takeIf { it > 0 } ?: return null
    val input = read.toIntOrNull()?.takeIf { it > 0 } ?: return null
    val seconds = slice.replace(',', '.').toDoubleOrNull()?.takeIf { it.isFinite() && it > 0 } ?: return null
    val changes = JSONObject()
    val summary = mutableListOf<String>()
    fun edit(key: String, label: String, next: Number) {
        if (data.optDouble(key) == next.toDouble()) return
        changes.put(key, next)
        summary += "$label: ${data.optString(key)} → $next"
    }
    edit("chunk_tokens", "Tokens generated", generated)
    edit("read_chunk_tokens", "Tokens read", input)
    edit("slice_seconds", "Seconds per turn", seconds)
    return changes to summary.joinToString("\n")
}
