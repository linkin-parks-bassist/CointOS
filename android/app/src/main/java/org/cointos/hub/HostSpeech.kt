package org.cointos.hub

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

private const val RATE = 16000

// Called only after the shared dictation permission launcher grants RECORD_AUDIO.
@SuppressLint("MissingPermission")
internal suspend fun recordSpeech(stopped: () -> Boolean): ByteArray = withContext(Dispatchers.IO) {
    val mono = AudioFormat.CHANNEL_IN_MONO
    val format = AudioFormat.ENCODING_PCM_16BIT
    val minimum = AudioRecord.getMinBufferSize(RATE, mono, format)
    check(minimum > 0)
    val pcm = ByteArray(RATE * 2 * 60)
    val mic = AudioRecord(MediaRecorder.AudioSource.MIC, RATE, mono, format, maxOf(minimum, 8192))
    try {
        mic.startRecording()
        check(mic.recordingState == AudioRecord.RECORDSTATE_RECORDING)
        var size = 0
        withTimeoutOrNull(60000) {
            while (size < pcm.size && !stopped()) {
                val n = mic.read(pcm, size, minOf(4096, pcm.size - size), AudioRecord.READ_NON_BLOCKING)
                check(n >= 0)
                size += n
                delay(20)
            }
        }
        check(size > 0)
        pcm.copyOf(size)
    } finally {
        mic.release()
    }
}

internal fun Server.transcribe(pcm: ByteArray): String =
    exchange("dictate", pcm.toRequestBody("audio/pcm".toMediaType())) { JSONObject(it.string()).getString("text") }
