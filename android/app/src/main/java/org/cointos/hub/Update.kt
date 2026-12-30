package org.cointos.hub

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.*
import android.content.*
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import java.io.File
import java.io.InputStream
import java.security.MessageDigest
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject

internal class AppUpdate private constructor(val code: Int, val size: Long, private val hash: String) {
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
            return if (code > installed) AppUpdate(code.toInt(), size, hash.lowercase()) else null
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

private const val PERIODIC = 1201
private const val NOW = 1202
internal const val OPEN_SETTINGS = "org.cointos.hub.OPEN_SETTINGS"
private const val UPDATES_CHANNEL = "updates"
private const val UPDATE_ALERT = 34
private val Context.updates get() = getSharedPreferences("updates", Context.MODE_PRIVATE)
private val Context.scheduler get() = getSystemService(JobScheduler::class.java)!!
private fun Context.grantIntent() = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
    Uri.parse("package:$packageName"))

internal fun Activity.setupUpdates() {
    if (scheduler.getPendingJob(PERIODIC) == null) {
        scheduler.schedule(JobInfo.Builder(PERIODIC, ComponentName(this, UpdateJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
            .setPeriodic(15 * 60_000L).build())
    }
    if (Build.VERSION.SDK_INT >= 31 && !packageManager.canRequestPackageInstalls() &&
        !updates.getBoolean("asked", false)) {
        updates.edit().putBoolean("asked", true).apply()
        runCatching { startActivity(grantIntent()) }
    }
}

internal fun Context.checkUpdates() {
    if (scheduler.getPendingJob(NOW) == null) {
        scheduler.schedule(JobInfo.Builder(NOW, ComponentName(this, UpdateJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build())
    }
}

private fun Context.status(text: String) {
    updates.edit().putString("status", text).apply()
}

internal enum class Upgrade { CURRENT, MANUAL, GRANT, SILENT }

// What a background check tells the user about. Silent installs need no prompt,
// and each build is announced once until it is installed or superseded.
internal fun updateNotice(mode: Upgrade, allowed: Boolean, code: Int, notified: Int): String? {
    if (code <= 0 || mode == Upgrade.CURRENT || notified == code) return null
    return when {
        !allowed -> "Tap to allow CointOS to install updates."
        mode == Upgrade.MANUAL -> "Build $code is ready — tap to install."
        else -> null
    }
}

// Heads-up tap-through to the in-app update flow; the periodic job already found
// the build, the user just has to act on it.
private fun Context.notifyUpdate(text: String, code: Int) {
    val manager = getSystemService(NotificationManager::class.java)!!
    manager.createNotificationChannel(NotificationChannel(UPDATES_CHANNEL, "Updates", NotificationManager.IMPORTANCE_DEFAULT))
    if (updates.getInt("notified", 0) == code) return
    updates.edit().putInt("notified", code).apply()
    val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java).setAction(OPEN_SETTINGS),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    manager.notify(UPDATE_ALERT, Notification.Builder(this, UPDATES_CHANNEL).setSmallIcon(R.drawable.mark)
        .setContentTitle("CointOS update").setContentText(text).setAutoCancel(true).setContentIntent(open).build())
}

internal fun upgradeMode(code: Int?, sdk: Int, allowed: Boolean, pending: Int): Upgrade = when {
    code == null -> Upgrade.CURRENT
    sdk < 31 || code == pending -> Upgrade.MANUAL
    !allowed -> Upgrade.GRANT
    else -> Upgrade.SILENT
}

// The installer is authoritative after commit. Never start a confirmation UI
// from a background callback; Settings can retry a vetoed build explicitly.
class InstallResult : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val code = intent.getIntExtra("code", 0)
        when (intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_SUCCESS -> context.status("You have the latest version.")
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                val id = intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1)
                runCatching { context.packageManager.packageInstaller.abandonSession(id) }
                context.updates.edit().putInt("manual", code).apply()
                context.status("Android requires confirmation for build $code.")
                context.notifyUpdate("Android needs a tap to confirm build $code.", code)
            }
            else -> context.status("Android couldn’t install build $code. Hub will retry.")
        }
    }
}

@androidx.annotation.RequiresApi(31)
private fun Context.submit(update: AppUpdate, apk: File) {
    val installer = packageManager.packageInstaller
    val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
        setAppPackageName(packageName)
        setSize(update.size)
        setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
    }
    val id = installer.createSession(params)
    try {
        installer.openSession(id).use { session ->
            session.openWrite("base.apk", 0, update.size).use { out ->
                apk.inputStream().use { it.copyTo(out) }
                session.fsync(out)
            }
            val callback = PendingIntent.getBroadcast(this, id,
                Intent(this, InstallResult::class.java).putExtra("code", update.code),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE)
            session.commit(callback.intentSender)
        }
    } catch (e: Exception) {
        runCatching { installer.abandonSession(id) }
        throw e
    }
}

