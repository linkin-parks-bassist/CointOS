package org.cointos.hub

import android.os.Bundle
import android.view.inputmethod.EditorInfo
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.lifecycle.lifecycleScope
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

// Only compiled into the isolated emulator fixture. No pairing or network requests.
class ImeActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val hub = Hub(Server.restore(null, false), lifecycleScope, rosterSource = { emptyList() },
            summarySource = { Overview(emptyMap(), emptyList()) })
        val id = "fixture"
        val release = CountDownLatch(1)
        setContent {
            MaterialTheme {
                Surface(Modifier.fillMaxSize()) {
                    Column(Modifier.systemBarsPadding().imePadding()) {
                        val view = LocalView.current
                        Row {
                            Button({ release.countDown() }) { Text("Release") }
                            // Force the ordering even on keyboards that send without
                            // committing their highlighted suggestion.
                            Button({
                                checkNotNull(view.onCreateInputConnection(EditorInfo())).apply {
                                    beginBatchEdit()
                                    setComposingRegion(0, 3)
                                    commitText("The", 1)
                                    performEditorAction(EditorInfo.IME_ACTION_SEND)
                                    endBatchEdit()
                                    closeConnection()
                                }
                            }) { Text("Batch send") }
                        }
                        Text("Receipt: ${hub.receipts[id] ?: "pending"}")
                        Spacer(Modifier.weight(1f))
                        Composer(hub, id) {
                            hub.send(id, { error("Unexpected upload") }) {
                                check(release.await(120, TimeUnit.SECONDS))
                                it.text
                            }
                        }
                    }
                }
            }
        }
    }
}
