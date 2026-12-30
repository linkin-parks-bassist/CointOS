package org.cointos.hub

import android.content.ClipData
import android.content.ClipboardManager
import android.net.Uri
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.*
import java.time.format.DateTimeFormatter

@Composable
internal fun MessageMenu(hub: Hub, message: Message, expanded: Boolean, dismiss: () -> Unit,
                         extra: @Composable () -> Unit = {}, showDraft: () -> Unit = {}) {
    val context = LocalContext.current
    var details by remember { mutableStateOf(false) }
    var forward by remember { mutableStateOf(false) }
    // Material owns popup lifetime and scale. Lift the actions as the menu opens.
    val lift by animateFloatAsState(if (expanded) 0f else 1f, tween(if (expanded) 150 else 100))
    DropdownMenu(expanded, dismiss, modifier = Modifier.graphicsLayer {
        translationY = lift * 8.dp.toPx()
    }) {
        extra()
        DropdownMenuItem({ Text("Copy") }, {
            val text = message.text.ifEmpty { message.files.joinToString("\n") { it.name } }
            context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Message", text))
            dismiss()
        })
        DropdownMenuItem({ Text("Reply") }, { dismiss(); hub.selected?.let { hub.attachReply(it.id, message); showDraft() } })
        DropdownMenuItem({ Text("Forward") }, { dismiss(); forward = true })
        DropdownMenuItem({ Text("Details") }, { dismiss(); details = true })
    }
    if (details) AlertDialog(onDismissRequest = { details = false }, title = { Text("Message details") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("${hub.participant(message.from)} → ${hub.participant(message.to)}")
                Text(local(message.at).format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss")))
                Text("Event: ${message.id}")
                message.reply?.let { Text("Reply to: ${it.id}") }
                message.files.forEach { Text("${it.name} · ${it.size} bytes") }
            }
        }, confirmButton = { TextButton({ details = false }) { Text("Close") } })
    if (forward) ForwardDialog(hub, message, showDraft) { forward = false }
}

@Composable
private fun ForwardDialog(hub: Hub, message: Message, showDraft: () -> Unit, dismiss: () -> Unit) {
    val context = LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val agents = hub.index.values.sortedBy { it.displayName }
    fun choose(agent: Agent) {
        loading = true
        scope.launch {
            // Published file IDs belong to the original event. Stage fresh copies for Send.
            val copies = mutableListOf<Pick>()
            try {
                val server = hub.server
                for (file in message.files) {
                    val source = hub.connection.cached { server.cachedAttachment(context, file) }
                    withContext(Dispatchers.IO) {
                        copies += Pick(Uri.EMPTY, name = file.name, mime = file.mime,
                            snapshot = snapshot(source.inputStream(), context.cacheDir))
                    }
                }
                val id = agent.id
                if (copies.isNotEmpty()) hub.picks[id] = (hub.picks[id].parts() + copies).bundle()!!
                if (message.text.isNotEmpty()) {
                    val draft = hub.drafts[id].orEmpty()
                    hub.drafts[id] = if (draft.isEmpty()) message.text else "$draft\n${message.text}"
                }
                dismiss()
                hub.select(agent, chat = true)
                showDraft()
            } catch (e: Exception) {
                copies.forEach { it.snapshot?.file?.delete() }
                if (e is CancellationException) throw e
                if (!e.isOutage() || !hub.connection.offline) error = "Couldn’t prepare attachments. Try again."
                loading = false
            }
        }
    }
    AlertDialog(onDismissRequest = dismiss, title = { Text("Forward to") }, text = {
        Column {
            Text("Add to a draft for review before sending.")
            error?.let { Text(it, color = colors.error) }
            if (loading) LinearProgressIndicator()
            if (agents.isEmpty()) Text("No conversations available")
            LazyColumn {
                items(agents, key = { it.id }) { agent ->
                    Column(Modifier.fillMaxWidth().clickable(enabled = !loading) { choose(agent) }.padding(vertical = 12.dp)) {
                        Text(agent.displayName)
                        Text(agent.id, style = type.labelSmall)
                        AgentModel(hub.summary?.phases?.get(agent.id))
                    }
                }
            }
        }
    }, confirmButton = { TextButton(dismiss) { Text("Cancel") } })
}
