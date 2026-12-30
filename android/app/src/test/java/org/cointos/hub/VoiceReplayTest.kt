package org.cointos.hub

import java.io.IOException
import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class VoiceReplayTest {
    @get:Rule val folder = TemporaryFolder()

    @Test fun lostChunkResponseReplaysOnlyUnpublishedAudio() = runBlocking {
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
                32000L -> throw IOException("controller lost the response")
                else -> {
                    assertTrue(route.endsWith("start=1&finish=1"))
                    SpeechUpdate("", listOf("Next"), 48000)
                }
            }
        }, { sent.addAll(it.finals) })
        assertTrue(ok)
        assertEquals(listOf(0L, 32000L, 24000L), offsets)
        assertEquals(listOf("First", "Next"), sent)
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
