package org.cointos.hub

import java.awt.datatransfer.Clipboard
import java.awt.datatransfer.DataFlavor
import java.awt.datatransfer.StringSelection
import java.awt.datatransfer.Transferable
import java.awt.image.BufferedImage
import java.io.ByteArrayInputStream
import java.io.File
import java.nio.file.Files
import java.time.LocalDateTime
import java.time.ZoneId
import javax.imageio.ImageIO
import org.junit.Assert.*
import org.junit.Test

class DesktopClipboardImageTest {
    private val timestamp = LocalDateTime.of(2027, 1, 3, 1, 37, 53)
        .atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()

    private fun sampleImage(): BufferedImage = BufferedImage(4, 3, BufferedImage.TYPE_INT_ARGB).also { image ->
        image.setRGB(0, 0, 0xFFFF0000.toInt())
        image.setRGB(3, 2, 0xFF00FF00.toInt())
    }

    private fun withTempDir(block: (File) -> Unit) {
        val dir = Files.createTempDirectory("cointos-clipboard-test").toFile()
        try {
            block(dir)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun bufferedImageEncodesToPngAndProducesAttachablePick() = withTempDir { dir ->
        val image = sampleImage()
        val png = encodePng(image)
        assertTrue(isPng(png))
        val decoded = ImageIO.read(ByteArrayInputStream(png))
        assertNotNull(decoded)
        assertEquals(4, decoded!!.width)
        assertEquals(3, decoded.height)
        assertEquals(0xFFFF0000.toInt(), decoded.getRGB(0, 0))
        assertEquals(0xFF00FF00.toInt(), decoded.getRGB(3, 2))

        val pick = pickFromBufferedImage(image, dir, timestamp)
        assertNotNull(pick)
        assertEquals("clipboard-20270103-013753.png", pick!!.name)
        assertEquals("image/png", pick.mime)
        val snapshot = pick.snapshot
        assertNotNull(snapshot)
        assertEquals(png.size.toLong(), snapshot!!.length)
        assertArrayEquals(png, snapshot.file.readBytes())
        assertEquals(snapshot.sha256, sha256(snapshot.file))
        assertEquals("clipboard-20270103-013753.png", clipboardFilename(timestamp))
    }

    @Test
    fun singleImageFileListIsSnapshottedAndOtherFilesAreIgnored() = withTempDir { dir ->
        val imageFile = File(dir, "screenshot.png").apply { writeBytes(encodePng(sampleImage())) }
        val pick = pickFromImageFiles(listOf(imageFile), dir, timestamp)
        assertNotNull(pick)
        assertEquals("screenshot.png", pick!!.name)
        assertEquals("image/png", pick.mime)
        assertEquals(imageFile.absolutePath, pick.uri.toString())
        val snapshot = pick.snapshot!!
        assertArrayEquals(imageFile.readBytes(), snapshot.file.readBytes())
        assertEquals(imageFile.length(), snapshot.length)

        val textFile = File(dir, "notes.txt").apply { writeText("plain text") }
        assertNull(pickFromImageFiles(listOf(textFile), dir, timestamp))
        assertNull(pickFromImageFiles(listOf(imageFile, textFile), dir, timestamp))
        assertNull(pickFromImageFiles(emptyList<File>(), dir, timestamp))
        assertNull(pickFromImageFiles(listOf(File(dir, "missing.png")), dir, timestamp))

        for ((name, mime) in listOf(
            "a.png" to "image/png",
            "a.jpg" to "image/jpeg",
            "a.jpeg" to "image/jpeg",
            "a.webp" to "image/webp",
            "a.gif" to "image/gif",
        )) assertEquals(mime, imageMimeForName(name))
    }

    @Test
    fun plainTextClipboardReturnsNullWithoutRunningExternalHelpers() = withTempDir { dir ->
        var invoked = false
        val clipboard = FakeClipboard(StringSelection("just some text"))
        val pick = readClipboardImage(
            cacheDir = dir,
            now = timestamp,
            clipboard = clipboard,
            env = { name -> if (name == "WAYLAND_DISPLAY" || name == "DISPLAY") "display" else null },
            runCommand = { _, _ ->
                invoked = true
                null
            },
        )
        assertNull(pick)
        assertFalse("plain text must not spawn clipboard helpers", invoked)
    }

    @Test
    fun imageFlavorClipboardProducesPngPick() = withTempDir { dir ->
        val image = sampleImage()
        val transferable = object : Transferable {
            override fun getTransferDataFlavors(): Array<DataFlavor> = arrayOf(DataFlavor.imageFlavor)
            override fun isDataFlavorSupported(flavor: DataFlavor): Boolean = flavor == DataFlavor.imageFlavor
            override fun getTransferData(flavor: DataFlavor): Any = image
        }
        val pick = readClipboardImage(
            cacheDir = dir,
            now = timestamp,
            clipboard = FakeClipboard(transferable),
            env = { null },
            runCommand = { _, _ -> error("AWT image must not invoke clipboard helpers") },
        )
        assertNotNull(pick)
        assertEquals("clipboard-20270103-013753.png", pick!!.name)
        assertEquals("image/png", pick.mime)
        val decoded = ImageIO.read(pick.snapshot!!.file.inputStream())
        assertEquals(4, decoded.width)
        assertEquals(3, decoded.height)
    }

    @Test
    fun waylandFallbackReadsNativePngWhenAwtIsUnavailable() = withTempDir { dir ->
        val png = encodePng(sampleImage())
        val commands = mutableListOf<List<String>>()
        val pick = readClipboardImage(
            cacheDir = dir,
            now = timestamp,
            clipboard = null,
            env = { name -> if (name == "WAYLAND_DISPLAY") "wayland-0" else null },
            runCommand = { command, timeoutMs ->
                commands += command
                assertEquals(1500L, timeoutMs)
                when {
                    command.contains("--list-types") -> "text/plain\nimage/png\n".toByteArray()
                    command.contains("--no-newline") -> png
                    else -> null
                }
            },
        )
        assertNotNull(pick)
        assertEquals("image/png", pick!!.mime)
        assertEquals("clipboard-20270103-013753.png", pick.name)
        assertArrayEquals(png, pick.snapshot!!.file.readBytes())
        assertEquals(
            listOf(
                listOf("wl-paste", "--list-types"),
                listOf("wl-paste", "--no-newline", "--type", "image/png"),
            ),
            commands,
        )
    }

    @Test
    fun textOnlyWaylandClipboardStopsAfterTypeQuery() = withTempDir { dir ->
        val commands = mutableListOf<List<String>>()
        val pick = readClipboardImage(
            cacheDir = dir,
            now = timestamp,
            clipboard = null,
            env = { name -> if (name == "WAYLAND_DISPLAY") "wayland-0" else null },
            runCommand = { command, _ ->
                commands += command
                "text/plain\nUTF8_STRING\n".toByteArray()
            },
        )
        assertNull(pick)
        assertEquals(listOf(listOf("wl-paste", "--list-types")), commands)
    }

    @Test
    fun x11FallbackReadsPngViaXclip() = withTempDir { dir ->
        val png = encodePng(sampleImage())
        val commands = mutableListOf<List<String>>()
        val pick = readClipboardImage(
            cacheDir = dir,
            now = timestamp,
            clipboard = null,
            env = { name -> if (name == "DISPLAY") ":0" else null },
            runCommand = { command, timeoutMs ->
                commands += command
                assertEquals(1500L, timeoutMs)
                when {
                    command.contains("TARGETS") -> "TARGETS\ntext/plain\nimage/png\n".toByteArray()
                    else -> png
                }
            },
        )
        assertNotNull(pick)
        assertEquals("image/png", pick!!.mime)
        assertArrayEquals(png, pick.snapshot!!.file.readBytes())
        assertEquals(
            listOf(
                listOf("xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"),
                listOf("xclip", "-selection", "clipboard", "-t", "image/png", "-o"),
            ),
            commands,
        )
    }

    @Test
    fun helperTimeoutIsBounded() {
        val started = System.nanoTime()
        val result = runBoundedCommand(listOf("sleep", "5"), 120)
        val elapsedMs = (System.nanoTime() - started) / 1_000_000L
        assertNull(result)
        assertTrue("helper took ${elapsedMs}ms", elapsedMs < 1500L)
    }

    private class FakeClipboard(private val transferable: Transferable) : Clipboard("clipboard-image-test") {
        override fun isDataFlavorAvailable(flavor: DataFlavor): Boolean =
            transferable.isDataFlavorSupported(flavor)

        override fun getData(flavor: DataFlavor): Any = transferable.getTransferData(flavor)

        override fun getAvailableDataFlavors(): Array<DataFlavor> = transferable.getTransferDataFlavors()
    }
}
