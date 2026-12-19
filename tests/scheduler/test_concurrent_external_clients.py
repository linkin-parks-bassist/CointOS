"""Concurrent external local clients with per-client identity headers and canonical holds."""
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession

from cointos_scheduler import local_client, service, store
from tests.scheduler.test_runtime import start

CANARY_A = "GENERATED-CLIENT-A-CANARY-1111"
CANARY_B = "GENERATED-CLIENT-B-CANARY-2222"


class ConcurrentExternalClients(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.state_dir = self.directory / "state"
        cfg = {
            "poll_seconds": 0.01,
            "slice_seconds": 0.02,
            "backends": {
                "local": {
                    "mode": "step",
                    "location": "local",
                    "model": "fixture",
                    "context": 131072,
                    "output": 8192,
                    "adapter": "cointos_scheduler.control_socket",
                    "namespace": "fixture",
                    "snapshots": True,
                }
            },
        }
        self.app = service.application(self.state_dir, cfg, "http://unused")
        self.runner, self.url = await start(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.root_headers = {"Authorization": "Bearer " + self.app["service"]["token"]}

        self.config_path = self.directory / "client-config" / "opencode.json"
        self.binding_id = await asyncio.to_thread(
            local_client.configure,
            self.url,
            self.state_dir,
            self.config_path,
            backend="local",
            provider="runtime-local",
        )
        settings = json.loads(self.config_path.read_text())
        provider = settings["providers"]["runtime-local"]
        self.client_api_key = provider["settings"]["apiKey"]
        self.client_headers = {"Authorization": "Bearer " + self.client_api_key}

    async def post(self, path, body, headers=None):
        async with self.http.post(self.url + path, json=body, headers=headers or self.root_headers) as response:
            text_or_json = (
                await response.json()
                if response.content_type == "application/json"
                else await response.text()
            )
            return response.status, text_or_json

    def assert_no_canaries(self):
        for file in self.state_dir.rglob("*"):
            if file.is_file():
                data = file.read_bytes()
                self.assertNotIn(CANARY_A.encode(), data)
                self.assertNotIn(CANARY_B.encode(), data)

    async def test_two_simultaneous_clients_retain_separate_identity_headers_and_canonical_holds_gate_both(self):
        plugin_file = self.config_path.parent / "plugins" / "cointos-scheduler-client" / "index.mjs"
        self.assertTrue(plugin_file.is_file())
        self.assertIn("X-Agent-Client", plugin_file.read_text())

        client_a_id = "client-alpha-fixture"
        client_b_id = "client-beta-fixture"
        expected_owner_a = f"{self.binding_id}:client:{store.digest(client_a_id)[:24]}"
        expected_owner_b = f"{self.binding_id}:client:{store.digest(client_b_id)[:24]}"
        self.assertNotEqual(expected_owner_a, expected_owner_b)

        seen = []
        entered_first = asyncio.Event()
        release_first = asyncio.Event()
        gated_once = {"done": False}

        async def step(backend, owner, body, state, emit):
            seen.append(
                {
                    "owner": owner,
                    "user": body.get("user"),
                    "runtime_instance": body.get("runtime_instance"),
                    "snapshots": backend.get("snapshots"),
                    "prompt": body["messages"][0]["content"],
                }
            )
            if state is None and not gated_once["done"]:
                gated_once["done"] = True
                entered_first.set()
                await release_first.wait()
                return {"state": {"step": 1}, "done": False, "chunks": []}
            reply = "REPLY-" + ("A" if owner == expected_owner_a else "B")
            payload = {"choices": [{"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}]}
            await emit(json.dumps(payload).encode())
            return {"state": state or {"step": 1}, "done": True, "chunks": []}

        payload_a = {"messages": [{"role": "user", "content": CANARY_A}]}
        payload_b = {"messages": [{"role": "user", "content": CANARY_B}]}

        with patch.object(service.model, "step", side_effect=step):
            task_a = asyncio.create_task(
                self.post("/v1/chat/completions", payload_a, {**self.client_headers, "X-Agent-Client": client_a_id})
            )
            task_b = None
            try:
                await asyncio.wait_for(entered_first.wait(), timeout=2.0)
                task_b = asyncio.create_task(
                    self.post("/v1/chat/completions", payload_b, {**self.client_headers, "X-Agent-Client": client_b_id})
                )
                async with asyncio.timeout(2):
                    while len(self.app['service']['inflight']) < 2:
                        await asyncio.sleep(0)
                release_first.set()
                (status_a, body_a), (status_b, body_b) = await asyncio.wait_for(
                    asyncio.gather(task_a, task_b), timeout=3.0
                )
            finally:
                release_first.set()
                for task in (task_a, task_b):
                    if task is not None and not task.done():
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task

            self.assertEqual(status_a, 200, body_a)
            self.assertEqual(status_b, 200, body_b)
            self.assertEqual(body_a["choices"][0]["message"]["content"], "REPLY-A")
            self.assertEqual(body_b["choices"][0]["message"]["content"], "REPLY-B")

            # Follow-up turns retain the same per-client identity/cache keys.
            status_a2, body_a2 = await self.post(
                "/v1/chat/completions", payload_a, {**self.client_headers, "X-Agent-Client": client_a_id}
            )
            status_b2, body_b2 = await self.post(
                "/v1/chat/completions", payload_b, {**self.client_headers, "X-Agent-Client": client_b_id}
            )
            self.assertEqual(status_a2, 200, body_a2)
            self.assertEqual(status_b2, 200, body_b2)

        alpha_records = [row for row in seen if row["prompt"] == CANARY_A]
        beta_records = [row for row in seen if row["prompt"] == CANARY_B]
        self.assertGreaterEqual(len(alpha_records), 2)
        self.assertGreaterEqual(len(beta_records), 2)
        for row in alpha_records:
            self.assertEqual(row["owner"], expected_owner_a)
            self.assertEqual(row["user"], expected_owner_a)
            self.assertEqual(row["runtime_instance"], expected_owner_a)
            self.assertTrue(row["snapshots"])
        for row in beta_records:
            self.assertEqual(row["owner"], expected_owner_b)
            self.assertEqual(row["user"], expected_owner_b)
            self.assertEqual(row["runtime_instance"], expected_owner_b)
            self.assertTrue(row["snapshots"])

        # Canonical pause hold gates both simultaneous clients and blocks reconfiguration.
        # HTTP output can finish before the handler persists its final metrics.
        await asyncio.gather(*tuple(self.app['service']['inference_tasks']))
        with store.transaction(self.state_dir) as db:
            telemetry = store.all_records(db, 'metrics')
        self.assertEqual(len(telemetry), 4)
        self.assertEqual({row['cache_identity'] for row in telemetry},
                         {store.digest(expected_owner_a), store.digest(expected_owner_b)})
        self.assertTrue(all(row['instance'] == self.binding_id for row in telemetry))
        pause_status, pause_body = await self.post(f"/instances/{self.binding_id}/pause", {})
        self.assertEqual(pause_status, 200, pause_body)
        with self.assertRaises(ValueError):
            await asyncio.to_thread(
                local_client.configure,
                self.url,
                self.state_dir,
                self.config_path,
                backend="local",
                provider="runtime-local",
            )

        with patch.object(service.model, "step", side_effect=AssertionError("paused binding must not infer")):
            (p_status_a, _), (p_status_b, _) = await asyncio.gather(
                self.post("/v1/chat/completions", payload_a, {**self.client_headers, "X-Agent-Client": client_a_id}),
                self.post("/v1/chat/completions", payload_b, {**self.client_headers, "X-Agent-Client": client_b_id}),
            )
        self.assertEqual(p_status_a, 403)
        self.assertEqual(p_status_b, 403)

        # Releasing the canonical hold allows both clients to resume with their separate identities.
        resume_status, resume_body = await self.post(f"/instances/{self.binding_id}/resume", {})
        self.assertEqual(resume_status, 200, resume_body)

        resumed_owners = []

        async def resumed_step(backend, owner, body, state, emit):
            resumed_owners.append((owner, body.get("user"), body.get("runtime_instance"), backend.get("snapshots")))
            payload = {"choices": [{"message": {"role": "assistant", "content": "RESUMED"}, "finish_reason": "stop"}]}
            await emit(json.dumps(payload).encode())
            return {"state": {"step": 1}, "done": True, "chunks": []}

        with patch.object(service.model, "step", side_effect=resumed_step):
            (r_status_a, _), (r_status_b, _) = await asyncio.gather(
                self.post("/v1/chat/completions", payload_a, {**self.client_headers, "X-Agent-Client": client_a_id}),
                self.post("/v1/chat/completions", payload_b, {**self.client_headers, "X-Agent-Client": client_b_id}),
            )
        self.assertEqual(r_status_a, 200)
        self.assertEqual(r_status_b, 200)
        self.assertEqual(
            set(resumed_owners),
            {
                (expected_owner_a, expected_owner_a, expected_owner_a, True),
                (expected_owner_b, expected_owner_b, expected_owner_b, True),
            },
        )

        # Canonical stop hold also gates both clients.
        stop_status, stop_body = await self.post(f"/instances/{self.binding_id}/stop", {})
        self.assertEqual(stop_status, 200, stop_body)
        with patch.object(service.model, "step", side_effect=AssertionError("stopped binding must not infer")):
            (s_status_a, _), (s_status_b, _) = await asyncio.gather(
                self.post("/v1/chat/completions", payload_a, {**self.client_headers, "X-Agent-Client": client_a_id}),
                self.post("/v1/chat/completions", payload_b, {**self.client_headers, "X-Agent-Client": client_b_id}),
            )
        self.assertEqual(s_status_a, 403)
        self.assertEqual(s_status_b, 403)

        self.assert_no_canaries()


if __name__ == "__main__":
    unittest.main()
