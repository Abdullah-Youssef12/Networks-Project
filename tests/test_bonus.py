import asyncio
import os
import unittest

from gateway.protocol import ProtocolError, encode, new_id
from gateway.secure import Cipher, FROM_GATEWAY, FROM_STATION, NO_BOOT
from gateway.simulator import SoftwareStation
from gateway.station import StationBusy
from gateway.transport import RelayChannel

from tests.test_gateway import IntegrationTests, wait_for


def image(version="sim-2", size=20_000):
    return b"\xe9" + os.urandom(size) + b"MCT431FW:" + version.encode() + b"\0"


class CipherTests(unittest.TestCase):
    def setUp(self):
        self.key = os.urandom(32)
        self.gateway, self.station = Cipher(self.key, FROM_GATEWAY), Cipher(self.key, FROM_STATION)

    def test_round_trip_hides_the_text(self):
        sealed = self.station.seal(b'{"verdict":"FAIL"}', bytes(16))
        self.assertNotIn(b"FAIL", sealed)
        self.assertEqual(self.gateway.open(sealed)[0], b'{"verdict":"FAIL"}')
        self.assertNotEqual(sealed, self.station.seal(b'{"verdict":"FAIL"}', bytes(16)))

    def test_tampering_wrong_key_reflection_and_plaintext_are_rejected(self):
        sealed = self.gateway.seal(b"{}", os.urandom(16))
        for position in (1, 20, len(sealed) - 1):
            broken = sealed[:position] + bytes([sealed[position] ^ 1]) + sealed[position + 1:]
            with self.assertRaises(ProtocolError):
                self.station.open(broken)
        with self.assertRaises(ProtocolError):
            Cipher(os.urandom(32), FROM_STATION).open(sealed)
        with self.assertRaises(ProtocolError):
            self.gateway.open(sealed)  # our own message reflected back
        with self.assertRaises(ProtocolError):
            self.gateway.open(b'{"v":1,"type":"heartbeat"}' * 3)

    def test_station_rejects_a_message_recorded_in_an_earlier_boot(self):
        station = RelayChannel(None, self.station)
        station.boot = os.urandom(16)
        message = {"v": 1, "type": "heartbeat", "device": "B", "session_id": new_id(), "counter": 1}
        self.assertEqual(station.unwrap(self.gateway.seal(encode(message), station.boot)), message)
        with self.assertRaises(ProtocolError):
            station.unwrap(self.gateway.seal(encode(message), os.urandom(16)))
        with self.assertRaises(ProtocolError):
            station.unwrap(self.gateway.seal(encode(message), NO_BOOT))


