package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.view.View
import androidx.compose.ui.platform.LocalView
import androidx.activity.ComponentActivity
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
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
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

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

    private lateinit var view: View

    private fun show(vararg files: ChatFile) {
        val agent = Agent("atlas", null, "Atlas", "active", false)
        val hub = Hub(server, scope, rosterSource = { listOf(agent) },
            summarySource = { Overview(emptyMap(), emptyList()) })
        hub.selected = agent
        hub.index = mapOf(agent.id to agent)
        hub.messages = listOf(Message("sample", agent.id, "mailbox:dashboard-chat", "Caption", 0, false, files.toList()))
        compose.setContent {
            view = LocalView.current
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

    @Test fun previewRetainsFineDetail() {
        val image = cached('d', "profile.png", "image/png") { file ->
            val bitmap = Bitmap.createBitmap(1600, 900, Bitmap.Config.ARGB_8888)
            val canvas = Canvas(bitmap)
            canvas.drawColor(0xfff4fafc.toInt())
            val ink = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xff18384a.toInt(); textSize = 64f }
            canvas.drawText("North ridge  /  elevation (m)", 80f, 110f, ink)
            ink.textSize = 36f
            for (row in 0..6) {
                val y = 210f + row * 90f
                canvas.drawText("${1600 - row * 100}", 60f, y + 12, ink)
                canvas.drawLine(170f, y, 1510f, y, ink)
            }
            for (km in 0..10) canvas.drawText("$km km", 140f + km * 130f, 820f, ink)
            ink.color = 0xff087e79.toInt()
            ink.strokeWidth = 5f
            fun height(i: Int) = 690f - i * 1.4f + 60f * kotlin.math.sin(i * .07f) + 16f * kotlin.math.sin(i * .8f)
            for (i in 0 until 325) canvas.drawLine(170f + i * 4, height(i), 174f + i * 4, height(i + 1), ink)
            file.outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }
        show(image)
        val photo = tile("Image profile.png", 16f / 9)
        val decoded = checkNotNull(chatImageCache.get(imageCacheKey(server, "sample", image, FULL_MAX_DIMENSION)))
        assertEquals(1600, decoded.width)
        assertEquals(900, decoded.height)
        assertTrue(decoded.width >= photo.fetchSemanticsNode().boundsInRoot.width)
        System.getenv("HUB_MOTION_FRAMES")?.let { dir -> compose.runOnIdle {
            val frame = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(frame))
            File(dir, "profile.png").outputStream().use { frame.compress(Bitmap.CompressFormat.PNG, 100, it) }
        } }
    }

    private fun save(file: ChatFile) {
        compose.onNodeWithText("Save to device").assertIsDisplayed().performClick()
        compose.waitForIdle()
        val activity = shadowOf(compose.activity)
        val intent = activity.nextStartedActivityForResult.intent
        assertEquals(android.content.Intent.ACTION_CREATE_DOCUMENT, intent.action)
        assertEquals(file.name, intent.getStringExtra(android.content.Intent.EXTRA_TITLE))
        assertEquals(file.mime, intent.type)
        val destination = File.createTempFile("saved", ".bin", app.cacheDir)
        compose.runOnIdle {
            val result = android.content.Intent().setData(android.net.Uri.fromFile(destination))
            activity.receiveResult(intent, android.app.Activity.RESULT_OK, result)
        }
        compose.waitUntil(5000) { destination.length() == file.size }
        assertEquals(file.sha256, sha256(destination))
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
        val options = compose.onNodeWithContentDescription("Options for wide.png")
        options.assertDoesNotExist()
        fun menu(): List<String> {
            val items = compose.onAllNodes(hasAnyAncestor(isPopup()) and hasClickAction()).fetchSemanticsNodes()
            return items.map { node -> node.config[androidx.compose.ui.semantics.SemanticsProperties.Text].single().text }
        }
        compose.onNodeWithText("Caption").performTouchInput { longClick() }
        val standard = menu()
        assertEquals(listOf("Copy", "Reply", "Forward", "Details"), standard)
        compose.onNodeWithText("Copy").performClick()
        photo.performTouchInput { longClick() }
        val inline = menu()
        assertEquals(listOf("Save to device") + standard, inline)
        save(image)
        photo.performTouchInput { click() }
        compose.onNodeWithContentDescription("Full image wide.png").assertIsDisplayed()
        options.assertIsDisplayed().performClick()
        assertEquals(inline, menu())
        save(image)
        options.performClick()
        compose.onNodeWithText("Details").performClick()
        compose.onNodeWithText("Event: sample").assertIsDisplayed()
        compose.onNodeWithText("Close").performClick()
        options.performClick()
        compose.onNodeWithText("Reply").performClick()
        compose.onNodeWithTag("Inline reply").assertIsDisplayed()
        compose.onNodeWithContentDescription("Full image wide.png").assertDoesNotExist()
        options.assertDoesNotExist()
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
        compose.onNodeWithContentDescription("Close video").assertIsDisplayed()
        compose.onNodeWithContentDescription("Options for clip.mp4").performClick()
        save(video)
    }
}
