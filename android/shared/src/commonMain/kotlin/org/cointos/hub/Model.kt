package org.cointos.hub

import java.util.UUID

data class Agent(val id: String, val parent: String?, val title: String, val state: String, val archived: Boolean,
                 val purpose: String? = null, val temporary: Boolean = parent != null)
fun String.displayName(): String {
    if (startsWith("event_") || startsWith("evt_") || startsWith("ses_")) return "Agent"
    return replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
}
val Agent.displayName get() = title.displayName()
data class Message(val id: String, val from: String, val to: String, val text: String, val at: Long, val mine: Boolean,
                   val files: List<ChatFile> = emptyList(), val seq: Long = 0, val reply: ReplyReference? = null,
                   val dictated: Boolean = false, val alarm: Boolean = false, val alarmTitle: String? = null)
private val USER_ENDPOINTS = setOf("mailbox:dashboard-chat", "user", "dashboard")
fun Message.directWith(agent: String?) = if (mine) to == agent
    else from == agent && to in USER_ENDPOINTS

fun Message.withUser() = mine || from in USER_ENDPOINTS || to in USER_ENDPOINTS

// Chat feed for one agent: only traffic involving the user, never agent-to-agent messages.
fun List<Message>.chatWith(agent: String?): List<Message> = filter { it.withUser() }
data class Timer(val id: String, val label: String, val due: Long?, val purpose: String, val ownerId: String?)
data class Phase(val actual: String?, val desired: String?, val lastActive: Long? = null, val locality: String? = null,
                 val activeChildren: Int = 0, val refreshingContext: Boolean = false,
                 val modelLabel: String? = null, val context: ContextUsage? = null)
data class ContextUsage(val used: Long, val limit: Long, val threshold: Float?)

data class AgentStatus(val state: String, val label: String, val animateRunning: Boolean)

fun Agent.status(phase: Phase?, live: OverviewStatus? = null): AgentStatus {
    val own = live?.phase?.takeUnless { it == "unknown" } ?: phase?.actual ?: state
    val jobs = phase?.activeChildren ?: 0
    val shown = when {
        phase?.refreshingContext == true -> "refreshing_context"
        jobs > 0 && own in setOf("idle", "waiting", "queued", "active", "ready", "unknown") -> "running"
        else -> own
    }
    return AgentStatus(shown, phaseName(shown), live?.animate(phase?.locality) ?: (phase?.locality == "hosted" || shown in setOf("prefilling", "decoding")))
}

data class Overview(val phases: Map<String, Phase>, val timers: List<Timer>)
fun Overview.calendar(agent: String) = timers.filter { it.ownerId == agent }.sortedBy { it.due ?: Long.MAX_VALUE }
data class Submission(val to: String, val text: String, val id: String = UUID.randomUUID().toString(),
                      val replyTo: String? = null, val dictated: Boolean = false)

fun submission(to: String, text: String, pending: Submission?, replyTo: String? = null): Submission =
    pending?.takeIf { it.to == to && it.text == text && it.replyTo == replyTo }
        ?: Submission(to, text, replyTo = replyTo)

fun ephemeraSection(parent: String, agents: Collection<Agent>, phases: Map<String, Phase>): List<Agent>? =
    agents.filter { agent ->
        agent.parent == parent && agent.temporary && !agent.archived &&
            (phases[agent.id]?.actual ?: agent.state).let { it == "active" || tone(it) == Tone.Working }
    }.takeIf { it.isNotEmpty() }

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

fun phaseName(state: String) = if (state.equals("refreshing_context", ignoreCase = true)) "Refreshing"
    else state.replace('_', ' ').replaceFirstChar { it.uppercase() }

// Ready, completed and active share an ink, so keep specific non-default phases legible.
fun phaseCaption(state: String) = phaseName(state).takeUnless { it.equals("active", ignoreCase = true) }

fun tone(state: String?) = when (state?.lowercase()) {
    "running", "executing", "generating", "decoding" -> Tone.Working
    "active", "ready", "completed", "done" -> Tone.Ready
    "prefilling", "benched", "paused", "held", "hold", "queued", "creating", "starting", "stopped" -> Tone.Waiting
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
fun homeAgents(tree: List<Pair<Agent, Int>>, filter: Filter, query: String, drafts: Set<String>): List<Agent> {
    val term = query.trim()
    return tree.map { it.first }.filter { a ->
        !a.temporary && !a.archived && (filter == Filter.All || a.id in drafts) &&
            (a.title.contains(term, true) || a.id.contains(term, true) || a.purpose?.contains(term, true) == true)
    }
}
