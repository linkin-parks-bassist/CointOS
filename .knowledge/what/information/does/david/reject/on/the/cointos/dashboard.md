---
status: green
revised_at: "2026-12-05T12:22:38+00:00"
---

David rejects dashboard information nobody acts on, and a column or panel without valuable content should not exist at all. Filling it with a placeholder such as "—" is not acceptable. The page in `cointos/dashboard.py` therefore omits:

- A "Needs attention" box at the top, and alert dismissal, which existed only to clear that box.
- Typical-speed columns: per-agent prefill and decode EWMAs, and per-job typical decode.
- A Jobs column in the Agents table. Its open and lifetime job counts misled ("6 open jobs" when none was running), and a running-only count was nearly always empty.
- A jobs list. David wants to see which agents are working and what they are doing, not jobs as records. Persistent agents, jobs and interactive sessions are all agents to him.
- Tallies of finished, cancelled, deleted or disabled items, such as the old jobs footer and the Upcoming footer.
- Counts of open-but-idle leftovers presented as activity, such as "8 sessions open".
- Labels whose meaning is not obvious where they sit, such as a "100 tok/s" scale label on the throughput chart, which read as a stray caption.
- A trail of a turn's earlier tool names ("after execute, execute, execute"). Nearly every MCP call goes through OpenCode's `execute`, so it said nothing.

The page shows what is happening now instead, in the Working now panel. Each problem shows where its subject lives. Exhausted, failed or stopped agents show in their Agents row. An unreachable scheduler shows in Local inference. Low GPU admission headroom and a hot GPU show amber or red in the side column. Overdue schedules show amber in Upcoming. Health alerts and failures show as events in Activity. Failing event sources and a health sidecar silent for over five minutes show in Runtime totals.
