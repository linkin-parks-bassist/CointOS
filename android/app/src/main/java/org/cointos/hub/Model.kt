package org.cointos.hub

import java.util.UUID

data class Agent(val id: String, val parent: String?, val title: String, val state: String, val archived: Boolean,
                 val purpose: String? = null)
fun String.displayName(): String {
    if (startsWith("event_") || startsWith("evt_") || startsWith("ses_")) return "Agent"
    return replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
}
val Agent.displayName get() = title.displayName()
data class Message(val id: String, val from: String, val to: String, val text: String, val at: Long, val mine: Boolean, val files: List<ChatFile> = emptyList())
fun Message.directWith(agent: String?) = if (mine) to == agent
    else from == agent && to in setOf("mailbox:dashboard-chat", "user", "dashboard")

data class Timer(val id: String, val label: String, val due: Long?, val purpose: String, val ownerId: String?)
data class Phase(val actual: String?, val desired: String?, val lastActive: Long? = null, val locality: String? = null)
data class Overview(val phases: Map<String, Phase>, val timers: List<Timer>)
fun Overview.calendar(agent: String) = timers.filter { it.ownerId == agent }.sortedBy { it.due ?: Long.MAX_VALUE }
data class Submission(val to: String, val text: String, val id: String = UUID.randomUUID().toString())

fun submission(to: String, text: String, pending: Submission?): Submission =
    pending?.takeIf { it.to == to && it.text == text } ?: Submission(to, text)

fun branches(agents: List<Agent>): List<Pair<Agent, Int>> = buildList {
    val children = agents.groupBy { it.parent }
    val seen = mutableSetOf<String>()
    for (root in children[null].orEmpty() + agents) {
        val stack = ArrayDeque(listOf(root to 0))
        while (stack.isNotEmpty()) {
            val (agent, depth) = stack.removeLast()
            if (seen.add(agent.id)) {
                add(agent to depth)
                children[agent.id].orEmpty().asReversed().forEach { stack.addLast(it to depth + 1) }
            }
        }
    }
}

enum class Tone { Working, Ready, Waiting, Trouble, Quiet }

fun phaseName(state: String) = state.replace('_', ' ').replaceFirstChar { it.uppercase() }

// Ready, completed and active share an ink, so keep specific non-default phases legible.
fun phaseCaption(state: String) = phaseName(state).takeUnless { it.equals("active", ignoreCase = true) }

fun tone(state: String?) = when (state?.lowercase()) {
    "running", "executing", "generating" -> Tone.Working
    "active", "ready", "completed", "done" -> Tone.Ready
    "paused", "held", "hold", "queued", "creating", "starting", "stopped" -> Tone.Waiting
    "failed", "dead", "error", "crashed", "offline" -> Tone.Trouble
    else -> Tone.Quiet
}

fun Agent.warning(phase: Phase?): String? = buildList {
    if (archived) add("This agent has finished. Sending a message may start a new agent.")
    if (listOf(state, phase?.actual, phase?.desired).any { it in setOf("paused", "held", "hold", "stopped") })
        add("On hold · Sending won’t resume this agent.")
}.joinToString(" ").ifEmpty { null }

fun Agent.ancestors(index: Map<String, Agent>): List<String> = buildList {
    val seen = mutableSetOf(id)
    var next = parent
    while (next != null && seen.add(next)) {
        add(next)
        next = index[next]?.parent
    }
}.asReversed()

enum class Filter { All, Drafts }
data class RowData(val agent: Agent, val depth: Int, val children: Int)

// Matching results are flat, so a folded or archived ancestor cannot hide a hit.
fun visibleRows(tree: List<Pair<Agent, Int>>, filter: Filter, query: String, folded: Set<String>, drafts: Set<String>): List<RowData> {
    val term = query.trim()
    if (filter != Filter.All || term.isNotEmpty()) return tree.mapNotNull { (a, _) ->
        val matches = when (filter) {
            Filter.All -> true
            Filter.Drafts -> a.id in drafts
        }
        if (matches && (a.title.contains(term, true) || a.id.contains(term, true) ||
                a.purpose?.contains(term, true) == true)) RowData(a, 0, 0) else null
    }
    val children = tree.map { it.first }.filterNot { it.archived }.groupingBy { it.parent }.eachCount()
    val visible = mutableMapOf<String, Int>()
    val hidden = mutableSetOf<String>()
    return buildList {
        for ((a, _) in tree) {
            if (a.archived) continue
            if (a.parent in hidden) {
                hidden.add(a.id)
                continue
            }
            val depth = visible[a.parent]?.plus(1) ?: 0
            visible[a.id] = depth
            if (a.id in folded) hidden.add(a.id)
            add(RowData(a, depth, children[a.id] ?: 0))
        }
    }
}
