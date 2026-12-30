package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w360dp-h740dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class InlinePhotoReplyTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    @Test fun thumbnailAndDraftShareComposerUntilDismissal() {
        val scope = MainScope()
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val server = Server.restore("https://fixture.invalid", false)
        val hub = Hub(server, scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val key = "9".repeat(32)
        val folder = File(server.attachmentCacheRoot(RuntimeEnvironment.getApplication()), key).apply { mkdirs() }
        val source = File("../../cointos/chat-192.png").copyTo(File(folder, "hub.png"), overwrite = true)
        val photo = ChatFile("/dashboard/chat/attachments/$key", source.name, source.length(), "image/png", sha256(source))
        val original = Message("photo", agent.id, "mailbox:dashboard-chat", "How does the new icon look?", 0, false, listOf(photo))
        lateinit var view: View
        try {
            hub.selected = agent
            hub.index = mapOf(agent.id to agent)
            hub.messages = listOf(original)
            hub.attachReply(agent.id, original)
            hub.drafts[agent.id] = "I like the contrast."
            compose.setContent {
                view = LocalView.current
                MaterialTheme(colorScheme = Matte, typography = HubType) {
                    Surface { Conversation(hub, agent, false, 0, true) }
                }
            }
            val thumbnail = hasContentDescription(photo.name) and hasAnyAncestor(hasTestTag("Inline reply"))
            compose.waitUntil(5000) { compose.onAllNodes(thumbnail).fetchSemanticsNodes().size == 1 &&
                compose.onAllNodesWithContentDescription("Image hub.png").fetchSemanticsNodes().size == 1 }
            compose.onNode(thumbnail).assertIsDisplayed()
            val input = compose.onNodeWithContentDescription("Message")
            val typing = input.fetchSemanticsNode().boundsInRoot
            System.getenv("HUB_MOTION_FRAMES")?.let { dir ->
                compose.runOnIdle {
                    val image = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                    view.draw(Canvas(image))
                    File(dir, "photo.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
                }
            }
            compose.onNodeWithContentDescription("Cancel reply").performClick()
            compose.waitForIdle()
            compose.onNodeWithTag("Inline reply").assertDoesNotExist()
            assertEquals(typing, input.fetchSemanticsNode().boundsInRoot)
            assertEquals("I like the contrast.", hub.drafts[agent.id])
            compose.onNodeWithContentDescription("Image hub.png").assertIsDisplayed()
        } finally {
            scope.cancel()
        }
    }
}
