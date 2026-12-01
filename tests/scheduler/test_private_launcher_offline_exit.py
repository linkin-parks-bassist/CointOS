"""Private launcher abnormal-exit teardown and tmpfs cleanup while runtime is offline."""
from __future__ import annotations

import pytest

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from cointos_scheduler import private_session

pytestmark = pytest.mark.slow

PROMPT_CANARY = "GENERATED-PRIVATE-PROMPT-CANARY-9812"
TMPFS_CANARY = "GENERATED-PRIVATE-TMPFS-CANARY-7654"
LOG_CANARY = "GENERATED-PRIVATE-LOG-CANARY-5432"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _can_run_real_tmpfs_launcher() -> bool:
    try:
        Path("/proc/self/stat").read_text()
        Path("/proc/sys/kernel/random/boot_id").read_text()
        with tempfile.TemporaryDirectory(prefix="cointos-private-probe-", dir="/dev/shm"):
            return True
    except OSError:
        return False


def _make_fake_native(
    path: Path, *, ignore_sigterm: bool = False, exit_barrier: Path | None = None
) -> None:
    barrier_path = str(exit_barrier) if exit_barrier is not None else None
    path.write_text(
        f"""#!{sys.executable}
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

if {ignore_sigterm!r}:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

assert os.environ["OPENCODE_DB"] == ":memory:"
private_dir = Path(os.environ["OPENCODE_CONFIG"]).parent
log_path = Path(os.environ["XDG_DATA_HOME"]) / "opencode" / "log" / "opencode.log"
assert log_path.resolve() == Path("/dev/null")
assert log_path.is_symlink()
try:
    with log_path.open("a") as sink:
        sink.write({LOG_CANARY!r})
except PermissionError:
    pass
(Path(os.environ["XDG_STATE_HOME"]) / "canary.txt").write_text({TMPFS_CANARY!r})
(Path(os.environ["TMPDIR"]) / "session.db").write_text({PROMPT_CANARY!r})

grandchild = subprocess.Popen(
    [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"]
    if {ignore_sigterm!r}
    else [sys.executable, "-c", "import time; time.sleep(60)"]
)
print(f"READY {{os.getpid()}} {{grandchild.pid}} {{private_dir}}", flush=True)
barrier = {barrier_path!r}
if barrier is not None:
    deadline = time.monotonic() + 10.0
    while not Path(barrier).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    raise SystemExit(0)
time.sleep(60)
"""
    )
    path.chmod(0o700)


