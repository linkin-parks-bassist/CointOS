---
status: green
revised_at: "2026-12-28T03:09:51+00:00"
---

Never stop or restart `cointos`, `cointos-scheduler@*` or `cointos-inference` with a bare `systemctl --user` command. Use `cointos restart <targets>` (which opens and closes a bounded maintenance window), or before a manual restart run `cointos maintenance begin <targets> --seconds N --reason "deploy: ..."`, restore the units, verify health and in-flight owners, then `cointos maintenance end`. A bare systemctl stop/restart severs in-flight native turns, causes `inference.error` retries, and raises critical `inference.model_reloaded` alerts because no maintenance window exists when the engine logs `halogen: stop requested; shutting down`. Restart only the units being deployed, and leave healthy unrelated units running. See [[how/to/install/cointos.md]].
