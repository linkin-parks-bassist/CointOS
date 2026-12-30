package org.cointos.hub

import android.graphics.*
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.ui.Modifier
import androidx.lifecycle.lifecycleScope
import java.io.File
import java.util.UUID

// Isolated screenshot fixture for android/ime-test/build.sh. Seed the viewer cache
// with a synthetic landscape so the real Conversation can run without a server.
class ImeActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val server = Server.restore("https://fixture.invalid", false)
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(server, lifecycleScope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val key = "a".repeat(32)
        val folder = File(cacheDir, "chat/${UUID.nameUUIDFromBytes(server.origin.toByteArray())}/$key")
        folder.mkdirs()
        val file = File(folder, "sunset.png")
        val sky = Bitmap.createBitmap(1600, 1000, Bitmap.Config.ARGB_8888)
        Canvas(sky).apply {
            drawColor(0xffff9259.toInt())
            val paint = Paint(Paint.ANTI_ALIAS_FLAG)
            paint.color = 0xffffed95.toInt()
            drawCircle(870f, 375f, 215f, paint)
            paint.color = 0xff934058.toInt()
            drawPath(Path().apply { moveTo(0f,240f); lineTo(1300f,1000f); lineTo(0f,1000f); close() }, paint)
            paint.color = 0xff29264b.toInt()
            drawPath(Path().apply { moveTo(1600f,180f); lineTo(450f,1000f); lineTo(1600f,1000f); close() }, paint)
        }
        file.outputStream().use { sky.compress(Bitmap.CompressFormat.PNG, 100, it) }
        val image = ChatFile("/dashboard/chat/attachments/$key", file.name, file.length(), "image/png")
        hub.selected = agent
        val now = System.currentTimeMillis()
        hub.messages = listOf(
            Message("photo", agent.id, "user", "Sunset from the ridge", now, false, listOf(image)),
            Message("text", agent.id, "user", "Meet at six?", now - 60000, false))
        hub.attachReply(agent.id, hub.messages[if (intent.getBooleanExtra("image", false)) 0 else 1])
        setContent {
            MaterialTheme(colorScheme = Matte, typography = HubType) {
                Surface(Modifier.fillMaxSize().systemBarsPadding().imePadding()) {
                    Conversation(hub, agent, false, 0, true)
                }
            }
        }
    }
}
