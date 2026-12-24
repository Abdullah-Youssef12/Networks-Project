"""Management of the wireless inspector: power, network path and firmware updates."""

import asyncio
import hashlib
import re

from .protocol import ProtocolError, decode
from .secure import Cipher, FROM_GATEWAY
from .transport import RelayChannel

CHUNK = 4096
WINDOW = 4
CHECK_IN_GRACE_S = 25  # allowed beyond the announced wake time before B counts as lost
FIRMWARE_LIMIT = 1_310_720  # one OTA slot
MARKER = re.compile(rb"MCT431FW:([0-9A-Za-z._-]{1,24})\x00")


class StationBusy(ValueError):
    pass


class Inspector:
    def __init__(self, controller, key=None):
        self.controller = controller
        self.key = key
        self.peer = controller.peers["B"]
        self.peer.manage = self.receive
        self.info = {}
        self.sleeping = None
        self.grace_s = CHECK_IN_GRACE_S
        self.idle_s = 120
        self.sensor_request = "keep"
        self.wake_requested = False
        self.desired_path = None
        self.path_sent = False
        self.relay_url = None
        self.relay = None
        self.publish_relay = None
        self.ota = {"state": "idle"}
        self.ota_reply = asyncio.Queue()
        self.ota_task = None
        self.tasks = set()

    def cipher(self):
        return Cipher(self.key, FROM_GATEWAY) if self.key else None

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    @property
    def updating(self):
        return bool(self.ota_task and not self.ota_task.done())

    @property
    def sensor_ok(self):
        return self.info.get("sensor_ok", True)

    @property
    def wakeable(self):
        return bool(self.sleeping and self.sleeping["reason"] == "inactivity")

    @property
    def path(self):
        channel = self.peer.channel
        if channel is None:
            return None
        return "relay" if getattr(channel, "relay", False) else "direct"

    def hold(self):
        c = self.controller
        benchmark = c.benchmark.status.get("state") if c.benchmark else None
        return bool(self.wake_requested or self.updating or c.state != "Idle" or c.phase
                    or c.mode != "production" or benchmark == "Running")

    # ---- messages from the inspector

    def receive(self, message):
        kind = message["type"]
        if kind == "status":
            self.info = {key: message[key] for key in
                         ("fw", "path", "ip", "rssi", "wake", "sensor_ok", "sleeps")}
            if self.sleeping:
                self.controller.event("station_awake", {"device": "B"}, wake=message["wake"],
                                      slept=self.sleeping["reason"])
                self.sleeping = None
            if self.sensor_request == ("clear" if message["sensor_ok"] else "fail"):
                self.sensor_request = "keep"
            if self.desired_path == message["path"]:
                self.desired_path = None
        elif kind == "sleep":
            self.sleeping = {"reason": message["reason"], "wake_s": message["wake_s"],
                             "since": self.peer.clock()}
            self.controller.event("station_sleep", {"device": "B"}, reason=message["reason"],
                                  wake_s=message["wake_s"])
            self.spawn(self.fall_asleep(message["reason"]))
        elif kind == "ota":
            self.ota_reply.put_nowait(message)

    async def fall_asleep(self, reason):
        c = self.controller
        busy = c.state in {"Running", "Paused"} or c.phase in {"Starting", "Starting production"}
        if busy:  # name the cause before the closing link can report a generic loss
            c.enter_fault("SENSOR_FAILURE" if reason == "sensor" else "STATION_SLEPT", {"device": "B"})
        await self.peer.sleep()

    def expire_sleep(self):
        """A sleeping board and an unpowered one are both silent; a missed check-in tells them apart."""
        if not self.sleeping or self.peer.channel is not None:
            return
        if self.peer.clock() - self.sleeping["since"] <= self.sleeping["wake_s"] + self.grace_s:
            return
        self.controller.event("station_lost", {"device": "B"}, slept=self.sleeping["reason"])
        self.sleeping, self.wake_requested = None, False

    async def tick(self):
        """Repeat the current wishes; every message is safe to receive twice."""
        if self.peer.channel is None and self.path_sent:
            # The inspector left to change networks. If it falls back, do not send it away again.
            self.desired_path, self.path_sent = None, False
        self.expire_sleep()
        if self.peer.boot_id is None or self.peer.channel is None:
            return
        if self.wake_requested and self.peer.ready and not self.controller.phase:
            self.wake_requested = False
        messages = [self.peer.message("power", idle_s=self.idle_s, hold=self.hold(),
                                      sensor=self.sensor_request)]
        if self.desired_path or self.relay_url:
            messages.append(self.peer.message("net", path=self.desired_path or "keep",
                                              url=self.relay_url or ""))
        self.path_sent = bool(self.desired_path)
        self.peer.send_soon(*messages)

    # ---- the second network

    def relay_frame(self, payload):
        if self.relay is None or self.relay.closed:
            cipher = self.cipher()
            try:
                plain, _ = cipher.open(payload)
                if decode(plain).get("type") != "announce" or self.peer.ready:
                    return
            except (ProtocolError, AttributeError):
                return
            self.relay = RelayChannel(self.publish_relay, cipher)
            self.spawn(self.peer.attach(self.relay))
        self.relay.inbox.put_nowait(payload)

    # ---- operator requests

    def request(self, action, value=None):
        if action == "sensor_fail":
            if not self.peer.ready:
                raise StationBusy("Inspector is not connected")
            self.sensor_request = "fail"
        elif action == "sensor_clear":
            self.sensor_request = "clear"
        elif action == "wake":
            self.wake_requested = True
        elif action == "idle_timeout":
            if type(value) is not int or not (value == 0 or 10 <= value <= 3600):
                raise ValueError("Idle timeout is 0 (off) or 10 to 3600 seconds")
            self.idle_s = value
        elif action == "network":
            if value not in ("direct", "relay"):
                raise ValueError("Unknown network path")
            if value == "relay" and not self.relay_url:
                raise StationBusy("Start the gateway with --relay first")
            if self.controller.state != "Idle" or self.controller.phase:
                raise StationBusy("Change networks while the line is idle")
            self.desired_path = value
        else:
            raise ValueError("Unknown station action")
        self.controller.event("station_request", {"device": "B"}, action=action, value=value)

    # ---- firmware update

    def start_update(self, image):
        c = self.controller
        if self.updating or c.state != "Idle" or c.phase or c.mode != "production":
            raise StationBusy("Updates are allowed only while the line is idle")
        if not self.peer.ready:
            raise StationBusy("Inspector is not connected")
        if not 1 <= len(image) <= FIRMWARE_LIMIT or image[0] != 0xE9:
            raise ValueError("Not an ESP32 application image, or larger than the update slot")
        marker = MARKER.search(image)
        if not marker:
            raise ValueError("This image is not an inspection station build")
        self.ota = {"state": "starting", "size": len(image), "offset": 0,
                    "version": marker[1].decode(), "previous": self.info.get("fw"), "error": ""}
        self.ota_task = self.spawn(self.update(image))

    async def ota_wait(self, state, limit):
        async with asyncio.timeout(limit):
            while True:
                reply = await self.ota_reply.get()
                if reply["state"] == "failed":
                    raise StationBusy(reply["error"] or "Inspector refused the update")
                if reply["state"] == state:
                    return reply["offset"]

    async def update(self, image):
        peer = self.peer
        session = peer.session
        try:
            while not self.ota_reply.empty():
                self.ota_reply.get_nowait()
            self.controller.event("ota_started", {"device": "B"}, version=self.ota["version"])
            await peer.send(peer.message("ota_begin", size=len(image),
                                         sha256=hashlib.sha256(image).hexdigest()))
            await self.ota_wait("ready", 20)
            self.ota["state"] = "sending"
            acked = sent = stalls = 0
            while acked < len(image):
                if peer.session != session or not peer.ready:
                    raise StationBusy("Link lost during the update")
                while sent < len(image) and sent - acked < WINDOW * CHUNK:
                    chunk = image[sent:sent + CHUNK]
                    await peer.channel.send_blob(b"\xf1" + sent.to_bytes(4, "big") + chunk)
                    sent += len(chunk)
                try:
                    offset = await self.ota_wait("writing", peer.timeout)
                except TimeoutError:
                    stalls += 1
                    if stalls > 4:
                        raise StationBusy("Inspector stopped confirming data") from None
                    sent = acked
                    continue
                if offset > acked:
                    acked, stalls = offset, 0
                    self.ota["offset"] = acked
            self.ota["state"] = "verifying"
            await peer.send(peer.message("ota_end"))
            await self.ota_wait("verified", 30)
            self.ota["state"] = "restarting"
            self.info = {}
            async with asyncio.timeout(150):
                while not (self.info and peer.ready and peer.session != session):
                    await asyncio.sleep(0.2)
            if self.info["fw"] != self.ota["version"]:
                raise StationBusy("The new firmware did not stay; the previous version is running")
            self.ota["state"] = "done"
            self.controller.event("ota_finished", {"device": "B"}, version=self.info["fw"])
        except (StationBusy, TimeoutError, OSError, RuntimeError, AttributeError) as error:
            self.ota.update(state="failed", error=str(error) or "Timed out")
            self.controller.event("ota_failed", {"device": "B"}, error=self.ota["error"])
            if peer.ready and peer.session == session:
                peer.send_soon(peer.message("ota_abort"))

    def snapshot(self):
        sleeping = None
        if self.sleeping:
            elapsed = self.peer.clock() - self.sleeping["since"]
            sleeping = {"reason": self.sleeping["reason"], "wake_s": self.sleeping["wake_s"],
                        "for_s": round(elapsed)}
        return {"info": self.info, "sleeping": sleeping, "idle_s": self.idle_s,
                "path": self.path, "desired_path": self.desired_path,
                "sensor_request": self.sensor_request, "waking": self.wake_requested,
                "relay_url": self.relay_url, "rtt_ms": self.peer.rtt_ms,
                "encrypted": bool(self.key), "sample": self.peer.sample, "ota": self.ota}

    async def close(self):
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
