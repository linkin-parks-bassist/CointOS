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

    @Test fun backgroundSelfUpdateRequiresAnEligibleBuildAndGrant() {
        for (sdk in 26..36) {
            assertEquals(Upgrade.CURRENT, upgradeMode(null, sdk, true, 0))
            assertEquals(Upgrade.MANUAL, upgradeMode(13, sdk, true, 13))
            if (sdk < 31) {
                assertEquals(Upgrade.MANUAL, upgradeMode(13, sdk, true, 0))
            } else {
                assertEquals(Upgrade.GRANT, upgradeMode(13, sdk, false, 0))
                // A system veto applies to that build, not every future self-update.
                assertEquals(Upgrade.SILENT, upgradeMode(14, sdk, true, 13))
            }
        }
    }

    @Test fun fullApkSizedTransferIsVerifiedBeforeReplacement() {
        val payload = ByteArray(11_773_540) { (it * 31 + it / 65536).toByte() }
        val digest = java.security.MessageDigest.getInstance("SHA-256").digest(payload).toHexString()
        val update = AppUpdate.newer(manifest.put("versionCode", 13).put("size", payload.size)
            .put("sha256", digest).toString(), 12)!!
        assertEquals(13, update.code)
        val file = update.download(cache.root, payload.inputStream()) {}
        payload[payload.lastIndex]++
        assertThrows(IllegalStateException::class.java) { update.download(cache.root, payload.inputStream()) {} }
        assertEquals(digest, java.security.MessageDigest.getInstance("SHA-256").digest(file.readBytes()).toHexString())
        assertEquals(listOf(file), cache.root.walk().filter { it.isFile }.toList())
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

    @Test fun backgroundChecksAnnounceOnlyWhatNeedsTheUser() {
        assertNull(updateNotice(Upgrade.CURRENT, true, 30, 0))
        assertNull(updateNotice(Upgrade.SILENT, true, 30, 0))
        assertEquals("Tap to allow CointOS to install updates.", updateNotice(Upgrade.GRANT, false, 30, 0))
        assertEquals("Build 30 is ready — tap to install.", updateNotice(Upgrade.MANUAL, true, 30, 0))
        // The grant prompt outranks the confirmation prompt; a build is announced once.
        assertEquals("Tap to allow CointOS to install updates.", updateNotice(Upgrade.MANUAL, false, 30, 0))
        assertNull(updateNotice(Upgrade.MANUAL, true, 30, 30))
        assertNull(updateNotice(Upgrade.MANUAL, true, 0, 0))
    }
}
