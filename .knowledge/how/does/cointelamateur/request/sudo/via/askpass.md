---
status: green
revised_at: "2026-12-06T03:48:44+00:00"
---

Cointelamateur uses `~/.local/bin/cointos-sudo COMMAND [ARG ...]` to request sudo through David's desktop askpass dialog. David explicitly authorizes this capability for privileged actions within his requests. Announce the specific action through the user-facing channel before invoking it. Batch related work in one script when appropriate, using `cointos-sudo /bin/bash /absolute/path/to/script.sh`. Authentication and failure handling follow `global:how/to/obtain/sudo-authorization.md`; passwords never enter chat, files or agent stdin.

`cointos/sudo.py` invokes `systemd-run --user --pipe --wait --collect --quiet --service-type=exec`, preserving cwd and literal command arguments. The desktop user manager launches `/usr/bin/sudo --askpass -- COMMAND ...` with `SUDO_ASKPASS` pointing to the installed helper and its own desktop environment. Command I/O passes through directly and the exit status is returned. A missing executable helper fails before launch. There is no automatic retry or sudo-policy change. A reachable user manager and logged-in desktop are required.

Direct sudo cannot elevate inside the ordinary native bubblewrap user namespace. The privileged command runs on the host, outside those masks; the normal worker retains its existing confinement. This helper is an explicitly authorized host execution path, not a security boundary against another process running as the same OS user.

The CLI is packaged in pyproject.toml, linked by scripts/install and installed at ~/.local/bin/cointos-sudo. Global startup orientation exposes the authorization and invocation without replacing any worker or session.

Verification: focused generated tests cover literal argv, helper validation, inherited I/O and exit status. A generated masked namespace launched the installed helper with `/usr/bin/id -u` and returned `0` with exit status 0 through host sudo on 6 December 2026. A separate generated namespace check established host `NoNewPrivs: 0`. These checks establish the transport and root execution, without inspecting retained agent conversations. No systemd user-bus call is placed in a knowledge-tree proof.
