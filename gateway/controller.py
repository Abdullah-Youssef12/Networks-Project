"""Authoritative four-state controller. All state changes run on one event loop."""

import asyncio
from collections import deque
from dataclasses import dataclass, field

from .peer import Peer, StationFailure
from .protocol import new_id, reply, station_settings
from .station import Inspector

CAPACITY = 4
PARTS_MAY_ARRIVE = {"Starting production", "Pausing", "Resuming", "Restoring"}
INSPECTION_MAY_START = {"Starting production", "Resuming"}
# A station went away or lost its sensor. The batch waits for it instead of ending.
RECOVERABLE = {"LINK_DISCONNECTED", "LINK_REPLACED", "LINK_WRITE_FAILED", "HEARTBEAT_TIMEOUT",
               "DEVICE_RESTARTED", "SENSOR_FAILURE", "STATION_SLEPT", "LINK_NOT_READY"}
# Failures of a resume attempt that mean the link dropped again.
TRY_AGAIN = {"LINK_DISCONNECTED", "LINK_NOT_READY", "LINK_WRITE_FAILED", "HANDSHAKE_TIMEOUT"}
RETRY_S = 2


@dataclass
class Batch:
    settings: dict
    id: str = field(default_factory=new_id)
    parts: dict = field(default_factory=dict)
    waiting: deque = field(default_factory=deque)
    active: dict | None = None
    outcome: str | None = None
    next_part_deadline: float | None = None
    suspended: bool = False
    interruptions: int = 0
    paused: bool = False          # the state to return to
    start_on_resume: bool = False  # A was reconfigured while paused and is not running yet
    retry_at: float = 0.0