class BonusTests(IntegrationTests):
    async def open_relay(self, drop=None):
        """Replace the direct software inspector with one behind a lossless broker stand-in."""
        await self.open_bench()
        inspector = self.controller.inspector
        self.stations["B"].restart_after = None
        await self.stations["B"].channel.close()
        await wait_for(lambda: not self.controller.peers["B"].ready)
        channel = RelayChannel(inspector.relay_frame, Cipher(inspector.key, FROM_STATION))
        inspector.publish_relay = channel.inbox.put_nowait
        station = SoftwareStation("B", channel, drop)
        channel.boot = bytes.fromhex(station.boot_id)
        task = asyncio.create_task(station.run())

        async def stop():
            await channel.close()
            await asyncio.gather(task, return_exceptions=True)
        self.addAsyncCleanup(stop)
        announce = channel.wrap({"v": 1, "type": "announce"})
        inspector.relay_frame(announce)
        await wait_for(lambda: self.controller.ready)
        self.stations["B"] = station

    async def test_batch_over_relay_with_lost_verdict_executes_once(self):
        dropped = []

        def drop(message):
            if message.get("for_type") == "inspect" and message["type"] == "done" and not dropped:
                dropped.append(message)
                return True
            return False

        await self.open_relay(drop)
        self.assertEqual(self.controller.inspector.path, "relay")
        await self.start(target=3, production_ms=400, inspection_ms=30)
        await wait_for(lambda: (self.snapshot()["batch"] or {}).get("outcome"), 20)
        batch = self.snapshot()["batch"]
        self.assertEqual((batch["outcome"], batch["accepted"], batch["rejected"]), ("COMPLETED", 2, 1))
        self.assertEqual(self.stations["B"].execute_count["inspect"], 3)

    async def test_untrusted_frames_cannot_open_the_relay(self):
        await self.open_bench()
        inspector = self.controller.inspector
        stranger = Cipher(os.urandom(32), FROM_STATION)
        inspector.relay_frame(stranger.seal(encode({"v": 1, "type": "announce"})))
        inspector.relay_frame(b"not encrypted at all")
        self.assertIsNone(inspector.relay)
        self.assertEqual(inspector.path, "direct")

    async def test_sensor_failure_sleeps_without_fault_then_clears(self):
        await self.open_bench()
        inspector = self.controller.inspector
        inspector.request("sensor_fail")
        await wait_for(lambda: inspector.sleeping)
        self.assertEqual(inspector.sleeping["reason"], "sensor")
        self.assertEqual(self.snapshot()["state"], "Idle")
        self.assertIsNone(self.snapshot()["fault"])
        self.assertFalse(self.controller.ready)
        inspector.request("sensor_clear")
        await wait_for(lambda: self.controller.ready and not inspector.sleeping)
        self.assertTrue(inspector.info["sensor_ok"])

    async def test_one_stop_ends_a_batch_held_for_a_failed_sensor(self):
        await self.open_bench()
        await self.start(target=10, production_ms=400, inspection_ms=100)
        await wait_for(lambda: self.snapshot()["state"] == "Running"
                       and self.snapshot()["batch"]["produced"] >= 2)
        self.controller.inspector.request("sensor_fail")
        await wait_for(lambda: self.snapshot()["fault"] == "SENSOR_FAILURE")
        response = await self.send("stop")
        await self.terminal((await response.json())["cmd_id"])
        state = self.snapshot()
        self.assertEqual((state["state"], state["fault"], state["batch"]["outcome"], state["ready"]),
                         ("Idle", None, "STOPPED", False))
        self.controller.inspector.request("sensor_clear")
        await wait_for(lambda: self.controller.ready, 20)
        self.assertEqual(self.snapshot()["state"], "Idle")

    async def test_batch_waits_for_a_failed_sensor_and_resumes_after_repair(self):
        await self.open_bench()
        await self.start(target=10, production_ms=400, inspection_ms=100)
        await wait_for(lambda: self.snapshot()["state"] == "Running"
                       and self.snapshot()["batch"]["produced"] >= 2)
        self.controller.inspector.request("sensor_fail")
        await wait_for(lambda: self.snapshot()["fault"] == "SENSOR_FAILURE")
        await asyncio.sleep(3)  # B wakes, finds the sensor still failed, sleeps again
        self.assertTrue(self.snapshot()["batch"]["suspended"])
        self.assertEqual(self.snapshot()["state"], "Fault")
        self.controller.inspector.request("sensor_clear")
        await self.assert_resumed_and_complete()

    async def test_idle_inspector_sleeps_and_start_wakes_it(self):
        await self.open_bench()
        inspector = self.controller.inspector
        inspector.idle_s = 1
        await wait_for(lambda: inspector.sleeping)
        inspector.idle_s = 0
        self.assertEqual(inspector.sleeping["reason"], "inactivity")
        self.assertTrue(self.controller.ready)
        await self.start(target=2, production_ms=200, inspection_ms=20)
        await wait_for(lambda: (self.snapshot()["batch"] or {}).get("outcome"), 15)
        self.assertEqual(self.snapshot()["batch"]["outcome"], "COMPLETED")

    async def test_sleeping_inspector_that_loses_power_is_reported_disconnected(self):
        await self.open_bench()
        inspector, station = self.controller.inspector, self.stations["B"]
        nap = station.nap

        async def unplugged(reason):
            await nap(reason)
            station.restart_after = None  # never checks in again

        station.nap = unplugged
        inspector.grace_s = 1
        inspector.idle_s = 1
        await wait_for(lambda: inspector.sleeping)
        self.assertTrue(self.controller.ready)
        await wait_for(lambda: not inspector.sleeping, 10)
        self.assertFalse(self.controller.ready)
        self.assertFalse(self.snapshot()["devices"]["B"]["connected"])

    async def test_firmware_update_restarts_on_the_new_version(self):
        await self.open_bench()
        inspector = self.controller.inspector
        await wait_for(lambda: inspector.info)
        inspector.start_update(image("sim-2"))
        with self.assertRaises(StationBusy):
            inspector.start_update(image("sim-3"))
        self.assertFalse(self.controller.ready)
        await wait_for(lambda: inspector.ota["state"] in ("done", "failed"), 20)
        self.assertEqual(inspector.ota["state"], "done", inspector.ota)
        self.assertEqual(inspector.info["fw"], "sim-2")

    async def test_update_is_refused_while_running_or_for_a_bad_image(self):
        await self.open_bench()
        inspector = self.controller.inspector
        with self.assertRaises(ValueError):
            inspector.start_update(b"\xe9 no marker")
        response = await self.client.post("/api/firmware", data=image(), headers={
            "Content-Type": "application/octet-stream", "X-Operator-Password": "wrong"})
        self.assertEqual(response.status, 401)
        await self.start(target=20, production_ms=400, inspection_ms=20)
        with self.assertRaises(StationBusy):
            inspector.start_update(image())

    async def test_update_interrupted_by_link_loss_fails_cleanly(self):
        await self.open_bench()
        inspector = self.controller.inspector
        station = self.stations["B"]
        station.restart_after = None
        inspector.start_update(image(size=200_000))
        await wait_for(lambda: inspector.ota.get("offset", 0) > 0)
        await station.channel.close()
        await wait_for(lambda: inspector.ota["state"] == "failed", 20)


    async def test_finished_batch_can_be_read_back_for_replay(self):
        await self.open_bench()
        self.assertEqual(await (await self.client.get("/api/batches")).json(), [])
        await self.start(target=3, production_ms=200, inspection_ms=20)
        await wait_for(lambda: (self.snapshot()["batch"] or {}).get("outcome"), 15)
        listed = await (await self.client.get("/api/batches")).json()
        self.assertEqual(len(listed), 1)
        record = listed[0]
        self.assertEqual((record["outcome"], record["accepted"], record["rejected"]), ("COMPLETED", 2, 1))
        self.assertEqual(record["settings"], {"target": 3, "production_ms": 200, "inspection_ms": 20, "k": 1, "n": 3})
        events = await (await self.client.get("/api/batches/" + record["batch_id"])).json()
        self.assertEqual([e["part_id"] for e in events if e["kind"] == "verdict"], [1, 2, 3])
        self.assertEqual((await self.client.get("/api/batches/nothing")).status, 404)

# Do not run the inherited Milestone 1 tests a second time.
for name in list(vars(IntegrationTests)):
    if name.startswith("test_"):
        setattr(BonusTests, name, None)
del IntegrationTests
