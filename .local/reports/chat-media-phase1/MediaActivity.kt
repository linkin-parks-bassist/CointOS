package org.cointos.hub

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.ui.Modifier
import androidx.lifecycle.lifecycleScope
import java.io.File
import org.json.JSONArray

// Offline fixture: use the actual HTTP history response and curl-served original.
class MediaActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val server = Server.restore("https://fixture.invalid", false)
        val rows = JSONArray(assets.open("history.json").bufferedReader().use { it.readText() }).messages()
        val agent = Agent(rows.single().from, null, "Worker", "active", false)
        val hub = Hub(server, lifecycleScope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val image = rows.single().files.single()
        val folder = File(server.attachmentCacheRoot(this), image.url.substringAfterLast('/'))
        folder.mkdirs()
        assets.open(image.name).use { src -> File(folder, image.name).outputStream().use { src.copyTo(it) } }
        hub.selected = agent
        hub.messages = rows
        setContent {
            MaterialTheme(colorScheme = Matte, typography = HubType) {
                Surface(Modifier.fillMaxSize().systemBarsPadding().imePadding()) {
                    Conversation(hub, agent, false, 0, true)
                }
            }
        }
    }
}
