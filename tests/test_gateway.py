import asyncio
import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from gateway.__main__ import bench
from gateway.evidence import Evidence
from gateway.protocol import new_id, reply
from gateway.web import create_app


async def wait_for(predicate, timeout=7):
    async with asyncio.timeout(timeout):
        while not (value := predicate()):
            await asyncio.sleep(0.01)
        return value


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def open_bench(self, *, drop_a=None, drop_b=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.evidence = Evidence(Path(temp.name) / "run", simulated=True)
        self.addCleanup(self.evidence.close)
        args = SimpleNamespace(host="127.0.0.1", tcp_port=0, http_port=0, simulate=True)
        self.controller, self.stations = await self.enterAsyncContext(
            bench(args, self.evidence, drop_a=drop_a, drop_b=drop_b))
        self.client = await self.enterAsyncContext(TestClient(TestServer(create_app(self.controller))))
        await wait_for(lambda: self.controller.ready)

    async def send(self, action, *, cmd_id=None, **settings):
        self.body = {"action": action, "cmd_id": cmd_id or new_id(),
                     "gateway_id": self.controller.gateway_id}
        if settings:
            self.body["settings"] = settings
        return await self.client.post("/api/commands", json=self.body)

    async def start(self, *, target=10, production_ms=100, inspection_ms=20, k=1, n=3):
        response = await self.send("start", target=target, production_ms=production_ms,
                                   inspection_ms=inspection_ms, k=k, n=n)
        self.assertEqual(response.status, 202)
        return (await response.json())["cmd_id"]

    async def terminal(self, cmd_id):
        return await wait_for(lambda: self.controller.status(cmd_id)["stage"] in {"completed", "failed"})

    def snapshot(self):
        return self.controller.snapshot()

    def events(self, kind):
        with (self.evidence.path / "events.csv").open(newline="", encoding="utf-8") as file:
            return [row for row in csv.DictReader(file) if row["kind"] == kind]

    async def test_full_batch_uses_actual_tcp_serial_http_ws_and_b_verdicts(self):
        await self.open_bench()
        for path in ("/", "/console.css", "/console.js"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200, path)
        async with self.client.ws_connect("/ws") as socket:
            self.assertEqual((await socket.receive_json())["type"], "snapshot")
            cmd_id = await self.start()
            body = dict(self.body)
            async with asyncio.timeout(8):
                while True:
                    message = await socket.receive_json()
                    if message.get("type") == "snapshot" and (message["batch"] or {}).get("outcome"):
                        batch = message["batch"]
                        break
            self.assertEqual(batch["outcome"], "COMPLETED")
            self.assertEqual((batch["produced"], batch["accepted"], batch["rejected"]), (10, 7, 3))
            self.assertEqual([part["part_id"] for part in batch["parts"] if part["verdict"] == "FAIL"], [2, 5, 8])
            start_stages = [row["stage"] for row in self.events("operator_stage") if row["cmd_id"] == cmd_id]
            self.assertEqual(start_stages, ["delivered", "accepted", "completed"])
            job = batch["parts"][1]["job_id"]
            self.assertEqual([row["stage"] for row in self.events("station_stage") if row["job_id"] == job],
                             ["delivered", "accepted", "completed"])
            retry = await self.client.post("/api/commands", json=body)
            self.assertEqual((await retry.json())["stage"], "completed")
            body["settings"]["k"] = 2
            conflict = await self.client.post("/api/commands", json=body)
            self.assertEqual(conflict.status, 409)
            status = await self.client.get("/api/commands/" + cmd_id)
            self.assertEqual((await status.json())["stage"], "completed")
            self.assertEqual(self.stations["A"].execute_count["start"], 1)
            self.assertEqual(self.stations["B"].execute_count["inspect"], 10)
            self.assertLessEqual(max(int(row["queue_depth"]) for row in self.events("queue_changed")), 1)

    async def test_four_wait_then_fifth_faults(self):
        await self.open_bench()
        await self.start(target=20, production_ms=75, inspection_ms=1000)
        await wait_for(lambda: self.snapshot()["fault"] == "QUEUE_FULL")
        state = self.snapshot()
        self.assertEqual(state["queue"]["waiting_part_ids"], [2, 3, 4, 5])
        self.assertEqual(state["batch"]["parts"][-1]["part_id"], 6)
        self.assertEqual(state["batch"]["parts"][-1]["stage"], "overflow")
        self.assertEqual(state["batch"]["outcome"], "FAULTED")
        self.assertEqual(self.stations["B"].execute_count["inspect"], 1)
        response = await self.send("stop")
        await self.terminal((await response.json())["cmd_id"])
        self.assertTrue(self.controller.ready)

    async def test_pause_resume_stop_and_no_late_count(self):
        await self.open_bench()
        await self.start(target=25, production_ms=180, inspection_ms=550)
        await wait_for(lambda: self.snapshot()["queue"]["active_job_id"])
        response = await self.send("pause")
        await self.terminal((await response.json())["cmd_id"])
        self.assertEqual(self.snapshot()["state"], "Paused")
        frozen_produced = self.snapshot()["batch"]["produced"]
        await wait_for(lambda: self.snapshot()["batch"]["accepted"] == 1)
        self.assertEqual(self.snapshot()["batch"]["produced"], frozen_produced)
        self.assertIsNone(self.snapshot()["queue"]["active_job_id"])
        response = await self.send("resume")
        await self.terminal((await response.json())["cmd_id"])
        await wait_for(lambda: self.snapshot()["queue"]["active_job_id"])
        b = self.stations["B"]
        await wait_for(lambda: any(r.request.get("part_id") == 2 for r in b.records.values()))
        old_job = next(r.request for r in b.records.values() if r.request.get("part_id") == 2)
        response = await self.send("stop")
        await self.terminal((await response.json())["cmd_id"])
        self.assertEqual(self.snapshot()["batch"]["outcome"], "STOPPED")
        self.assertEqual(self.snapshot()["batch"]["accepted"], 1)
        await self.start(target=2, production_ms=175, inspection_ms=30, k=2, n=2)
        await wait_for(lambda: self.snapshot()["state"] == "Running")
        await b.send(reply(old_job, "done", result={"verdict": "FAIL"}, error=None))
        await wait_for(lambda: self.snapshot()["batch"]["outcome"] == "COMPLETED")
        self.assertEqual((self.snapshot()["batch"]["accepted"], self.snapshot()["batch"]["rejected"]), (1, 1))
        self.assertTrue(any(row["job_id"] == old_job["job_id"] for row in self.events("stale_message")))

    async def test_dropped_acceptance_and_done_replay_same_job_once(self):
        drops = {"accepted", "done"}

        def drop(message):
            stage = message.get("stage", message["type"])
            if message.get("for_type") == "inspect" and stage in drops:
                drops.discard(stage)
                return True
            return False

        await self.open_bench(drop_b=drop)
        await self.start(target=1, inspection_ms=200)
        await wait_for(lambda: self.snapshot()["batch"]["outcome"] == "COMPLETED")
        self.assertEqual(self.stations["B"].execute_count["inspect"], 1)
        attempts = [row for row in self.events("request_sent") if row["job_id"]]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len({row["job_id"] for row in attempts}), 1)

    async def test_lost_start_completion_does_not_block_inspection_or_restart_a(self):
        dropped = False

        def drop(message):
            nonlocal dropped
            if message.get("for_type") == "start" and message["type"] == "done" and not dropped:
                dropped = True
                return True
            return False

        await self.open_bench(drop_a=drop)
        await self.start(target=10, production_ms=75, inspection_ms=20)
        await wait_for(lambda: self.snapshot()["batch"]["outcome"] == "COMPLETED")
        self.assertEqual(self.stations["A"].execute_count["start"], 1)
        self.assertEqual(self.stations["B"].execute_count["inspect"], 10)
        self.assertEqual(self.snapshot()["batch"]["produced"], 10)

    async def test_missing_result_stops_after_three_total_attempts(self):
        await self.open_bench(drop_b=lambda message: message.get("for_type") == "inspect" and
                              message["type"] == "done")
        await self.start(target=1, inspection_ms=20)
        await wait_for(lambda: self.snapshot()["fault"] == "OPERATION_TIMEOUT")
        attempts = [row for row in self.events("request_sent") if row["job_id"]]
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.stations["B"].execute_count["inspect"], 1)
        self.assertEqual(self.snapshot()["batch"]["accepted"], 0)

    async def test_crc_discard_in_active_gateway_and_part_retry(self):
        dropped = False

        def drop(message):
            nonlocal dropped
            if message["type"] == "part" and not dropped:
                dropped = True
                return True
            return False

        await self.open_bench(drop_a=drop)
        await self.start(target=1)
        await wait_for(lambda: dropped)
        # Known JSON {} with incorrect CRC, wrapped in real serial framing.
        await self.stations["A"].channel.stream.write(bytes.fromhex("c0 00 00 00 00 00 00 00 02 7b 7d 00 00 c0"))
        await wait_for(lambda: self.snapshot()["batch"]["outcome"] == "COMPLETED")
        self.assertEqual(self.snapshot()["batch"]["produced"], 1)
        self.assertEqual(json.loads(self.events("frame_discarded")[0]["data_json"])["error"], "bad ATR CRC")

    async def test_heartbeat_replay_does_not_extend_liveness(self):
        await self.open_bench()
        await self.start(target=25, production_ms=1200, inspection_ms=10)
        await wait_for(lambda: self.snapshot()["state"] == "Running")
        b = self.stations["B"]
        b.silent = True
        await b.send(b.message("heartbeat", counter=b.counter - 1))
        await wait_for(lambda: self.snapshot()["fault"] == "HEARTBEAT_TIMEOUT", timeout=4)
        self.assertEqual(self.snapshot()["batch"]["outcome"], "FAULTED")

    async def test_tcp_disconnect_fences_active_batch(self):
        await self.open_bench()
        await self.start(target=15, production_ms=200, inspection_ms=1500)
        await wait_for(lambda: self.snapshot()["queue"]["active_job_id"])
        await self.stations["B"].channel.close()
        await wait_for(lambda: self.snapshot()["fault"] == "LINK_DISCONNECTED")
        self.assertEqual(self.snapshot()["batch"]["accepted"], 0)
        self.assertFalse(self.controller.ready)

    async def test_serial_disconnect_fences_active_batch(self):
        await self.open_bench()
        await self.start(target=10, production_ms=220, inspection_ms=1000)
        await wait_for(lambda: self.snapshot()["queue"]["active_job_id"])
        await self.stations["A"].channel.close()
        await wait_for(lambda: self.snapshot()["fault"] == "LINK_DISCONNECTED")
        self.assertEqual(self.snapshot()["batch"]["outcome"], "FAULTED")
        self.assertEqual(self.snapshot()["batch"]["accepted"], 0)

    async def test_invalid_configuration_and_cross_origin_cannot_partially_apply(self):
        await self.open_bench()
        response = await self.send("start", target=1, production_ms=60, inspection_ms=20, k=1, n=0)
        self.assertEqual(response.status, 400)
        self.assertIsNone(self.snapshot()["batch"])
        response = await self.client.post("/api/commands", json=self.body,
                                          headers={"Origin": "http://different.invalid"})
        self.assertEqual(response.status, 403)
        self.assertEqual(self.stations["B"].execute_count, {})
