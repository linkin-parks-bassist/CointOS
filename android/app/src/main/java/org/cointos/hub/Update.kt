package org.cointos.hub

import android.content.Intent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import java.io.File
import java.io.InputStream
import java.security.MessageDigest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import org.json.JSONObject

internal class AppUpdate private constructor(val size: Long, private val hash: String) {
    companion object {
        fun newer(raw: String, installed: Int): AppUpdate? {
            val data = JSONObject(raw)
            fun positive(key: String): Long {
                val value = data.get(key)
                require(value is Int || value is Long)
                return (value as Number).toLong().also { require(it > 0) }
            }
            val code = positive("versionCode")
            require(code <= Int.MAX_VALUE && (data.get("versionName") as String).isNotBlank())
            val size = positive("size")
            val hash = data.get("sha256") as String
            require(hash.matches(Regex("[a-fA-F0-9]{64}")))
            return if (code > installed) AppUpdate(size, hash.lowercase()) else null
        }
    }

    fun download(cache: File, input: InputStream, progress: (Int) -> Unit): File {
        val digest = MessageDigest.getInstance("SHA-256")
        val temp = File.createTempFile("update", ".part", cache)
        try {
            temp.outputStream().use { output ->
                val buffer = ByteArray(64 * 1024)
                var bytes = 0L
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    bytes += n
                    check(bytes <= size)
                    digest.update(buffer, 0, n)
                    output.write(buffer, 0, n)
                    progress((bytes * 100.0 / size).toInt())
                }
                check(bytes == size)
            }
            check(digest.digest().toHexString() == hash)
            val folder = File(cache, "updates")
            folder.mkdirs()
            val apk = File(folder, "$hash.apk")
            check(temp.renameTo(apk))
            folder.listFiles()?.filter { it != apk && it.extension == "apk" }?.forEach { it.delete() }
            return apk
        } finally {
            temp.delete()
        }
    }
}

@Composable
internal fun UpdateLine(hub: Hub, showState: Boolean = false) {
    val server = hub.server
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var offer by remember { mutableStateOf<AppUpdate?>(null) }
    var percent by remember { mutableStateOf<Int?>(null) }
    var failed by remember { mutableStateOf(false) }
    var check by remember { mutableIntStateOf(0) }
    var status by remember { mutableStateOf("Checking for updates…") }
    LaunchedEffect(server, hub.rosterRequest, check) {
        if (percent != null) return@LaunchedEffect
        if (showState) status = "Checking for updates…"
        val result = runCatching {
            hub.request { server.exchange("app/version") { AppUpdate.newer(it.string(), BuildConfig.VERSION_CODE) } }
        }
        ensureActive()
        if (percent == null) {
            offer = result.getOrNull()
            status = result.exceptionOrNull()?.let {
                if (it is PairingRequired) "Pair this phone in Server to check for updates."
                else "Couldn’t check for updates. ${it.connectionHint()}"
            } ?: "You have the latest version."
            failed = false
        }
    }
    val update = offer
    if (showState) Text("Hub ${BuildConfig.VERSION_NAME} · build ${BuildConfig.VERSION_CODE}", style = type.titleMedium)
    if (update == null) {
        if (showState) Row(verticalAlignment = Alignment.CenterVertically) {
            Text(status, Modifier.weight(1f), style = type.bodyMedium, color = colors.onSurfaceVariant)
            TextButton({ check++ }) { Text("Check now") }
        }
        return
    }
    fun install() {
        if (percent != null) return
        percent = 0
        failed = false
        scope.launch {
            try {
                val apk = hub.request {
                    server.exchange("app/download") { body ->
                        update.download(context.cacheDir, body.byteStream()) {
                            ensureActive()
                            percent = it
                        }
                    }
                }
                val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", apk)
                context.startActivity(Intent(Intent.ACTION_VIEW)
                    .setDataAndType(uri, "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                failed = true
            } finally {
                percent = null
            }
        }
    }
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        val progress = percent
        if (progress != null) {
            CircularProgressIndicator({ progress / 100f }, Modifier.size(16.dp), strokeWidth = 2.dp)
            Text("Downloading update · $progress%", style = type.bodyMedium)
        } else {
            Text(if (failed) "Update failed" else "Update available", Modifier.weight(1f),
                color = colors.tertiary, style = type.titleSmall)
            val action = if (failed) "Retry" else "Install"
            TextButton(::install, Modifier.semantics { contentDescription = "$action Hub update" }) {
                Text(action)
            }
        }
    }
}
