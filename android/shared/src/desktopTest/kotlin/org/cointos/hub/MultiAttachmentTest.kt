package org.cointos.hub

import java.io.File
import java.io.IOException
import java.nio.file.Files
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import org.junit.Assert.*
import org.junit.Test

class MultiAttachmentTest {
    private fun newPick(dir: File, name: String, content: String): Pick {
        val file = File(dir, name).apply { writeText(content) }
        return Pick(
            uri = parsePlatformUri(file.absolutePath),
            name = name,
            mime = "text/plain",
            snapshot = snapshot(file.inputStream(), dir),
        )
    }

    private fun withTempDir(block: (File) -> Unit) {
        val dir = Files.createTempDirectory("cointos-multi-attachment-test").toFile()
        try {
            block(dir)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun appendAndRemovePreserveOrderAndOtherParts() = withTempDir { dir ->
        val one = newPick(dir, "one.txt", "first")
        val two = newPick(dir, "two.txt", "second")
        val three = newPick(dir, "three.txt", "third")

        val combined = one.appendAttachment(two).appendAttachment(three)
        assertEquals(listOf("one.txt", "two.txt", "three.txt"), combined.parts().map { it.name })
        assertEquals(listOf("one.txt", "two.txt"), combined.removeAttachment(2).parts().map { it.name })
        assertEquals(listOf("one.txt", "three.txt"), combined.removeAttachment(1).parts().map { it.name })
        assertNull(combined.removeAttachment(0).removeAttachment(0).removeAttachment(0))
    }

    @Test
    fun hubAttachPickAppendsAndRemovePickDeletesOnlyChosenSnapshot() = runBlocking {
        withTempDir { dir ->
            val hub = Hub(Server.restore(null, false), this,
                rosterSource = { emptyList() }, summarySource = { throw IOException() })
            try {
                val one = newPick(dir, "one.txt", "first")
                val two = newPick(dir, "two.txt", "second")
                hub.attachPick("a", one)
                hub.attachPick("a", two)
                assertEquals(listOf("one.txt", "two.txt"), hub.picks["a"].parts().map { it.name })

                val firstSnapshot = one.snapshot!!.file
                val secondSnapshot = two.snapshot!!.file
                hub.removePick("a", 0)
                assertEquals(listOf("two.txt"), hub.picks["a"].parts().map { it.name })
                assertFalse("removed snapshot is discarded", firstSnapshot.exists())
                assertTrue("other snapshot remains attached", secondSnapshot.exists())

                hub.removePick("a", 0)
                assertNull(hub.picks["a"])
                assertFalse("last snapshot is discarded", secondSnapshot.exists())
            } finally {
                hub.close()
            }
        }
    }

    @Test
    fun sendUploadsAndEncodesEveryAttachedPart() = runBlocking {
        val dir = Files.createTempDirectory("cointos-multi-upload-test").toFile()
        val hub = Hub(Server.restore(null, false), this,
            rosterSource = { emptyList() }, summarySource = { throw IOException() })
        try {
            withTimeout(3000) {
                val one = newPick(dir, "one.txt", "first")
                val two = newPick(dir, "two.txt", "second")
                val three = newPick(dir, "three.txt", "third")
                hub.attachPick("a", one)
                hub.attachPick("a", two)
                hub.attachPick("a", three)
                hub.drafts["a"] = "Three files"

                val uploaded = mutableListOf<String>()
                val published = CompletableDeferred<Submission>()
                val urlById = mapOf(
                    "one.txt" to "/dashboard/chat/attachments/" + "a".repeat(32),
                    "two.txt" to "/dashboard/chat/attachments/" + "b".repeat(32),
                    "three.txt" to "/dashboard/chat/attachments/" + "c".repeat(32),
                )
                hub.send("a", upload = { part ->
                    val name = part.name!!
                    uploaded += name
                    ChatFile(
                        url = urlById.getValue(name),
                        name = name,
                        size = part.snapshot!!.length,
                        mime = part.mime ?: "application/octet-stream",
                    )
                }, publish = { body ->
                    published.complete(body)
                    "event-1"
                })
                while (hub.sending["a"] == true) yield()
                assertEquals(listOf("one.txt", "two.txt", "three.txt"), uploaded)
                val body = published.await()
                assertEquals(
                    "Three files\n${urlById.getValue("one.txt")}\n" +
                        "${urlById.getValue("two.txt")}\n${urlById.getValue("three.txt")}",
                    body.text,
                )
                assertEquals("event-1", hub.receipts["a"])
                assertFalse(one.snapshot!!.file.exists())
                assertFalse(two.snapshot!!.file.exists())
                assertFalse(three.snapshot!!.file.exists())
            }
        } finally {
            hub.close()
            dir.deleteRecursively()
        }
    }
}