private val updateLock = Mutex()

private suspend fun Context.checkBuild(manual: Boolean = false) = updateLock.withLock {
    val prefs = getSharedPreferences("hub", Context.MODE_PRIVATE)
    // The bundled debug signing key is public. A custom chat origin must
    // never become a silent code distribution authority.
    val server = Server.restore(DEFAULT_SERVER, prefs.getBoolean("byIp", false))
    val update = AppUpdate.newer(server.request("app/version"), BuildConfig.VERSION_CODE)
    val mode = upgradeMode(update?.code, Build.VERSION.SDK_INT, packageManager.canRequestPackageInstalls(),
        updates.getInt("manual", 0))
    if (update == null) {
        updates.edit().remove("manual").remove("notified").apply()
        status("You have the latest version.")
        return@withLock
    }
    if (!manual && mode == Upgrade.MANUAL) {
        updates.edit().putInt("manual", update.code).apply()
        status("Android requires confirmation for build ${update.code}.")
        notifyUpdate(updateNotice(mode, packageManager.canRequestPackageInstalls(), update.code,
            updates.getInt("notified", 0)) ?: "Build ${update.code} is ready — tap to install.", update.code)
        return@withLock
    }
    if (!packageManager.canRequestPackageInstalls()) {
        status("Allow Hub to install updates from this source.")
        notifyUpdate(updateNotice(Upgrade.GRANT, false, update.code, updates.getInt("notified", 0))
            ?: "Tap to allow CointOS to install updates.", update.code)
        return@withLock
    }
    val installer = packageManager.packageInstaller
    for (session in installer.mySessions) {
        if (session.isActive || (Build.VERSION.SDK_INT >= 31 && session.isCommitted)) return@withLock
        installer.abandonSession(session.sessionId)
    }
    status("Downloading build ${update.code}…")
    val job = currentCoroutineContext().job
    val apk = server.exchange("app/download") { body ->
        update.download(cacheDir, body.byteStream()) { job.ensureActive() }
    }
    @Suppress("DEPRECATION")
    val info = packageManager.getPackageArchiveInfo(apk.path, 0)
    @Suppress("DEPRECATION")
    check(info?.packageName == packageName && info.versionCode == update.code)
    job.ensureActive()
    status("Installing build ${update.code}…")
    if (manual) {
        val uri = FileProvider.getUriForFile(this, "$packageName.files", apk)
        withContext(Dispatchers.Main) {
            startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
        }
    } else if (Build.VERSION.SDK_INT >= 31) {
        submit(update, apk)
        apk.delete()
    }
}

class UpdateJob : JobService() {
    private val jobs = mutableMapOf<Int, Job>()
    override fun onStartJob(params: JobParameters): Boolean {
        jobs[params.jobId] = CoroutineScope(Dispatchers.Main).launch {
            try {
                withContext(Dispatchers.IO) { checkBuild() }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                e.featureHint()?.let { status("Update check failed. $it") }
            }
            jobs.remove(params.jobId)
            jobFinished(params, false)
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        jobs.remove(params.jobId)?.cancel()
        return true
    }
}

@Composable
internal fun UpdateLine() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var allowed by remember { mutableStateOf(context.packageManager.canRequestPackageInstalls()) }
    val grant = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        allowed = context.packageManager.canRequestPackageInstalls()
        if (allowed) context.checkUpdates()
    }
    val prefs = context.updates
    var status by remember { mutableStateOf(prefs.getString("status", null)) }
    var manual by remember { mutableIntStateOf(prefs.getInt("manual", 0)) }
    DisposableEffect(prefs) {
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { p, _ ->
            status = p.getString("status", null)
            manual = p.getInt("manual", 0)
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        onDispose { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    Text("Hub ${BuildConfig.VERSION_NAME} · build ${BuildConfig.VERSION_CODE}", style = type.titleMedium)
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(status ?: "Checking for updates…", Modifier.weight(1f), style = type.bodyMedium)
        TextButton({ context.checkUpdates() }) { Text("Check now") }
    }
    if (!allowed) {
        TextButton({ grant.launch(context.grantIntent()) }) { Text("Allow Hub updates") }
    } else if (manual > BuildConfig.VERSION_CODE) {
        TextButton({
            scope.launch {
                try {
                    withContext(Dispatchers.IO) { context.checkBuild(manual = true) }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    e.featureHint()?.let { context.status("Update failed. $it") }
                }
            }
        }) { Text("Confirm installation") }
    }
}
