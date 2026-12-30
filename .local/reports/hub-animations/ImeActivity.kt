package org.cointos.hub
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.ui.Modifier
import androidx.lifecycle.lifecycleScope

class ImeActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val agent = Agent("sample", null, "Sample", "active", false, "Plan the next workshop")
        val hub = Hub(Server.restore(null, false), lifecycleScope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        hub.messages = listOf(Message("m", agent.id, "user", "The agenda is ready.", 0, false))
        setContent { MaterialTheme { Surface(Modifier.fillMaxSize().systemBarsPadding()) { AgentPage(hub, agent) } } }
    }
}