class PrivateLauncherOfflineExit(unittest.TestCase):
    def _start_runtime(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/backends":
                    self.reply({"local": {"location": "local", "context": 131072, "output": 8192}})
                else:
                    self.send_error(404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, body))
                self.reply(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        stopped = {"done": False}

        def stop():
            if not stopped["done"]:
                stopped["done"] = True
                server.shutdown()
                server.server_close()

        self.addCleanup(stop)
        return calls, f"http://127.0.0.1:{server.server_port}", stop

    def _wait_until(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def _assert_no_canaries(self, root: Path):
        for item in root.rglob("*"):
            if item.is_file():
                self.assertNotEqual(item.suffix, ".db", f"unexpected database file: {item}")
                data = item.read_bytes()
                for canary in (PROMPT_CANARY.encode(), TMPFS_CANARY.encode(), LOG_CANARY.encode()):
                    self.assertNotIn(canary, data, f"canary leaked in {item}")

    def test_abnormal_exit_cleanup_kills_real_process_group_and_removes_tmpfs_when_runtime_offline(self):
        _, url, stop_runtime = self._start_runtime()
        # Take the loopback runtime offline so janitor's HTTP delete hits real ConnectionRefusedError.
        stop_runtime()

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "runtime-root"
            root.mkdir()
            (root / "token").write_text("GENERATED-OFFLINE-ROOT")
            fake_tmpfs = base / "tmpfs"
            fake_tmpfs.mkdir()
            private_dir = Path(tempfile.mkdtemp(prefix="cointos-private-", dir=str(fake_tmpfs)))
            foreign_dir = base / "foreign-keep"
            foreign_dir.mkdir()
            (foreign_dir / "keep.txt").write_text("preserve")

            binary = base / "fake-native"
            _make_fake_native(binary, ignore_sigterm=True)

            with (
                mock.patch.object(private_session, "configured_settings", return_value={}),
                mock.patch.object(private_session, "configured_cli", return_value={}),
            ):
                env = private_session.environment(
                    private_dir, url, "GENERATED-BOUND-KEY", "private-offline-fixture", context=131072, output=8192
                )

            child = subprocess.Popen(
                [str(binary)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            grandchild_pid = None
            read_fd, write_fd = os.pipe()
            try:
                line = child.stdout.readline().strip()
                if not line.startswith("READY "):
                    self.fail(f"unexpected child output: {line!r}, stderr={child.stderr.read()!r}")
                _, child_s, grand_s, _ = line.split(" ", 3)
                self.assertEqual(int(child_s), child.pid)
                grandchild_pid = int(grand_s)
                self.assertTrue(_pid_alive(child.pid))
                self.assertTrue(_pid_alive(grandchild_pid))
                self.assertTrue((private_dir / "state" / "canary.txt").is_file())
                self.assertTrue((private_dir / "tmp" / "session.db").is_file())

                # Simulate abnormal launcher death: write end closes without b"done".
                os.close(write_fd)
                write_fd = -1
                with mock.patch.object(private_session, "TMPFS_DIR", fake_tmpfs):
                    rc = private_session._cleanup(
                        read_fd, child.pid, str(private_dir), url, str(root), "private-offline-fixture"
                    )
                    read_fd = -1
                self.assertEqual(rc, 0)
                child.wait(timeout=5)
                self.assertTrue(
                    self._wait_until(lambda: not _pid_alive(child.pid) and not _pid_alive(grandchild_pid)),
                    "child and grandchild process group were not torn down",
                )
                self.assertFalse(private_dir.exists(), "private tmpfs directory was not removed")
                self._assert_no_canaries(root)

                # Foreign directories outside TMPFS_DIR must be rejected and left intact.
                f_read, f_write = os.pipe()
                try:
                    os.close(f_write)
                    with mock.patch.object(private_session, "TMPFS_DIR", fake_tmpfs):
                        self.assertEqual(
                            private_session._cleanup(f_read, 0, str(foreign_dir), url, str(root), "foreign"), 1
                        )
                finally:
                    os.close(f_read)
                self.assertTrue((foreign_dir / "keep.txt").is_file())
            finally:
                if write_fd >= 0:
                    os.close(write_fd)
                if read_fd >= 0:
                    os.close(read_fd)
                if child.poll() is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait(timeout=2)
                if grandchild_pid and _pid_alive(grandchild_pid):
                    try:
                        os.kill(grandchild_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if child.stdout:
                    child.stdout.close()
                if child.stderr:
                    child.stderr.close()

    def _run_offline_exit_case(self, *, kill_signal: int | None, ignore_sigterm: bool):
        calls, url, stop_runtime = self._start_runtime()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "runtime-root"
            root.mkdir()
            (root / "token").write_text("GENERATED-OFFLINE-ROOT")
            binary = Path(temp) / "fake-native"
            barrier = Path(temp) / "release-leader" if kill_signal is None else None
            _make_fake_native(binary, ignore_sigterm=ignore_sigterm, exit_barrier=barrier)
            code = (
                "from pathlib import Path;"
                "from cointos_scheduler import private_session as p, processes;"
                "processes.STOP_GRACE_SECONDS = 0.05;"
                f"p.BINARY = Path({str(binary)!r});"
                "p.configured_settings = lambda: {};"
                "p.configured_cli = lambda: {};"
                f"raise SystemExit(p.main(['--url', {url!r}, '--root', {str(root)!r}, 'run', {PROMPT_CANARY!r}]))"
            )
            launcher = subprocess.Popen(
                [sys.executable, "-c", code],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            child_pid = None
            grandchild_pid = None
            private_dir = None
            try:
                line = launcher.stdout.readline().strip()
                if not line.startswith("READY "):
                    self.fail(f"unexpected launcher output: {line!r}, stderr={launcher.stderr.read()!r}")
                _, child_s, grand_s, dir_s = line.split(" ", 3)
                child_pid, grandchild_pid, private_dir = int(child_s), int(grand_s), Path(dir_s)
                self.assertTrue(_pid_alive(child_pid))
                self.assertTrue(_pid_alive(grandchild_pid))
                self.assertEqual(private_dir.parent, Path("/dev/shm"))
                self.assertTrue(private_dir.name.startswith("cointos-private-"))
                self.assertTrue((private_dir / "state" / "canary.txt").is_file())
                self.assertTrue((private_dir / "tmp" / "session.db").is_file())
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], "/instances")

                stop_runtime()

                if kill_signal is None:
                    barrier.write_text("exit")
                    self.assertEqual(launcher.wait(timeout=5), 0)
                else:
                    launcher.send_signal(kill_signal)
                    launcher.wait(timeout=5)

                self.assertTrue(
                    self._wait_until(lambda: not _pid_alive(child_pid) and not _pid_alive(grandchild_pid)),
                    "child process group was not torn down after launcher exit",
                )
                self.assertTrue(
                    self._wait_until(lambda: not private_dir.exists()),
                    f"private tmpfs directory was not cleaned up: {private_dir}",
                )
                self._assert_no_canaries(root)
            finally:
                if barrier is not None:
                    try:
                        barrier.touch()
                    except OSError:
                        pass
                if launcher.poll() is None:
                    launcher.kill()
                    launcher.wait(timeout=2)
                for pid in (grandchild_pid, child_pid):
                    if pid and _pid_alive(pid):
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                if launcher.stdout:
                    launcher.stdout.close()
                if launcher.stderr:
                    launcher.stderr.close()

    @unittest.skipUnless(_can_run_real_tmpfs_launcher(), "requires writable /dev/shm and readable /proc")
    def test_launcher_sigkill_while_runtime_offline_tears_down_group_and_tmpfs(self):
        self._run_offline_exit_case(kill_signal=signal.SIGKILL, ignore_sigterm=False)

    @unittest.skipUnless(_can_run_real_tmpfs_launcher(), "requires writable /dev/shm and readable /proc")
    def test_launcher_sigterm_while_runtime_offline_escalates_and_cleans_tmpfs(self):
        self._run_offline_exit_case(kill_signal=signal.SIGTERM, ignore_sigterm=True)

    @unittest.skipUnless(_can_run_real_tmpfs_launcher(), "requires writable /dev/shm and readable /proc")
    def test_leader_normal_exit_while_runtime_offline_kills_grandchild_and_cleans_tmpfs(self):
        self._run_offline_exit_case(kill_signal=None, ignore_sigterm=True)


if __name__ == "__main__":
    unittest.main()
