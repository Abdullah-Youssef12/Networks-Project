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
from gateway.simulator import SoftwareStation
from gateway.transport import serial_pair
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
        self.assertTrue(self.snapshot()["batch"]["suspended"])
        self.assertIsNone(self.snapshot()["batch"]["outcome"])

    async def lose_b(self, back_after=0.6):
        """Pull B's link. It comes back like a rebooted board, or never if back_after is None."""
        station = self.stations["B"]
        station.restart_after = back_after
        await station.channel.close()

    async def plug_in_a(self):
        gateway_end, station_end = serial_pair()
        station = SoftwareStation("A", station_end)
        tasks = [asyncio.create_task(self.controller.peers["A"].attach(gateway_end)),
                 asyncio.create_task(station.run())]

        async def unplug():
            await station_end.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.addAsyncCleanup(unplug)
        self.stations["A"] = station

    async def assert_resumed_and_complete(self):
        await wait_for(lambda: self.snapshot()["batch"]["outcome"], 25)
        state = self.snapshot()
        batch = state["batch"]
        self.assertEqual((batch["outcome"], batch["produced"], batch["accepted"], batch["rejected"]),
                         ("COMPLETED", 10, 7, 3))
        self.assertEqual([p["part_id"] for p in batch["parts"] if p["verdict"] == "FAIL"], [2, 5, 8])
        self.assertEqual((state["state"], state["fault"], batch["suspended"]), ("Idle", None, False))
        self.assertGreaterEqual(batch["interruptions"], 1)
        verdicts = self.events("verdict")
        self.assertEqual(sorted(int(row["part_id"]) for row in verdicts), list(range(1, 11)))
        sent = {(row["job_id"], json.loads(row["data_json"])["attempt"]) for row in self.events("request_sent")
                if row["job_id"]}
        jobs_by_verdict = [row["job_id"] for row in verdicts]
        self.assertEqual(len(jobs_by_verdict), len(set(jobs_by_verdict)))
        self.assertTrue({job for job, _ in sent} >= set(jobs_by_verdict))

    async def running_with_an_inspection(self, **settings):
        await self.open_bench()
        await self.start(**{"target": 10, "production_ms": 600, "inspection_ms": 500, **settings})
        await wait_for(lambda: self.snapshot()["state"] == "Running"
                       and self.snapshot()["queue"]["active_job_id"])

    async def test_b_lost_mid_inspection_resumes_under_a_new_job_id(self):
        await self.running_with_an_inspection()
        old = self.snapshot()["queue"]["active_job_id"]
        await self.lose_b()
        await wait_for(lambda: self.snapshot()["fault"] == "LINK_DISCONNECTED")
        batch = self.snapshot()["batch"]
        self.assertEqual((batch["outcome"], batch["suspended"]), (None, True))
        self.assertFalse(self.controller.ready)
        await self.assert_resumed_and_complete()
        self.assertEqual([row["job_id"] for row in self.events("job_abandoned")], [old])
        self.assertNotIn(old, [row["job_id"] for row in self.events("verdict")])

    async def test_a_lost_mid_batch_resumes_at_the_next_part(self):
        await self.running_with_an_inspection(production_ms=600, inspection_ms=50)
        await wait_for(lambda: self.snapshot()["batch"]["produced"] >= 3)
        await self.stations["A"].channel.close()
        await wait_for(lambda: self.snapshot()["batch"]["suspended"])
        await asyncio.sleep(0.3)
        await self.plug_in_a()
        await self.assert_resumed_and_complete()
        self.assertGreater(self.stations["A"].settings["first_part"], 3)

    async def test_both_lost_then_both_back(self):
        await self.running_with_an_inspection()
        await self.stations["A"].channel.close()
        await self.lose_b()
        await wait_for(lambda: not any(d["connected"] for d in self.snapshot()["devices"].values()))
        await self.plug_in_a()
        await self.assert_resumed_and_complete()

    async def test_lost_while_paused_returns_to_paused(self):
        await self.running_with_an_inspection(inspection_ms=300)
        response = await self.send("pause")
        await self.terminal((await response.json())["cmd_id"])
        await self.lose_b()
        await wait_for(lambda: self.snapshot()["batch"]["suspended"])
        await wait_for(lambda: self.snapshot()["state"] == "Paused", 15)
        produced = self.snapshot()["batch"]["produced"]
        await asyncio.sleep(0.8)
        self.assertEqual(self.snapshot()["batch"]["produced"], produced)
        response = await self.send("resume")
        await self.terminal((await response.json())["cmd_id"])
        await self.assert_resumed_and_complete()

    async def test_lost_after_the_last_part_was_made(self):
        await self.running_with_an_inspection(production_ms=40, inspection_ms=600)
        await wait_for(lambda: self.snapshot()["batch"]["produced"] == 4, 10)
        await self.send("stop")
        await wait_for(lambda: self.snapshot()["state"] == "Idle" and self.controller.ready)
        await self.start(target=3, production_ms=40, inspection_ms=900)
        await wait_for(lambda: self.snapshot()["batch"]["produced"] == 3
                       and self.snapshot()["queue"]["active_job_id"])
        await self.lose_b()
        await wait_for(lambda: self.snapshot()["batch"]["outcome"], 20)
        batch = self.snapshot()["batch"]
        self.assertEqual((batch["outcome"], batch["accepted"], batch["rejected"]), ("COMPLETED", 2, 1))

    async def test_link_lost_again_while_resuming(self):
        await self.running_with_an_inspection()
        real = self.controller._configure
        cuts = []

        async def cut_once(name, batch):
            if name == "A" and batch.suspended and not cuts:
                cuts.append(name)
                await self.lose_b()
                await wait_for(lambda: not self.controller.peers["B"].ready)
            await real(name, batch)

        self.controller._configure = cut_once
        await self.lose_b()
        await self.assert_resumed_and_complete()
        self.assertEqual(cuts, ["A"])

    async def test_stop_while_waiting_ends_the_batch(self):
        await self.running_with_an_inspection()
        await self.lose_b(back_after=1.5)
        await wait_for(lambda: self.snapshot()["batch"]["suspended"])
        response = await self.send("stop")
        self.assertEqual(response.status, 202)
        self.assertEqual(self.snapshot()["batch"]["outcome"], "STOPPED")
        await wait_for(lambda: self.controller.ready, 15)
        await asyncio.sleep(0.5)
        self.assertEqual((self.snapshot()["state"], self.snapshot()["batch"]["outcome"]), ("Idle", "STOPPED"))

    async def test_one_stop_ends_a_batch_whose_station_never_returns(self):
        await self.running_with_an_inspection()
        await self.lose_b(back_after=None)
        await wait_for(lambda: self.snapshot()["batch"]["suspended"])
        response = await self.send("stop")
        await self.terminal((await response.json())["cmd_id"])
        state = self.snapshot()
        self.assertEqual((state["state"], state["fault"], state["batch"]["outcome"], state["ready"]),
                         ("Idle", None, "STOPPED", False))

    async def test_serial_disconnect_holds_the_batch(self):
        await self.running_with_an_inspection(inspection_ms=1000)
        await self.stations["A"].channel.close()
        await wait_for(lambda: self.snapshot()["fault"] == "LINK_DISCONNECTED")
        batch = self.snapshot()["batch"]
        self.assertEqual((batch["outcome"], batch["suspended"], batch["accepted"]), (None, True, 0))

    async def test_invalid_configuration_and_cross_origin_cannot_partially_apply(self):
        await self.open_bench()
        response = await self.send("start", target=1, production_ms=60, inspection_ms=20, k=1, n=0)
        self.assertEqual(response.status, 400)
        self.assertIsNone(self.snapshot()["batch"])
        response = await self.client.post("/api/commands", json=self.body,
                                          headers={"Origin": "http://different.invalid"})
        self.assertEqual(response.status, 403)
        self.assertEqual(self.stations["B"].execute_count, {})
