package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import androidx.activity.ComponentActivity
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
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
class InlineMediaTest {
    init {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java))
    }
    @get:Rule val compose = createComposeRule()

    private val server = Server.restore("https://fixture.invalid", false)
    private val scope = MainScope()
    private val app = RuntimeEnvironment.getApplication()
    @org.junit.After fun cleanup() { scope.cancel() }

    private fun cached(key: Char, name: String, mime: String, write: (File) -> Unit): ChatFile {
        val id = key.toString().repeat(32)
        val folder = File(server.attachmentCacheRoot(app), id).apply { mkdirs() }
        val source = File(folder, name).also(write)
        return ChatFile("/dashboard/chat/attachments/$id", name, source.length(), mime, sha256(source))
    }

    private fun show(vararg files: ChatFile) {
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(server, scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        hub.selected = agent
        hub.index = mapOf(agent.id to agent)
        hub.messages = listOf(Message("sample", agent.id, "mailbox:dashboard-chat", "Caption", 0, false, files.toList()))
        compose.setContent {
            MaterialTheme(colorScheme = Matte, typography = HubType) { Surface { Conversation(hub, agent, true) } }
        }
    }

    private fun tile(description: String, ratio: Float): SemanticsNodeInteraction {
        compose.waitUntil(5000) { compose.onAllNodesWithContentDescription(description).fetchSemanticsNodes().isNotEmpty() }
        val node = compose.onNodeWithContentDescription(description).assertIsDisplayed()
        val bounds = node.fetchSemanticsNode().boundsInRoot
        assertEquals(ratio, bounds.width / bounds.height, .02f)
        assertTrue(bounds.bottom < compose.onNodeWithText("Caption").fetchSemanticsNode().boundsInRoot.top)
        return node
    }

    private fun save(name: String) {
        compose.onNodeWithText("Save to device").assertIsDisplayed().performClick()
        compose.waitForIdle()
        val intent = shadowOf(app).nextStartedActivity
        assertEquals(android.content.Intent.ACTION_CREATE_DOCUMENT, intent.action)
        assertEquals(name, intent.getStringExtra(android.content.Intent.EXTRA_TITLE))
    }

    @Test fun imageAboveCaptionOpensViewerAndBothMenusLaunchSaveWhileDocumentsKeepCards() {
        val image = cached('a', "wide.png", "image/png") { file ->
            file.outputStream().use { Bitmap.createBitmap(100, 50, Bitmap.Config.ARGB_8888).compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
        show(image, image.copy(name = "notes.pdf", mime = "application/pdf"), image.copy(name = "site.html", mime = "text/html"))
        val photo = tile("Image wide.png", 2f)
        compose.onNodeWithText(image.name).assertDoesNotExist()
        compose.onAllNodesWithContentDescription("File").assertCountEquals(2)
        for (name in listOf("notes.pdf", "site.html")) compose.onNodeWithText(name).assertHasClickAction()
        photo.performTouchInput { click() }
        compose.onNodeWithContentDescription("Full image wide.png").assertIsDisplayed()
        compose.onNodeWithContentDescription("Close image").performClick()
        photo.performTouchInput { longClick() }
        for (label in listOf("Copy", "Reply", "Forward", "Details"))
            compose.onNodeWithText(label).assertIsDisplayed().assertHasClickAction()
        save(image.name)
        compose.onNodeWithContentDescription("Options for wide.png").performClick()
        save(image.name)
    }

    @Test fun rotatedVideoUsesSameWidthAsImageAndOffersInlinePlaybackAndViewer() {
        val video = cached('b', "clip.mp4", "video/mp4") { file ->
            file.writeText("Robolectric metadata fixture")
            fun metadata(key: Int, value: String) = org.robolectric.shadows.ShadowMediaMetadataRetriever.addMetadata(file.path, key, value)
            metadata(android.media.MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH, "360")
            metadata(android.media.MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT, "720")
            metadata(android.media.MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION, "90")
        }
        val image = cached('c', "banner.png", "image/png") { file ->
            file.outputStream().use { Bitmap.createBitmap(300, 100, Bitmap.Config.ARGB_8888).compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
        show(image, video)
        val clip = tile("Video clip.mp4", 2f)
        assertEquals(tile("Image banner.png", 3f).fetchSemanticsNode().boundsInRoot.width,
            clip.fetchSemanticsNode().boundsInRoot.width, 1f)
        compose.onNodeWithContentDescription("File").assertDoesNotExist()
        compose.onNodeWithText("Play").performClick()
        compose.onNodeWithText("Controls").assertIsDisplayed()
        clip.performTouchInput { click() }
        compose.onNodeWithContentDescription("Close video").assertIsDisplayed().performClick()
        compose.onNodeWithContentDescription("Options for clip.mp4").performClick()
        save(video.name)
    }
}
