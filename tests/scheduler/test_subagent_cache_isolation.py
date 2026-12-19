"""Subagent sessions inside one OpenCode instance use isolated KV-cache owners."""
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession

from cointos_scheduler import control_socket, service, store
from tests.scheduler.test_runtime import start


class SubagentCacheIsolation(unittest.IsolatedAsyncioTestCase):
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
                    "snapshots": False,
                }
            },
        }
        self.app = service.application(self.state_dir, cfg, "http://unused")
        self.runner, self.url = await start(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.root_headers = {"Authorization": "Bearer " + self.app["service"]["token"]}

    async def post(self, path, body, headers=None):
        async with self.http.post(self.url + path, json=body, headers=headers or self.root_headers) as response:
            body_out = (
                await response.json()
                if response.content_type == "application/json"
                else await response.text()
            )
            return response.status, body_out

    async def test_managed_subagents_get_distinct_stable_owners_and_retire_together(self):
        status, inst = await self.post(
            "/instances",
            {
                "id": "managed-parent",
                "backend": "local",
                "driver": "opencode",
                "station": {"directory": str(self.directory), "tools": [], "allowed_providers": ["local"]},
            },
        )
        self.assertEqual(status, 200, inst)
        primary_session = inst["session"]
        inst_headers = {
            "Authorization": "Bearer " + service.instance_token(self.app["service"], "managed-parent")
        }

        child_a = "ses_child_alpha_1111"
        child_b = "ses_child_beta_2222"
        expected_child_a = "managed-parent:client:" + store.digest(f"session:{child_a}")[:24]
        expected_child_b = "managed-parent:client:" + store.digest(f"session:{child_b}")[:24]

        seen = []
        entered_parent = asyncio.Event()
        release_parent = asyncio.Event()
        gated = {"done": False}

        async def fake_step(backend, owner, body, state, emit):
            seen.append((owner, body.get("user"), body.get("runtime_instance"), body["messages"][0]["content"]))
            if owner == "managed-parent" and state is None and not gated["done"]:
                gated["done"] = True
                entered_parent.set()
                await release_parent.wait()
                return {"state": {"step": 1}, "done": False, "chunks": []}
            payload = {"choices": [{"message": {"role": "assistant", "content": f"ok:{owner}"}, "finish_reason": "stop"}]}
            await emit(json.dumps(payload).encode())
            return {"state": state or {"step": 1}, "done": True, "chunks": []}

        with patch.object(service.model, "step", side_effect=fake_step):
            # Concurrent parent + subagent A must use distinct native owners.
            parent_task = asyncio.create_task(
                self.post(
                    "/v1/chat/completions",
                    {"messages": [{"role": "user", "content": "parent-turn-1"}]},
                    {**inst_headers, "x-opencode-session-id": primary_session},
                )
            )
            child_a_task = None
            try:
                await asyncio.wait_for(entered_parent.wait(), timeout=2.0)
                child_a_task = asyncio.create_task(
                    self.post(
                        "/v1/chat/completions",
                        {"messages": [{"role": "user", "content": "child-a-turn-1"}]},
                        {
                            **inst_headers,
                            "x-opencode-session-id": child_a,
                            "x-opencode-parent-session-id": primary_session,
                        },
                    )
                )
                async with asyncio.timeout(2):
                    while len(self.app['service']['inflight']) < 2:
                        await asyncio.sleep(0)
                release_parent.set()
                (st_p, body_p), (st_a, body_a) = await asyncio.wait_for(
                    asyncio.gather(parent_task, child_a_task), timeout=3.0
                )
            finally:
                release_parent.set()
                for task in (parent_task, child_a_task):
                    if task is not None and not task.done():
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task

            self.assertEqual(st_p, 200, body_p)
            self.assertEqual(st_a, 200, body_a)

            # Follow-up turn on subagent A keeps the same owner; sibling subagent B gets its own.
            st_a2, _ = await self.post(
                "/v1/chat/completions",
                {"messages": [{"role": "user", "content": "child-a-turn-2"}]},
                {
                    **inst_headers,
                    "x-opencode-session-id": child_a,
                    "x-opencode-parent-session-id": primary_session,
                },
            )
            st_b, _ = await self.post(
                "/v1/chat/completions",
                {"messages": [{"role": "user", "content": "child-b-turn-1"}]},
                {
                    **inst_headers,
                    "x-opencode-session-id": child_b,
                    "x-opencode-parent-session-id": primary_session,
                },
            )
            self.assertEqual(st_a2, 200)
            self.assertEqual(st_b, 200)

        by_prompt = {prompt: (owner, user, ri) for owner, user, ri, prompt in seen}
        self.assertEqual(by_prompt["parent-turn-1"], ("managed-parent", "managed-parent", "managed-parent"))
        self.assertEqual(by_prompt["child-a-turn-1"], (expected_child_a, expected_child_a, expected_child_a))
        self.assertEqual(by_prompt["child-a-turn-2"], (expected_child_a, expected_child_a, expected_child_a))
        self.assertEqual(by_prompt["child-b-turn-1"], (expected_child_b, expected_child_b, expected_child_b))
        self.assertNotEqual(expected_child_a, expected_child_b)

        # control_socket.retire releases both the primary owner and all subagent :client:* owners.
        released = []

        def fake_call(config, op, **body):
            if op == "residents":
                return {
                    "owners": [
                        "fixture:managed-parent",
                        f"fixture:{expected_child_a}",
                        f"fixture:{expected_child_b}",
                        "fixture:unrelated-instance",
                    ]
                }
            if op == "release_residents":
                released.extend(body["owners"])
                return {}
            raise AssertionError(f"unexpected op {op}")

        with patch.object(control_socket, "call", side_effect=fake_call):
            control_socket.retire({"namespace": "fixture", "snapshots": False}, "managed-parent")

        self.assertEqual(
            set(released),
            {
                "fixture:managed-parent",
                f"fixture:{expected_child_a}",
                f"fixture:{expected_child_b}",
            },
        )

    async def test_external_subagent_is_isolated_from_its_parent_client(self):
        status, inst = await self.post(
            "/instances",
            {
                "id": "ext-parent",
                "backend": "local",
                "driver": "external",
                "station": {"directory": str(self.directory), "tools": [], "allowed_providers": ["local"]},
            },
        )
        self.assertEqual(status, 200, inst)
        ext_headers = {
            "Authorization": "Bearer " + service.instance_token(self.app["service"], "ext-parent"),
            "X-Agent-Client": "proc-uuid-1234",
        }
        seen = []

        async def fake_step(backend, owner, body, state, emit):
            seen.append((owner, body["messages"][0]["content"]))
            payload = {"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
            await emit(json.dumps(payload).encode())
            return {"state": {"step": 1}, "done": True, "chunks": []}

        with patch.object(service.model, "step", side_effect=fake_step):
            st_main, _ = await self.post(
                "/v1/chat/completions",
                {"messages": [{"role": "user", "content": "ext-main"}]},
                {**ext_headers, "x-opencode-session-id": "ses_ext_main"},
            )
            st_sub, _ = await self.post(
                "/v1/chat/completions",
                {"messages": [{"role": "user", "content": "ext-sub"}]},
                {
                    **ext_headers,
                    "x-opencode-session-id": "ses_ext_sub",
                    "x-opencode-parent-session-id": "ses_ext_main",
                },
            )
            self.assertEqual(st_main, 200)
            self.assertEqual(st_sub, 200)

        by_prompt = {prompt: owner for owner, prompt in seen}
        self.assertEqual(by_prompt["ext-main"], "ext-parent:client:" + store.digest("proc-uuid-1234")[:24])
        self.assertEqual(
            by_prompt["ext-sub"],
            "ext-parent:client:" + store.digest("proc-uuid-1234:ses_ext_sub")[:24],
        )
        self.assertNotEqual(by_prompt["ext-main"], by_prompt["ext-sub"])


if __name__ == "__main__":
    unittest.main()
