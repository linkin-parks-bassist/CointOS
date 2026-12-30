package org.cointos.hub

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.text.BreakIterator
import kotlinx.coroutines.delay

// Only the growing line reads this state. History, disclosures and page parsing
// stay on the snapshot cadence. Finish within the 500 ms quiet-read interval.
internal class TailAppend(val line: TurnLine, private val start: Int) {
    var shown by mutableStateOf(line.text.take(start))
        private set

    suspend fun play() {
        val text = line.text
        val boundaries = BreakIterator.getCharacterInstance().apply { setText(text) }
        val steps = minOf(9, text.length - start)
        for (step in 1..steps) {
            val end = start + ((text.length - start) * step + steps - 1) / steps
            val cut = if (boundaries.isBoundary(end)) end else boundaries.following(end)
            shown = text.take(cut)
            if (cut == text.length) return
            delay(48)
        }
    }
}

internal fun tailAppend(old: List<TurnBlock>, page: List<TurnBlock>): TailAppend? {
    val last = page.lastOrNull() ?: return null
    if (old.isEmpty() || last.kind !in listOf(TuiKind.Text, TuiKind.Thinking)) return null
    if (page.lastOrNull { it.kind == TuiKind.Assistant || it.kind == TuiKind.User ||
            it.kind == TuiKind.System }?.kind != TuiKind.Assistant) return null
    val line = last.body.lastOrNull() ?: return null
    val prior = old.last()
    val prefix = if (prior.key == last.key) {
        if (prior.kind != last.kind || prior.body.size > last.body.size) return null
        prior.body.lastOrNull()?.takeIf { it.key == line.key }?.text.orEmpty()
    } else ""
    if (!line.text.startsWith(prefix) || line.text.length <= prefix.length + 1) return null
    return TailAppend(line, prefix.length)
}
