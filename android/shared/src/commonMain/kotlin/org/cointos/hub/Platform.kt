package org.cointos.hub

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.painter.Painter
import java.io.File
import kotlinx.coroutines.CoroutineScope

expect abstract class PlatformUri {
    abstract override fun toString(): String
}

expect fun emptyPlatformUri(): PlatformUri
expect fun parsePlatformUri(raw: String): PlatformUri

expect fun monotonicNanos(): Long
expect fun monotonicMillis(): Long

expect fun hubLog(tag: String, message: String, error: Throwable? = null)

expect fun defaultServerOrigin(): String

expect fun openExternalTarget(target: String): Boolean

expect fun formatByteSize(bytes: Long): String

interface HubPrefs {
    fun getBoolean(key: String, default: Boolean): Boolean
    fun putBoolean(key: String, value: Boolean)
    fun getString(key: String, default: String? = null): String?
    fun putString(key: String, value: String?)
}

@Composable
expect fun rememberHubPrefs(): HubPrefs

@Composable
expect fun ActiveEffect(vararg keys: Any?, block: suspend CoroutineScope.() -> Unit)

@Composable
expect fun PlatformBackHandler(enabled: Boolean = true, onBack: () -> Unit)

@Composable
expect fun coinAvatarPainter(agentId: String): Painter?

@Composable
expect fun rememberPlatformCopyText(): (String) -> Unit

@Composable
expect fun rememberPlatformSend(hub: Hub, agentId: String): (retryPrevious: Boolean) -> Unit

@Composable
expect fun rememberPlatformFilePicker(onPick: (Pick) -> Unit): () -> Unit

@Composable
expect fun PlatformComposerHost(onSend: () -> Unit, onAttach: (Pick) -> Unit, onNewline: () -> Unit, content: @Composable () -> Unit)

expect val platformSwipeReply: Boolean
expect val platformComposerUsesTextFieldValue: Boolean
expect fun Modifier.platformContextMenu(onOpen: () -> Unit): Modifier

@Composable
expect fun PlatformInlineMedia(hub: Hub, message: Message, file: ChatFile, gesture: ListMenuGesture)

@Composable
expect fun PlatformReplyImage(hub: Hub, reply: ReplyReference)

@Composable
expect fun FileLink(hub: Hub, file: ChatFile)

@Composable
expect fun rememberPlatformCacheDir(): File

@Composable
expect fun rememberDictation(hub: Hub, id: String): Dictation

@Composable
expect fun rememberOnChatMessageSeen(): (Server, Agent, Message) -> Unit

@Composable
expect fun isImeVisibleNow(): Boolean

@Composable
expect fun PlatformSelectableText(content: @Composable () -> Unit)

expect fun platformDeviceLabel(): String
