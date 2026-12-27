package org.cointos.hub

import android.security.keystore.KeyProperties
import android.security.keystore.KeyProtection
import java.io.IOException
import java.nio.ByteBuffer
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.asResponseBody
import okio.*
import org.json.JSONObject

private const val BLOCK = 65536
private val binary = "application/octet-stream".toMediaType()
private fun store() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
private val Server.alias get() = "cointos.hub:$origin"
internal class PairingRequired : IOException()
internal fun Server.paired() = store().containsAlias(alias)

internal fun Server.enroll(value: String) {
    val bytes = Base64.getUrlDecoder().decode(value.trim())
    require(bytes.size == 32)
    try {
        val policy = KeyProtection.Builder(KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build()
        store().setEntry(alias, KeyStore.SecretKeyEntry(SecretKeySpec(bytes, "AES")), policy)
    } finally {
        bytes.fill(0)
    }
}

private fun index(i: Int) = ByteBuffer.allocate(4).putInt(i).array()

internal fun BufferedSink.seal(key: SecretKey, aad: ByteArray, i: Int, bytes: ByteArray): ByteArray {
    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
    cipher.init(Cipher.ENCRYPT_MODE, key)
    cipher.updateAAD(aad + index(i))
    val nonce = cipher.iv
    check(nonce.size == 12)
    val sealed = cipher.doFinal(bytes)
    writeInt(12 + sealed.size).write(nonce).write(sealed)
    return nonce
}

internal fun BufferedSource.openFrame(key: SecretKey, aad: ByteArray, i: Int): ByteArray {
    val size = readInt()
    require(size in 28..BLOCK + 28)
    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
    cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, readByteArray(12)))
    cipher.updateAAD(aad + index(i))
    return cipher.doFinal(readByteArray((size - 12).toLong()))
}

private class Envelope(val key: SecretKey, val challenge: ByteArray, val route: String,
                       val payload: RequestBody?) : RequestBody() {
    lateinit var binding: ByteArray
    override fun contentType() = binary
    override fun isOneShot() = true
    override fun writeTo(sink: BufferedSink) {
        val header = JSONObject().put("method", if (payload == null) "GET" else "POST")
            .put("route", route).put("mime", payload?.contentType()?.toString()).toString()
        sink.write(challenge)
        binding = challenge + sink.seal(key, "header".toByteArray() + challenge, 0, header.toByteArray())
        val aad = "body".toByteArray() + binding
        var i = 1
        if (payload != null) {
            val records = object : Sink {
                override fun timeout() = sink.timeout()
                override fun flush() = sink.flush()
                override fun close() = Unit
                override fun write(source: Buffer, byteCount: Long) {
                    var left = byteCount
                    while (left > 0) {
                        val n = minOf(left, BLOCK.toLong())
                        sink.seal(key, aad, i++, source.readByteArray(n))
                        left -= n
                    }
                }
            }.buffer()
            payload.writeTo(records)
            records.emit()
        }
        sink.seal(key, aad, i, byteArrayOf())
    }
}

internal fun <T> Server.pairedExchange(client: OkHttpClient, route: String, payload: RequestBody?,
                                      started: (Call) -> Unit = {},
                                      read: (ResponseBody) -> T): T {
    val key = store().getKey(alias, null) as? SecretKey ?: throw PairingRequired()
    val base = Request.Builder().url(endpoint("paired")).header("Origin", origin)
    val challenge = client.newCall(base.build()).also(started).execute().use {
        if (it.code != 200) throw HttpFailure(it.code)
        it.body!!.source().readByteArray(32)
    }
    val envelope = Envelope(key, challenge, route, payload)
    val transport = if (route == "rates") client.newBuilder()
        .readTimeout(27, java.util.concurrent.TimeUnit.SECONDS).build() else client
    transport.newCall(base.post(envelope).build()).also(started).execute().use { response ->
        if (response.code == 403) throw PairingRequired()
        if (response.code != 200) throw HttpFailure(response.code)
        return decryptResponse(response.body!!.source(), key, envelope.binding, read)
    }
}

internal fun <T> decryptResponse(stream: BufferedSource, key: SecretKey, binding: ByteArray,
                                read: (ResponseBody) -> T): T {
        val aad = "reply".toByteArray() + binding
        val status = ByteBuffer.wrap(stream.openFrame(key, aad, 0)).int
        if (status != 200) throw HttpFailure(status)
        val records = object : Source {
            val pending = Buffer()
            var i = 1
            var done = false
            override fun timeout() = stream.timeout()
            override fun close() = Unit
            override fun read(sink: Buffer, byteCount: Long): Long {
                if (done) return -1
                if (pending.size == 0L) {
                    val chunk = stream.openFrame(key, aad, i++)
                    if (chunk.isEmpty()) {
                        done = true
                        return -1
                    }
                    pending.write(chunk)
                }
                return pending.read(sink, byteCount)
            }
        }
        return read(records.buffer().asResponseBody(binary))
}
