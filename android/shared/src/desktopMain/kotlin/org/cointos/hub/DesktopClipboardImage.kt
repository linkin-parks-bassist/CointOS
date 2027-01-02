package org.cointos.hub

import java.awt.GraphicsEnvironment
import java.awt.Image
import java.awt.Toolkit
import java.awt.datatransfer.Clipboard
import java.awt.datatransfer.DataFlavor
import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.File
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.concurrent.TimeUnit
import javax.imageio.ImageIO

private const val CLIPBOARD_COMMAND_TIMEOUT_MS = 1500L

private val PNG_SIGNATURE = byteArrayOf(
    0x89.toByte(), 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
)

private val CLIPBOARD_FILENAME_FORMAT = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss")

/**
 * Read an image from the system clipboard, if the clipboard currently holds one.
 *
 * Plain text (and non-image file lists) returns null without touching the selection, so
 * Compose can handle ordinary text paste. When AWT misses a Wayland-native screenshot,
 * bounded wl-paste/xclip queries recover the image without allowing paste to hang.
 */
fun readClipboardImage(cacheDir: File = desktopCacheDir()): Pick? =
    readClipboardImage(
        cacheDir = cacheDir,
        now = System.currentTimeMillis(),
        clipboard = systemClipboard(),
        env = { name -> System.getenv(name) },
        runCommand = ::runBoundedCommand,
    )

private fun systemClipboard(): Clipboard? = runCatching {
    if (GraphicsEnvironment.isHeadless()) null else Toolkit.getDefaultToolkit().systemClipboard
}.getOrNull()

internal fun readClipboardImage(
    cacheDir: File,
    now: Long,
    clipboard: Clipboard?,
    env: (String) -> String?,
    runCommand: (List<String>, Long) -> ByteArray?,
): Pick? {
    pickFromClipboard(clipboard, cacheDir, now)?.let { return it }

    // AWT already sees plain text or a file reference that is not a single image. Leave
    // it to the normal paste path instead of spawning external clipboard helpers.
    if (clipboard != null && runCatching {
            clipboard.isDataFlavorAvailable(DataFlavor.stringFlavor) ||
                clipboard.isDataFlavorAvailable(DataFlavor.javaFileListFlavor)
        }.getOrDefault(false)
    ) return null

    if (env("WAYLAND_DISPLAY").orEmpty().isNotBlank()) {
        waylandClipboardPng(runCommand)?.let { bytes ->
            pickFromEncodedImage(bytes, "png", "image/png", cacheDir, now)?.let { return it }
        }
    }
    if (env("DISPLAY").orEmpty().isNotBlank()) {
        x11ClipboardPng(runCommand)?.let { bytes ->
            pickFromEncodedImage(bytes, "png", "image/png", cacheDir, now)?.let { return it }
        }
    }
    return null
}

private fun pickFromClipboard(clipboard: Clipboard?, cacheDir: File, now: Long): Pick? {
    clipboard ?: return null
    return runCatching {
        if (clipboard.isDataFlavorAvailable(DataFlavor.imageFlavor)) {
            when (val data = clipboard.getData(DataFlavor.imageFlavor)) {
                is BufferedImage -> pickFromBufferedImage(data, cacheDir, now)?.let { return@runCatching it }
                is Image -> pickFromImage(data, cacheDir, now)?.let { return@runCatching it }
            }
        }
        if (clipboard.isDataFlavorAvailable(DataFlavor.javaFileListFlavor)) {
            val files = clipboard.getData(DataFlavor.javaFileListFlavor) as? List<*>
            files?.let { pickFromImageFiles(it, cacheDir, now) }?.let { return@runCatching it }
        }
        null
    }.getOrNull()
}

private fun waylandClipboardPng(runCommand: (List<String>, Long) -> ByteArray?): ByteArray? {
    val types = runCommand(listOf("wl-paste", "--list-types"), CLIPBOARD_COMMAND_TIMEOUT_MS)
        ?: return null
    if (!clipboardTypesContainPng(types.toString(Charsets.UTF_8))) return null
    val png = runCommand(
        listOf("wl-paste", "--no-newline", "--type", "image/png"),
        CLIPBOARD_COMMAND_TIMEOUT_MS,
    ) ?: return null
    return png.takeIf(::isPng)
}

private fun x11ClipboardPng(runCommand: (List<String>, Long) -> ByteArray?): ByteArray? {
    val types = runCommand(
        listOf("xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"),
        CLIPBOARD_COMMAND_TIMEOUT_MS,
    ) ?: return null
    if (!clipboardTypesContainPng(types.toString(Charsets.UTF_8))) return null
    val png = runCommand(
        listOf("xclip", "-selection", "clipboard", "-t", "image/png", "-o"),
        CLIPBOARD_COMMAND_TIMEOUT_MS,
    ) ?: return null
    return png.takeIf(::isPng)
}

