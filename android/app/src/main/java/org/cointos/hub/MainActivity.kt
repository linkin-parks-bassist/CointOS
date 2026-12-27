package org.cointos.hub

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import java.text.DateFormat
import java.util.Date

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            MaterialTheme(colorScheme = if (isSystemInDarkTheme()) darkColorScheme() else lightColorScheme()) {
                Surface(Modifier.fillMaxSize()) { Screen() }
            }
        }
    }
}

private fun time(ms: Long) = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date(ms))

@Composable
private fun Screen(hub: Hub = viewModel()) {
    val agent = hub.selected
    val outline = rememberLazyListState()
    BackHandler(agent != null) { hub.select(null) }
    Column(Modifier.safeDrawingPadding().imePadding().padding(horizontal = 16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (agent != null) TextButton({ hub.select(null) }) { Text("Back") }
            Text(agent?.title ?: "CointOS Hub", Modifier.weight(1f), style = MaterialTheme.typography.titleLarge, maxLines = 2)
            TextButton(hub::refresh, enabled = !hub.loading) { Text("Refresh") }
        }
        Text(hub.status, style = MaterialTheme.typography.bodySmall)
        if (agent == null) Outline(hub, outline) else key(agent.id) { Conversation(hub, agent) }
    }
}

@Composable
private fun Outline(hub: Hub, state: LazyListState) {
    val summary = hub.summary
    var showArchived by remember { mutableStateOf(false) }
    LazyColumn(state = state, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item { Text("Upcoming", style = MaterialTheme.typography.titleMedium) }
        if (summary == null) item { Text(if (hub.loading) "Loading…" else "Schedules and phases unavailable. Check host support for chat/overview.") }
        else if (summary.timers.isEmpty()) item { Text("No upcoming schedules") }
        else items(summary.timers.take(8)) { timer ->
            Text("${timer.due?.let(::time) ?: "No time yet"} · ${timer.label}\n${timer.id}", style = MaterialTheme.typography.bodyMedium)
        }
        item {
            HorizontalDivider()
            Text("Agents & jobs", style = MaterialTheme.typography.titleLarge)
            if (summary != null) Text("Identity phases: actual / desired", style = MaterialTheme.typography.bodySmall)
            TextButton({ showArchived = !showArchived }) { Text(if (showArchived) "Hide archived jobs" else "Show archived jobs") }
        }
        items(hub.agents.filter { showArchived || !it.first.archived }, key = { "agent:${it.first.id}" }) { (agent, depth) ->
            Card(onClick = { hub.select(agent) }, modifier = Modifier.fillMaxWidth().padding(start = (12 * depth.coerceAtMost(6)).dp)) {
                Column(Modifier.padding(12.dp)) {
                    Text(agent.title, style = MaterialTheme.typography.titleMedium)
                    Text(summary?.phases?.get(agent.id) ?: agent.state, color = MaterialTheme.colorScheme.primary)
                    agent.parent?.let { Text("Job of $it", style = MaterialTheme.typography.bodySmall) }
                }
            }
        }
    }
}

@Composable
private fun ColumnScope.Conversation(hub: Hub, agent: Agent) {
    val id = agent.id
    Text("$id · ${agent.state}", style = MaterialTheme.typography.labelMedium)
    if (agent.archived) Text("Archived · sending may create a successor.")
    LazyColumn(Modifier.weight(1f).fillMaxWidth(), reverseLayout = true, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        items(hub.messages.asReversed(), key = { it.id }) { message ->
            val colors = MaterialTheme.colorScheme
            Card(colors = CardDefaults.cardColors(containerColor = if (message.mine) colors.primaryContainer else colors.surfaceVariant)) {
                Column(Modifier.padding(12.dp)) {
                    Text("${message.from} → ${message.to} · ${time(message.at)}", style = MaterialTheme.typography.labelSmall)
                    SelectionContainer { Text(message.text) }
                }
            }
        }
        if (hub.messages.isEmpty() && !hub.loading) item { Text("No messages loaded") }
    }
    hub.receipts[id]?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
    Row(verticalAlignment = Alignment.CenterVertically) {
        val draft = hub.drafts[id].orEmpty()
        val ready = hub.sending[id] != true
        OutlinedTextField(draft, { hub.drafts[id] = it }, Modifier.weight(1f), enabled = ready,
            label = { Text("Message") }, maxLines = 5)
        Button({ hub.send(id) }, enabled = ready && draft.isNotBlank()) { Text("Send") }
    }
}