class CommandRejected(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Controller:
    def __init__(self, evidence):
        self.evidence = evidence
        self.mode = "production"
        self.broker = None
        self.benchmark = None
        self.gateway_id = new_id()
        self.state = "Idle"
        self.phase = None
        self.fault = None
        self.batch = None
        self.commands = {}
        self.recent = deque(maxlen=100)
        self.subscribers = set()
        self.sequence = 0
        self.change_pending = False
        self.operator_task = None
        self.operator_id = None
        self.inspection_task = None
        self.shutdown_task = None
        self.restore_task = None
        self.peers = {name: Peer(name, evidence, self.event, self.health, self.receive_part)
                      for name in ("A", "B")}
        self.inspector = Inspector(self)

    @property
    def ready(self):
        return (self.mode == "production" and self.state == "Idle" and self.phase is None
                and self.peers["A"].ready and (self.peers["B"].ready or self.inspector.wakeable)
                and self.inspector.sensor_ok and not self.inspector.updating)

    @property
    def links_healthy(self):
        return all(peer.ready for peer in self.peers.values())

    def event(self, kind, source=None, *, stage=None, **data):
        source = source or {}
        self.sequence += 1
        event = {"v": 1, "type": "event", "event_seq": self.sequence,
                 "at_ms": self.evidence.clock(), "kind": kind, "stage": stage, "data": data}
        for key in ("device", "batch_id", "cmd_id", "job_id", "part_id"):
            event[key] = source.get(key)
        self.evidence.event(event, len(self.batch.waiting) if self.batch else 0)
        self.recent.append(event)
        self.broadcast(event)
        if not self.change_pending:
            self.change_pending = True
            asyncio.get_running_loop().call_soon(self.publish_snapshot)

    def publish_snapshot(self):
        self.change_pending = False
        if self.subscribers:
            self.broadcast(self.snapshot())

    def broadcast(self, message):
        for queue in tuple(self.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                self.subscribers.discard(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)

    def snapshot(self):
        batch = self.batch
        parts = [dict(part) for part in batch.parts.values()] if batch else []
        return {
            "v": 1, "type": "snapshot", "gateway_id": self.gateway_id, "event_seq": self.sequence,
            "state": self.state, "phase": self.phase, "ready": self.ready, "fault": self.fault,
            "mode": self.mode, "benchmark": self.benchmark.status if self.benchmark else {},
            "mqtt": bool(self.broker and self.broker.client.is_connected()),
            "devices": {name: {"connected": peer.ready, "boot_id": peer.boot_id,
                               "heartbeat_age_ms": round((peer.clock() - peer.last_seen) * 1000)
                               if peer.last_seen is not None else None}
                        for name, peer in self.peers.items()},
            "queue": {"capacity": CAPACITY, "depth": len(batch.waiting) if batch else 0,
                      "waiting_part_ids": [p["part_id"] for p in batch.waiting] if batch else [],
                      "active_job_id": batch.active["job_id"] if batch and batch.active else None},
            "batch": {"batch_id": batch.id, "settings": batch.settings, "outcome": batch.outcome,
                      "suspended": batch.suspended, "interruptions": batch.interruptions,
                      "produced": len(parts), "accepted": sum(p["verdict"] == "PASS" for p in parts),
                      "rejected": sum(p["verdict"] == "FAIL" for p in parts),
                      "parts": parts} if batch else None,
            "station": self.inspector.snapshot(),
            "commands": [dict(record["status"]) for record in list(self.commands.values())[-25:]],
            "recent_events": list(self.recent),
        }

    async def run_clock(self):
        next_snapshot = 0
        while True:
            for peer in self.peers.values():
                await peer.tick()
            now = asyncio.get_running_loop().time()
            if (self.batch and self.batch.outcome is None and self.state == "Running" and
                self.phase is None and self.batch.next_part_deadline is not None and
                now >= self.batch.next_part_deadline):
                self.enter_fault("PRODUCTION_TIMEOUT", {"device": "A"})
            if self._can_restore(now):
                self.phase = "Restoring"
                self.restore_task = asyncio.create_task(self._restore(self.batch))
            if now >= next_snapshot:
                await self.inspector.tick()
                self.publish_snapshot()
                next_snapshot = now + 1
            await asyncio.sleep(0.05)

    def status(self, cmd_id):
        record = self.commands.get(cmd_id)
        return dict(record["status"]) if record else None

    def _stage(self, cmd_id, stage, **data):
        status = self.commands[cmd_id]["status"]
        status["stage"] = stage
        status.update(data)
        self.event("operator_stage", status, stage=stage, **data)

    def submit(self, request):
        cmd_id = request["cmd_id"]
        if request["gateway_id"] != self.gateway_id:
            raise CommandRejected("STALE_GATEWAY")
        previous = self.commands.get(cmd_id)
        if previous:
            if previous["request"] != request:
                raise CommandRejected("ID_CONFLICT")
            return self.status(cmd_id)
        action = request["action"]
        self.commands[cmd_id] = {"request": request, "status": {
            "cmd_id": cmd_id, "action": action, "batch_id": None,
        }}
        self._stage(cmd_id, "delivered")
        error = self._admission_error(action)
        if error:
            self._stage(cmd_id, "rejected", error=error)
            return self.status(cmd_id)
        if action == "stop" and self.operator_task and not self.operator_task.done():
            self._stage(self.operator_id, "failed", error="CANCELLED")
            self.operator_task.cancel()
        needs_stop = action == "stop" and bool(self.batch and self.batch.outcome is None)
        if action == "stop" and self.restore_task and not self.restore_task.done():
            self.restore_task.cancel()
        if action == "start":
            self.batch = Batch(request["settings"])
            self.phase = "Starting"
        elif action == "stop":
            self.phase = "Recovering" if self.state == "Fault" else "Stopping"
            if self.batch and self.batch.outcome is None:
                self._fence(self.batch, "STOPPED")
        else:
            self.phase = "Pausing" if action == "pause" else "Resuming"
        self.commands[cmd_id]["status"]["batch_id"] = self.batch.id if self.batch else None
        self._stage(cmd_id, "accepted")
        self.operator_id = cmd_id
        self.operator_task = asyncio.create_task(self._operate(action, cmd_id, needs_stop))
        return self.status(cmd_id)

    def _admission_error(self, action):
        if self.mode != "production":
            return "BAD_STATE"
        if action == "stop":
            return "BUSY" if self.phase in {"Stopping", "Recovering"} else None
        if self.phase is not None:
            return "BUSY"
        if action == "start":
            return None if self.ready else "NOT_READY"
        required = "Running" if action == "pause" else "Paused"
        return None if self.state == required else "BAD_STATE"

    async def _operate(self, action, cmd_id, needs_stop):
        try:
            if action == "start":
                await self._start(cmd_id)
            elif action == "stop":
                await self._stop(cmd_id, needs_stop)
            else:
                batch = self.batch
                if action == "resume" and batch.start_on_resume:
                    await self._request("A", "start", cmd_id)
                    batch.start_on_resume = False
                else:
                    await self._request("A", action, cmd_id)
                self.state = "Paused" if action == "pause" else "Running"
            if action in {"start", "resume"}:
                self._production_deadline()
            self.phase = None
            self._stage(cmd_id, "completed", result={"state": self.state})
            self._schedule()
        except (StationFailure, TimeoutError) as error:
            code = str(error) or "HANDSHAKE_TIMEOUT"
            self._stage(cmd_id, "failed", error=code)
            self.enter_fault(code)

    async def _fresh_links(self):
        inspector = self.inspector
        if not self.peers["B"].ready and inspector.wakeable:
            inspector.wake_requested = True
            await self.peers["B"].wait_ready(inspector.sleeping["wake_s"] + inspector.grace_s)
        for peer in self.peers.values():
            peer.renew()
        await self._both(*(peer.wait_ready() for peer in self.peers.values()))

    async def _start(self, cmd_id):
        await self._fresh_links()
        batch = self.batch
        # Configure B first so A can never begin before inspection parameters are applied.
        for name in ("B", "A"):
            await self._configure(name, batch)
        self.phase = "Starting production"
        await self._request("A", "start", cmd_id)
        self.state = "Running"

    async def _configure(self, name, batch):
        values = {**batch.settings, "first_part": len(batch.parts) + 1}
        fields = {key: values[key] for key in station_settings(name)}
        await self._request(name, "config", new_id(), **fields)

    def _can_restore(self, now):
        batch = self.batch
        return bool(batch and batch.suspended and batch.outcome is None and self.phase is None
                    and now >= batch.retry_at and self.links_healthy and self.inspector.sensor_ok
                    and not self.inspector.updating)

    async def _restore(self, batch):
        """Both stations are back: give them the batch again and carry on where it stopped."""
        try:
            if self.shutdown_task:
                await asyncio.gather(self.shutdown_task, return_exceptions=True)
            await self._fresh_links()
            sessions = {name: peer.session for name, peer in self.peers.items()}
            for name in ("B", "A"):
                await self._configure(name, batch)
            batch.suspended = False
            if batch.active:
                self._redispatch(batch, batch.active)
            if batch.paused:
                batch.start_on_resume = True
            else:
                await self._request("A", "start", new_id())
                batch.start_on_resume = False
                self._production_deadline()
            # A link can drop and return while we work; that board has forgotten the batch.
            if any(not peer.ready or peer.session != sessions[name] for name, peer in self.peers.items()):
                raise StationFailure("LINK_DISCONNECTED")
            self.state = "Paused" if batch.paused else "Running"
            self.phase = self.fault = None
            self.event("batch_resumed", {"batch_id": batch.id}, state=self.state,
                       next_part=len(batch.parts) + 1)
            self._schedule()
        except (StationFailure, TimeoutError) as error:
            code = str(error) or "HANDSHAKE_TIMEOUT"
            if code not in TRY_AGAIN:
                self.enter_fault(code)
                return
            batch.suspended, batch.retry_at = True, asyncio.get_running_loop().time() + RETRY_S
            self._cancel_inspection()
            self.phase = None
            self.event("resume_failed", {"batch_id": batch.id}, code=code)
            self.shutdown_task = asyncio.create_task(self._fault_stop(batch))

    async def _stop(self, cmd_id, needs_stop):
        if self.phase == "Recovering":
            if self.shutdown_task:
                await asyncio.gather(self.shutdown_task, return_exceptions=True)
            if needs_stop:
                # Stop ended a held batch, so its station may still be away. Retire the old
                # sessions without waiting; Start stays disabled until both are healthy again.
                for peer in self.peers.values():
                    peer.renew()
            else:
                await self._fresh_links()
        elif needs_stop:
            await self._both(*(self._request(name, "stop", cmd_id) for name in self.peers))
        self.state = "Idle"
        self.fault = None

    async def _both(self, *operations):
        tasks = [asyncio.create_task(operation) for operation in operations]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _request(self, name, action, command_id, **fields):
        peer = self.peers[name]
        message = peer.message(action, batch_id=self.batch.id, cmd_id=command_id, **fields)
        return await peer.transact(message)

    def health(self, device, error):
        self.event("device_health", {"device": device}, connected=error is None, error=error)
        if error and (self.state in {"Running", "Paused"} or
                      self.phase in {"Starting", "Starting production", "Stopping"}):
            self.enter_fault(error, {"device": device})

    def _fence(self, batch, outcome):
        batch.outcome = outcome
        for part in batch.parts.values():
            if part["verdict"] is None and part["stage"] != "overflow":
                part["stage"] = "cancelled"
        batch.active, batch.suspended = None, False
        self._cancel_inspection()
        self.event("batch_outcome", {"batch_id": batch.id}, outcome=outcome)

    def _cancel_inspection(self):
        if self.inspection_task and self.inspection_task is not asyncio.current_task():
            self.inspection_task.cancel()

    def enter_fault(self, code, source=None):
        if self.phase == "Restoring":
            if code in RECOVERABLE:
                return  # the resume attempt sees the lost link itself
        elif self.state == "Fault" and self.phase != "Recovering":
            return
        source = source or {}
        batch = self.batch
        was_recovering = self.phase == "Recovering"
        # Only a batch that was already under way can wait for its station.
        suspend = bool(code in RECOVERABLE and batch and batch.outcome is None
                       and self.state in {"Running", "Paused"})
        if suspend:
            batch.paused = self.state == "Paused" or self.phase == "Pausing"
        if self.restore_task and self.restore_task is not asyncio.current_task():
            self.restore_task.cancel()
        self.state, self.phase, self.fault = "Fault", None, code
        if self.operator_task and not self.operator_task.done() and self.operator_task is not asyncio.current_task():
            self._stage(self.operator_id, "failed", error=code)
            self.operator_task.cancel()
        if suspend:
            self._suspend(batch)
        elif batch and batch.outcome is None:
            self._fence(batch, "FAULTED")
        self.event("fault", {**source, "batch_id": batch.id if batch else None}, code=code)
        if batch and not was_recovering:
            self.shutdown_task = asyncio.create_task(self._fault_stop(batch))

    def _suspend(self, batch):
        batch.suspended, batch.retry_at = True, 0.0
        batch.interruptions += 1
        batch.next_part_deadline = None
        self._cancel_inspection()
        if batch.active:
            batch.active["stage"] = "interrupted"
        self.event("batch_suspended", {"batch_id": batch.id})

    def _redispatch(self, batch, part):
        """Inspect the interrupted part again. A new job ID keeps every ID to one execution."""
        self.event("job_abandoned", {"batch_id": batch.id, **part})
        part["job_id"] = new_id()
        self._dispatch(batch, part)

    def _dispatch(self, batch, part):
        batch.active = part
        part["stage"] = "inspecting"
        self.event("queue_changed", {"batch_id": batch.id, **part}, depth=len(batch.waiting))
        self.inspection_task = asyncio.create_task(self._inspect(batch, part))

    async def _fault_stop(self, batch):
        cmd_id = new_id()
        stops = [p.transact(p.message("stop", batch_id=batch.id, cmd_id=cmd_id))
                 for p in self.peers.values() if p.ready]
        await asyncio.gather(*stops, return_exceptions=True)

    def _production_deadline(self):
        batch = self.batch
        if len(batch.parts) >= batch.settings["target"]:
            batch.next_part_deadline = None
        else:
            batch.next_part_deadline = (asyncio.get_running_loop().time() +
                                        batch.settings["production_ms"] / 1000 + 3)

    def receive_part(self, message):
        batch = self.batch
        part_id = message["part_id"]
        error = None
        # Delivery is logged before the admission decision, even on a duplicate.
        self.event("part_stage", message, stage="delivered")
        existing = batch.parts.get(part_id) if batch and batch.id == message["batch_id"] else None
        if existing is not None:
            error = "QUEUE_FULL" if existing["stage"] == "overflow" else None
            self.event("duplicate_part", message)
        elif (not batch or batch.id != message["batch_id"] or batch.outcome or batch.suspended
              or self.phase == "Stopping"):
            error = "STALE_BATCH"
        elif self.state != "Running" and self.phase not in PARTS_MAY_ARRIVE:
            error = "BAD_STATE"
        elif part_id != len(batch.parts) + 1 or part_id > batch.settings["target"]:
            error = "OUT_OF_ORDER"
        else:
            part = {"part_id": part_id, "job_id": new_id(), "verdict": None, "stage": "waiting"}
            batch.parts[part_id] = part
            if len(batch.waiting) >= CAPACITY:
                part["stage"] = "overflow"
                error = "QUEUE_FULL"
            else:
                batch.waiting.append(part)
                self._production_deadline()
                self.event("queue_changed", {**message, "job_id": part["job_id"]}, depth=len(batch.waiting))
                self._schedule()
        stage = "rejected" if error else "accepted"
        detail = {"code": error} if error else None
        self.event("part_stage", message, stage=stage, error=detail)
        self.peers["A"].send_soon(
            reply(message, "ack", stage="delivered", error=None),
            reply(message, "ack", stage=stage, error=detail),
        )
        if error == "QUEUE_FULL" and batch.outcome is None:
            self.enter_fault(error, message)
        elif error == "OUT_OF_ORDER":
            self.enter_fault(error, message)

    def _schedule(self):
        batch = self.batch
        if not batch or batch.outcome or batch.suspended or batch.active:
            return
        if len(batch.parts) == batch.settings["target"] and all(p["verdict"] for p in batch.parts.values()):
            if self.phase is None:
                batch.outcome = "COMPLETED"
                self.state = "Idle"
                self.event("batch_outcome", {"batch_id": batch.id}, outcome=batch.outcome)
            return
        can_dispatch = ((self.state == "Running" and self.phase is None) or
                        self.phase in INSPECTION_MAY_START or
                        (self.phase == "Restoring" and not batch.paused))
        if not can_dispatch or not batch.waiting:
            return
        self._dispatch(batch, batch.waiting.popleft())

    async def _inspect(self, batch, part):
        peer = self.peers["B"]
        request = peer.message("inspect", batch_id=batch.id, job_id=part["job_id"], part_id=part["part_id"])

        def count_verdict(message):
            if self.batch is not batch or batch.outcome is not None or batch.suspended:
                self.event("stale_message", message, reason="batch fenced", message_type=message["type"])
                return
            part["verdict"] = message["result"]["verdict"]
            part["stage"] = "completed"
            batch.active = None
            self.event("verdict", message, stage="completed", verdict=part["verdict"])
            self._schedule()

        try:
            await peer.transact(request, service_ms=batch.settings["inspection_ms"], on_done=count_verdict)
        except StationFailure as error:
            if self.batch is batch and batch.outcome is None:
                self.enter_fault(str(error), request)

    async def close(self):
        tasks = [task for task in (self.operator_task, self.inspection_task, self.shutdown_task,
                                   self.restore_task) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.inspector.close()
        await asyncio.gather(*(peer.shutdown() for peer in self.peers.values()))
