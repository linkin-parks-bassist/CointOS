"""Bounded Halogen/KFD and comm-aggregated RSS attribution evidence tests."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos import health_sidecar


def _stat_line(pid: int, comm: str, rss_pages: int) -> str:
    # Fields after ')': 0=state, 1=ppid, ..., 21=rss
    fields = ["R", "1"] + ["0"] * 19 + [str(rss_pages)]
    return f"{pid} ({comm}) " + " ".join(fields)


class HalogenKfdEvidenceTests(unittest.TestCase):
    def setUp(self):
        # Probe runs must not scan the operator's live /proc for process start times.
        for name in ("find_process_started_at", "find_scheduler_started_at"):
            started = patch.object(health_sidecar, name, return_value=None)
            started.start()
            self.addCleanup(started.stop)

    def test_read_meminfo_captures_anon_cached_and_gpu_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            memfile = Path(tmp) / "meminfo"
            memfile.write_text(
                "MemTotal:       129458564 kB\n"
                "MemFree:         2521568 kB\n"
                "MemAvailable:   57654084 kB\n"
                "Cached:         55091224 kB\n"
                "AnonPages:      47405852 kB\n"
                "SwapTotal:       8388604 kB\n"
                "SwapFree:           1440 kB\n"
                "GPUActive:      54974524 kB\n",
                encoding="utf-8",
            )
            parsed = health_sidecar.read_meminfo(memfile)
            self.assertEqual(parsed["AnonPages"], 47405852)
            self.assertEqual(parsed["Cached"], 55091224)
            self.assertEqual(parsed["GPUActive"], 54974524)
            summary = health_sidecar._meminfo_summary_gib(parsed)
            self.assertEqual(summary["anon_pages_gib"], 45.21)
            self.assertEqual(summary["cached_gib"], 52.54)
            self.assertEqual(summary["gpu_active_gib"], 52.43)
            self.assertEqual(summary["swap_used_gib"], 8.0)

    def test_kfd_snapshot_reads_only_bounded_metadata_and_aggregates_comms(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / "proc"
            kfd = Path(tmp) / "kfd"
            proc.mkdir()
            kfd.mkdir()
            # 1 GiB = 262144 pages of 4096 bytes
            pages_per_gib = 262144
            # Engine process: flash_serve
            eng = proc / "100"
            eng.mkdir()
            (eng / "stat").write_text(_stat_line(100, "flash_serve", 52 * pages_per_gib))
            (eng / "status").write_text(
                "Name:\tflash_serve\n"
                "State:\tR (running)\n"
                "VmRSS:\t54525952 kB\n"
                "RssAnon:\t715196 kB\n"
                "RssFile:\t53276960 kB\n"
                "VmSwap:\t185016 kB\n"
            )
            (eng / "cmdline").write_text("should-never-be-read")
            stats_dir = kfd / "100" / "stats_65183"
            stats_dir.mkdir(parents=True)
            (stats_dir / "evicted_ms").write_text("2199488\n")

            # Competing workload: 3 processes with identical comm
            for pid in (201, 202, 203):
                pdir = proc / str(pid)
                pdir.mkdir()
                (pdir / "stat").write_text(_stat_line(pid, "vivado", 10 * pages_per_gib))
                (pdir / "cmdline").write_text("secret-project-path")

            # Vanished process directory (no stat file)
            (proc / "999").mkdir()

            accessed: list[str] = []
            real_read = Path.read_text

            def audited_read(path, *args, **kwargs):
                accessed.append(path.name)
                return real_read(path, *args, **kwargs)

            with patch.object(Path, "read_text", audited_read), \
                 patch.object(health_sidecar.os, "sysconf", return_value=4096):
                snap = health_sidecar.read_halogen_kfd_snapshot(proc, kfd)

            self.assertEqual(set(accessed), {"stat", "status", "evicted_ms"})
            self.assertEqual(accessed.count("status"), 1)
            self.assertEqual(snap["skipped"], 1)
            self.assertFalse(snap["truncated"])
            self.assertEqual(len(snap["halogen"]), 1)
            self.assertEqual(snap["halogen"][0], {
                "pid": 100,
                "state": "R",
                "rss_gib": 52.0,
                "rss_anon_gib": 0.68,
                "rss_file_gib": 50.81,
                "swap_gib": 0.18,
                "kfd_evicted_ms": 2199488,
            })
            self.assertEqual(snap["top_rss_comms"], [
                {"comm": "flash_serve", "count": 1, "rss_gib": 52.0},
                {"comm": "vivado", "count": 3, "rss_gib": 30.0},
            ])

            capped = health_sidecar.read_halogen_kfd_snapshot(proc, kfd, limit=2)
            self.assertTrue(capped["truncated"])
            self.assertEqual(capped["examined"], 2)
            self.assertTrue(health_sidecar.read_halogen_kfd_snapshot(proc / "missing")["unavailable"])

    def test_kfd_snapshot_captures_llama_server_engine_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / "proc"
            kfd = Path(tmp) / "kfd"
            proc.mkdir()
            kfd.mkdir()
            pages_per_gib = 262144
            eng = proc / "321"
            eng.mkdir()
            (eng / "stat").write_text(_stat_line(321, "llama-server", 28 * pages_per_gib))
            (eng / "status").write_text(
                "Name:\tllama-server\n"
                "State:\tS (sleeping)\n"
                "VmRSS:\t29360128 kB\n"
                "RssAnon:\t1048576 kB\n"
                "RssFile:\t28311552 kB\n"
                "VmSwap:\t0 kB\n"
            )
            with patch.object(health_sidecar.os, "sysconf", return_value=4096):
                snap = health_sidecar.read_halogen_kfd_snapshot(proc, kfd)
            self.assertEqual(snap["halogen"], [{
                "pid": 321,
                "state": "S",
                "rss_gib": 28.0,
                "rss_anon_gib": 1.0,
                "rss_file_gib": 27.0,
                "swap_gib": 0.0,
            }])

    def test_probe_halogen_control_info_extracts_bounded_op(self):
        payload = json.dumps({
            "result": {
                "epoch": "abc123",
                "owners": ["cointel:a", "cointel:b"],
                "resident_state_bytes": 59768832,
                "control_operation": {
                    "op": "prefill", "phase": "generating", "age_seconds": 233.1,
                    "extra_ignored": "x",
                },
            },
        }).encode("utf-8")
        with patch.object(health_sidecar.urllib.request, "urlopen", return_value=io.BytesIO(payload)) as mock_open:
            info = health_sidecar.probe_halogen_control_info("http://127.0.0.1:8731/health")
        req = mock_open.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:8731/control")
        self.assertEqual(info, {
            "epoch": "abc123",
            "owner_count": 2,
            "resident_state_bytes": 59768832,
            "control_operation": {"op": "prefill", "phase": "generating", "age_seconds": 233.1},
        })
        with patch.object(health_sidecar.urllib.request, "urlopen", side_effect=TimeoutError):
            self.assertIsNone(health_sidecar.probe_halogen_control_info())

    def test_halogen_unresponsive_event_attaches_kfd_and_control_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            sc = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                events_db=Path(tmp) / "events.sqlite3",
                runtime_db=Path(tmp) / "runtime.sqlite3",
                scheduler_config=Path(tmp) / "missing-scheduler.json",
                cointos_config=Path(tmp) / "missing-cointos.json",
                unresponsive_seconds=60.0,
                dry_run=True,
            )
            sc._unresponsive_since["halogen"] = 100.0
            with patch.object(health_sidecar.time, "time", return_value=190.0), \
                 patch.object(health_sidecar, "_read_token", return_value="tok"), \
                 patch.object(health_sidecar, "probe_http", side_effect=[
                     (True, "HTTP 200"), (True, "HTTP 200"), (False, "timed out"),
                 ]), \
                 patch.object(health_sidecar, "flex_events_pipeline", return_value=(True, "ok")), \
                 patch.object(health_sidecar, "find_process_state", return_value=[]), \
                 patch.object(health_sidecar, "check_stuck_deliveries", return_value=[]), \
                 patch.object(health_sidecar, "check_hanging_requests", return_value=[]), \
                 patch.object(health_sidecar, "check_stalled_inference", return_value=[]), \
                 patch.object(health_sidecar, "check_runtime_push_status", return_value=(True, "ok")), \
                 patch.object(health_sidecar, "check_kv_cache_misses", return_value=(0, [])), \
                 patch.object(health_sidecar, "read_meminfo", return_value={
                     "MemTotal": 129458564, "MemAvailable": 57654084,
                     "AnonPages": 47405852, "Cached": 55091224,
                     "SwapTotal": 8388604, "SwapFree": 1440,
                 }), \
                 patch.object(health_sidecar, "read_pressure_vmstat", return_value={
                     "compact_stall": 330997, "workingset_refault_file": 441493209,
                     "pgmajfault": 96249774, "pgsteal_kswapd": 1285417459, "oom_kill": 1,
                 }), \
                 patch.object(health_sidecar, "read_halogen_kfd_snapshot", return_value={
                     "halogen": [{"pid": 1116564, "rss_file_gib": 50.8, "kfd_evicted_ms": 1799725}],
                     "top_rss_comms": [{"comm": "vivado", "count": 15, "rss_gib": 30.3}],
                     "examined": 500, "skipped": 0, "truncated": False,
                 }), \
                 patch.object(health_sidecar, "probe_halogen_control_info", return_value={
                     "control_operation": {"op": "prefill", "phase": "generating", "age_seconds": 233.0},
                 }), \
                 patch.object(health_sidecar, "find_process_rss_mb", return_value=[]), \
                 patch.object(health_sidecar, "check_push_lag", return_value=None), \
                 patch.object(health_sidecar, "DEFAULT_MESSENGER_TOKEN_FILE", Path(tmp) / "absent"), \
                 patch.object(sc, "emit", wraps=sc.emit) as emit:
                sc.run_probes()
            unresp = [c for c in emit.call_args_list if c.args[:2] == ("service.unresponsive", "halogen")]
            self.assertEqual(len(unresp), 1)
            details = unresp[0].args[4]
            self.assertEqual(details["error"], "timed out")
            self.assertEqual(details["meminfo"]["anon_pages_gib"], 45.21)
            self.assertEqual(details["kfd_memory"]["halogen"][0]["kfd_evicted_ms"], 1799725)
            self.assertEqual(details["kfd_memory"]["top_rss_comms"][0]["comm"], "vivado")
            self.assertEqual(details["control_info"]["control_operation"]["op"], "prefill")

    def test_journal_compaction_and_wedge_events_attach_halogen_evidence(self):
        compaction_line = (
            "Dec 04 10:35:26 halomit agent-inference-halogen[1115507]: "
            "halogen: the engine has not answered PING for 45s: "
            "the kernel is compacting host memory (compact_stall +9 since the last probe).\n"
        )
        wedge_line = (
            "Dec 04 10:36:00 halomit agent-inference-halogen[1115507]: "
            "halogen: the engine has not answered PING for 45s (engine state R, no compaction in progress)\n"
        )
        refusal_line = (
            "Dec 04 10:36:05 halomit agent-inference-halogen[1115507]: "
            "refused: prompt longer than the context\n"
        )

        class _FakeProc:
            def __init__(self, lines):
                self.stdout = iter(lines)

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

        with tempfile.TemporaryDirectory() as tmp:
            sc = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            with patch.object(health_sidecar, "STOP_EVENT") as stop, \
                 patch.object(
                     health_sidecar.subprocess,
                     "Popen",
                     return_value=_FakeProc([compaction_line, wedge_line, refusal_line]),
                 ), \
                 patch.object(health_sidecar, "read_meminfo", return_value={
                     "MemTotal": 129458564, "MemAvailable": 79194628,
                     "AnonPages": 27402728, "Cached": 71980820,
                     "SwapTotal": 8388604, "SwapFree": 3471600,
                 }), \
                 patch.object(health_sidecar, "read_pressure_vmstat", return_value={
                     "compact_stall": 337585, "workingset_refault_file": 548385880,
                     "pgmajfault": 106036955, "pgsteal_kswapd": 1402611442, "oom_kill": 2,
                 }), \
                 patch.object(health_sidecar, "read_halogen_kfd_snapshot", return_value={
                     "halogen": [{"pid": 1116564, "rss_file_gib": 64.7, "kfd_evicted_ms": 4460933}],
                     "top_rss_comms": [{"comm": "vivado", "count": 8, "rss_gib": 21.7}],
                     "examined": 500, "skipped": 0, "truncated": False,
                 }) as kfd_snap, \
                 patch.object(health_sidecar, "probe_halogen_control_info", return_value={
                     "control_operation": {"op": "prefill", "phase": "generating", "age_seconds": 45.2},
                 }) as ctrl_probe, \
                 patch.object(sc, "emit") as emit:
                # Loop once, read all three lines, then stop before restarting journalctl.
                stop.is_set.side_effect = [False, False, False, False, True]
                sc.watch_journal()

            self.assertEqual(emit.call_count, 3)
            self.assertEqual(kfd_snap.call_count, 2)
            self.assertEqual(ctrl_probe.call_count, 2)

            comp_ev = emit.call_args_list[0]
            self.assertEqual(comp_ev.args[:3], ("inference.compaction_storm", "halogen", "high"))
            self.assertEqual(comp_ev.args[4]["journal_line"], compaction_line.strip())
            self.assertEqual(comp_ev.args[4]["meminfo"]["anon_pages_gib"], 26.13)
            self.assertEqual(comp_ev.args[4]["vmstat"]["compact_stall"], 337585)
            self.assertEqual(comp_ev.args[4]["kfd_memory"]["top_rss_comms"][0]["comm"], "vivado")
            self.assertEqual(comp_ev.args[4]["control_info"]["control_operation"]["op"], "prefill")

            wedge_ev = emit.call_args_list[1]
            self.assertEqual(wedge_ev.args[:3], ("inference.engine_wedge", "halogen", "high"))
            self.assertEqual(wedge_ev.args[4]["kfd_memory"]["halogen"][0]["kfd_evicted_ms"], 4460933)

            refusal_ev = emit.call_args_list[2]
            self.assertEqual(refusal_ev.args[:3], ("inference.context_refusal", "halogen", "high"))
            self.assertEqual(refusal_ev.args[4], {"journal_line": refusal_line.strip()})


if __name__ == "__main__":
    unittest.main()