internal fun clipboardTypesContainPng(types: String): Boolean =
    types.lineSequence().any { it.trim().equals("image/png", ignoreCase = true) }

internal fun isPng(bytes: ByteArray): Boolean =
    bytes.size >= PNG_SIGNATURE.size && PNG_SIGNATURE.indices.all { bytes[it] == PNG_SIGNATURE[it] }

internal fun clipboardFilename(now: Long, extension: String = "png"): String {
    val stamp = CLIPBOARD_FILENAME_FORMAT.format(
        Instant.ofEpochMilli(now).atZone(ZoneId.systemDefault()),
    )
    return "clipboard-$stamp.$extension"
}

internal fun encodePng(image: BufferedImage): ByteArray {
    val output = ByteArrayOutputStream()
    check(ImageIO.write(image, "png", output)) { "No PNG image writer available" }
    return output.toByteArray()
}

private fun toBufferedImage(image: Image): BufferedImage {
    if (image is BufferedImage) return image
    val width = image.getWidth(null).coerceAtLeast(1)
    val height = image.getHeight(null).coerceAtLeast(1)
    return BufferedImage(width, height, BufferedImage.TYPE_INT_ARGB).also { copy ->
        val graphics = copy.createGraphics()
        try {
            graphics.drawImage(image, 0, 0, null)
        } finally {
            graphics.dispose()
        }
    }
}

internal fun pickFromBufferedImage(image: BufferedImage, cacheDir: File, now: Long): Pick? {
    val bytes = runCatching { encodePng(image) }.getOrNull() ?: return null
    return pickFromEncodedImage(bytes, "png", "image/png", cacheDir, now)
}

private fun pickFromImage(image: Image, cacheDir: File, now: Long): Pick? =
    runCatching { pickFromBufferedImage(toBufferedImage(image), cacheDir, now) }.getOrNull()

internal fun pickFromImageFiles(files: List<*>, cacheDir: File, now: Long): Pick? {
    if (files.size != 1) return null
    val file = files.single() as? File ?: return null
    if (!file.isFile) return null
    val mime = imageMimeForName(file.name) ?: return null
    val snap = runCatching { snapshot(file.inputStream(), cacheDir) }.getOrNull() ?: return null
    return Pick(parsePlatformUri(file.absolutePath), name = file.name, mime = mime, snapshot = snap)
}

internal fun imageMimeForName(name: String): String? = when (name.substringAfterLast('.', "").lowercase()) {
    "png" -> "image/png"
    "jpg", "jpeg" -> "image/jpeg"
    "webp" -> "image/webp"
    "gif" -> "image/gif"
    "bmp" -> "image/bmp"
    "avif" -> "image/avif"
    "heic" -> "image/heic"
    "heif" -> "image/heif"
    else -> null
}

private fun pickFromEncodedImage(
    bytes: ByteArray,
    extension: String,
    mime: String,
    cacheDir: File,
    now: Long,
): Pick? {
    if (bytes.isEmpty()) return null
    val snap = runCatching { snapshot(bytes.inputStream(), cacheDir) }.getOrNull() ?: return null
    return Pick(
        uri = emptyPlatformUri(),
        name = clipboardFilename(now, extension),
        mime = mime,
        snapshot = snap,
    )
}

/**
 * Run a bounded clipboard helper. Output is drained on a daemon thread so a large image
 * cannot fill the pipe while we wait, and the process is forcibly stopped on timeout.
 */
internal fun runBoundedCommand(command: List<String>, timeoutMs: Long): ByteArray? {
    val process = try {
        ProcessBuilder(command)
            .redirectError(ProcessBuilder.Redirect.DISCARD)
            .start()
    } catch (_: Exception) {
        return null
    }
    runCatching { process.outputStream.close() }

    var output: ByteArray? = null
    val reader = Thread {
        output = runCatching { process.inputStream.use { it.readBytes() } }.getOrNull()
    }.apply {
        isDaemon = true
        name = "desktop-clipboard-reader"
        start()
    }

    val finished = runCatching { process.waitFor(timeoutMs, TimeUnit.MILLISECONDS) }
        .getOrDefault(false)
    if (!finished) {
        runCatching { process.destroyForcibly() }
        runCatching { process.waitFor(200, TimeUnit.MILLISECONDS) }
        reader.join(200)
        return null
    }
    reader.join(500)
    if (reader.isAlive) return null
    val exitCode = runCatching { process.exitValue() }.getOrNull() ?: return null
    if (exitCode != 0) return null
    return output
}
