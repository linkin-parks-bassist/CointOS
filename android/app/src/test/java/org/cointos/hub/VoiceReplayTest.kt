package org.cointos.hub

import java.io.IOException
import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class VoiceReplayTest {
    @get:Rule val folder = TemporaryFolder()

    @Test fun missingStreamReplaysOnlyUnpublishedAudio() = runBlocking {
        val pcm = ByteArray(48000) { (it % 127).toByte() }
        val path = folder.newFile().apply { writeBytes(pcm) }
        val offsets = mutableListOf<Long>()
        val sent = mutableListOf<String>()
        val ok = streamSpeech(path, { true }, { route, bytes ->
            val offset = route.substringAfter("offset=").substringBefore('&').toLong()
            offsets.add(offset)
            assertArrayEquals(pcm.copyOfRange(offset.toInt(), offset.toInt() + bytes.size), bytes)
            when (offset) {
                0L -> SpeechUpdate("Next", listOf("First"), 24000)
                32000L -> throw HttpFailure(410)
                else -> {
                    assertTrue(route.contains("replay=24000&"))
                    assertTrue(route.endsWith("start=1&finish=1"))
                    SpeechUpdate("", listOf("Next"), 48000)
                }
            }
        }, { sent.addAll(it.finals) })
        assertTrue(ok)
        assertEquals(listOf(0L, 32000L, 24000L), offsets)
        assertEquals(listOf("First", "Next"), sent)
    }

    @Test fun uncertainResponseKeepsIdentityAndFrozenBytesEvenAsRecorderGrowsAndStops() = runBlocking {
        val path = folder.newFile().apply { writeBytes(ByteArray(9600) { 1 }) }
        val routes = mutableListOf<String>()
        val sent = mutableListOf<String>()
        assertTrue(streamSpeech(path, { routes.isNotEmpty() }, { route, bytes ->
            routes.add(route)
            assertTrue(route.contains("replay=0&"))
            if (routes.size <= 3) {
                assertEquals(routes.first(), route)
                assertArrayEquals(ByteArray(9600) { 1 }, bytes)
                if (routes.size == 1) {
                    path.appendBytes(ByteArray(12000) { 2 })
                    throw IOException()
                }
                if (routes.size == 2) throw HttpFailure(409)
                SpeechUpdate("", listOf("First"), 8000, 9600)
            } else {
                assertEquals(routes.first().substringBefore('&'), route.substringBefore('&'))
                assertTrue(route.contains("offset=9600&") && route.endsWith("finish=1"))
                assertArrayEquals(ByteArray(12000) { 2 }, bytes)
                SpeechUpdate("", listOf("Second"), 21600, 21600)
            }
        }, { sent.addAll(it.finals) }))
        assertEquals(listOf("First", "Second"), sent)
        assertEquals(4, routes.size)
    }

    @Test fun restartAfterLongPhraseReplaysFromFinalNotReceivedOffset() = runBlocking {
        val path = folder.newFile().apply { writeBytes(ByteArray(146000)) }
        val routes = mutableListOf<String>()
        val published = mutableListOf<String>()
        assertTrue(streamSpeech(path, { true }, { route, bytes ->
            routes.add(route)
            val offset = route.substringAfter("offset=").substringBefore('&').toLong()
            val end = offset + bytes.size
            when (routes.size) {
                1 -> SpeechUpdate("", listOf("one"), 22000, end)
                4 -> throw HttpFailure(410)
                else -> if (end == path.length()) SpeechUpdate("", listOf("two"), end, end)
                    else SpeechUpdate("", emptyList(), 22000, end)
            }
        }, { published.addAll(it.finals) }))
        assertNotEquals(routes[3].substringBefore('&'), routes[4].substringBefore('&'))
        assertEquals(listOf("22000", "54000", "86000", "118000"),
            routes.drop(4).map { it.substringAfter("offset=").substringBefore('&') })
        assertEquals(listOf("32000", "32000", "32000", "10000"),
            routes.drop(4).map { it.substringAfter("replay=").substringBefore('&') })
        assertEquals(listOf("one", "two"), published)
    }

    @Test fun cancelWhileRequestInFlightCannotPublishLateFinal() = runBlocking {
        val sent = mutableListOf<String>()
        val entered = CompletableDeferred<Unit>()
        val resume = java.util.concurrent.CountDownLatch(1)
        val voice = Dictation(this, folder.root, { file, _ -> file.writeBytes(ByteArray(9600)); awaitCancellation() },
            { error("fallback") }, { true }, { fail(it) }) { sent.add(it) }
        voice.exchange = { _, _ ->
            entered.complete(Unit)
            withContext(Dispatchers.IO) { resume.await(3, java.util.concurrent.TimeUnit.SECONDS) }
            SpeechUpdate("", listOf("cancelled"), 9600)
        }
        voice.press()
        withTimeout(3000) { entered.await() }
        voice.drag(150f, 0f, 140f, 180f)
        voice.release()
        resume.countDown()
        withTimeout(3000) { while (folder.root.listFiles()!!.isNotEmpty()) yield() }
        assertTrue(sent.isEmpty())
        assertEquals(HoldPhase.Idle, voice.phase)
    }
}
