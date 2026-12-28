package org.cointos.hub

import androidx.compose.ui.graphics.Color

// Palette sampled from live OpenCode TUI renders (tmux capture-pane -e): page #080808,
// content panel #141414, user gutter #7699FE, Thought header #96672B, dim grey #808080,
// connected green #9EE77A, body text near-white #E6E6E6.
internal val TuiPage = Color(0xFF0A0A0A)
internal val TuiPanel = Color(0xFF141414)
internal val TuiInk = Color(0xFFE6E6E6)
internal val TuiThinking = Color(0xFFB8B8B8)
internal val TuiDim = Color(0xFF808080)
internal val TuiGrey = Color(0xFF9A9A9A)
internal val TuiGutter = Color(0xFF3A3A3A)
internal val TuiBlue = Color(0xFF7699FE)
internal val TuiAmber = Color(0xFFC98A45)
internal val TuiGreen = Color(0xFF9EE77A)
internal val TuiRed = Color(0xFFFF7B72)

enum class TuiKind { User, Assistant, System, Thinking, Tool, Detail, Error, Text }

// Classify one transcript row label from cointos/chat.py for TUI-style rendering.
internal fun tuiKind(label: String): TuiKind = when {
    label == "user" -> TuiKind.User
    label == "assistant" -> TuiKind.Assistant
    label in setOf("system", "idle") -> TuiKind.System
    label == "Thinking" -> TuiKind.Thinking
    label == "error" -> TuiKind.Error
    label in setOf("input", "output", "file", "text") -> TuiKind.Detail
    else -> TuiKind.Tool // Tool headers arrive as "name · status".
}
