---
status: green
revised_at: "2026-12-06T03:48:45+00:00"
---

A station's directory sets process/native-session cwd independently of permissions. Omitting tools enables all native tools; omitting filesystem_roots gives ordinary OS-user filesystem access. Explicit tools or filesystem_roots still narrow access, including empty lists. read_paths, knowledge_read and knowledge_write supplement an explicit filesystem ceiling. No permission prompt is required for granted tools or external directories.

Without explicit filesystem_roots, worker.launch starts OpenCode normally. When forbidden_roots is nonempty, a bubblewrap user/mount/PID namespace exposes the ordinary filesystem but masks those resolved directory paths with readonly mode-000 mounts. Capabilities are dropped and /proc belongs to the private PID namespace. Normal parent listing, binaries and newly created siblings remain accessible. Symlink aliases resolve to the masked target. This requires bubblewrap; explicit filesystem allowlists retain Landlock ABI 3+ enforcement. Neither mode edits global OpenCode settings.

Cointelamateur has an explicitly authorized host sudo request path through `cointos-sudo`; [[how/does/cointelamateur/request/sudo/via/askpass.md]] owns it. The normal shell stays confined, while the requested privileged command runs outside those masks under the desktop user manager and sudo authentication.

A stopped same-backend station repair may preserve unfinished inputs rather than refusing them. Rebind retains the native session ID and canonical requests. worker.relocate_native_session changes only session_v2.directory for that session before server launch. Different-backend changes still reject unsettled requests. Existing holds remain authoritative; replacing a controller does not update already-loaded worker/native permissions.

Evidence: service.py, worker.py and confinement.py; host tests/test_permissive_access.py executes generated binaries and checks ordinary files/new siblings plus denied read/list/write/exec/symlink access. tests/test_backend_change.py preserves an interrupted request/session across permissions repair. Existing native station tests qualify explicit restriction/relocation mechanics with generated data, not unrestricted live-agent behavior.
