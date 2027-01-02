package org.cointos.hub

import java.io.File
import javax.sound.sampled.AudioFormat
import javax.sound.sampled.AudioSystem
import javax.sound.sampled.DataLine
import javax.sound.sampled.TargetDataLine
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext

val DESKTOP_AUDIO_FORMAT = AudioFormat(
    16_000f, // 16 kHz sample rate
    16,      // 16-bit PCM
    1,       // mono
    true,    // signed
    false,   // little-endian
)

fun desktopMicrophoneAvailable(
    lineSupported: (DataLine.Info) -> Boolean = AudioSystem::isLineSupported,
): Boolean = runCatching {
    lineSupported(DataLine.Info(TargetDataLine::class.java, DESKTOP_AUDIO_FORMAT))
}.getOrDefault(false)

fun openDesktopMicrophone(format: AudioFormat = DESKTOP_AUDIO_FORMAT): TargetDataLine {
    val info = DataLine.Info(TargetDataLine::class.java, format)
    check(AudioSystem.isLineSupported(info)) { "No compatible 16 kHz mono PCM microphone available" }
    return AudioSystem.getLine(info) as TargetDataLine
}

suspend fun recordDesktopSpeech(
    file: File,
    stopped: () -> Boolean,
    openLine: (AudioFormat) -> TargetDataLine = ::openDesktopMicrophone,
): Unit = withContext(Dispatchers.IO) {
    val line = openLine(DESKTOP_AUDIO_FORMAT)
    val buffer = ByteArray(4096)
    try {
        line.open(DESKTOP_AUDIO_FORMAT, 8192)
        line.start()
        file.outputStream().use { output ->
            while (true) {
                currentCoroutineContext().ensureActive()
                val avail = line.available()
                if (avail > 0) {
                    val toRead = minOf(buffer.size, avail)
                    val n = line.read(buffer, 0, toRead)
                    if (n > 0) {
                        output.write(buffer, 0, n)
                        output.flush()
                    }
                } else {
                    if (stopped()) break
                    delay(20)
                }
                if (stopped() && line.available() == 0) break
            }
        }
        check(file.length() > 0) { "No audio captured" }
    } finally {
        runCatching { line.stop() }
        runCatching { line.close() }
    }
}
