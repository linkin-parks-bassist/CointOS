package org.cointos.hub

import android.content.ComponentName
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.View
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.*
import androidx.compose.material3.Surface
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.io.File
import java.io.IOException
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.*
import okhttp3.OkHttpClient
import org.junit.*
import org.junit.Assert.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "w390dp-h800dp-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class LiveVoiceTest {
    private val app = RuntimeEnvironment.getApplication()
    init { shadowOf(app.packageManager).addActivityIfNotPresent(ComponentName(app, ComponentActivity::class.java)) }
    @get:Rule val compose = createComposeRule()
    @get:Rule val cache = TemporaryFolder()

    @Test fun lockedPreviewReplacesWordsAndPauseSendsBeforeRelease() {
        val fixture = System.getenv("HUB_SPEECH_FIXTURE")?.let { File(it).readBytes() }
        val server = Server.restore("https://fixture.invalid", false)
        val scope = MainScope()
        val hub = Hub(server, scope, rosterSource = { emptyList() }, summarySource = { throw IOException() })
        val sent = mutableListOf<String>()
        val onset = AtomicLong()
        val finished = CompletableDeferred<Unit>()
        lateinit var view: View
        val voice = Dictation(scope, cache.root, { file, stopped ->
            withContext(Dispatchers.IO) {
                val bytes = fixture ?: ByteArray(48000)
                file.outputStream().use { out ->
                    onset.set(System.nanoTime())
                    for (i in bytes.indices step 640) {
                        val end = minOf(i + 640, bytes.size)
                        val target = onset.get() + end * 31250L
                        Thread.sleep(((target - System.nanoTime()) / 1000000).coerceAtLeast(0))
                        out.write(bytes, i, end - i)
                    }
                }
                finished.complete(Unit)
                while (!stopped()) delay(10)
            }
        }, { error("file fallback") }, { true }, { fail(it) }) { sent.add(it) }
        val local = OkHttpClient.Builder().addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().url("http://127.0.0.1:38127/dashboard/chat/paired").build())
        }.build()
        voice.exchange = { route, pcm ->
            if (fixture != null) hub.request { server.speechChunk(route, pcm, local) }.also { println("$route: $it") }
            else {
                val offset = route.substringAfter("offset=").substringBefore('&').toLong()
                when {
                    route.endsWith("finish=1") -> SpeechUpdate("", listOf("Bring the folder"), offset + pcm.size)
                    offset < 9600 -> SpeechUpdate("Check", emptyList(), 0)
                    offset < 19200 -> SpeechUpdate("Check the calendar", emptyList(), 0)
                    offset < 28800 -> SpeechUpdate("", listOf("Check the calendar"), 28800)
                    else -> SpeechUpdate("Bring the folder", emptyList(), 28800)
                }
            }
        }
        // Compose advances its frame clock, but delay() on Android Main uses the Looper.
        fun awaitAudio(timeout: Long, condition: () -> Boolean) {
            compose.waitUntil(timeout) {
                shadowOf(android.os.Looper.getMainLooper()).idleFor(java.time.Duration.ofMillis(20))
                condition()
            }
        }
        fun capture(name: String) {
            val text = voice.partial
            compose.onNodeWithText(text).assertIsDisplayed()
            compose.runOnIdle {
                val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(bitmap))
                val elapsed = (System.nanoTime() - onset.get()) / 1000000
                println("$name rendered $elapsed ms: $text; sent=$sent")
                System.getenv("HUB_MOTION_FRAMES")?.let {
                    File(it, "live-$name.png").outputStream().use { stream -> bitmap.compress(Bitmap.CompressFormat.PNG, 100, stream) }
                }
            }
        }
        try {
            compose.setContent {
                view = LocalView.current
                HubTheme { Surface { Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) {
                    Composer(hub, "a", dictation = voice) { fail("manual send") }
                } } }
            }
            compose.onNodeWithTag("Composer mic").performTouchInput { down(center); moveBy(Offset(0f, -300f)); up() }
            compose.onNodeWithText("Tap the mic to stop").assertDoesNotExist()
            compose.onNodeWithContentDescription("Stop and send").assertIsDisplayed()
            awaitAudio(6000) { voice.partial.isNotBlank() }
            capture("first")
            awaitAudio(6000) { voice.partial.contains("calendar", true) }
            capture("longer")
            awaitAudio(9000) { sent.isNotEmpty() && voice.partial.contains("folder", true) }
            assertEquals(HoldPhase.Locked, voice.phase)
            assertEquals(1, sent.size)
            assertTrue(sent.first().contains("calendar", true))
            capture("next")
            awaitAudio(5000) { finished.isCompleted }
            compose.onNodeWithContentDescription("Stop and send").performClick()
            awaitAudio(6000) { !voice.listening }
            println("finals=$sent")
            assertEquals(2, sent.size)
            assertTrue(sent.last().contains("folder", true))
            assertEquals("", voice.partial)
        } finally { voice.cancel(); hub.close(); scope.cancel() }
    }

    @Test fun reconnectResendsSameSubmissionWithoutAnotherGesture() = runBlocking {
        val attempts = mutableListOf<Submission>()
        val accepted = mutableSetOf<String>()
        val done = CompletableDeferred<String>()
        val drafts = VoiceDrafts(this, "https://outage.invalid", app, { message ->
            attempts.add(message)
            accepted.add(message.id)
            if (attempts.size == 1) throw IOException("accepted but response lost")
            message.id
        }, { error("upload") }) { _, id -> done.complete(id) }
        val body = Submission("a", "A draft that should survive a network outage")
        drafts.enqueue(body, null)
        yield()
        assertEquals(body.text, drafts.waiting["a"])
        assertEquals(body.id, withTimeout(3000) { done.await() })
        assertEquals(listOf(body, body), attempts)
        assertEquals(setOf(body.id), accepted)
        assertNull(drafts.waiting["a"])
    }

    @Test fun missingReceiptSurvivesRestartWithSameIdAndPreservesPauseOrder() = runBlocking {
        val first = Submission("a", "First sentence", replyTo = "quoted")
        val second = Submission("a", "Next sentence")
        val attempts = mutableListOf<Submission>()
        val origin = "https://fixture.invalid"
        val worker = CoroutineScope(coroutineContext + SupervisorJob())
        val drafts = VoiceDrafts(worker, origin, app, { attempts.add(it); throw IOException() }, { error("upload") }) { _, _ -> }
        drafts.enqueue(first, null)
        drafts.enqueue(second, null)
        withTimeout(3000) { while (drafts.waiting["a"] == null) yield() }
        assertEquals(first.text, drafts.waiting["a"])
        worker.cancel()
        val received = mutableListOf<String>()
        VoiceDrafts(this, origin, app, { attempts.add(it); it.id }, { error("upload") }) { _, id -> received.add(id) }
        withTimeout(3000) { while (received.size != 2) yield() }
        assertEquals(listOf(first, first, second), attempts)
        assertEquals(listOf(first.id, second.id), received)
        Unit
    }
}
