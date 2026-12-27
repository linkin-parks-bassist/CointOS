package org.cointos.hub

import java.util.UUID

data class Agent(val id: String, val parent: String?, val title: String, val state: String, val archived: Boolean)
data class Message(val id: String, val from: String, val to: String, val text: String, val at: Long, val mine: Boolean)
data class Timer(val id: String, val label: String, val due: Long?)
data class Overview(val phases: Map<String, String>, val timers: List<Timer>)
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
