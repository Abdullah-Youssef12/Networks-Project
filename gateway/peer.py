"""Station sessions, heartbeat watchdog, and bounded request retransmission."""

import asyncio
from dataclasses import dataclass, field

from .protocol import MANAGEMENT, ProtocolError, correlation, new_id, station_settings, validate


class StationFailure(RuntimeError):
    pass


@dataclass
class Pending:
    request: dict
    sent_at: float
    generation: str
    service_s: float
    on_done: object = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    delivered: bool = False
    accepted: bool = False
    terminal: dict | None = None
    timeout: float = 3.0

    @property
    def deadline(self):
        return self.sent_at + (self.service_s if self.accepted else 0) + self.timeout


class Peer:
    def __init__(self, device, evidence, event, health, part):
        self.device = device
        self.evidence = evidence
        self.event = event
        self.health = health
        self.part = part
        self.channel = None
        self.pending = {}
        self.completed = {}
        self.session = None
        self.boot_id = None
        self.ready = False
        self.last_seen = None
        self.heartbeat_counter = -1
        self.sent_counter = 0
        self.hello_start = self.next_send = 0.0
        self.ready_event = asyncio.Event()
        self.tasks = set()
        self.attached_at = 0.0
        self.manage = lambda message: None
        self.sample = {}
        self.rtt_ms = None

    @property
    def timeout(self):
        return getattr(self.channel, "timeout", 3.0)

    def message(self, kind, **fields):
        return {"v": 1, "type": kind, "device": self.device,
                "session_id": self.session, **fields}

    def trace(self, *args):
        self.evidence.trace(self.device, *args)
        direction, raw, message = args[:3]
        if (message and message["type"] != "heartbeat" and message["type"] != "power"
                and getattr(self.channel, "cipher", None)):
            self.sample[direction] = {"type": message["type"], "size": len(raw),
                                      "wire": raw[:96].hex(), "plain": message}
        if args[-1] and args[0] == "discard":
            self.event("frame_discarded", {"device": self.device}, error=args[-1])

    def renew(self):
        previously_ready = self.ready
        self.ready = False
        self.ready_event.clear()
        if getattr(self.channel, "cipher", None):
            self.channel.boot = None
        self.session = new_id()
        self.boot_id = self.last_seen = None
        self.heartbeat_counter = -1
        self.sent_counter = 0
        self.hello_start = self.next_send = self.clock()
        for operation in self.pending.values():
            operation.changed.set()
        self.completed.clear()
        if previously_ready:
            self.event("session_renewed", {"device": self.device})

    def clock(self):
        return asyncio.get_running_loop().time()

    async def attach(self, channel):
        if self.channel is not None:
            # A healthy link is never displaced. A silent one (board rebooted, slept
            # or changed network without closing) is replaced by the new connection.
            latest = self.last_seen if self.last_seen is not None else self.attached_at
            if self.clock() - latest < self.timeout:
                self.event("extra_connection_rejected", {"device": self.device})
                await channel.close()
                return
            old = self.channel
            self._lose("LINK_REPLACED")
            self.channel = None
            await old.close()
        self.channel = channel
        self.attached_at = self.clock()
        self.renew()
        try:
            await channel.run(self.receive, self.trace)
        except (OSError, EOFError, TimeoutError, ProtocolError) as error:
            self.event("link_closed", {"device": self.device}, error=str(error) or type(error).__name__)
        finally:
            if self.channel is channel:
                self.channel = None
                self._lose("LINK_DISCONNECTED")
            await channel.close()

    async def sleep(self):
        """The station announced deep sleep: drop the link without reporting a failure."""
        channel, self.channel = self.channel, None
        self.ready = False
        self.ready_event.clear()
        self.boot_id = self.last_seen = None
        for operation in self.pending.values():
            operation.changed.set()
        if channel:
            await channel.close()

    def _lose(self, code):
        if self.ready:
            self.ready = False
            self.ready_event.clear()
            self.boot_id = self.last_seen = None
            for operation in self.pending.values():
                operation.changed.set()
            self.health(self.device, code)

    async def tick(self):
        now = self.clock()
        if self.channel is None:
            return
        if self.last_seen is not None and now - self.last_seen >= self.timeout:
            if self.ready:
                self._lose("HEARTBEAT_TIMEOUT")
            if getattr(self.channel, "relay", False):
                await self.channel.close()
                return
            self.renew()
        elif getattr(self.channel, "relay", False):
            if self.last_seen is None and now - self.attached_at >= self.timeout:
                await self.channel.close()
                return
        if now < self.next_send:
            return
        self.next_send = now + 1
        if self.boot_id is None:
            if now - self.hello_start >= self.timeout:
                self.renew()
                self.next_send = now + 1
            self.send_soon(self.message("hello"))
        else:
            self.send_soon(self.message("heartbeat", counter=self.sent_counter))
            self.sent_counter += 1

    def send_soon(self, *messages):
        task = asyncio.create_task(self.send_messages(messages))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def send_messages(self, messages):
        try:
            for message in messages:
                if message["session_id"] != self.session:
                    break
                await self.send(message)
        except StationFailure:
            pass  # send() records the failure and updates link state.

    async def send(self, message):
        channel = self.channel
        if channel is None or message["session_id"] != self.session:
            raise StationFailure("LINK_DISCONNECTED")
        try:
            await channel.send(message, self.trace)
        except (OSError, TimeoutError) as error:
            self.event("send_failed", message, error=str(error) or type(error).__name__)
            self._lose("LINK_WRITE_FAILED")
            raise StationFailure("LINK_WRITE_FAILED") from error

    def _stale(self, message, reason):
        self.event("stale_message", message, reason=reason, message_type=message["type"])

    def receive(self, message):
        try:
            validate(message, self.device, from_station=True)
        except ProtocolError as error:
            self.event("invalid_station_message", {"device": self.device}, error=str(error))
            return
        if message["session_id"] != self.session:
            self._stale(message, "session mismatch")
            return
        kind = message["type"]
        if kind == "hello":
            if self.boot_id is None:
                if getattr(self.channel, "cipher", None):
                    self.channel.boot = bytes.fromhex(message["boot_id"])
                self.boot_id = message["boot_id"]
                self.last_seen = self.clock()
                self.next_send = self.last_seen
            elif self.boot_id != message["boot_id"]:
                self._lose("DEVICE_RESTARTED")
                self.renew()
            return
        if self.boot_id is None:
            self._stale(message, "handshake incomplete")
            return
        if kind == "heartbeat":
            self.receive_heartbeat(message)
            return
        if kind in MANAGEMENT:
            self.manage(message)
            return
        if not self.ready:
            self._stale(message, "link not ready")
        elif kind == "part":
            self.part(message)
        else:
            self.receive_reply(message)

    def receive_heartbeat(self, message):
        if message["counter"] > self.heartbeat_counter:
            self.heartbeat_counter = message["counter"]
            self.last_seen = self.clock()
            if not self.ready:
                self.ready = True
                self.ready_event.set()
                self.health(self.device, None)

    def receive_reply(self, message):
        key = correlation(message)
        pending = self.pending.get(key)
        terminal = self.completed.get(key)
        if terminal is not None or (pending is not None and pending.terminal is not None):
            terminal = terminal or pending.terminal
            is_terminal = message["type"] == "done" or message.get("stage") == "rejected"
            if is_terminal and message != terminal:
                self.event("conflicting_reply", message)
                self.health(self.device, "CONFLICTING_REPLY")
            else:
                self.event("duplicate_reply", message)
            return
        if pending is None or self.clock() >= pending.deadline:
            self._stale(message, "no unexpired matching operation")
            return

        if message["type"] == "ack":
            stage = message["stage"]
            if stage == "delivered":
                if not pending.delivered:
                    self.rtt_ms = round((self.clock() - pending.sent_at) * 1000)
                    self.event("station_stage", message, stage=stage)
                pending.delivered = True
            elif stage == "accepted":
                if not pending.accepted:
                    self.event("station_stage", message, stage=stage)
                pending.accepted = True
            else:
                self.event("station_stage", message, stage=stage, error=message["error"])
                pending.terminal = message
        else:
            if not pending.delivered or not pending.accepted:
                self.event("unobserved_ack", message, delivery=not pending.delivered,
                           acceptance=not pending.accepted)
            success = message["error"] is None
            self.event("station_stage", message, stage="completed" if success else "failed",
                       result=message["result"], error=message["error"])
            pending.terminal = message
            if success and pending.on_done is not None:
                pending.on_done(message)
        pending.changed.set()

    async def transact(self, request, service_ms=0, on_done=None):
        if not self.ready or request["session_id"] != self.session:
            raise StationFailure("LINK_NOT_READY")
        key = correlation(request)
        pending = Pending(request, self.clock(), self.session, service_ms / 1000, on_done,
                          timeout=self.timeout)
        self.pending[key] = pending
        sends = 0
        try:
            while pending.terminal is None:
                pending.changed.clear()
                now = self.clock()
                if pending.generation != self.session or not self.ready:
                    raise StationFailure("LINK_DISCONNECTED")
                if now >= pending.deadline:
                    raise StationFailure("OPERATION_TIMEOUT")
                retry_base = pending.sent_at + (pending.service_s if pending.accepted else 0)
                send_at = pending.sent_at if sends == 0 else retry_base + sends * pending.timeout / 3
                if sends < 3 and now >= send_at:
                    sends += 1
                    self.event("request_sent", request, attempt=sends, operation=request["type"])
                    await self.send(request)
                    continue
                wake_at = min(pending.deadline, send_at) if sends < 3 else pending.deadline
                try:
                    async with asyncio.timeout_at(wake_at):
                        await pending.changed.wait()
                except TimeoutError:
                    continue
            terminal = pending.terminal
            self.completed[key] = terminal
            if terminal["error"] is not None:
                raise StationFailure(terminal["error"]["code"])
            result = terminal["result"]
            if request["type"] == "config":
                expected = {name: request[name] for name in station_settings(self.device)}
                if result != expected:
                    raise StationFailure("CONFIG_MISMATCH")
            return result
        finally:
            self.pending.pop(key, None)

    async def wait_ready(self, limit=None):
        async with asyncio.timeout(limit or self.timeout + 1):
            await self.ready_event.wait()

    async def shutdown(self):
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
