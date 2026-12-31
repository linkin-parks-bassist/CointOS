---
status: green
revised_at: "2026-12-31T04:09:44+00:00"
---

bootstrap() in cointos/knowledge.py seeds every new agent folder's .knowledge tree from module constants (COMMON, USER_MESSAGES, OBLIGATIONS, RECOVERY, TASKS), one leaf each. kt enforces a 500 whitespace-word hard cap per leaf, so every constant must stay under it; when event-handling guidance grows, split it into a new focused constant and inline it from the parent leaf with a standalone `![[address]]` directive instead of expanding one constant.

On 2026-12-31 the kt install that began enforcing the cap rejected the then-single 550-word COMMON seed, making every spawn_ephemeral fail with HTTP 400 until the constants were split (commit 8b175c9b).

Proof:

```bash
.venv/bin/python -m pytest tests/cointos/test_knowledge_startup.py -q
```
