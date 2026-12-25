"""Process-independent protocol behavior for the two software station stand-ins."""

import asyncio
import hashlib
from contextlib import suppress
from dataclasses import dataclass, field

from .protocol import (MANAGEMENT, ProtocolError, correlation, new_id, reply, station_settings,
                       validate)
from .secure import Cipher, FROM_STATION
from .station import MARKER
from .transport import TcpChannel


@dataclass
class Record:
    request: dict
    replies: list = field(default_factory=list)


class SoftwareStation:
    def __init__(self, name, channel, drop=None):
        self.name = name
        self.channel = channel
        self.drop = drop or (lambda message: False)
        self.boot_id = new_id()
        self.session = None
        self.retired = set()
        self.records = {}
        self.inspected_parts = set()
        self.inbox = asyncio.Queue()
        self.last_seen = None
        self.counter = 0
        self.remote_counter = -1
        self.batch = None
        self.settings = {}
        self.running = False
        self.paused = False
        self.next_part = 1
        self.part_response = None
        self.work = None
        self.pause_task = None
        self.closed_batch = False
        self.part_failed = False
        self.execute_count = {}
        self.silent = False
        # Inspector management. restart_after is set when the board sleeps or reboots.
        self.fw, self.sensor_ok, self.sleeps, self.wake = "sim-1", True, 0, "boot"
        self.restart_after = None
        self.reported = False
        self.activity = 0.0
        self.image = None

    @staticmethod
    def clock():
        return asyncio.get_running_loop().time()

    async def send(self, message):
        if not self.drop(message):
            await self.channel.send(message, lambda *args: None)

    def message(self, kind, **fields):
        return {"v": 1, "type": kind, "device": self.name, "session_id": self.session, **fields}

    async def run(self):
        self.activity = self.clock()
        tasks = (
            asyncio.create_task(self.channel.run(self.inbox.put_nowait, lambda *args: None)),
            asyncio.create_task(self.receive_forever()),
            asyncio.create_task(self.heartbeat()),
        )
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                if task.done():
                    task.result()
        except (ProtocolError, OSError, EOFError, TimeoutError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.cancel_work()
            await self.channel.close()

    async def cancel_work(self):
        self.running = False
        if self.pause_task:
            self.pause_task.cancel()
            await asyncio.gather(self.pause_task, return_exceptions=True)
            self.pause_task = None
        if self.work:
            self.work.cancel()
            await asyncio.gather(self.work, return_exceptions=True)
            self.work = None

    async def forget_session(self):
        await self.cancel_work()
        if self.session:
            self.retired.add(self.session)
        self.session = self.batch = self.last_seen = None
        self.records.clear()
        self.inspected_parts.clear()
        self.settings = {}
        self.part_response = None
        self.counter, self.remote_counter = 0, -1
        self.reported = False
        self.image = None
        self.next_part = 1
        self.paused = self.closed_batch = self.part_failed = False

    async def heartbeat(self):
        while True:
            await asyncio.sleep(1)
            if self.session and self.clock() - self.last_seen >= 3:
                await self.forget_session()
            if self.session and not self.silent and not self.part_failed:
                await self.send(self.message("heartbeat", counter=self.counter))
                self.counter += 1

    async def receive_forever(self):
        while True:
            message = await self.inbox.get()
            try:
                validate(message, self.name, from_station=False)
            except ProtocolError:
                continue
            kind = message["type"]
            session = message["session_id"]
            if kind == "hello":
                if session in self.retired:
                    continue
                if session != self.session:
                    await self.forget_session()
                    self.session = session
                    self.last_seen = self.clock()
                await self.send(self.message("hello", boot_id=self.boot_id))
            elif self.session == session:
                if kind == "heartbeat":
                    if message["counter"] > self.remote_counter:
                        self.remote_counter = message["counter"]
                        self.last_seen = self.clock()
                    if self.name == "B" and not self.reported:
                        self.reported = True
                        await self.report()
                elif kind in MANAGEMENT:
                    await self.manage(message)
                elif kind == "ack":
                    if (self.part_response and not self.part_response.done() and
                        message["batch_id"] == self.batch and message["part_id"] == self.next_part and
                        message["stage"] in {"accepted", "rejected"}):
                        self.part_response.set_result(message["stage"] == "accepted")
                else:
                    await self.request(message)

    async def report(self):
        await self.send(self.message("status", fw=self.fw, path="direct", ip="127.0.0.1", rssi=-40,
                                     wake=self.wake, sensor_ok=self.sensor_ok, sleeps=self.sleeps))

    async def nap(self, reason):
        self.sleeps += 1
        self.wake = "timer"
        self.restart_after = 1
        await self.send(self.message("sleep", reason=reason, wake_s=1))
        await asyncio.sleep(0.05)
        await self.channel.close()

    async def manage(self, message):
        kind = message["type"]
        if kind == "power":
            if message["sensor"] == "clear" and not self.sensor_ok:
                self.sensor_ok = True
                await self.report()
            elif message["sensor"] == "fail" and self.sensor_ok:
                self.sensor_ok = False
                await self.report()
            if message["hold"]:
                self.activity = self.clock()
            if not self.sensor_ok:
                await self.nap("sensor")
            elif not message["hold"] and message["idle_s"] and self.clock() - self.activity >= message["idle_s"]:
                await self.nap("inactivity")
        elif kind == "ota_begin":
            self.image = (message["size"], message["sha256"], bytearray())
            await self.send(self.message("ota", state="ready", offset=0, error=""))
        elif kind == "ota_end" and self.image:
            size, digest, data = self.image
            marker = MARKER.search(data)
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest or not marker:
                await self.send(self.message("ota", state="failed", offset=len(data), error="BAD_IMAGE"))
                return
            await self.send(self.message("ota", state="verified", offset=size, error=""))
            self.fw, self.wake, self.restart_after = marker[1].decode(), "restart", 0.3
            await asyncio.sleep(0.05)
            await self.channel.close()
        elif kind == "ota_abort":
            self.image = None

    def chunk(self, body):
        """Firmware chunks arrive encrypted but are not JSON."""
        try:
            plain, boot = self.channel.cipher.open(body)
        except ProtocolError:
            return False
        if plain[:1] != b"\xf1":
            return False
        if boot == self.channel.boot and self.image:
            offset, data = int.from_bytes(plain[1:5], "big"), self.image[2]
            if offset == len(data):
                data.extend(plain[5:])
            self.writing = asyncio.ensure_future(self.acknowledge(len(data)))
        return True

    async def acknowledge(self, offset):
        with suppress(OSError):  # the link can drop between chunks
            await self.send(self.message("ota", state="writing", offset=offset, error=""))

    def ack(self, request, stage, code=None):
        return reply(request, "ack", stage=stage, error={"code": code} if code else None)

    async def request(self, request):
        kind = request["type"]
        key = request.get("cmd_id") or request.get("job_id")
        await self.send(self.ack(request, "delivered"))
        if key in self.records:
            record = self.records[key]
            if record.request != request:
                await self.send(self.ack(request, "rejected", "ID_CONFLICT"))
            else:
                for response in record.replies:
                    await self.send(response)
            return
        record = Record(dict(request))
        self.records[key] = record
        error = self.check(request)
        if error:
            response = self.ack(request, "rejected", error)
            record.replies.append(response)
            await self.send(response)
            return
        self.execute_count[kind] = self.execute_count.get(kind, 0) + 1
        response = self.ack(request, "accepted")
        record.replies.append(response)
        await self.send(response)
        if kind == "inspect":
            self.inspected_parts.add(request["part_id"])
            self.work = asyncio.create_task(self.inspect(record))
            return
        result = {"ok": True}
        if kind == "config":
            self.batch = request["batch_id"]
            self.settings = {name: request[name] for name in station_settings(self.name)}
            self.next_part = self.settings.get("first_part", 1)
            result = dict(self.settings)
        elif kind == "pause":
            self.paused = True
            if self.part_response is not None and not self.part_response.done():
                self.pause_task = asyncio.create_task(self.finish_pause(record, self.part_response))
                return
        elif kind == "resume":
            self.paused = False
        elif kind == "stop":
            await self.cancel_work()
            self.closed_batch = True
            self.paused = False
        await self.done(record, result)
        if kind == "start":
            self.running = True
            self.work = asyncio.create_task(self.produce())

    def check(self, request):
        kind = request["type"]
        batch = request["batch_id"]
        if kind == "config":
            return "BAD_STATE" if self.batch else None
        if kind == "stop":
            return "STALE_BATCH" if self.batch and batch != self.batch else None
        if batch != self.batch or not self.settings or self.closed_batch:
            return "STALE_BATCH"
        if kind == "inspect":
            if request["part_id"] in self.inspected_parts:
                return "ID_CONFLICT"
            if self.work and not self.work.done():
                return "BAD_STATE"
        if kind == "start" and self.running:
            return "BAD_STATE"
        if kind == "pause" and self.paused:
            return "BAD_STATE"
        if kind == "resume" and not self.paused:
            return "BAD_STATE"
        return None

    async def finish_pause(self, record, response):
        if await asyncio.shield(response):
            await self.done(record, {"ok": True})
        else:
            await self.done(record, None, "DEVICE_ERROR")

    async def done(self, record, result, error=None):
        response = reply(record.request, "done", result=result,
                         error={"code": error} if error else None)
        record.replies.append(response)
        await self.send(response)

    async def inspect(self, record):
        await asyncio.sleep(self.settings["inspection_ms"] / 1000)
        part = record.request["part_id"]
        verdict = "FAIL" if (part + self.settings["k"]) % self.settings["n"] == 0 else "PASS"
        # Clear busy before publishing completion so the next request can be admitted.
        self.work = None
        await self.done(record, {"verdict": verdict})

    async def produce(self):
        interval = self.settings["production_ms"] / 1000
        while self.running and self.next_part <= self.settings["target"]:
            await asyncio.sleep(interval)
            while self.paused:
                await asyncio.sleep(0.005)
            part = self.message("part", batch_id=self.batch, part_id=self.next_part)
            self.part_response = asyncio.get_running_loop().create_future()
            accepted = False
            for _ in range(3):
                await self.send(part)
                try:
                    accepted = await asyncio.wait_for(asyncio.shield(self.part_response), 1)
                    break
                except TimeoutError:
                    continue
            if not self.part_response.done():
                self.part_response.set_result(False)
            self.part_response = None
            if not accepted:
                self.part_failed = True
                self.running = False
                return
            self.next_part += 1
        self.running = False


async def connect_inspection(host, port, drop=None, *, key=None, previous=None):
    reader, writer = await asyncio.open_connection(host, port)
    channel = TcpChannel(reader, writer)
    station = SoftwareStation("B", channel, drop)
    if key:
        channel.cipher, channel.boot = Cipher(key, FROM_STATION), bytes.fromhex(station.boot_id)
        channel.accepts_blobs, channel.receive_blob = True, station.chunk
    if previous:
        for name in ("fw", "sensor_ok", "sleeps", "wake", "execute_count"):
            setattr(station, name, getattr(previous, name))
    return station
