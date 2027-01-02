package org.cointos.hub

import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import androidx.core.content.FileProvider
import java.io.File

fun ContentResolver.name(uri: Uri) = query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
    ?.use { if (it.moveToFirst()) it.getString(0) else null } ?: "file"

// Read name, type and bytes together at pick time so metadata and pixels cannot disagree.
fun capturePick(resolver: ContentResolver, uri: Uri, folder: File): Pick =
    Pick(uri, name = resolver.name(uri), mime = resolver.getType(uri),
        snapshot = snapshot(checkNotNull(resolver.openInputStream(uri)), folder))

fun Server.upload(resolver: ContentResolver, pick: Pick, folder: File): ChatFile {
    val snap = pick.snapshot ?: snapshot(checkNotNull(resolver.openInputStream(pick.uri)), folder)
    return uploadAttachment({ route, body -> exchange(route, body) { it.string() } },
        pick.name ?: resolver.name(pick.uri), pick.mime ?: resolver.getType(pick.uri), snap)
}

fun Server.attachmentCacheRoot(context: Context) = attachmentCacheRoot(context.cacheDir)

fun Server.cachedAttachment(context: Context, file: ChatFile,
                            now: Long = System.currentTimeMillis()): File =
    cachedAttachment(context.cacheDir, file, now)

fun Server.viewer(context: Context, file: ChatFile): Intent {
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", cachedAttachment(context, file))
    val mime = if (file.mime == "application/octet-stream") context.contentResolver.getType(uri) ?: file.mime else file.mime
    return Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
}
