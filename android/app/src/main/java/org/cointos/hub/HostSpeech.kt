package org.cointos.hub

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.asRequestBody
import java.io.File
import org.json.JSONObject

private const val RATE = 16000

// Called only after the shared dictation permission launcher grants RECORD_AUDIO.
@SuppressLint("MissingPermission")
internal suspend fun recordSpeech(file: File, stopped: () -> Boolean): Unit = withContext(Dispatchers.IO) {
    val mono = AudioFormat.CHANNEL_IN_MONO
    val format = AudioFormat.ENCODING_PCM_16BIT
    val minimum = AudioRecord.getMinBufferSize(RATE, mono, format)
    check(minimum > 0)
    val pcm = ByteArray(4096)
    val mic = AudioRecord(MediaRecorder.AudioSource.MIC, RATE, mono, format, maxOf(minimum, 8192))
    try {
        mic.startRecording()
        check(mic.recordingState == AudioRecord.RECORDSTATE_RECORDING)
        file.outputStream().buffered().use { output ->
            while (!stopped()) {
                val n = mic.read(pcm, 0, pcm.size, AudioRecord.READ_NON_BLOCKING)
                check(n >= 0)
                output.write(pcm, 0, n)
                delay(20)
            }
        }
        check(file.length() > 0)
    } finally {
        mic.release()
    }
}

internal fun Server.transcribe(pcm: File): String =
    exchange("dictate", pcm.asRequestBody("audio/pcm".toMediaType())) { JSONObject(it.string()).getString("text") }
