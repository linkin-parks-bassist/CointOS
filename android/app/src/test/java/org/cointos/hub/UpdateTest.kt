package org.cointos.hub

import java.io.File
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class UpdateTest {
    @get:Rule val cache = TemporaryFolder()
    private val hash = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    private val manifest = JSONObject().put("versionCode", 8).put("versionName", "0.8")
        .put("size", 3).put("sha256", hash)

    @Test fun strictlyNewerOnly() {
        assertNull(AppUpdate.newer(manifest.toString(), 9))
        assertNull(AppUpdate.newer(manifest.toString(), 8))
        assertEquals(3L, AppUpdate.newer(manifest.toString(), 7)!!.size)
    }

    @Test fun malformedIsRejected() {
        for (raw in listOf("{", "{}", "null")) {
            assertTrue(runCatching { AppUpdate.newer(raw, 7) }.isFailure)
        }
        for ((key, value) in listOf("versionCode" to "8", "versionCode" to 8.1,
            "versionCode" to Long.MAX_VALUE, "versionName" to "", "size" to -1,
            "sha256" to "../${hash.take(61)}", "sha256" to hash.drop(1))) {
            val raw = JSONObject(manifest.toString()).put(key, value).toString()
            assertTrue(raw, runCatching { AppUpdate.newer(raw, 7) }.isFailure)
        }
    }

    @Test fun badDigestOrLengthLeavesNoFile() {
        val update = AppUpdate.newer(manifest.toString(), 7)!!
        for (body in listOf("abd", "ab", "abcd")) {
            assertThrows(IllegalStateException::class.java) {
                update.download(cache.root, body.byteInputStream()) {}
            }
            assertTrue(cache.root.listFiles()!!.isEmpty())
        }
    }

    @Test fun onlyDigestDeterminesPath() {
        val raw = manifest.put("versionName", "../../chat/escape").put("sha256", hash.uppercase()).toString()
        val update = AppUpdate.newer(raw, 7)!!
        var progress = 0
        val file = update.download(cache.root, "abc".byteInputStream()) { progress = it }
        assertEquals(File(cache.root, "updates/$hash.apk").canonicalFile, file.canonicalFile)
        assertEquals("abc", file.readText())
        assertEquals(100, progress)
    }
}
